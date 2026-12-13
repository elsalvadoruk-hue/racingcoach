"""Exact design boundaries using synthetic arrays and a fake Windows API.

Installed SDK headers are read only; mutations exist only in temporary copies.
No real SDK attachment, sound, private history or physical approval is used.
"""
from copy import deepcopy
from dataclasses import replace
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from corner_events import RawLap
from lmu_python_reader import PythonSharedMemorySource
from lmu_sdk_layout import HEADERS, LayoutUnsupported, load_layout
from lmu_shared_memory import LmuLiveUnavailable, resolve_sdk_dir
from slip_analysis import corner_summary
from slip_angle import sustained_peak
from slip_inputs import SlipTrace
from slip_lmu_inputs import normalise_lmu_slip
from slip_measurements import measure_inputs
from test_lmu_python_reader import FakeWindows, base_frame


def phase_fixture(hz):
    relative = np.arange(6*hz+1)/hz
    clock = 100.+relative
    pct = .1+.02*relative
    channels = {
        'SteeringWheelAngle': np.interp(relative, [0,1,2,4,5,6], [0,0,.4,.4,.1,0]),
        'YawRate': np.full(len(clock), .1),
        'Brake': np.where(relative < 2.5, .4, 0.),
        'Throttle': np.where(relative >= 3.5, .6, 0.),
    }
    values = np.ones(len(clock))
    trace = SlipTrace(clock, pct, values.copy(), values.copy(), values,
                      np.ones(len(clock), dtype=int), np.full(len(clock), '', dtype=object),
                      hz, dict(source='SYNTHETIC', coaching_eligible=False))
    raw = RawLap(clock, pct, channels, 1/hz, 1000., 'NATIVE')
    corner = dict(id='T1', entry_pct=.12, apex_pct=.16, exit_pct=.2)
    window = dict(start_pct=.1, end_pct=.22)
    events = dict(brake_release=dict(pct=.15))
    return relative, trace, raw, corner, window, events


class PhaseBoundaryTests(unittest.TestCase):
    def test_N12_cross_phase_plateau_is_not_a_single_phase_sustained_peak(self):
        for hz in (20, 60):
            with self.subTest(hz=hz):
                relative, trace, raw, corner, _, events = phase_fixture(hz)
                # A genuine .4-second plateau straddles the 2.5-second release.
                trace.relative_deg[(relative >= 2.3) & (relative <= 2.7)] = 8.
                combined = sustained_peak(trace.time_s, trace.relative_deg, nominal_hz=hz)
                self.assertAlmostEqual(combined.value_deg, 8.)
                summary = corner_summary(trace, corner['entry_pct'], corner['apex_pct'],
                                         corner['exit_pct'], raw=raw, events=events)
                self.assertEqual(set(summary['phases']), {'entry', 'mid', 'exit'})
                self.assertAlmostEqual(summary['peak']['value_deg'], 1.)
                for phase, lower, upper in (('entry',101.,102.5), ('mid',102.5,103.5), ('exit',103.5,105.)):
                    peak = summary['phases'][phase]
                    self.assertIsNotNone(peak)
                    self.assertAlmostEqual(peak['value_deg'], 1.)
                    self.assertGreaterEqual(peak['start_s'], lower)
                    self.assertLessEqual(peak['end_s'], upper)
                self.assertFalse(summary['coaching_eligible'])

    def test_N12_exit_braking_and_exit_peak_do_not_replace_turnin_brake(self):
        for hz in (20, 60):
            with self.subTest(hz=hz):
                relative, trace, raw, corner, window, events = phase_fixture(hz)
                before = measure_inputs(raw, corner, window)
                trace.relative_deg[(relative >= 4.) & (relative <= 4.6)] = 5.
                raw.channels['Brake'][relative >= 3.8] = .9
                summary = corner_summary(trace, corner['entry_pct'], corner['apex_pct'],
                                         corner['exit_pct'], raw=raw, events=events)
                after = measure_inputs(raw, corner, window)
                self.assertEqual(summary['peak']['phase'], 'exit')
                self.assertAlmostEqual(summary['peak']['value_deg'], 5.)
                self.assertGreaterEqual(summary['peak']['start_s'], 104.)
                self.assertEqual(after['turnin'], before['turnin'])
                self.assertAlmostEqual(after['turnin']['time_s'], 101.5)
                self.assertAlmostEqual(after['metrics']['brake_at_turnin'], .4)
                self.assertEqual(after['metrics']['brake_at_turnin'], before['metrics']['brake_at_turnin'])
                # A measured zero at turn-in likewise stays zero despite exit braking.
                raw.channels['Brake'][relative < 2.5] = 0.
                self.assertEqual(measure_inputs(raw, corner, window)['metrics']['brake_at_turnin'], 0.)
                self.assertFalse(summary['coaching_eligible'])


_SDK = resolve_sdk_dir()
_HAS_SDK = all((_SDK/name).is_file() for name in HEADERS)


@unittest.skipUnless(os.name == 'nt' and _HAS_SDK, 'Windows and installed headers required; no real game attachment')
class OptionalReaderBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.layout = load_layout(_SDK)

    def copied_headers(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='slip-adapter-edges-')))
        for name in HEADERS:
            shutil.copyfile(_SDK/name, folder/name)
        return folder

    def mutate_lateral(self, folder, replacement):
        path = folder/'InternalsPlugin.hpp'
        source = path.read_text(encoding='utf-8-sig')
        original = 'double mLateralGroundVel;'
        self.assertEqual(source.count(original), 1)
        path.write_text(source.replace(original, replacement), encoding='utf-8')

    def source(self, layout, *, folder=None, frame=None):
        frame = base_frame(layout) if frame is None else frame
        api = FakeWindows(layout, frame.data)
        source = PythonSharedMemorySource(sdk_dir=folder, api=api)
        self.addCleanup(source.close)
        return source, api

    def test_A03_optional_scalar_changed_to_array_is_withheld_in_full_reader(self):
        for count in (1, 2):
            with self.subTest(count=count):
                folder = self.copied_headers()
                self.mutate_lateral(folder, f'double mLateralGroundVel[{count}];')
                layout = load_layout(folder)
                frame = base_frame(layout)
                for i in range(4):
                    prefix = f'telemetry.telemInfo[0].mWheel[{i}].'
                    frame.set(prefix+'mLateralGroundVel', [100.+i+j for j in range(count)])
                    frame.set(prefix+'mLongitudinalGroundVel', 40.+i)
                source, _ = self.source(layout, folder=folder, frame=frame)
                with patch.dict(os.environ, {'IRACING_SLIP_SHADOW':'1'}), source:
                    result = source.read()
                self.assertEqual(result['speed_mps'], 5.)
                self.assertEqual(result['fuel_l'], 25.5)
                for i, wheel in enumerate(result['slip_observation']['wheels']):
                    self.assertIsNone(wheel['lateral_ground_mps'])
                    self.assertEqual(wheel['longitudinal_ground_mps'], 40.+i)
                self.assertFalse(normalise_lmu_slip(result)['capabilities']['wheel_angle'])

    def test_A03_changed_optional_array_or_offset_closes_before_native_copy(self):
        for replacement in ('double mLateralGroundVel[2];',
                            'double slipQaPadding; double mLateralGroundVel;'):
            with self.subTest(replacement=replacement):
                folder = self.copied_headers()
                layout = load_layout(folder)
                source, api = self.source(layout, folder=folder)
                with patch.dict(os.environ, {'IRACING_SLIP_SHADOW':'1'}), source:
                    self.assertIsNotNone(source.read())
                    self.mutate_lateral(folder, replacement)
                    changed = load_layout(folder)
                    self.assertNotEqual(layout.fingerprint, changed.fingerprint)
                    with patch.object(source._dll, 'lmu_copy_locked', side_effect=AssertionError('changed layout must not be copied')):
                        with self.assertRaises(LmuLiveUnavailable) as error:
                            source.read()
                    self.assertEqual(error.exception.code, 'ABI_MISMATCH')
                    self.assertIsNone(source._handle)
                    self.assertIsNone(source._processor)
                self.assertEqual(len(api.closed), 6)
                self.assertEqual(len(api.unmapped), 2)

    def test_A03_overlapping_optional_offset_rejects_decoder_before_copy(self):
        layout = deepcopy(self.layout)
        wheel = layout.types['TelemWheelV01']
        field = wheel.fields['mLateralGroundVel']
        wheel.fields[field.name] = replace(field, offset=wheel.fields['mPressure'].offset)
        source, api = self.source(layout)
        with patch('lmu_python_reader.load_layout', return_value=layout), patch.dict(os.environ, {'IRACING_SLIP_SHADOW':'1'}):
            # Corrupt in-memory schema metadata, independently of header hashing.
            source.probe()
            with patch.object(source._dll, 'lmu_copy_locked', side_effect=AssertionError('invalid decoder must not copy')):
                with self.assertRaisesRegex(LayoutUnsupported, 'overlapping requested decoder fields'):
                    source.open()
        self.assertIsNone(source._handle)
        self.assertEqual(source._handles, [])
        self.assertEqual(len(api.unmapped), 2)

    def test_A05_four_distinct_wheels_preserve_exact_names_through_reader_and_adapter(self):
        frame = base_frame(self.layout)
        names = dict(lateral_ground_mps='mLateralGroundVel', longitudinal_ground_mps='mLongitudinalGroundVel',
                     lateral_patch_mps='mLateralPatchVel', longitudinal_patch_mps='mLongitudinalPatchVel',
                     sliding_patch_fraction='mGripFract', load_n='mTireLoad', toe_rad='mToe')
        expected = []
        rotations = [12.25, -34.5, 56.75, -78.125]
        for i, position in enumerate(('LF','RF','LR','RR')):
            values = dict(lateral_ground_mps=1.25+i, longitudinal_ground_mps=30.+i,
                          lateral_patch_mps=-2.5-i, longitudinal_patch_mps=3.5+i,
                          sliding_patch_fraction=.125*(i+1), load_n=2500.+100*i, toe_rad=.01*(i+1))
            expected.append(dict(position=position, **values, timestamp_s=25., flat=i==1, detached=i==2))
            prefix = f'telemetry.telemInfo[0].mWheel[{i}].'
            for key, native in names.items():
                frame.set(prefix+native, values[key])
            frame.set(prefix+'mFlat', i==1).set(prefix+'mDetached', i==2)
            frame.set(prefix+'mPressure', 100.+i)
            rotation_field = self.layout.types['TelemWheelV01'].fields.get('mRotation')
            if rotation_field is not None and rotation_field.kind == 'float' and rotation_field.size == 8:
                frame.set(prefix+'mRotation', rotations[i])
        source, _ = self.source(self.layout, frame=frame)
        with patch.dict(os.environ, {'IRACING_SLIP_SHADOW':'1'}), source:
            result = source.read()
        rotation_field = self.layout.types['TelemWheelV01'].fields.get('mRotation')
        rotation_supported = rotation_field is not None and rotation_field.kind == 'float' and rotation_field.size == 8
        raw_expected = [dict(row, rotation_radps=rotations[i]) if rotation_supported else row
                        for i, row in enumerate(expected)]
        self.assertEqual(result['slip_observation']['wheels'], raw_expected)
        # Raw wheel rotation remains a diagnostic; the physics adapter is unchanged.
        normalized = normalise_lmu_slip(result)
        self.assertEqual(normalized['wheels'], expected)
        self.assertEqual([w['position'] for w in result['wheels']], ['FL','FR','RL','RR'])
        self.assertEqual([w['pressure_kpa'] for w in result['wheels']], [100.,101.,102.,103.])
        # Measurement mapping is available; verified wheel angle/storage/HUD is not.
        self.assertFalse(normalized['wheel_coordinates_verified'])
        self.assertFalse(normalized['capabilities']['wheel_angle'])
        self.assertFalse(normalized['coaching_eligible'])
        self.assertFalse(normalized['live_validated'])
        source_without_slip, _ = self.source(self.layout, frame=frame)
        with patch.dict(os.environ, {'IRACING_SLIP_SHADOW':'0'}), source_without_slip:
            without_slip = source_without_slip.read()
        self.assertNotIn('slip_observation', without_slip)
        self.assertEqual([w['pressure_kpa'] for w in without_slip['wheels']], [100.,101.,102.,103.])


if __name__ == '__main__':
    unittest.main()
