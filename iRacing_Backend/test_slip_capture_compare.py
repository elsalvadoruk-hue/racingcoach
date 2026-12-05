from copy import deepcopy
import json
import math
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np
from scripts.check_slip_capture import UNITS, compare_capture, read_capture


def fixture():
    header = dict(type='header', format='slip-source-capture', version=1, game='iracing')
    identity = dict(game='iracing', session_id='12', subsession_id='34', track_id='7',
                    track_path='track', track_config='gp', car_id='8', car_path='car')
    t = np.arange(9)/30+100
    yaw = np.array([.1]*3+[-.1]*3+[0.]*3)
    vy = np.array([1.]*3+[-1.]*3+[0.]*3)
    channels = dict(SessionTime=t, SessionTick=np.arange(9)*2+6000,
                    SessionNum=np.zeros(9), Lap=np.ones(9), LapDistPct=np.arange(9)*.001+.2,
                    VelocityX=np.full(9, 40.), VelocityY=vy, YawRate=yaw)
    variables = {name: SimpleNamespace(unit=unit, count=1) for name, unit in UNITS.items()}
    info = dict(WeekendInfo=dict(SessionID=12, SubSessionID=34, TrackID=7, TrackName='track', TrackConfigName='gp'),
                DriverInfo=dict(DriverCarIdx=2, Drivers=[dict(CarIdx=2, CarID=8, CarPath='car')]))
    telemetry = SimpleNamespace(channels=channels, variables=variables, session_info=info, tick_rate=60)
    rows = []
    for index in range(9):
        obs = dict(source='IRACING_LIVE', coordinate_version='iracing_forward_left_v1',
                   supported=True, session_epoch='run', timestamp_s=float(t[index]),
                   source_contract_version=1, channel_units=dict(UNITS), unit_counts={k:1 for k in UNITS},
                   received_monotonic_s=float(t[index]+100), sample_seq=int(channels['SessionTick'][index]),
                   vx_mps=40., vy_mps=float(vy[index]), yaw_left_radps=float(yaw[index]),
                   body_beta_deg=math.degrees(math.atan2(vy[index], 40.)))
        sample = dict(session_time=float(t[index]), session_num=0, lap_number=1,
                      distance_pct=float(channels['LapDistPct'][index]),
                      on_track=True, on_pit_road=False, is_replay=False, slip_observation=obs)
        rows.append(dict(type='sample', identity=deepcopy(identity), run_id='run', sample=sample))
    return header, rows, telemetry


class SlipCaptureCompareTests(unittest.TestCase):
    def test_exact_native_pairing_and_direction_coverage(self):
        header, rows, telemetry = fixture()
        result = compare_capture(header, rows, telemetry)
        self.assertEqual(result['status'], 'NUMERIC_TARGETS_MET')
        self.assertEqual(result['matched_samples'], 9)
        self.assertEqual(result['beta_abs_error_deg']['maximum'], 0.)
        self.assertEqual(result['alignment']['methods'], {'session_tick': 9})
        self.assertTrue(all(s['count'] == 3 for s in result['direction_beta_abs_error_deg'].values()))
        self.assertFalse(result['activation_eligible'])
        self.assertFalse(result['live_enabled'])

    def test_wrong_session_car_track_are_never_matched(self):
        for key in ('session_id', 'subsession_id', 'track_path', 'car_path', 'track_config'):
            header, rows, telemetry = fixture()
            for row in rows:
                row['identity'][key] = 'wrong'
            result = compare_capture(header, rows, telemetry)
            self.assertEqual(result['matched_samples'], 0, key)
            self.assertEqual(result['exclusions']['IDENTITY_MISMATCH_'+key.upper()], 9)

    def test_local_missing_session_identity_is_only_conditional(self):
        header, rows, telemetry = fixture()
        telemetry.session_info['WeekendInfo'].update(SessionID=0, SubSessionID=0)
        for row in rows:
            row['identity'].update(session_id='', subsession_id='')
        result = compare_capture(header, rows, telemetry)
        self.assertEqual(result['matched_samples'], 9)
        self.assertEqual(result['status'], 'CONDITIONAL_AGREEMENT')
        self.assertFalse(result['source_pairing_verified'])

    def test_sign_error_is_reported_with_raw_disagreement(self):
        header, rows, telemetry = fixture()
        for row in rows:
            obs = row['sample']['slip_observation']
            obs['vy_mps'] *= -1
            obs['body_beta_deg'] *= -1
        result = compare_capture(header, rows, telemetry)
        self.assertEqual(result['status'], 'NUMERIC_DISCREPANCY')
        self.assertGreater(result['beta_abs_error_deg']['p95'], .5)
        self.assertEqual(result['raw_abs_error']['vy_mps']['maximum'], 2.)

    def test_missing_fields_and_unit_contract_withhold(self):
        header, rows, telemetry = fixture()
        del rows[0]['sample']['slip_observation']['coordinate_version']
        rows[1]['sample']['slip_observation']['timestamp_s'] += .1
        rows[2]['sample']['slip_observation']['vx_mps'] = None
        result = compare_capture(header, rows, telemetry)
        self.assertEqual(result['matched_samples'], 6)
        self.assertEqual(result['exclusions']['SOURCE_PROVENANCE_MISSING'], 1)
        telemetry.variables['VelocityY'].unit = 'km/h'
        self.assertEqual(compare_capture(header, rows, telemetry)['status'], 'WITHHELD_IBT_CHANNELS')

    def test_live_units_missing_and_raw_yaw_error_are_separate(self):
        header, rows, telemetry = fixture()
        del rows[0]['sample']['slip_observation']['channel_units']
        rows[1]['sample']['slip_observation']['yaw_left_radps'] *= -1
        result = compare_capture(header, rows, telemetry)
        self.assertEqual(result['exclusions']['LIVE_UNITS_UNVERIFIED'], 1)
        self.assertTrue(result['numerical_targets_met'])
        self.assertFalse(result['raw_channel_agreement'])
        self.assertEqual(result['status'], 'NUMERIC_DISCREPANCY')

    def test_missing_car_identity_cannot_be_conditional_pair(self):
        header, rows, telemetry = fixture()
        for row in rows:
            del row['identity']['car_path']
        result = compare_capture(header, rows, telemetry)
        self.assertEqual(result['matched_samples'], 0)
        self.assertEqual(result['exclusions']['CORE_IDENTITY_MISSING'], 9)

    def test_no_interpolation_or_gap_bridge(self):
        header, rows, telemetry = fixture()
        for key in telemetry.channels:
            telemetry.channels[key] = np.delete(telemetry.channels[key], 4)
        result = compare_capture(header, rows, telemetry)
        self.assertEqual(result['matched_samples'], 8)
        self.assertFalse(result['alignment']['interpolation'])
        self.assertEqual(result['exclusions']['NO_EXACT_NATIVE_SAMPLE'], 1)

    def test_real_ibt_boolean_pit_flag_false_is_not_missing(self):
        header, rows, telemetry = fixture()
        telemetry.channels['OnPitRoad'] = np.zeros(9, dtype=np.bool_)
        telemetry.channels['PlayerTrackSurface'] = np.full(9, 3, dtype=np.int32)
        result = compare_capture(header, rows, telemetry)
        self.assertEqual(result['matched_samples'], 9)

    def test_pit_flag_unknown_true_and_invalid_remain_excluded(self):
        header, rows, telemetry = fixture()
        telemetry.channels['OnPitRoad'] = np.array([False, True, None, float('nan'), 2, -1, 'false', 0, 0.], dtype=object)
        telemetry.channels['PlayerTrackSurface'] = np.full(9, 3, dtype=np.int32)
        result = compare_capture(header, rows, telemetry)
        self.assertEqual(result['matched_samples'], 3)
        self.assertEqual(result['exclusions']['IBT_OFF_TRACK_OR_PIT'], 6)

    def test_low_speed_exclusion_does_not_create_capture_clock_gap(self):
        header, rows, telemetry = fixture()
        for row in rows[2:6]:
            obs = row['sample']['slip_observation']
            obs.update(supported=False, body_beta_deg=None, vx_mps=10., reason_codes=['LOW_SPEED'])
        result = compare_capture(header, rows, telemetry)
        self.assertEqual(result['matched_samples'], 5)
        self.assertEqual(result['exclusions']['LIVE_SOURCE_UNSUPPORTED'], 4)
        self.assertEqual(result['timing']['source_step_s']['count'], 8)
        self.assertAlmostEqual(result['timing']['source_step_s']['maximum'], 1/30)
        self.assertNotIn('SOURCE_GAP_OVER_100MS', result['warnings'])

    def test_exact_time_fallback_still_checks_lap(self):
        header, rows, telemetry = fixture()
        del telemetry.channels['SessionTick']
        rows[2]['sample']['lap_number'] = 3
        result = compare_capture(header, rows, telemetry)
        self.assertEqual(result['alignment']['methods'], {'exact_session_time': 8})
        self.assertEqual(result['matched_samples'], 8)

    def test_clock_rewind_duplicate_and_stale_epoch(self):
        header, rows, telemetry = fixture()
        rows.insert(1, deepcopy(rows[0]))
        rows[3]['sample']['slip_observation']['received_monotonic_s'] = 0
        rows[4]['sample']['slip_observation']['session_epoch'] = 'old'
        result = compare_capture(header, rows, telemetry)
        self.assertGreaterEqual(result['exclusions']['CLOCK_REWIND_OR_DUPLICATE'], 2)
        self.assertEqual(result['exclusions']['SOURCE_PROVENANCE_MISSING'], 1)

    def test_capture_reader_rejects_unknown_format_and_keeps_bytes(self):
        header, rows, _ = fixture()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'capture.jsonl'
            content = '\n'.join(json.dumps(row) for row in (header, *rows))+'\n'
            path.write_text(content, encoding='utf-8')
            before = path.read_bytes()
            self.assertEqual(len(read_capture(path)[1]), 9)
            self.assertEqual(path.read_bytes(), before)
            path.write_text('{"format":"wrong"}\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                read_capture(path)


if __name__ == '__main__':
    unittest.main()
