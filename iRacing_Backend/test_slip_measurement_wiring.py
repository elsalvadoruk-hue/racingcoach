"""Actual producer/adapter paths with native-header and exit isolation checks."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from slip_events import OUTCOME_METRICS
from slip_live import frozen_observation
from slip_live_passes import analyze_live_pass
from slip_measurements import VERSION as MEASUREMENT_VERSION
from slip_pass_adapter import build_passes
from telemetry_types import VariableHeader
from test_slip_live_passes import producer, sample, feed, IDENTITY, CORNERS, SETUP
from test_slip_pass_adapter import fixture, convert


def ibt():
    telemetry, corners = fixture()
    p = telemetry.channels['LapDistPct']
    telemetry.channels['SteeringWheelAngle'] = np.interp(p, [0,.15,.3,.6,.7,1], [0,0,.4,.4,0,0])
    telemetry.channels['Throttle'][(p >= .7) & (p < .75)] = .2
    telemetry.channels['VertAccel'] = np.where((p >= .55) & (p < .56), 14.8, 9.8)
    telemetry.channels['LFshockDefl'] = np.where((p >= .55) & (p < .56), .003, 0.)
    telemetry.variables.update({name:VariableHeader(4,0,1,False,name,'',unit)
                               for name,unit in (('VertAccel','m/s^2'),('LFshockDefl','m'))})
    return telemetry, corners


def live_jobs(mutate=None):
    frames = [sample(i) for i in range(401)]
    for frame in frames:
        p = frame['distance_pct']
        frame.update(steering_rad=float(np.interp(p,[0,.15,.3,.6,.7,1],[0,0,.4,.4,0,0])),
                     vert_accel_mps2=14.8 if .55 <= p < .56 else 9.8,
                     LF_shock=.003 if .55 <= p < .56 else 0.)
        if .7 <= p < .75: frame['throttle'] = .2
        frame['slip_observation']['channel_units'].update(VertAccel='m/s^2',LFshockDefl='m')
        frame['slip_observation']['unit_counts'].update(VertAccel=1,LFshockDefl=1)
        if mutate: mutate(frame)
    value = producer()
    jobs,_,_ = feed(value,frames)
    return value,jobs


def assert_unknowns(result):
    assert result['learning_eligible'] is False
    assert result['live_enabled'] is False
    for row in result['rows']:
        for key in ('origin_verified','geometry_verified','solo','undamaged','inputs_isolated','trajectory_verified'):
            assert row['checks'][key] is False


def test_ibt_measurement_producer_keeps_raw_turnin_clock_and_unknowns():
    telemetry,corners = ibt()
    result = convert(telemetry,corners)
    evidence = result['observations'][0]['input_measurements']
    assert evidence['version'] == MEASUREMENT_VERSION
    assert evidence['turnin']['time_s'] == pytest.approx(109.)
    assert evidence['metrics']['brake_at_turnin'] == pytest.approx(.3)
    assert evidence['metrics']['relifts'] == 1
    assert evidence['metrics']['settling_s'] is not None
    for row in result['rows']:
        for key,value in evidence['metrics'].items(): assert row['metrics'][key] == value
    assert_unknowns(result)


def test_live_freeze_ring_worker_transports_dynamic_channels_and_query_cache():
    value,jobs = live_jobs()
    outcome = next(job for job in jobs if job.kind=='outcome')
    result = analyze_live_pass(outcome)
    evidence = result['observations'][0]['input_measurements']
    assert evidence['turnin']['time_s'] == pytest.approx(104.5)
    assert evidence['metrics']['brake_at_turnin'] == pytest.approx(.3)
    assert evidence['metrics']['relifts'] == 1
    assert evidence['metrics']['settling_s'] is not None
    assert value.question_corners and value.question_entries
    assert value.status()['question_position'] == value.question_position()
    assert_unknowns(result)


def test_exit_never_calls_input_measurements_or_fills_result_metrics():
    _,jobs = live_jobs()
    with patch('slip_live_passes.measure_inputs',side_effect=AssertionError('exit cannot measure outcomes')):
        result = analyze_live_pass(next(job for job in jobs if job.kind=='exit'))
    assert result['rows'] == []
    assert result['observations'][0]['input_measurements'] is None
    for row in result['exit_rows']:
        assert all(row['metrics'][key] is None for key in OUTCOME_METRICS)


@pytest.mark.parametrize('change', ['unit','count','bool_count','missing','nonfinite'])
def test_ibt_untrusted_vertical_channel_does_not_gain_settling(change):
    telemetry,corners = ibt()
    if change=='unit': telemetry.variables['VertAccel']=replace(telemetry.variables['VertAccel'],unit='g')
    if change=='count': telemetry.variables['VertAccel']=replace(telemetry.variables['VertAccel'],count=2)
    if change=='bool_count': telemetry.variables['VertAccel']=replace(telemetry.variables['VertAccel'],count=True)
    if change=='missing': telemetry.variables.pop('VertAccel')
    if change=='nonfinite': telemetry.channels['VertAccel'][1300]=np.nan
    result=convert(telemetry,corners)
    assert result['observations'][0]['input_measurements']['metrics']['settling_s'] is None
    assert result['rows'][0]['metrics']['brake_at_turnin'] == pytest.approx(.3)
    assert_unknowns(result)


@pytest.mark.parametrize('channel', ['VertAccel','LFshockDefl'])
@pytest.mark.parametrize('change', ['unit','count','missing'])
def test_live_untrusted_dynamic_header_stays_nullable(channel,change):
    def mutate(frame):
        obs=frame['slip_observation']
        if change=='unit': obs['channel_units'][channel]='unverified'
        if change=='count': obs['unit_counts'][channel]=True
        if change=='missing': obs['channel_units'].pop(channel,None)
    _,jobs=live_jobs(mutate)
    result=analyze_live_pass(next(job for job in jobs if job.kind=='outcome'))
    assert result['observations'][0]['input_measurements']['metrics']['settling_s'] is None
    assert result['rows'][0]['metrics']['brake_at_turnin'] == pytest.approx(.3)
    assert_unknowns(result)


def test_frozen_diagnostic_headers_are_actual_optional_sdk_headers():
    class Frozen(dict): pass
    sdk=Frozen(SessionTime=10.,VelocityX=40.,VelocityY=0.,YawRate=.1,VertAccel=14.8,
               LFshockDefl=.003,RFshockDefl=.001,LRshockDefl=.001,RRshockDefl=.001)
    units=dict(SessionTime='s',VelocityX='m/s',VelocityY='m/s',YawRate='rad/s',VertAccel='m/s^2',
               LFshockDefl='m',RFshockDefl='m',LRshockDefl='m',RRshockDefl='m')
    sdk._var_headers_dict={key:SimpleNamespace(unit=value,count=1) for key,value in units.items()}
    frame=dict(session_time=10.,yaw_rate=.1,on_track=True,on_pit_road=False,is_replay=False)
    result=frozen_observation(sdk,set(sdk),frame,'iracing',20.)
    for key in ('YawRate','VertAccel','LFshockDefl','RFshockDefl','LRshockDefl','RRshockDefl'):
        assert result['channel_units'][key] == units[key]
        assert result['unit_counts'][key] == 1
    result=frozen_observation(sdk,set(sdk)-{'VertAccel'},frame,'iracing',20.)
    assert 'VertAccel' not in result['channel_units']


def test_same_frozen_sample_carries_dynamics_through_ring_and_worker():
    from live_telemetry import CHANNELS
    class Frozen(dict): pass
    frames=[sample(i) for i in range(401)]
    for frame in frames:
        p=frame['distance_pct']
        frame.update(yaw_rate=.3,steering_rad=float(np.interp(p,[0,.15,.3,.6,.7,1],[0,0,.4,.4,0,0])),
                     vert_accel_mps2=14.8 if .55<=p<.56 else 9.8,
                     LF_shock=.003 if .55<=p<.56 else 0.)
        units=dict(frame['slip_observation']['channel_units'],VertAccel='m/s^2',LFshockDefl='m')
        sdk=Frozen({CHANNELS[key]:value for key,value in frame.items() if key in CHANNELS})
        sdk.update(VelocityX=50.,VelocityY=-.5,YawRate=.3,SessionTick=frame['slip_observation']['sample_seq'])
        sdk._var_headers_dict={key:SimpleNamespace(unit=unit,count=1) for key,unit in units.items()}
        observation=frozen_observation(sdk,set(sdk),frame,'iracing',frame['session_time']+1000.)
        observation['session_epoch']='run-live'
        frame['slip_observation']=observation
    value=producer()
    jobs,invalid,_=feed(value,frames)
    assert invalid==[]
    result=analyze_live_pass(next(job for job in jobs if job.kind=='outcome'))
    assert result['rows'][0]['metrics']['settling_s'] is not None
    assert result['rows'][0]['metrics']['brake_at_turnin']==pytest.approx(.3)
    assert_unknowns(result)


def test_lying_yaw_count_cannot_enter_native_ring():
    def mutate(frame): frame['slip_observation']['unit_counts']['YawRate']=True
    value,jobs=live_jobs(mutate)
    assert jobs==[]
    assert 'SOURCE_CHANNEL_OR_UNIT_UNVERIFIED' in value.status()['reason_codes']


def test_measurement_revision_changes_rows_and_live_configuration_identity():
    telemetry,corners=ibt()
    old=convert(telemetry,corners)
    with patch('slip_pass_adapter.MEASUREMENT_VERSION','future_measurement_revision'):
        new=convert(telemetry,corners)
    assert old['rows'][0]['calibration'] != new['rows'][0]['calibration']
    value,jobs=live_jobs()
    outcome=next(job for job in jobs if job.kind=='outcome')
    old=analyze_live_pass(outcome)
    with patch('slip_live_passes.MEASUREMENT_VERSION','future_measurement_revision'):
        new=analyze_live_pass(outcome)
        assert value.configure(IDENTITY,'run-live',CORNERS,1000.,setup=SETUP,boundaries_verified=True)
    assert old['rows'][0]['calibration'] != new['rows'][0]['calibration']


def test_partial_outcome_retains_observation_but_never_fills_input_metrics():
    telemetry,corners=ibt()
    telemetry.laps[0]=replace(telemetry.laps[0],end_idx=1800,complete=False)
    result=convert(telemetry,corners)
    assert result['observations'][0]['input_measurements'] is None
    assert result['observations'][0]['metrics']['brake_at_turnin'] is None
