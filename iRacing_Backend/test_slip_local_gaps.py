"""Retain independent continuous corners across bounded, observed-state holes."""
from collections import Counter
from copy import deepcopy
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from slip_live_passes import analyze_live_pass,LiveSlipAttempt
from slip_shadow import SlipShadow
from slip_practical import build_practical_feedback
from test_slip_live_passes import IDENTITY,SETUP,producer,sample,feed

CORNERS=[dict(id='A',entry_pct=.1,apex_pct=.15,exit_pct=.2),
         dict(id='B',entry_pct=.65,apex_pct=.75,exit_pct=.85)]


def run(drop=(), *, mutate=None, nominal_hz=None):
    value=producer()
    value.configure(IDENTITY,'run-live',CORNERS,1000.,setup=SETUP,
                    boundaries_verified=True,nominal_hz=nominal_hz)
    shadow=SlipShadow();batches=[];before=None
    for i in range(1201):
        if i in drop:continue
        frame=sample(i,lap=1+i//400,pct=(i%400)/400)
        if mutate:mutate(frame,i)
        now=frame['slip_observation']['received_monotonic_s']
        batch=value.ingest(frame,now=now,occurred_at=1700000000+frame['session_time'])
        batches.append(batch)
        job=shadow.job('run-live',batch,{},value.status())
        if job:shadow.process(job)
        if i==599:before=deepcopy(list(shadow.rows.values()))
    return value,shadow,batches,before


class LocalGapTests(unittest.TestCase):
    def test_one_hole_between_corners_preserves_prior_and_later_measurements(self):
        value,shadow,batches,before=run({600})
        rows=list(shadow.rows.values())
        lap2=[r for r in rows if r['lap']==2]
        self.assertTrue(lap2)
        self.assertTrue(all(r['validity']=='VALID' for r in lap2))
        prior={r['id']:r for r in before if r['lap']==2}
        self.assertTrue(prior)
        for row in lap2:
            if row['id'] in prior:self.assertEqual(row['metrics'],prior[row['id']]['metrics'])
        self.assertNotIn((value.session,2),shadow.invalidated)
        self.assertIn((value.session,2),shadow.completed)
        self.assertFalse(value.blocked)
        self.assertEqual(value.status()['source_gaps']['local'],1)
        self.assertEqual(value.status()['source_gaps']['lap'],0)

    def test_hole_inside_corner_rejects_its_window_and_preserves_other_corner(self):
        value,shadow,_,_=run({460})
        rows=[r for r in shadow.rows.values() if r['lap']==2]
        self.assertTrue(rows)
        first=[r for r in rows if r['start_s']<1700000130]
        later=[r for r in rows if r['start_s']>=1700000130]
        self.assertTrue(later)
        self.assertTrue(all(r['validity']=='INVALID' for r in first))
        self.assertTrue(all(r['validity']=='VALID' for r in later))
        failed=next(o for recent in shadow.recent if recent['lap']==2 and recent['corner']=='A'
                    and recent['kind']=='outcome' for o in recent['observations'])
        self.assertEqual(failed['validity'],'INVALID')
        self.assertIn('SOURCE_SAMPLE_GAP',failed['reason_codes'])
        self.assertNotIn((value.session,2),shadow.invalidated)
        self.assertFalse(any(r['checks']['origin_verified'] or r['checks']['geometry_verified'] for r in rows))

    def test_unaffected_completed_passes_support_actual_observational_comparison(self):
        value,shadow,_,_=run({600,1000})
        rows=list(shadow.rows.values())
        target=next(r for r in rows if r['lap']==3 and r['validity']=='VALID')
        built=build_practical_feedback(target,rows,epoch=shadow.generation,exit_at=target['end_s'],
            run_id='run-live',trusted_live=True)
        self.assertEqual(built['status'],'available',built)
        self.assertEqual(built['sample_count'],1)
        self.assertEqual(built['presentation']['reference_state'],'provisional')
        self.assertFalse(built['presentation']['checks']['origin_verified'])
        self.assertFalse(built['learning_eligible'])
        self.assertFalse(built['coaching_eligible'])

    def test_bounded_holes_do_not_create_new_comparison_stints(self):
        value,shadow,_,_=run({600,1000})
        rows=[r for r in shadow.rows.values() if r['lap'] in (2,3)]
        self.assertEqual(len({r['practical']['stint_id'] for r in rows}),1)
        self.assertEqual(value.status()['source_gaps']['local'],2)

    def test_long_source_or_receipt_hole_invalidates_lap(self):
        for kind in ('source','receipt'):
            with self.subTest(kind=kind):
                def mutate(f,i):
                    if kind=='receipt' and i>=601:f['slip_observation']['received_monotonic_s']+=.5
                drop=set(range(600,606)) if kind=='source' else {600}
                value,shadow,_,_=run(drop,mutate=mutate)
                self.assertIn((value.session,2),shadow.invalidated)
                self.assertTrue(all(r['validity']=='INVALID' for r in shadow.rows.values() if r['lap']==2))
                self.assertEqual(value.status()['source_gaps']['local'],0)

    def test_hole_across_start_line_is_not_used_as_completion_proof(self):
        value,shadow,_,_=run({799})
        self.assertIn((value.session,2),shadow.invalidated)
        self.assertNotIn((value.session,2),shadow.completed)

    def test_changed_or_unknown_source_state_at_hole_keeps_lap_protection(self):
        for kind in ('incident','pulse','pit','grass','unknown_event','unknown_setup','setup','compound','control','unknown_control'):
            with self.subTest(kind=kind):
                def mutate(f,i):
                    if i<601:return
                    if kind=='incident':f['incidents']=1
                    elif kind=='pulse' and i==601:f['incident_severity']=1031
                    elif kind=='pit' and i==601:f['on_pit_road']=True
                    elif kind=='grass' and i==601:f['track_surface']=0
                    elif kind=='unknown_event' and i==601:f.pop('incident_severity')
                    elif kind=='unknown_setup' and i==601:f['setup_fingerprint']=None
                    elif kind=='setup':f['setup_fingerprint']='b'*24
                    elif kind=='compound':f['tire_compound']=1
                    elif kind=='control':f['tc_setting']=3
                    elif kind=='unknown_control':f['tc_setting']=None
                value,shadow,_,_=run({600},mutate=mutate)
                self.assertIn((value.session,2),shadow.invalidated)
                self.assertEqual(value.status()['source_gaps']['local'],0)

    def test_local_hole_never_promotes_incomplete_window_even_after_completion(self):
        value,shadow,_,_=run({460})
        invalid=[r for r in shadow.rows.values() if r['lap']==2 and r['validity']=='INVALID']
        before={r['id']:deepcopy(r) for r in shadow.rows.values() if r['lap']==2}
        job=shadow.job('run-live',dict(completed_laps=((value.session,2),)),{},value.status())
        shadow.process(job)
        self.assertTrue(all(shadow.rows[r['id']]['validity']=='INVALID' for r in invalid))
        self.assertEqual(before,{r['id']:r for r in shadow.rows.values() if r['lap']==2})

    def test_source_hole_evidence_is_bounded_and_serializable(self):
        value,_,_,_=run(set(range(410,1190,20)))
        gaps=value.status()['source_gaps']
        self.assertGreater(gaps['total'],8)
        self.assertLessEqual(len(gaps['recent']),8)
        self.assertTrue(all(row['scope'] in ('window','lap') for row in gaps['recent']))
        json.dumps(gaps,allow_nan=False)

    def test_input_samples_are_unchanged(self):
        value=producer();frames=[sample(i) for i in range(100)]
        frames.pop(50);before=deepcopy(frames)
        feed(value,frames)
        self.assertEqual(frames,before)

    def test_attempt_survives_ingest_job_limit_and_missing_worker(self):
        value=producer();shadow=SlipShadow()
        with patch('slip_live_passes.MAX_JOBS_PER_INGEST',0):
            for i in range(401):
                f=sample(i)
                batch=value.ingest(f,now=f['session_time']+1000,occurred_at=f['session_time']+1700000000)
                self.assertFalse(batch['jobs'])
                shadow.job('run-live',batch,{},value.status())
        self.assertTrue(shadow.attempts)
        self.assertFalse(shadow.rows)
        self.assertTrue(all(a['lap']==1 for a in shadow.attempts.values()))

    def test_new_unavailable_attempt_cancels_old_cue_before_worker_analysis(self):
        from test_slip_practical_coaching import prepared,candidates,NOW
        fixture=prepared();coach,shadow,value,rows,safety,current=fixture
        model=candidates(fixture)[0];last=rows[-1]
        old_job=shadow.job(value.run_id,{},safety,value.status())
        attempt=LiveSlipAttempt(value.run_id,value.generation,value.session,3,last['corner'],last['window'],
                                value.practical_stint_id,500.)
        shadow.job(value.run_id,dict(attempts=(attempt,)),safety,value.status())
        coach.observe(shadow,safety)
        self.assertFalse(coach.applicable(model,current,NOW))
        # A queued older worker result cannot undo this source-owned attempt.
        shadow.process(old_job)
        coach.process(shadow,value,value.definitions,now=NOW)
        self.assertEqual(candidates(fixture),[])

    def test_unrelated_attempt_does_not_cancel_an_independent_cue(self):
        from test_slip_practical_coaching import prepared,candidates,NOW
        from slip_history import digest
        fixture=prepared();coach,shadow,value,rows,safety,current=fixture
        model=candidates(fixture)[0]
        attempt=LiveSlipAttempt(value.run_id,value.generation,value.session,3,digest('other-corner'),
                                digest('other-window'),value.practical_stint_id,500.)
        shadow.job(value.run_id,dict(attempts=(attempt,)),safety,value.status())
        coach.observe(shadow,safety)
        self.assertTrue(coach.applicable(model,current,NOW))

    def test_unavailable_connected_outcome_does_not_fall_back_to_member_advice(self):
        from test_slip_four_coaching import add_chain,action_fixture,publish
        from test_slip_practical_coaching import candidates
        for kind in ('invalid','missing_latest','missing_entry'):
            with self.subTest(kind=kind):
                fixture=add_chain(action_fixture());rows=deepcopy(fixture[3])
                for row in list(rows):
                    if row['practical'].get('window_kind')!='chain':continue
                    if kind=='invalid':row['validity']='INVALID'
                    elif kind=='missing_latest' and row['lap']==2:rows.remove(row)
                    elif kind=='missing_entry':row['phase']='mid'
                self.assertEqual(candidates(publish(fixture,rows)),[])

    def test_dropped_connected_outcome_blocks_member_cue_without_metrics(self):
        from test_slip_four_coaching import action_fixture
        from test_slip_practical_coaching import candidates,NOW
        from slip_history import digest
        from slip_live_passes import corner_key,VERSION
        fixture=action_fixture();coach,shadow,value,rows,safety,current=fixture
        model=candidates(fixture)[0]
        window=next(w for w in value.definitions if w['kind']=='chain')
        attempt=LiveSlipAttempt(value.run_id,value.generation,value.session,2,
            corner_key(value.corners[window['members'][0]],window),digest([VERSION,window]),
            value.practical_stint_id,rows[-1]['end_s'])
        shadow.job(value.run_id,dict(attempts=(attempt,)),safety,value.status())
        coach.observe(shadow,safety)
        self.assertFalse(coach.applicable(model,current,NOW))
        coach.process(shadow,value,value.definitions,now=NOW)
        self.assertEqual(candidates(fixture),[])

    def test_correlated_three_cm_start_line_sample_preserves_traversal(self):
        def mutate(f,i):
            if i==400:
                f['distance_pct']=f['slip_observation']['distance_pct']=-.03/1000.
        value,shadow,_,_=run(mutate=mutate)
        self.assertNotIn((value.session,1),shadow.invalidated)
        self.assertIn((value.session,2),shadow.completed)
        self.assertEqual(value.status()['boundary_positions']['total'],1)
        self.assertTrue(all(r['validity']=='VALID' for r in shadow.rows.values() if r['lap']==2))

    def test_boundary_exception_rejects_large_mid_lap_or_unmatched_positions(self):
        for kind in ('large','middle','lap','tick','clock','replay','pit','slow','scope'):
            with self.subTest(kind=kind):
                def mutate(f,i):
                    target=500 if kind=='middle' else 400
                    if i!=target:return
                    f['distance_pct']=f['slip_observation']['distance_pct']=(-.11 if kind=='large' else -.03)/1000.
                    if kind=='lap':f['lap_number']=f['slip_observation']['lap']=1
                    elif kind=='tick':f['slip_observation']['sample_seq']-=2
                    elif kind=='clock':
                        f['session_time']-=.2;f['slip_observation']['timestamp_s']=f['session_time']
                    elif kind=='replay':f['is_replay']=True
                    elif kind=='pit':f['on_pit_road']=True
                    elif kind=='slow':f['slip_observation']['vx_mps']=.01
                    elif kind=='scope':f['slip_observation']['distance_pct']=0.
                value,shadow,_,_=run(mutate=mutate)
                self.assertNotIn((value.session,2),shadow.completed)
                self.assertEqual(value.status()['boundary_positions']['total'],0)

    def test_boundary_alignment_cannot_erase_a_simultaneous_incident(self):
        def mutate(f,i):
            if i==400:
                f['distance_pct']=f['slip_observation']['distance_pct']=-.03/1000.
                f['incident_severity']=1031
        value,shadow,_,_=run(mutate=mutate)
        self.assertIn((value.session,2),shadow.invalidated)
        self.assertNotIn((value.session,2),shadow.completed)


if __name__=='__main__':unittest.main()
