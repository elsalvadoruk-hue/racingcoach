"""Explicit LMU test recording over the existing adapter; synthetic frames only."""
import json
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from lmu_journal import FrameJournal
from lmu_routes import register_routes
from test_lmu_irsdk import Source
from test_slip_lmu_inputs import reader_frame


class LmuSlipJournalTests(unittest.TestCase):
    def journal(self):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        return FrameJournal(folder.name,clock=lambda:100.)

    def rows(self,journal):
        return [json.loads(line) for line in journal.path.read_text(encoding='utf-8').splitlines()]

    def test_standard_recording_does_not_include_explicit_test_dynamics(self):
        journal=self.journal();self.addCleanup(journal.stop)
        journal.start()
        journal.write({'telemetry_et':10.},slip_observation={'vx_mps':40.})
        journal.stop()
        self.assertNotIn('slip_observation',self.rows(journal)[1]['snapshot'])
        self.assertEqual(journal.status()['profile'],'standard')

    def test_profile_is_explicit_and_never_takes_over_another_recording(self):
        journal=self.journal();self.addCleanup(journal.stop)
        self.assertFalse(journal.status()['recording'])
        self.assertIn('slip-test',journal.status()['supported_profiles'])
        journal.start()
        path=journal.path
        with self.assertRaises(ValueError):journal.start(profile='slip-test')
        with self.assertRaises(ValueError):journal.start(profile='standard',require_idle=True)
        self.assertTrue(journal.status()['recording']);self.assertEqual(journal.path,path)
        with self.assertRaises(ValueError):journal.start(profile='typo')

    def test_test_profile_preserves_missing_and_unverified_source(self):
        journal=self.journal();self.addCleanup(journal.stop)
        journal.start(profile='slip-test')
        journal.write({'telemetry_et':10.},slip_observation=None)
        journal.stop()
        row=self.rows(journal)[1]
        self.assertIsNone(row['snapshot']['slip_observation'])
        self.assertEqual(self.rows(journal)[0]['capture_profile'],'slip-test')
        self.assertFalse(self.rows(journal)[0]['live_coaching_enabled'])
        self.assertEqual(journal.status()['slip_body_rows'],0)

    def test_stop_receipt_cannot_stop_an_unrelated_recording(self):
        journal=self.journal();self.addCleanup(journal.stop)
        journal.start(profile='slip-test')
        with self.assertRaises(ValueError):journal.stop(expected_profile='standard')
        with self.assertRaises(ValueError):journal.stop(expected_path='wrong.jsonl')
        self.assertTrue(journal.status()['recording'])
        result=journal.stop(expected_profile='slip-test',expected_path=str(journal.path))
        self.assertFalse(result['recording'])

    def test_actual_adapter_records_raw_section_clocks_before_scoring_hold(self):
        from lmu_irsdk import LmuIrsdk
        from lmu_python_reader import FrameProcessor
        from lmu_sdk_layout import load_layout
        import os
        import lmu_sdk_layout as sdk

        headers = os.environ.get('LMU_TEST_SDK_DIR')
        if not headers:
            layout = load_layout()
        else:
            snapshot = Path(__file__).resolve().parents[1] / 'logs/full-code-voice-audit-20261211/global-backend-parallel-v1/diagnostic-sdk-headers'
            if headers != str(snapshot) or snapshot.resolve(strict=True) != snapshot:
                raise ValueError('Unexpected offline header fixture')
            with sdk._GUARD:
                saved = [(table, tuple((k, id(v)) for k, v in table.items()))
                         for table in (sdk._CACHE, sdk._DEPENDENCIES)]
                try:
                    with patch.dict(sdk._CACHE, clear=True), patch.dict(sdk._DEPENDENCIES, clear=True):
                        layout = load_layout(snapshot, use_cache=False)
                finally:
                    if any(tuple((k, id(v)) for k, v in table.items()) != before for table, before in saved):
                        raise AssertionError('Layout cache restoration failed')
            if layout.fingerprint != '3ebcde098c35f8a691d5a8b4205e3fb731a01560cad1a0151c18cbff704ab008' or tuple(layout.dependencies) != tuple(sdk.HEADERS):
                raise AssertionError('Unexpected offline layout')
        processor=FrameProcessor(layout,include_slip=True)
        tu,su=processor.validate_and_copy(reader_frame(layout).data)
        raw=processor.snapshot(tu,su)
        journal=self.journal();self.addCleanup(journal.stop)
        journal.start(profile='slip-test')
        sdk=LmuIrsdk(source_factory=lambda:Source([raw]),journal=journal,clock=lambda:100.)
        sdk.lap_verdicts=Mock();self.addCleanup(sdk.shutdown)
        with patch.dict('os.environ',{'IRACING_SLIP_SHADOW':'1'}):
            sdk.startup();sdk.freeze_var_buffer_latest()
        journal.stop()
        observation=self.rows(journal)[1]['snapshot']['slip_observation']
        self.assertEqual(observation['vx_mps'],40.)
        self.assertEqual(observation['vy_mps'],-1.)
        self.assertEqual(observation['channel_timestamps_s']['scoring'],24.9)
        self.assertEqual(observation['channel_timestamps_s']['telemetry'],25.)
        self.assertEqual(len(observation['wheels']),4)
        self.assertFalse(observation['axis_verified']);self.assertFalse(observation['coaching_eligible'])
        self.assertEqual(journal.status()['slip_body_rows'],1)
        self.assertEqual(journal.status()['slip_wheel_rows'],1)

    def test_byte_limit_still_closes_an_explicit_test_recording(self):
        journal=self.journal();self.addCleanup(journal.stop)
        journal.start(profile='slip-test')
        with patch('lmu_journal.LIMIT_BYTES',1):journal.write({'telemetry_et':10.},slip_observation=None)
        self.assertFalse(journal.status()['recording'])
        self.assertEqual(journal.status()['reason'],'LIMIT_REACHED')

    def test_slip_payload_preserves_source_and_own_state_without_full_field_replay_data(self):
        from test_lmu_slip_test_tool import observation,IDENTITY
        source=observation();frame=dict(telemetry_et=10.,scoring_et=9.9,in_pits=False,
            lap_distance_m=450.,track_length_m=1000.,lap_start_et=1.,scoring_lap_start_et=1.,
            total_laps=1,count_lap_flag=2,gear=4,brake_ratio=.2,throttle_ratio=.4,
            steering_ratio=-.1,fuel_l=20.,front_tyre_compound=0,rear_tyre_compound=0,
            slip_test_identity=IDENTITY,traffic={'status':'AVAILABLE','vehicles':[1,2]},
            scoring_cars=[{'vehicle_id':i,'extra':'x'*400} for i in range(35)])
        original=deepcopy(frame);journal=self.journal();journal.start(profile='slip-test')
        journal.write(frame,slip_observation=source);journal.stop();rows=self.rows(journal)
        stored=rows[1]['snapshot']
        self.assertNotIn('traffic',stored);self.assertNotIn('scoring_cars',stored)
        for key in original.keys()-{'traffic','scoring_cars'}:self.assertEqual(stored[key],original[key])
        self.assertEqual(stored['slip_observation'],source);self.assertEqual(frame,original)
        self.assertEqual(rows[0]['capture_payload'],'slip-source-v2')
        self.assertFalse(rows[0]['radio_replay_supported'])
        standard=self.journal();standard.start();standard.write(frame);standard.stop()
        self.assertEqual(self.rows(standard)[1]['snapshot'],original)

    def test_realistic_large_grid_does_not_end_slip_capture_before_same_bounded_test_budget(self):
        from test_lmu_slip_test_tool import observation
        journal=self.journal();self.addCleanup(journal.stop)
        journal.start(profile='slip-test')
        frame=dict(telemetry_et=10.,in_pits=False,scoring_cars=[{'vehicle_id':i,'fields':'x'*450} for i in range(35)])
        with patch('lmu_journal.LIMIT_BYTES',128*1024):
            for i in range(40):
                frame['telemetry_et']=10.+i*.05
                journal.write(frame,slip_observation=observation(frame['telemetry_et']))
        self.assertTrue(journal.status()['recording']);self.assertEqual(journal.status()['frames'],40)
        journal.stop();self.assertLess(journal.path.stat().st_size,128*1024)

    def test_zero_load_counts_presence_without_claiming_contact(self):
        from test_lmu_slip_test_tool import observation
        journal=self.journal();journal.start(profile='slip-test');source=observation()
        for wheel in source['wheels']:wheel['load_n']=0.
        journal.write({'telemetry_et':10.},slip_observation=source)
        state=journal.stop()
        self.assertEqual(state['slip_wheel_rows'],1)
        self.assertEqual(state['slip_wheel_positive_load_rows'],0)
        self.assertEqual(state['slip_wheel_zero_load_rows'],1)

    def test_existing_routes_require_an_explicit_profile_and_check_stop_ownership(self):
        journal=self.journal();self.addCleanup(journal.stop)
        app=FastAPI();register_routes(app)
        with patch('lmu_irsdk.shared',return_value=Mock(journal=journal)):
            client=TestClient(app)
            self.assertFalse(client.get('/api/lmu/live/journal').json()['recording'])
            result=client.post('/api/lmu/live/journal/start',json={'profile':'slip-test'})
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.json()['profile'],'slip-test')
            self.assertEqual(client.post('/api/lmu/live/journal/stop',json={'expected_profile':'standard'}).status_code,409)
            self.assertTrue(journal.status()['recording'])
            self.assertEqual(client.post('/api/lmu/live/journal/start',json={'profile':'other'}).status_code,422)
            self.assertEqual(client.post('/api/lmu/live/journal/start',json={'profile':'slip-test','require_idle':True}).status_code,409)
            self.assertEqual(client.post('/api/lmu/live/journal/stop',json={
                'expected_profile':'slip-test','expected_path':str(journal.path)}).status_code,200)


if __name__=='__main__':unittest.main()
