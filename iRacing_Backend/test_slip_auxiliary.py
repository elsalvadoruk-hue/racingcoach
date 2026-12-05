"""Auxiliary observations are native, bounded and never prescriptive."""
from copy import deepcopy
from dataclasses import replace
import json
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from slip_auxiliary import VERSION,UNITS,auxiliary_summary,compare_auxiliary,native_auxiliary,rear_kappa_ratio
from telemetry_types import LapSegment,VariableHeader


def fixture(hz=60):
    t=np.arange(6*hz+1)/hz;p=t/6
    channels=dict(SessionTime=t,LapDistPct=p,VelocityX=np.full(len(t),40.),
        LRspeed=np.full(len(t),42.8),RRspeed=np.full(len(t),42.8),Throttle=np.full(len(t),.8),
        Brake=np.zeros(len(t)),LatAccel=np.full(len(t),8.),YawRate=np.full(len(t),.2),
        SteeringWheelAngle=np.full(len(t),.1),dcTractionControl=np.full(len(t),2.),
        FuelLevel=np.full(len(t),30.),TrackTempCrew=np.full(len(t),25.),
        PlayerTireCompound=np.zeros(len(t)),TrackWetness=np.zeros(len(t)))
    variables={key:VariableHeader(4,0,1,False,key,'',UNITS[key][0]) for key in channels}
    lap=LapSegment(1,0,len(t)-1,True,True,'VALID',6.,0.,1.,1.,0,0.)
    telemetry=SimpleNamespace(channels=channels,variables=variables,tick_rate=hz,laps=[lap],
        metadata=dict(game='iracing',car_path='mclaren720sgt3',track_platform_id='7',track_length_m=1000.),
        signature=('synthetic',1,1),setup=dict(known='fixture'))
    return telemetry,lap


def summary(telemetry,lap):return auxiliary_summary(native_auxiliary(telemetry,lap),.2,.45,.8)


@pytest.mark.parametrize('hz',[20,30,60,120])
def test_ratio_pct_and_same_sustained_exit_quantile(hz):
    telemetry,lap=fixture(hz)
    result=summary(telemetry,lap);rear=result['rear_longitudinal']
    for field in ('peak_ratio','sustained_ratio','p90_ratio'):assert rear[field]==pytest.approx(.07)
    for field in ('peak_pct','sustained_pct','p90_pct'):assert rear[field]==pytest.approx(7.)
    assert rear['p90_conditions']['phase']=='exit'
    assert rear['p90_observed_s']>=.3
    assert result['tc_observation']['setting']==2
    assert result['handling_shadow']['mean_abs_yaw_radps']==pytest.approx(.2)
    assert result['learning_eligible'] is False and result['live_enabled'] is False
    json.dumps(result,allow_nan=False)


def test_speed_edges_reverse_and_no_single_wheel_substitution():
    values=rear_kappa_ratio([0,-10,14.999,15,40,np.nan,np.inf],np.full(7,42.8),np.full(7,42.8),
                            source_verified=True,rwd_verified=True)
    assert np.isnan(values[[0,1,2,5,6]]).all()
    assert values[3]==pytest.approx(42.8/15-1)
    assert values[4]==pytest.approx(.07)
    assert np.isnan(rear_kappa_ratio([40],[42.8],[np.nan],source_verified=True,rwd_verified=True)[0])
    assert np.isnan(rear_kappa_ratio([40],[42.8],[42.8],source_verified=False,rwd_verified=True)[0])
    with pytest.raises(ValueError):rear_kappa_ratio([True],[42.8],[42.8],source_verified=True,rwd_verified=True)


@pytest.mark.parametrize('case',['missing_left','wrong_unit','bool_count','array_count','unknown_car','prefix_car','lmu','missing_clock_header'])
def test_unknown_native_capability_remains_nullable(case):
    telemetry,lap=fixture()
    if case=='missing_left':telemetry.channels.pop('LRspeed')
    if case=='wrong_unit':telemetry.variables['RRspeed']=replace(telemetry.variables['RRspeed'],unit='km/h')
    if case=='bool_count':telemetry.variables['RRspeed']=replace(telemetry.variables['RRspeed'],count=True)
    if case=='array_count':telemetry.variables['RRspeed']=replace(telemetry.variables['RRspeed'],count=4)
    if case=='unknown_car':telemetry.metadata['car_path']='fwd-model'
    if case=='prefix_car':telemetry.metadata['car_path']='mclaren720sgt3-other'
    if case=='lmu':telemetry.metadata['game']='lmu'
    if case=='missing_clock_header':telemetry.variables.pop('SessionTime')
    result=summary(telemetry,lap)
    assert result['rear_longitudinal']['p90_ratio'] is None
    assert result['rear_longitudinal']['peak_ratio'] is None
    assert result['reason_codes']


@pytest.mark.parametrize('case',['low_throttle','braking','low_lateral','missing_lateral','brief_acceleration'])
def test_p90_requires_the_declared_continuous_exit_conditions(case):
    telemetry,lap=fixture()
    if case=='low_throttle':telemetry.channels['Throttle'][:]=.6
    if case=='braking':telemetry.channels['Brake'][:]=.02
    if case=='low_lateral':telemetry.channels['LatAccel'][:]=.5*9.80665
    if case=='missing_lateral':telemetry.channels.pop('LatAccel')
    if case=='brief_acceleration':
        telemetry.channels['Throttle'][:]=0
        telemetry.channels['Throttle'][190:200]=.8
    result=summary(telemetry,lap)
    assert result['rear_longitudinal']['peak_ratio']==pytest.approx(.07)
    assert result['rear_longitudinal']['p90_ratio'] is None


def test_spike_peak_is_not_p90_or_sustained_peak():
    telemetry,lap=fixture();telemetry.channels['LRspeed'][180]=100.;telemetry.channels['RRspeed'][180]=100.
    rear=summary(telemetry,lap)['rear_longitudinal']
    assert rear['peak_ratio']==pytest.approx(1.5)
    assert rear['p90_ratio']==pytest.approx(.07)
    assert rear['sustained_ratio']==pytest.approx(.07)


@pytest.mark.parametrize('case',['gap','rewind','distance_jump'])
def test_discontinuity_never_becomes_a_complete_comparison(case):
    telemetry,lap=fixture();before=summary(telemetry,lap)
    if case=='gap':telemetry.channels['SessionTime'][180:]+=.2
    if case=='rewind':telemetry.channels['SessionTime'][180]=telemetry.channels['SessionTime'][179]
    if case=='distance_jump':telemetry.channels['LapDistPct'][180:]+=.04
    after=summary(telemetry,lap)
    comparison=compare_auxiliary(before,after)
    assert comparison['delta_p90_ratio'] is None
    assert comparison['status']=='UNAVAILABLE'


def test_tc_change_does_not_infer_intervention_or_setting_effect():
    telemetry,lap=fixture();before=summary(telemetry,lap)
    telemetry.channels['SessionTime']+=10.
    telemetry.channels['dcTractionControl'][:]=3
    telemetry.channels['LRspeed'][:]=42.;telemetry.channels['RRspeed'][:]=42.
    after=summary(telemetry,lap);comparison=compare_auxiliary(before,after)
    assert comparison['status']=='OBSERVATION_ONLY'
    assert comparison['delta_p90_ratio']==pytest.approx(-.02)
    assert comparison['delta_p90_pct']==pytest.approx(-2.)
    assert comparison['causal'] is False and comparison['recommendation'] is None
    telemetry.channels['dcTractionControl'][200:]=4
    changed=summary(telemetry,lap)
    assert changed['tc_observation']['setting_changed'] is True
    assert compare_auxiliary(before,changed)['delta_p90_ratio'] is None


def test_same_pass_and_malformed_evidence_are_not_effect_comparisons():
    telemetry,lap=fixture();value=summary(telemetry,lap)
    assert 'SAME_OBSERVED_PASS' in compare_auxiliary(value,value)['reason_codes']
    for patch_value in ({'source':'LMU_PYTHON'},{'version':'unknown'},{'rear_longitudinal':[]},{'conditions':None}):
        other=dict(value,**patch_value)
        assert compare_auxiliary(value,other)['delta_p90_ratio'] is None


@pytest.mark.parametrize('case',['fuel','temperature','compound','source','method','unknown'])
def test_comparison_holds_unknown_or_changed_scope_and_conditions(case):
    telemetry,lap=fixture();before=summary(telemetry,lap);after=deepcopy(before)
    if case=='fuel':after['conditions']['fuel']+=6.01
    if case=='temperature':after['conditions']['temp']+=3.01
    if case=='compound':after['conditions']['compound']=1
    if case=='source':after['source_scope']='different'
    if case=='method':after['rear_longitudinal']['method']='different'
    if case=='unknown':after['conditions']['wet']=None
    assert compare_auxiliary(before,after)['delta_p90_ratio'] is None


def test_corner_metric_product_path_and_native_cache_preserve_old_fields():
    from backend_api import TelemetryAnalyzer
    telemetry,lap=fixture()
    telemetry.channels.update(Speed=telemetry.channels['VelocityX'],VelocityY=np.full(len(telemetry.channels['VelocityX']),-.5))
    telemetry.variables['VelocityY']=VariableHeader(4,0,1,False,'VelocityY','','m/s')
    telemetry.session_text='';telemetry.setup={}
    analyzer=TelemetryAnalyzer(telemetry);grid=analyzer._lap_grid(lap)
    indices=[int(np.searchsorted(grid['distance_pct'],p)) for p in (.2,.45,.8)]
    with patch('analysis_laps.native_auxiliary',wraps=native_auxiliary) as read:
        first=analyzer._compute_corner_metrics(grid,*indices)
        second=analyzer._compute_corner_metrics(grid,*indices)
        assert read.call_count==1
    assert first['slip_auxiliary']==second['slip_auxiliary']
    assert first['slip_auxiliary']['rear_longitudinal']['p90_pct']==pytest.approx(7.)
    assert analyzer._auxiliary_lap_for(dict(grid)) is None
    assert len(analyzer._slip_auxiliary_cache)==1
    assert VERSION in next(iter(analyzer._slip_auxiliary_cache))
