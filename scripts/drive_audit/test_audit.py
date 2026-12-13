import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from . import evaluate, road, sources

RUN = '12345678-1234-4321-bcde-123456789abc'


def event(key,t,i='a'):
    return dict(event_id=i, key=key, status='started', session_time=t,run_id=RUN)


def candidate(t,lap=1):
    return dict(kind='lap_time',t=t,status='candidate',details=dict(lap=lap,line_s=t-.2))


def session(game, sim):
    return dict(game=game,run=RUN,evidence='pin',simulation=sim,expected=[],delivery=[])


class AuditTests(unittest.TestCase):
    def test_exact_warning_time_is_reserved_before_tolerance(self):
        def run(*times):
            return session('lmu',[dict(kind='hazard_off_ahead', status='candidate', t=t, details={}) for t in times])
        before = dict(schema=evaluate.SCHEMA, runs=[run(354.373,354.512)])
        change, = evaluate.compare(before,[run(354.512)])
        self.assertEqual((change['change'],change['t']),('lost',354.373))

    def test_nearest_warning_cannot_steal_the_only_later_match(self):
        def run(*times):
            return session('lmu',[dict(kind='hazard_off_ahead', status='candidate', t=t, details={}) for t in times])
        before = dict(schema=evaluate.SCHEMA, runs=[run(10.55,10.)])
        self.assertEqual(evaluate.compare(before,[run(10.1,9.5)]), [])

    def test_no_session_clock_still_compares_veto_counts(self):
        def record(allow):
            r = session('iracing', [])
            r['expected'] = [dict(kind='tires_ok', status='review', t=None,
                                  details=dict(ready_allows_ok=value)) for value in (False,allow)]
            return r
        prior = dict(schema=evaluate.SCHEMA,runs=[record(False)])
        self.assertEqual(evaluate.compare(prior,prior['runs']), [])
        change, = evaluate.compare(prior,[record(True)])
        self.assertEqual((change['change'],change['kind']), ('lost','tires_ok_veto'))

    def test_confirm_normal_only_when_all_sources_present(self):
        sources_ok = {w:dict(pressure=True,temperature=True) for w in ('FL','FR','RL','RR')}
        wheels = {w:dict(temp_c=70,pressure_kpa=180,temp_state='ok',pressure_state='ok') for w in sources_ok}
        def check(ok):
            row = dict(recorded_at=50,data=dict(game='iracing',on_pit_road=False,active=True,
                                                wheels=wheels,source_ok=ok))
            return next(road.tire_checks('iracing',[row],[dict(event('tires_ok',42),at=50.1)]))
        self.assertEqual(check(sources_ok)['status'],'observed')
        self.assertEqual(check(None)['status'],'unknown')
        sources_ok['FL']['temperature'] = False
        self.assertEqual(check(sources_ok)['status'],'unknown')

    def test_pairing(self):
        r = session('lmu',[candidate(2),candidate(5,2)])
        r.update(coverage={'timing':4,'traffic':4},expected=[
            dict(kind='lap_time',t=t,details={'lap':1}) for t in (1.8,2.0,5)])
        evaluate.link(r)
        self.assertEqual([e['details']['model'] for e in r['expected']],['candidate','not_seen','not_seen'])

    def test_prior_cannot_cancel_loss_in_other_game(self):
        old = dict(schema=evaluate.SCHEMA,runs=[session('lmu',[candidate(3)]),session('iracing',[])])
        now = [session('lmu',[]),session('iracing',[candidate(3)])]
        changes = evaluate.compare(old,now)
        self.assertEqual([(x['game'],x['change']) for x in changes],[('lmu','lost'),('iracing','added')])
        self.assertEqual(evaluate.exit_code(dict(errors=[],runs=now,changes=changes)),1)

    def test_delay_and_missing_scope(self):
        old = dict(schema=evaluate.SCHEMA,runs=[session('lmu',[candidate(3)])])
        self.assertFalse(evaluate.compare(old,old['runs']))
        for row,kind in ((session('lmu',[candidate(3.25)]),'later'),
                         (dict(session('lmu',[]),evidence='new'),'incomparable')):
            self.assertEqual(evaluate.compare(old,[row])[0]['change'],kind)
        self.assertEqual(evaluate.compare(old,[])[0]['change'],'missing_run')
        with self.assertRaises(ValueError):
            evaluate.compare(dict(old,schema=99),[])

    def test_archive_is_read_only_and_private_content_stays_out(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/'a.zip'
            with ZipFile(path,'w') as z:
                z.writestr('manifest.json',json.dumps(dict(format='iracing-coach-log',format_version=1,run_id=RUN,game='lmu')))
                z.writestr('radio.jsonl','\n'.join(json.dumps(dict(event(k,i),text='NEVER EXPORT'))
                                                   for i,k in enumerate(('left','answer'))))
                z.writestr('reports.jsonl','invalid')
            raw = path.read_bytes()
            (Path(tmp)/'b.zip').write_bytes(raw)
            (Path(tmp)/'bad.zip').write_bytes(b'invalid')
            records,counts,errors = sources.discover([Path(tmp)])
            self.assertEqual((len(records),counts['duplicate_zip'],len(errors)),(1,1,1))
            self.assertEqual(sources.load(records[0])[2],[event('left',0)])
            self.assertEqual(path.read_bytes(),raw)

    def test_reject_mixed_and_reversed(self):
        head = dict(format='iracing-coach-timing',run_id=RUN,identity=dict(game='iracing'))
        for game,times in [('lmu',[0,1]),('iracing',[1,0]),('iracing',[1,1])]:
            with self.assertRaises(ValueError):
                sources.validate((head,[dict(t=t) for t in times]),'timing',RUN,game)
        with self.assertRaises(ValueError):
            sources.automatic(event('left',1),'other','iracing')

    def test_directional_changes_and_missing_evidence(self):
        traffic = ({'own_fields':['car_left_right','on_pit_road']},
                   [dict(t=i*.1,own=[v,0]) for i,v in enumerate([4]*6+[2]*6+[1]*4)])
        checks = road.analyze('lmu',({},[]),traffic,[event('both',.4),event('left_only',1,'b'),
                                                   event('clear_right',1.4,'c')],[])
        self.assertEqual([(e['kind'],e['status']) for e in checks],
                         [('both','observed'),('left_only','observed'),('clear_left','review')])
        self.assertTrue(all(e['status']=='unknown' for e in road.analyze('lmu',({},[]),traffic,[],[])))

    def test_stopped_at_line_with_distinct_scoring(self):
        head = dict(track_length_m=5000,fields=['idx','distance_pct','lap_completed','class_id','on_pit_road','track_surface'])
        ticks = [dict(state=4,t=i,flags=8,own=0,c=[[0,pct,lap,1,0,3],[1,.02,1,1,0,3]])
                 for i,(pct,lap) in enumerate([(.99,0),(0,1),(.01,1),(.02,1)])]
        def check():
            return list(road.stopped((head,ticks),road.History([event('yellow',1)])))
        self.assertEqual([e['status'] for e in check()],['review'])
        for tick in ticks:
            tick['c'][1][4]=1
        self.assertEqual(check(),[])

    def test_tires_never_use_future_or_stale_frames(self):
        row = dict(recorded_at=50,data=dict(game='iracing',active=True,on_pit_road=False,
                                          wheels={'FL':dict(temp_state='cold')}))
        calls = [dict(event('tire_tires_ok',None),at=t) for t in (49,51,52)]
        self.assertEqual([e['status'] for e in road.tire_checks('iracing',[row],calls)],
                         ['unknown','review','unknown'])
        self.assertFalse(list(road.tire_checks('lmu',[row],calls)))


    def test_count_increase_and_lost_evidence_are_changes(self):
        def run(count):
            return dict(session('lmu',[]), delivery=[
                dict(kind='receive_connection',status='review',t=1,details={'count':count})])
        changes = evaluate.compare(dict(schema=evaluate.SCHEMA,runs=[run(1)]),[run(8)])
        self.assertEqual([x['count'] for x in changes],[7])
        self.assertTrue(evaluate.compare(dict(schema=evaluate.SCHEMA,runs=[run(1)]),[session('lmu',[])]))

    def test_bounded_pairing(self):
        r = session('iracing',[dict(kind='pit_enter',t=.3,status='candidate',details={})])
        r.update(coverage={'timing':1,'traffic':4},expected=[
            dict(kind='pit_enter',t=t,details=dict(end_s=t+.1)) for t in (.1,.3)])
        evaluate.link(r)
        self.assertEqual([e['details']['model'] for e in r['expected']],['not_seen','candidate'])
        r['simulation'] = [dict(kind='simulation',status='unknown',t=None,details={})]
        evaluate.link(r)
        self.assertEqual([e['details']['model'] for e in r['expected']],['unknown','unknown'])

    def test_late_side_start_does_not_match(self):
        traffic = ({'own_fields':['car_left_right','on_pit_road']},
                   [dict(t=i*.1,own=[v,0]) for i,v in enumerate([2]*5+[3])])
        checks = road.analyze('lmu',({},[]),traffic,[event('left',.52)],[])
        self.assertEqual(checks[0]['status'],'review')

    def test_invalid_tire_time_and_incomplete_wheels(self):
        ev = dict(event('tires_ok','PRIVATE_MARKER'),at=10)
        row = dict(recorded_at=9,data=dict(game='iracing',active=True,
                   wheels={i:dict(temp_state='ok',pressure_state='ok') for i in range(4)}))
        check, = road.tire_checks('iracing',[row],[ev])
        self.assertEqual(check['status'],'unknown')
        self.assertIsNone(check['t'])
