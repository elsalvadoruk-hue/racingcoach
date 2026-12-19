"""Independent local session diagnostics, silent exports and bounded storage."""
import io
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

import session_log
from voice_notes import VoiceNoteStore


class HealthTests(unittest.TestCase):
    def test_long_session_keeps_early_disconnect_and_pit_transitions(self):
        from session_health import MAX_SAMPLES
        for i in range(400):
            self.store.record_session_health('long', {}, dict(at=float(i*30),
                state='WAITING' if i==5 else 'CONNECTED', on_pit_road=10<=i<12))
        with self.store.connect() as db:
            h=json.loads(db.execute('SELECT health_json FROM session_health WHERE run_id=?',('long',)).fetchone()[0])
        times={s['at'] for s in h['samples']}
        self.assertTrue({0.,150.,180.,300.,360.,11970.} <= times)
        self.assertEqual(len(times),MAX_SAMPLES)
        self.assertEqual(h['dropped_samples'],400-MAX_SAMPLES)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = VoiceNoteStore(str(Path(folder.name) / 'notes.sqlite3'))

    def live(self, now=100.):
        return SimpleNamespace(lock=threading.RLock(), run_id='quiet-run', state='CONNECTED',
            identity={'game': 'lmu', 'track_name': 'Test', 'car_name': 'Test car', 'driver_name': 'PRIVATE'},
            samples=[{'wall_time': now, 'session_time': now - 90, 'lap_number': 1,
                      'on_track': True, 'is_replay': False, 'on_pit_road': False}],
            radio=SimpleNamespace(metadata={'session_type': 'Practice'}, latest={'brake': .6}, last_sample=now))

    def test_silent_run_exports_and_extent_does_not_end_with_last_radio(self):
        from session_health import SessionHealthRecorder
        live = self.live()
        recorder = SessionHealthRecorder(live, self.store, '2.3.1', clock=lambda: 100.)
        self.assertTrue(recorder.run_once())
        self.store.record_radio([{'event_id': 'quiet-run:1', 'run_id': 'quiet-run', 'key': 'left', 'status': 'completed'}])
        # Keep synthetic wall times on the same axis as diagnostic samples.
        with self.store.connect() as db:
            db.execute('UPDATE radio_delivery SET created_at=110')
        live.samples[-1].update(wall_time=160., session_time=70.)
        recorder.clock = lambda: 160.
        self.assertTrue(recorder.run_once())
        _, data = session_log.export(self.store, 'quiet-run', '2.3.1')
        manifest, radio, _ = session_log.read(data)
        self.assertEqual((manifest['started_at'], manifest['ended_at']), (100., 160.))
        self.assertEqual(len(radio), 1)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            health = json.loads(archive.read('session-health.json'))
        self.assertEqual(len(health['samples']), 2)
        self.assertNotIn('PRIVATE', json.dumps(health))
        # A second run has no voice event at all and still remains inspectable.
        live.run_id = 'silent-second-run'
        self.assertTrue(recorder.run_once())
        self.assertEqual(next(r for r in session_log.sessions(self.store) if r['run_id'] == live.run_id)['calls'], 0)
        _, data = session_log.export(self.store, live.run_id, '2.3.1')
        self.assertEqual(session_log.read(data)[1], [])

    def test_heartbeat_is_throttled_and_a_stale_link_is_recorded_once(self):
        from session_health import SessionHealthRecorder
        live = self.live()
        recorder = SessionHealthRecorder(live, self.store, '2.3.1', clock=lambda: 100.)
        self.assertTrue(recorder.run_once())
        live.samples[-1]['wall_time'] = 101.
        recorder.clock = lambda: 101.
        self.assertFalse(recorder.run_once())
        recorder.clock = lambda: 104.
        self.assertTrue(recorder.run_once())
        recorder.clock = lambda: 200.
        self.assertFalse(recorder.run_once())
        _, data = session_log.export(self.store, live.run_id, '2.3.1')
        health = json.loads(zipfile.ZipFile(io.BytesIO(data)).read('session-health.json'))
        self.assertEqual(health['samples'][-1]['state'], 'STALE')

    def test_sparse_control_inputs_do_not_imply_playback_or_fill_missing_signals(self):
        from session_health import SessionHealthRecorder
        live = self.live()
        live.radio.wall_alerts = {'tc':False, 'abs':True, 'PRIVATE':True}
        live.radio.metadata.update(car_rule_set_known=True, car_rule_set='NOTC')
        s = live.samples[-1]
        s.update(LF_wheel_speed=36.,RF_wheel_speed=37.,LR_wheel_speed=float('nan'),RR_wheel_speed=None,
                 tc_setting=0,abs_setting=3,brake_bias=None,abs_active=False,tc_active=None,
                 setup_fixed=False,workload_in_s=10.,control_workload_in_s=None)
        recorder = SessionHealthRecorder(live,self.store,'test',clock=lambda:100.)
        self.assertTrue(recorder.run_once())
        s.update(LR_wheel_speed=38., RR_wheel_speed=38., wall_time=104.,control_workload_in_s=9.)
        live.radio.wall_alerts['tc'] = True
        recorder.clock = lambda:104.
        self.assertFalse(recorder.run_once())
        s['wall_time'] = 131.
        recorder.clock = lambda:131.
        self.assertTrue(recorder.run_once())
        recorder.clock = lambda:144.
        self.assertTrue(recorder.run_once())
        _,data = session_log.export(self.store,live.run_id,'test')
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            rows = json.loads(archive.read('session-health.json'))['samples']
        first,second = [r['control_inputs'] for r in rows[:2]]
        self.assertEqual(first['alert_flags'],{'tc':False,'abs':True,'brake_bias':None})
        self.assertTrue(second['alert_flags']['tc'])
        self.assertEqual((first['wheels'],second['wheels']),(2,4))
        self.assertEqual((first['tc_value'],first['bias_value']),(True,False))
        self.assertEqual((first['abs_signal'],first['tc_signal']),(True,False))
        self.assertEqual((first['control_window'],second['control_window']),(False,True))
        self.assertEqual(first['restriction'],'NOTC')
        self.assertNotIn('control_inputs',rows[2])
        self.assertNotIn('PRIVATE',str(rows))

    def test_control_reasons_survive_run_switch_and_export_without_radio(self):
        from session_health import SessionHealthRecorder, ControlTrialDiagnostics
        live = self.live()
        log = live.radio.control_trials = ControlTrialDiagnostics()
        identity = {**live.identity, 'game':'iracing', 'car_path':'bmwm4gt3'}
        log.observe('quiet-run', identity, 'Race', 100.)
        for _ in range(20):
            log.mark('tc', ('corner',3), 'no_window')
        log.observe('next-run', live.identity, 'Practice', 105.)
        recorder = SessionHealthRecorder(live, self.store, 'test', clock=lambda:106.)
        recorder.run_once()
        _, data = session_log.export(self.store, 'quiet-run', 'test')
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            summary = json.loads(archive.read('session-health.json'))['control_trials']
        self.assertEqual(summary['counts']['tc']['no_window'], 1)
        self.assertTrue(summary['eligible']['tc'])
        _, later = session_log.export(self.store, 'next-run','test')
        with zipfile.ZipFile(io.BytesIO(later)) as archive:
            following = json.loads(archive.read('session-health.json'))['control_trials']
        self.assertFalse(following['eligible']['tc'])
        self.assertNotIn('no_window',following['counts']['tc'])
        self.assertNotIn('PRIVATE', str(summary))

    def test_export_flushes_latest_counts_and_counts_full_deliveries_by_event(self):
        from session_health import SessionHealthRecorder, ControlTrialDiagnostics
        live = self.live()
        log = live.radio.control_trials = ControlTrialDiagnostics()
        identity = {**live.identity,'game':'iracing','car_path':'bmwm4gt3'}
        log.observe(live.run_id,identity,'Race',100.)
        recorder = SessionHealthRecorder(live,self.store,'test',clock=lambda:100.)
        self.store.flush_control_trials = recorder.flush_control_trials
        log.mark('tc', 'first', 'queued_trial')
        for eid, status, missing in [('a','started',0),('a','completed',0),('a','completed',0),('b','completed',1)]:
            self.store.record_radio([dict(run_id=live.run_id,event_id=eid,key='control_tc_wheelspin',
                                          status=status,dropped_parts=missing)])
        _,data = session_log.export(self.store,live.run_id,'test')
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            summary = json.loads(z.read('session-health.json'))['control_trials']
        self.assertTrue(all(summary['eligible'].values()))
        self.assertEqual(summary['counts']['tc'], dict(queued_trial=1, started=1, completed=1))

    def test_offline_delivery_stays_out_of_race_counts(self):
        from session_health import SessionHealthRecorder, ControlTrialDiagnostics
        live = self.live()
        log = live.radio.control_trials = ControlTrialDiagnostics()
        identity = {**live.identity, 'game':'iracing', 'car_path':'lamborghinitemerariogt3'}
        log.observe(live.run_id, identity, 'Offline Testing', 100.)
        recorder = SessionHealthRecorder(live, self.store, 'test', clock=lambda:100.)
        self.store.flush_control_trials = recorder.flush_control_trials
        for status, missing in [('started',0), ('started',0), ('completed',1)]:
            self.store.record_radio([dict(run_id=live.run_id, event_id='practice', key='control_abs_wet_map',
                                          status=status, dropped_parts=missing)])
        _, data = session_log.export(self.store, live.run_id, 'test')
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            summary = json.loads(z.read('session-health.json'))['control_trials']
        self.assertEqual(summary['practice_counts']['abs'], dict(started=1, completed=0))
        self.assertEqual(summary['counts']['abs'], {})

    def test_lmu_path_export_bounded_anonymous_and_deduplicated(self):
        from session_health import SessionHealthRecorder, ControlTrialDiagnostics
        live = self.live()
        log = live.radio.control_trials = ControlTrialDiagnostics()
        log.observe(live.run_id,dict(game='lmu'), 'Practice', 100.)
        recorder = SessionHealthRecorder(live, self.store, 'test', clock=lambda:100.)
        self.store.flush_control_trials = recorder.flush_control_trials
        for i in range(2048):
            for _ in range(2):
                log.trace('tc', ('PRIVATE', i), 'displayed', dict(lap_number=i,session_time=i/2,
                          text='PRIVATE',control_workload_in_s=float('nan')), 'A')
        log.trace('tc','PRIVATE','PRIVATE')
        _,data = session_log.export(self.store,live.run_id,'test')
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            summary = json.loads(z.read('session-health.json'))['control_trials']
        self.assertNotIn('PRIVATE', str(summary))
        self.assertEqual(summary['counts']['tc']['started'],0)
        self.assertEqual(summary['paths']['tc'], {'displayed':2048})
        self.assertEqual(summary['levels']['tc']['A'], {'displayed':2048})
        self.assertEqual(len(summary['trial_steps']),32)
        self.assertLessEqual(len(log.path_seen['tc']),128)
        self.assertEqual(summary['trial_steps'][-1]['session_time'],1023.5)

    def test_control_failure_does_not_infer_unreported_prestart(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import voice_coach
        from unittest.mock import Mock
        live = self.live()
        live.radio_delivery = Mock()
        live.pit_wall = SimpleNamespace(race={'session_type': 'Practice'})
        coach = SimpleNamespace(live=live, speech=None, store=self.store)
        app = FastAPI(version='2.3.1')
        with patch.object(voice_coach, 'SpotterAudio'):
            voice_coach.register_voice_routes(app, coach, None, None, None, None)
        base = dict(attempt_id='one', owner_generation='one', game='iracing',
                    created_at=12., stage='preparation', elapsed_ms=10.)
        events = [dict(event_id='quiet-run:'+str(i),run_id=live.run_id,key='control_tc_wheelspin',
                       status='failed',reason='audio_preparation',playback=p)
                  for i,p in enumerate((base,dict(base,started=False)))]
        response = TestClient(app).post('/api/live-coach/radio-delivery', json={'events':events})
        self.assertEqual(response.status_code,200)
        first, second = live.radio_delivery.call_args_list
        self.assertNotIn('started',first.kwargs['playback'])
        self.assertIs(second.kwargs['playback']['started'],False)

    def test_failed_write_can_retry_and_does_not_break_live_collection(self):
        from session_health import SessionHealthRecorder
        recorder = SessionHealthRecorder(self.live(), self.store, '2.3.1', clock=lambda: 100.)
        with patch.object(self.store, 'record_session_health', side_effect=OSError('synthetic locked disk')):
            self.assertFalse(recorder.run_once())
        self.assertTrue(recorder.run_once())

    def test_persistence_is_bounded_and_first_observation_survives_tail_rotation(self):
        from session_health import MAX_RUNS, MAX_SAMPLES
        for i in range(MAX_SAMPLES + 5):
            self.store.record_session_health('bounded', {'game': 'lmu'}, {'at': float(i), 'state': 'CONNECTED'})
        _, data = session_log.export(self.store, 'bounded', '2.3.1')
        manifest = session_log.read(data)[0]
        health = json.loads(zipfile.ZipFile(io.BytesIO(data)).read('session-health.json'))
        self.assertEqual(len(health['samples']), MAX_SAMPLES)
        self.assertEqual(manifest['started_at'], 0.)
        self.assertEqual(health['dropped_samples'], 5)
        for i in range(MAX_RUNS + 1):
            self.store.record_session_health(f'run-{i}', {}, {'at': float(1000 + i), 'state': 'CONNECTED'})
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM session_health').fetchone()[0], MAX_RUNS)

    def test_feedback_is_labelled_as_current_and_old_run_never_gets_new_context(self):
        from session_health import feedback_context
        live = self.live()
        matched = feedback_context(live, 'quiet-run', 100.)
        self.assertEqual(matched['scope'], 'LATEST_AT_FEEDBACK')
        self.assertEqual(matched['sample']['brake'], .6)
        self.assertEqual(feedback_context(live, 'old-run', 100.),
                         {'captured_at': 100., 'scope': 'LATEST_AT_FEEDBACK', 'matched_run': False})

    def test_observation_context_only_includes_bounded_feedback_lag(self):
        from session_health import compact_feedback_context
        live = self.live()
        live.pipeline_diagnostics = SimpleNamespace(snapshot=lambda: {
            'run_id': 'quiet-run', 'read_elapsed_ms': 250., 'read_start_gap_ms': 260.,
            'max_read_gap_ms': 900., 'max_read_elapsed_ms': 250., 'max_lmu_read_ms': 250.,
            'lmu_read': {'total_ms': 250., 'header_ms': 1., 'timeout_stage': 'data'}})
        context = compact_feedback_context(live, 'quiet-run', 100.)
        self.assertEqual(context['scope'], 'RADIO_PATH_OBSERVATION')
        self.assertIn('context_lag_ms', context)
        self.assertNotIn('sample', context)
        self.assertNotIn('pipeline', context)
        for invalid in (None, 101., -21., float('nan')):
            self.assertIsNone(compact_feedback_context(live, 'quiet-run', 100., event_at=invalid)['context_lag_ms'])
        self.assertEqual(compact_feedback_context(live, 'old-run', 100.),
                         {'captured_at': 100., 'scope': 'RADIO_PATH_OBSERVATION', 'matched_run': False})

    def test_lmu_only_read_peaks_can_be_saved_without_a_gap_row(self):
        peaks = {'version': 1, 'clock': 'perf_counter', 'game': 'lmu', 'active': [], 'unavailable': None,
                 'lmu_reads': [{'sample': 4, 'started_at': 123., 'read_ms': 250., 'stages': {'total_ms': 250.}}]}
        self.store.record_session_health('lmu-only', {'game': 'lmu'}, None, read_gaps=peaks)
        with self.store.connect() as db:
            row = json.loads(db.execute('SELECT health_json FROM session_health WHERE run_id=?', ('lmu-only',)).fetchone()[0])
        self.assertEqual(row['read_gaps']['lmu_reads'][0]['read_ms'], 250.)

    def test_lmu_read_peak_extent_is_unioned_with_regular_gap_extent(self):
        peaks = {'version': 1, 'clock': 'perf_counter', 'game': 'lmu', 'active': [
                    {'previous_started_at': 100., 'started_at': 101., 'gap_ms': 1000.}],
                 'unavailable': None,
                 'lmu_reads': [{'sample': 4, 'started_at': 50., 'read_ms': 250., 'stages': {'total_ms': 250.}}],
                 'lmu_source_reads': [{'sample': 6, 'started_at': 125., 'read_ms': 350.}]}
        self.store.record_session_health('mixed-read', {'game': 'lmu'}, None, read_gaps=peaks)
        with self.store.connect() as db:
            row = db.execute('SELECT started_at, updated_at FROM session_health WHERE run_id=?', ('mixed-read',)).fetchone()
        self.assertEqual((row['started_at'], row['updated_at']), (50., 125.))

    def test_owned_sampler_stops_and_storage_io_does_not_hold_the_live_lock(self):
        from session_health import SessionHealthRecorder
        live = self.live()
        live.lock = threading.Lock()
        written = threading.Event()
        original = self.store.record_session_health
        def record(*args):
            self.assertTrue(live.lock.acquire(blocking=False))
            live.lock.release()
            original(*args)
            written.set()
        recorder = SessionHealthRecorder(live, self.store, '2.3.1', clock=lambda: 100.)
        with patch.object(self.store, 'record_session_health', side_effect=record):
            recorder.start()
            try:
                self.assertTrue(written.wait(2))
            finally:
                recorder.stop()
        self.assertFalse(recorder.thread.is_alive())
        _, data = session_log.export(self.store, live.run_id, '2.3.1')
        health = session_log.read_extras(data)['session_health']
        self.assertEqual(health['samples'][-1]['state'], 'BACKEND_STOPPING')

    def test_delivery_api_records_latest_conditions_but_not_for_old_sessions(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import voice_coach
        live = self.live()
        live.pit_wall = SimpleNamespace(race={'session_type': 'Practice'})
        coach = SimpleNamespace(live=live, speech=None, store=self.store)
        app = FastAPI(version='2.3.1')
        with patch.object(voice_coach, 'SpotterAudio'):
            voice_coach.register_voice_routes(app, coach, None, None, None, None)
        response = TestClient(app).post('/api/live-coach/radio-delivery', json={'events': [
            {'event_id': 'quiet-run:1', 'run_id': 'quiet-run', 'key': 'straight_brief', 'status': 'cancelled'},
            {'event_id': 'old:1', 'run_id': 'old', 'key': 'straight_brief', 'status': 'cancelled'}]})
        self.assertEqual(response.status_code, 200)
        events = {event['run_id']: event for event in self.store.radio_log()}
        self.assertEqual(events['quiet-run']['feedback_context']['sample']['brake'], .6)
        self.assertNotIn('sample', events['old']['feedback_context'])

    def test_delivery_api_compacts_routine_path_observations(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import voice_coach
        live = self.live()
        live.pipeline_diagnostics = SimpleNamespace(snapshot=unittest.mock.Mock(return_value=None))
        live.radio_delivery = unittest.mock.Mock()
        live.pit_wall = SimpleNamespace(race={'session_type': 'Practice'})
        coach = SimpleNamespace(live=live, speech=None, store=self.store)
        app = FastAPI(version='2.3.1')
        with patch.object(voice_coach, 'SpotterAudio'):
            voice_coach.register_voice_routes(app, coach, None, None, None, None)
        response = TestClient(app).post('/api/live-coach/radio-delivery', json={'events': [
            {'event_id': 'quiet-run:path', 'run_id': 'quiet-run', 'key': 'radio_path_observation',
             'status': 'observed', 'backend_version': '2.3.1', 'observation': {
                 'scope': 'SPOTTER_QUEUE', 'transport': 'websocket_push', 'elapsed_clock': 'wall_ms',
                 'elapsed_ms': 10., 'counts': {'candidate': 1}, 'reason': 'candidate',
                 'counter_limit': 65535, 'feedback_capacity': 512, 'game': 'iracing',
                 'generation': 1, 'selection_generation': 1}}]})
        self.assertEqual(response.status_code, 200)
        row = self.store.radio_log()[0]
        self.assertEqual(row['feedback_context']['scope'], 'RADIO_PATH_OBSERVATION')
        self.assertNotIn('sample', row['feedback_context'])
        self.assertEqual(row['backend_version'], '2.3.1')
        live.pipeline_diagnostics.snapshot.assert_not_called()
        live.radio_delivery.assert_not_called()

    def test_delivery_batch_keeps_every_observation_and_uses_event_time(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import voice_coach
        live = self.live(now=100.)
        live.pipeline_diagnostics = SimpleNamespace(snapshot=lambda: {
            'run_id': 'quiet-run', 'game': 'lmu', 'read_elapsed_ms': 250.,
            'lmu_read': {'total_ms': 250., 'timeout_stage': 'data'}})
        live.pit_wall = SimpleNamespace(race={'session_type': 'Practice'})
        coach = SimpleNamespace(live=live, speech=None, store=self.store)
        app = FastAPI(version='2.3.1')
        with patch.object(voice_coach, 'SpotterAudio'):
            voice_coach.register_voice_routes(app, coach, None, None, None, None)
        def observation(reason, counts):
            return {'scope': 'SPOTTER_QUEUE', 'transport': 'websocket_push',
                    'elapsed_clock': 'wall_ms', 'elapsed_ms': 10., 'counts': counts,
                    'reason': reason, 'counter_limit': 65535, 'feedback_capacity': 512,
                    'game': 'lmu', 'generation': 1, 'selection_generation': 1}
        events = [
            {'event_id': f'quiet-run:path-{i}', 'run_id': 'quiet-run', 'key': 'radio_path_observation',
             'status': 'observed', 'at': 99. - i * .1, 'observation': observation('candidate', {'candidate': 1})}
            for i in range(3)
        ]
        events.append({'event_id': 'quiet-run:stale', 'run_id': 'quiet-run', 'key': 'radio_path_observation',
                       'status': 'observed', 'at': 98.,
                       'observation': observation('stale_frame', {'stale_frame': 1})})
        events.append({'event_id': 'quiet-run:delivery', 'run_id': 'quiet-run', 'key': 'straight_brief',
                       'status': 'completed', 'at': 99.5})
        with patch.object(voice_coach.time, 'time', return_value=100.):
            response = TestClient(app).post('/api/live-coach/radio-delivery', json={'events': events})
        self.assertEqual(response.status_code, 200)
        rows = self.store.radio_log(limit=20)
        self.assertEqual(len(rows), len(events))
        routine = [row for row in rows if row['status'] == 'observed' and row['key'] == 'radio_path_observation']
        self.assertEqual(len(routine), 4)
        first = next(row for row in routine if row['event_id'] == 'quiet-run:path-0')
        self.assertEqual(first['feedback_context']['context_lag_ms'], 1000.)
        self.assertNotIn('pipeline', first['feedback_context'])
        anomaly = next(row for row in routine if row['observation']['reason'] == 'stale_frame')
        self.assertEqual(anomaly['feedback_context']['pipeline']['read_elapsed_ms'], 250.)
        delivery = next(row for row in rows if row['status'] == 'completed')
        self.assertIn('sample', delivery['feedback_context'])

    def test_duplicate_observation_ids_preserve_order_and_actual_context_is_snapshotted_once(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import voice_coach
        live = self.live(now=100.)
        calls = []
        live.pipeline_diagnostics = SimpleNamespace(snapshot=lambda: calls.append({'run_id': 'quiet-run', 'sample': 1}) or {
            'run_id': 'quiet-run', 'read_elapsed_ms': 250.})
        live.pit_wall = SimpleNamespace(race={'session_type': 'Practice'})
        coach = SimpleNamespace(live=live, speech=None, store=self.store)
        app = FastAPI(version='2.3.1')
        with patch.object(voice_coach, 'SpotterAudio'):
            voice_coach.register_voice_routes(app, coach, None, None, None, None)
        observation = {'scope': 'SPOTTER_QUEUE', 'transport': 'websocket_push', 'elapsed_clock': 'wall_ms',
                       'elapsed_ms': 10., 'counts': {'candidate': 1}, 'reason': 'candidate',
                       'counter_limit': 65535, 'feedback_capacity': 512, 'game': 'iracing',
                       'generation': 1, 'selection_generation': 1}
        events = [
            {'event_id': 'same-id', 'run_id': 'quiet-run', 'key': 'radio_path_observation',
             'status': 'observed', 'at': 99., 'observation': observation},
            {'event_id': 'same-id', 'run_id': 'quiet-run', 'key': 'radio_path_observation',
             'status': 'observed', 'at': 98., 'observation': observation},
            {'event_id': 'delivery', 'run_id': 'quiet-run', 'key': 'straight_brief', 'status': 'completed'}]
        with patch.object(voice_coach.time, 'time', return_value=100.):
            response = TestClient(app).post('/api/live-coach/radio-delivery', json={'events': events})
        self.assertEqual(response.status_code, 200)
        rows = list(reversed(self.store.radio_log(limit=10)))
        self.assertEqual([row['event_id'] for row in rows], ['same-id', 'same-id', 'delivery'])
        self.assertEqual([row['feedback_context']['scope'] for row in rows[:2]],
                         ['RADIO_PATH_OBSERVATION', 'RADIO_PATH_OBSERVATION'])
        self.assertEqual([row['feedback_context']['context_lag_ms'] for row in rows[:2]], [1000., 2000.])
        self.assertEqual(len(calls), 1)

    def test_mixed_observation_counters_use_full_feedback_context(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import voice_coach
        live = self.live(now=100.)
        live.pipeline_diagnostics = SimpleNamespace(snapshot=lambda: {'run_id': 'quiet-run', 'read_elapsed_ms': 250.})
        live.pit_wall = SimpleNamespace(race={'session_type': 'Practice'})
        coach = SimpleNamespace(live=live, speech=None, store=self.store)
        app = FastAPI(version='2.3.1')
        with patch.object(voice_coach, 'SpotterAudio'):
            voice_coach.register_voice_routes(app, coach, None, None, None, None)
        response = TestClient(app).post('/api/live-coach/radio-delivery', json={'events': [{
            'event_id': 'mixed', 'run_id': 'quiet-run', 'key': 'radio_path_observation', 'status': 'observed',
            'observation': {'scope': 'SPOTTER_QUEUE', 'transport': 'websocket_push', 'elapsed_clock': 'wall_ms',
                'elapsed_ms': 10., 'counts': {'candidate': 1, 'stale_frame': 1}, 'reason': 'candidate',
                'counter_limit': 65535, 'feedback_capacity': 512, 'game': 'iracing',
                'generation': 1, 'selection_generation': 1}}]})
        self.assertEqual(response.status_code, 200)
        row = self.store.radio_log()[0]
        self.assertEqual(row['feedback_context']['scope'], 'LATEST_AT_FEEDBACK')
        self.assertEqual(row['feedback_context']['pipeline']['read_elapsed_ms'], 250.)

    def test_delivery_accepts_opening_evidence_and_preserves_legacy_observations(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import voice_coach
        live = self.live()
        live.pit_wall = SimpleNamespace(race={})
        coach = SimpleNamespace(live=live, speech=None, store=self.store)
        app = FastAPI(version='2.8.0')
        with patch.object(voice_coach, 'SpotterAudio'):
            voice_coach.register_voice_routes(app, coach, None, None, None, None)
        prep = dict(requests=2, responses=1, media_attempts=1, status='ready',
                    first_requested_ms=0., first_ended_ms=8000., requested_ms=8500.,
                    first_response_ms=8510., response_ms=8510., ready_ms=8512.,
                    formation_fallback=True, formation_fallback_reason='timeout')
        waiting = dict(scope='QUEUE_OBSERVATIONS', observations=2, elapsed_ms=8512.,
                       reasons={'preparing_audio': 2}, last_reason='preparing_audio', preparation=prep)
        delivery = dict(event_id='open', run_id='quiet-run', key='formation_brief',
                        engineer='race', status='started', waiting=waiting, dropped_parts=2,
                        rendered_audio=dict(spoken_text='intro', source='prepared_fallback', retained_parts=1))
        legacy = dict(event_id='old', run_id='quiet-run', key='radio_path_observation', status='observed')
        with TestClient(app) as client:
            response = client.post('/api/live-coach/radio-delivery', json={'events': [delivery, legacy]})
            self.assertEqual(response.status_code, 200, response.text)
            prep['formation_fallback'] = 'yes'
            self.assertEqual(client.post('/api/live-coach/radio-delivery', json={'events': [delivery]}).status_code, 422)
        rows = {r['event_id']: r for r in self.store.radio_log()}
        self.assertEqual(rows['open']['waiting']['preparation']['formation_fallback_reason'], 'timeout')
        self.assertEqual(rows['old']['feedback_context']['scope'], 'LATEST_AT_FEEDBACK')
