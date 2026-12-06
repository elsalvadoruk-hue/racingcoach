"""Optional native evidence reaches existing analysis and ordinary coaching."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
import numpy as np

from coaching_evidence import sample_optional,verified_optional,compatible_pedal_metrics,basis
from driving_observations import observation,windows
from test_driving_observations import IDENTITY,CORNERS,frames
from telemetry_types import VariableHeader


class EvidenceWiringTests(unittest.TestCase):
    def test_optional_source_clock_units_and_declared_bad_data_are_distinct(self):
        original=dict(session_time=4.,throttle_raw=.8,pitch_rate=.1,roll_rate=.2,
            slip_observation=dict(source='IRACING_LIVE',timestamp_s=4.,source_contract_version=1,
                coordinate_version='iracing_forward_left_v1',
                channel_units={'SessionTime':'s','Throttle':'%','ThrottleRaw':'%','PitchRate':'rad/s','RollRate':'rad/s'},
                unit_counts={'SessionTime':1,'Throttle':1,'ThrottleRaw':1,'PitchRate':1,'RollRate':1}))
        self.assertEqual(sample_optional(original)['pitch_rate'],.1)
        bad=deepcopy(original);bad['slip_observation']['timestamp_s']=3.
        self.assertTrue(np.isnan(sample_optional(bad)['pitch_rate']))
        bad=deepcopy(original);bad['slip_observation']['channel_units']['RollRate']='deg/s'
        self.assertTrue(np.isnan(sample_optional(bad)['roll_rate']))
        self.assertNotIn('pitch_rate',sample_optional({'session_time':4.}))

    def test_declared_invalid_ibt_rates_cannot_turn_into_absent_pair(self):
        telemetry=SimpleNamespace(channels={'SessionTime':np.arange(5.),'PitchRate':np.zeros(5)},
            variables={'PitchRate':VariableHeader(4,0,1,False,'PitchRate','','deg/s')})
        self.assertTrue(np.all(np.isnan(verified_optional(telemetry,'PitchRate'))))
        self.assertIsNone(verified_optional(telemetry,'RollRate'))

    def test_mixed_reference_basis_holds_input_metrics_only(self):
        target=dict(driver_input_method='shift_guarded_processed_v1',full_throttle_pct=.3,
                    throttle_relifts=0,exit_speed_kph=150.,brake_start_pct=.1)
        reference=dict(full_throttle_pct=.32,throttle_relifts=2,exit_speed_kph=148.,brake_start_pct=.11)
        old=deepcopy((target,reference));left,right=compatible_pedal_metrics(target,reference)
        self.assertIsNone(left['full_throttle_pct']);self.assertIsNone(right['throttle_relifts'])
        self.assertEqual(left['exit_speed_kph'],150.);self.assertEqual(right['brake_start_pct'],.11)
        self.assertEqual((target,reference),old)

    def test_driving_observation_retains_measurement_basis_and_body_state(self):
        data=frames()
        for f in data:f.update(pitch_rate=0.,roll_rate=0.)
        row,reason=observation(data,windows(CORNERS,1000.)[0],IDENTITY,'evidence-run',1,1000.)
        self.assertIsNone(reason)
        self.assertEqual(row['measurement_basis'],basis('processed_only_v1','driving_stability_v2'))
        self.assertIn(row['settling_state'],('not_observed','settled'))

    def test_driving_observation_records_partial_axis_as_unavailable(self):
        data=frames()
        for f in data:
            f.update(pitch_rate=0.,vert_accel_mps2=14.8 if .2<f['distance_pct']<.205 else 9.8,
                     LF_shock=.003 if .2<f['distance_pct']<.205 else 0.)
        row,reason=observation(data,windows(CORNERS,1000.)[0],IDENTITY,'evidence-run',1,1000.)
        self.assertIsNone(reason)
        self.assertEqual(row['settling_state'],'unavailable')
        self.assertIsNone(row['metrics']['settling_s'])

    def test_unavailable_raw_onset_cannot_be_replaced_by_later_reacceleration(self):
        data=frames()
        for f in data:
            if .28<f['distance_pct']<.285:f['throttle']=0.
            f.update(throttle_raw=f['throttle'],gear=3.)
            if abs(f['distance_pct']-.2705)<1e-8:f['throttle_raw']=float('nan')
        row,reason=observation(data,windows(CORNERS,1000.)[0],IDENTITY,'evidence-run',1,1000.)
        self.assertIsNone(reason)
        self.assertIsNone(row['metrics'].get('throttle_start_m'))
        self.assertIsNone(row['metrics']['relifts'])

    def test_missing_clock_never_attests_optional_input(self):
        sample=dict(throttle_raw=.5,slip_observation=dict(source='IRACING_LIVE',
            source_contract_version=1,coordinate_version='iracing_forward_left_v1',
            channel_units={'SessionTime':'s','Throttle':'%','ThrottleRaw':'%'},
            unit_counts={'SessionTime':1,'Throttle':1,'ThrottleRaw':1}))
        self.assertTrue(np.isnan(sample_optional(sample)['throttle_raw']))

    def test_native_lap_hole_does_not_erase_other_corner_input_events(self):
        from corner_events import RawLap,corner_events
        t=np.arange(401,dtype=float)*.05;p=t/20
        throttle=np.where(p>.5,1.,0.)
        raw=RawLap(t,p,dict(Throttle=throttle,ThrottleRaw=throttle.copy(),Gear=np.full(len(t),3.),
            Brake=np.where(p<.35,.3,0.),Speed=np.full(len(t),50.)),.05,1000.)
        # A native hole is outside this corner's source/search interval.
        t[350:]+=.1
        result=corner_events(raw,.2,.4,.65)
        self.assertIsNotNone(result['throttle_first'])
        self.assertEqual(result['relifts'],0)


if __name__=='__main__':unittest.main()
