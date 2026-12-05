"""Live server priority and ordinary coaching wiring; no SDK or synthesis."""
import unittest
from unittest.mock import patch

from driving_service import DrivingLearningService
import test_slip_server_safety as server_tests


class PracticalCoachWiringTests(unittest.TestCase):
    setUp = server_tests.ServerSafetyTests.setUp
    view = server_tests.ServerSafetyTests.view
    buttons = server_tests.ServerSafetyTests.buttons

    def tearDown(self):
        self.live.driving_learning.close()

    def test_default_service_enables_ordinary_trials_without_physical_approval(self):
        service = DrivingLearningService()
        self.addCleanup(service.close)
        status = service.slip_coaching.status()
        self.assertTrue(status['automatic_enabled'])
        self.assertFalse(status['live_validated'])
        self.assertIsNone(service.slip_coaching.validation)
        self.assertEqual(status['mode'], 'OBSERVATIONAL_TRIAL')

    def test_own_cue_and_result_tokens_are_distinct_and_do_not_clear_hud_veto(self):
        for kind in ('driving_learning', 'driving_result'):
            with self.subTest(kind=kind):
                self.live.radio.pending.clear()
                self.live.radio.emit('learned_technique', self.now, 'prepared',
                    condition=(kind, 'our-token'), group='qa-cue', ttl=3, cooldown=0)
                with patch.object(self.live.radio, 'valid', return_value=True):
                    value = self.view()
                expected = 'sole_driving_token' if kind == 'driving_learning' else 'sole_driving_result_token'
                other = 'sole_driving_result_token' if kind == 'driving_learning' else 'sole_driving_token'
                self.assertEqual(value[expected], 'our-token')
                self.assertIsNone(value[other])
                self.assertFalse(value['practical_no_radio'])
                self.assertFalse(value['practical_no_urgent'])
                self.assertTrue(value['practical_no_radio_without_pending'])
                self.assertTrue(value['practical_no_urgent_without_pending'])

    def test_hidden_frontend_busy_and_server_work_cannot_be_exempted(self):
        self.buttons()
        self.live.slip_safety.frontend.update(visible=False, audio_idle=False, urgent_idle=False)
        value = self.view()
        self.assertFalse(value['practical_no_radio_without_pending'])
        self.assertFalse(value['practical_no_urgent_without_pending'])
        self.live.slip_safety.frontend.update(audio_idle=True, urgent_idle=True)
        self.live.slip_server_idle = lambda *_: dict(no_question=True, no_radio=False, no_urgent=False)
        value = self.view()
        self.assertFalse(value['practical_no_radio_without_pending'])
        self.assertFalse(value['practical_no_urgent_without_pending'])

    def test_two_pending_events_do_not_identify_a_sole_owner(self):
        self.live.radio.pending.clear()
        for index, kind in enumerate(('driving_learning', 'driving_result')):
            self.live.radio.emit('learned_technique', self.now, 'prepared',
                condition=(kind, 'our-token'), group='qa-'+str(index), ttl=3, cooldown=0)
        with patch.object(self.live.radio, 'valid', return_value=True):
            value = self.view()
        self.assertIsNone(value['sole_driving_token'])
        self.assertIsNone(value['sole_driving_result_token'])
        self.assertFalse(value['practical_no_radio'])


if __name__ == '__main__':
    unittest.main()
