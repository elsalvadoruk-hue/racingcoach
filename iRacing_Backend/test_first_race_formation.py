"""Synthetic race starts. No SDK instance, archive, audio or wall clock."""
import unittest
from types import SimpleNamespace

from live_formation import FormationBrief
from lmu_irsdk import LmuIrsdk


def lmu(phase, player):
    scoring = dict(session_type_code=10, session_phase=phase, individual_phase=player, primary_flag=0)
    adapter = SimpleNamespace()
    return LmuIrsdk._state(adapter, scoring), LmuIrsdk._flags(adapter, scoring)


class FirstRaceFormationTests(unittest.TestCase):
    def start(self, length=6019., phase=(3, 0)):
        self.brief = FormationBrief(5)
        self.facts = dict(track_length_m=length, race_min=45, fuel_l=55, track_temp_c=22)
        self.phase = phase
        self.calls = []

    def tick(self, at, metres, speed=25., run='first'):
        pct = None if metres is None else (metres / self.facts['track_length_m']) % 1
        sample = dict(session_state=self.phase[0], session_flags=self.phase[1], session_time=at,
                      distance_pct=pct, speed_mps=speed, on_track=True, on_pit_road=False, is_replay=False)
        # LiveReporting observes before the radio can grant an output slot.
        if self.phase[0] == 3:
            self.assertIsNone(self.brief.step(sample, {}, run, at, allow_output=False))
        call = self.brief.step(sample, self.facts, run, at)
        if call:
            self.calls.append((at, call[0]))

    def test_more_than_one_lap_including_first_crossing(self):
        for track, length, phase in [('Sebring', 5820.3, lmu(3, 3)), ('Watkins Glen', 5407., lmu(3, 3)),
                                     ('iRacing', 5407., (3, 0x10000000))]:
            with self.subTest(track=track):
                self.start(length, phase)
                for t in range(-4, 209):
                    if t == 100 and track != 'iRacing':
                        self.phase = lmu(5, 3)  # Another class has started.
                    self.tick(59.093 + t, t * length / 208, length / 208)
                self.phase = (4, 4) if track == 'iRacing' else lmu(5, 5)
                self.tick(267.752, 15.)
                names = [name for _, name in self.calls]
                self.assertEqual(len(names), 5)
                self.assertEqual(len(set(names)), 5)
                self.assertEqual((names[0], names[-1]), ('race', 'closing'))
                self.assertGreaterEqual(self.calls[0][0], 59.093)
                self.assertLess(self.calls[-1][0], 267.752)

    def test_small_backwards_correction_does_not_end_the_brief(self):
        self.start()
        for t, m in enumerate([600., 602.5, 605., 604.8]):
            self.tick(t / 10, m)
        for t in range(1, 13):
            self.tick(t, 600. + t * 25)
        self.assertEqual([name for _, name in self.calls], ['race'])

    def test_repeated_corrections_do_not_add_distance(self):
        self.start()
        for t, m in enumerate([600., 602.5, 605., 604.8, 605., 604.8, 605.]):
            self.tick(t / 10, m)
        self.assertLessEqual(self.brief.driven * 6019, 5.001)

    def test_shortage_then_crossing_obscured_for_one_sample(self):
        for position, speed in [(0., 3.), (0., 0.), (None, 6.)]:
            with self.subTest(position=position, speed=speed):
                self.start()
                self.tick(0, -9., 6.)
                self.tick(1, -3., 6.)
                self.tick(2, position, speed)
                self.assertEqual(self.calls, [])
                for t in range(3, 15):
                    self.tick(t, 3. + (t - 3) * 15, 15.)
                self.assertEqual([name for _, name in self.calls], ['race'])

    def test_late_join_has_no_time_before_green(self):
        self.start()
        self.tick(0, -35.)
        self.tick(1, -10.)
        self.phase = lmu(5, 5)
        self.tick(2, 15.)
        self.assertEqual(self.calls, [])

    def test_real_gap_or_jump_never_counts_as_a_crossing(self):
        for at, position, missing in [(5, 10., False), (2, 2000., False), (5, 10., True), (3, 2000., True)]:
            with self.subTest(at=at, position=position, missing=missing):
                self.start()
                self.tick(0, -35.)
                self.tick(1, -10.)
                before = self.brief.driven
                if missing:
                    self.tick(2, None)
                self.tick(at, position)
                self.assertLessEqual(self.brief.driven, before)
                self.assertLessEqual(self.brief.span, 1.)
                self.assertEqual(self.calls, [])

    def test_green_or_fcy_closes_this_run_even_if_parade_state_returns(self):
        for end in [lmu(5, 5), lmu(6, 3), (4, 0x80000000), (4, 0xC000)]:
            with self.subTest(end=end):
                self.start()
                for t in range(7):
                    self.tick(t, 600 + 25 * t)
                self.assertEqual([name for _, name in self.calls], ['race'])
                self.phase = end
                self.tick(7, 775.)
                self.assertFalse(self.brief.active)
                self.phase = (3, 0)
                for t in range(8, 40):
                    self.tick(t, 600 + 25 * t)
                self.assertEqual([name for _, name in self.calls], ['race'])
                for t in range(7):
                    self.tick(t, 600 + 25 * t, run='next')
                self.assertEqual([name for _, name in self.calls], ['race', 'race'])

    def test_slow_rolling_observes_line_without_speaking_until_speed_recovers(self):
        self.start(6000.)
        self.tick(0, -10., 7.)
        self.tick(1, -4., 6.)
        for t in range(2, 8):
            self.tick(t, (t-2)*4., 4.)
        self.assertEqual(self.brief.crossings, 1)
        self.assertFalse(self.calls)
        for t in range(8, 15):
            self.tick(t, 20. + 25.*(t-7))
        self.assertEqual([name for _, name in self.calls], ['race'])

    def test_position_jitter_across_start_cannot_repeat_a_crossing(self):
        self.start(6000.)
        for i, metres in enumerate([-6., -1., 1., -.1, 1., -.1, 2.]):
            self.tick(i/10, metres)
        self.assertEqual(self.brief.crossings, 1)
        self.assertAlmostEqual(self.brief.driven * 6000., 8.)
        self.assertEqual(self.brief.corrections, 2)
        self.assertEqual(self.brief.diagnostics()['queued'], 0)

    def test_lmu_anchor_correction_keeps_the_first_topic(self):
        adapter = SimpleNamespace(projected={})
        self.start(6000., lmu(3, 3))
        for tick in range(301):
            at = tick / 30
            anchor = (tick // 6) / 5
            metres = 600 + 25 * anchor - (1 if tick >= 6 else 0)
            distance = LmuIrsdk._project(adapter, 0, metres, 25., anchor, at, 6000., 'test')
            self.tick(at, distance)
        self.assertEqual(self.brief.corrections, 1)
        self.assertEqual([name for _, name in self.calls], ['race'])

    def test_health_does_not_mix_sessions_or_claim_delivery(self):
        from session_health import SessionHealthRecorder
        from threading import RLock
        self.start()
        self.tick(0, 600.)
        self.tick(1, 599.95)
        rows = []
        store = SimpleNamespace(record_session_health=lambda run, identity, event: rows.append(event))
        live = SimpleNamespace(lock=RLock(), run_id='first', state='CONNECTED', identity={'game':'lmu'},
                               formation=self.brief, samples=[{'wall_time':1.}],
                               radio=SimpleNamespace(metadata={'session_type':'Race'}))
        recorder = SessionHealthRecorder(live, store, 'test', clock=lambda:1.)
        recorder.run_once()
        self.assertEqual(rows[0]['formation']['corrections'], 1)
        self.assertEqual(rows[0]['formation']['queued'], 0)
        live.run_id = 'next'
        recorder.run_once()
        self.assertNotIn('formation', rows[1])

    def test_rejected_slow_jump_cannot_extend_the_budget_at_the_line(self):
        self.start(6000.)
        for tick, (metres, speed) in enumerate([(-120, 6.), (-4, 4.), (-1, 5.)]):
            self.tick(tick, metres, speed)
        self.phase = (4, 4)
        self.tick(3, 4.)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.brief.said, 0)
        self.assertEqual(self.brief.queued, 0)
