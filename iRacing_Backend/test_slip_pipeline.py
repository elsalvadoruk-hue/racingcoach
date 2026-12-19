import copy
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from slip_actions import evaluate
from slip_history import SlipHistory, clean_pass, digest, RETENTION_S
from slip_runtime import SlipPipeline
from slip_feedback import SlipFeedbackReplay, FLAGS
from driving_service import DrivingLearningService


NOW = 2_000_000_000.


def passes(count=8):
    rows = []
    for lap in range(1, count+1):
        low = lap % 2 == 1
        row = dict(game='iracing', source='SYNTHETIC', method='body_rear_v1', phase='entry',
                   validity='VALID', lap=lap, start_s=NOW-1000+lap*10, end_s=NOW-995+lap*10,
                   checks={k: True for k in ('source_verified', 'origin_verified', 'geometry_verified',
                       'full_window', 'solo', 'undamaged', 'inputs_isolated', 'trajectory_verified')},
                   conditions=dict(fuel=40, temp=25, compound=0, wet=0), controls=dict(bb=50, abs=2, tc=2),
                   metrics=dict(time_s=10 if low else 10.4, time_error_s=.01, entry_speed=40,
                                end_speed=45, corrections=0, relifts=0, settling_s=.2,
                                brake_at_turnin=.1 if low else .3, peak_deg=3 if low else 4))
        for key in ('session', 'scope', 'corner', 'window', 'geometry', 'calibration', 'tyre_epoch', 'setup'):
            row[key] = digest(['fixture', key])
        rows.append(row)
    return rows


class SlipHistoryTests(unittest.TestCase):
    def test_numeric_allowlist_identity_and_null(self):
        row = passes()[0]
        row.update(name='PRIVATE', path='D:/private', raw=list(range(100)))
        row['metrics'].update(peak_deg=float('nan'), brake_at_turnin=True)
        cleaned = clean_pass(row)
        self.assertIsNone(cleaned['metrics']['peak_deg'])
        self.assertIsNone(cleaned['metrics']['brake_at_turnin'])
        self.assertNotIn('PRIVATE', json.dumps(cleaned, allow_nan=False))
        again = copy.deepcopy(row); again['path'] = 'different'
        self.assertEqual(cleaned['id'], clean_pass(again)['id'])
        self.assertIsNone(clean_pass(dict(row, lap=True)))
        self.assertIsNone(clean_pass(dict(row, start_s=float('inf'))))

    def test_duplicates_provisional_and_late_invalidation(self):
        h = SlipHistory(clock=lambda: NOW)
        row = passes()[0]
        self.assertTrue(h.update([dict(row, validity='PROVISIONAL')]*3))
        self.assertEqual(len(h.rows()), 1)
        self.assertTrue(h.update([row]))
        self.assertEqual(h.rows()[0]['validity'], 'VALID')
        self.assertTrue(h.update(invalidate_lap=(row['session'], row['lap'])))
        self.assertTrue(h.update([row]))
        self.assertEqual(h.rows()[0]['validity'], 'INVALID')

    def test_import_cannot_rewrite_a_pass(self):
        h = SlipHistory(clock=lambda: NOW)
        row = passes()[0]
        h.update([row]); row['metrics']['time_s'] = 9
        self.assertFalse(h.update([row]))
        self.assertEqual(h.status, 'PASS_CONFLICT')
        self.assertEqual(h.rows()[0]['metrics']['time_s'], 10)

    def test_invalidation_before_data_and_other_source_survives_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'history.json'
            row = passes()[0]
            h = SlipHistory(path, clock=lambda: NOW)
            self.assertTrue(h.update(invalidate_lap=(row['session'], row['lap'])))
            h = SlipHistory(path, clock=lambda: NOW)
            self.assertTrue(h.update([row, dict(row, source='IRACING_IBT')]))
            self.assertTrue(all(r['validity'] == 'INVALID' for r in h.rows()))

    def test_atomic_failure_preserves_file_and_memory(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'slip-history-v1.json'
            h = SlipHistory(path, clock=lambda: NOW)
            h.update(passes()[:4]); original = path.read_bytes()
            with patch.object(Path, 'replace', side_effect=PermissionError('locked')):
                self.assertFalse(h.update(passes()[4:]))
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(len(h.rows()), 4)
            self.assertEqual(list(Path(folder).glob('*.tmp')), [])

    def test_unknown_corrupt_oversize_not_overwritten_and_last_good_retained(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'history.json'
            h = SlipHistory(path, clock=lambda: NOW, max_bytes=5000)
            h.update(passes()[:1])
            for content in ('{"version":2,"rows":[]}', '{broken', 'x'*5001,
                            '{"version":1,"version":1,"rows":[]}', '{"version":1,"rows":[NaN]}'):
                path.write_text(content, encoding='utf-8')
                self.assertEqual(len(h.rows()), 1)
                self.assertFalse(h.update(passes()[1:2]))
                self.assertEqual(path.read_text('utf-8'), content)

    def test_removed_history_starts_empty_instead_of_resurrecting_old_models(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'history.json'
            p = SlipPipeline(path, clock=lambda: NOW)
            p.process(p.job(passes()))
            self.assertTrue(p.history.trials())
            path.unlink()
            self.assertEqual(p.history.rows(), [])
            self.assertEqual(p.history.trials(), [])

    def test_changed_or_removed_file_rejects_an_older_snapshot_commit(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'history.json'
            h = SlipHistory(path, clock=lambda: NOW); h.update(passes()[:4])
            snapshot = h.snapshot()
            other = SlipHistory(path, clock=lambda: NOW); other.update(passes()[4:])
            before = path.read_bytes()
            self.assertFalse(h.update(trials=[], expected_revision=snapshot['revision']))
            self.assertEqual(h.status, 'STORE_CHANGED')
            self.assertEqual(path.read_bytes(), before)
            snapshot = h.snapshot(); path.unlink()
            self.assertFalse(h.update(trials=[], expected_revision=snapshot['revision']))
            self.assertFalse(path.exists())

    def test_count_bytes_age_limits_and_no_timestamp_refresh(self):
        rows = passes(20)
        h = SlipHistory(clock=lambda: NOW, limit=5)
        self.assertTrue(h.update(rows)); self.assertEqual(len(h.rows()), 5)
        old = passes()[0]; old['start_s'] -= RETENTION_S; old['end_s'] -= RETENTION_S
        h.update([old]); self.assertNotIn(1, [r['lap'] for r in h.rows()])
        h.clock = lambda: NOW+RETENTION_S
        self.assertEqual(h.rows(), [])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'history.json'
            h = SlipHistory(path, clock=lambda: NOW, max_bytes=3500)
            self.assertTrue(h.update(rows)); self.assertLessEqual(path.stat().st_size, 3500)
            self.assertLess(len(h.rows()), 20)

    def test_summaries_do_not_double_count_sources_or_claim_complete(self):
        h = SlipHistory(clock=lambda: NOW)
        row = passes()[0]
        h.update([row, dict(row, source='IRACING_IBT')])
        self.assertEqual(len(h.rows()), 2)
        summary = h.summaries()[0]
        self.assertEqual(summary['count'], 1)
        self.assertEqual(summary['coverage'], 'RETAINED_PASSES_ONLY')

    def test_multiple_phases_are_one_physical_corner_pass(self):
        h = SlipHistory(clock=lambda: NOW)
        row = passes()[0]
        self.assertTrue(h.update([row, dict(row, phase='mid', validity='PROVISIONAL'),
                                 dict(row, phase='exit', start_s=row['start_s']+2, end_s=row['end_s']+2)]))
        self.assertEqual(len(h.rows()), 3)
        summary = h.summaries()[0]
        self.assertEqual(summary['count'], 1)
        self.assertEqual(summary['corners'][row['corner']]['valid'], 0)
        self.assertEqual(summary['start_s'], row['start_s'])
        self.assertEqual(summary['end_s'], row['end_s']+2)

    def test_session_and_corner_summary_caps(self):
        rows = passes(80)
        for row in rows: row['session'] = digest(['session', row['lap']])
        h = SlipHistory(clock=lambda: NOW); h.update(rows)
        self.assertEqual(len(h.summaries()), 50)
        h = SlipHistory(clock=lambda: NOW)
        rows = passes(80)
        for row in rows: row['corner'] = digest(['corner', row['lap']])
        h.update(rows)
        self.assertEqual(len(h.summaries()[0]['corners']), 64)


class SlipActionTests(unittest.TestCase):
    def test_discovery_then_later_independent_validation(self):
        rows = passes()
        candidate = evaluate(rows[:4], now=NOW)
        self.assertEqual(candidate['state'], 'CANDIDATE')
        trial = candidate['trial']
        result = evaluate(list(reversed(rows))+rows, trial, now=NOW)
        self.assertEqual(result['state'], 'CONFIRMED')
        self.assertEqual(result['trial']['id'], trial['id'])
        self.assertAlmostEqual(result['observed_gain_s'], .4)
        self.assertFalse(result['coaching_eligible'])
        self.assertFalse(result['causal'])
        self.assertIn('SYNTHETIC_EVIDENCE_ONLY', result['reason_codes'])

    def test_reverse_validation_is_terminal_and_never_reselected(self):
        rows = passes(12)
        trial = evaluate(rows[:4], now=NOW)['trial']
        for row in rows[4:8]:
            row['metrics']['time_s'] = 10.4 if row['lap'] % 2 else 10
        failed = evaluate(rows[:8], trial, now=NOW)
        self.assertEqual(failed['state'], 'INCONCLUSIVE')
        again = evaluate(rows, failed['trial'], now=NOW)
        self.assertEqual(again['state'], 'INCONCLUSIVE')
        self.assertEqual(again['trial']['validation_ids'], failed['trial']['validation_ids'])

    def test_future_laps_never_change_discovery_threshold(self):
        rows = passes()
        trial = evaluate(rows[:4], now=NOW)['trial']
        for row in rows[4:]:
            row['metrics']['brake_at_turnin'] = .9
        result = evaluate(rows, trial, now=NOW)
        self.assertEqual(result['state'], 'CANDIDATE')
        self.assertEqual(result['trial']['split'], trial['split'])

    def test_no_cross_split_laps_or_reused_pairs(self):
        rows = passes()
        trial = evaluate(rows[:4], now=NOW)['trial']
        for row in rows[4:]:
            row['lap'] -= 4
        result = evaluate(rows, trial, now=NOW)
        self.assertNotEqual(result['state'], 'CONFIRMED')
        self.assertNotEqual(evaluate(passes()[:3]*5, now=NOW)['state'], 'CONFIRMED')

    def test_degradation_and_error_margin_block_confirmation(self):
        for metric, value in (('end_speed', 44), ('corrections', 2), ('relifts', 2),
                              ('settling_s', .6), ('time_error_s', .5)):
            with self.subTest(metric=metric):
                rows = passes(); rows[4]['metrics'][metric] = value
                result = evaluate(rows, now=NOW)
                self.assertEqual(result['state'], 'INCONCLUSIVE')

    def test_unknown_safety_conditions_mixed_scopes_and_provisional_block(self):
        for field in ('solo', 'source_verified', 'origin_verified', 'geometry_verified',
                      'full_window', 'undamaged', 'inputs_isolated', 'trajectory_verified'):
            rows = passes()
            for row in rows: row['checks'][field] = False
            self.assertEqual(evaluate(rows, now=NOW)['state'], 'OBSERVATIONAL')
        for field in ('fuel', 'compound', 'wet'):
            rows = passes()
            for row in rows: row['conditions'][field] = None
            self.assertNotEqual(evaluate(rows, now=NOW)['state'], 'CONFIRMED')
        rows = passes(); rows[-1]['source'] = 'IRACING_IBT'
        self.assertEqual(evaluate(rows, now=NOW)['reason_codes'], ['CONDITIONS_CHANGED'])
        rows = passes()
        for row in rows: row['validity'] = 'PROVISIONAL'
        self.assertEqual(evaluate(rows, now=NOW)['state'], 'OBSERVATIONAL')

    def test_invalidated_or_expired_support_makes_model_stale(self):
        rows = passes(); trial = evaluate(rows, now=NOW)['trial']
        rows[0]['validity'] = 'INVALID'
        self.assertEqual(evaluate(rows, trial, now=NOW)['state'], 'STALE')
        self.assertEqual(evaluate(passes(), trial, now=NOW+RETENTION_S)['state'], 'STALE')

    def test_slip_values_are_never_action_features(self):
        rows = passes()
        for row in rows: row['metrics']['brake_at_turnin'] = .2
        self.assertEqual(evaluate(rows, now=NOW)['state'], 'OBSERVATIONAL')


class SlipPipelineTests(unittest.TestCase):
    def test_restart_keeps_frozen_protocol_and_invalid_lap_retracts_it(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'history.json'
            first = SlipPipeline(path, clock=lambda: NOW)
            first.process(first.job(passes()[:4]))
            trial = first.history.trials()[0]
            second = SlipPipeline(path, clock=lambda: NOW)
            second.process(second.job(passes()[4:]))
            model = second.view()['result']['models'][0]
            self.assertEqual(model['state'], 'CONFIRMED')
            self.assertEqual(model['trial']['id'], trial['id'])
            second.process(second.job(invalidate_lap=(passes()[0]['session'], 1)))
            self.assertEqual(second.view()['result']['models'][0]['state'], 'STALE')

    def test_old_generation_can_save_but_cannot_publish_current_result(self):
        pipeline = SlipPipeline(clock=lambda: NOW)
        old = pipeline.job(passes()); pipeline.reset(); pipeline.process(old)
        self.assertIsNone(pipeline.view()['result'])
        self.assertEqual(pipeline.view()['stale_results'], 1)
        self.assertEqual(len(pipeline.history.rows()), 8)

    def test_default_off_and_bounded_nonblocking_submit(self):
        service = DrivingLearningService()
        try:
            self.assertFalse(service.submit_slip_replay(passes()))
            self.assertIsNone(service.thread)
            service.slip_replay_enabled = True
            service.thread = threading.current_thread()  # Hold worker startup for deterministic capacity check.
            self.assertTrue(service.submit_slip_replay(passes()))
            self.assertFalse(service.submit_slip_replay(passes()))
            self.assertEqual(service.slip.dropped, 1)
            self.assertEqual(service.queue.qsize(), 0)
        finally:
            service.thread = None; service.close()

    def test_actual_existing_worker_processes_replay_and_isolates_errors(self):
        service = DrivingLearningService(slip_replay_enabled=True)
        service.slip.clock = service.slip.history.clock = lambda: NOW
        try:
            with patch.object(service.slip, 'process', side_effect=RuntimeError('fixture')):
                self.assertTrue(service.submit_slip_replay(passes()))
                service.slip_queue.join()
            self.assertEqual(service.slip.failure, 'SLIP_PROCESSING_FAILED')
            self.assertIsNone(service.failure)
            self.assertTrue(service.submit_slip_replay(passes()))
            service.slip_queue.join()
            self.assertEqual(service.slip.view()['result']['models'][0]['state'], 'CONFIRMED')
            self.assertTrue(service.thread.is_alive())
        finally:
            service.close()
        self.assertFalse(service.thread.is_alive())

    def test_slow_storage_and_reset_do_not_block_submit_or_publish_old_work(self):
        service = DrivingLearningService(slip_replay_enabled=True)
        service.slip.clock = service.slip.history.clock = lambda: NOW
        entered, release = threading.Event(), threading.Event()
        original = service.slip.history.update
        def slow(*args, **kwargs):
            entered.set()
            if not release.wait(3): raise RuntimeError('test timed out')
            return original(*args, **kwargs)
        try:
            with patch.object(service.slip.history, 'update', side_effect=slow):
                self.assertTrue(service.submit_slip_replay(passes()))
                self.assertTrue(entered.wait(2))
                service.reset()
                self.assertIsNone(service.slip.view()['result'])
                release.set(); service.slip_queue.join()
            self.assertEqual(service.slip.stale_results, 1)
            self.assertIsNone(service.slip.view()['result'])
        finally:
            release.set(); service.close()

    def test_existing_driving_queue_is_processed_first(self):
        from test_driving_observations import IDENTITY
        service = DrivingLearningService(slip_replay_enabled=True)
        order = []
        try:
            with patch('driving_service._fit_snapshot', side_effect=lambda rows: order.append('driving') or {}), \
                    patch.object(service.slip, 'process', side_effect=lambda job: order.append('slip')):
                # Admit both before the worker can select the next job.
                with service._jobs_ready:
                    service._submit((IDENTITY, 'run', 1, 1000, None, (), ()))
                    self.assertTrue(service.submit_slip_replay(passes()))
                service.queue.join(); service.slip_queue.join()
            self.assertEqual(order, ['driving', 'slip'])
        finally:
            service.close()


def context(**changes):
    return dict({k: True for k in FLAGS}, epoch=1, lap=1, reference_age_s=0,
                outside_corner=True, quiet_s=5, since_corner_s=5, next_input_s=8, **changes)


def event(**changes):
    value = dict(epoch=1, lap=1, pass_id='p1', model_id='m1', corner='T1', window='w1',
                 comparison='within', kind='card', exit_at=0, outcome_ready=True, delta_s=.2)
    value.update(changes)
    return value


class SlipFeedbackTests(unittest.TestCase):
    def test_card_duration_safety_interrupt_and_no_reappearance(self):
        policy = SlipFeedbackReplay(); c = context()
        self.assertTrue(policy.offer(event(), 5, c))
        shown = policy.tick(5, c)
        self.assertEqual(shown['until'], 8)
        self.assertFalse(shown['success_claim']); self.assertIsNone(shown['action'])
        c['quiet_inputs'] = False
        self.assertIsNone(policy.tick(6, c))
        c['quiet_inputs'] = True
        self.assertIsNone(policy.tick(7, c))
        self.assertFalse(policy.offer(event(), 7, c))

    def test_each_unknown_safety_flag_suppresses(self):
        for flag in FLAGS:
            policy = SlipFeedbackReplay(); c = context(); c[flag] = None
            self.assertTrue(policy.offer(event(), 5, c))
            self.assertIsNone(policy.tick(5, c), flag)

    def test_border_deadline_and_incomplete_outcome(self):
        p = SlipFeedbackReplay(); c = context()
        self.assertFalse(p.offer(event(kind='border'), .501, c))
        self.assertTrue(p.offer(event(kind='border'), .5, c))
        self.assertAlmostEqual(p.tick(.5, c)['until'], 2)
        p = SlipFeedbackReplay()
        self.assertFalse(p.offer(event(outcome_ready=False), 5, c))

    def test_limits_spacing_and_expiry(self):
        p = SlipFeedbackReplay(); c = context()
        for i in range(9): p.offer(event(corner=f'T{i}', pass_id=f'p{i}'), 5, c)
        self.assertEqual(len(p.pending), 8)
        self.assertEqual(p.dropped['QUEUE_DROPPED'], 1)
        self.assertIsNotNone(p.tick(5, c))
        self.assertIsNone(p.tick(8, c))
        self.assertIsNone(p.tick(19.999, c))
        self.assertIsNotNone(p.tick(20, c))
        self.assertIsNone(p.tick(23, c))
        self.assertIsNone(p.tick(30, c)); self.assertEqual(p.pending, [])

    def test_epoch_lap_rewind_and_same_corner_entry_clear(self):
        for change in ({'epoch': 2}, {'lap': 2}, {'entered_corner': 'T1'}):
            p = SlipFeedbackReplay(); c = context(); p.offer(event(), 5, c); p.tick(5, c)
            c.update(change); self.assertIsNone(p.tick(6, c))
        p = SlipFeedbackReplay(); c = context(); p.offer(event(), 5, c); p.tick(5, c)
        self.assertIsNone(p.tick(4, c))

    def test_card_timing_boundaries_and_unknown_reference(self):
        for key, value in (('quiet_s', 4.999), ('since_corner_s', 4.999), ('next_input_s', 7.999),
                           ('reference_age_s', 2.001), ('reference_age_s', None)):
            p = SlipFeedbackReplay(); c = context(); c[key] = value
            p.offer(event(), 5, c); self.assertIsNone(p.tick(5, c), key)

    def test_current_corner_and_stale_epoch_never_show_and_active_ttl_is_bounded(self):
        p = SlipFeedbackReplay(); c = context(); c['outside_corner'] = False
        p.offer(event(), 5, c); self.assertIsNone(p.tick(5, c))
        c['outside_corner'] = True
        self.assertEqual(p.tick(29, c)['until'], 30)
        self.assertIsNone(p.tick(30, c))
        c['epoch'] = 0
        self.assertFalse(p.offer(event(epoch=0), 31, c))


if __name__ == '__main__':
    unittest.main()
