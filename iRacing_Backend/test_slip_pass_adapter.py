"""Native-to-summary checks without APIs, persistence, game or user data."""
from copy import deepcopy
from dataclasses import replace
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from slip_history import clean_pass
from slip_inputs import iracing_native
from slip_pass_adapter import CORE_UNITS, OPTIONAL_UNITS, build_passes
from telemetry_types import LapSegment, VariableHeader

SESSION = 'ab'*32


def fixture():
    count = 2401
    pct = np.linspace(0, 1, count)
    channels = dict(SessionTime=np.arange(count)/60+100., LapDistPct=pct,
                    VelocityX=np.full(count, 40.), VelocityY=np.full(count, -.5), YawRate=np.full(count, .3),
                    Speed=np.full(count, 40.), Brake=np.where((pct >= .2) & (pct < .38), .3, 0.),
                    Throttle=np.where(pct >= .5, .6, 0.), SteeringWheelAngle=np.full(count, .2),
                    FuelLevel=np.full(count, 35.), TrackTempCrew=np.full(count, 25.),
                    PlayerTireCompound=np.zeros(count), TrackWetness=np.zeros(count),
                    dcBrakeBias=np.full(count, 50.), dcABS=np.full(count, 2.), dcTractionControl=np.full(count, 2.),
                    PlayerCarMyIncidentCount=np.zeros(count), SessionTick=np.arange(count)+6000,
                    SessionNum=np.zeros(count), OnPitRoad=np.zeros(count, dtype=bool),
                    PlayerTrackSurface=np.full(count, 3))
    variables = {name: VariableHeader(5, 0, 1, False, name, '', units[0])
                 for name, units in {**CORE_UNITS, **OPTIONAL_UNITS}.items() if name in channels}
    weights = 'CarSetup:\n  Chassis:\n'+''.join(f'    {wheel}:\n      CornerWeight: 250 kg\n' for wheel in ('LF', 'RF', 'LR', 'RR'))
    lap = LapSegment(1, 0, count-1, True, True, 'VALID', 40., 0., 1., 1., 0, 1.)
    telemetry = SimpleNamespace(channels=channels, variables=variables, session_text=weights, tick_rate=60,
                                metadata=dict(game='iracing', car_path='bmwm4gt3', car_platform_id='132',
                                              track_path='fixture', track_platform_id='7', track_config='gp', track_length_m=1000.),
                                setup=dict(fixture='measured'), laps=[lap])
    corners = [dict(id='T1', entry_pct=.25, apex_pct=.45, exit_pct=.65)]
    return telemetry, corners


def convert(telemetry, corners, **kwargs):
    return build_passes(telemetry, corners, session_key=SESSION,
                        occurrence_offset_s=1700000000., boundaries_verified=True, **kwargs)


class SlipPassAdapterTests(unittest.TestCase):
    def test_verified_native_phases_normalize_and_remain_unlearnable(self):
        telemetry, corners = fixture()
        with patch('slip_pass_adapter.iracing_native', wraps=iracing_native) as reader:
            result = convert(telemetry, corners)
        self.assertEqual(reader.call_count, 1)
        self.assertEqual({row['phase'] for row in result['rows']}, {'entry', 'mid', 'exit'})
        for row in result['rows']:
            self.assertEqual(clean_pass(row), row)
            self.assertEqual(row['validity'], 'VALID')
            self.assertGreater(row['metrics']['time_s'], 0)
            self.assertEqual(row['metrics']['end_speed'], 40.)
            self.assertIsNone(row['metrics']['settling_s'])
            self.assertEqual(row['metrics']['corrections'], 0.)
            self.assertIsNone(row['metrics']['brake_at_turnin'])
            self.assertFalse(row['checks']['origin_verified'])
            self.assertFalse(row['checks']['geometry_verified'])
            self.assertFalse(row['checks']['solo'])
        self.assertFalse(result['learning_eligible'])
        self.assertFalse(result['live_enabled'])
        json.dumps(result, allow_nan=False)

    def test_missing_wall_anchor_retains_observation_only(self):
        telemetry, corners = fixture()
        result = build_passes(telemetry, corners, session_key=SESSION)
        self.assertEqual(result['rows'], [])
        self.assertTrue(result['observations'][0]['summary']['peak'])
        self.assertIn('OCCURRENCE_ANCHOR_MISSING', result['reason_codes'])

    def test_missing_capture_session_keeps_measurements_without_history_rows(self):
        telemetry, corners = fixture()
        result = build_passes(telemetry, corners, session_key=None, occurrence_offset_s=1700000000.)
        self.assertEqual(result['rows'], [])
        self.assertIsNotNone(result['observations'][0]['summary']['peak'])
        self.assertIn('SESSION_KEY_MISSING', result['reason_codes'])

    def test_duplicate_timestamp_outside_window_does_not_drop_observation(self):
        telemetry, corners = fixture()
        telemetry.channels['SessionTime'][50] = telemetry.channels['SessionTime'][49]
        result = convert(telemetry, corners)
        self.assertTrue(result['rows'])
        self.assertTrue(all(row['validity'] == 'VALID' for row in result['rows']))
        self.assertIn('LAP_HAS_REPEATED_TIMESTAMP', result['reason_codes'])

    def test_unconfirmed_track_length_cannot_verify_boundaries(self):
        telemetry, corners = fixture()
        telemetry.metadata['track_length_source'] = 'UNCONFIRMED'
        result = convert(telemetry, corners)
        self.assertIn('TRACK_LENGTH_UNCONFIRMED', result['reason_codes'])
        self.assertTrue(all(not row['checks']['full_window'] for row in result['rows']))

    def test_anchor_range_cannot_cover_unobserved_window(self):
        telemetry, corners = fixture()
        result = convert(telemetry, corners, occurrence_range_s=(110., 120.))
        self.assertEqual(result['rows'], [])
        self.assertTrue(result['observations'])
        self.assertIn('ANCHOR_RANGE_EXCEEDED', result['reason_codes'])

    def test_core_units_count_and_game_are_required(self):
        for field, changes in (('VelocityX', dict(unit='km/h')), ('YawRate', dict(count=2)), ('LapDistPct', dict(unit='m'))):
            telemetry, corners = fixture()
            telemetry.variables[field] = replace(telemetry.variables[field], **changes)
            self.assertEqual(convert(telemetry, corners)['rows'], [])
        telemetry, corners = fixture()
        telemetry.metadata['game'] = 'lmu'
        self.assertIn('SOURCE_UNSUPPORTED', convert(telemetry, corners)['reason_codes'])

    def test_missing_conditions_controls_and_safety_do_not_become_zero(self):
        telemetry, corners = fixture()
        for key in ('FuelLevel', 'TrackTempCrew', 'PlayerTireCompound', 'TrackWetness',
                    'dcBrakeBias', 'dcABS', 'dcTractionControl', 'PlayerCarMyIncidentCount'):
            telemetry.channels.pop(key)
        result = convert(telemetry, corners)
        self.assertTrue(result['rows'])
        self.assertTrue(all(value is None for value in result['rows'][0]['conditions'].values()))
        self.assertTrue(all(value is None for value in result['rows'][0]['controls'].values()))
        self.assertEqual(result['rows'][0]['validity'], 'PROVISIONAL')

    def test_invalid_partial_and_incident_laps_keep_values_but_not_validity(self):
        telemetry, corners = fixture()
        telemetry.laps[0] = replace(telemetry.laps[0], complete=False, valid=False)
        telemetry.channels['PlayerCarMyIncidentCount'][1200:] = 4
        result = convert(telemetry, corners)
        self.assertTrue(result['rows'])
        self.assertTrue(all(row['validity'] == 'INVALID' for row in result['rows']))
        self.assertIn('LAP_PARTIAL', result['reason_codes'])
        self.assertIn('INCIDENT_INCREASE', result['reason_codes'])
        self.assertIsNotNone(result['observations'][0]['summary']['peak'])

    def test_gap_rewind_duplicate_cannot_become_complete_outcomes(self):
        for mode in ('gap', 'rewind', 'duplicate'):
            telemetry, corners = fixture()
            if mode == 'gap':
                telemetry.channels['SessionTime'][1000:] += .2
            else:
                telemetry.channels['SessionTime'][1000] = telemetry.channels['SessionTime'][999]-(.1 if mode == 'rewind' else 0.)
            result = convert(telemetry, corners)
            self.assertTrue(result['observations'])
            self.assertFalse(result['observations'][0]['checks']['full_window'])
            self.assertEqual(result['observations'][0]['validity'], 'INVALID')
            self.assertIsNone(result['observations'][0]['metrics']['time_s'])

    def test_partial_outcome_does_not_fill_missing_end_speed(self):
        telemetry, corners = fixture()
        telemetry.laps[0] = replace(telemetry.laps[0], end_idx=1800, complete=False)
        result = convert(telemetry, corners)
        self.assertIn('OUTCOME_WINDOW_PARTIAL', result['reason_codes'])
        self.assertIsNone(result['observations'][0]['metrics']['end_speed'])
        self.assertEqual(result['rows'], [])

    def test_unverified_boundaries_and_changed_controls_remain_provisional(self):
        telemetry, corners = fixture()
        telemetry.channels['dcABS'][1200:] = 3
        result = build_passes(telemetry, corners, session_key=SESSION, occurrence_offset_s=1700000000.)
        self.assertTrue(result['rows'])
        self.assertTrue(all(row['validity'] == 'PROVISIONAL' for row in result['rows']))
        self.assertIsNone(result['rows'][0]['controls']['abs'])
        self.assertFalse(result['rows'][0]['checks']['full_window'])

    def test_no_chain_rows_or_duplicate_corner_double_count(self):
        telemetry, corners = fixture()
        corners += [deepcopy(corners[0]), dict(id='T2', entry_pct=.70, apex_pct=.75, exit_pct=.8)]
        result = convert(telemetry, corners)
        self.assertEqual(len(result['observations']), 2)
        self.assertTrue(all(row['window_definition']['kind'] == 'corner' for row in result['observations']))
        self.assertEqual(len({row['id'] for row in result['rows']}), len(result['rows']))

    def test_duplicate_lap_segments_in_anchor_range_withhold_rows(self):
        telemetry, corners = fixture()
        count = len(telemetry.channels['SessionTime'])
        for key, values in list(telemetry.channels.items()):
            second = values+100 if key == 'SessionTime' else values+count if key == 'SessionTick' else values.copy()
            telemetry.channels[key] = np.r_[values, second]
        telemetry.laps.append(replace(telemetry.laps[0], start_idx=count, end_idx=2*count-1))
        result = convert(telemetry, corners, occurrence_range_s=(100., 240.))
        self.assertEqual(result['rows'], [])
        self.assertEqual(len(result['observations']), 2)
        self.assertTrue(all('DUPLICATE_LAP_SEGMENT' in item['reason_codes'] for item in result['observations']))
        self.assertEqual([item['segment_start_idx'] for item in result['observations']], [0, count])
        self.assertTrue(all(item['row_count'] == 0 for item in result['observations']))
        self.assertEqual(convert(telemetry, corners)['rows'], [])  # no range means both segments

    def test_earlier_same_lap_outside_anchor_does_not_collide(self):
        telemetry, corners = fixture()
        count = len(telemetry.channels['SessionTime'])
        for key, values in list(telemetry.channels.items()):
            second = values+100 if key == 'SessionTime' else values+count if key == 'SessionTick' else values.copy()
            telemetry.channels[key] = np.r_[values, second]
        telemetry.laps.append(replace(telemetry.laps[0], start_idx=count, end_idx=2*count-1))
        result = convert(telemetry, corners, occurrence_range_s=(200., 240.))
        self.assertEqual(len(result['rows']), 3)
        self.assertEqual(len({item['id'] for item in result['rows']}), 3)
        self.assertNotIn('DUPLICATE_LAP_SEGMENT', result['reason_codes'])
        self.assertEqual(result['observations'][0]['row_count'], 0)
        self.assertEqual(result['observations'][1]['row_count'], 3)
        self.assertIn('ANCHOR_RANGE_EXCEEDED', result['observations'][0]['reason_codes'])


if __name__ == '__main__':
    unittest.main()
