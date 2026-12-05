"""Real visual HUD does not depend on a fastest reference or visible app tab."""
import json
from pathlib import Path
import tempfile
import unittest
from slip_safety import SlipSafety, SafetyIdentity, SafetyObservation
from overlay_studio import StudioStore, normalize
from test_slip_safety import sample, FRONT, IDENTITY, ZONES
import test_slip_server_safety as server_tests


class PracticalSafetyTests(unittest.TestCase):
    def setUp(self):
        self.now=10.
        self.safety=SlipSafety(clock=lambda:self.now)

    def observe(self, **changes):
        value={**sample(self.now), 'car_left_right':1, 'session_flags':4, **changes}
        self.safety.observe_telemetry(value,run_id='run-one',game='iracing',corner_zones=ZONES,
            track_length_m=4500.,traffic_context='TRAFFIC_PRESENT')
        return self.safety.context('run-one','iracing')

    def test_green_flag_and_normal_race_traffic_do_not_hide_visual_observation(self):
        result=self.observe()
        self.assertTrue(result['practical_no_flags'])
        self.assertTrue(result['practical_no_overlap'])
        self.assertEqual(result['practical_observed_at'],self.now)
        self.assertGreater(result['practical_clear_s'],3.5)
        self.assertFalse(result['no_radio'])
        self.assertFalse(result['solo'])
        self.assertIsNone(result['observed_at'])

    def test_current_hazards_overlap_and_missing_geometry_remain_unknown_or_busy(self):
        for flag in (1,8,16,64,256,16384,32768,0x10000,0x20000,0x80000,0x100000):
            self.assertFalse(self.observe(session_flags=flag)['practical_no_flags'])
        for flag in (0,2,4,0x40000,0x10040000):
            self.assertTrue(self.observe(session_flags=flag)['practical_no_flags'])
        self.assertFalse(self.observe(car_left_right=2)['practical_no_overlap'])
        self.assertIsNone(self.observe(car_left_right=None)['practical_no_overlap'])
        self.assertIsNone(self.observe(distance_pct=.15)['practical_clear_s'])
        self.safety.observe_telemetry(sample(self.now),run_id='run-one',game='iracing',corner_zones=ZONES)
        self.assertIsNone(self.safety.context('run-one','iracing')['practical_clear_s'])

    def test_clearance_ages_and_near_corner_has_no_card_window(self):
        self.observe()
        self.now+=.4
        self.assertAlmostEqual(self.safety.context('run-one','iracing')['practical_clear_s'],9.6)
        self.assertLess(self.observe(distance_pct=.09)['practical_clear_s'],1.)
        self.now+=1.
        result=self.safety.context('run-one','iracing')
        self.assertIsNone(result['practical_observed_at'])
        self.assertIsNone(result['practical_clear_s'])

    def test_fresh_hidden_frontend_busy_is_veto_and_does_not_claim_idle(self):
        self.observe()
        token=self.safety.claim(SafetyIdentity(**IDENTITY))['token']
        self.safety.observe(SafetyObservation(**IDENTITY,token=token,sequence=1,
            **{**FRONT,'visible':False,'audio_idle':False}))
        result=self.safety.context('run-one','iracing')
        self.assertTrue(result['practical_frontend_no_radio_busy'])
        self.assertFalse(result['no_radio'])
        self.now+=1.2
        self.observe()
        self.assertTrue(self.safety.context('run-one','iracing')['practical_frontend_no_radio_busy'])
        self.now+=1.
        self.observe()
        self.assertFalse(self.safety.context('run-one','iracing')['practical_frontend_no_radio_busy'])

    def test_only_float32_pedal_endpoint_rounding_is_normalized(self):
        eps=2.**-23
        self.assertTrue(self.observe(throttle=1+eps,brake=-eps)['quiet_inputs'])
        self.assertFalse(self.observe(throttle=1+2*eps)['quiet_inputs'])
        self.assertFalse(self.observe(brake=-2*eps)['quiet_inputs'])
        self.assertFalse(self.observe(throttle=float('nan'))['quiet_inputs'])


class PracticalServerTests(unittest.TestCase):
    setUp=server_tests.ServerSafetyTests.setUp
    view=server_tests.ServerSafetyTests.view
    def test_hidden_or_absent_frontend_uses_observed_backend_queues_for_visual_only(self):
        self.live.slip_safety.frontend=None
        result=self.view()
        for key in ('no_question','no_radio','no_urgent'):
            self.assertTrue(result['practical_'+key])
            self.assertFalse(result[key])
        self.live.radio.emit('repair',self.now,ttl=3)
        self.assertFalse(self.view()['practical_no_radio'])
        self.assertFalse(self.view()['practical_no_urgent'])


class PracticalPreferencesTests(unittest.TestCase):
    def test_once_migrated_demo_defaults_and_later_explicit_off_are_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            store=StudioStore(Path(folder)/'car.json')
            legacy={'version':1,'config':{'slip':{'border':False,'card':False},'size':'large'}}
            store.path.write_text(json.dumps(legacy),encoding='utf8')
            before=store.path.read_bytes()
            value=store.load()
            self.assertEqual(value['slip'],{'border':True,'card':True})
            self.assertEqual(value['size'],'large')
            self.assertEqual(store.path.read_bytes(),before)
            store.save({**value,'slip':{'border':False,'card':False}})
            self.assertEqual(store.load()['slip'],{'border':False,'card':False})
            self.assertEqual(normalize({},'lmu')['slip'],{'border':False,'card':False})


if __name__=='__main__':unittest.main()
