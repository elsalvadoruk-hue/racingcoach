"""Unknown pit status waits; terminal sessions hand over to finish reporting."""
import unittest

import test_race_radio as fixtures


class DeferredLapPolicyTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.RaceRadioTests()
        self.f.setUp()
        self.f.tick(lap_completed=3, lap_last_s=103.)
        self.f.wait(2.2)
        self.event = next(e for e in self.f.events() if e.get('deferred_lap'))

    def deferred(self):
        return [e for e in self.f.events() if e.get('deferred_lap')]

    def test_unknown_pit_status_waits_then_same_unheard_candidate_can_resume(self):
        self.f.tick(on_pit_road=None)
        self.assertEqual(self.deferred(), [])
        self.assertIsNone(self.f.radio.get(self.event['id'], self.f.now))
        self.assertIsNotNone(self.f.radio.deferred_lap)
        self.f.tick(on_pit_road=False)
        self.assertEqual([e['id'] for e in self.deferred()], [self.event['id']])

    def test_unknown_pit_status_does_not_extend_the_original_expiry(self):
        self.f.tick(on_pit_road=None)
        self.f.wait(42.)
        self.f.tick(on_pit_road=False)
        self.assertEqual(self.deferred(), [])
        self.assertIsNone(self.f.radio.deferred_lap)

    def test_terminal_phase_cancels_old_lap_and_confirmed_finish_report_remains(self):
        self.f.tick(session_state=5, finish_status=1, session_flags=1)
        self.f.wait(3.2)
        self.assertEqual(self.deferred(), [])
        self.assertIsNone(self.f.radio.deferred_lap)
        self.assertIsNone(self.f.radio.get(self.event['id'], self.f.now))
        self.assertEqual(len([e for e in self.f.events() if e['key'] == 'race_result']), 1)
        self.f.tick(session_state=4, finish_status=None, session_flags=0)
        self.assertEqual(self.deferred(), [])


if __name__ == '__main__':
    unittest.main()
