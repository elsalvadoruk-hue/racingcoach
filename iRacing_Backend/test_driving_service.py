import copy
import queue
import tempfile
import threading
import time
import unittest
import weakref
from pathlib import Path
from unittest.mock import Mock, patch
from driving_service import DrivingLearningService, public_view
from driving_observations import scope, windows
from driving_learning import learn
from driving_phrases import VARIANTS
from test_driving_learning import passes
from test_driving_observations import frames, CORNERS, IDENTITY
from live_telemetry import LiveTelemetry


class DrivingServiceTests(unittest.TestCase):
    def test_worker_receives_only_bracketed_tail_with_identical_observations(self):
        from driving_observations import observation
        service = DrivingLearningService()
        self.addCleanup(service.close)
        jobs = []
        def capture(job):
            identity, run, lap, length, setup, tail, finished = job
            whole = tuple(service.frames)
            jobs.append(len(tail))
            self.assertLess(len(tail), len(whole))
            for window in finished:
                def measure(data):
                    row, reason = observation(data, window, identity, run, lap, length, setup=setup)
                    if row:
                        row.pop('created')
                    return row, reason
                self.assertEqual(measure(tail), measure(whole))
        service._submit = capture
        raw = frames()
        raw.extend(dict(raw[-1], distance_pct=i*.0005, session_time=1+i/60) for i in range(1001,1401))
        for frame in raw:
            service.ingest(IDENTITY, dict(frame, lap_number=1), 'run', CORNERS, 1000, 100.)
        self.assertGreaterEqual(len(jobs), 2)

    def test_fitting_snapshot_only_copies_ordinals_and_protects_history_on_publish(self):
        service = DrivingLearningService()
        self.addCleanup(service.close)
        rows = passes()
        original = service.history.update(rows)
        snapshot = service.history.rows(scope=original[0]['scope'], _for_fit=True)
        self.assertIs(snapshot[0]['metrics'], service.history._rows[0]['metrics'])
        self.assertIsNot(snapshot[0], service.history._rows[0])
        snapshot[0]['ordinal'] = 1000
        from driving_learning import _fit_snapshot
        model = _fit_snapshot(snapshot)
        self.assertEqual(model, learn(original))
        model['technique'][0]['members'].append('changed')
        model['technique'][0]['support'][0]['controls'].clear()
        self.assertEqual(original, service.history.rows())

    def test_reset_while_pass_is_queued_saves_it_without_reassessing_old_laps(self):
        service = DrivingLearningService()
        self.addCleanup(service.close)
        entered, release = threading.Event(), threading.Event()
        persisted = []

        def update(rows, **kwargs):
            persisted.extend(item['lap'] for item in rows)
            entered.set()
            if not release.wait(3):
                raise TimeoutError('test did not resume history')
            return []

        def observe(frames, definition, identity, run, lap, length, **kwargs):
            return {'run':run, 'lap':lap}, None

        def enqueue(lap):
            service._submit((IDENTITY, 'same-run', lap, 1000., None, (), ({},)))

        with patch('driving_service.observation', side_effect=observe), \
                patch.object(service.history, 'update', side_effect=update):
            try:
                enqueue(1)
                self.assertTrue(entered.wait(2))
                enqueue(2)
                # Editing the window layout resets assessment within a run.
                service.reset()
                enqueue(3)
            finally:
                release.set()
            service.queue.join()
        self.assertEqual(persisted, [1, 2, 3])
        self.assertFalse(service.failure)
        self.assertEqual([r['lap'] for r in service.completed_passes], [3])

    def test_resume_after_join_timeout_reuses_busy_worker_without_leaking_completions(self):
        service = DrivingLearningService(slip_replay_enabled=True)
        self.addCleanup(service.close)
        entered, release, later = threading.Event(), threading.Event(), threading.Event()
        first = (IDENTITY, 'old', 1, 1000., None, (), ({},))

        def update(*a, **kw):
            entered.set()
            release.wait(3)
            return []

        with patch('driving_service.observation', return_value=({'run':'old'}, None)), \
             patch.object(service.history, 'update', side_effect=update), \
             patch.object(service.slip, 'process', side_effect=lambda job: later.set()):
            try:
                service._submit(first)
                self.assertTrue(entered.wait(2))
                worker = service.thread
                with patch.object(worker, 'join') as join:
                    service.close()
                    join.assert_called_once_with(timeout=3)
                self.assertFalse(service.submit_slip_replay())
                service.resume()
                self.assertIs(service.thread, worker)
                self.assertTrue(service.submit_slip_replay())
            finally:
                release.set()
            self.assertTrue(later.wait(2))
            self.assertIs(service.thread, worker)
            self.assertFalse(service.completed_passes)

    def test_resume_during_final_worker_exit_cannot_strand_new_job(self):
        service = DrivingLearningService(slip_replay_enabled=True)
        self.addCleanup(service.close)
        exiting, finish, later = threading.Event(), threading.Event(), threading.Event()
        original = service._next_job

        def pause_exit():
            pair = original()
            if pair[0] is None:
                exiting.set()
                finish.wait(3)
            return pair

        with patch.object(service, '_next_job', pause_exit), \
             patch.object(service.slip, 'process', side_effect=lambda job: later.set()):
            self.assertTrue(service.submit_slip_replay())
            self.assertTrue(later.wait(2))
            later.clear()
            worker = service.thread
            try:
                service.stop_event.set()
                self.assertTrue(exiting.wait(2))
                service.resume()
                self.assertTrue(service.submit_slip_replay())
                self.assertTrue(later.wait(2))
                self.assertIsNot(worker, service.thread)
            finally:
                finish.set()
                worker.join(2)
            self.assertFalse(worker.is_alive())

    def test_slip_wakes_idle_worker_without_blocking_on_driving_queue(self):
        class DriveQueue(queue.Queue):
            blocking_polls = 0
            def get(self, block=True, timeout=None):
                if block:
                    self.blocking_polls += 1
                return super().get(block, timeout)

        service = DrivingLearningService(slip_replay_enabled=True)
        self.addCleanup(service.close)
        service.queue = DriveQueue(maxsize=2)
        with patch.object(service.slip, 'process') as process:
            for _ in range(3):
                self.assertTrue(service.submit_slip_replay())
                service.slip_queue.join()
        self.assertEqual(process.call_count, 3)
        self.assertEqual(service.queue.blocking_polls, 0)

    def test_close_finishes_accepted_work_in_priority_order_before_restart(self):
        service = DrivingLearningService(slip_replay_enabled=True)
        self.addCleanup(service.close)
        started, resume = threading.Event(), threading.Event()
        seen = []

        def hold_first(job):
            seen.append('slip')
            started.set()
            if not resume.wait(4):
                raise TimeoutError('worker was not released')

        def fit(rows):
            seen.append('driving')
            return {}

        with patch.object(service.slip, 'process', hold_first), patch('driving_service._fit_snapshot', fit):
            self.assertTrue(service.submit_slip_replay())
            self.assertTrue(started.wait(2))
            job = (IDENTITY, 'one', 1, 1000., None, (), ())
            self.assertTrue(service.submit_slip_replay())
            self.assertFalse(service.submit_slip_replay())
            for _ in range(3):
                service._submit(job)
            self.assertEqual((service.dropped, service.slip.dropped), (1, 1))
            closing = threading.Thread(target=service.close)
            closing.start()
            try:
                self.assertTrue(service.stop_event.wait(2))
                self.assertFalse(service.submit_slip_replay())
                service._submit(job)
            finally:
                resume.set()
                closing.join(timeout=4)
            self.assertFalse(closing.is_alive() or service.thread.is_alive())
            self.assertEqual((service.queue.unfinished_tasks, service.slip_queue.unfinished_tasks), (0, 0))
            self.assertEqual(seen, ['slip', 'driving', 'driving', 'slip'])
            service.resume()
            service._submit(job)
            service.queue.join()
            self.assertEqual(seen, ['slip', 'driving', 'driving', 'slip', 'driving'])

    def test_idle_worker_releases_frames_after_normal_and_rejected_learning(self):
        class Frame(dict):
            pass

        def reject_fit(rows):
            raise OSError('isolated')

        service = DrivingLearningService(slip_replay_enabled=True)
        self.addCleanup(service.close)
        for reject in (False, True):
            frame = Frame(session_time=1.)
            marker = weakref.ref(frame)
            with patch('driving_service.logger.exception'), \
                 patch('driving_service._fit_snapshot', reject_fit if reject else learn):
                service._submit((IDENTITY, 'one', 1, 1000., None, (frame,), ()))
                del frame
                service.queue.join()
            self.assertEqual(service.failure, 'PROFILE_UNAVAILABLE' if reject else None)
            self.assertTrue(service.thread.is_alive())
            self.assertIsNone(marker())
            service.reset()
            self.assertTrue(service.submit_slip_replay())
            service.slip_queue.join()
            self.assertIsNone(marker())

    def test_approved_voice_catalog_requires_an_installed_selected_recording(self):
        from radio_audio import fixed_catalog
        from voice_coach import VoiceCoach
        from voice_notes import VoiceNoteStore
        live=LiveTelemetry()
        self.assertFalse(live.driving_audio_ready(VARIANTS['release_earlier'][0]))
        for choices in VARIANTS.values():
            for text in choices:self.assertIn(('coach',text),fixed_catalog())
        with tempfile.TemporaryDirectory() as folder,patch.dict('os.environ',IRACING_RADIO_AUDIO_DIR=''):
            speech=Mock()
            coach=VoiceCoach(live,VoiceNoteStore(Path(folder)/'notes.db'),speech=speech)
            text=VARIANTS['release_earlier'][0]
            self.assertFalse(live.driving_audio_ready(text))
            path=coach.fixed_audio.path('coach',text)
            path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'ID3'+b'x'*200)
            self.assertTrue(live.driving_audio_ready(text))
            # A selected pack missing this binding must not fall back to the default voice.
            with patch.object(coach.custom_packs,'has_selection',return_value=True),patch.object(coach.custom_packs,'has',return_value=False):
                self.assertFalse(live.driving_audio_ready(text))
            with patch.object(coach.custom_packs,'has_selection',return_value=True),patch.object(coach.custom_packs,'has',return_value=True):
                self.assertTrue(live.driving_audio_ready(text))
            speech.synthesize.assert_not_called()

    def test_changed_prepared_audio_never_falls_back_at_render(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from voice_coach import VoiceCoach,register_voice_routes
        from voice_notes import VoiceNoteStore
        with tempfile.TemporaryDirectory() as folder,patch.dict('os.environ',IRACING_RADIO_AUDIO_DIR=''):
            live=LiveTelemetry(clock=lambda:100.)
            live.radio.run_id='run';live.radio.last_sample=100.
            live.radio.latest={'on_track':True,'is_replay':False}
            live.radio.driving_valid=lambda token,now:True
            speech=Mock()
            coach=VoiceCoach(live,VoiceNoteStore(Path(folder)/'notes.db'),speech=speech)
            text=VARIANTS['release_earlier'][0]
            app=FastAPI();register_voice_routes(app,coach,None,None,None,None)
            for scenario in ('deleted','selected_pack_missing'):
                with self.subTest(scenario=scenario):
                    path=coach.fixed_audio.path('coach',text)
                    path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'ID3'+b'x'*200)
                    self.assertTrue(live.driving_audio_ready(text))
                    live.radio.emit('learned_technique',100.,'observed',role='coach',cooldown=0,
                        condition=('driving_learning','token'),speech_text=text,prepared_only=True)
                    identifier=live.radio.view(100.)['events'][-1]['id']
                    if scenario=='deleted':path.unlink()
                    with TestClient(app) as client,patch.object(coach.custom_packs,'has_selection',return_value=scenario=='selected_pack_missing'),patch.object(coach.custom_packs,'has',return_value=False):
                        result=client.post(f'/api/live-coach/spotter/radio/{identifier}/render').json()
                    self.assertEqual(result,{'event':None,'missing_prepared_audio':True})
            speech.synthesize.assert_not_called()

    def prepared(self):
        service=DrivingLearningService()
        sample=dict(frames()[0],lap_number=20,distance_pct=.01,speed_mps=20.)
        service.ingest(IDENTITY,sample,'run',CORNERS,1000,100.)
        definition=service.definitions[0]
        rows=passes()
        for row in rows:
            row.update(scope=scope(IDENTITY,'LIVE'),window=definition['id'],entry_pct=.2,
                       measurement_basis=service.current[1]['measurement_basis'],settling_state='not_observed')
        service.results={scope(IDENTITY,'LIVE'):learn(rows)}
        return service,sample

    def test_completed_windows_processed_in_background_and_persisted_once(self):
        with tempfile.TemporaryDirectory() as folder:
            service=DrivingLearningService(Path(folder)/'history.json')
            try:
                for frame in frames()[:620]:
                    service.ingest(IDENTITY,dict(frame,lap_number=1),'run',CORNERS,1000,100.)
                service.queue.join()
                self.assertEqual(service.view()['observations'],1)
                self.assertTrue(service.thread.is_alive())
                self.assertEqual(len(service.history.rows()),1)
            finally:service.close()
            self.assertFalse(service.thread.is_alive())
            self.assertFalse(list(Path(folder).glob('*.tmp')))

    def test_worker_reuses_validated_snapshot_and_expires_old_evidence(self):
        service = DrivingLearningService()
        self.addCleanup(service.close)
        key = scope(IDENTITY, 'LIVE')
        now = time.time()
        records = [dict(r, scope=key, created=now-1) for r in passes()]
        records.insert(2, dict(records[0], id='old', created=now-30*86400+10))
        records.insert(5, dict(records[0], id='extra', scope='other'))
        before = service.history.update(records)
        with patch('driving_learning.time.time', return_value=now+30):
            expected = learn(service.history.rows(scope=key))
            expected['last_rejections'] = {}
            with patch('driving_learning.clean_row', side_effect=AssertionError('repeat validation')):
                service._submit((IDENTITY, 'run', 1, 1000., None, (), ()))
                service.queue.join()
        self.assertIsNone(service.failure)
        result = service.results[key]
        self.assertEqual(result, expected)
        self.assertEqual(result['observations'], 16)
        result['technique'][0]['members'].clear()
        result['technique'][0]['support'][0]['metrics'].clear()
        self.assertEqual(service.history.rows(), before)

    def test_rejected_window_still_fits_only_current_history(self):
        from live_pipeline_diagnostics import GCWindow
        service = DrivingLearningService()
        self.addCleanup(service.close)
        key = scope(IDENTITY,'LIVE')
        service.history.update([dict(passes()[0],scope=key), passes()[1]])
        window = GCWindow()
        def collect(*a, **kw):
            window('start', {'generation':2})
            window('stop', {'generation':2})
            return learn(*a, **kw)
        with patch('driving_service._fit_snapshot',side_effect=collect),patch.object(
                service.history,'rows',wraps=service.history.rows) as read:
            service._submit((IDENTITY,'run',1,1000,None,(),[{}]))
            service.queue.join()
            read.assert_called_once_with(scope=key, _for_fit=True)
        self.assertEqual(service.results[key]['observations'],1)
        self.assertEqual(service.results[key]['last_rejections'],{'INCOMPLETE_WINDOW':1})
        self.assertEqual(window.events[-1][-1],'driving_learning')

    def test_current_condition_and_session_cancel_queued_advice(self):
        service,sample=self.prepared()
        item=service.choose(100.,{k:v[0] for k,v in VARIANTS.items()})
        self.assertIsNotNone(item)
        self.assertTrue(service.valid(item['token'],100.))
        self.assertFalse(service.valid(item['token'],103.))
        service.current[1]['abs_setting']=7.
        self.assertFalse(service.valid(item['token'],100.))
        service.reset()
        self.assertFalse(service.valid(item['token'],100.))

    def test_no_replay_in_same_lap_and_no_public_evidence_dump(self):
        service,_=self.prepared()
        phrases={k:v[0] for k,v in VARIANTS.items()}
        self.assertIsNotNone(service.choose(100.,phrases))
        service.mark_announced()
        self.assertIsNone(service.choose(100.,phrases))
        public=service.view()['technique'][0]
        self.assertNotIn('support',public)
        self.assertNotIn('evidence_ids',public)

    def test_model_for_later_corner_never_calls_it_the_next_corner(self):
        service,_=self.prepared()
        result=service.results[scope(IDENTITY,'LIVE')]
        result['technique'][0]['members']=['C2']
        self.assertIsNone(service.choose(100.,{k:v[0] for k,v in VARIANTS.items()}))

    def test_worker_failure_is_reported_and_does_not_stop_sdk_collection(self):
        service=DrivingLearningService()
        try:
            with patch.object(service.history,'update',side_effect=OSError('synthetic')):
                with self.assertLogs('iRacingLive',level='ERROR'):
                    for frame in frames()[:620]:
                        service.ingest(IDENTITY,dict(frame,lap_number=1),'run',CORNERS,1000,100.)
                    service.queue.join()
            self.assertEqual(service.view()['failure'],'PROFILE_UNAVAILABLE')
        finally:service.close()

    def test_new_automatic_categories_cancel_pending_and_stay_prepared_only(self):
        from race_radio import RaceRadio
        radio=RaceRadio();radio.run_id='run';radio.last_sample=100.
        radio.latest={'on_track':True,'is_replay':False}
        radio.driving_valid=lambda token,now:True
        for category in ('technique','chain','impact'):
            key='learned_'+category
            radio.configure_alerts(pitwall={key:True})
            radio.emit(key,100.,'synthetic',role='coach',cooldown=0,
                condition=('driving_learning','token'),speech_text='prepared',prepared_only=True)
            event=radio.view(100.)['events'][-1]
            self.assertTrue(event['prepared_only'])
            radio.configure_alerts(pitwall={key:False})
            self.assertIsNone(radio.get(event['id'],100.))
            radio.configure_alerts(pitwall={key:True})
            self.assertIsNone(radio.get(event['id'],100.))

    def test_lmu_withholds_new_learning_without_changing_existing_live_features(self):
        service=DrivingLearningService()
        service.ingest(dict(IDENTITY,game='lmu'),dict(frames()[0],lap_number=1),'run',CORNERS,1000,100.)
        self.addCleanup(service.close)
        self.assertEqual(service.current[0]['game'], 'lmu')
        self.assertEqual(service.history.rows(), [])
        self.assertFalse(service.frames)
        self.assertIsNone(service.thread)

    def test_lmu_reuses_windows_only_while_the_measured_geometry_is_unchanged(self):
        from test_slip_lmu_passes import IDENTITY as lmu, CORNERS as corners, sample
        service = DrivingLearningService()
        self.addCleanup(service.close)
        definitions = copy.deepcopy(corners)
        with patch('driving_service.windows', wraps=windows) as build:
            for i in range(12):
                service.ingest(lmu, sample(i), 'race', copy.deepcopy(definitions), 1000., 100+i)
            self.assertEqual(build.call_count, 1)
            self.assertEqual(service.updated_at, 111)
            for key, value in [('entry_pct',.27), ('apex_pct',.47), ('exit_pct',.67), ('id','new')]:
                definitions[0][key] = value
                service.ingest(lmu, sample(20), 'race', definitions, 1000., 120.)
                self.assertEqual(service.definitions, windows(definitions, 1000.))
            service.ingest(lmu, sample(21), 'race', definitions, 1200., 121.)
            service.ingest(lmu, sample(22), 'next', definitions, 1200., 122.)
            self.assertEqual(build.call_count, 7)
            service.reset()
            service.ingest(lmu, sample(23), 'next', definitions, 1200., 123.)
            self.assertEqual(build.call_count, 8)
        self.assertIsNone(service.thread)
        self.assertEqual(service.history.rows(), [])

    def test_cue_windows_retry_after_a_failed_rebuild(self):
        for game in ('iracing', 'lmu'):
            with self.subTest(game=game):
                service = DrivingLearningService()
                self.addCleanup(service.close)
                args = (dict(IDENTITY, game=game), frames()[0], 'run', CORNERS, 1000., 100.)
                with patch('driving_service.windows', side_effect=ValueError('invalid')):
                    with self.assertRaises(ValueError):
                        service.ingest(*args)
                self.assertIsNone(service.current)
                service.ingest(*args)
                self.assertEqual(service.definitions, windows(CORNERS, 1000.))


if __name__=='__main__':unittest.main()
