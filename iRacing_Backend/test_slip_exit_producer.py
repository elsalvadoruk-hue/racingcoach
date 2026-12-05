"""Exit observations never masquerade as completed outcomes or live validation."""
from copy import deepcopy
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from slip_events import OUTCOME_METRICS, build_exit_feedback, clean_exit_observation
from slip_live_passes import analyze_live_pass
from slip_shadow import SlipShadow
from test_slip_live_passes import producer, sample, feed


def windows():
    value = producer()
    jobs, _, _ = feed(value, [sample(i, lap=1+i//400, pct=(i%400)/400) for i in range(801)])
    return value, [job for job in jobs if job.lap == 2]


class ExitProducerTests(unittest.TestCase):
    def test_exit_is_separate_provisional_actual_measurement_without_outcome(self):
        _, jobs = windows()
        result = analyze_live_pass(jobs[0])
        self.assertEqual(result['rows'], [])
        self.assertTrue(result['exit_rows'])
        self.assertLessEqual(len(result['exit_rows']), 3)
        for row in result['exit_rows']:
            self.assertEqual(clean_exit_observation(row), row)
            self.assertEqual(row['validity'], 'PROVISIONAL')
            self.assertTrue(row['corner_complete'])
            self.assertTrue(row['lap_valid_so_far'])
            self.assertFalse(row['checks']['full_window'])
            self.assertFalse(row['checks']['origin_verified'])
            self.assertFalse(row['checks']['geometry_verified'])
            self.assertTrue(all(row['metrics'][key] is None for key in OUTCOME_METRICS))
            self.assertEqual(row['metrics']['entry_speed'], 50.)
            self.assertEqual(row['end_s'], jobs[0].exit_at)
            self.assertGreater(row['start_s'], 1_700_000_000.)
            self.assertEqual(build_exit_feedback(row, [], epoch=1, exit_at=10)['status'], 'unavailable')
        self.assertIn('OUTCOME_NOT_COMPLETED', result['reason_codes'])
        self.assertNotIn('OUTCOME_WINDOW_PARTIAL', result['reason_codes'])
        self.assertFalse(result['live_enabled'])
        json.dumps(result, allow_nan=False)

    def test_outcome_keeps_result_time_and_does_not_repeat_exit_rows(self):
        _, jobs = windows()
        result = analyze_live_pass(jobs[1])
        self.assertTrue(result['rows'])
        self.assertEqual(result['exit_rows'], [])
        self.assertGreater(result['rows'][0]['metrics']['time_s'], 0)
        self.assertTrue(result['rows'][0]['checks']['full_window'])

    def test_first_partial_lap_and_unverified_boundaries_cannot_gain_exit_qualification(self):
        value = producer()
        jobs, _, _ = feed(value, [sample(i) for i in range(401)])
        result = analyze_live_pass(jobs[0])
        self.assertTrue(result['exit_rows'])
        self.assertTrue(all(not row['lap_valid_so_far'] for row in result['exit_rows']))
        result = analyze_live_pass(replace(jobs[0], boundaries_verified=False))
        self.assertTrue(all(not row['corner_complete'] for row in result['exit_rows']))

    def test_missing_or_reversed_wall_clock_is_not_inferred_from_native_time(self):
        _, jobs = windows()
        for kind in ('missing', 'reversed', 'jump'):
            frames = [dict(frame) for frame in jobs[0].frames]
            if kind == 'missing':
                for frame in frames: frame['occurred_at'] = None
            elif kind == 'reversed':
                frames[-1]['occurred_at'] = frames[0]['occurred_at']-1
            else:
                frames[-1]['occurred_at'] += 5
            result = analyze_live_pass(replace(jobs[0], frames=tuple(frames)))
            self.assertEqual(result['exit_rows'], [], kind)
            self.assertEqual(result['rows'], [])
            self.assertIn('OCCURRENCE_ANCHOR_MISSING', result['reason_codes'])

    def test_incomplete_corner_never_gets_exit_rows_and_incident_is_invalid(self):
        _, jobs = windows()
        job = jobs[0]
        result = analyze_live_pass(replace(job, frames=job.frames[len(job.frames)//2:]))
        self.assertEqual(result['exit_rows'], [])
        self.assertIn('CORNER_WINDOW_INCOMPLETE', result['reason_codes'])
        result = analyze_live_pass(replace(job, reason_codes=(*job.reason_codes, 'INCIDENT_INCREASE')))
        self.assertTrue(result['exit_rows'])
        self.assertTrue(all(row['validity'] == 'INVALID' and not row['lap_valid_so_far']
                            for row in result['exit_rows']))

    def test_unknown_entry_speed_stays_unknown(self):
        _, jobs = windows()
        frames = [dict(frame, verified_channels=tuple(name for name in frame['verified_channels'] if name != 'Speed'))
                  for frame in jobs[0].frames]
        result = analyze_live_pass(replace(jobs[0], frames=tuple(frames)))
        self.assertTrue(result['exit_rows'])
        self.assertTrue(all(row['metrics']['entry_speed'] is None for row in result['exit_rows']))

    def test_shadow_transports_exit_then_outcome_without_inserting_exit_into_history(self):
        value, jobs = windows()
        shadow = SlipShadow()
        def process(window, completed=()):
            job = shadow.job('run-live', dict(jobs=(window,), completed_laps=completed), {}, value.status())
            shadow.process(job)
        process(jobs[0], ((value.session,2),))
        self.assertEqual(shadow.view()['rows'], 0)
        self.assertTrue(shadow.publication['exit_rows'])
        self.assertEqual(shadow.publication['history'], ())
        self.assertTrue(all(row['validity'] == 'PROVISIONAL' for row in shadow.publication['exit_rows']))
        process(jobs[1])
        self.assertTrue(shadow.publication['rows'])
        self.assertEqual(shadow.publication['exit_rows'], ())
        self.assertTrue(all(row['validity'] == 'VALID' for row in shadow.publication['history']))

    def test_pause_invalidation_clears_exit_and_prevents_inflight_exit_reappearance(self):
        value, jobs = windows()
        shadow = SlipShadow()
        job = shadow.job('run-live', dict(jobs=(jobs[0],)), {}, value.status())
        shadow.process(job)
        self.assertTrue(shadow.publication['exit_rows'])
        shadow.job('run-live', dict(invalidate_laps=((value.session,2),)), {}, value.status())
        self.assertIsNone(shadow.publication)
        # A worker may already have captured the old job when pause invalidates.
        shadow.process(job)
        self.assertEqual(shadow.publication['exit_rows'], ())
        self.assertEqual(shadow.view()['rows'], 0)

    def test_publication_exit_count_is_bounded_and_bad_contract_is_rejected(self):
        value, jobs = windows()
        result = analyze_live_pass(jobs[0])
        row = result['exit_rows'][0]
        result['exit_rows'] = [deepcopy(row) for _ in range(10)]
        result['exit_rows'][0]['metrics']['time_s'] = 9.
        shadow = SlipShadow()
        job = shadow.job('run-live', dict(jobs=(jobs[0],)), {}, value.status())
        with patch('slip_shadow.analyze_live_pass', return_value=result): shadow.process(job)
        self.assertEqual(len(shadow.publication['exit_rows']), 2)
        self.assertEqual(shadow.view()['rows'], 0)

    def test_exit_window_cannot_insert_completed_rows_from_a_wrong_container(self):
        value, jobs = windows()
        result = analyze_live_pass(jobs[1])
        self.assertTrue(result['rows'])
        shadow = SlipShadow()
        job = shadow.job('run-live', dict(jobs=(jobs[0],), completed_laps=((value.session,2),)), {}, value.status())
        with patch('slip_shadow.analyze_live_pass', return_value=result): shadow.process(job)
        self.assertEqual(shadow.view()['rows'], 0)
        self.assertEqual(shadow.publication['rows'], ())
        self.assertEqual(shadow.publication['history'], ())

    def test_outcome_window_rejects_each_exit_marker_before_cleaning(self):
        value, jobs = windows()
        completed = analyze_live_pass(jobs[1])['rows'][0]
        for marker in ({'observation_kind':'exit'}, {'outcome_ready':False}):
            with self.subTest(marker=marker):
                shadow = SlipShadow()
                job = shadow.job('run-live', dict(jobs=(jobs[1],), completed_laps=((value.session,2),)), {}, value.status())
                with patch('slip_shadow.analyze_live_pass', return_value=dict(rows=[dict(completed,**marker)])):
                    shadow.process(job)
                self.assertEqual(shadow.view()['rows'], 0)
                self.assertEqual(shadow.publication['rows'], ())
                self.assertEqual(shadow.publication['history'], ())
        # The same completed row remains usable without an exit-only marker.
        shadow = SlipShadow()
        job = shadow.job('run-live', dict(jobs=(jobs[1],), completed_laps=((value.session,2),)), {}, value.status())
        with patch('slip_shadow.analyze_live_pass', return_value=dict(rows=[completed])):
            shadow.process(job)
        self.assertEqual(shadow.view()['rows'], 1)
        self.assertEqual(shadow.publication['history'][0]['validity'], 'VALID')


if __name__ == '__main__':
    unittest.main()
