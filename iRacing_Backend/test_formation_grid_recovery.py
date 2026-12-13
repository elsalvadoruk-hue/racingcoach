"""Stationary grid evidence before any confirmed parade-lap travel."""
import unittest

from live_formation import FormationBrief


# Session seconds, speed (m/s), lap fraction. Only this prefix is recorded.
FUJI = [
    (5.742, 4.649, .065491), (5.893, 5.412, .065588), (5.992, .193, .756722),
    (6.133, .060, .756731), (6.232, .219, .756721), (6.343, .152, .756724),
    (6.482, .099, .756718), (6.623, .116, .756713), (6.763, .141, .756717),
    (6.862, .156, .756709), (6.973, .171, .756713),
]
LENGTH = 4535.8


def rollout(start=7., grid=.756713):
    for i in range(21):
        yield start + .25 * i, min(1. + i, 10.), grid + (i * i / 8. if i < 10 else 2.5 * i - 12.5) / LENGTH


class FormationGridTests(unittest.TestCase):
    def setUp(self):
        self.brief = FormationBrief()
        self.facts = dict(track_length_m=LENGTH, race_min=45)
        self.calls = []

    def feed(self, rows, *, run='grid', output=True, **changes):
        for at, speed, pct in rows:
            sample = dict(session_state=3, session_time=at, speed_mps=speed, distance_pct=pct,
                          session_flags=0x10000000, on_track=True, on_pit_road=False, is_replay=False)
            sample.update(changes)
            self.assertIsNone(self.brief.step(sample, self.facts, run, at, allow_output=False))
            if output:
                call = self.brief.step(sample, self.facts, run, at)
                if call:
                    self.calls.append(call[0])

    def test_fuji_prefix_then_synthetic_rollout_matches_clean_start(self):
        self.feed(FUJI)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.brief.block_code, 'position_jump')
        self.assertEqual((self.brief.driven, self.brief.crossings), (0, 0))
        self.feed(rollout())
        self.assertEqual(self.calls, ['race'])
        self.assertEqual(self.brief.origin, list(rollout())[4][2])
        self.assertAlmostEqual(self.brief.span, 1 - self.brief.origin)
        recovered = self.brief.view()
        self.setUp()
        self.feed(FUJI[2:])
        self.feed(rollout())
        self.assertEqual(self.brief.view(), recovered)

    def test_held_scoring_is_not_grid_or_rollout_evidence(self):
        for index in (1, 2, 3):
            self.setUp()
            self.feed(FUJI[:index])
            self.feed(FUJI[index:], lmu_scoring_held=True)
            self.feed(rollout(), lmu_scoring_held=True)
            self.assertEqual(self.calls, [])
            self.assertEqual(self.brief.driven, 0.)
            self.assertIsNone(self.brief._grid_wait)
            if index == 3:
                self.assertTrue(self.brief.blocked)
            else:
                self.assertEqual(self.brief.last_at, None if index == 1 else FUJI[1][0])

    def test_restop_after_low_speed_jump_cannot_recover(self):
        self.feed(FUJI)
        self.feed([(7 + .25 * i, 4., .756713 + i / LENGTH) for i in range(21)])
        self.feed([(12.1, 0., .756713)])
        self.feed(rollout(12.2))
        self.assertEqual(self.calls, [])
        self.assertTrue(self.brief.blocked)

    def test_held_frames_cannot_generate_or_start_a_call_after_recovery(self):
        from race_radio import RaceRadio
        self.feed(FUJI)
        rows = list(rollout())
        self.feed(rows[:10])
        before = self.brief.driven
        self.feed(rows[10:], lmu_scoring_held=True)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.brief.driven, before)
        self.feed([(13., 10., rows[-1][2])])
        self.assertEqual(self.brief.block_code, 'source_gap')
        radio = RaceRadio()
        def observe(t, held):
            sample = dict(session_time=t, session_state=3, on_pit_road=False, on_track=True,
                          speed_mps=10., is_replay=False, session_flags=0, lmu_scoring_held=held)
            radio.ingest(sample, 'run', t, game='lmu')
        observe(1., False)
        radio.emit('formation_brief', 1., 'test', condition=('formation', None))
        key = radio.pending[-1]['id']
        self.assertIsNotNone(radio.get(key, 1.))
        observe(1.1, True)
        self.assertIsNone(radio.get(key, 1.1))

    def test_grid_distance_error_cannot_accumulate_per_frame(self):
        for distance, expected in [(1., []), (.12, ['race'])]:
            self.setUp()
            self.feed(FUJI)
            self.feed([(7 + .05 * i, 2.4, .756713 + i * distance / LENGTH) for i in range(41)])
            self.feed(rollout(9.1, .756713 + distance * 40 / LENGTH))
            self.assertEqual(self.calls, expected)

    def test_first_observation_after_held_scoring_must_fit_measured_travel(self):
        rows = list(rollout())
        for prefix in (FUJI[2:], FUJI):
            for distance in (2.5, 30.):
                self.setUp()
                self.feed(prefix)
                self.feed(rows[:5])
                pct = rows[4][2]
                self.feed([(8.25, 4.9, pct)], lmu_scoring_held=True)
                self.feed([(8.5, 5., pct + distance / LENGTH)])
                self.assertEqual(self.calls, [])
                self.assertAlmostEqual(self.brief.driven * LENGTH, 2.5 if distance == 2.5 else 0.)

    def test_reversing_grid_drift_cannot_recover_by_returning_to_anchor(self):
        self.feed(FUJI)
        self.feed([(7 + .05 * i, 2.4, .756713 - min(i, 80 - i) * .9 / LENGTH) for i in range(81)])
        self.feed(rollout(11.1, .756713))
        self.assertEqual(self.calls, [])
        self.assertTrue(self.brief.blocked)

    def test_single_meter_grid_drift_boundary_is_inclusive(self):
        for drift, expected in [(1., ['race']), (1.000001, [])]:
            self.setUp()
            self.feed(FUJI)
            self.feed([(7 + .05 * i, 2.4, .756713 + i * .12 / LENGTH) for i in range(41)])
            peak = .756713 + 4.8 / LENGTH
            self.feed([(9 + .125 * i, 2.4, peak - min(i, 8 - i) * drift / 4 / LENGTH)
                       for i in range(1, 9)])
            self.feed(rollout(10.1, peak))
            self.assertEqual(self.calls, expected)

    def test_zero_speed_and_busy_radio(self):
        self.feed(FUJI[:2])
        self.feed([(t, 0., .756713) for t, _, _ in FUJI[2:]])
        self.feed(rollout(), output=False)
        self.assertEqual(self.calls, [])
        self.feed([list(rollout())[-1]])
        self.assertEqual(self.calls, ['race'])

    def test_unsafe_or_missing_samples_cancel_pending_recovery(self):
        for changes in (dict(session_state=4), dict(session_state=2), dict(session_flags=0xc000),
                        dict(session_flags=4), dict(session_flags=0x80000000), dict(on_track=False),
                        dict(on_pit_road=True), dict(is_replay=True), dict(distance_pct=None),
                        dict(session_time=None), dict(session_time=5.), dict(speed_mps=None),
                        dict(distance_pct=.8), dict(speed_mps=2.)):
            with self.subTest(changes=changes):
                self.setUp()
                self.feed(FUJI[:4])
                self.feed(FUJI[4:5], **changes)
                self.feed(FUJI[5:])
                self.feed(rollout())
                self.assertEqual(self.calls, [])
                self.assertTrue(self.brief.blocked)

    def test_duplicate_or_sparse_stops_and_jump_at_rollout_are_not_evidence(self):
        for wait, rows in (([FUJI[2]] * 20, rollout(6.1)), (FUJI[2:4], rollout(9.)),
                           (FUJI[2:], rollout(10.)), (FUJI[2:], rollout(grid=.81))):
            self.setUp()
            self.feed(FUJI[:2] + wait)
            self.feed(rows)
            self.assertEqual(self.calls, [])
            self.assertTrue(self.brief.blocked)

    def test_progress_moving_jump_and_gap_are_permanent_vetoes(self):
        for extra in ([(5.94, 5.5, .06564)], [(5.94, 6., .75672)], [(5.94, 6., .4)]):
            self.setUp()
            self.feed(FUJI[:2] + extra + FUJI[2:])
            self.feed(rollout())
            self.assertEqual(self.calls, [])
            self.assertTrue(self.brief.blocked)
        self.setUp()
        self.feed([(1., 6., .065588), (5.893, 6., .065588)] + FUJI[2:])
        self.feed(rollout())
        self.assertEqual(self.calls, [])
        self.assertTrue(self.brief.blocked)

    def test_short_budget_and_new_run(self):
        self.feed([(5.893, 5.412, .4)])
        self.feed([(t, v, .99) for t, v, _ in FUJI[2:]])
        self.feed(rollout(grid=.99))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.brief.block_code, 'line_time_shortage')
        self.assertEqual(self.brief.crossings, 0)
        self.feed(rollout(), run='new')
        self.assertEqual(self.calls, ['race'])

    def test_gap_before_grid_is_a_veto_even_at_zero_speed(self):
        self.feed([(1., 5.412, .065588)])
        self.feed([(t, 0., pct) for t, _, pct in FUJI[2:]])
        self.feed(rollout())
        self.assertEqual(self.calls, [])
        self.assertEqual(self.brief.block_code, 'source_gap')

    def test_new_run_during_wait_cannot_inherit_the_jump_or_its_grid(self):
        self.feed(FUJI)
        self.feed([(7., 20., .3)], run='other')
        self.assertIsNone(self.brief.blocked)
        self.assertEqual(self.brief.origin, .3)
        self.assertEqual(self.brief.driven, 0.)

    def test_recovered_start_cannot_recover_a_second_jump(self):
        self.feed(FUJI)
        self.feed(list(rollout())[:5])
        self.assertIsNone(self.brief.blocked)
        self.feed([(8.1 + i / 5., .1, .4) for i in range(6)])
        self.feed(rollout(9.2, .4))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.brief.block_code, 'position_jump')

    def test_no_retry_after_green_or_fcy_while_rolling_out(self):
        for state, flags in ((4, 4), (4, 0xc000), (3, 0x4000), (3, 0x10)):
            with self.subTest(state=state, flags=flags):
                self.setUp()
                self.feed(FUJI)
                rows = list(rollout())
                self.feed(rows[:3])
                self.feed(rows[3:4], session_state=state, session_flags=flags)
                self.feed(rows[4:])
                self.assertEqual(self.calls, [])
                self.assertTrue(self.brief.blocked)
