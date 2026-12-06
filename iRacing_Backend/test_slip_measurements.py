"""Native posthoc measurement checks; no SDK, profile, audio or learning writes."""
from dataclasses import replace
import copy
import json

import numpy as np
import pytest

from corner_events import RawLap
from driving_observations import FRAME_CHANNELS, observation
from slip_measurements import MAX_SAMPLES, VERSION, measure_inputs


def fixture(hz=60, direction=1, offset=500.):
    relative = np.arange(6*hz+1)/hz
    channels = {
        'SteeringWheelAngle': direction*np.interp(relative, [0,1,2,4,5,6], [0,0,.4,.4,.1,0]),
        'YawRate': np.full(len(relative), .1*direction),
        'Brake': np.interp(relative, [0,2,3,6], [.8,.4,0,0]),
        'Throttle': np.interp(relative, [0,3,4,4.5,5,6], [0,0,.8,.4,.8,1.]),
    }
    raw = RawLap(relative+offset, .1+.02*relative, channels, 1/hz, 1000., 'NATIVE')
    corner = dict(id='1', entry_pct=.12, apex_pct=.16, exit_pct=.2)
    window = dict(id='w1', kind='corner', members=['1'], start_pct=.1, end_pct=.22,
                  primary_entry_pct=.12, apex_pct=.16, first_exit_pct=.2)
    return raw, corner, window


@pytest.mark.parametrize('hz', [20,30,60,120])
@pytest.mark.parametrize('direction', [1,-1])
def test_mirror_rates_raw_clock_and_zero_measurement(hz, direction):
    raw, corner, window = fixture(hz, direction)
    result = measure_inputs(raw, corner, window)
    assert result['turnin']['time_s'] == pytest.approx(501.5)
    assert result['turnin']['pct'] == pytest.approx(.13)
    assert result['turnin']['threshold_rad'] == pytest.approx(.2)
    assert result['turnin']['direction'] == direction
    assert result['turnin']['posthoc'] is True
    assert result['metrics']['brake_at_turnin'] == pytest.approx(.5)
    assert result['metrics']['relifts'] == 1
    assert result['metrics']['settling_s'] is None
    raw.channels['Brake'][:] = 0
    assert measure_inputs(raw, corner, window)['metrics']['brake_at_turnin'] == 0


@pytest.mark.parametrize('case,reason', [
    ('zero','TURNIN_ZERO_STEERING'), ('counter','TURNIN_COUNTERSTEER'),
    ('held','TURNIN_ALREADY_STEERING'), ('spike','TURNIN_NOT_SUSTAINED'),
    ('yaw_zero','TURNIN_DIRECTION_UNKNOWN'), ('s_bend','TURNIN_DIRECTION_CHANGED'),
    ('nan','STEERINGWHEELANGLE_INVALID'), ('bool','STEERINGWHEELANGLE_INVALID'),
    ('wrong_length','STEERINGWHEELANGLE_INVALID'), ('text','STEERINGWHEELANGLE_INVALID'),
])
def test_n13_ambiguous_turnin_is_absent(case, reason):
    raw, corner, window = fixture()
    if case == 'zero': raw.channels['SteeringWheelAngle'][:] = 0
    if case == 'counter': raw.channels['SteeringWheelAngle'] *= -1
    if case == 'held': raw.channels['SteeringWheelAngle'][:] = .4
    if case == 'spike':
        raw.channels['SteeringWheelAngle'][:] = 0
        raw.channels['SteeringWheelAngle'][90] = .4
    if case == 'yaw_zero': raw.channels['YawRate'][:] = 0
    if case == 's_bend': raw.channels['YawRate'][180:] *= -1
    if case == 'nan': raw.channels['SteeringWheelAngle'][70] = np.nan
    if case == 'bool': raw.channels['SteeringWheelAngle'] = np.zeros(len(raw.pct), dtype=bool)
    if case == 'text': raw.channels['SteeringWheelAngle'] = ['0']*len(raw.pct)
    if case == 'wrong_length': raw.channels['SteeringWheelAngle'] = np.zeros(5)
    result = measure_inputs(raw, corner, window)
    assert result['turnin'] is None
    assert result['metrics']['brake_at_turnin'] is None
    assert reason in result['reason_codes']


@pytest.mark.parametrize('case', ['gap','duplicate','rewind','distance_rewind','distance_nan','time_nan'])
def test_native_discontinuities_are_not_joined(case):
    raw, corner, window = fixture()
    if case == 'gap': raw.time_s[90:] += .2
    if case == 'duplicate': raw.time_s[90] = raw.time_s[89]
    if case == 'rewind': raw.time_s[90] = raw.time_s[89]-.01
    if case == 'distance_rewind': raw.pct[90] = raw.pct[89]-.001
    if case == 'distance_nan': raw.pct[90] = np.nan
    if case == 'time_nan': raw.time_s[90] = np.nan
    result = measure_inputs(raw, corner, window)
    assert result['turnin'] is None
    assert all(value is None for value in result['metrics'].values())


def test_missing_outcome_does_not_erase_observed_turnin():
    raw, corner, window = fixture()
    raw = replace(raw, time_s=raw.time_s[:311], pct=raw.pct[:311],
                  channels={key:value[:311] for key,value in raw.channels.items()})
    result = measure_inputs(raw, corner, window)
    assert result['metrics']['brake_at_turnin'] == pytest.approx(.5)
    assert result['metrics']['corrections'] is None
    assert 'WINDOW_INCOMPLETE' in result['metric_reasons']['corrections']


def test_only_optional_missing_metric_is_withheld():
    raw, corner, window = fixture()
    raw.channels.pop('Brake')
    raw.channels['Throttle'][100] = np.nan
    result = measure_inputs(raw, corner, window)
    assert result['turnin'] is not None
    assert result['metrics']['brake_at_turnin'] is None
    assert result['metrics']['corrections'] is not None
    assert result['metrics']['relifts'] is None


def test_prior_steering_crossing_is_not_counted_inside_window():
    raw, corner, window = fixture()
    window['start_pct'] = .1199
    raw.channels['SteeringWheelAngle'] = np.interp(raw.time_s-500, [0,.99,1,2,6], [0,0,.4,.4,0])
    result = measure_inputs(raw, corner, window)
    assert result['turnin'] is None
    assert 'TURNIN_ALREADY_STEERING' in result['reason_codes']


@pytest.mark.parametrize('case', ['resampled','oversize','tick','window_bool','clock_bool','partial_start'])
def test_untrusted_source_and_resource_limits(case):
    raw, corner, window = fixture()
    if case == 'resampled': raw = replace(raw, source='RESAMPLED')
    if case == 'oversize': raw = replace(raw, time_s=np.zeros(MAX_SAMPLES+1))
    if case == 'tick': raw = replace(raw, tick_s=True)
    if case == 'window_bool': window['start_pct'] = False
    if case == 'clock_bool': raw = replace(raw, time_s=np.zeros(len(raw.pct), dtype=bool))
    if case == 'partial_start': raw = replace(raw, pct=raw.pct+.001)
    result = measure_inputs(raw, corner, window)
    assert result['turnin'] is None
    assert all(value is None for value in result['metrics'].values())
    assert result['reason_codes']
    json.dumps(result, allow_nan=False)


def impact(raw):
    raw.channels['VertAccel'] = np.full(len(raw.pct), 9.8)
    raw.channels['VertAccel'][150:156] = [11.8,13.8,14.8,13.8,11.8,10.8]
    raw.channels['LFshockDefl'] = np.zeros(len(raw.pct))
    raw.channels['LFshockDefl'][150:156] = .003


def test_settling_requires_body_and_suspension_response():
    raw, corner, window = fixture()
    impact(raw)
    measured = measure_inputs(raw, corner, window)
    assert measured['metrics']['settling_s'] == pytest.approx(.2)
    raw.channels['LFshockDefl'][:] = 0
    assert measure_inputs(raw, corner, window)['metrics']['settling_s'] is None
    raw.channels['LFshockDefl'][150] = .003
    raw.channels['VertAccel'][:] = 9.8
    result = measure_inputs(raw, corner, window)
    assert result['metrics']['settling_s'] is None
    assert 'BODY_DISTURBANCE_UNOBSERVED' in result['reason_codes']


def test_no_settling_is_not_zero():
    raw, corner, window = fixture()
    impact(raw)
    raw.channels['VertAccel'][355:] = 20.
    result = measure_inputs(raw, corner, window)
    assert result['metrics']['settling_s'] is None
    assert 'SETTLING_NOT_OBSERVED' in result['reason_codes']


def test_stability_matches_existing_observation_on_native_fixture():
    raw, corner, window = fixture()
    impact(raw)
    channels = dict(raw.channels, SessionTime=raw.time_s, LapDistPct=raw.pct,
                    Speed=np.full(len(raw.pct),40.))
    frames = []
    for i in range(len(raw.pct)):
        frame = {key:float(channels[channel][i]) for key,channel in FRAME_CHANNELS.items() if channel in channels}
        frame.update(on_track=True, on_pit_road=False, is_replay=False, track_surface=3,
                     incidents=0, session_flags=0, car_left_right=1, engine_warnings=0, pit_repair_left_s=0)
        frames.append(frame)
    old, reason = observation(frames, window, {'game':'iracing'}, 'fixture', 1, raw.track_length_m)
    assert reason is None
    new = measure_inputs(raw, corner, window)
    for key in ('corrections','relifts','settling_s'):
        assert new['metrics'][key] == old['metrics'][key]


def test_native_sources_agree_without_mutation_or_eligibility_claims():
    raw, corner, window = fixture()
    before = copy.deepcopy(raw)
    result = measure_inputs(raw, corner, window)
    assert result == measure_inputs(replace(raw, source='IRACING_LIVE'), corner, window)
    assert result['version'] == VERSION
    assert set(result) == {'version','turnin_method','stability_method','metrics','turnin','metric_reasons','reason_codes','body_motion','measurement_basis','pedal_method'}
    assert result['body_motion']['angular_state']=='not_observed'
    np.testing.assert_array_equal(before.time_s, raw.time_s)
    np.testing.assert_array_equal(before.pct, raw.pct)
    for key in before.channels:
        np.testing.assert_array_equal(before.channels[key], raw.channels[key])
    assert raw._zones == {}
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize('source', ['NATIVE', 'IRACING_LIVE'])
def test_float32_pedal_endpoint_noise_keeps_measurements_and_source_bytes(source):
    raw, corner, window = fixture()
    raw = replace(raw, source=source)
    expected = measure_inputs(raw, corner, window)
    eps = float(np.finfo(np.float32).eps)
    for key in ('Brake', 'Throttle'):
        raw.channels[key][raw.channels[key] == 0] = -eps
        raw.channels[key][raw.channels[key] == 1] = 1+eps
    before = {key: value.copy() for key, value in raw.channels.items()}
    measured = measure_inputs(raw, corner, window)
    assert measured == expected
    for key, value in before.items():
        np.testing.assert_array_equal(raw.channels[key], value)
    raw.channels['Brake'][:] = -eps
    assert measure_inputs(raw, corner, window)['metrics']['brake_at_turnin'] == 0.
    raw.channels['Brake'][:] = 1+eps
    assert measure_inputs(raw, corner, window)['metrics']['brake_at_turnin'] == 1.


@pytest.mark.parametrize('key,metric', [('Brake', 'brake_at_turnin'), ('Throttle', 'relifts')])
@pytest.mark.parametrize('value', [-1e-4, 1.0001, 100., float('nan'), float('inf'),
    np.nextafter(-float(np.finfo(np.float32).eps), -np.inf),
    np.nextafter(1+float(np.finfo(np.float32).eps), np.inf)])
def test_pedal_range_outside_one_float32_unit_is_not_repaired(key, metric, value):
    raw, corner, window = fixture()
    raw.channels[key][100] = value
    result = measure_inputs(raw, corner, window)
    assert result['metrics'][metric] is None
    assert key.upper()+'_INVALID' in result['metric_reasons'][metric]
    assert result['metrics']['corrections'] is not None
