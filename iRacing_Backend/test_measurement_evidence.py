"""Measurement definitions and observed body instability survive coaching gates."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

import numpy as np

from driving_learning import DrivingHistory,clean_row,comparable,evaluate,learn,paired,setting_outcome
from slip_history import clean_pass
from slip_practical import _clean,_group
from slip_practical_coaching import _comparable,_stable
from test_driving_learning import passes
from test_slip_practical_coaching import prepared,candidates,NOW
from test_slip_four_coaching import assessment,subsequent
from coaching_evidence import sample_optional,current_evidence_usable,verified_optional


BASIS='a'*64
OTHER_BASIS='b'*64


def measured_driving():
    rows=passes()
    for row in rows:row.update(measurement_basis=BASIS,settling_state='not_observed')
    return rows


class MeasurementEvidenceTests(unittest.TestCase):
    def test_extreme_live_optional_scalars_are_unavailable_without_raising(self):
        sample=dict(session_time=10**1000,throttle_raw=.5)
        self.assertTrue(np.isnan(sample_optional(sample)['throttle_raw']))
        frame=dict(raw_evidence_method='shift_guarded_processed_v1',throttle_raw=10**1000,gear=4.)
        self.assertFalse(current_evidence_usable(frame))
        frame=dict(body_evidence_method='driving_stability_v2',pitch_rate=10**1000,roll_rate=0.)
        self.assertFalse(current_evidence_usable(frame))

    def test_boolean_live_source_version_or_clock_cannot_verify_optional_evidence(self):
        sample=dict(session_time=1.,throttle_raw=.5,slip_observation=dict(
            source='IRACING_LIVE',source_contract_version=1,
            coordinate_version='iracing_forward_left_v1',timestamp_s=1.,
            channel_units={'SessionTime':'s','Throttle':'%','ThrottleRaw':'%'},
            unit_counts={'SessionTime':1,'Throttle':1,'ThrottleRaw':1}))
        self.assertEqual(sample_optional(sample)['throttle_raw'],.5)
        for key in ('source_contract_version','timestamp_s'):
            changed=deepcopy(sample);changed['slip_observation'][key]=True
            with self.subTest(key=key):
                self.assertTrue(np.isnan(sample_optional(changed)['throttle_raw']))

    def test_malformed_native_optional_array_is_unknown_without_raising(self):
        telemetry=SimpleNamespace(channels={'SessionTime':np.arange(3.),'PitchRate':[[1],[2,3]]},
            variables={'SessionTime':SimpleNamespace(count=1,unit='s'),
                       'PitchRate':SimpleNamespace(count=1,unit='rad/s')})
        values=verified_optional(telemetry,'PitchRate')
        self.assertEqual(values.shape,(3,));self.assertTrue(np.all(np.isnan(values)))

    def test_declared_bad_raw_native_source_cannot_become_legacy_input_events(self):
        from pedal_intent import telemetry_pedal
        from driver_style import measure_inputs
        from test_driver_style import extended_telemetry
        for defect in ('units','missing_channel'):
            source=extended_telemetry()
            source.channels['ThrottleRaw']=source.channels['Throttle'].copy()
            source.variables={key:SimpleNamespace(count=1,unit=unit) for key,unit in
                              [('SessionTime','s'),('Throttle','%'),('ThrottleRaw','%'),('Gear','')]}
            if defect=='units':source.variables['ThrottleRaw'].unit='not_percent'
            else:source.channels.pop('ThrottleRaw')
            with self.subTest(defect=defect):
                intent=telemetry_pedal(source,0,len(source.channels['SessionTime'])-1)
                self.assertFalse(np.any(intent['valid']))
                result=measure_inputs(source,0,len(source.channels['SessionTime'])-1,
                    measurable=True,replay_status='CONFIRMED_NON_REPLAY',game='iracing')
                self.assertEqual(result['throttle']['event_count'],0)

    def test_driving_history_preserves_valid_basis_and_body_state(self):
        rows=measured_driving()
        with tempfile.TemporaryDirectory() as folder:
            history=DrivingHistory(Path(folder)/'history.json')
            history.update(rows)
            restored=DrivingHistory(history.path).rows()
        self.assertEqual(len(restored),len(rows))
        self.assertTrue(all(row.get('measurement_basis')==BASIS for row in restored))
        self.assertTrue(all(row.get('settling_state')=='not_observed' for row in restored))

    def test_invalid_driving_optional_metadata_is_not_legacy_fallback(self):
        for key,value in [('measurement_basis','not-a-hash'),('measurement_basis',True),
                          ('measurement_basis','A'*64),('settling_state','stable'),
                          ('settling_state',True),('settling_state',None)]:
            with self.subTest(key=key,value=value):
                row=measured_driving()[0];row[key]=value
                self.assertIsNone(clean_row(row))

    def test_partial_driving_metadata_cannot_become_legacy_evidence(self):
        for missing in ('measurement_basis','settling_state'):
            row=measured_driving()[0];row.pop(missing)
            with self.subTest(missing=missing):self.assertIsNone(clean_row(row))
        row=measured_driving()[0];row['measurement_basis']=None
        self.assertIsNone(clean_row(row))

    def test_driving_measurement_basis_must_match_in_pairs_and_live_support(self):
        a,b=measured_driving()[:2]
        self.assertTrue(comparable(a,b))
        b['measurement_basis']=OTHER_BASIS
        self.assertFalse(comparable(a,b))
        b['measurement_basis']=None
        self.assertFalse(comparable(a,b))
        a.pop('measurement_basis');b.pop('measurement_basis')
        self.assertTrue(comparable(a,b))
        rows=measured_driving()
        for row in rows:
            if not row['lap']%2:row['measurement_basis']=OTHER_BASIS
        self.assertEqual(learn(rows)['technique'],[])

    def test_confirmed_driving_model_keeps_basis_and_state_in_support(self):
        model=learn(measured_driving())['technique'][0]
        self.assertTrue(model['support'])
        self.assertTrue(all(row.get('measurement_basis')==BASIS for row in model['support']))
        self.assertTrue(all(row.get('settling_state')=='not_observed' for row in model['support']))

    def test_driving_models_never_pool_confirming_pairs_from_different_definitions(self):
        rows=measured_driving()
        for row in rows[8:]:row['measurement_basis']=OTHER_BASIS
        models=learn(rows)['technique']
        self.assertEqual(len(models),2)
        for model in models:
            self.assertEqual(len({row['measurement_basis'] for row in model['support']}),1)

    def test_driving_time_gain_cannot_skip_known_unsettled_or_unavailable_body(self):
        for state in ('unsettled','unavailable'):
            for lap_parity in (0,1):
                with self.subTest(state=state,lap_parity=lap_parity):
                    rows=measured_driving()
                    for row in rows:
                        if row['lap']%2==lap_parity:row['settling_state']=state
                    pairs=paired(rows[::2],rows[1::2])
                    self.assertTrue(pairs)
                    self.assertIsNone(evaluate(pairs))
                    self.assertEqual(learn(rows)['technique'],[])

    def test_setting_stability_gain_cannot_override_known_body_uncertainty(self):
        rows=measured_driving()
        for row in rows:
            row['metrics'].update(time_s=10.,corrections=0. if row['lap']%2 else 3.,
                                  relifts=0. if row['lap']%2 else 3.)
            row['settling_state']='unsettled' if row['lap']%2 else 'not_observed'
        result=setting_outcome(paired(rows[::2],rows[1::2]))
        self.assertEqual(result['state'],'INCONCLUSIVE')

    def test_slip_cleaners_preserve_basis_and_state_without_changing_identity(self):
        row=deepcopy(prepared()[3][0]);identity=row['id']
        row['practical'].update(measurement_basis=BASIS,settling_state='settled')
        row['metrics']['settling_s']=.4
        for cleaner in (clean_pass,_clean):
            with self.subTest(cleaner=cleaner.__name__):
                clean=cleaner(row)
                self.assertEqual(clean['id'],identity)
                self.assertEqual(clean['practical'].get('measurement_basis'),BASIS)
                self.assertEqual(clean['practical'].get('settling_state'),'settled')

    def test_invalid_slip_optional_metadata_does_not_drop_to_legacy(self):
        for key,value in [('measurement_basis','bad'),('measurement_basis',True),
                          ('settling_state','stable'),('settling_state',None)]:
            row=deepcopy(prepared()[3][0]);row['practical'][key]=value
            for cleaner in (clean_pass,_clean):
                with self.subTest(key=key,value=value,cleaner=cleaner.__name__):
                    self.assertIsNone(cleaner(row))

    def test_partial_slip_metadata_cannot_become_legacy_evidence(self):
        for missing in ('measurement_basis','settling_state'):
            row=deepcopy(prepared()[3][0])
            row['practical'].update(measurement_basis=BASIS,settling_state='not_observed')
            row['practical'].pop(missing)
            for cleaner in (clean_pass,_clean):
                with self.subTest(missing=missing,cleaner=cleaner.__name__):
                    self.assertIsNone(cleaner(row))
        row=deepcopy(prepared()[3][0])
        row['practical'].update(measurement_basis=None,settling_state='not_observed')
        self.assertIsNone(clean_pass(row));self.assertIsNone(_clean(row))

    def test_slip_groups_separate_measurement_basis_but_not_body_state(self):
        a,b=deepcopy(prepared()[3])
        a['practical'].update(measurement_basis=BASIS,settling_state='not_observed')
        b['practical'].update(measurement_basis=BASIS,settling_state='unsettled')
        self.assertEqual(_group(a),_group(b))
        self.assertTrue(_comparable(a,b))
        b['practical']['measurement_basis']=OTHER_BASIS
        self.assertNotEqual(_group(a),_group(b))
        self.assertFalse(_comparable(a,b))
        b['practical'].pop('measurement_basis')
        self.assertFalse(_comparable(a,b))

    def test_ordinary_slip_candidate_cannot_skip_known_body_failure(self):
        for state in ('unsettled','unavailable'):
            for index in (0,1):
                with self.subTest(state=state,index=index):
                    fixture=prepared();coach,shadow,producer,rows,safety,current=fixture
                    rows[index]['practical'].update(measurement_basis=BASIS,settling_state=state)
                    rows[1-index]['practical'].update(measurement_basis=BASIS,settling_state='not_observed')
                    self.assertFalse(_stable(rows[0],rows[1]))
                    coach.process(shadow,producer,producer.definitions,now=NOW)
                    self.assertEqual(candidates(fixture),[])

    def test_followup_excludes_known_unsettled_passes_without_reporting_success(self):
        for state in ('unsettled','unavailable'):
            with self.subTest(state=state):
                fixture=prepared();coach,shadow,producer,rows,safety,current=fixture
                for row in rows:
                    row['practical'].update(measurement_basis=BASIS,settling_state='not_observed')
                current[1]['measurement_basis']=BASIS
                coach.process(shadow,producer,producer.definitions,now=NOW)
                model=candidates(fixture)[0];result=assessment(model)
                fixture=subsequent(fixture,model);coach,shadow,producer,rows,safety,current=fixture
                for row in rows:
                    if row['lap']>=3:row['practical']['settling_state']=state
                coach.process(shadow,producer,producer.definitions,now=NOW+120)
                coach.assess(result)
                self.assertEqual(result['compared_passes'],0)
                self.assertEqual(result['excluded_passes'],3)
                self.assertNotEqual(result['state'],'IMPROVED')

    def test_settled_flag_without_measured_duration_cannot_certify_stability(self):
        rows=measured_driving()
        for row in rows:row['settling_state']='settled'
        self.assertEqual(learn(rows)['technique'],[])
        fixture=prepared();coach,shadow,producer,rows,safety,current=fixture
        rows[0]['metrics']['settling_s']=None
        rows[0]['practical']['settling_state']='settled'
        self.assertFalse(_stable(rows[0],rows[1]))

    def test_practical_current_basis_is_rechecked_for_candidate_receipt_and_result(self):
        fixture=prepared();coach,shadow,producer,rows,safety,current=fixture
        for row in rows:
            row['practical'].update(measurement_basis=BASIS,settling_state='not_observed')
        current[1]['measurement_basis']=BASIS
        coach.process(shadow,producer,producer.definitions,now=NOW)
        model=candidates(fixture)[0]
        model.update(_run=current[2],_lap=current[1]['lap_number'])
        self.assertTrue(coach.receipt_current(model,current))
        self.assertTrue(coach.result_safe(model,current,NOW))
        for other in (OTHER_BASIS,None):
            current[1]['measurement_basis']=other
            with self.subTest(current_basis=other):
                self.assertEqual(candidates(fixture),[])
                self.assertFalse(coach.receipt_current(model,current))
                self.assertFalse(coach.result_safe(model,current,NOW))

    def test_current_declared_bad_capability_cannot_use_same_basis_model(self):
        fixture=prepared();coach,shadow,producer,rows,safety,current=fixture
        for row in rows:
            row['practical'].update(measurement_basis=BASIS,settling_state='not_observed')
        current[1]['measurement_basis']=BASIS
        coach.process(shadow,producer,producer.definitions,now=NOW)
        model=candidates(fixture)[0]
        model.update(_run=current[2],_lap=current[1]['lap_number'])
        current[1].update(pitch_rate=float('nan'),roll_rate=0.,body_evidence_method='driving_stability_v2')
        self.assertEqual(candidates(fixture),[])
        self.assertFalse(coach.receipt_current(model,current))
        self.assertFalse(coach.result_safe(model,current,NOW))

    def test_legacy_missing_metadata_and_settled_observations_still_work(self):
        self.assertTrue(learn(passes())['technique'])
        self.assertTrue(candidates(prepared()))
        rows=measured_driving()
        for row in rows:row.update(settling_state='settled');row['metrics']['settling_s']=.4
        self.assertTrue(learn(rows)['technique'])


if __name__=='__main__':unittest.main()
