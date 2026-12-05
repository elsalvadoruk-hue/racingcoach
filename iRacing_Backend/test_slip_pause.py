"""Actual reader pause lifecycle using fake SDK reads, never a game connection."""
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

from live_telemetry import LiveTelemetry, CHANNELS
from slip_history import clean_pass
from test_live_drive_lifecycle import FakeSdk
from test_slip_events import passes
from test_slip_live_passes import IDENTITY,CORNERS,SETUP,sample,producer,feed


class SlipPauseTests(unittest.TestCase):
    def test_repeated_replay_keeps_history_and_does_not_apply_replay_lap_or_missing_length(self):
        live=LiveTelemetry(clock=lambda:1_700_000_000.)
        self.addCleanup(live.stop)
        live.run_id='run-live';live.identity=IDENTITY
        live.corners.definitions=CORNERS
        live.radio.metadata['track_length_m']=1000.
        live._setup_fingerprint='a'*24;live._slip_setup=SETUP
        service=live.driving_learning
        frame=sample(900,lap=3,pct=.5)
        service.observe_slip(IDENTITY,frame,live.run_id,CORNERS,1000.,1_700_000_000.,
                             setup=SETUP,received_now=frame['session_time']+1000)
        service.slip_queue.join()
        shadow=service.slip_shadow
        for lap,state in ((2,'VALID'),(3,'PROVISIONAL')):
            raw=passes(source='IRACING_LIVE')[-1]
            raw.update(session=service.slip_live.session,lap=lap,validity=state)
            row=clean_pass(raw);shadow.rows[row['id']]=row
        generation=shadow.generation
        with tempfile.TemporaryDirectory() as folder:
            shadow.path=Path(folder)/'shadow.json'
            for i in range(5):
                # Replay may be watching an earlier COMPLETED lap. It cannot
                # invalidate that lap or replace live length/configuration.
                frame=sample(20+i,lap=2);frame['is_replay']=True
                sdk=FakeSdk();sdk.values.update({CHANNELS[k]:v for k,v in frame.items() if k in CHANNELS})
                with patch('slip_live.frozen_observation',return_value=frame['slip_observation']):
                    live._read_tick(sdk)
                service.slip_queue.join()
                self.assertEqual(sdk.freeze_count,sdk.unfreeze_count)
            self.assertEqual(shadow.generation,generation)
            self.assertEqual({row['lap']:row['validity'] for row in shadow.view(details=True)['passes']},
                             {2:'VALID',3:'INVALID'})
            self.assertEqual(service.slip_live.length,1000.)
            self.assertFalse(service.slip_live.blocked)
            self.assertEqual(service.slip_live.last_lap,3)
            self.assertIsNone(shadow.publication)
            saved=json.loads(shadow.path.read_text('utf-8'))
            self.assertEqual(saved['rows'],2)
            self.assertFalse(saved['live_enabled'])

    def test_pause_is_idempotent_resumes_partial_and_requires_next_full_lap(self):
        value=producer()
        feed(value,[sample(i,lap=1+i//400,pct=(i%400)/400) for i in range(501)])
        generation=value.generation
        first=value.pause('REPLAY')
        self.assertEqual(first['invalidate_laps'],((value.session,2),))
        self.assertIsNone(value.pause('REPLAY'))
        self.assertEqual(value.generation,generation)
        self.assertEqual(len(value.frames),0)
        jobs,_,complete=feed(value,[sample(i,lap=1+i//400,pct=(i%400)/400) for i in range(550,1201)])
        self.assertEqual(complete,[(value.session,3)])
        self.assertTrue(jobs)
        self.assertFalse(value.blocked)
        self.assertFalse(value.paused)

    def test_real_rewind_and_new_configuration_still_reset_or_block(self):
        value=producer();feed(value,[sample(20)])
        value.pause('OFF_TRACK')
        feed(value,[sample(10)])
        self.assertTrue(value.blocked)
        value.configure(IDENTITY,'next-run',CORNERS,1000.,setup=SETUP)
        self.assertFalse(value.blocked)
        self.assertIsNone(value.last_lap)

    def test_pausing_unconfigured_service_does_not_create_worker_or_run(self):
        from driving_service import DrivingLearningService
        service=DrivingLearningService();self.addCleanup(service.close)
        service.pause_slip('unknown','REPLAY',{})
        self.assertIsNone(service.thread)
        self.assertIsNone(service.slip_shadow.run_id)

    def test_first_sample_at_exit_has_no_complete_window_and_does_not_crash(self):
        value=producer()
        result=value.ingest(sample(260),now=1113.,occurred_at=1_700_000_000.)
        self.assertFalse(result['jobs'])
        self.assertIn('WINDOW_SAMPLES_MISSING',result['reason_codes'])

    def test_pause_invalidation_survives_full_queue_and_changed_setup_still_resets(self):
        from driving_service import DrivingLearningService
        service=DrivingLearningService();self.addCleanup(service.close)
        frame=sample(200)
        service.observe_slip(IDENTITY,frame,'run-live',CORNERS,1000.,1_700_000_000.,
                             setup=SETUP,received_now=1110.)
        service.slip_queue.join()
        row=passes(source='IRACING_LIVE')[-1]
        row.update(session=service.slip_live.session,lap=1,validity='PROVISIONAL')
        row=clean_pass(row);service.slip_shadow.rows[row['id']]=row
        generation=service.slip_shadow.generation
        import queue
        with patch.object(service.slip_queue,'put_nowait',side_effect=queue.Full):
            service.pause_slip('run-live','OFF_TRACK',{})
        self.assertEqual(service.slip_shadow.view(details=True)['passes'][0]['validity'],'INVALID')
        self.assertEqual(service.slip_shadow.generation,generation)
        self.assertEqual(service.slip_shadow.dropped,1)
        frame=sample(201);frame['setup_fingerprint']='b'*24
        service.observe_slip(IDENTITY,frame,'run-live',CORNERS,1000.,1_700_000_001.,
                             setup=SETUP,received_now=1110.05)
        service.slip_queue.join()
        self.assertGreater(service.slip_shadow.generation,generation)
        self.assertEqual(service.slip_shadow.view()['rows'],0)

    def test_resume_waits_for_missing_radio_length_without_erasing_previous_passes(self):
        from driving_service import DrivingLearningService
        service=DrivingLearningService();self.addCleanup(service.close)
        service.observe_slip(IDENTITY,sample(200),'run-live',CORNERS,1000.,1_700_000_000.,
                             setup=SETUP,received_now=1110.)
        service.slip_queue.join()
        generation=service.slip_shadow.generation
        service.pause_slip('run-live','REPLAY',{})
        service.slip_queue.join()
        for i in range(201,204):
            service.observe_slip(IDENTITY,sample(i),'run-live',CORNERS,None,1_700_000_001.,
                                 setup=SETUP,received_now=1110+i/20)
        service.slip_queue.join()
        self.assertEqual(service.slip_shadow.generation,generation)
        self.assertEqual(service.slip_live.length,1000.)
        self.assertTrue(service.slip_live.paused)
        service.observe_slip(IDENTITY,sample(204),'run-live',CORNERS,1000.,1_700_000_002.,
                             setup=SETUP,received_now=1110.2)
        service.slip_queue.join()
        self.assertEqual(service.slip_shadow.generation,generation)
        self.assertFalse(service.slip_live.paused)


if __name__=='__main__':unittest.main()
