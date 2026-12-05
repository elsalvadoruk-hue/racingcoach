"""Synthetic internal validation fixtures; never a physical live approval."""
import copy
from dataclasses import asdict, replace
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from driving_service import DrivingLearningService
from driving_phrases import VARIANTS
from slip_coaching import LiveSlipCoachingValidation, SlipCoaching, REPORT_FIELDS
from slip_feedback import FLAGS
from slip_history import clean_pass, digest
from slip_live_passes import SlipLivePassProducer, VERSION
from slip_shadow import SlipShadow
from test_driving_observations import CORNERS, IDENTITY, frames
from test_slip_pipeline import NOW, passes

TEXTS = {'slip_turnin_brake_lower':'다음 코너. 턴인 제동량 조금 줄여요.',
         'slip_entry_speed_lower':'다음 코너. 진입 속도 조금 낮춰요.'}


def prepared():
    service = DrivingLearningService()
    sample = dict(frames()[0], lap_number=20, distance_pct=.01, speed_mps=20.,
                  setup_fingerprint='a'*24, workload_in_s=12.)
    service.ingest(IDENTITY,sample,'run',CORNERS,1000,NOW)
    producer = SlipLivePassProducer(); producer.configure(IDENTITY,'run',CORNERS,1000)
    shadow = SlipShadow(); shadow.run_id='run'
    rowset = passes()
    for row in rowset:
        row.update(source='IRACING_LIVE',session=producer.session,scope=digest(producer.identity),
                   corner=digest([VERSION,producer.corners['C1']]),
                   window=digest([VERSION,producer.definitions[0]]))
        row['conditions']['temp'] = 35
        row['controls'] = dict(bb=52.,abs=3.,tc=5.)
    rows = [clean_pass(row) for row in rowset]
    v = LiveSlipCoachingValidation(run_id='run',generation=shadow.generation, setup_fingerprint='a'*24,
        **{key:rows[0][key] for key in ('session','scope','setup','method','geometry','calibration')},
        **{key:digest(['SYNTHETIC_APPROVAL_FIXTURE',key]) for key in REPORT_FIELDS})
    service.slip_coaching = SlipCoaching(v)
    safety = dict.fromkeys(FLAGS,True); safety.update(observed_at=NOW,no_radio=True,no_urgent=True,outside_corner=True)
    shadow.rows = {row['id']:row for row in rows}; shadow.processed=1
    service.slip_coaching.observe(shadow,safety)
    service.slip_coaching.process(shadow,producer,service.definitions,now=NOW)
    return service,shadow,producer,rows,safety


class SlipCoachingTests(unittest.TestCase):
    def setUp(self):
        self.audio = patch('slip_coaching._approved_text', side_effect=TEXTS.get)
        self.audio.start(); self.addCleanup(self.audio.stop)

    def choose(self, service, **kwargs):
        options=dict(audio_ready=lambda text:True,audio_seconds=lambda text:3.)
        options.update(kwargs)
        return service.choose(NOW,{key:value[0] for key,value in VARIANTS.items()},**options)

    def test_internal_live_validation_required_offline_models_never_authorize(self):
        service,shadow,producer,rows,safety=prepared()
        self.assertIsNotNone(self.choose(service))
        validation=service.slip_coaching.validation
        for value in (None,asdict(validation),replace(validation,origin_report=''),replace(validation,source_report='')):
            service.slip_coaching=SlipCoaching(value)
            service.slip_coaching.observe(shadow,safety)
            service.slip_coaching.process(shadow,producer,service.definitions,now=NOW)
            self.assertIsNone(self.choose(service))
        self.assertIsNone(DrivingLearningService().slip_coaching.validation)

    def test_source_origin_geometry_and_faster_input_do_not_enter_slot(self):
        for change in ('SYNTHETIC','IRACING_IBT','source_verified','origin_verified','geometry_verified','reverse'):
            service,shadow,producer,rows,safety=prepared()
            for row in rows:
                if change in ('SYNTHETIC','IRACING_IBT'): row['source']=change
                elif change=='reverse': row['metrics']['time_s']=10.4 if row['lap']%2 else 10.
                else: row['checks'][change]=False
            shadow.rows={str(i):row for i,row in enumerate(rows)}; shadow.processed+=1
            service.slip_coaching._trials={}
            service.slip_coaching.process(shadow,producer,service.definitions,now=NOW)
            self.assertIsNone(self.choose(service),change)

    def test_prepared_audio_presence_duration_change_and_current_safety_rechecked(self):
        for kwargs in (dict(audio_ready=lambda text:False),dict(audio_seconds=lambda text:None),
                       dict(audio_seconds=lambda text:4.01)):
            service,*_=prepared(); self.assertIsNone(self.choose(service,**kwargs))
        service,shadow,producer,rows,safety=prepared(); item=self.choose(service)
        self.assertTrue(service.valid(item['token'],NOW))
        service._slip_audio_seconds=lambda text:3.1
        self.assertFalse(service.valid(item['token'],NOW))
        service._slip_audio_seconds=lambda text:3.
        for key,value in (('no_question',False),('no_radio',False),('observed_at',NOW-1),('reference_covered',False)):
            changed=dict(safety); changed[key]=value
            service.slip_coaching.observe(shadow,changed)
            self.assertFalse(service.valid(item['token'],NOW),key)
        service.slip_coaching.observe(shadow,safety)
        service.current[1]['workload_in_s']=3.
        self.assertFalse(service.valid(item['token'],NOW))

    def test_shared_slot_queue_partial_delivery_and_late_generation(self):
        service,shadow,producer,rows,safety=prepared(); item=self.choose(service)
        service.queued(dict(id='cue',expires_at=NOW+3),item['token'])
        self.assertIsNone(self.choose(service))
        service.delivery('cue','started'); service.delivery('cue','completed',1)
        self.assertIsNone(service.assessment)
        self.assertIsNone(self.choose(service))
        service,shadow,producer,rows,safety=prepared(); item=self.choose(service)
        service.queued(dict(id='cue',expires_at=NOW+3),item['token'])
        shadow.generation+=1; service.slip_coaching.observe(shadow,safety)
        service.delivery('cue','completed')
        self.assertIsNone(service.assessment)
        self.assertFalse(service.valid(item['token'],NOW))

    def test_actual_completed_delivery_only_then_three_later_independent_results(self):
        service,shadow,producer,rows,safety=prepared(); item=self.choose(service)
        service.queued(dict(id='cue',expires_at=NOW+3),item['token'])
        service._assess_completed(); self.assertIsNone(service.assessment)
        service.delivery('cue','completed')
        self.assertEqual(service.assessment['state'],'OBSERVING')
        service._assess_completed(); self.assertEqual(service.assessment['compared_passes'],0)
        later=[]
        for lap in (20,21,22):
            row=copy.deepcopy(rows[0]); row.update(lap=lap,start_s=NOW+(lap-19)*10,end_s=NOW+(lap-19)*10+5)
            row['metrics'].update(time_s=9.5,brake_at_turnin=.1)
            later.append(clean_pass(row))
        shadow.rows={r['id']:r for r in [*rows,*later]}; shadow.processed+=1
        service.slip_coaching.process(shadow,producer,service.definitions,now=NOW+40)
        service._assess_completed()
        self.assertEqual(service.assessment['compared_passes'],3)
        self.assertEqual(service.assessment['state'],'IMPROVED')
        self.assertFalse(service.assessment['causal'])
        service._assess_completed(); self.assertEqual(service.assessment['compared_passes'],3)
        shadow.invalidated.add((later[-1]['session'],later[-1]['lap']))
        service.slip_coaching.observe(shadow,safety)
        self.assertFalse(service.result_pending(NOW+40))
        self.assertEqual(service.assessment['state'],'CONDITIONS_CHANGED')

    def test_late_invalidation_and_session_changes_revoke_queued_candidate(self):
        service,shadow,producer,rows,safety=prepared(); item=self.choose(service)
        shadow.invalidated.add((rows[0]['session'],rows[0]['lap']))
        service.slip_coaching.observe(shadow,safety)
        self.assertFalse(service.valid(item['token'],NOW))
        service,shadow,producer,rows,safety=prepared(); item=self.choose(service)
        service.current[1]['setup_fingerprint']='b'*24
        self.assertFalse(service.valid(item['token'],NOW))

    def test_chain_precedence_and_existing_focus_use_the_same_ranking(self):
        service,*_=prepared()
        from driving_observations import scope
        chain=dict(state='CONFIRMED',kind='chain',window=service.definitions[-1]['id'],
            members=['C1','C2'],entry_pct=.2,action='chain_entry_slower',gain_s=.1,margin_s=.04,
            validation_pairs=2,evidence_ids=['chain'],text='synthetic chain')
        service.results={scope(IDENTITY,'LIVE'):dict(chains=[chain])}
        with patch('driving_service.applicable',return_value=True):
            chosen=self.choose(service)
        self.assertEqual(chosen['kind'],'chain')

    def test_changed_worker_generation_drops_late_publication(self):
        service,shadow,producer,rows,safety=prepared()
        previous=service.slip_coaching._published
        from slip_coaching import evaluate as original
        def late(*args,**kwargs):
            outcome=original(*args,**kwargs); shadow.generation+=1; return outcome
        with patch('slip_coaching.evaluate',side_effect=late):
            service.slip_coaching.process(shadow,producer,service.definitions,now=NOW)
        self.assertIs(service.slip_coaching._published,previous)

    def test_frequency_gate_blocks_fifth_qualified_and_keeps_existing_slot(self):
        service,shadow,producer,rows,safety=prepared()
        extra=[]
        for lap in range(9,14):
            row=copy.deepcopy(rows[0]); row.update(lap=lap,start_s=NOW-300+lap*10,end_s=NOW-295+lap*10)
            row['metrics'].update(time_s=10,peak_deg=3,brake_at_turnin=.1)
            extra.append(clean_pass(row))
        shadow.rows={r['id']:r for r in [*rows,*extra]}; shadow.processed+=1
        service.slip_coaching.process(shadow,producer,service.definitions,now=NOW)
        self.assertIsNone(self.choose(service))
        self.assertEqual(service.slip_coaching.frequency.snapshot()['stages'],{'MANUAL_ONLY':1})

    def test_entry_speed_lower_uses_distinct_exact_audio_not_chain_phrase(self):
        service,shadow,producer,rows,safety=prepared()
        for row in rows:
            row['metrics'].update(brake_at_turnin=.2,entry_speed=38 if row['lap']%2 else 43)
        shadow.rows={r['id']:r for r in rows}; shadow.processed+=1
        service.slip_coaching._trials={}
        service.slip_coaching.process(shadow,producer,service.definitions,now=NOW)
        item=self.choose(service)
        self.assertEqual(item['action'],'slip_entry_speed_lower')
        self.assertEqual(item['speech'],TEXTS[item['action']])
        self.assertNotIn('연속',item['speech'])

    def test_live_coaching_uses_existing_prepared_only_radio_delivery(self):
        from live_telemetry import LiveTelemetry
        live=LiveTelemetry(clock=lambda:NOW)
        service,shadow,producer,rows,safety=prepared()
        live.driving_learning.close(); live.driving_learning=service
        live.run_id='run'; live.radio.run_id='run'; live.radio.last_sample=NOW
        live.corners.definitions=CORNERS; live.corners.focus={'id':'C1'}
        live.radio.metadata['track_length_m']=1000
        sample=service.current[1]; live.radio.latest=sample
        live.driving_audio_ready=lambda text:True
        live.radio.prepared_seconds=lambda *args:3.5
        live.radio.driving_valid=lambda token,now:service.valid(token,now)
        live._coach_driving(IDENTITY,sample,'SOLO',NOW)
        event=next(e for e in live.radio.pending if e['key']=='learned_technique')
        self.assertTrue(event['prepared_only'])
        self.assertEqual(event['condition'][0],'driving_learning')
        self.assertEqual(event['speech_text'],TEXTS['slip_turnin_brake_lower'])
        live.slip_safety.context=lambda *args,**kwargs:dict(safety)
        live.slip_server_idle=lambda *args:dict(no_question=True,no_radio=True,no_urgent=True)
        for _ in range(3):
            observed=live._slip_safety_context('run','iracing',now=NOW)
            service.slip_coaching.observe(shadow,observed)
            self.assertFalse(observed['no_radio'])  # HUD remains suppressed.
            self.assertTrue(service.valid(event['condition'][1],NOW))
        for change in ({'no_radio_without_pending':False},{'no_urgent_without_pending':False},
                       {'sole_driving_token':'different'},{'sole_driving_token':None},{'no_question':False}):
            changed=dict(observed,**change);service.slip_coaching.observe(shadow,changed)
            self.assertFalse(service.valid(event['condition'][1],NOW),change)
        service.slip_coaching.observe(shadow,observed)
        other=dict(event,id='other',condition=('driving_learning','other-token'))
        live.radio.pending.append(other)
        live.radio.driving_valid=lambda token,now:token=='other-token' or service.valid(token,now)
        blocked=live._slip_safety_context('run','iracing',now=NOW)
        self.assertIsNone(blocked['sole_driving_token'])
        service.slip_coaching.observe(shadow,blocked)
        self.assertFalse(service.valid(event['condition'][1],NOW))
        live.radio.pending.remove(other);service.slip_coaching.observe(shadow,observed)
        service.delivery(event['id'],'started')
        self.assertTrue(service.valid(event['condition'][1],NOW))
        service.delivery(event['id'],'completed')
        self.assertEqual(service.assessment['state'],'OBSERVING')

    def test_late_completion_next_lap_never_creates_assessment(self):
        service,*_=prepared(); item=self.choose(service)
        service.queued(dict(id='cue',expires_at=NOW+3),item['token'])
        service.current[1]['lap_number']+=1
        service.delivery('cue','completed')
        self.assertIsNone(service.assessment)

    def test_approved_catalog_contract_is_exact_and_coach_only(self):
        from slip_coaching import _approved_text
        self.audio.stop()
        for key,text in TEXTS.items(): self.assertEqual(_approved_text(key),text)
        self.assertIsNone(_approved_text('chain_entry_slower'))

    def test_source_invalidation_bridge_clears_active_and_ignores_old_run_generation(self):
        from slip_hud_bridge import SlipHudBridge
        from test_slip_hud_bridge import evidence,live_view
        from test_slip_events import passes as event_passes
        rows=event_passes(source='IRACING_LIVE')
        bridge=SlipHudBridge(evidence(rows),clock=lambda:15.)
        prefs=dict(card=True,border=True); view=live_view()
        view['_slip_generation']=7
        bridge.sync(view,prefs)
        self.assertTrue(bridge.offer_pass(rows[-1],rows[:-1],run_id='run-test',epoch=bridge.epoch,exit_at=10.))
        self.assertIsNotNone(bridge.sync(view,prefs)['active'])
        for old in (('old-run',7,((rows[-1]['session'],9),)),('run-test',6,((rows[-1]['session'],9),))):
            view['_slip_invalidated']=old
            self.assertIsNotNone(bridge.sync(view,prefs)['active'])
        view['_slip_invalidated']=('run-test',7,((rows[-1]['session'],9),))
        self.assertIsNone(bridge.sync(view,prefs)['active'])
        self.assertFalse(bridge.offer_pass(rows[-1],rows[:-1],run_id='run-test',epoch=bridge.epoch,exit_at=10.))


if __name__=='__main__': unittest.main()
