"""Actual reader/adapter/frozen/live/worker code with synthetic source bytes."""
from copy import deepcopy
import os
import unittest
from unittest.mock import Mock,patch

import lmu_sdk_layout
from live_telemetry import CHANNELS,LiveTelemetry
from lmu_irsdk import LmuIrsdk
from lmu_python_reader import FrameProcessor
from lmu_sdk_layout import load_layout
from slip_live import frozen_observation
from slip_history import digest
from slip_shadow import SlipShadow
from test_lmu_irsdk import Source
from test_slip_lmu_inputs import reader_frame
from test_slip_lmu_passes import CORNERS,IDENTITY,SOURCE,sample


class LmuWiringTests(unittest.TestCase):
    def live(self):
        now=[1700000100.]
        live=LiveTelemetry(clock=lambda:now[0]);self.addCleanup(live.stop)
        live.game='lmu';live.run_id='run-lmu';live.identity=dict(IDENTITY,session_num=None)
        live.corners.definitions=deepcopy(CORNERS);live.radio.metadata['track_length_m']=1000.
        return live,now

    def test_reader_through_real_worker_produces_only_unverified_lmu_observations(self):
        # The offline fixture applies only to this parse. Keep SDK discovery unchanged.
        headers = os.environ.get('LMU_TEST_SDK_DIR')
        with lmu_sdk_layout._GUARD, patch.dict(lmu_sdk_layout._CACHE, clear=True), \
                patch.dict(lmu_sdk_layout._DEPENDENCIES, clear=True):
            layout = load_layout(headers, use_cache=False)
        if headers:
            self.assertEqual(layout.fingerprint, '3ebcde098c35f8a691d5a8b4205e3fb731a01560cad1a0151c18cbff704ab008')
        processor=FrameProcessor(layout,include_slip=True)
        raw=[]
        for i in range(401):
            b=reader_frame(layout,stamp=100+i*.05,pct=i/400)
            b.set('telemetry.telemInfo[0].mUnfilteredThrottle',.1 if i<200 else .6)
            b.set('telemetry.telemInfo[0].mUnfilteredBrake',.1 if i<160 else 0.)
            tu,su=processor.validate_and_copy(b.data);raw.append(processor.snapshot(tu,su))
        sdk=LmuIrsdk(source_factory=lambda:Source(raw),journal=Mock(),clock=lambda:1.)
        sdk.lap_verdicts=Mock();self.addCleanup(sdk.shutdown)
        self.enterContext(patch.dict('os.environ',{'IRACING_SLIP_SHADOW':'1'}))
        live,now=self.live();service=live.driving_learning
        service.slip_shadow = SlipShadow(path=None)
        sdk.startup()
        for i in range(401):
            sdk.freeze_var_buffer_latest()
            frame={key:sdk[name] for key,name in CHANNELS.items()}
            now[0]=1700000100+i*.05
            frame['slip_observation']=dict(frozen_observation(sdk,set(sdk.var_headers_names),frame,'lmu',1100+i*.05),session_epoch='run-lmu')
            with patch('driving_service.time.monotonic',return_value=1100+i*.05):
                live._observe_slip(IDENTITY,frame,now[0])
            service.slip_queue.join()
        report=service.slip_shadow.view(details=True)
        self.assertIsNone(report['failure']);self.assertEqual(report['processed_windows'],2)
        self.assertTrue(report['passes']);self.assertEqual({r['source'] for r in report['passes']},{'LMU_PYTHON'})
        self.assertTrue(all(not any(r['checks'].values()) for r in report['passes']))
        question = service.slip_shadow.question_context()['slip_question']
        self.assertEqual(question['source'], 'LMU_PYTHON')
        self.assertEqual(question['source_basis'], 'lmu_sdk_body_beta_v1')
        self.assertFalse(any(question['checks'].values()))
        self.assertFalse(report['live_enabled']);self.assertFalse(report['learning_eligible'])
        self.assertIsNone(service.slip_live.run_id)
        self.assertIs(service._slip_producer,service.slip_lmu)

    def test_L17_duplicate_live_ingest_dispatches_lifecycle_without_other_consumers(self):
        self.enterContext(patch.dict('os.environ',{'IRACING_SLIP_SHADOW':'1'}))
        live,now=self.live();service=live.driving_learning
        service.slip_shadow = SlipShadow(path=None)
        for i in range(401):
            f=sample(i)
            service.observe_slip(IDENTITY,f,'run-lmu',CORNERS,1000.,1700000000+f['session_time'],
                                 received_now=f['session_time']+1000)
            service.slip_queue.join()
        before=service.slip_shadow.view(details=True)['passes'];self.assertTrue(before)
        old=sample(400);live.samples.append(old);live.last_clock=old['session_time']
        late=deepcopy(old);late['slip_observation']['count_lap_flag']=0
        with patch('driving_service.time.monotonic',return_value=1120.),patch.object(live.radio,'ingest') as radio:
            live.ingest(IDENTITY,late)
            radio.assert_not_called()
        service.slip_queue.join()
        self.assertEqual(len(live.samples),1)
        rows=service.slip_shadow.view(details=True)['passes']
        self.assertTrue(rows);self.assertTrue(all(r['validity']=='INVALID' for r in rows))
        self.assertEqual([r['metrics'] for r in before],[r['metrics'] for r in rows])

    def test_source_change_reset_blocks_queued_old_result_and_pause_uses_lmu_producer(self):
        live,now=self.live();service=live.driving_learning
        for i in range(200):
            f=sample(i)
            service.observe_slip(IDENTITY,f,'run-lmu',CORNERS,1000.,1700000000+f['session_time'],
                                 received_now=f['session_time']+1000)
        service.slip_queue.join();old_session=service.slip_lmu.session;generation=service.slip_shadow.generation
        f=sample(201);f['slip_observation']['source_session_key']=digest(['other-source'])
        service.observe_slip(IDENTITY,f,'run-lmu',CORNERS,1000.,1700000110.05,received_now=1110.05)
        service.slip_queue.join()
        self.assertNotEqual(service.slip_lmu.session,old_session)
        self.assertGreater(service.slip_shadow.generation,generation)
        service.pause_slip('run-lmu','REPLAY',{})
        self.assertTrue(service.slip_lmu.paused);self.assertIn((service.slip_lmu.session,1),service.slip_shadow.invalidated)
        self.assertEqual(len(service.slip_lmu.frames),0)
        service.slip_queue.join()
        live._reset_live('TEST_RESET')
        self.assertIsNone(service.slip_lmu.run_id)


if __name__=='__main__':unittest.main()
