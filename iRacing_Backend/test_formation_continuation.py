"""The first line crossed on a parade lap is not necessarily its finish."""
import unittest

from live_formation import FormationBrief
from test_live_formation import FACTS, sample


class FormationContinuationTests(unittest.TestCase):
    def drive(self, *, gap=False):
        brief = FormationBrief(5)
        facts = {**FACTS, 'track_length_m': 5407.}
        calls = []
        for tick in range(221):
            at = tick if not gap or tick < 6 else tick+3
            pct = (.973 + tick/220) % 1
            found = brief.step(sample(pct, speed=25., session_time=at), facts, 'synthetic', at)
            if found:
                calls.append((tick, found[0]))
            if tick == 12:
                first_line = brief.view().copy()
        return brief, calls, first_line

    def test_parade_continues_after_first_line_and_keeps_later_topics(self):
        brief, calls, first_line = self.drive()
        self.assertFalse(first_line['completed'])
        self.assertGreater(first_line['segment_fraction'], 1.)
        self.assertGreaterEqual(len(calls), 3)
        self.assertEqual(calls[-1][1], 'closing')
        self.assertEqual(len({name for _, name in calls}), len(calls))
        self.assertLessEqual(len(calls), 5)

    def test_preline_time_shortage_can_recover_only_after_confirmed_continuation(self):
        brief = FormationBrief(3)
        facts = {**FACTS, 'track_length_m': 5407.}
        brief.step(sample(.998, session_time=0), facts, 'synthetic', 0)
        self.assertIsNone(brief.step(sample(.999, session_time=1), facts, 'synthetic', 1))
        self.assertIsNotNone(brief.blocked)
        brief.step(sample(.001, session_time=2), facts, 'synthetic', 2)
        self.assertIsNone(brief.blocked)
        self.assertEqual(brief.said, 0, 'A time-rejected topic was consumed')
        first = brief.step(sample(.03, session_time=3), facts, 'synthetic', 3)
        self.assertEqual(first[0], 'race')
        found = brief.step(sample(.1, session_time=30), facts, 'synthetic', 30)
        # Feed a separate contiguous example below; a real 28-second source gap
        # must remain a veto even if there was an earlier recovered line crossing.
        self.assertIsNone(found)
        self.assertIsNotNone(brief.blocked)

    def test_connection_gap_is_not_cleared_by_a_line_crossing(self):
        brief, calls, _ = self.drive(gap=True)
        self.assertIsNotNone(brief.blocked)
        self.assertLessEqual(len(calls), 1)

    def test_short_or_late_join_segment_is_not_extended_before_the_line(self):
        brief = FormationBrief(3)
        for tick in range(90):
            brief.step(sample(.9+tick*.001, speed=5., session_time=tick),
                       {**FACTS, 'track_length_m': 30000.}, 'synthetic', tick)
        self.assertAlmostEqual(brief.span, .1)

    def test_green_withdraws_the_formation_even_if_a_further_lap_was_possible(self):
        brief = FormationBrief(5)
        brief.step(sample(.98, session_time=0), FACTS, 'synthetic', 0)
        brief.step(sample(.001, session_time=1), FACTS, 'synthetic', 1)
        self.assertIsNone(brief.step(sample(.01, state=4, session_time=2), FACTS, 'synthetic', 2))
        self.assertFalse(brief.active)

    def test_observer_then_output_on_the_same_sample_extends_once(self):
        brief = FormationBrief(5)
        facts = {**FACTS, 'track_length_m': 5407.}
        brief.step(sample(.98, session_time=0), facts, 'synthetic', 0, allow_output=False)
        crossing = sample(.001, session_time=1)
        brief.step(crossing, facts, 'synthetic', 1, allow_output=False)
        span = brief.span
        first = brief.step(crossing, facts, 'synthetic', 1)
        self.assertEqual(brief.span, span)
        self.assertIsNone(brief.step(crossing, facts, 'synthetic', 1))
        self.assertLessEqual(brief.said, 1)

    def test_later_parade_laps_do_not_repeat_consumed_topics(self):
        brief = FormationBrief(5)
        calls = []
        for tick in range(601):
            found = brief.step(sample((.973+tick/220) % 1, session_time=tick),
                               {**FACTS, 'track_length_m': 5407.}, 'synthetic', tick)
            if found:
                calls.append(found[0])
        self.assertEqual(len(calls), 5)
        self.assertEqual(len(set(calls)), 5)
        self.assertGreater(brief.span, 2.)

    def test_next_run_does_not_retain_an_extended_or_blocked_plan(self):
        brief, _, _ = self.drive(gap=True)
        brief.step(sample(.4, session_time=0), FACTS, 'new-run', 0)
        self.assertAlmostEqual(brief.span, .6)
        self.assertIsNone(brief.blocked)
        self.assertEqual(brief.said, 0)

    def test_stop_and_reposition_cannot_fabricate_a_line_crossing(self):
        brief = FormationBrief(5)
        facts = {**FACTS, 'track_length_m': 1000.}
        brief.step(sample(.8, session_time=0), facts, 'synthetic', 0)
        brief.step(sample(.95, session_time=1), facts, 'synthetic', 1)
        self.assertIsNotNone(brief.blocked)
        brief.step(sample(.95, speed=0., session_time=2), facts, 'synthetic', 2)
        brief.step(sample(.7, session_time=3), facts, 'synthetic', 3)
        found = brief.step(sample(.76, session_time=4), facts, 'synthetic', 4)
        self.assertIsNone(found)
        self.assertAlmostEqual(brief.span, .2)
        self.assertIsNotNone(brief.blocked)

    def test_normal_stop_and_resume_keep_the_real_later_crossing(self):
        brief = FormationBrief(5)
        facts = {**FACTS, 'track_length_m': 5407.}
        calls = []
        for at, pct, speed in [(0,.973,25.),(1,.98,25.),(2,.98,0.),(3,.98,25.),(4,.001,25.)]:
            found = brief.step(sample(pct, speed=speed, session_time=at), facts, 'synthetic', at)
            if found:
                calls.append((at, found[0]))
        self.assertGreater(brief.span, 1.)
        self.assertAlmostEqual(brief.origin, .973)
        self.assertEqual(calls, [(4, 'race')])
        self.assertIsNone(brief.step(sample(.1, session_time=5), facts, 'synthetic', 5),
                          'The pause after the recovered call must still apply')


if __name__ == '__main__':
    unittest.main()
