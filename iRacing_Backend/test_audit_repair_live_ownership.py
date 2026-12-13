"""Current positives and stale refusals for audit bucket A, using inert inputs."""
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

_stores = tempfile.TemporaryDirectory(prefix='live-tests-')
_import_environment = {_key: str(Path(_stores.name)/_key.lower())
    for _key in ('IRACING_TUNER_DB_PATH','IRACING_MEMORY_DB_PATH','IRACING_VOICE_DB_PATH','IRACING_PLAN_DB_PATH',
             'IRACING_FILE_INDEX_PATH','IRACING_CORNER_DEFINITIONS_PATH','IRACING_PIT_KNOWLEDGE_PATH',
             'IRACING_DRIVING_HISTORY_PATH','IRACING_DRILL_HISTORY_PATH','IRACING_RACE_HISTORY_PATH',
             'IRACING_RADIO_AUDIO_DIR','IRACING_SPOTTER_AUDIO_DIR','IRACING_PERSONAL_BESTS_PATH',
             'IRACING_FORMATION_ARCHIVE_DIR','IRACING_OVAL_REVIEW_DIR','IRACING_EXTERNAL_REFERENCE_DIR',
             'IRACING_SPEECH_WINDOW_CACHE_PATH')}
_import_environment.update(IRACING_DATA_DIR=_stores.name, IRACING_AI_ENABLED='0', GARAGE61_AUTO_COLLECT='0',
                           IRACING_IMPORT_LEGACY='0', IRACING_SLIP_SHADOW='0')

from collections import deque
from copy import deepcopy
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
with patch.dict(os.environ, _import_environment):
    from spotter_context import HazardWatch, TrafficApproach
    from race_engineer import RaceEngineer, measured_answer
    from instant_answers import gap_sentences, catch_sentences
    from live_views import LiveViews
    from live_pit import stall_estimate, PitKnowledge


def scoring(t=100., game='iracing', surface=0, other_class=True, side='ahead'):
    def car(idx, pct, cl, surf):
        return dict(idx=idx,name='Synthetic '+str(idx),class_id=cl,class_position=idx+1,
                    position=idx+1,lap_completed=3,distance_pct=pct,last_lap_s=100.,
                    on_pit_road=False,track_surface=surf)
    own = .5+(t-100)*.01
    return dict(game=game,sample_time=t,scoring_sample_time=t,position_age_s=0.,position_source='OBSERVED',
                session_type='Race',state=4,flags=0,total_laps=10,player_idx=0,tank_capacity_l=30.,
                track_name='synthetic',track_config='',
                cars=[car(0,own,10,3),car(1,.55 if side=='ahead' else own-.02,20 if other_class else 10,surface)])

def sample(t=100., **kw):
    return dict(dict(session_time=t,run_id='run',lap_number=4,lap_completed=3,distance_pct=.5,
                     fuel_l=20.,speed_mps=50.,brake=0.,steering_rad=0.,throttle=1.,
                     on_track=True,is_replay=False,on_pit_road=False,session_state=4,
                     session_flags=0,car_left_right=1,incidents=0),**kw)


class HazardOwnershipTests(unittest.TestCase):
    def test_both_games_duplicate_is_one_observation_then_fresh_recovery(self):
        for game in ('iracing','lmu'):
            for surface, expected in ((0,'hazard_off_ahead'),(3,'hazard_slow_ahead')):
                h=HazardWatch();r=scoring(game=game,surface=surface)
                h.ingest(r,1000.,run_id='a')
                for i in range(1,30):h.ingest(r,1000.+i/30,run_id='a')
                self.assertEqual(h.view(1000.99),[])
                h.ingest(scoring(101.,game,surface),1001.,run_id='a')
                self.assertEqual(h.view(1001.)[0]['kind'],expected)
                epoch=h.epoch
                # Revocation happens before the equal-stamp shortcut.
                h.ingest(dict(scoring(101.,game,surface),position_source='HELD'),1001.1,run_id='a')
                self.assertEqual(h.view(1001.1),[]);self.assertFalse(h.previous)
                self.assertGreater(h.epoch,epoch)
                h.ingest(scoring(102.,game,surface),1002.,run_id='a')
                self.assertEqual(h.view(1002.),[])
                h.ingest(scoring(103.,game,surface),1003.,run_id='a')
                self.assertEqual(h.view(1003.)[0]['kind'],expected)

    def test_missing_stale_rewind_and_run_change_clear_rates_and_evidence(self):
        h=HazardWatch()
        h.ingest(scoring(),1000.,run_id='a');h.ingest(scoring(101.),1001.,run_id='a')
        self.assertTrue(h.view(1001.))
        h.ingest(dict(scoring(101.),sample_time=104.),1001.1,run_id='a')
        self.assertFalse(h.previous)
        h.ingest(scoring(99.),1001.2,run_id='a');self.assertFalse(h.view(1001.2))
        h.rates[4]=deque([.01]*8)
        h.ingest(scoring(100.),1001.3,run_id='b');self.assertFalse(h.rates)
        r=scoring();r.pop('sample_time');h.ingest(r,1001.4,run_id='b')
        self.assertFalse(h.previous)

    def test_source_lease_is_not_renewed_by_duplicate_host_frames(self):
        h=HazardWatch();h.ingest(scoring(),0.);h.ingest(scoring(101.),1.)
        for i in range(1,30):h.ingest(scoring(101.),1+i/30)
        self.assertEqual(h.updated_at,1.)
        self.assertTrue(h.view(1.9));self.assertEqual(h.view(3.),[])
        a=TrafficApproach();a.ingest(scoring(surface=3),1000.)
        a.ingest(dict(scoring(surface=3),position_source='HELD'),1000.1)
        self.assertFalse(a.view(1000.1)['available'])

    def test_radio_revoked_hazard_identifier_never_revives_and_new_observations_recover(self):
        from race_radio import RaceRadio
        for game in ('iracing','lmu'):
            r=RaceRadio()
            for tick in range(11):
                t=100+tick/10
                r.ingest(sample(t),'run',t,scoring(t,game) if tick%10==0 else None,game=game)
            first=next(e for e in r.view(101.)['events'] if e['key']=='hazard_off_ahead')
            r.ingest(sample(101.1),'run',101.1,dict(scoring(101.,game),position_source='HELD'),game=game)
            self.assertIsNone(r.get(first['id'],101.1))
            for tick in range(12,31):
                t=100+tick/10
                r.ingest(sample(t),'run',t,scoring(t,game) if tick%10==0 else None,game=game)
            recovered=[e for e in r.view(103.)['events'] if e['key']=='hazard_off_ahead']
            self.assertTrue(recovered);self.assertNotEqual(recovered[0]['id'],first['id'])
            self.assertIsNone(r.get(first['id'],103.))

    def test_missing_stamp_and_held_are_independent_from_current_slow_player_and_racing_pace(self):
        for mode in ('missing','held','slow_player','racing_pace'):
            h=HazardWatch()
            for t in (100.,101.):
                r=scoring(t,surface=3)
                if mode=='missing':r.pop('sample_time')
                if mode=='held':r['position_source']='HELD'
                if mode=='slow_player':r['cars'][0]['distance_pct']=.5+(t-100)*.001
                if mode=='racing_pace':r['cars'][1]['distance_pct']=.55+(t-100)*.01
                h.ingest(r,1000.+t-100)
            self.assertFalse(h.view(1001.),mode)
            if mode in ('slow_player','racing_pace'):self.assertEqual(h.source_at,101.)

    def test_learned_slow_hazard_recovers_in_both_games_with_current_source_intervals(self):
        for game in ('iracing','lmu'):
            h=HazardWatch()
            def row(t,own,other):
                r=scoring(t,game,surface=3)
                r['cars'][0]['distance_pct']=own;r['cars'][1]['distance_pct']=other
                return r
            for n in range(10):
                t=100.+n*10
                h.ingest(row(t,.7,.2600),t,run_id='run')
                h.ingest(row(t+1,.71,.2620),t+1,run_id='run')
            self.assertIsNotNone(h.usual(.2620))
            h.ingest(row(200.,.2,.2600),200.,run_id='run')
            h.ingest(row(201.,.21,.2605),201.,run_id='run')
            self.assertEqual(h.view(201.)[0]['kind'],'hazard_slow_ahead')
            h.ingest(dict(row(201.,.21,.2605),position_source='HELD'),201.1,run_id='run')
            self.assertFalse(h.view(201.1))
            h.ingest(row(202.,.22,.2610),202.,run_id='run');self.assertFalse(h.view(202.))
            h.ingest(row(203.,.23,.2615),203.,run_id='run')
            self.assertEqual(h.view(203.)[0]['kind'],'hazard_slow_ahead')


class LiveDecisionTests(unittest.TestCase):
    def engineer(self, game='iracing', side='ahead'):
        e=RaceEngineer();r=scoring(game=game,surface=3,side=side)
        r['cars'][1]['distance_pct']=.52 if side=='ahead' else .48
        e.ingest(r,'run',100.);e.paces={0:deque([100.]*3),1:deque([100.]*3)}
        return e,r

    def test_class_both_games_and_sides_recover_and_stale_is_unknown(self):
        for game in ('iracing','lmu'):
            for side in ('ahead','behind'):
                e,r=self.engineer(game,side);s=sample()
                v=e.view(s);self.assertEqual(v['other_class_traffic'][0]['side'],side)
                self.assertEqual(v['traffic_status'],'CURRENT')
                self.assertTrue(any(c['key']=='class_traffic' for c in e.candidates(v,s,{'snapshot':s})))
                e.ingest(dict(r,position_source='HELD',position_age_s=4.),'run',100.)
                v=e.view(s);self.assertFalse(v['other_class_traffic'])
                self.assertEqual(v['traffic_status'],'UNKNOWN')
                self.assertNotIn('확인되지 않습니다',measured_answer('race','다른 클래스 트래픽',v))
                fresh=deepcopy(r);fresh.update(sample_time=101.,scoring_sample_time=101.)
                e.ingest(fresh,'run',101.);self.assertTrue(e.view(sample(101.))['other_class_traffic'])
                self.assertEqual(e.view(sample(104.))['other_class_traffic'],[])

    def test_pure_report_binding_revocation_never_consumes_delivery(self):
        e,r=self.engineer();s=sample();v=e.view(s)
        report=next(c for c in e.candidates(v,s,{'snapshot':s}) if c['key']=='class_traffic')
        before=deepcopy((e.reported,e.spoken,e.last_report,e.gap_history))
        d=e.report_validity(report,s,event_id='event-a',selection=('voice',1))
        self.assertEqual(d['status'],'CURRENT');self.assertEqual(before,(e.reported,e.spoken,e.last_report,e.gap_history))
        self.assertEqual(e.report_validity(report,s,binding=d['binding'],event_id='event-b',selection=('voice',1))['status'],'UNKNOWN')
        e.ingest(dict(r,position_source='HELD'),'run',100.)
        self.assertEqual(e.report_validity(report,s,binding=d['binding'],event_id='event-a',selection=('voice',1))['status'],'UNKNOWN')
        e.ingest(dict(r,sample_time=101.,scoring_sample_time=101.),'run',101.)
        self.assertEqual(e.report_validity(report,sample(101.))['status'],'UNKNOWN')
        self.assertEqual(e.reported,{})
        # A long unobserved interval cannot revive an otherwise identical report.
        e,r=self.engineer();v=e.view(s)
        old=next(c for c in e.candidates(v,s,{'snapshot':s}) if c['key']=='class_traffic')
        e.ingest(dict(r,sample_time=104.,scoring_sample_time=104.),'run',104.)
        self.assertEqual(e.report_validity(old,sample(104.))['status'],'UNKNOWN')

    def test_one_hz_scoring_lease_survives_advancing_mechanical_clock(self):
        e,r=self.engineer('lmu')
        for i in range(30):
            at=100+i/30
            e.ingest(dict(r,sample_time=at,position_age_s=at-100),'run',at)
            self.assertEqual(e.traffic_validity(sample(at))['status'],'CURRENT')
        self.assertEqual(e.traffic_validity(sample(102.001))['status'],'UNKNOWN')

    def test_incomplete_current_traffic_is_unknown_instead_of_measured_absence(self):
        e,r=self.engineer()
        r['cars'][1]['track_surface']=None
        e.ingest(dict(r,sample_time=101.,scoring_sample_time=101.),'run',101.)
        v=e.view(sample(101.))
        self.assertFalse(v['other_class_traffic']);self.assertEqual(v['traffic_status'],'UNKNOWN')
        self.assertIn('확인할 수 없습니다',measured_answer('race','다른 클래스 트래픽',v))

    def test_current_subsecond_class_presence_does_not_make_a_numeric_gap_claim(self):
        e,r=self.engineer();r['cars'][1]['distance_pct']=.505
        e.ingest(dict(r,sample_time=101.,scoring_sample_time=101.),'run',101.)
        s=sample(101.);v=e.view(s)
        self.assertTrue(v['other_class_traffic'])
        self.assertFalse(v['other_class_traffic'][0]['gap_reportable'])
        answer=measured_answer('race','다른 클래스 트래픽',v)
        self.assertIn('앞에 있습니다',answer);self.assertNotIn('초',answer)
        report=next(c for c in e.candidates(v,s,{'snapshot':s}) if c['key']=='class_traffic')
        self.assertNotIn('초',report['text'])

    def test_both_game_gap_answers_recover_only_after_new_current_scoring(self):
        for game in ('iracing','lmu'):
            e=RaceEngineer();r=scoring(game=game,surface=3,other_class=False)
            r['cars'][0]['class_position']=2;r['cars'][1].update(class_position=1,distance_pct=.52)
            e.ingest(r,'run',100.);e.paces={0:deque([100.]*3),1:deque([100.]*3)}
            self.assertTrue(gap_sentences(e.view(sample(class_position=2)),['ahead']))
            e.ingest(dict(r,position_source='HELD',position_age_s=4.),'run',100.)
            self.assertFalse(gap_sentences(e.view(sample(class_position=2)),['ahead']))
            e.ingest(dict(r,sample_time=101.,scoring_sample_time=101.),'run',101.)
            self.assertTrue(gap_sentences(e.view(sample(101.,class_position=2)),['ahead']))

    def test_gap_and_trend_require_explicit_fresh_reportable_support(self):
        car=dict(gap_estimate_s=2.,on_pit_road=False,track_surface=3,rival_position_fresh=True,
                 gap_reportable=True,gap_evidence_valid=True,gap_trend='closing',gap_change_s_per_lap=-.5,
                 gap_at_line_s=2.,gap_observations=3)
        view=dict(ahead=car,behind=car,remaining_laps=10.)
        self.assertTrue(gap_sentences(view,['ahead','behind']));self.assertTrue(catch_sentences(view))
        for change in ({'rival_position_fresh':False},{'gap_reportable':False},{'gap_estimate_s':.5}):
            altered={**view,'ahead':dict(car,**change),'behind':dict(car,**change)}
            self.assertEqual(gap_sentences(altered,['ahead','behind']),[])
            self.assertEqual(catch_sentences(altered),[])
        self.assertNotIn('줄고', ' '.join(catch_sentences({**view,'ahead':dict(car,gap_evidence_valid=False)})))

    def test_button_closing_requires_fresh_reportable_continuous_evidence(self):
        from radio_buttons import wordings
        car=dict(gap_estimate_s=2.4,on_pit_road=False,track_surface=3,rival_position_fresh=True,
                 gap_reportable=True,gap_evidence_valid=True,gap_trend='closing',gap_change_s_per_lap=-.4,
                 gap_at_line_s=2.4,gap_observations=3)
        def words(c):return wordings('closing_behind',{'snapshot':{},'pit_wall':{'active':True,'behind':c}})
        self.assertEqual(words(car),[('race','뒤차가 랩당 0.4초씩 좁히고 있습니다.')])
        for field in ('rival_position_fresh','gap_reportable','gap_evidence_valid'):
            missing=dict(car);missing.pop(field)
            self.assertEqual(words(missing),[])
            self.assertEqual(words(dict(car,**{field:False})),[])

    def test_registered_buttons_preserve_fresh_gap_catch_and_refuse_stale_values(self):
        import threading
        import time
        from fastapi import FastAPI,APIRouter
        from fastapi.testclient import TestClient
        from radio_buttons import register
        car=dict(gap_estimate_s=2.4,on_pit_road=False,track_surface=3,rival_position_fresh=True,
                 gap_reportable=True,gap_evidence_valid=True,gap_trend='closing',gap_change_s_per_lap=-.4,
                 gap_at_line_s=2.4,gap_observations=3)
        s=sample()
        v=dict(active=True,ahead=car,behind=car,remaining_laps=10.)
        live=NS(lock=threading.RLock(),game='iracing',_current_snapshot=lambda:(100.,s),
                context=lambda **kw:dict(connected=True,game='iracing',snapshot=s,pit_wall=v))
        coach=NS(live=live,store=NS(path=Path(_stores.name)/'buttons.sqlite3'),
                 fixed_audio=NS(read_prepared=lambda role,text:'prepared:'+text))
        app=FastAPI();router=APIRouter();service=register(router,coach);app.include_router(router)
        with patch('local_question_audio.read_unavailable',side_effect=FileNotFoundError),TestClient(app) as client:
            for topic in ('ahead','behind','catch_ahead','closing_behind'):
                def play():
                    service.pending=dict(ticket=topic,expires=time.monotonic()+5,claimed=False,
                                         run='run',game='iracing',last=100.,items=[topic])
                    return client.post('/buttons/play',json={'ticket':topic})
                result=play();self.assertEqual(result.status_code,200)
                self.assertTrue(result.json()['spoken'],topic)
                self.assertTrue(any('초' in text for text in result.json()['spoken']))
                car['rival_position_fresh']=False
                result=play();self.assertEqual(result.status_code,200)
                self.assertEqual(result.json()['spoken'],[])
                self.assertEqual(result.json()['parts'],[])
                car['rival_position_fresh']=True

    def test_question_host_clock_bounds_and_exact_snapshot(self):
        live=LiveViews();known=dict(wall_time=100.,session_time=10.,fuel_l=7.)
        live.samples=deque([known]);live.state='CONNECTED'
        for now,expected in ((100.,True),(101.999,True),(102.,False),(99.,False),(float('nan'),False)):
            live.clock=lambda:now
            _,s=live._current_snapshot();self.assertEqual(s is not None,expected)
            if expected:self.assertEqual(s,known)
        for bad in (None,float('nan'),float('inf')):
            live.samples=deque([dict(known,wall_time=bad)]);live.clock=lambda:100.
            self.assertIsNone(live._current_snapshot()[1])

    def test_unknown_fuel_and_observed_zero_are_distinct(self):
        self.assertIsNone(stall_estimate(None,2.5,False,None))
        self.assertEqual(stall_estimate(0.,2.5,False,None),1.5)
        self.assertEqual(stall_estimate(25.,2.5,False,None),11.5)
        live=LiveViews();live.identity=dict(track_id='2',car_id='1',track_config='')
        live.pit_knowledge=PitKnowledge();live.pit_knowledge.learn(live.identity,fuel_rate_lps=2.5,transit_loss_s=20.)
        live.pit_stop=NS(fuel_rate=lambda:None);live.tyres=NS(rate=None,stints=None,laps_on_set=lambda _:None)
        live.pit_loss=NS(rejected_reason=None);live.pit_rule=None;live.pit_wall=NS(race={});live.game='iracing'
        unknown=live._pit_facts(dict(fuel_next_stop_l=None,active=False),dict(lap_number=4,pit_sv_flags=None))
        self.assertIsNone(unknown['pit_stall_range_s']);self.assertIsNone(unknown['pit_loss_range_s'])
        known=live._pit_facts(dict(fuel_next_stop_l=0.,active=False),dict(lap_number=4,pit_sv_flags=0))
        self.assertEqual(known['pit_stall_estimate_s'],1.5)

    def test_drill_gap_and_rewind_cannot_open_or_finish(self):
        from live_drill import CornerDrill
        from test_live_drill import plan,L
        for gap in (2.,-1.):
            d=CornerDrill();self.addCleanup(d.history.close);d.start(plan(),warmup=False)
            d.ingest(sample(100.,distance_pct=.22),L)
            serial=d.serial;d.ingest(sample(100+gap,distance_pct=.24),L)
            self.assertIsNone(d.current);self.assertEqual(d.serial,serial)
            d._begin(.23,100+gap)
            d.ingest(sample(102+gap,distance_pct=d.plan['end_pct']+.001),L)
            self.assertIsNone(d.current);self.assertFalse(d.attempts)

if __name__=='__main__':unittest.main()
