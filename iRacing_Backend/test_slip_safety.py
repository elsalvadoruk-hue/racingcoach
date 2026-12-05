"""Deterministic state/lease boundaries. Never connects to a simulator."""
import unittest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from slip_safety import SlipSafety, SafetyIdentity, SafetyObservation, SafetyRelease, register


IDENTITY = dict(owner='test-owner-one',game='iracing',run_id='run-one')
FRONT = dict(visible=True,focused=False,audio_owner=True,question_idle=True,audio_idle=True,urgent_idle=True)
ZONES = [dict(id='corner-one',entry_pct=.1,exit_pct=.2)]


def sample(at, pct=.3, **changes):
    return dict(wall_time=at,session_time=at,lap_number=1,distance_pct=pct,on_track=True,on_pit_road=False,
                is_replay=False,speed_mps=35.,brake=0.,throttle=1.,steering_rad=0.,session_flags=0,
                engine_warnings=0,pit_repair_left_s=0.,pit_optional_repair_left_s=0.,
                workload_in_s=12.,corner_in_s=10.,**changes)


class SafetyTests(unittest.TestCase):
    def setUp(self):
        self.now = 10.
        self.safety = SlipSafety(clock=lambda:self.now)
        self.identity = SafetyIdentity(**IDENTITY)
        self.token = self.safety.claim(self.identity)['token']
        self.sequence = 0

    def front(self, **changes):
        self.sequence += 1
        values = dict(FRONT, **changes)
        return self.safety.observe(SafetyObservation(**IDENTITY,token=self.token,sequence=self.sequence,**values))

    def telemetry(self, at=None, pct=.3, changes=None, **kwargs):
        self.now = at if at is not None else self.now
        value = sample(self.now,pct)
        value.update(changes or {})
        self.safety.observe_telemetry(value,run_id='run-one',game='iracing',corner_zones=ZONES,
            traffic_context='SOLO',reference_covered=True,reference_age_s=.2,**kwargs)
        return self.safety.context('run-one','iracing')

    def test_unobserved_sources_never_become_idle_or_safe(self):
        value=self.safety.context('run-one','iracing')
        self.assertFalse(value['no_question']);self.assertFalse(value['source_fresh'])
        self.assertIsNone(value['observed_at'])
        self.front()
        self.assertFalse(self.safety.context('run-one','iracing')['source_fresh'])

    def test_explicit_false_focus_with_visible_audio_owner_is_observed_not_unknown(self):
        self.front(); value=self.telemetry()
        for key in ('no_question','no_radio','no_urgent','no_warning','solo','no_flags'):
            self.assertIs(value[key],True,key)
        for key,value in [('focused',None),('visible',False),('audio_owner',False)]:
            self.front(**{key:value})
            self.assertFalse(self.safety.context('run-one','iracing')['no_question'])

    def test_question_audio_urgent_and_unknown_fields_are_independent_vetoes(self):
        self.telemetry()
        for source,target in [('question_idle','no_question'),('audio_idle','no_radio'),('urgent_idle','no_urgent')]:
            for value in (False,None):
                self.front(**{source:value})
                self.assertFalse(self.safety.context('run-one','iracing')[target])

    def test_stale_frontend_and_telemetry_cannot_refresh_each_other(self):
        self.front(); self.telemetry()
        self.now += 1.
        self.telemetry()
        value=self.safety.context('run-one','iracing')
        self.assertTrue(value['source_fresh']);self.assertFalse(value['no_question'])
        self.front();self.now += 1.
        self.front()
        self.assertFalse(self.safety.context('run-one','iracing')['source_fresh'])

    def test_lease_expiration_requires_new_token_and_old_release_is_harmless(self):
        self.front();old=self.token;self.now += 2.
        with self.assertRaises(ValueError):self.front()
        self.token=self.safety.claim(self.identity)['token'];self.assertNotEqual(old,self.token)
        self.front();self.assertFalse(self.safety.release(SafetyRelease(**IDENTITY,token=old)))
        self.assertTrue(self.safety.status()['frontend_fresh'])

    def test_other_owner_and_out_of_order_observation_cannot_replace_busy_state(self):
        with self.assertRaises(ValueError):self.safety.claim(SafetyIdentity(**dict(IDENTITY,owner='other-owner')))
        self.front(question_idle=False)
        with self.assertRaises(ValueError):
            self.safety.observe(SafetyObservation(**IDENTITY,token=self.token,sequence=1,**FRONT))
        self.assertFalse(self.safety.context('run-one','iracing')['no_question'])

    def test_contiguous_actual_inputs_and_corner_exit_are_required_for_elapsed_windows(self):
        self.front();self.telemetry(pct=.15)
        for index in range(1,122):
            self.telemetry(10+index*.05)
            if index%10==0:self.front()
        value=self.safety.context('run-one','iracing')
        self.assertGreaterEqual(value['quiet_s'],6.)
        self.assertGreaterEqual(value['since_corner_s'],6.)
        self.assertEqual(value['next_input_s'],10.)
        value=self.telemetry(self.now+.2)
        self.assertEqual(value['quiet_s'],0.)
        self.assertIsNone(value['since_corner_s'])

    def test_abrupt_pedals_steering_and_missing_channels_reset_quiet_history(self):
        self.telemetry()
        for changes in ({'throttle':.5},{'brake':.1},{'steering_rad':.2},{'throttle':None}):
            self.telemetry(self.now+.05)
            value=self.telemetry(self.now+.05,changes=changes)
            self.assertFalse(value['quiet_inputs'])
            self.assertIsNone(value['quiet_s'])

    def test_unknown_traffic_warnings_reference_and_next_input_stay_unknown(self):
        self.safety.observe_telemetry(sample(self.now),run_id='run-one',game='iracing',corner_zones=ZONES)
        value=self.safety.context('run-one','iracing')
        self.assertIsNone(value['solo']);self.assertFalse(value['reference_covered']);self.assertIsNone(value['reference_age_s'])
        value=self.telemetry(changes={'engine_warnings':None,'workload_in_s':None})
        self.assertIsNone(value['no_warning']);self.assertIsNone(value['next_input_s'])
        value=self.telemetry(changes={'pit_optional_repair_left_s':10.,'session_flags':8})
        self.assertFalse(value['no_warning']);self.assertFalse(value['no_flags'])

    def test_rewind_blocks_same_scope_and_new_run_reset_clears_history_and_owner(self):
        self.front();self.telemetry()
        self.now+=.05
        value=self.telemetry(changes={'session_time':9.})
        self.assertFalse(value['source_fresh'])
        self.now+=.05
        self.assertFalse(self.telemetry()['source_fresh'])
        self.safety.observe_telemetry(sample(self.now),run_id='new-run',game='iracing',corner_zones=ZONES)
        value=self.safety.context('new-run','iracing')
        self.assertTrue(value['source_fresh']);self.assertFalse(value['no_question']);self.assertIsNone(value['since_corner_s'])

    def test_wall_clock_rewind_and_explicit_disconnect_reset_all_observations(self):
        self.front();self.telemetry();self.now-=1
        value=self.safety.context('run-one','iracing');self.assertFalse(value['source_fresh']);self.assertFalse(value['no_question'])
        self.safety.reset('DISCONNECTED');self.assertEqual(self.safety.status()['reason'],'DISCONNECTED')

    def test_older_ingest_snapshot_after_frontend_receipt_is_not_a_clock_rewind(self):
        self.telemetry();self.now+=.05;self.front()
        self.safety.observe_telemetry(sample(10.025),run_id='run-one',game='iracing',corner_zones=ZONES,
                                     observed_at=10.025,now=10.025)
        value=self.safety.context('run-one','iracing')
        self.assertTrue(value['no_question'])
        self.assertTrue(self.safety.status()['frontend_fresh'])


class SafetyRouteTests(unittest.TestCase):
    def setUp(self):
        self.now=20.
        self.safety=SlipSafety(clock=lambda:self.now)
        self.current=dict(connected=True,game='iracing',run_id='run-one')
        app=FastAPI();router=APIRouter(prefix='/api/live-coach')
        register(router,self.safety,lambda:self.current);app.include_router(router)
        self.client=TestClient(app)

    def post(self,path,body):
        return self.client.post('/api/live-coach/slip-safety/'+path,json=body)

    def test_api_validation_token_scope_and_release_never_accept_telemetry_or_enable_flags(self):
        token=self.post('claim',IDENTITY).json()['token']
        body=dict(IDENTITY,token=token,sequence=1,**FRONT)
        self.assertEqual(self.post('observe',body).status_code,200)
        for extra in ({'live_enabled':True},{'reference_covered':True},{'no_flags':True},{'visible':1}):
            self.assertEqual(self.post('observe',dict(body,**extra)).status_code,422)
        self.current['run_id']='new-run'
        self.assertEqual(self.post('observe',dict(body,sequence=2)).status_code,409)
        self.assertTrue(self.post('release',dict(IDENTITY,token=token)).json()['released'])
        self.assertFalse(self.safety.status()['frontend_fresh'])

    def test_disconnected_and_wrong_game_cannot_claim(self):
        self.assertEqual(self.post('claim',dict(IDENTITY,game='lmu')).status_code,409)
        self.current['connected']=False
        self.assertEqual(self.post('claim',IDENTITY).status_code,409)


if __name__=='__main__':unittest.main()
