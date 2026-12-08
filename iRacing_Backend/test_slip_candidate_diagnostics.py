"""Bounded source-owned candidate explanations and unspoken research hypotheses."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from slip_history import clean_pass, digest
from test_slip_practical_coaching import NOW, prepared, candidates
from test_slip_four_coaching import publish, add_chain


def hypothesis(action='entry_speed_higher'):
    fixture=prepared()
    coach,shadow,producer,rows,safety,current=fixture
    basis=digest('known input and body basis')
    current[1]['measurement_basis']=basis
    for row in rows:
        row['practical'].update(measurement_basis=basis,settling_state='settled')
        row['metrics'].update(brake_at_turnin=.2,entry_speed=40.,settling_s=.2)
    if action=='entry_speed_higher':
        rows[0]['metrics'].update(entry_speed=42.,peak_deg=4.)
        rows[1]['metrics'].update(entry_speed=38.,peak_deg=3.)
    else:
        for row in rows:
            row['phase']='exit'
            row['metrics']['throttle_start_m']=10.
        rows[0]['metrics'].update(throttle_ramp_per_s=1.,end_speed=45.)
        rows[1]['metrics'].update(throttle_ramp_per_s=2.,end_speed=44.)
        rows[1]['practical']['exit_speed_mps']=44.
    return publish(fixture,rows)


class CandidateDiagnosticTests(unittest.TestCase):
    def test_no_time_loss_explains_silence_without_inventing_a_candidate(self):
        fixture=prepared();rows=deepcopy(fixture[3])
        rows[-1]['metrics']['time_s']=10.01
        fixture=publish(fixture,rows);coach,*_,current=fixture
        self.assertEqual(candidates(fixture),[])
        audit=coach.status(current,NOW).get('candidate_readiness',[])
        self.assertTrue(audit)
        checks=[check for item in audit for action in item['actions'] for check in action['failed_checks']]
        self.assertIn('TIME_LOSS_WITHIN_ERROR',checks)
        self.assertTrue(all(item['coaching_eligible'] is False for item in audit))

    def test_entry_higher_is_a_shadow_hypothesis_and_cannot_be_spoken(self):
        fixture=hypothesis();coach,_,producer,_,_,current=fixture
        self.assertEqual(candidates(fixture),[])
        view=coach.status(current,NOW)
        found=view.get('shadow_candidates',[])
        self.assertEqual([m['action'] for m in found],['entry_speed_higher'])
        self.assertEqual(found[0]['stage'],'RESEARCH_REVIEW_REQUIRED')
        self.assertFalse(found[0]['causal'])
        self.assertFalse(found[0]['coaching_eligible'])
        self.assertEqual(found[0]['opposite_action'],'slip_entry_speed_lower')
        self.assertEqual(coach.approved_texts('entry_speed_higher'),())
        self.assertEqual(coach.candidates(current,producer.definitions,NOW,lambda _:True,lambda _:1.),[])

    def test_low_slip_alone_and_unknown_conditions_cannot_support_higher_entry(self):
        for change in ('speed','wet_unknown','wet','temp','compound','fuel','basis','stability'):
            fixture=hypothesis();rows=deepcopy(fixture[3])
            if change=='speed':rows[0]['metrics']['entry_speed']=39.
            elif change=='wet_unknown':rows[0]['conditions']['wet']=None
            elif change=='wet':
                for row in rows:row['conditions']['wet']=1.
            elif change in ('temp','compound','fuel'):rows[0]['conditions'][change]=None
            elif change=='basis':
                for row in rows:row['practical'].pop('measurement_basis');row['practical'].pop('settling_state')
            else:rows[0]['metrics']['corrections']=None
            fixture=publish(fixture,rows);coach,*_,current=fixture
            self.assertEqual(coach.status(current,NOW).get('shadow_candidates'),[],change)

    def test_throttle_gentler_requires_same_start_measured_ramp_and_better_exit(self):
        fixture=hypothesis('throttle_gentler');coach,*_,current=fixture
        self.assertEqual([m['action'] for m in coach.status(current,NOW).get('shadow_candidates',[])],['throttle_gentler'])
        self.assertEqual(candidates(fixture),[])
        for change in ('start','ramp','relift','exit','exit_unknown','entry_speed'):
            base=hypothesis('throttle_gentler');rows=deepcopy(base[3])
            if change=='start':rows[0]['metrics']['throttle_start_m']=30.
            elif change=='ramp':rows[0]['metrics']['throttle_ramp_per_s']=None
            elif change=='relift':rows[-1]['metrics']['relifts']=1.
            elif change=='exit':rows[0]['practical']['exit_speed_mps']=43.
            elif change=='exit_unknown':rows[0]['practical']['exit_speed_mps']=None
            else:rows[0]['metrics']['entry_speed']=50.
            base=publish(base,rows);other,*_,current=base
            self.assertEqual(other.status(current,NOW).get('shadow_candidates'),[],change)

    def test_whole_connected_section_can_veto_shadow_member_gain(self):
        fixture=add_chain(hypothesis(),earlier=20.,latest=19.6)
        coach,*_,current=fixture
        self.assertEqual(coach.status(current,NOW).get('shadow_candidates'),[])
        audit=coach.status(current,NOW).get('candidate_readiness',[])
        failed=[code for item in audit for action in item['actions'] for code in action['failed_checks']]
        self.assertIn('CONNECTED_SECTION_NOT_FASTER',failed)

    def test_invalidation_and_new_attempt_revoke_diagnostics_before_worker_catches_up(self):
        for change in ('latest_invalid','reference_invalid','new_attempt'):
            fixture=hypothesis();coach,shadow,_,rows,safety,current=fixture
            self.assertTrue(coach.status(current,NOW)['shadow_candidates'])
            if change=='latest_invalid':shadow.invalidated.add((rows[-1]['session'],rows[-1]['lap']))
            elif change=='reference_invalid':shadow.invalidated.add((rows[0]['session'],rows[0]['lap']))
            else:
                row=rows[-1]
                key=(row['session'],row['corner'],row['window'],row['practical']['stint_id'])
                shadow.attempts[key]=dict(lap=row['lap']+1)
            coach.observe(shadow,safety)
            view=coach.status(current,NOW)
            self.assertEqual(view['shadow_candidates'],[],change)
            selected=[action for audit in view['candidate_readiness'] for action in audit['actions'] if action['selected']]
            self.assertEqual(selected,[],change)

    def test_recorded_rows_are_counted_as_rejected_not_live_diagnostics(self):
        fixture=prepared();rows=deepcopy(fixture[3])
        for row in rows:row['source']='IRACING_IBT'
        fixture=publish(fixture,rows);coach,*_,current=fixture
        view=coach.status(current,NOW)
        self.assertEqual(view.get('source_rejections',{}).get('RECORDED_OR_UNTRUSTED_SOURCE'),2)
        self.assertEqual(view.get('candidate_readiness'),[])
        self.assertEqual(view.get('shadow_candidates'),[])

    def test_live_busy_gate_exposes_reason_and_does_not_promote_shadow(self):
        fixture=prepared();coach,shadow,_,_,safety,current=fixture
        coach.observe(shadow,dict(safety,practical_no_overlap=False))
        self.assertEqual(candidates(fixture),[])
        gate=coach.status(current,NOW).get('delivery_gate',{})
        self.assertEqual(gate.get('stage'),'SAFETY_UNCONFIRMED')
        self.assertIn('practical_no_overlap',gate.get('failed_checks',[]))

    def test_delivery_lifecycle_is_bounded_owned_and_partial_completion_is_not_success(self):
        fixture=prepared();coach,*_,current=fixture
        model=candidates(fixture)[0];model.update(_run=current[2],_lap=current[1]['lap_number'])
        for index in range(40):
            coach.record_delivery(str(index),'queued',model,current=current,now=NOW)
        coach.record_delivery('39','started',model,current=current,now=NOW)
        coach.record_delivery('39','completed',model,current=current,now=NOW,dropped_parts=1)
        view=coach.status(current,NOW)
        self.assertLessEqual(len(coach._delivery_diagnostics),32)
        self.assertEqual(view['delivery_history'][-1]['stage'],'completed_partial')
        self.assertFalse(view['delivery_history'][-1]['delivered'])
        other=(current[0],dict(current[1]),'different-run')
        coach.record_delivery('foreign','completed',model,current=other,now=NOW)
        self.assertNotIn('foreign',coach._delivery_diagnostics)
        copy=coach.status(current,NOW);copy['delivery_history'][-1]['stage']='tampered'
        self.assertEqual(coach.status(current,NOW)['delivery_history'][-1]['stage'],'completed_partial')

    def test_existing_service_receipts_reach_diagnostics_and_keep_followup_contract(self):
        from test_slip_four_service import prepared as service_prepared, choose
        with service_prepared() as fixture:
            service=fixture[0];item=choose(service)
            self.assertIsNotNone(item)
            service.queued(dict(id='actual-service-event',expires_at=service.updated_at+8),item['token'])
            service.delivery('actual-service-event','started')
            service.delivery('actual-service-event','completed')
            view=service.slip_coaching.status(service.current,service.updated_at)
            self.assertEqual([row['stage'] for row in view['delivery_history'][-1]['transitions']],
                             ['queued','started','completed'])
            self.assertTrue(view['delivery_history'][-1]['delivered'])
            self.assertEqual(service.assessment['state'],'OBSERVING')

    def test_rolling_shadow_readiness_contains_candidate_checks_without_live_permission(self):
        fixture=prepared();_,shadow,producer,rows,safety,_=fixture
        row=rows[-1]
        window=SimpleNamespace(lap=row['lap'],corner={'id':'C1'},kind='outcome',exit_at=row['end_s'])
        job=shadow.job(producer.run_id,dict(jobs=(window,)),safety,producer.status())
        with patch('slip_shadow.analyze_live_pass',return_value=dict(rows=[row],observations=[],reason_codes=[])):
            shadow.process(job)
        readiness=shadow.view(details=True)['latest']['readiness']
        self.assertTrue(readiness)
        self.assertIn('coaching',readiness[0])
        self.assertFalse(readiness[0]['coaching']['coaching_eligible'])


if __name__=='__main__':
    unittest.main()
