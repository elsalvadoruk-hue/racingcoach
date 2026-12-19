"""Worker, lifecycle and publication integration; no game or audio calls."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from slip_shadow import SlipShadow
from slip_hud_bridge import SlipHudBridge
from test_slip_events import passes


class ShadowWorkerTests(unittest.TestCase):
    def setUp(self):
        self.shadow=SlipShadow()
        self.row=passes(source='IRACING_LIVE')[-1]
        self.row['validity']='PROVISIONAL'
        self.window=SimpleNamespace(lap=self.row['lap'],corner={'id':'C1'},kind='outcome',exit_at=10.)

    def batch(self, **kw):
        return dict(jobs=(self.window,),invalidate_laps=(),completed_laps=(),**kw)

    def result(self):
        return dict(rows=[deepcopy(self.row)],observations=[{'peak_deg':3.}],reason_codes=['ORIGIN_UNVERIFIED'])

    def test_readiness_only_cleans_history_for_present_corner_window_and_phase(self):
        from slip_history import clean_pass, digest
        from test_slip_practical import observations
        rows = observations(40)
        for index, item in enumerate(rows[:-1]):
            if index % 3 == 0:
                item['corner'] = digest('other')
            elif index % 3 == 1:
                item['phase'] = 'exit'
        latest = rows[-1]
        def check(history):
            shadow = SlipShadow()
            job = shadow.job('run', self.batch(), {}, {})
            shadow.rows = {row['id']:row for row in map(clean_pass, history)}
            response = dict(self.result(), rows=[latest])
            with patch('slip_shadow.analyze_live_pass', return_value=response), \
                 patch('slip_practical.clean_pass', wraps=clean_pass) as calls:
                shadow.process(job)
                result = shadow.view()['latest']['readiness']
                return result, calls.call_count

        matching = [row for row in rows[:-1] if row['corner']==latest['corner'] and row['phase']==latest['phase']]
        filtered, count = check(matching)
        self.assertTrue(filtered[0]['coaching']['actions'])
        self.assertEqual(check(rows[:-1]), (filtered, count))

    def test_completed_lap_only_changes_traversal_quality_not_physical_verification(self):
        self.row['checks'].update(origin_verified=False,geometry_verified=False)
        key=(self.row['session'],self.row['lap'])
        job=self.shadow.job('run',dict(jobs=(self.window,),completed_laps=(key,)),{'no_question':False}, {})
        with patch('slip_shadow.analyze_live_pass',return_value=self.result()):self.shadow.process(job)
        value=self.shadow.view(details=True)
        self.assertEqual(value['passes'][0]['validity'],'VALID')
        self.assertFalse(value['passes'][0]['checks']['origin_verified'])
        self.assertFalse(value['learning_eligible'])
        self.assertFalse(value['latest']['would_display'])
        self.assertEqual(self.shadow.publication['run_id'],'run')

    def test_invalidation_survives_dropped_followup_and_dominates_running_completion(self):
        key=(self.row['session'],self.row['lap'])
        job=self.shadow.job('run',dict(jobs=(self.window,),completed_laps=(key,)),{}, {})
        # This later notification's queued worker job may be dropped. Its
        # invalidation must still apply to the already-running old window.
        self.shadow.job('run',dict(invalidate_laps=(key,)),{}, {})
        with patch('slip_shadow.analyze_live_pass',return_value=self.result()):self.shadow.process(job)
        self.assertEqual(self.shadow.view(details=True)['passes'][0]['validity'],'INVALID')

    def test_repeated_lap_failure_retracts_immediately_but_only_refreshes_diagnostics(self):
        key = self.row['session'], self.row['lap']
        invalid = dict(invalidate_laps=(key,))
        producer = dict(generation=3, paused=False, blocked=False)
        with patch('slip_shadow.monotonic', return_value=10.) as clock:
            self.shadow.job('run', {}, {}, producer)
            self.shadow.rows['test'] = self.row
            self.assertIsNotNone(self.shadow.job('run', invalid, {}, producer))
            self.assertEqual(self.shadow.view(details=True)['passes'][0]['validity'], 'INVALID')
            self.shadow.publication = {'serial': 5}
            self.shadow.question = {'lap': key[1]}
            clock.return_value = 14.999
            safety = dict(unknown_reasons=['SIGNAL_LOST'])
            repeated = self.shadow.job('run', invalid, safety, dict(producer, buffered=8))
            self.assertIsNotNone(repeated)
            self.assertTrue(repeated.refresh_only)
            safety['unknown_reasons'].clear()
            repeated.safety['unknown_reasons'].clear()
            self.assertIsNone(self.shadow.publication)
            self.assertIsNone(self.shadow.question)
            self.assertEqual(self.shadow.view()['safety']['unknown_reasons'], ['SIGNAL_LOST'])
            self.assertEqual(self.shadow.view()['producer']['buffered'], 8)
            clock.return_value = 15.
            self.assertFalse(self.shadow.job('run', invalid, {}, producer).refresh_only)
            self.assertFalse(self.shadow.job('run', dict(invalid, jobs=(self.window,)), {}, producer).refresh_only)
            self.assertFalse(self.shadow.job('run', dict(invalid, completed_laps=(key,)), {}, producer).refresh_only)
            self.assertFalse(self.shadow.job('run', invalid, {}, dict(producer, paused=True)).refresh_only)
            self.assertFalse(self.shadow.job('run', invalid, {}, dict(producer, blocked=True)).refresh_only)
            self.assertFalse(self.shadow.job('run', dict(invalidate_laps=((key[0],key[1]+1),)), {}, producer).refresh_only)
            self.assertFalse(self.shadow.job('new', invalid, {}, producer).refresh_only)

    def test_full_queue_does_not_suppress_retry_of_first_invalidation(self):
        from driving_service import DrivingLearningService
        import queue
        service = DrivingLearningService()
        self.addCleanup(service.close)
        shadow = service.slip_shadow
        invalid = dict(invalidate_laps=(('test', 1),))
        with patch('slip_shadow.monotonic', return_value=1.):
            with patch.object(service.slip_queue, 'put_nowait', side_effect=queue.Full):
                service._submit_slip_shadow(shadow.job('run', invalid, {}, {}))
            self.assertEqual(shadow.dropped, 1)
            self.assertFalse(shadow.job('run', invalid, {}, {}).refresh_only)
            self.assertTrue(shadow.job('run', invalid, {}, {}).refresh_only)

    def test_repeat_after_dropped_completion_promotes_only_valid_lap(self):
        key = self.row['session'], self.row['lap']
        invalid = dict(invalidate_laps=((key[0], key[1]+1),))
        with patch('slip_shadow.monotonic', return_value=1.):
            shadow = self.shadow
            shadow.process(shadow.job('run', invalid, {}, {}))
            shadow.rows['valid'] = self.row
            shadow.job('run', dict(completed_laps=(key,)), {}, {})  # Not queued.
            job = shadow.job('run', invalid, {}, {})
            self.assertTrue(job.refresh_only)
            shadow.process(job)
            self.assertEqual(shadow.rows['valid']['validity'], 'VALID')
            shadow.job('run', dict(invalidate_laps=(key,)), {}, {})
            self.assertEqual(shadow.rows['valid']['validity'], 'INVALID')

    def test_lap_tracking_stays_bounded_and_detached_on_long_runs(self):
        for lap in range(400):
            key = ('session', lap)
            self.shadow.job('run', dict(invalidate_laps=(key,), completed_laps=(key,)), {}, {})
        expected = {('session', lap) for lap in range(144, 400)}
        self.assertEqual(self.shadow.invalidated, expected)
        self.assertEqual(self.shadow.completed, expected)
        _, _, snapshot = self.shadow.invalidation_context()
        self.shadow.reset()
        self.assertEqual(set(snapshot), expected)
        self.assertFalse(self.shadow.invalidated)

    def test_repeated_invalidation_always_refreshes_coaching_when_stint_changes(self):
        from driving_service import DrivingLearningService
        with tempfile.TemporaryDirectory() as folder:
            service = DrivingLearningService()
            shadow = service.slip_shadow
            shadow.path = Path(folder)/'shadow.json'
            invalid = dict(invalidate_laps=(('session', 1),))
            try:
                with patch('slip_shadow.monotonic', return_value=2.), \
                     patch.object(shadow, '_save') as save, \
                     patch.object(service.slip_coaching, 'process') as coach:
                    for stint in (1, 2, 3, 3):
                        source = dict(practical_stint_id=stint, generation=1)
                        service._submit_slip_shadow(shadow.job('run', invalid, {}, source))
                        service.slip_queue.join()
                    self.assertEqual(coach.call_count, 4)
                    self.assertEqual(save.call_count, 1)
            finally:
                service.close()

    def test_reset_during_worker_analysis_never_publishes_old_run(self):
        job=self.shadow.job('old',self.batch(),{}, {})
        def late(_):self.shadow.reset();return self.result()
        with patch('slip_shadow.analyze_live_pass',side_effect=late):self.shadow.process(job)
        self.assertIsNone(self.shadow.publication)
        self.assertEqual(self.shadow.view()['rows'],0)
        self.assertEqual(self.shadow.view()['stale_results'],1)

    def test_slow_save_does_not_lock_telemetry_submission_or_status(self):
        with tempfile.TemporaryDirectory() as folder:
            self.shadow.path=Path(folder)/'shadow.json'
            job=self.shadow.job('run',self.batch(),{}, {})
            saving,release=threading.Event(),threading.Event()
            def save(_):saving.set();release.wait(3)
            with patch('slip_shadow.analyze_live_pass',return_value=self.result()),patch.object(self.shadow,'_save',side_effect=save):
                worker=threading.Thread(target=self.shadow.process,args=(job,));worker.start()
                try:
                    self.assertTrue(saving.wait(2))
                    done=threading.Event()
                    def read():self.shadow.view();self.shadow.job('run',{}, {}, {});done.set()
                    reader=threading.Thread(target=read);reader.start()
                    self.assertTrue(done.wait(.5),'disk writer held the submission lock')
                    reader.join(1)
                finally:release.set();worker.join(3)
                self.assertFalse(worker.is_alive())

    def test_old_disk_failure_cannot_mark_new_run_failed(self):
        with tempfile.TemporaryDirectory() as folder:
            self.shadow.path=Path(folder)/'shadow.json'
            job=self.shadow.job('old',self.batch(),{}, {})
            def fail_after_reset(*args, **kwargs):
                self.shadow.reset()
                raise OSError('old write failed')
            with patch('slip_shadow.analyze_live_pass',return_value=self.result()), \
                 patch('slip_shadow.os.replace',side_effect=fail_after_reset) as attempted:
                self.shadow.process(job)
            attempted.assert_called_once()
            self.assertIsNone(self.shadow.view()['failure'])

    def test_diagnostic_replace_failure_preserves_file_and_removes_only_owned_temporary(self):
        with tempfile.TemporaryDirectory() as folder:
            shadow = self.shadow
            path = shadow.path = Path(folder)/'shadow.json'
            path.write_bytes(b'previous')
            other = path.with_name(path.name + '.tmp')
            other.write_bytes(b'unrelated')
            value = shadow.view(details=True)
            with patch('slip_shadow.os.replace', side_effect=OSError('busy')):
                shadow._save(value)
            self.assertEqual(shadow.failure, 'SLIP_SHADOW_SAVE_FAILED')
            self.assertEqual(path.read_bytes(), b'previous')
            self.assertEqual(other.read_bytes(), b'unrelated')
            self.assertEqual(set(path.parent.iterdir()), {path,other})

    def test_slow_rolling_diagnostic_discarded_if_run_reset_before_replacement(self):
        with tempfile.TemporaryDirectory() as folder:
            shadow = self.shadow
            path = shadow.path = Path(folder)/'shadow.json'
            path.write_bytes(b'previous')
            value = shadow.view(details=True)
            dump = json.dumps
            def reset(*args, **kw):
                if shadow.generation == value['generation']:
                    shadow.reset()
                return dump(*args, **kw)
            with patch('slip_shadow.json.dumps', side_effect=reset):
                shadow._save(value)
            self.assertGreater(shadow.generation, value['generation'])
            self.assertIsNone(shadow.failure)
            self.assertEqual(path.read_bytes(), b'previous')
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_diagnostic_creation_short_write_and_invalid_number_keep_previous_file(self):
        with tempfile.TemporaryDirectory() as folder:
            shadow = self.shadow
            path = shadow.path = Path(folder)/'shadow.json'
            path.write_bytes(b'previous')
            value = shadow.view(details=True)

            def short_write(**kwargs):
                stream = tempfile.NamedTemporaryFile(**kwargs)
                stream.write = lambda block: 0
                return stream

            for error in (OSError('denied'), short_write):
                shadow.failure = None
                with patch('slip_shadow.NamedTemporaryFile', side_effect=error):
                    shadow._save(value)
                self.assertEqual(shadow.failure, 'SLIP_SHADOW_SAVE_FAILED')
                self.assertEqual(path.read_bytes(), b'previous')
                self.assertEqual(list(path.parent.iterdir()), [path])
            value['passes'] = [self.row] * 33 + [{'x':float('nan')}]
            with self.assertRaises(ValueError):
                shadow._save(value)
            self.assertEqual(path.read_bytes(), b'previous')
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_rolling_diagnostic_writes_bounded_chunks_and_enforces_exact_byte_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            shadow = self.shadow
            path = shadow.path = Path(folder)/'shadow.json'
            value = shadow.view(details=True)
            value['passes'] = [dict(self.row, label='시작점', lap=i) for i in range(500)]
            value['attempts'] = [{'n':n} for n in range(75)]
            value['recent'] = [{'count':j} for j in range(33)]
            def encoded():
                return json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')

            raw = encoded()
            self.assertGreater(len(raw), 300_000)
            calls = []
            dump = json.dumps
            def measure(*args, **kwargs):
                result = dump(*args, **kwargs)
                calls.append(len(result.encode()))
                return result
            with patch('slip_shadow.json.dumps', side_effect=measure):
                shadow._save(value)
            self.assertEqual(path.read_bytes(), raw)
            self.assertLess(max(calls), 250_000)
            value['padding'] = ''
            value['padding'] = 'a' * (4_000_000-len(encoded()))
            shadow._save(value)
            self.assertIsNone(shadow.failure)
            self.assertEqual(path.read_bytes(), encoded())
            value['padding'] += 'x'
            shadow._save(value)
            self.assertEqual(shadow.failure, 'SLIP_SHADOW_SIZE_LIMIT')
            self.assertEqual(path.stat().st_size, 4_000_000)
            self.assertEqual(list(path.parent.iterdir()), [path])


class PublicationTests(unittest.TestCase):
    def test_completed_publication_cannot_enable_live_hud(self):
        bridge=SlipHudBridge(clock=lambda:100.)
        view=dict(run_id='run',connected=True,_observed_at=100.,_slip_generation=3,
            snapshot=dict(lap_number=2,session_time=30.,on_track=True,is_replay=False,on_pit_road=False),
            _slip_publication=dict(run_id='run',generation=3,serial=1,rows=passes(),history=[]))
        value=bridge.sync(view,dict(card=True,border=True))
        self.assertFalse(value['live_enabled']);self.assertIsNone(value['active'])
        self.assertEqual(bridge.status()['last_offer_reason'],'LIVE_VALIDATION_REQUIRED')
        view['_slip_publication']['generation']=2
        bridge.sync(view,dict(card=True,border=True))
        self.assertEqual(bridge.status()['last_offer_reason'],'STALE_PUBLICATION')

    def test_controller_uses_same_wall_clock_domain_as_live_views(self):
        from overlay_control import OverlayController
        with patch('overlay_control.time',return_value=1_700_000_000.) as now:
            controller=OverlayController()
            view=dict(run_id='run',connected=True,_observed_at=now.return_value,
                      snapshot=dict(lap_number=1,session_time=10.))
            controller.slip.sync(view,{})
            self.assertTrue(controller.slip.context['source_fresh'])
            now.return_value+=2
            controller.slip.sync(view,{})
            self.assertFalse(controller.slip.context['source_fresh'])


class LiveIntegrationTests(unittest.TestCase):
    def test_frozen_sdk_metadata_reaches_strict_producer_without_backfill(self):
        from live_telemetry import CHANNELS
        from slip_live import frozen_observation
        from test_slip_live_passes import CORE,OPTIONAL_UNITS,producer,sample
        class FrozenSdk(dict): pass
        frame=sample(1)
        units={**CORE,**{name:allowed[0] for name,allowed in OPTIONAL_UNITS.items()}}
        sdk=FrozenSdk({CHANNELS[k]:v for k,v in frame.items() if k in CHANNELS})
        sdk.update(VelocityX=50.,VelocityY=-.5,YawRate=.3,SessionTick=10001)
        sdk._var_headers_dict={k:SimpleNamespace(unit=v,count=1) for k,v in units.items()}
        frame['yaw_rate']=.3
        for unit in ('%', 'unknown'):
            sdk._var_headers_dict['LapDistPct'].unit=unit
            observation=frozen_observation(sdk,set(sdk),frame,'iracing',1100.05)
            observation['session_epoch']='run-live'
            frame['slip_observation']=observation
            value=producer()
            result=value.ingest(frame,now=1100.05,occurred_at=1_700_000_000.)
            if unit=='%':
                self.assertEqual(value.status()['buffered'],1)
                self.assertNotIn('SOURCE_CHANNEL_OR_UNIT_UNVERIFIED',result['reason_codes'])
                self.assertIn('PlayerCarMyIncidentCount',observation['channel_units'])
            else:
                self.assertEqual(value.status()['buffered'],0)
                self.assertIn('SOURCE_CHANNEL_OR_UNIT_UNVERIFIED',result['reason_codes'])

    def test_driver_exit_invalidates_existing_lap_without_resetting_its_history(self):
        from live_telemetry import LiveTelemetry, CHANNELS
        from test_live_drive_lifecycle import FakeSdk
        from test_slip_live_passes import IDENTITY,CORNERS,SETUP,sample
        live=LiveTelemetry(clock=lambda:1_700_000_000.)
        self.addCleanup(live.stop)
        live.run_id='run-live';live.identity=IDENTITY
        live.corners.definitions=CORNERS
        live.radio.metadata['track_length_m']=1000.
        live._setup_fingerprint='a'*24;live._slip_setup=SETUP
        service=live.driving_learning
        frame=sample(200)
        service.observe_slip(IDENTITY,frame,live.run_id,CORNERS,1000.,1_700_000_000.,
            setup=SETUP,received_now=1110.)
        service.slip_queue.join()
        shadow=service.slip_shadow
        row=passes(source='IRACING_LIVE')[-1]
        row.update(session=service.slip_live.session,lap=1,validity='PROVISIONAL')
        from slip_history import clean_pass
        row=clean_pass(row)
        shadow.rows[row['id']]=row
        generation=shadow.generation
        frame=sample(201);frame['on_track']=False
        sdk=FakeSdk()
        sdk.values.update({CHANNELS[k]:v for k,v in frame.items() if k in CHANNELS})
        with patch('slip_live.frozen_observation',return_value=frame['slip_observation']), \
             patch('driving_service.time.monotonic',return_value=1110.05):
            live._read_tick(sdk)
        service.slip_queue.join()
        self.assertEqual(shadow.generation,generation)
        self.assertEqual(shadow.view(details=True)['passes'][0]['validity'],'INVALID')
        self.assertEqual(sdk.freeze_count,sdk.unfreeze_count)

    def test_frozen_samples_reach_existing_worker_and_shadow_file_without_enabling_hud(self):
        from driving_service import DrivingLearningService
        from test_slip_live_passes import IDENTITY,CORNERS,SETUP,sample
        import json
        folder=self.enterContext(tempfile.TemporaryDirectory())
        service=DrivingLearningService()
        self.addCleanup(service.close)
        service.slip_shadow.path=Path(folder)/'shadow.json'
        for index in range(401):
            frame=sample(index)
            service.observe_slip(IDENTITY,frame,'run-live',CORNERS,1000.,1_700_000_000+frame['session_time'],
                received_now=frame['session_time']+1000,setup=SETUP,
                safety={'no_question':False,'unknown_reasons':['NO_QUESTION']})
            service.slip_queue.join()
        value=service.slip_shadow.view(details=True)
        self.assertEqual(value['processed_windows'],2)
        self.assertTrue(value['passes'])
        self.assertEqual(value['recent'][0]['kind'],'exit')
        self.assertEqual(value['recent'][1]['kind'],'outcome')
        self.assertTrue(all(row['source']=='IRACING_LIVE' for row in value['passes']))
        self.assertTrue(all(row['validity']=='PROVISIONAL' for row in value['passes']))
        self.assertIn('NO_QUESTION',value['latest']['reason_codes'])
        saved=json.loads(service.slip_shadow.path.read_text('utf-8'))
        self.assertFalse(saved['live_enabled'])
        self.assertIsNone(service.slip.result)
        self.assertEqual(service.thread.name,'driving-learning')

    def test_live_ingestion_observes_safety_and_publishes_capability_without_source_commands(self):
        from live_telemetry import LiveTelemetry
        from test_slip_live_passes import IDENTITY,CORNERS,sample
        live=LiveTelemetry(clock=lambda:1_700_000_000.)
        self.addCleanup(live.stop)
        live.corners.lookup=lambda identity:CORNERS
        live.radio.metadata.update(track_length_m=1000.)
        frame=sample(1); frame['slip_observation']['received_monotonic_s']=10.
        with patch('driving_service.time.monotonic',return_value=10.):
            live.ingest(IDENTITY,frame)
        live.driving_learning.slip_queue.join()
        status=live.status()
        self.assertTrue(status['slip_safety']['available'])
        self.assertFalse(live.overlay_state()['_slip_safety']['no_question'])
        self.assertFalse(status['slip_shadow']['live_enabled'])
        self.assertEqual(status['slip_shadow']['run_id'],live.run_id)


if __name__=='__main__':unittest.main()
