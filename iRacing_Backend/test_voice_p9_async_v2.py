"""Real prepared-only reader, synthetic PCM, controlled clock, temporary store."""
import threading
import time
import types
import unittest
from unittest.mock import patch

import voice_coach
import test_voice_p9_p6 as fixtures
from test_straight_brief import sample


class AsyncBriefTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.PreparedAudioIntegrationTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.live, self.coach = self.f.live, self.f.coach
        clock = types.SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith('__')})
        clock.monotonic = lambda: self.f.now
        self.clock_patch = patch.object(voice_coach, 'time', clock)
        self.clock_patch.start(); self.addCleanup(self.clock_patch.stop)
        self.coach.fixed_audio.read_prepared = lambda role, text: fixtures.pcm(1.)
        self.coach.fixed_audio.cached = lambda *_: True
        self.live.BRIEF_REPEAT_S = {}
        self.groups = [['group1'], ['group2'], ['group3']]
        self.live._brief_options = lambda *_: ([('time', 'spotter', self.groups)], {})

    def drain(self):
        for _ in range(500):
            if not self.coach._brief_reader_running: return
            time.sleep(.002)
        self.fail('Reader did not drain')

    def pulse(self, dt=.1, window=12., **changes):
        self.f.now += dt
        s = sample(self.f.now, workload_in_s=window, corner_in_s=window, **changes)
        self.live.radio.latest, self.live.radio.last_sample = s, self.f.now
        self.live._brief_straight(s, self.f.now)
        self.drain()
        return next((e for e in self.live.radio.pending if e['key'] == 'straight_brief'), None)

    def completed(self, event):
        self.live.radio_delivery(event['id'], 'completed')
        self.live.radio.pending.clear()

    def test_all_groups_prepare_together_and_repeat_without_fixed_two_second_loss(self):
        self.assertIsNone(self.pulse())
        event = self.pulse()
        self.assertIsNotNone(event)
        self.assertEqual(event['speech_parts'], ['group1', 'group2', 'group3'])
        self.assertAlmostEqual(self.live._brief_attempts['_probe'], 100.1)
        self.completed(event)
        event = self.pulse(40.1)
        self.assertIsNotNone(event)
        self.assertEqual(event['speech_parts'], ['group1', 'group2', 'group3'])

    def test_two_group_required_label_number_and_short_window(self):
        self.groups = [['label', 'number'], ['optional']]
        self.assertIsNone(self.pulse(window=3.))
        event = self.pulse(window=3.)
        self.assertEqual(event['speech_parts'], ['label', 'number'])

    def test_new_numeric_fact_after_completion_is_rechecked_then_spoken_on_next_frame(self):
        self.groups = [['gap 3.4']]
        self.assertIsNone(self.pulse())
        self.groups = [['gap 3.3']]
        self.assertIsNone(self.pulse())
        event = self.pulse()
        self.assertIsNotNone(event)
        self.assertEqual(event['speech_text'], 'gap 3.3')

    def test_never_prepared_current_fact_remains_silent_with_bounded_work(self):
        for n in range(60):
            self.groups = [[f'new fact {n}']]
            self.assertIsNone(self.pulse())
        self.assertLessEqual(len(self.coach._brief_timings), 128)
        self.assertLessEqual(len(self.coach._brief_jobs), 64)
        self.assertNotIn('at', self.live._briefed)

    def test_completed_preparation_does_not_extend_shrinking_source_window(self):
        self.assertIsNone(self.pulse())
        self.assertIsNone(self.pulse(window=1.))
        self.assertNotIn('at', self.live._briefed)

    def test_source_age_safety_and_pack_change_during_pending_never_use_old_preparation(self):
        self.assertIsNone(self.pulse())
        self.coach.custom_packs.selections = {}
        self.assertIsNone(self.pulse())
        self.assertIsNone(self.pulse(brake=.5))
        self.assertIsNone(self.pulse(car_left_right=2))
        self.assertIsNone(self.pulse(session_flags=8))
        self.f.now += .1
        self.live.radio.last_sample = self.f.now - .6
        self.live._brief_straight(self.live.radio.latest, self.f.now)
        self.assertFalse(self.live.radio.pending)

    def test_async_closing_options_remain_silent_for_unqualified_evidence(self):
        from live_reporting import LiveReporting
        for change in ({'gap_trend': 'steady'}, {'gap_trend': 'opening'}, {'gap_trend': None},
                       {'gap_estimate_s': .9, 'gap_reportable': False},
                       {'gap_change_s_per_lap': -2.01}, {'gap_observations': 2}):
            self.live._briefed.clear(); self.live._brief_attempts.clear()
            car = dict(idx=7, on_pit_road=False, track_surface=3, rival_position_fresh=True,
                gap_reportable=True, gap_estimate_s=3., gap_evidence_valid=True, gap_trend='closing',
                gap_change_s_per_lap=-.5, gap_at_line_s=3., gap_observations=3, stint_laps=None)
            car.update(change)
            view = dict(active=True, ahead=None, behind=car, remaining_laps=None, own_stint_laps=None)
            self.live.pit_wall.view = lambda *_: view
            self.live.rival_sectors.compare = lambda *_: []
            self.live._brief_options = lambda s, ahead: LiveReporting._brief_options(self.live, s, ahead)
            event = self.pulse(2.1, session_time_remaining_s=None)
            if event is None: event = self.pulse(session_time_remaining_s=None)
            self.assertNotIn('lose_rate', self.live.radio.spoken_counts)
            self.assertNotIn('caught_in', self.live.radio.spoken_counts)
            self.assertNotIn('gap_behind_closing', self.live.radio.spoken_counts)
            if event: self.completed(event)

    def test_cache_is_not_refreshed_by_timers_and_actual_file_disappearance_is_rejected(self):
        import asyncio
        event = self.f.event()
        self.drain()
        revision = self.coach._brief_timing_revision
        self.f.now += 40.
        time.sleep(.01)
        self.assertEqual(self.coach._brief_timing_revision, revision)
        # A fresh window alone cannot preserve a vanished selected numeric clip.
        self.live.radio.latest = sample(self.f.now, workload_in_s=12., corner_in_s=12.)
        self.live.radio.last_sample = self.f.now
        event['expires_at'] = self.f.now + 4.
        self.coach.fixed_audio.cached = lambda role, text: text != 'number'
        result = asyncio.run(self.f.render(event['id']))
        self.assertIsNone(result['event'])
        self.assertTrue(result['missing_prepared_audio'])

    def test_missing_required_number_is_not_partial_but_optional_missing_can_be_omitted(self):
        def read(role, text):
            if text == 'missing': raise FileNotFoundError('fixture')
            return fixtures.pcm(1.)
        self.coach.fixed_audio.read_prepared = read
        self.groups = [['label', 'missing'], ['optional']]
        self.assertIsNone(self.pulse()); self.assertIsNone(self.pulse())
        self.groups = [['label'], ['missing']]
        event = self.pulse(2.)
        if event is None: event = self.pulse()
        self.assertEqual(event['speech_text'], 'label')

    def test_gap_only_rival_receipt_does_not_claim_unspoken_comparison(self):
        options = [('rival_behind', 'race', [[('brief_gap_behind', {'gap': 3.})],
                    [('rival_behind_slower_at', {'place': '1번 구간'}), ('by_slower', {'loss': .5})]])]
        self.live._brief_options = lambda *_: (options, {})
        self.assertIsNone(self.pulse(window=2.))
        event = self.pulse(window=2.)
        self.assertIsNotNone(event)
        self.completed(event)
        self.assertNotIn('rival_behind_told', self.live._briefed)
        self.assertNotIn('rival_behind_slower_at', self.live.radio.spoken_counts)

    def test_thread_start_failure_releases_running_and_recovers_after_backoff(self):
        with patch.object(threading.Thread, 'start', side_effect=RuntimeError('synthetic thread exhaustion')):
            try: result = self.coach.brief_audio_timing('spotter', ['label'])
            except RuntimeError: result = 'exception'
        self.assertIsNone(result)
        self.assertFalse(self.coach._brief_reader_running)
        self.f.now += 2.1
        self.coach.brief_audio_timing('spotter', ['label']); self.drain()
        self.assertEqual(self.coach.brief_audio_timing('spotter', ['label'])['part_seconds'], [1.])

    def test_generation_retains_identity_references_and_withdraws_ready_old_metadata(self):
        old = self.coach.custom_packs.selections
        first = self.coach.brief_audio_generation('spotter')
        self.coach.brief_audio_timing('spotter', ['label']); self.drain()
        self.coach.custom_packs.selections = dict(old)
        self.assertNotEqual(first, self.coach.brief_audio_generation('spotter'))
        self.assertIsNone(self.coach.brief_audio_timing('spotter', ['label']))
        self.drain()

    def test_actual_catch_keeps_prediction_and_defend_reports_only_current_gap_and_direction(self):
        from live_reporting import LiveReporting
        for side in ('ahead', 'behind'):
            self.live._briefed.clear(); self.live._brief_attempts.clear()
            car = dict(idx=7, class_id=1, class_position=3, on_pit_road=False, track_surface=3,
                rival_position_fresh=True, gap_reportable=True, gap_estimate_s=3., gap_evidence_valid=True,
                gap_trend='closing', gap_change_s_per_lap=-.5, gap_at_line_s=3., gap_observations=3, stint_laps=None)
            view = dict(active=True, ahead=None, behind=None, remaining_laps=None, own_stint_laps=None)
            view[side] = car
            self.live.pit_wall.view = lambda *_: view
            self.live.rival_sectors.compare = lambda *_: []
            self.live._brief_options = lambda s, ahead: LiveReporting._brief_options(self.live, s, ahead)
            event = self.pulse(session_time_remaining_s=None)
            if event is None: event = self.pulse(session_time_remaining_s=None)
            self.assertIsNotNone(event)
            if side == 'ahead':
                self.assertEqual(len(event.get('speech_parts', [])), 3, event['speech_text'])
                self.assertIn('catch_rate', self.live.radio.spoken_counts)
                self.assertIn('catch_in', self.live.radio.spoken_counts)
            else:
                self.assertEqual(event['speech_text'], '뒤차 3.0초. 가까워지고 있습니다.')
                self.assertIn('gap_behind_closing', self.live.radio.spoken_counts)
                self.assertNotIn('lose_rate', self.live.radio.spoken_counts)
                self.assertNotIn('caught_in', self.live.radio.spoken_counts)
            self.completed(event)


if __name__ == '__main__': unittest.main()
