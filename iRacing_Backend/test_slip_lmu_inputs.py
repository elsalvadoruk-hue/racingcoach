"""Synthetic native sections only. No SDK process, capture, journal or audio."""
from copy import deepcopy
import unittest
from unittest.mock import Mock,patch

from lmu_python_reader import FrameProcessor
from lmu_sdk_layout import load_layout
from slip_lmu_inputs import normalise_lmu_slip
from test_lmu_python_reader import base_frame


def reader_frame(layout,stamp=25.,pct=.2,scoring_age=.1):
    b=base_frame(layout)
    for key,value in {
        'telemetry.telemInfo[0].mElapsedTime':stamp,
        'telemetry.telemInfo[0].mLocalVel.z':-40.,
        'telemetry.telemInfo[0].mLocalVel.x':-1.,
        'telemetry.telemInfo[0].mLocalRot.y':-.3,
        'telemetry.telemInfo[0].mFrontTireCompoundIndex':2,
        'telemetry.telemInfo[0].mRearTireCompoundIndex':2,
        'scoring.scoringInfo.mCurrentET':stamp-scoring_age,
        'scoring.scoringInfo.mLapDist':1000.,
        'scoring.vehScoringInfo[0].mLapDist':pct*1000,
        'scoring.vehScoringInfo[0].mControl':0,
    }.items():b.set(key,value)
    for i in range(4):
        b.set(f'telemetry.telemInfo[0].mWheel[{i}].mTireLoad',3000.)
        b.set(f'telemetry.telemInfo[0].mWheel[{i}].mLongitudinalGroundVel',40.)
        b.set(f'telemetry.telemInfo[0].mWheel[{i}].mLateralGroundVel',1.)
    return b


class LmuInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        from pathlib import Path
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
        cls.addClassCleanup(delattr, cls, 'layout')
        cls.layout = layout

    def raw(self,age=.1):
        reader=FrameProcessor(self.layout,include_slip=True)
        tu,su=reader.validate_and_copy(reader_frame(self.layout,scoring_age=age).data)
        return reader.snapshot(tu,su)

    def test_native_section_timestamps_and_axes_are_preserved_without_verification(self):
        value=normalise_lmu_slip(self.raw())
        self.assertEqual(value['vx_mps'],40.)
        self.assertEqual(value['vy_mps'],-1.)
        self.assertAlmostEqual(value['yaw_left_radps'],.3)
        self.assertEqual(value['channel_timestamps_s'],dict(telemetry=25.,scoring=24.9,warning=25.,wheel=25.))
        self.assertAlmostEqual(value['channel_ages_s']['scoring'],.1)
        self.assertEqual(value['last_impact_et_raw'],0.)
        self.assertEqual(value['front_compound'],2)
        self.assertEqual(value['rear_compound'],2)
        self.assertEqual(len(value['source_session_key']),64)
        self.assertEqual([w['timestamp_s'] for w in value['wheels']],[25.]*4)
        for key in ('axis_verified','origin_verified','wheel_coordinates_verified','live_validated','coaching_eligible'):
            self.assertFalse(value[key])

    def test_A07_stale_scoring_keeps_its_own_clock(self):
        value=normalise_lmu_slip(self.raw(age=1.))
        self.assertEqual(value['channel_timestamps_s']['scoring'],24.)
        self.assertEqual(value['channel_ages_s']['scoring'],1.)

    def test_A12_missing_impact_and_warning_never_become_zero_or_healthy(self):
        raw=self.raw();raw['slip_observation'].pop('last_impact_et_raw');raw.pop('overheating')
        value=normalise_lmu_slip(raw)
        self.assertIsNone(value['last_impact_et_raw']);self.assertIsNone(value['overheating'])

    def test_native_rollback_and_recording_never_gain_live_capability(self):
        for raw,live,source,code in (({},True,'LMU_NATIVE','NATIVE_SLIP_UNAVAILABLE'),
                                     (self.raw(),False,'LMU_REPLAY','RECORDED_SOURCE_NOT_LIVE')):
            value=normalise_lmu_slip(raw,live=live)
            self.assertEqual(value['source'],source);self.assertIn(code,value['reason_codes'])
            self.assertFalse(value['supported']);self.assertFalse(value['coaching_eligible'])

    def test_malformed_optional_sections_stay_bounded_and_unknown(self):
        raw=self.raw();raw['slip_observation'].update(wheels=['bad']*4,channel_timestamps_s='bad')
        raw.update(vehicle_id=True,front_tyre_compound=True)
        value=normalise_lmu_slip(raw)
        self.assertIsNone(value['player_id']);self.assertIsNone(value['front_compound'])
        self.assertTrue(all(v is None for v in value['channel_timestamps_s'].values()))
        self.assertEqual(len(value['wheels']),4)

    def test_adapter_preserves_raw_clocks_even_when_compatibility_scoring_is_held(self):
        from lmu_irsdk import LmuIrsdk
        from test_lmu_irsdk import Source
        raw=self.raw();late=deepcopy(raw);late['telemetry_et']=26.
        late['slip_observation']['timestamp_s']=26.
        late['slip_observation']['channel_timestamps_s'].update(telemetry=26.,warning=26.,wheel=26.)
        sdk=LmuIrsdk(source_factory=lambda:Source([raw,late]),journal=Mock())
        sdk.lap_verdicts=Mock();self.addCleanup(sdk.shutdown)
        with patch.dict('os.environ',{'IRACING_SLIP_SHADOW':'1'}):
            sdk.startup();sdk.freeze_var_buffer_latest();sdk.freeze_var_buffer_latest()
        value=sdk.snapshot['slip_observation']
        self.assertAlmostEqual(value['channel_ages_s']['scoring'],1.1)
        self.assertEqual(value['channel_timestamps_s']['scoring'],24.9)
        self.assertFalse(value['live_validated'])

    def test_zero_wheel_fields_are_not_relabelled_as_measured_grip_or_verified_contact(self):
        raw=self.raw()
        for wheel in raw['slip_observation']['wheels']:wheel.update(load_n=0.,sliding_patch_fraction=0.)
        value=normalise_lmu_slip(raw)
        self.assertEqual(value['wheel_quality']['load_state'],'ALL_ZERO_UNCONFIRMED')
        self.assertEqual(value['wheel_quality']['sliding_fraction_state'],'ALL_ZERO_UNCONFIRMED')
        self.assertFalse(value['wheel_quality']['positive_load_observed'])
        self.assertEqual([w['load_n'] for w in value['wheels']],[0.]*4)
        self.assertFalse(value['coaching_eligible'])


if __name__=='__main__':unittest.main()
