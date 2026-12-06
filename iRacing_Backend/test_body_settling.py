"""Measured angular ringing may delay, never invent, the existing recovery."""
from dataclasses import replace
import unittest

import numpy as np

from corner_events import RawLap
from slip_measurements import measure_inputs


def fixture(hz=60):
    clock=np.arange(6*hz+1,dtype=float)/hz
    vertical=np.full(len(clock),9.8)
    vertical[(clock>=2)&(clock<2.1)]=14.8
    shock=np.where((clock>=2)&(clock<2.1),.003,0.)
    return clock,vertical,[shock]


def ringing(clock, *, finish=4.2):
    result=np.zeros(len(clock))
    active=(clock>=2)&(clock<finish)
    result[active]=.18*np.sin(2*np.pi*4*(clock[active]-2))*np.exp(-.25*(clock[active]-2))
    return result


class BodySettlingTests(unittest.TestCase):
    def helper(self,*args,**kwargs):
        from body_settling import measure_settling
        return measure_settling(*args,**kwargs)

    def test_absent_rates_preserve_existing_vertical_measurement(self):
        clock,vertical,shocks=fixture()
        result=self.helper(clock,vertical,shocks,tick_s=1/60)
        self.assertAlmostEqual(result['settling_s'],.2)
        self.assertEqual(result['angular_state'],'not_observed')

    def test_angular_ringing_delays_vertical_quiet_until_rotation_quiet(self):
        clock,vertical,shocks=fixture()
        result=self.helper(clock,vertical,shocks,pitch_rate=ringing(clock),
                           roll_rate=np.zeros(len(clock)),tick_s=1/60)
        self.assertGreater(result['settling_s'],2.)
        self.assertEqual(result['angular_state'],'settled')

    def test_ringing_without_observed_recovery_stays_nullable(self):
        clock,vertical,shocks=fixture()
        result=self.helper(clock,vertical,shocks,pitch_rate=np.zeros(len(clock)),
                           roll_rate=ringing(clock,finish=7.),tick_s=1/60)
        self.assertIsNone(result['settling_s'])
        self.assertEqual(result['angular_state'],'unsettled')
        self.assertIn('ANGULAR_SETTLING_NOT_OBSERVED',result['reason_codes'])

    def test_constant_grade_rotation_and_smooth_corner_roll_are_not_ringing(self):
        clock,vertical,shocks=fixture()
        profiles=[np.full(len(clock),.2),.08*clock,
                  .25*np.sin(np.pi*np.clip((clock-1)/4,0,1))]
        for profile in profiles:
            with self.subTest(profile=float(profile.max())):
                result=self.helper(clock,vertical,shocks,pitch_rate=profile,
                                   roll_rate=profile,tick_s=1/60)
                self.assertAlmostEqual(result['settling_s'],.2)
                self.assertEqual(result['angular_state'],'settled')

    def test_partial_or_invalid_angular_pair_is_not_optimistic_fallback(self):
        clock,vertical,shocks=fixture()
        invalids=[None,np.full(len(clock),np.nan),np.zeros(len(clock)-1),
                  np.zeros(len(clock),dtype=bool),['0']*len(clock),np.full(len(clock),float('inf'))]
        for invalid in invalids:
            with self.subTest(invalid=type(invalid).__name__):
                result=self.helper(clock,vertical,shocks,pitch_rate=np.zeros(len(clock)),
                                   roll_rate=invalid,tick_s=1/60)
                self.assertIsNone(result['settling_s'])
                self.assertEqual(result['angular_state'],'unavailable')

    def test_no_vertical_impact_or_suspension_evidence_cannot_gain_recovery(self):
        clock,vertical,shocks=fixture()
        for v,s in [(np.full(len(clock),9.8),shocks),(vertical,[np.zeros(len(clock))])]:
            result=self.helper(clock,v,s,pitch_rate=ringing(clock),
                               roll_rate=np.zeros(len(clock)),tick_s=1/60)
            self.assertIsNone(result['settling_s'])
            self.assertEqual(result['angular_state'],'not_observed')

    def test_later_corner_movement_does_not_prolong_an_already_settled_impact(self):
        clock,vertical,shocks=fixture()
        rate=np.zeros(len(clock));late=clock>=4.5
        rate[late]=.2*np.sin(2*np.pi*4*(clock[late]-4.5))
        result=self.helper(clock,vertical,shocks,pitch_rate=rate,
                           roll_rate=np.zeros(len(clock)),tick_s=1/60)
        self.assertAlmostEqual(result['settling_s'],.2)
        self.assertEqual(result['angular_state'],'settled')

    def test_later_second_impact_does_not_erase_first_angular_recovery(self):
        clock,vertical,shocks=fixture()
        rate=ringing(clock,finish=3.)
        late=clock>=4.5;rate[late]=.2*np.sin(2*np.pi*4*(clock[late]-4.5))
        result=self.helper(clock,vertical,shocks,pitch_rate=rate,
                           roll_rate=np.zeros(len(clock)),tick_s=1/60)
        self.assertGreater(result['settling_s'],.2)
        self.assertLess(result['settling_s'],1.5)

    def test_delayed_response_inside_impact_episode_cannot_settle_before_response(self):
        clock,vertical,shocks=fixture()
        rate=ringing(clock-.5,finish=3.)
        result=self.helper(clock,vertical,shocks,pitch_rate=rate,
                           roll_rate=np.zeros(len(clock)),tick_s=1/60)
        self.assertGreater(result['settling_s'],1.)
        self.assertEqual(result['angular_state'],'settled')

    def test_fast_native_vibration_is_not_sustained_body_ringing(self):
        clock,vertical,shocks=fixture(120)
        vibration=.12*np.sin(2*np.pi*30*clock)
        result=self.helper(clock,vertical,shocks,pitch_rate=vibration,
                           roll_rate=vibration,tick_s=1/120)
        self.assertAlmostEqual(result['settling_s'],.2)
        self.assertEqual(result['angular_state'],'settled')

    def test_missing_hold_or_source_gap_never_counts_as_recovery(self):
        clock,vertical,shocks=fixture()
        for kind in ('gap','duplicate','rewind','nonfinite'):
            t=clock.copy()
            if kind=='gap':t[150:]+=.2
            elif kind=='duplicate':t[150]=t[149]
            elif kind=='rewind':t[150]=t[149]-.01
            else:t[150]=np.nan
            result=self.helper(t,vertical,shocks,pitch_rate=np.zeros(len(clock)),
                               roll_rate=np.zeros(len(clock)),tick_s=1/60)
            self.assertIsNone(result['settling_s'])
            self.assertEqual(result['angular_state'],'unavailable')

    def test_native_rates_and_clock_offsets_preserve_units_and_source_arrays(self):
        durations=[]
        for hz in (20,30,60,120):
            clock,vertical,shocks=fixture(hz)
            pitch=ringing(clock);roll=np.zeros(len(clock));before=pitch.copy()
            result=self.helper(clock+50000,vertical,shocks,pitch_rate=pitch,roll_rate=roll,tick_s=1/hz)
            durations.append(result['settling_s'])
            np.testing.assert_array_equal(pitch,before)
            self.assertEqual(result['angular_state'],'settled')
        self.assertLess(max(durations)-min(durations),.16)

    def test_existing_slip_measurement_uses_rotation_without_changing_other_metrics(self):
        clock,vertical,shocks=fixture()
        channels=dict(SteeringWheelAngle=np.interp(clock,[0,1,2,4,5,6],[0,0,.4,.4,.1,0]),
                      YawRate=np.full(len(clock),.1),Brake=np.interp(clock,[0,2,3,6],[.8,.4,0,0]),
                      Throttle=np.interp(clock,[0,3,4,6],[0,0,.8,1]),VertAccel=vertical,LFshockDefl=shocks[0])
        raw=RawLap(clock+500,.1+.02*clock,channels,1/60,1000.,'NATIVE')
        corner=dict(entry_pct=.12,apex_pct=.16,exit_pct=.2)
        window=dict(start_pct=.1,end_pct=.22)
        before=measure_inputs(raw,corner,window)
        channels.update(PitchRate=ringing(clock),RollRate=np.zeros(len(clock)))
        after=measure_inputs(raw,corner,window)
        self.assertGreater(after['metrics']['settling_s'],before['metrics']['settling_s'])
        for key,value in before['metrics'].items():
            if key!='settling_s':self.assertEqual(value,after['metrics'][key])
        channels['RollRate']=ringing(clock,finish=7.)
        unavailable=measure_inputs(raw,corner,window)
        self.assertIsNone(unavailable['metrics']['settling_s'])
        self.assertIn('ANGULAR_SETTLING_NOT_OBSERVED',unavailable['metric_reasons']['settling_s'])


if __name__=='__main__':unittest.main()
