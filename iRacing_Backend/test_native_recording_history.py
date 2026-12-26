import unittest
from unittest.mock import patch

import backend_api as api
import driver_results
import test_driver_history_metrics as fixtures
import test_driver_report as reports
import test_driver_journal as journals
import test_driver_results as results
from driver_history_summary import build_source_summary


class NativeRecordings(unittest.TestCase):
    def test_missing_replay_channel_for_native_occupied_ibt(self):
        item = fixtures.DriverHistoryMetricsTests().telemetry()
        item.channels.pop('IsReplayPlaying')
        item.channels['SessionNum'][:] = 2
        item.session_info = results.native_info()
        item.session_info['WeekendInfo']['TeamRacing'] = 1
        def observation():
            with patch('session_log_extras.recording_window', return_value=(1800000000., 1800000001.)):
                return build_source_summary(item, 'a' * 64)['observations'][0]
        obs = observation()
        self.assertEqual(obs['metrics']['laps'][0]['replay_status'], 'CONFIRMED_NON_REPLAY')
        self.assertEqual(obs['metrics']['driving']['status'], 'OBSERVED')
        self.assertNotIn('REPLAY_STATE_UNAVAILABLE', obs['coverage']['reasons'])
        item.channels['IsOnTrack'][4] = 0
        self.assertEqual(observation()['metrics']['laps'][0]['replay_status'], 'UNKNOWN')
        item.channels['IsReplayPlaying'] = [1] * 11
        self.assertFalse(build_source_summary(item, 'a' * 64)['observations'])

    def test_challenge_on_verified_laps_with_gaps_outside_laps(self):
        case = journals.DriverJournalTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.seed()
        case.choose()
        follow = reports.current_metrics(reports.facts('next', 'next', date='2026-10-27T12:30:00Z'))
        follow['observations'][0]['metrics']['driving'].update(
            status='PARTIAL', reason_codes=['NON_DRIVING_SAMPLES_EXCLUDED', 'SAMPLE_GAP'])
        case.history.record_source(follow)
        self.assertEqual(case.reconcile()['status'], 'ACHIEVED')

    def test_previous_missing_replay_evidence_is_refreshable(self):
        from driver_history_refresh import _stale_metrics
        self.assertTrue(_stale_metrics(dict(calculation_version='observed-metrics-v5',
            driving=dict(replay_status='UNKNOWN', reason_codes=['REPLAY_STATE_UNAVAILABLE']))))

    def test_ibt_finish_needs_own_track_evidence(self):
        item = results.telemetry(results.native_info(official=0))
        for occupied in (False, True):
            item.channels = dict(SessionNum=[2, 2], SessionState=[5, 6], IsOnTrack=[True, occupied])
            row, = driver_results.extract_recording_results(item, 'a' * 64)['results']
            self.assertEqual(row['finish_status'], 'FINISHED' if occupied else 'UNKNOWN')
            self.assertEqual(row['status'], 'OBSERVATION')

    def test_live_own_finish_only(self):
        info = results.native_info(official=0)
        sample = dict(session_num=2, is_replay=False, session_state=5)
        capture = api._driver_result_capture
        with patch.object(capture, '_thread', object()), patch.object(capture, '_pending', {}) as pending:
            with patch.object(api.live_telemetry.race_result, 'result', {'id':'run:finish', 'status':'FINISHED'}):
                for run in ('other', 'run'):
                    api.live_telemetry.result_observer(info, game='iracing', sample=sample, run_id=run)
                    batch, _ = driver_results._live_batch(**pending.popitem()[1])
                    if run == 'other':
                        self.assertIsNone(batch)
                    else:
                        self.assertIsNotNone(batch)
                        row, = batch['results']
                        self.assertEqual((row['finish_status'], row['status']), ('FINISHED', 'OBSERVATION'))

    def test_fuel_burn_allows_trend_but_mismatch_does_not(self):
        for offset, expected in ((2., 'IMPROVING'), (4., 'UNAVAILABLE')):
            with self.subTest(offset=offset):
                case = reports.DriverReportTests()
                case.setUp()
                self.addCleanup(case.doCleanups)
                for i in range(4):
                    payload = reports.current_metrics(reports.facts(str(i), str(i),
                        date=f'2026-10-{20+i}T10:00:00Z', lap_times=(100., 100.5, 99.5) if i < 2 else (98., 98.1, 97.9)))
                    for j, lap in enumerate(payload['observations'][0]['metrics']['laps']):
                        lap['conditions'].update(fuel_level_l=50.-2.6*j+(offset if i<2 else 0.),
                                                 track_temp_c=30.+.5*j, air_temp_c=21.+.1*i)
                    case.store.record_source(payload)
                pace = case.report()['pace']
                self.assertEqual(pace['trend'], expected, pace)
