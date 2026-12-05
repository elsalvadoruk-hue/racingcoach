"""Native pedal crossings for ordinary coaching; no captured driving claimed."""
from dataclasses import replace

import numpy as np
import pytest

from slip_measurements import PEDAL_METRICS, measure_inputs
from test_slip_measurements import fixture


def pedals(hz=60, offset=500.):
    raw, corner, window = fixture(hz=hz, offset=offset)
    t = raw.time_s-offset
    raw.channels['Brake'] = np.interp(t,[0,1,3,6],[.8,.8,0,0])
    raw.channels['Throttle'] = np.interp(t,[0,3,4,6],[0,0,.8,1])
    return raw, corner, window


@pytest.mark.parametrize('hz',[20,30,60,120])
@pytest.mark.parametrize('offset',[0.,50000.])
def test_native_position_and_pedal_rate_have_clock_invariant_units(hz,offset):
    raw,corner,window=pedals(hz,offset)
    measured=measure_inputs(raw,corner,window)['metrics']
    assert measured['brake_release_m']==pytest.approx(37.5)
    assert measured['brake_release_rate_per_s']==pytest.approx(.4)
    assert measured['throttle_start_m']==pytest.approx(5.)
    assert measured['throttle_ramp_per_s']==pytest.approx(.8)


@pytest.mark.parametrize('pedal,keys',[('Brake',PEDAL_METRICS[:2]),('Throttle',PEDAL_METRICS[2:])])
def test_missing_pedal_does_not_fabricate_zero_or_remove_independent_metrics(pedal,keys):
    raw,corner,window=pedals()
    raw.channels.pop(pedal)
    measured=measure_inputs(raw,corner,window)
    assert all(measured['metrics'][key] is None for key in keys)
    assert measured['metrics']['corrections'] is not None
    other=PEDAL_METRICS[2:] if pedal=='Brake' else PEDAL_METRICS[:2]
    assert all(measured['metrics'][key] is not None for key in other)


def test_gap_and_unobserved_crossings_are_not_reconstructed():
    raw,corner,window=pedals()
    raw.time_s[90:]+=.4
    measured=measure_inputs(raw,corner,window)
    assert all(measured['metrics'][key] is None for key in PEDAL_METRICS)
    raw,corner,window=pedals()
    raw.channels['Brake'][:]=0
    raw.channels['Throttle'][:]=1
    measured=measure_inputs(raw,corner,window)
    assert all(measured['metrics'][key] is None for key in PEDAL_METRICS)


def test_short_crossing_and_relift_do_not_become_stable_ramp():
    raw,corner,window=pedals()
    t=raw.time_s-500
    raw.channels['Throttle']=np.interp(t,[0,3,3.25,3.5,3.75,4,6],[0,0,.5,.35,.5,.85,1])
    measured=measure_inputs(raw,corner,window)
    assert measured['metrics']['throttle_start_m'] is not None
    assert measured['metrics']['throttle_ramp_per_s'] is None
    raw.channels['Throttle'][:]=0
    raw.channels['Throttle'][200]=1
    assert measure_inputs(raw,corner,window)['metrics']['throttle_start_m'] is None


def test_first_corner_pedals_unchanged_when_result_window_includes_next_corner():
    raw,corner,window=pedals()
    original=measure_inputs(raw,corner,window)['metrics']
    # Second-corner pedal activity is inside the outcome window but after the
    # first corner exit. It cannot move this corner's release or throttle start.
    after=raw.pct>corner['exit_pct']+.001
    raw.channels['Brake'][after]=.9
    raw.channels['Throttle'][after]=0
    window.update(kind='chain',members=['1','2'])
    measured=measure_inputs(raw,corner,window)['metrics']
    assert {k:measured[k] for k in PEDAL_METRICS}=={k:original[k] for k in PEDAL_METRICS}


def test_partial_outcome_keeps_observed_pedals_but_not_full_window_stability():
    raw,corner,window=pedals()
    raw=replace(raw,time_s=raw.time_s[:311],pct=raw.pct[:311],
                channels={key:value[:311] for key,value in raw.channels.items()})
    measured=measure_inputs(raw,corner,window)['metrics']
    assert measured['brake_release_m']==pytest.approx(37.5)
    assert measured['throttle_start_m']==pytest.approx(5.)
    assert measured['corrections'] is None


def test_release_rate_uses_latest_braking_episode_not_stronger_earlier_pulse():
    raw,corner,window=pedals()
    t=raw.time_s-500
    raw.channels['Brake']=np.interp(t,[0,.5,1,1.3,1.5,2,3,6],[.9,.9,0,0,.4,.4,0,0])
    measured=measure_inputs(raw,corner,window)['metrics']
    assert measured['brake_release_m']==pytest.approx(37.5)
    assert measured['brake_release_rate_per_s']==pytest.approx(.4)


def test_small_reapplication_without_real_braking_does_not_replace_last_release():
    raw,corner,window=pedals()
    t=raw.time_s-500
    raw.channels['Brake']=np.interp(t,[0,1,2,2.5,3,3.5,6],[.8,.8,0,0,.06,0,0])
    measured=measure_inputs(raw,corner,window)['metrics']
    assert measured['brake_release_m']==pytest.approx(18.75)
    assert measured['brake_release_rate_per_s']==pytest.approx(.8)


@pytest.mark.parametrize('peak',[.08,.1,.2,.24,.25,.4,.8])
def test_twenty_percent_of_low_peak_can_be_observed_after_five_percent_release(peak):
    raw,corner,window=pedals()
    t=raw.time_s-500
    raw.channels['Brake']=np.interp(t,[0,1,3,6],[peak,peak,0,0])
    measured=measure_inputs(raw,corner,window)['metrics']
    assert measured['brake_release_m']==pytest.approx(40.*(1-.05/peak))
    assert measured['brake_release_rate_per_s']==pytest.approx(peak/2)


def test_low_peak_rate_cannot_borrow_twenty_percent_crossing_after_reapplication():
    raw,corner,window=pedals()
    t=raw.time_s-500
    raw.channels['Brake']=np.interp(t,[0,1,2,3,3.1,3.8,6],[.2,.2,.049,.049,.07,0,0])
    measured=measure_inputs(raw,corner,window)['metrics']
    assert measured['brake_release_m'] is not None
    assert measured['brake_release_rate_per_s'] is None
