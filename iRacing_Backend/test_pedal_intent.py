"""Driver-intent attribution uses corroborated native inputs, never pedal guesses."""
from copy import deepcopy
from types import SimpleNamespace
import unittest

import numpy as np

from pedal_intent import reconcile_pedal,telemetry_pedal


def fixture():
    clock=np.arange(0.,6.01,.02)
    pedal=np.where((clock>=1.)&(clock<=5.),.9,0.)
    gear=np.where(clock<3.,2.,3.)
    return clock,pedal,gear


class PedalIntentTests(unittest.TestCase):
    def test_short_processed_shift_dip_preserves_observed_driver_hold(self):
        clock,raw,gear=fixture();processed=raw.copy()
        dip=(clock>=2.96)&(clock<=3.06);processed[dip]=.15
        result=reconcile_pedal(clock,processed,raw=raw,gear=gear,raw_verified=True,nominal_hz=50.)
        np.testing.assert_allclose(result['values'],raw)
        np.testing.assert_array_equal(result['adjusted'],dip)
        self.assertTrue(result['valid'].all())
        self.assertEqual(result['method'],'shift_guarded_processed_v1')

    def test_actual_driver_lift_at_shift_remains_a_lift(self):
        clock,raw,gear=fixture();raw[(clock>=2.9)&(clock<=3.3)]=.4
        processed=raw.copy()
        result=reconcile_pedal(clock,processed,raw=raw,gear=gear,raw_verified=True,nominal_hz=50.)
        np.testing.assert_array_equal(result['values'],processed)
        self.assertFalse(result['adjusted'].any())

    def test_processed_downshift_blip_with_neutral_is_not_driver_throttle_application(self):
        clock,raw,gear=fixture();raw[:]=0.;gear=np.where(clock<3.,4.,3.)
        processed=raw.copy();blip=(clock>=2.98)&(clock<=3.04);processed[blip]=.7
        gear[(clock>=3.)&(clock<=3.02)]=0.
        result=reconcile_pedal(clock,processed,raw=raw,gear=gear,raw_verified=True,nominal_hz=50.)
        np.testing.assert_array_equal(result['values'],raw)
        np.testing.assert_array_equal(result['adjusted'],blip)
        self.assertIn('SHIFT_PROCESSED_THROTTLE_BLIP_IGNORED',result['reason_codes'])

    def test_real_raw_downshift_blip_and_multigear_neutral_do_not_get_erased(self):
        for fault in ('raw_blip','multiple_gears','stuck_neutral','unknown_gear'):
            with self.subTest(fault=fault):
                clock,raw,gear=fixture();raw[:]=0.;gear=np.where(clock<3.,4.,3.)
                processed=raw.copy();blip=(clock>=2.98)&(clock<=3.04);processed[blip]=.7
                gear[(clock>=3.)&(clock<=3.02)]=0.
                if fault=='raw_blip':raw[blip]=.7
                elif fault=='multiple_gears':gear[clock>3.06]=2.
                elif fault=='stuck_neutral':gear[(clock>=2.8)&(clock<=3.2)]=0.
                else:gear[150]=np.nan
                result=reconcile_pedal(clock,processed,raw=raw,gear=gear,raw_verified=True,nominal_hz=50.)
                self.assertFalse(result['adjusted'].any())

    def test_driver_style_ignores_processed_downshift_blip_but_keeps_real_input(self):
        from driver_style import measure_inputs
        from test_driver_style import extended_telemetry
        source=extended_telemetry();clock=source.channels['SessionTime'];phase=np.mod(clock,5.)
        source.channels['ThrottleRaw']=source.channels['Throttle'].copy()
        source.channels['Throttle'][(phase>=1.0)&(phase<=1.08)]=.9
        source.channels['Gear']=np.where(phase<1.04,4.,3.)
        source.channels['Gear'][(phase>=1.04)&(phase<=1.06)]=0.
        source.variables={key:SimpleNamespace(unit=unit,count=1) for key,unit in
                          (('SessionTime','s'),('Throttle','%'),('ThrottleRaw','%'),('Gear',''))}
        result=measure_inputs(source,0,len(clock)-1,measurable=True,
                              replay_status='CONFIRMED_NON_REPLAY',game='iracing')
        plain=deepcopy(source);plain.channels.pop('ThrottleRaw');plain.variables.pop('ThrottleRaw')
        baseline=measure_inputs(plain,0,len(clock)-1,measurable=True,
                                replay_status='CONFIRMED_NON_REPLAY',game='iracing')
        self.assertLess(result['throttle']['event_count'],baseline['throttle']['event_count'])

    def test_not_all_raw_values_replace_processed_pedal_curves(self):
        clock,raw,gear=fixture();raw=np.linspace(0.,1.,len(clock));processed=raw**2
        for pedal in ('brake','throttle'):
            with self.subTest(pedal=pedal):
                result=reconcile_pedal(clock,processed,raw=raw,gear=gear,raw_verified=True,
                                       nominal_hz=50.,pedal=pedal)
                np.testing.assert_array_equal(result['values'],processed)
                self.assertFalse(result['adjusted'].any())

    def test_no_raw_no_gear_and_unverified_raw_preserve_processed_fallback(self):
        clock,raw,gear=fixture();processed=raw.copy();processed[150:153]=.1
        cases=[dict(raw=None,gear=gear,raw_verified=True),dict(raw=raw,gear=None,raw_verified=True),
               dict(raw=raw,gear=gear,raw_verified=False)]
        for kwargs in cases:
            with self.subTest(kwargs=tuple(kwargs.keys())):
                result=reconcile_pedal(clock,processed,nominal_hz=50.,**kwargs)
                np.testing.assert_array_equal(result['values'],processed)
                self.assertEqual(result['method'],'processed_only_v1')

    def test_no_gear_change_cannot_erase_processed_difference(self):
        clock,raw,gear=fixture();gear[:]=2.;processed=raw.copy();processed[149:153]=.1
        result=reconcile_pedal(clock,processed,raw=raw,gear=gear,raw_verified=True,nominal_hz=50.)
        np.testing.assert_array_equal(result['values'],processed)
        self.assertFalse(result['adjusted'].any())

    def test_capability_method_does_not_change_when_no_dip_occurs(self):
        clock,raw,gear=fixture();processed=raw.copy()
        clean=reconcile_pedal(clock,processed,raw=raw,gear=gear,raw_verified=True,nominal_hz=50.)
        processed[150:153]=.1
        cut=reconcile_pedal(clock,processed,raw=raw,gear=gear,raw_verified=True,nominal_hz=50.)
        self.assertEqual(clean['method'],cut['method'])
        self.assertEqual(clean['source'],cut['source'])

    def test_provided_invalid_raw_is_unknown_and_not_a_successful_fill(self):
        clock,raw,gear=fixture();processed=raw.copy();raw[150]=np.nan
        result=reconcile_pedal(clock,processed,raw=raw,gear=gear,raw_verified=True,nominal_hz=50.)
        self.assertFalse(result['valid'][150]);self.assertTrue(np.isnan(result['values'][150]))
        self.assertFalse(result['adjusted'].any())
        self.assertIn('RAW_PEDAL_INVALID',result['reason_codes'])
        result=reconcile_pedal(clock,processed,raw=raw[:-1],gear=gear,raw_verified=True,nominal_hz=50.)
        self.assertFalse(result['valid'].any())

    def test_source_gap_rewind_and_invalid_gear_do_not_supply_shift_evidence(self):
        for fault in ('gap','rewind','neutral','two_gears'):
            with self.subTest(fault=fault):
                clock,raw,gear=fixture();processed=raw.copy();processed[149:153]=.1
                if fault=='gap':clock[150:]+=.3
                elif fault=='rewind':clock[150]=clock[149]
                elif fault=='neutral':gear[150]=0.
                else:gear[150:]=4.
                result=reconcile_pedal(clock,processed,raw=raw,gear=gear,raw_verified=True,nominal_hz=50.)
                self.assertFalse(result['adjusted'].any())
                if fault in ('gap','rewind'):self.assertFalse(result['valid'].all())

    def test_no_partial_long_or_unstable_raw_cut_is_fabricated(self):
        for fault in ('partial','long','raw_moves','edges_differ','downshift'):
            with self.subTest(fault=fault):
                clock,raw,gear=fixture();processed=raw.copy();processed[149:153]=.1
                if fault=='partial':
                    clock=clock[149:];raw=raw[149:];gear=gear[149:];processed=processed[149:]
                elif fault=='long':processed[(clock>=2.7)&(clock<=3.4)]=.1
                elif fault=='raw_moves':raw[149:153]=np.linspace(.75,.9,4)
                elif fault=='edges_differ':processed[148]=.86
                else:gear=5.-gear
                result=reconcile_pedal(clock,processed,raw=raw,gear=gear,raw_verified=True,nominal_hz=50.)
                self.assertFalse(result['adjusted'].any())

    def test_arrays_are_detached_and_never_mutated(self):
        clock,raw,gear=fixture();processed=raw.copy();processed[149:153]=.1
        before=deepcopy((clock,processed,raw,gear))
        result=reconcile_pedal(clock,processed,raw=raw,gear=gear,raw_verified=True,nominal_hz=50.)
        for old,current in zip(before,(clock,processed,raw,gear)):np.testing.assert_array_equal(old,current)
        result['values'][0]=.5
        self.assertEqual(processed[0],0.)

    def test_native_header_units_counts_and_clock_are_required_for_attribution(self):
        clock,raw,gear=fixture();processed=raw.copy();processed[149:153]=.1
        headers={key:SimpleNamespace(unit=unit,count=1) for key,unit in
                 (('SessionTime','s'),('Throttle','%'),('ThrottleRaw','%'),('Gear',''))}
        source=SimpleNamespace(channels=dict(SessionTime=clock,Throttle=processed,ThrottleRaw=raw,Gear=gear),
                               variables=headers,tick_rate=50.)
        measured=telemetry_pedal(source,0,len(clock)-1,'throttle')
        self.assertTrue(measured['adjusted'].any())
        for key,attr,value in [('ThrottleRaw','unit','unknown'),('ThrottleRaw','count',2),('Gear','unit','rpm')]:
            bad=deepcopy(source);setattr(bad.variables[key],attr,value)
            result=telemetry_pedal(bad,0,len(clock)-1,'throttle')
            self.assertFalse(result['adjusted'].any())

    def test_driver_style_does_not_count_shift_reopen_as_driver_throttle_application(self):
        from driver_style import measure_inputs
        from test_driver_style import extended_telemetry
        source=extended_telemetry();clock=source.channels['SessionTime'];phase=np.mod(clock,5.)
        source.channels['ThrottleRaw']=source.channels['Throttle'].copy()
        source.channels['Throttle'][(phase>=3.86)&(phase<=3.98)]=.1
        source.variables={key:SimpleNamespace(unit=unit,count=1) for key,unit in
                          (('SessionTime','s'),('Throttle','%'),('ThrottleRaw','%'),('Gear',''))}
        original=deepcopy(source.channels)
        result=measure_inputs(source,0,len(clock)-1,measurable=True,
                              replay_status='CONFIRMED_NON_REPLAY',game='iracing')
        plain=deepcopy(source);plain.channels.pop('ThrottleRaw');plain.variables.pop('ThrottleRaw')
        baseline=measure_inputs(plain,0,len(clock)-1,measurable=True,
                                replay_status='CONFIRMED_NON_REPLAY',game='iracing')
        self.assertLess(result['throttle']['event_count'],baseline['throttle']['event_count'])
        self.assertGreater(result['shift_consistency']['event_count'],baseline['shift_consistency']['event_count'])
        for name in original:np.testing.assert_array_equal(original[name],source.channels[name])

    def test_driver_style_raw_brake_force_curve_remains_processed(self):
        from driver_style import measure_inputs
        from test_driver_style import extended_telemetry
        source=extended_telemetry();clock=source.channels['SessionTime']
        source.channels['BrakeRaw']=np.sqrt(source.channels['Brake'])
        source.variables={key:SimpleNamespace(unit=unit,count=1) for key,unit in
                          (('SessionTime','s'),('Brake','%'),('BrakeRaw','%'),('Gear',''))}
        result=measure_inputs(source,0,len(clock)-1,measurable=True,
                              replay_status='CONFIRMED_NON_REPLAY',game='iracing')
        plain=deepcopy(source);plain.channels.pop('BrakeRaw');plain.variables.pop('BrakeRaw')
        baseline=measure_inputs(plain,0,len(clock)-1,measurable=True,
                                replay_status='CONFIRMED_NON_REPLAY',game='iracing')
        for name in ('brake_steer','brake_application','brake_release'):
            self.assertEqual(result[name],baseline[name])

    def test_lmu_input_analysis_is_unchanged_even_with_supplied_raw_channels(self):
        from driver_style import measure_inputs
        from test_driver_style import extended_telemetry
        source=extended_telemetry();clock=source.channels['SessionTime']
        source.metadata.update(game='lmu',history_input_sampling=dict(
            native_hz=dict.fromkeys(('Speed','Brake','Throttle','SteeringWheelAngle','RPM'),20.),
            native_units=dict(Speed='km/h',Brake='%',Throttle='%',SteeringWheelAngle='%',RPM='rpm'),
            pit_state_available=True,pit_state_start_s=0.,steering_half_range_rad=5.,
            gear_events_available=True,gear_event_start_s=0.))
        source.channels['ThrottleRaw']=np.ones(len(clock))
        source.channels['BrakeRaw']=np.ones(len(clock))
        source.variables={key:SimpleNamespace(unit=unit,count=1) for key,unit in
                          (('SessionTime','s'),('Brake','%'),('BrakeRaw','%'),
                           ('Throttle','%'),('ThrottleRaw','%'),('Gear',''))}
        plain=deepcopy(source);plain.channels.pop('ThrottleRaw');plain.channels.pop('BrakeRaw')
        kwargs=dict(measurable=True,replay_status='CONFIRMED_NON_REPLAY',game='lmu')
        result=measure_inputs(source,0,len(clock)-1,**kwargs)
        baseline=measure_inputs(plain,0,len(clock)-1,**kwargs)
        self.assertEqual(result,baseline)


if __name__=='__main__':unittest.main()
