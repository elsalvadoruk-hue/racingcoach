"""Real delivery boundary, isolated synthetic sources and HTTP transport only."""
import copy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from live_telemetry import LiveTelemetry
from voice_notes import VoiceNoteStore
import voice_coach
from test_voice_m5_m6 import sample

SPECIAL = {'control_tc_wheelspin':'tc', 'control_abs_wet_map':'abs', 'control_bias_corner':'brake_bias'}

class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.
        self.clock = Mock(side_effect=lambda:self.now)
        self.live = LiveTelemetry(clock=self.clock, sdk_factory=Mock(side_effect=AssertionError('No SDK')))
        self.addCleanup(self.live.driving_learning.close)
        self.addCleanup(self.live.traffic_log.close)
        self.addCleanup(self.live.timing_log.close)
        self.addCleanup(self.live.formation_archive.close)
        self.addCleanup(self.live.speech_window_cache.close)
        self.identity = dict(game='iracing',car_id=1,track_id=2,track_config='A')
        self.tick()
        self.live.radio.pending.clear()
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.store = VoiceNoteStore(Path(self.folder.name)/'notes.sqlite3')
        coach = SimpleNamespace(live=self.live,store=self.store,speech=Mock())
        app = FastAPI()
        with patch.object(voice_coach,'SpotterAudio'):
            voice_coach.register_voice_routes(app,coach,None,None,None,None)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def tick(self):
        s = sample(self.now,.1,4)
        s.update(brake=0.,throttle=1.,steering_rad=0.,session_num=1,workload_in_s=30.)
        race = dict(player_idx=0,sample_time=self.now,session_type='Race',track_length_m=4000.,
                    cars=[dict(idx=0,lap_completed=3,distance_pct=.1,on_pit_road=False,track_surface=3,last_lap_s=100.)])
        self.live.ingest(self.identity,s,race)

    def event(self,key='control_tc_wheelspin',general=False,setup=False):
        radio = self.live.radio
        radio.last_sample = self.now
        event = radio.emit(key,self.now,'synthetic control',cooldown=0,ttl=3,group='control_advice')
        self.assertIsNotNone(event)
        if general:
            item = dict(control='brake_bias',action='forward',call=key,initial=52.,current=52.,target=52.2,
                        step=.2,setup=setup,text='synthetic',timing='live')
            event['control_recommendation'] = item
            self.live.control_recommendations.queued(event,item)
        else:
            self.live.control_recommendations.reconcile(radio,self.now)
            self.assertIn(event['id'],self.live.control_recommendations.external)
        return event

    def deliver(self,event,status,http=False,run=None,**kwargs):
        if http:
            data = dict(event_id=event['id'],run_id=run or event['run_id'],key=event['key'],status=status,**kwargs)
            response = self.client.post('/api/live-coach/radio-delivery',json={'events':[data]})
            self.assertEqual(response.status_code,200,response.text)
        else:
            self.live.radio_delivery(event['id'],status,**kwargs)

    def reset_control(self):
        self.live.control_recommendations.reset()
        self.live.radio.pending.clear()

    def test_special_direct_and_http_charge_once_complete_release(self):
        for http in (False,True):
            for key,control in SPECIAL.items():
                with self.subTest(http=http,key=key):
                    self.reset_control(); event=self.event(key)
                    self.now+=.1
                    ledger=self.live.control_recommendations
                    with patch.object(ledger,'delivery',wraps=ledger.delivery) as callback:
                        self.clock.reset_mock()
                        self.deliver(event,'started',http,session_time=900000.)
                        self.assertEqual(callback.call_count,1)
                        self.assertEqual(self.clock.call_count,1)
                    self.assertEqual(ledger.sent,{control:self.now})
                    expiry=ledger.external[event['id']]['expires_at']
                    self.now+=.1; self.deliver(event,'started',http)
                    self.assertEqual(ledger.external[event['id']]['expires_at'],expiry)
                    self.deliver(event,'completed',http)
                    before=copy.deepcopy(ledger.sent)
                    self.now+=.1
                    self.deliver(event,'completed',http); self.deliver(event,'started',http)
                    ledger.reconcile(self.live.radio,self.now)
                    self.assertEqual(ledger.sent,before)
                    self.assertFalse(ledger.occupied())

    def test_unheard_terminal_releases_and_late_start_does_not_charge(self):
        for http in (False,True):
            for key in SPECIAL:
                for status in ('failed','muted','cancelled','expired','interrupted'):
                    with self.subTest(http=http,key=key,status=status):
                        self.reset_control(); event=self.event(key)
                        self.deliver(event,status,http)
                        self.deliver(event,'started',http)
                        self.deliver(event,'completed',http)
                        self.assertEqual(self.live.control_recommendations.sent,{})
                        self.assertFalse(self.live.control_recommendations.occupied())

    def test_ack_ingest_then_feedback_retains_actual_ownership(self):
        for http in (False,True):
            for key,control in SPECIAL.items():
                with self.subTest(http=http,key=key):
                    self.reset_control(); event=self.event(key)
                    self.assertTrue(self.live.radio.ack(event['id'],self.now))
                    self.now+=.1; self.tick()
                    self.assertTrue(self.live.control_recommendations.occupied())
                    self.deliver(event,'started',http)
                    self.assertEqual(self.live.control_recommendations.sent,{control:self.now})
                    self.deliver(event,'completed',http)
                    self.assertFalse(self.live.control_recommendations.occupied())

    def test_general_setup_immediate_ack_ingest_feedback(self):
        for http in (False,True):
            for setup in (False,True):
                with self.subTest(http=http,setup=setup):
                    self.reset_control()
                    event=self.event('control_bias_forward',general=True,setup=setup)
                    self.assertTrue(self.live.radio.ack(event['id'],self.now))
                    self.now+=.1; self.tick()
                    self.deliver(event,'started',http)
                    ledger=self.live.control_recommendations
                    self.assertEqual(ledger.sent['brake_bias'],self.now)
                    self.assertEqual(ledger.active['expires_at'],self.now+30)
                    if setup:self.assertEqual(ledger.sent['_setup'],self.now)
                    before=copy.deepcopy(ledger.active)
                    self.deliver(event,'completed',http)
                    self.now+=.1; self.deliver(event,'started',http)
                    self.assertEqual(ledger.active,before)
                    self.assertNotIn(event['id'],ledger.pending)

    def test_late_real_receipt_after_expiry_is_not_current_opportunity(self):
        for http in (False,True):
            self.reset_control(); event=self.event()
            self.live.radio.ack(event['id'],self.now)
            self.now+=5; self.tick()
            self.assertFalse(self.live.radio.valid(event,self.now))
            self.assertFalse(self.live.control_recommendations.occupied())
            self.deliver(event,'completed',http,dropped_parts=1)
            self.assertEqual(self.live.control_recommendations.sent,{'tc':self.now})
            self.assertFalse(self.live.radio._deliveries[event['id']]['completed'])
            self.assertFalse(self.live.control_recommendations.occupied())
            before=copy.deepcopy(self.live.control_recommendations.sent)
            self.now+=1; self.deliver(event,'started',http)
            self.assertEqual(self.live.control_recommendations.sent,before)

    def test_unknown_observed_old_run_and_radio_run_mismatch_do_not_change_ledger(self):
        event=self.event()
        ledger=self.live.control_recommendations
        before=copy.deepcopy((ledger.sent,ledger.external,ledger.active))
        self.deliver(event,'observed'); self.deliver(event,'observed',True)
        self.deliver({**event,'id':self.live.run_id+':unknown'},'started')
        self.deliver({**event,'id':self.live.run_id+':unknown'},'started',True)
        self.deliver(event,'started',True,run='old-run')
        old=self.live.radio.run_id; self.live.radio.run_id='different'
        self.deliver(event,'started'); self.deliver(event,'started',True)
        self.live.radio.run_id=old
        self.assertEqual((ledger.sent,ledger.external,ledger.active),before)

    def test_receipt_eviction_cannot_reconstruct_or_charge_from_pending(self):
        event=self.event()
        for i in range(129):
            other=self.live.radio.emit('fixture',self.now,'fixture',cooldown=0)
            self.live.radio.track_delivery(other)
        self.assertNotIn(event['id'],self.live.radio._deliveries)
        self.live.control_recommendations.reconcile(self.live.radio,self.now)
        self.deliver(event,'started')
        self.assertEqual(self.live.control_recommendations.sent,{})
        self.assertLessEqual(len(self.live.radio._deliveries),128)

    def test_real_run_reset_rejects_old_receipts_without_touching_current_reservation(self):
        old=self.event()
        self.identity={**self.identity,'track_id':3}
        self.now+=1; self.tick()
        current=self.event('control_abs_wet_map')
        self.assertNotEqual(old['run_id'],current['run_id'])
        ledger=self.live.control_recommendations
        before=copy.deepcopy((ledger.sent,ledger.external,ledger.active))
        for status in ('started','completed','failed'):
            self.deliver(old,status)
            self.deliver(old,status,True)
            self.deliver(old,status,True,run=current['run_id'])
        self.assertEqual((ledger.sent,ledger.external,ledger.active),before)

    def test_single_clock_and_existing_handlers_once_with_partial_completion(self):
        event=self.event()
        names=[(self.live.driving_learning,'delivery'),(self.live.wheelspin,'delivery'),
               (self.live.wet_abs,'delivery'),(self.live.corner_controls,'bias_delivery'),(self.live.radio,'delivery')]
        from contextlib import ExitStack
        with ExitStack() as stack:
            spies=[stack.enter_context(patch.object(obj,name,wraps=getattr(obj,name))) for obj,name in names]
            self.clock.reset_mock()
            self.deliver(event,'completed',dropped_parts=2,session_time=9999999.)
            self.assertEqual(self.clock.call_count,1)
            self.assertTrue(all(spy.call_count==1 for spy in spies))
            self.assertEqual(self.live.control_recommendations.sent,{'tc':self.now})

    def test_receipt_registration_preserves_existing_noncontrol_metadata(self):
        event=self.live.radio.emit('control_tc_wheelspin',self.now,'fixture',cooldown=0,group='control_advice')
        self.live.radio.track_delivery(event,position=4,plan_token=('original',1))
        receipt=self.live.radio._deliveries[event['id']]
        before=copy.deepcopy(receipt)
        for _ in range(3):self.live.control_recommendations.reconcile(self.live.radio,self.now)
        self.assertIs(self.live.radio._deliveries[event['id']],receipt)
        self.assertEqual({k:receipt[k] for k in before},before)

    def test_general_ack_reservation_has_original_expiry_and_no_revival(self):
        event=self.event('control_bias_forward',general=True)
        self.live.radio.ack(event['id'],self.now)
        for _ in range(3):
            self.now+=.1; self.tick()
            self.assertTrue(self.live.control_recommendations.occupied())
        self.now=event['expires_at']+.1; self.tick()
        self.assertFalse(self.live.control_recommendations.occupied())
        self.deliver(event,'started')
        self.assertEqual(self.live.control_recommendations.sent['brake_bias'],self.now)
        self.assertIsNone(self.live.control_recommendations.active)

    def test_special_ack_reservation_does_not_extend_original_expiry(self):
        event=self.event()
        original=event['expires_at']
        self.live.radio.ack(event['id'],self.now)
        for _ in range(3):
            self.now+=.1; self.tick()
            self.assertEqual(self.live.control_recommendations.external[event['id']]['expires_at'],original)
        self.now=original; self.tick()
        self.assertFalse(self.live.control_recommendations.occupied())

    def test_retracted_general_evidence_records_hearing_without_restoring_card(self):
        event=self.event('control_bias_forward',general=True)
        self.live.radio.ack(event['id'],self.now)
        self.live.control_recommendations.observe(dict(brake_bias=53.,is_replay=False),self.now+.1,set())
        self.assertFalse(self.live.control_recommendations.pending)
        self.deliver(event,'started')
        self.assertEqual(self.live.control_recommendations.sent['brake_bias'],self.now)
        self.assertIsNone(self.live.control_recommendations.active)

    def test_real_wet_map_respects_shared_600_second_cooldown(self):
        from test_race_braking import RaceBrakingTests
        f=RaceBrakingTests(); f.setUp()
        try:
            event=f.pit(30.2)
            self.assertIsNotNone(event)
            f.live.radio_delivery(event['id'],'started')
            started=f.t
            f.live.radio_delivery(event['id'],'completed')
            # Leave the dry band to begin a new real producer episode.
            self.assertIsNone(f.pit(.05,abs_setting=7))
            self.assertIsNone(f.pit(31.,abs_setting=5))
            self.assertEqual(f.live.control_recommendations.sent['abs'],started)
            f.t=started+600
            self.assertIsNotNone(f.pit(30.2,abs_setting=5))
        finally:
            f.doCleanups()
            f.live.traffic_log.close(); f.live.timing_log.close()
            f.live.formation_archive.close(); f.live.speech_window_cache.close()

    def test_general_and_setup_unheard_terminal_never_revive(self):
        for setup in (False,True):
            for http in (False,True):
                for status in ('failed','muted','cancelled','expired','interrupted'):
                    with self.subTest(setup=setup,http=http,status=status):
                        self.reset_control(); event=self.event('control_bias_forward',general=True,setup=setup)
                        self.deliver(event,status,http)
                        self.deliver(event,'started',http)
                        self.deliver(event,'completed',http)
                        self.assertFalse(self.live.control_recommendations.occupied())
                        self.assertEqual(self.live.control_recommendations.sent,{})

    def test_plan_and_brief_commits_share_the_captured_clock_and_do_not_repeat(self):
        event=self.live.radio.emit('coast_half',self.now,'synthetic',cooldown=0)
        self.live.radio.track_delivery(event,plan_token='plan',brief={'topic':'synthetic'})
        with patch.object(self.live.race_plan,'delivered') as delivered:
            self.clock.reset_mock()
            self.deliver(event,'completed')
            self.assertEqual(self.clock.call_count,1)
            delivered.assert_called_once_with('coast_half','plan',self.now)
            self.assertEqual(self.live._briefed['at'],self.now)
            self.deliver(event,'completed')
            self.assertEqual(delivered.call_count,1)

    def test_real_special_producers_through_direct_and_http(self):
        from test_race_wheelspin import WheelspinTests
        from test_race_braking import RaceBrakingTests
        for http in (False,True):
            for kind,control in (('wheelspin','tc'),('wet','abs'),('bias','brake_bias')):
                with self.subTest(http=http,producer=kind):
                    f=WheelspinTests() if kind=='wheelspin' else RaceBrakingTests()
                    f.setUp()
                    try:
                        event=f.drive() if kind=='wheelspin' else f.pit(30.2) if kind=='wet' else f.drive_bias()
                        self.assertIsNotNone(event)
                        self.assertIn(event['id'],f.live.control_recommendations.external)
                        f.live.radio.ack(event['id'],f.t)
                        f.live.control_recommendations.reconcile(f.live.radio,f.t+.01)
                        app=FastAPI()
                        with patch.object(voice_coach,'SpotterAudio'):
                            voice_coach.register_voice_routes(app,SimpleNamespace(live=f.live,store=self.store,speech=Mock()),None,None,None,None)
                        with TestClient(app) as client:
                            for status in ('started','completed','completed','started'):
                                if http:
                                    response=client.post('/api/live-coach/radio-delivery',json={'events':[dict(
                                        event_id=event['id'],run_id=event['run_id'],key=event['key'],status=status)]})
                                    self.assertEqual(response.status_code,200)
                                else:f.live.radio_delivery(event['id'],status)
                        self.assertEqual(f.live.control_recommendations.sent[control],f.t)
                        self.assertFalse(f.live.control_recommendations.external)
                        if kind=='wheelspin':self.assertEqual(len(f.live.wheelspin.sent_laps),1)
                        if kind=='bias':self.assertEqual(len(f.live.corner_controls.bias_heard),1)
                    finally:
                        f.doCleanups()
                        f.live.traffic_log.close(); f.live.timing_log.close()
                        f.live.formation_archive.close(); f.live.speech_window_cache.close()

if __name__=='__main__':unittest.main(verbosity=2)
