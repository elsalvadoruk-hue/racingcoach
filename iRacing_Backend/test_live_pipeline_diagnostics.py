"""Receiver diagnostics distinguish simulation gaps, local waits and work cost."""
import unittest
import gc
import tempfile
import threading
from types import SimpleNamespace
import json
from pathlib import Path
from unittest.mock import patch

from live_pipeline_diagnostics import PipelineDiagnostics, source_fingerprint


class PipelineDiagnosticsTests(unittest.TestCase):
    def test_slow_read_log_includes_all_stages_and_does_not_repeat_each_frame(self):
        from live_telemetry import LiveTelemetry
        live = LiveTelemetry.__new__(LiveTelemetry)
        live.clock = lambda: 10.
        def read(_):
            live._read_marks = (1.02, 1.04, 1.06, 1.07, 1.19)
            return True
        live._read_tick = read
        with patch('live_telemetry.perf_counter', side_effect=[1., 1.2, 1., 1.2]), \
                patch('live_telemetry.logger') as log:
            self.assertTrue(live._tick(None))
            self.assertTrue(live._tick(None))
        log.warning.assert_called_once()
        fmt, *values = log.warning.call_args.args
        self.assertIn('ingest_ms=120.0 tail_ms=10.0', fmt % tuple(values))

    def test_wait_and_hold_are_separate_bounded_and_run_scoped(self):
        from live_telemetry import LiveTelemetry
        live = LiveTelemetry()
        live.ingest({'game':'iracing'}, {'session_time':1.})
        d = live.pipeline_diagnostics
        d.observe(live.run_id, 'iracing', 1., 10., 12., .01)
        with patch('live_telemetry.time.perf_counter', side_effect=[1., 1.7, 1.703]):
            live.spotter_link_health()
        d.observe_lock(live.run_id, 'iracing', 'health', .001, .001)
        snapshot = d.snapshot()
        self.assertEqual(snapshot['max_health_lock_wait_ms'], 700.)
        self.assertEqual(snapshot['max_health_lock_held_ms'], 3.)
        self.assertIn('max_ingest_lock_held_ms', snapshot)
        live.spotter_status(should_publish=lambda _: False)
        self.assertIn('max_spotter_lock_wait_ms', d.snapshot())
        d.observe('new', 'lmu', 2., 11., 13., .01)
        self.assertNotIn('max_health_lock_wait_ms', d.snapshot())
        d.observe_lock('new', 'lmu', 'health', .002, .001)
        self.assertEqual(d.snapshot()['max_health_lock_wait_ms'], 2.)
        self.assertEqual(snapshot['max_health_lock_wait_ms'], 700.)

    def test_current_formation_and_server_fixes_participate_in_disk_fingerprint(self):
        accessed = []
        def read(path):
            accessed.append(path.name)
            return b'synthetic source'
        source_fingerprint.cache_clear()
        try:
            with patch.object(Path, 'read_bytes', read):
                first = source_fingerprint()
                initial_reads = len(accessed)
                self.assertEqual(source_fingerprint(), first)
                self.assertEqual(len(accessed), initial_reads)
            self.assertTrue({'corner_controls.py', 'live_coaching.py', 'live_controls.py',
                             'control_recommendations.py', 'control_delivery.py', 'control_evidence.py',
                             'control_followup.py', 'control_maps.py', 'race_wheelspin.py', 'race_braking.py',
                             'telemetry_channels.py', 'lmu_frame.py', 'temerario_controls.py',
                             'driving_observations.py', 'race_engineer.py'}.issubset(accessed))
            self.assertTrue({'lmu_python_reader.py', 'lmu_irsdk.py', 'lmu_sdk_layout.py',
                             'voice_notes.py', 'live_reporting.py'}.issubset(accessed))
            self.assertTrue({'fuel_projection.py', 'field_timing.py', 'formation_archive.py', 'live_pit.py',
                             'tire_overlay_control.py', 'pressure_advice.py', 'recent_observations.py',
                             'history.py', 'weather_panel.py',
                             'timing_log.py', 'voice_alerts.py'}.issubset(accessed))
            self.assertTrue({'live_delay_probe.py', 'live_formation.py', 'radio_button_input.py', 'wheel_input.py', 'radio_buttons.py', 'asgi_watchdog.py',
                             'application_runtime.py', 'speech_shortcuts.py', 'speech_timing.py',
                             'speech_window_cache.py', 'local_speech.py', 'local_question_dialogue.py',
                             'radio_audio.py', 'spotter.py', 'number_splice.py', 'local_speech_worker.py',
                             'speech_input.py', 'speech_capture_diagnostics.py', 'game_sdk.py',
                             'driving_learning.py', 'driving_service.py', 'overlay_control.py',
                             'live_views.py', 'overlay_reference.py', 'slip_shadow.py',
                             'slip_vehicle_geometry.py', 'slip_live_passes.py', 'slip_practical.py', 'slip_angle.py',
                             'slip_practical_coaching.py',
                             'traffic_log.py', 'session_health.py'}.issubset(accessed))
        finally:
            source_fingerprint.cache_clear()

    def test_source_and_local_time_axes_are_separate_and_run_scoped(self):
        d = PipelineDiagnostics()
        d.observe('a', 'iracing', 10., 1000., 200., .004)
        d.observe('a', 'iracing', 10.05, 1000.1, 200.1, .007)
        view = d.snapshot()
        self.assertEqual(view['run_id'], 'a')
        self.assertAlmostEqual(view['source_gap_ms'], 50.)
        self.assertAlmostEqual(view['read_start_gap_ms'], 100.)
        self.assertEqual(view['read_elapsed_ms'], 7.)
        self.assertEqual(view['samples'], 2)
        d.observe('b', 'lmu', 2., 1001., 201., .002)
        view = d.snapshot()
        self.assertEqual(view['samples'], 1)
        self.assertIsNone(view['source_gap_ms'])
        self.assertIsNone(view['read_start_gap_ms'])

    def test_repeated_or_reversed_source_is_not_a_fabricated_positive_gap(self):
        d = PipelineDiagnostics()
        for source in (10., 10., 9.):
            d.observe('a', 'lmu', source, 1000., 200., .001)
        self.assertIsNone(d.snapshot()['source_gap_ms'])
        self.assertEqual(d.snapshot()['source_nonadvancing'], 2)

    def test_no_identifiers_other_than_bounded_run_and_game_or_unbounded_history(self):
        d = PipelineDiagnostics()
        self.assertIsNone(d.snapshot())
        for i in range(1000):
            d.observe('a', 'iracing', i/30, 1000.+i/30, 200.+i/30, .001)
        view = d.snapshot()
        self.assertEqual(view['samples'],1000)
        self.assertLess(len(str(view)),1100)
        self.assertNotIn('history',view)

    def test_extreme_durations_are_bounded_and_strict_json_safe(self):
        d=PipelineDiagnostics()
        d.observe('a','iracing',1e308,1e308,1e308,1e308)
        json.dumps(d.snapshot(),allow_nan=False)
        self.assertEqual(d.snapshot()['read_elapsed_ms'],604800000.)
        d.observe('a','iracing',None,1e308,1e308,1.)
        self.assertEqual(d.snapshot()['source_basis'],'unavailable_this_read')
        self.assertIsNone(d.snapshot()['source_gap_ms'])

    def test_slow_lmu_read_keeps_bounded_stage_peak_without_a_scheduled_gap(self):
        d = PipelineDiagnostics()
        d.observe('lmu-run', 'lmu', 10., 100., 200., .25,
                  read_stages={'total_ms': 250., 'header_ms': .8, 'hold_wait_ms': 120.,
                               'data_wait_ms': 100., 'copy_ms': 2., 'decode_ms': 20.,
                               'snapshot_ms': 4., 'adapter_ms': 3., 'timeout_stage': 'data'})
        snapshot = d.snapshot()
        self.assertEqual(snapshot['max_lmu_read_ms'], 250.)
        self.assertEqual(snapshot['lmu_read']['timeout_stage'], 'data')
        summary = d.pending_gaps()[0][1]
        self.assertEqual(summary['lmu_reads'][0]['stages']['hold_wait_ms'], 120.)
        self.assertEqual(summary['active'], [])

    def test_lmu_peak_uses_full_tick_and_keeps_timeout_totals(self):
        d = PipelineDiagnostics()
        d.observe_lock('lmu-run', 'lmu', 'ingest', .150, .010)
        d.observe('lmu-run', 'lmu', 10., 100., 200., .200,
                  read_stages={'total_ms': 120., 'header_ms': -1., 'timeout_stage': 'hold',
                               'hold_wait_ms': 120.})
        snapshot = d.snapshot()
        self.assertEqual(snapshot['lmu_read_stats']['hold_timeout_count'], 1)
        self.assertEqual(snapshot['lmu_read_stats']['hold_timeout_ms'], 120.)
        self.assertEqual(snapshot['lmu_read']['total_ms'], 120.)
        row = d.pending_gaps()[0][1]['lmu_reads'][0]
        self.assertEqual(row['read_elapsed_ms'], 200.)
        self.assertEqual(row['ingest_wait_ms'], 150.)
        self.assertNotIn('header_ms', row['stages'])

    def test_slow_sdk_and_ingest_have_independent_bounded_peaks(self):
        d = PipelineDiagnostics()
        d.observe('r', 'lmu', None, 1., 1., .310, read_stages={'total_ms': 300., 'decode_ms': 280.})
        original = d.pending_gaps()[0][1]
        for i in range(3):
            d.observe('r', 'lmu', None, 2. + i, 2. + i, .500, read_stages={'total_ms': 101. + i})
        d.gaps_saved('r', original)
        current = d.pending_gaps()[0][1]
        self.assertEqual([r['sample'] for r in current['lmu_reads']], [2, 3, 4])
        self.assertEqual([r['read_ms'] for r in current['lmu_source_reads']], [300., 103., 102.])
        self.assertEqual(current['lmu_source_reads'][0]['stages']['decode_ms'], 280.)
        self.assertEqual(len(original['lmu_reads']), 1)
        d.gaps_saved('r', current)
        d.observe('r', 'lmu', None, 5., 5., .250, read_stages={'total_ms': 20.})
        self.assertEqual(d.pending_gaps(), [])
        d.observe('r', 'lmu', None, 6., 6., .010)
        self.assertNotIn('lmu_read', d.snapshot())
        self.assertEqual(d.snapshot()['max_lmu_read_ms'], 300.)

    def test_lmu_fast_source_keeps_slow_ingest_and_counts_short_wait_failures_per_run(self):
        d = PipelineDiagnostics()
        d.observe_lock('r', 'lmu', 'ingest', .170, .005)
        d.observe('r', 'lmu', 1., 1., 1., .200, read_stages={'total_ms': 20.})
        summary = d.pending_gaps()[0][1]
        self.assertEqual(summary['lmu_reads'][0]['ingest_wait_ms'], 170.)
        self.assertFalse(summary.get('lmu_source_reads'))
        for i, stages in enumerate([{'wait_error_stage': 'data', 'data_wait_ms': 3.},
                                    {'timeout_stage': 'data', 'data_wait_ms': 10.},
                                    {'copy_busy': True, 'copy_ms': 1.}]):
            d.observe('r', 'lmu', None, 2. + i, 2. + i, .020, read_stages=stages)
        stats = d.snapshot()['lmu_read_stats']
        for name, ms in [('wait_error', 3.), ('data_timeout', 10.), ('copy_busy', 1.)]:
            self.assertEqual((stats[name + '_count'], stats[name + '_ms']), (1, ms))
        d.observe('next', 'lmu', None, 6., 6., .010)
        self.assertFalse(any(d.snapshot()['lmu_read_stats'].values()))
        d.observe('next', 'iracing', None, 7., 7., .010)
        self.assertFalse(any('lmu' in key for key in d.snapshot()))


class SessionTreeTests(unittest.TestCase):
    def test_scope_and_restoration(self):
        import game_sdk
        seen = []
        class SDK:
            game = 'iracing'
            def __getitem__(self, key):
                seen.append((game_sdk.reader_section(), gc.get_threshold(), gc.isenabled()))
                if key == 'DriverInfo':
                    raise ValueError('synthetic parse')
                return value

        auto, value = game_sdk.AutoGameSdk([]), {}
        auto.active = SDK()
        old = gc.get_threshold()
        try:
            gc.set_threshold(700, 10, 10)
            with patch.object(game_sdk, '_tune_yaml', True), patch.object(game_sdk.gc, 'isenabled', return_value=True):
                self.assertIs(auto['SessionInfo'], value)
                for section in ('WeekendInfo', 'CarSetup'):
                    self.assertIs(auto[section], value)
                    self.assertEqual(seen.pop(), (section, (16384, 10, 10), True))
                self.assertEqual(gc.get_threshold(), (700, 10, 10))
                with self.assertRaises(ValueError):
                    auto['DriverInfo']
                self.assertIsNone(game_sdk.reader_section())
                self.assertEqual(gc.get_threshold(), (700, 10, 10))
                auto['Speed']
                auto.active.game = 'lmu'
                auto['SessionInfo']
                self.assertEqual(seen, [('SessionInfo', (16384,10,10), True), ('DriverInfo', (16384,10,10), True),
                                        (None, (700,10,10), True), (None, (700,10,10), True)])
                auto.active.game = 'iracing'
                gc.set_threshold(8192, 8, 9)
                auto['SessionInfo']
                self.assertEqual(seen[-1][1], (8192,8,9))
                self.assertEqual(gc.get_threshold(), (8192,8,9))
        finally:
            gc.set_threshold(*old)

    def test_nested_reader_and_external_threshold_change(self):
        import game_sdk
        class SDK:
            def __getitem__(self, key):
                if key == 'DriverInfo':
                    nested = auto['SessionInfo']
                    return nested, game_sdk.reader_section()
                gc.set_threshold(789, 12, 13)
                return game_sdk.reader_section()
        auto = game_sdk.AutoGameSdk([])
        auto.active = SDK()
        old = gc.get_threshold()
        try:
            gc.set_threshold(700, 10, 10)
            with patch.object(game_sdk, '_tune_yaml', True):
                self.assertEqual(auto['DriverInfo'], ('SessionInfo', 'DriverInfo'))
                self.assertEqual(gc.get_threshold(), (789,12,13))
        finally:
            gc.set_threshold(*old)

    def test_worker_breakdown_is_bounded_and_included_in_other_thread(self):
        from live_pipeline_diagnostics import GCWindow, worker_task
        w, d = GCWindow(), PipelineDiagnostics()
        d.observe('run', 'iracing', 1., 100., 1., .04, gc_window=w)
        def collect(task):
            worker_task.name = task
            w('start', {'generation': 2})
            worker_task.name = None
            w('stop', {'generation': 2})
        def worker():
            for task in ('driving_learning', 'slip_learning', 'private', 'overlay'):
                collect(task)
        t = threading.Thread(target=worker)
        t.start()
        t.join(2)
        collect('overlay')
        self.assertEqual([e[-1] for e in w.events],
                         ['driving_learning', 'slip_learning', 'other_thread', 'overlay', 'reader_other'])
        d.observe('run', 'iracing', 2., 101., 2., .01, gc_window=w)
        result = d.full_gc_summary()
        self.assertEqual(result['other_thread'], 4)
        self.assertEqual(result['reader_other'], 1)
        self.assertEqual(result['other_thread_tasks'], dict(driving_learning=1, slip_learning=1, overlay=1))
        self.assertNotIn('private', json.dumps(result, allow_nan=False))
        d.observe('next', 'iracing', 3., 102., 3., .01, gc_window=w)
        self.assertFalse(any(d.full_gc_summary().values()))

    def test_gc_start_classifies_only_fixed_work_and_keeps_original_totals(self):
        from types import FunctionType
        from live_pipeline_diagnostics import GCWindow
        w, d = GCWindow(), PipelineDiagnostics()
        d.observe('run', 'iracing', 1., 100., 1., .04, gc_window=w)

        def at_start(window):
            window('start', {'generation': 2})

        tasks = {'tire_reader.pressure_advice': 'tire_advice',
                 'tire_reader.history': 'tire_history', 'tire_overlay_control': 'tire_overlay',
                 'formation_archive': 'formation_history', 'session_health': 'session_health',
                 'traffic_log': 'traffic_log', 'timing_log': 'timing_log',
                 'fastapi.routing': 'asgi', 'voice_coach': 'radio',
                 'unknown_module': 'other_thread', 'private-driver-name': 'other_thread'}

        def worker():
            for module in tasks:
                FunctionType(at_start.__code__, {'__name__': module})(w)
                w('stop', {'generation': 2})
        t = threading.Thread(target=worker, name='private-thread-name')
        t.start()
        t.join(2)
        self.assertEqual([e[-1] for e in w.events], list(tasks.values()))
        d.observe('run', 'iracing', 2., 101., 2., .01, gc_window=w)
        result = d.full_gc_summary()
        self.assertEqual(result['other_thread'], len(tasks))
        self.assertEqual(sum(result['other_thread_tasks'].values()), len(tasks)-2)
        self.assertNotIn('private', json.dumps(result))
        self.assertNotIn('private', str(w.events))

    def test_gc_module_probe_is_bounded_optional_and_skips_generations_zero_and_one(self):
        from live_pipeline_diagnostics import GCWindow
        w = GCWindow()
        w.reader = -1
        with patch('live_pipeline_diagnostics._module_at', return_value='private') as check:
            for generation in (0, 1):
                w('start', {'generation': generation})
                w('stop', {'generation': generation})
            check.assert_not_called()
            w('start', {'generation': 2})
            w('stop', {'generation': 2})
            self.assertLessEqual(check.call_count, 24)
        with patch('live_pipeline_diagnostics._module_at', side_effect=RuntimeError('unavailable')):
            w('start', {'generation': 2})
            w('stop', {'generation': 2})
        self.assertEqual([e[-1] for e in w.events], [None, None, 'other_thread', 'other_thread'])
        self.assertEqual(w.full[3], 2)

    def test_completed_totals_and_site_are_separate_from_radio_snapshots(self):
        from live_pipeline_diagnostics import GCWindow, ReadWait
        from game_sdk import AutoGameSdk
        from session_health import SessionHealthRecorder
        from unittest.mock import Mock
        w, d = GCWindow(), PipelineDiagnostics()
        def pair():
            w('start', {'generation': 2})
            w('stop', {'generation': 2})
        class SDK:
            def __getitem__(self, key):
                pair()
        auto = AutoGameSdk([])
        auto.active = SDK()
        d.observe('run', 'iracing', 1., 100., 1., .04, gc_window=w)
        with patch('live_pipeline_diagnostics.perf_counter', side_effect=[1.,1.01,1.01,1.03,1.03,1.04,1.06,1.26]):
            auto['SessionInfo']
            auto['DriverInfo']
            pair()
            t = threading.Thread(target=pair)
            t.start()
            t.join(2)
        d.observe('run', 'iracing', 1.3, 100.3, 1.3, .01, gc_window=w,
                  wait=ReadWait(1.04, .02, 1.05, 1.28, .01, w))
        self.assertEqual(d.pending_gaps()[0][1]['active'][0]['longest_gen2_start'], 'other_thread')
        live = SimpleNamespace(lock=threading.RLock(), run_id='run', state='CONNECTED', identity={},
            radio=SimpleNamespace(metadata={}), samples=[dict(wall_time=100.)], pipeline_diagnostics=d)
        store = Mock()
        self.assertTrue(SessionHealthRecorder(live, store, 'test', clock=lambda:100.).run_once())
        event = store.record_session_health.call_args.args[2]
        self.assertEqual(event['gen2_since_first_read'], dict(DriverInfo=1, SessionInfo=1,
            reader_other=1, other_thread=1, total_ms=240.))
        self.assertNotIn('gen2_since_first_read', d.snapshot())
        d.observe('next', 'iracing', 2., 101., 2., .01, gc_window=w)
        self.assertFalse(any(d.full_gc_summary().values()))
        w('start', {})
        d.observe('next', 'iracing', 3., 102., 3., .01, gc_window=w)
        self.assertIsNone(d.full_gc_summary())


class ReadGapTests(unittest.TestCase):
    def collect(self, game='iracing', costs=(.005, .006, .003), late=.2,
                poll=.09, second_run='trial', missing=False, fail=None):
        from live_telemetry import LiveTelemetry
        from test_live_sampling_deadlines import SyntheticClock, SyntheticStop
        clock = SyntheticClock()
        stop = SyntheticStop(clock)
        sdk = SimpleNamespace(game=game, shutdown=lambda: None)
        live = LiveTelemetry.__new__(LiveTelemetry)
        live.sdk_factory = lambda: sdk
        live.stop_event = stop
        live.clock = lambda: clock.now + 5000
        live.lock = threading.RLock()
        live.state, live.game, live.run_id = 'CONNECTED', game, 'trial'
        live.pipeline_diagnostics = PipelineDiagnostics()
        live._logged_failure = -1e9
        live._reset_live = lambda _: None
        live.drive_lifecycle = SimpleNamespace(observe_unknown=lambda: None)
        wait = stop.wait
        starts = []

        def delayed(seconds):
            wait(seconds)
            if len(starts) == 1:
                clock.now += late

        def hotkey():
            if len(starts) == 1:
                clock.now += poll

        def read(_sdk):
            index = len(starts)
            starts.append(clock.now)
            clock.now += costs[index]
            if index == 1:
                live.run_id = second_run
                if fail == 'error':
                    raise ValueError('synthetic')
                if fail:
                    return False if fail == 'startup' else None
            if len(starts) == len(costs):
                stop.stopped = True
            live.samples = [] if missing and index == 1 else [
                dict(run_id=live.run_id, wall_time=live.clock(), session_time=2 + index*.04)]
            return True

        live._read_tick, live._poll_hotkey, stop.wait = read, hotkey, delayed
        callbacks = list(gc.callbacks)
        with patch('live_telemetry.time.monotonic', clock.monotonic), \
             patch('live_telemetry.perf_counter', lambda: clock.now + 10000), \
             patch('live_telemetry._sample_sleep', delayed), \
             patch('live_telemetry.logger'):
            live._loop()
        self.assertEqual(callbacks, gc.callbacks)
        self.assertEqual(len(starts), len(costs))
        return live

    def test_previous_read_and_wake_in_both_games(self):
        for game in ('iracing', 'lmu'):
            live = self.collect(game=game, costs=(.005, .188, .003))
            d = live.pipeline_diagnostics
            summary = d.pending_gaps()[0][1]
            pair = summary['active'][0]
            for key, value in dict(sample=2, gap_ms=323.333, previous_read_ms=5.,
                    previous_source_s=2., source_s=2.04, wait_requested_ms=28.333,
                    wait_actual_ms=228.333, wait_overrun_ms=200., poll_ms=90., after_wait_ms=90.).items():
                self.assertEqual(pair[key], value, key)
            self.assertEqual(d.snapshot()['max_read_elapsed_ms'], 188.)
            self.assertNotIn('active', d.snapshot())
            json.dumps(summary, allow_nan=False)

    def test_no_pair_across_restart_or_backoff_or_normal_wait(self):
        for kwargs in (dict(second_run='other'), dict(fail='startup'), dict(fail='disconnect'),
                       dict(fail='error'), dict(late=0., poll=0.)):
            with self.subTest(kwargs=kwargs):
                self.assertFalse(self.collect(**kwargs).pipeline_diagnostics.pending_gaps())

    def test_missing_source_does_not_displace_active(self):
        d = self.collect(missing=True, costs=(.005, .006, .19, .003)).pipeline_diagnostics
        summary = d.pending_gaps()[0][1]
        self.assertIsNone(summary['unavailable']['source_s'])
        self.assertEqual(summary['active'][0]['sample'], 4)

    def test_gc_intersections_are_clipped_and_bounded(self):
        from live_pipeline_diagnostics import GCWindow
        window = GCWindow()
        with patch('live_pipeline_diagnostics.perf_counter', side_effect=[1., 1.05, 1.15, 1.4]):
            for generation in (0, 2):
                window('start', {'generation': generation})
                window('stop', {'generation': generation})
        self.assertEqual(window.overlap(1.02, 1.2), [30., 0., 50.])
        self.assertEqual(window.overlap(2., 3.), [0., 0., 0.])
        with patch('live_pipeline_diagnostics.perf_counter', return_value=2.):
            for _ in range(200):
                window('start', {'generation': 1})
                window('stop', {'generation': 1})
        self.assertIsNone(window.overlap(1., 3.))

    def test_bounded_peaks_and_stale_acknowledgement(self):
        from live_pipeline_diagnostics import ReadWait, GCWindow
        d = PipelineDiagnostics()
        now = 10.
        gc_window = GCWindow()
        d.observe_lock('a', 'iracing', 'ingest', .001, .002)
        d.observe('a', 'iracing', 1., 100., now, .01, lock_wait=.003)
        for n, gap in enumerate((.328, .125, .198, .203, .08)):
            wait = ReadWait(now+.012, .02, now+.013, now+gap-.01, .008, gc_window)
            now += gap
            d.observe('a', 'iracing', 1.+n, 100.+now, now, .01, wait=wait)
            if not n:
                old = d.pending_gaps()[0][1]
        d.gaps_saved('a', old)
        self.assertEqual(len(old['active']), 1)
        latest = d.pending_gaps()[0][1]
        self.assertEqual([r['gap_ms'] for r in latest['active']], [328., 203., 198.])
        row = latest['active'][0]
        self.assertEqual(row['previous_ingest_wait_ms'], 1.)
        self.assertEqual(row['previous_ingest_held_ms'], 2.)
        self.assertEqual(row['previous_diagnostic_lock_wait_ms'], 3.)
        self.assertAlmostEqual(row['gap_ms'], sum(row[k] for k in
            ('previous_read_ms', 'diagnostic_tail_ms', 'before_wait_ms', 'wait_actual_ms', 'after_wait_ms')))
        self.assertLess(len(json.dumps(latest, allow_nan=False)), 4096)
        d.gaps_saved('a', latest)
        d.observe('a', 'lmu', 1., 120., now+1., .01, wait=wait)
        self.assertFalse(d.pending_gaps())

    def test_gc_in_wait_does_not_necessarily_delay_wake(self):
        from live_pipeline_diagnostics import GCWindow, ReadWait
        window = GCWindow()
        with patch('live_pipeline_diagnostics.perf_counter', side_effect=[1.015, 1.025, 1.035, 1.095]):
            for generation in (0, 2):
                window('start', {'generation': generation})
                window('stop', {'generation': generation})
        d = PipelineDiagnostics()
        d.observe('a', 'iracing', 12., 100., 1., .002)
        d.observe('a', 'iracing', 12.2, 100.2, 1.2, .002,
                  wait=ReadWait(1.005, .03, 1.01, 1.1, .001, window))
        row = d.pending_gaps()[0][1]['active'][0]
        self.assertEqual(row['gc_during_wait_ms'], [10., 0., 60.])
        self.assertEqual(row['gc_overrun_ms'], [0., 0., 55.])

    def test_delayed_wake_uses_only_overrun_and_rechecks_open_right_edge(self):
        from live_pipeline_diagnostics import GCWindow, ReadWait
        from unittest.mock import Mock
        probe = Mock()
        probe.measure.side_effect = [{'pattern':'unknown'}, {'pattern':'both_also'}]
        d = PipelineDiagnostics()
        d.observe('a', 'iracing', 1., 10., 1., .01, cpu=(1., .1), probe=probe)
        wait = ReadWait(1.012, .02, 1.015, 1.8, .002, GCWindow(), (1.01, .11), (1.51, .11))
        d.observe('a', 'iracing', 1.8, 10.81, 1.81, .01, wait=wait, cpu=(1.53, .12), probe=probe)
        old = d.pending_gaps()[0][1]
        row = old['active'][0]
        self.assertEqual(row['cpu_ms'], dict(gap=[530.,20.], before_wait=[10.,10.], wait=[500.,0.]))
        self.assertEqual(row['pulses']['scope'], 'wait_overrun')
        self.assertAlmostEqual(probe.measure.call_args.args[0], 1.035)
        self.assertEqual(probe.measure.call_args.args[1], 1.8)
        d.observe('a', 'iracing', 1.9, 10.91, 1.91, .01, probe=probe)
        d.gaps_saved('a', old)
        self.assertEqual(row['pulses']['pattern'], 'unknown')
        self.assertEqual(d.pending_gaps()[0][1]['active'][0]['pulses']['pattern'], 'both_also')
        self.assertNotIn('pulses', d.snapshot())

    def test_failed_witness_keeps_gap_and_never_retries_across_sessions(self):
        from live_pipeline_diagnostics import GCWindow, ReadWait
        from unittest.mock import Mock
        for measurement in [OSError('missing'), {'pattern':'unknown'}]:
            probe = Mock()
            probe.measure.side_effect = [measurement]
            d = PipelineDiagnostics()
            d.observe('a', 'lmu', 1., 10., 1., .205, probe=probe)
            wait = ReadWait(1.21, .02, 1.22, 1.24, .002, GCWindow())
            d.observe('a', 'lmu', 1.25, 10.25, 1.25, .01, wait=wait, probe=probe)
            d.observe('b', 'lmu', 2., 11., 2., .01, probe=probe)
            probe.measure.assert_called_once_with(1., 1.25)
            row = d.pending_gaps()[0][1]['active'][0]
            self.assertEqual(row['gap_ms'], 250)
            self.assertEqual(row['pulses']['pattern'], 'unknown')
            self.assertIsNone(row['cpu_ms']['wait'])

    def test_gc_errors_and_reader_exception_leave_no_callback(self):
        from live_pipeline_diagnostics import GCWindow
        from live_telemetry import LiveTelemetry
        callbacks = list(gc.callbacks)
        live = LiveTelemetry.__new__(LiveTelemetry)
        def fail(_window):
            self.assertIn(_window, gc.callbacks)
            _window('start', {})
            self.assertIsNone(_window.overlap(0., 1.))
            raise RuntimeError('synthetic exit')
        live._reader_loop = fail
        with self.assertRaisesRegex(RuntimeError, 'synthetic exit'):
            live._loop()
        self.assertEqual(gc.callbacks, callbacks)
        with patch.object(GCWindow, 'overlap', side_effect=ValueError('synthetic failure')):
            d = self.collect().pipeline_diagnostics
            self.assertEqual(d.snapshot()['samples'], 3)
            self.assertFalse(d.pending_gaps())

    def test_run_exit_failed_save_and_export(self):
        import io
        import zipfile
        import session_log
        from session_health import SessionHealthRecorder
        from voice_notes import VoiceNoteStore
        live = self.collect()
        live.run_id, live.samples, live.radio = None, [], None
        d = live.pipeline_diagnostics
        with tempfile.TemporaryDirectory() as temp:
            store = VoiceNoteStore(str(Path(temp)/'test.db'))
            recorder = SessionHealthRecorder(live, store, 'test')
            with patch.object(store, 'record_session_health', side_effect=OSError('busy')), \
                 patch('session_health.logger'):
                recorder.run_once()
            self.assertTrue(d.pending_gaps())
            recorder.run_once()
            self.assertFalse(d.pending_gaps())
            store.record_session_health('trial', {}, dict(at=5200., state='CONNECTED'))
            _, data = session_log.export(store, 'trial', 'test')
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                health = json.loads(archive.read('session-health.json'))
            self.assertEqual(health['read_gaps']['active'][0]['gap_ms'], 323.333)
            self.assertEqual(len(health['samples']), 1)


if __name__ == '__main__':
    unittest.main()
