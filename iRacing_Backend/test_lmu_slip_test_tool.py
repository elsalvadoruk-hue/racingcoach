"""Monza/M4 workflow on temporary recordings and mocked local HTTP only."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from lmu_journal import FrameJournal
from scripts import lmu_slip_test as tool


IDENTITY=dict(game='lmu',track_path='lmu-track-autodromo-nazionale-monza',car_path='lmu-car-bmw-m4-lmgt3')
PREPARE=lambda:dict(state='READY',attached=False,header_fingerprint='synthetic')


def observation(t=10.):
    return dict(source='LMU_PYTHON',source_session_key='a'*64,player_id=2,timestamp_s=t,
        telemetry_timestamp_s=t,scoring_timestamp_s=t-.1,channel_timestamps_s=dict(telemetry=t,scoring=t-.1,warning=t,wheel=t),
        vx_mps=40.,vy_mps=1.,yaw_left_radps=.2,realtime=True,paused=False,control_code=0,
        lap_invalidated=False,overheating=False,parts_detached=False,last_impact_et_raw=0.,scoring_lap_number=2,
        axis_verified=False,origin_verified=False,wheel_coordinates_verified=False,live_validated=False,coaching_eligible=False,
        wheels=[dict(position=p,longitudinal_ground_mps=40.,lateral_ground_mps=1.,load_n=3000.,
                     flat=False,detached=False,timestamp_s=t) for p in tool.POSITIONS])


class ToolTests(unittest.TestCase):
    def folder(self):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup);return Path(folder.name)

    def recording(self,modify=None,*,profile='slip-test',stopped=True):
        now=[100.];j=FrameJournal(self.folder(),clock=lambda:now[0]);self.addCleanup(j.stop)
        j.start(profile=profile)
        for i in range(4):
            now[0]=100.+i*.05;t=10.+i*.05;obs=observation(t)
            if modify:modify(i,obs)
            j.write(dict(telemetry_et=t,in_pits=False,steering_ratio=-.1,slip_test_identity=IDENTITY),slip_observation=obs)
        if stopped:j.stop()
        else:j.handle.flush()
        return j.path

    def api(self,*,live=None,journal=None):
        state=journal or dict(recording=False,supported_profiles=['standard','slip-test'])
        context=live or dict(connected=True,game='lmu',identity=IDENTITY,captured_at=100.,
                            snapshot=dict(wall_time=100.,on_track=True,is_replay=False,slip_observation=observation()))
        def call(path,body=None):
            if path=='/api/lmu/live/journal':return state
            if path=='/api/live-coach/status':return context
            if path=='/api/lmu/live/journal/start':return dict(recording=True,profile='slip-test',path='fixture.jsonl')
            raise AssertionError(path)
        return Mock(side_effect=call)

    def test_recording_start_checks_identity_and_channels_before_request(self):
        api=self.api();folder=self.folder()
        result=tool.start(api=api,folder=folder,preflight=PREPARE)
        self.assertEqual(result['state'],'RECORDING')
        self.assertFalse(result['live_coaching_enabled'])
        self.assertEqual(api.call_args.args[0],'/api/lmu/live/journal/start')
        active=json.loads((folder/'active.json').read_text(encoding='utf-8'))
        receipt=json.loads(Path(active['receipt']).read_text(encoding='utf-8'))
        self.assertEqual(receipt['path'],'fixture.jsonl')

    def test_unsupported_app_existing_capture_wrong_car_and_missing_source_never_start(self):
        cases=[self.api(journal=dict(recording=False)),self.api(journal=dict(recording=True,supported_profiles=['slip-test'])),
            self.api(live=dict(connected=True,game='iracing',identity=IDENTITY)),
            self.api(live=dict(connected=True,game='lmu',identity={**IDENTITY,'car_path':'lmu-car-porsche'})),
            self.api(live=dict(connected=True,game='lmu',identity=IDENTITY,snapshot={}))]
        for api in cases:
            with self.subTest(calls=api.call_count),self.assertRaises(ValueError):tool.start(api=api,folder=self.folder(),preflight=PREPARE)
            self.assertFalse(any(c.args[0].endswith('/start') for c in api.call_args_list))

    def test_missing_wheel_or_unknown_track_never_starts(self):
        obs=observation();obs['wheels'][2]['lateral_ground_mps']=None
        api=self.api(live=dict(connected=True,game='lmu',identity=IDENTITY,captured_at=100.,
            snapshot=dict(wall_time=100.,on_track=True,is_replay=False,slip_observation=obs)))
        with self.assertRaises(ValueError):tool.start(api=api,folder=self.folder(),preflight=PREPARE)
        self.assertFalse(tool.identity_matches({**IDENTITY,'track_path':'lmu-track-monza-junior'}))

    def test_complete_capture_has_measured_cadence_and_never_authorizes_coaching(self):
        path=self.recording();before=path.read_bytes();mtime=path.stat().st_mtime_ns
        result=tool.analyse(path)
        self.assertEqual(result['source_frames'],4)
        self.assertEqual(result['body_present_rows'],4);self.assertEqual(result['wheel_present_rows'],4)
        self.assertAlmostEqual(result['observed_hz'],20.)
        self.assertEqual(result['directions']['left'],4)
        self.assertFalse(result['activation_eligible']);self.assertFalse(result['axis_verified'])
        self.assertEqual(path.read_bytes(),before);self.assertEqual(path.stat().st_mtime_ns,mtime)

    def test_scoring_only_rows_gaps_damage_and_absent_wheels_stay_distinct(self):
        def change(i,obs):
            if i==1:obs['timestamp_s']=obs['telemetry_timestamp_s']=obs['channel_timestamps_s']['telemetry']=10.
            if i==2:
                obs['channel_timestamps_s']['scoring']=5.
                obs['wheels'][0]['load_n']=0.;obs['wheels'][1]['lateral_ground_mps']=None
                obs['last_impact_et_raw']=None
            if i==3:obs['timestamp_s']=obs['telemetry_timestamp_s']=obs['channel_timestamps_s']['telemetry']=11.
        result=tool.analyse(self.recording(change))
        self.assertEqual(result['counts']['scoring_only_or_duplicate_rows'],1)
        self.assertEqual(result['exclusions']['SCORING_STALE_OR_MISSING'],2)
        self.assertGreater(result['exclusions']['SOURCE_GAP_OVER_250MS'],0)
        self.assertEqual(result['exclusions']['IMPACT_CHANNEL_MISSING'],1)
        self.assertEqual(result['wheels']['RF']['missing'],1)

    def test_standard_active_and_broken_capture_are_not_complete_test_data(self):
        with self.assertRaises(ValueError):tool.analyse(self.recording(profile='standard'))
        with self.assertRaises(ValueError):tool.analyse(self.recording(stopped=False))
        path=self.recording();data=path.read_text(encoding='utf-8').splitlines();row=json.loads(data[2]);row['sequence']=42
        data[2]=json.dumps(row);path.write_text('\n'.join(data)+'\n',encoding='utf-8')
        with self.assertRaises(ValueError):tool.analyse(path)

    def test_stop_refuses_to_take_over_other_capture(self):
        folder=self.folder();receipt=folder/'receipt.json'
        tool.write_json(receipt,dict(path='old.jsonl'))
        tool.write_json(folder/'active.json',dict(receipt=str(receipt)))
        api=Mock(return_value=dict(profile='slip-test',path='another.jsonl',recording=True))
        with self.assertRaises(ValueError):tool.stop(api=api,folder=folder)
        self.assertEqual(api.call_count,1)

    def test_stop_creates_review_from_its_own_saved_capture_without_deletion(self):
        folder=self.folder();path=self.recording();receipt=folder/'receipt.json'
        tool.write_json(receipt,dict(path=str(path)))
        tool.write_json(folder/'active.json',dict(receipt=str(receipt)))
        api=Mock(side_effect=[dict(profile='slip-test',path=str(path),recording=True),dict(recording=False,reason='STOPPED')])
        result=tool.stop(api=api,folder=folder)
        self.assertEqual(result['state'],'REVIEW_REQUIRED')
        self.assertTrue(Path(result['report']).is_file());self.assertTrue(path.is_file())
        self.assertEqual(api.call_args.args[1],dict(expected_profile='slip-test',expected_path=str(path)))

    def test_all_zero_load_is_reported_as_unknown_contact_and_retains_body_observations(self):
        def zero(i,obs):
            for wheel in obs['wheels']:wheel.update(load_n=0.,sliding_patch_fraction=0.)
        result=tool.analyse(self.recording(zero))
        self.assertEqual(result['wheel_load_state_counts'],{'ALL_ZERO_UNCONFIRMED':4})
        self.assertEqual(result['source_readiness']['body_observation'],'AVAILABLE')
        self.assertEqual(result['source_readiness']['wheel_contact'],'UNCONFIRMED')
        self.assertEqual(result['diagnostic_body_beta_deg']['count'],4)
        self.assertFalse(result['activation_eligible'])
        self.assertIn('WHEEL_LOAD_ZERO_UNCONFIRMED',result['exclusions'])
        self.assertNotIn('WHEEL_UNLOADED_OR_UNKNOWN',result['exclusions'])

    def test_start_can_record_unconfirmed_zero_channels_but_warns_before_physics_use(self):
        source=observation()
        for wheel in source['wheels']:wheel.update(load_n=0.,sliding_patch_fraction=0.)
        api=self.api(live=dict(connected=True,game='lmu',identity=IDENTITY,captured_at=100.,
            snapshot=dict(wall_time=100.,on_track=True,is_replay=False,slip_observation=source)))
        result=tool.start(api=api,folder=self.folder(),preflight=PREPARE)
        self.assertEqual(result['state'],'RECORDING')
        self.assertIn('WHEEL_LOAD_ZERO_UNCONFIRMED',result['warnings'])
        self.assertFalse(result['live_coaching_enabled'])


if __name__=='__main__':unittest.main()
