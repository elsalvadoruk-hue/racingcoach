"""Late verdict propagation through actual collectors, view and overlay arithmetic."""
from collections import deque
from types import SimpleNamespace
from threading import RLock
import unittest
import numpy as np

from corner_controls import CornerControls
from live_controls import ControlAdvisor
from live_corners import LiveCornerCoach, corner_answer
from live_views import LiveViews
from overlay_feedback import corner_feedback
from race_radio import RaceRadio
from test_voice_m5_m6 import sample

DEFS = [dict(id='C0', call='앞 코너', entry_pct=.05, apex_pct=.07, exit_pct=.10),
        dict(id='C1', call='1번 코너', entry_pct=.2, apex_pct=.23, exit_pct=.26)]
IDENTITY = dict(game='lmu', car_id=1, track_id=2, track_config='A')


class Circuit:
    def __init__(self):
        self.coach = LiveCornerCoach(lambda _: DEFS)
        self.controls = CornerControls()
        self.t = 0.
        self.last = None

    def tick(self, index, lap=1, dt=.1, context='CLEAR', **changes):
        s = sample(self.t, index/200, lap)
        s.update(comparison_traffic_context=context,
                 traffic_context='SOLO' if context=='CLEAR' else 'TRAFFIC_PRESENT',
                 brake=.5 if 9<=index<=14 or 39<=index<=45 else 0.,
                 throttle=0. if 9<=index<=14 or 39<=index<=45 else .8,
                 lmu_lap_invalidated=False, lmu_count_lap_flag=2)
        s.update(changes)
        self.coach.ingest(s, IDENTITY, self.t, 4000.)
        self.controls.ingest(self.coach, s, s['traffic_context'], False)
        self.last=s
        self.t+=dt
        return s

    def lap(self, lap, stop=200, dt=.1, context='CLEAR', **changes):
        for i in range(stop):
            self.tick(i,lap,dt,context,**changes)

    def overlay(self):
        # The production LiveViews method exports both strict copies. No app,
        # native overlay, SDK, background thread or device is constructed.
        empty = SimpleNamespace(view=lambda *a,**k:None)
        latest={**self.last, 'wall_time':self.t}
        live=SimpleNamespace(lock=RLock(),clock=lambda:self.t,samples=deque([latest]),
            state='CONNECTED',radio=SimpleNamespace(metadata={'track_length_m':4000.,'session_type':'Test'}),
            fuel_history=[],race_options={},lap_sectors=SimpleNamespace(delta=lambda:None),
            practice=empty,drill=None,run_id='run',identity=IDENTITY,game='lmu',
            _slip_safety_context=lambda *a,**k:{},
            driving_learning=SimpleNamespace(slip_shadow=SimpleNamespace(generation=0,publication=0,
                invalidation_context=lambda:None)), race_result=empty,corners=self.coach,
            _formation_view=lambda s:None,damage=SimpleNamespace(overlay_view=lambda s:None),
            corner_controls=self.controls,control_recommendations=empty,overlay_laps=empty)
        return LiveViews.overlay_state(live)


class LateCornerTests(unittest.TestCase):
    def test_active_delayed_impact_is_sticky_and_preserves_completed_normal_corner(self):
        f=Circuit()
        for i in range(51):
            f.tick(i, **({'lmu_last_impact_et':4.5} if i==50 else {}))
        self.assertFalse(f.coach.active['clean'])
        self.assertFalse(f.controls.pass_data['valid'])
        revision=f.coach.speech_revision
        for i in range(51,56): f.tick(i,lmu_last_impact_et=4.5)
        self.assertFalse(f.coach.last_observation['clean'])
        self.assertFalse(f.coach.last_pass['comparison_eligible'])
        self.assertIsNone(f.coach.last_measurement)
        self.assertFalse(f.controls.rows['C1'])
        self.assertEqual(len(f.controls.rows['C0']),1)
        self.assertTrue(f.coach.lap['C0']['clean'])
        self.assertEqual(f.coach.speech_revision,revision)

    def test_impact_arrival_before_at_and_after_exit_retracts_same_corner(self):
        for arrival in (51,52,53,55):
            with self.subTest(arrival=arrival):
                f=Circuit()
                for i in range(57): f.tick(i,**({'lmu_last_impact_et':4.5} if i>=arrival else {}))
                self.assertIsNone(f.coach.last_measurement)
                self.assertFalse(f.coach.last_observation['clean'])
                self.assertFalse(f.controls.rows['C1'])
                self.assertEqual(len(f.controls.rows['C0']),1)

    def test_outside_active_impact_preserves_it_and_its_strict_export(self):
        f=Circuit()
        for i in range(56): f.tick(i,**({'lmu_last_impact_et':2.5} if i>=50 else {}))
        self.assertTrue(f.coach.last_observation['clean'])
        self.assertTrue(f.coach.last_pass['comparison_eligible'])
        self.assertEqual(len(f.controls.rows['C1']),1)

    def test_old_corner_retraction_does_not_restart_current_control_collection(self):
        f=Circuit(); f.lap(1,50)
        data=f.controls.pass_data
        f.tick(50,lmu_last_impact_et=1.5)
        self.assertIs(f.controls.pass_data,data)
        self.assertFalse(f.coach.last_observation['clean'])
        self.assertTrue(f.coach.active['clean'])
        for i in range(51,56): f.tick(i,lmu_last_impact_et=1.5)
        self.assertFalse(f.controls.rows['C0'])
        self.assertEqual(len(f.controls.rows['C1']),1)

    def test_unrelated_export_and_card_survive_completed_other_corner_retraction(self):
        f=Circuit(); f.lap(1,56)
        observation=f.coach.last_observation
        measurement=f.coach.last_measurement
        card=f.controls.card={'id':'other','corner':'C1'}
        f.tick(56,lmu_last_impact_et=1.5)
        self.assertIs(f.coach.last_observation,observation)
        self.assertIs(f.coach.last_measurement,measurement)
        self.assertTrue(observation['clean'])
        self.assertIs(f.controls.card,card)

    def test_impact_on_observed_corner_endpoints_is_not_lost(self):
        for endpoint in ('entry','exit'):
            with self.subTest(endpoint=endpoint):
                f=Circuit(); f.lap(1,56)
                p=f.coach.last_observation
                impact=p['exit_at'] if endpoint=='exit' else p['exit_at']-p['duration_s']
                f.tick(56,lmu_last_impact_et=impact)
                self.assertIsNone(f.coach.last_measurement)
                self.assertFalse(f.controls.rows['C1'])

    def test_completed_retraction_reaches_real_view_and_overlay_without_window(self):
        reference=SimpleNamespace(at=lambda p:p*20,distance=np.array([.2,.23,.26]),
                                  times=np.array([4.,4.6,5.2]),grid={})
        for verdict in ({'lmu_last_impact_et':4.5},{'lmu_lap_invalidated':True},
                        {'lmu_count_lap_flag':0}):
            with self.subTest(verdict=verdict):
                f=Circuit(); f.lap(1,56)
                self.assertIsNotNone(corner_feedback(reference,f.overlay()))
                f.last['workload_in_s']=30.
                radio=SimpleNamespace(control_window=lambda *a:True)
                f.controls.card={'id':'candidate','corner':'C1','bias_parts':['test'],
                    'initial':52.,'target':52.2,'settings':f.controls._signature(f.last),'expires_at':f.t+30}
                token=('candidate',52.,52.2,f.controls.revision)
                self.assertTrue(f.controls.bias_valid(token,f.last,radio,f.t))
                revision=f.coach.comparison_retraction
                speech=f.coach.speech_revision
                f.tick(56,**verdict)
                view=f.overlay()
                self.assertIsNone(view['corner_pass'])
                self.assertFalse(view['corner_observation']['clean'])
                self.assertIsNone(corner_feedback(reference,view))
                self.assertFalse(f.controls.rows['C1'])
                self.assertIsNone(f.controls.card)
                self.assertFalse(f.controls.bias_valid(token,f.last,radio,f.t))
                self.assertNotEqual(f.coach.comparison_retraction,revision)
                self.assertEqual(f.coach.speech_revision,speech)  # No pending focus to revoke.
                revision=f.coach.comparison_retraction
                f.tick(57,**verdict)
                self.assertEqual(f.coach.comparison_retraction,revision)

    def test_old_reference_retraction_clears_pair_but_preserves_current_strict_export(self):
        f=Circuit(); f.lap(1); f.lap(2,56,dt=.12)
        self.assertIsNotNone(f.coach.last_pass['delta_s'])
        measurement=f.coach.last_measurement
        f.tick(56,2,lmu_last_impact_et=4.5)
        self.assertIsNone(f.coach.last_pass)
        self.assertFalse(f.coach.references['C1'])
        self.assertIs(f.coach.last_measurement,measurement)
        self.assertTrue(f.coach.last_observation['clean'])
        self.assertEqual([r['lap'] for r in f.controls.rows['C1']],[2])

    def test_reference_retraction_revokes_review_focus_and_published_revision(self):
        f=Circuit(); f.lap(1); f.lap(2,dt=.12); f.tick(0,3)
        self.assertIsNotNone(f.coach.review)
        self.assertIsNotNone(f.coach.focus)
        before=f.coach.speech_revision
        radio=RaceRadio()
        radio.run_id='run'; radio.latest=f.last; radio.last_sample=f.t
        radio.corner_revision=before
        focus=f.coach.focus
        event=dict(id='pending-corner',key='corner_focus',run_id='run',not_before=0.,expires_at=f.t+30,
                   role='coach',group='corner_focus',
                   condition=('corner_ahead',(focus['until_pct'],.001,before,focus['id'],focus['cause'])))
        self.assertTrue(radio.valid(event,f.t))
        # Source identity selects the reference used by this specific focus.
        source=f.coach.references[f.coach.focus['id']][0]
        f.tick(1,3,lmu_last_impact_et=source['exit_at']-source['duration_s']/2)
        self.assertIsNone(f.coach.review)
        self.assertIsNone(f.coach.focus)
        self.assertNotEqual(before,f.coach.speech_revision)
        radio.corner_revision=f.coach.speech_revision
        self.assertFalse(radio.valid(event,f.t))

    def test_unlocated_lap_verdict_does_not_erase_previous_lap(self):
        f=Circuit(); f.lap(1); f.lap(2,56)
        f.tick(56,2,lmu_lap_invalidated=True)
        self.assertEqual([r['lap'] for r in f.coach.references['C1']],[1])
        self.assertEqual([r['lap'] for r in f.controls.rows['C1']],[1])
        self.assertIsNone(f.coach.last_measurement)

    def test_persistent_invalid_lap_cannot_open_new_clean_corner(self):
        f=Circuit(); f.lap(1,56,lmu_lap_invalidated=True)
        self.assertFalse(f.coach.last_observation['clean'])
        self.assertFalse(f.controls.rows['C1'])

    def test_new_run_drops_old_active_and_timestamp_axis(self):
        f=Circuit(); f.lap(1,50)
        self.assertIsNotNone(f.coach.active)
        f.tick(50,run_id='new-run',lmu_last_impact_et=4.5)
        self.assertIsNone(f.coach.active)
        self.assertIsNone(f.coach.last_observation)
        self.assertFalse(f.controls.rows)
        for i in range(51,56): f.tick(i,run_id='new-run',lmu_last_impact_et=4.5)
        self.assertIsNone(f.coach.last_measurement)


class LatePassTests(unittest.TestCase):
    def test_active_and_exit_arrival_do_not_store_impact_pass(self):
        for arrival in (10,13,14,15):
            with self.subTest(arrival=arrival):
                a=ControlAdvisor(); a.agree=[0.,100.]
                for i in range(17):
                    s=sample(i*.1,.19+i*.005)
                    s.update(brake=.5 if 2<=i<=13 else 0.,control_segment=DEFS[1] if 2<=i<=13 else None)
                    if i>=arrival: s['lmu_last_impact_et']=.5
                    a.ingest(s)
                    if i==arrival and a.active_pass: self.assertFalse(a.active_pass['valid'])
                self.assertFalse(a.passes)

    def test_late_active_impact_preserves_other_pass_and_abs_denominators(self):
        import test_voice_m5_m6 as fixtures
        f=fixtures.PassEvidenceTests(); f.setUp(); f.braking()
        first=dict(f.a.passes[0])
        for i in range(14):
            f.tick(.2+i*.001,brake=.5 if i<13 else 0.,**({'lmu_last_impact_et':1.7} if i>=8 else {}))
        self.assertEqual(list(f.a.passes),[first])
        self.assertEqual(f.a.view()['brake_s'],first['brake_s'])
        self.assertEqual(f.a.view()['abs_observed_s'],first['abs_observed_s'])


class RearAnswerTests(unittest.TestCase):
    def check_pair(self, reference_context,current_context):
        f=Circuit(); f.lap(1,context=reference_context)
        for i in range(56): f.tick(i,2,.12,current_context,speed_mps=30. if i==46 else 40.)
        self.assertLess(f.coach.last_pass['min_speed_delta_kph'],-3.)
        answer=corner_answer(f.coach.view())
        self.assertIn('0.24초',answer)
        self.assertIn('보류',answer)
        self.assertNotIn('큰 차이가 없었습니다',answer)
        self.assertEqual(f.coach.last_pass['findings_withheld'],'rear_only')

    def test_current_rear_reference_clear(self):
        self.check_pair('CLEAR','REAR_ONLY')

    def test_current_clear_reference_rear(self):
        self.check_pair('REAR_ONLY','CLEAR')

    def test_clear_clear_small_detail_difference_is_not_withheld(self):
        f=Circuit(); f.lap(1); f.lap(2,56,dt=.12)
        self.assertFalse(f.coach.last_pass['findings'])
        self.assertNotIn('findings_withheld',f.coach.last_pass)
        self.assertIn('큰 차이가 없었습니다',corner_answer(f.coach.view()))


class SelectiveSpeechTests(unittest.TestCase):
    """Actual reminder/emit/valid; emitted IDs, conditions and deadlines never rewritten."""
    definitions=[dict(id='C0',call='앞 코너',entry_pct=.2,apex_pct=.225,exit_pct=.25),
                 dict(id='C1',call='뒤 코너',entry_pct=.4,apex_pct=.43,exit_pct=.46)]

    def pending(self, focus_id='C1', index=None, speech_s=4.5):
        from copy import deepcopy
        f=Circuit(); f.coach.lookup=lambda _:self.definitions
        f.lap(1)
        for i in range(200):
            dt=.12 if focus_id=='C1' else .14 if 40<=i<50 else .1
            f.tick(i,2,dt=dt)
        index=(60 if focus_id=='C1' else 20) if index is None else index
        for i in range(index+1): f.tick(i,3)
        focus=f.coach.focus
        self.assertEqual(focus['id'],focus_id)
        due=f.coach.reminder(f.last,100.,4000.,[speech_s])
        self.assertIsNotNone(due)
        radio=RaceRadio(); radio.run_id='run'
        radio.latest=f.last; radio.last_sample=f.t; radio.corner_revision=f.coach.speech_revision
        event=radio.emit('corner_focus',f.t,focus['text'],role='coach',group='corner_focus',ttl=8.,cooldown=20,
            condition=('corner_ahead',(due['until_pct'],due['margin_pct'],f.coach.speech_revision,focus['id'],focus['cause'])))
        self.assertIsNotNone(event)
        self.assertTrue(radio.valid(event,f.t))
        self.assertTrue(focus['announced'])
        return f,radio,event,focus,index,deepcopy(event),radio.serial,dict(radio.sent),speech_s

    def changed(self, case, **changes):
        f,radio,_,_,index,*_=case
        f.tick(index+1,3,**changes)
        radio.corner_revision=f.coach.speech_revision
        radio.latest=f.last; radio.last_sample=f.t

    def retained(self, case):
        f,radio,event,focus,_,original,serial,sent,speech_s=case
        self.assertIs(f.coach.focus,focus)
        self.assertTrue(radio.valid(event,f.t))
        self.assertEqual(event,original)
        self.assertIn(event,radio.pending)
        self.assertTrue(focus['announced'])
        # Repeat the production selection gate. It must not emit a replacement.
        for _ in range(3):
            due=f.coach.reminder(f.last,100.,4000.,[speech_s])
            self.assertIsNone(due)
        self.assertEqual(radio.serial,serial)
        self.assertEqual(radio.sent,sent)
        self.assertEqual(sum(e['id']==event['id'] for e in radio.pending),1)

    def test_c0_retraction_keeps_actual_pending_c1(self):
        case=self.pending(); f=case[0]
        source=f.coach.references['C0'][0]
        count=f.coach.comparison_retraction
        self.changed(case,lmu_last_impact_et=(source['entry_at']+source['exit_at'])/2)
        self.assertGreater(f.coach.comparison_retraction,count)
        self.retained(case)

    def test_c1_retraction_keeps_actual_pending_c0(self):
        case=self.pending('C0'); f=case[0]
        source=f.coach.references['C1'][0]
        self.changed(case,lmu_last_impact_et=(source['entry_at']+source['exit_at'])/2)
        self.retained(case)

    def revoke_source(self, member):
        for corner in ('C0','C1'):
            with self.subTest(corner=corner):
                case=self.pending(corner)
                f,radio,event,focus,_,original,*_=case
                source=focus['source_passes'][member]
                self.changed(case,lmu_last_impact_et=(source['entry_at']+source['exit_at'])/2)
                self.assertIsNone(f.coach.focus)
                self.assertFalse(radio.valid(event,f.t))
                self.assertEqual(event,original)

    def test_current_source_impact_invalidates_owned_event(self):
        self.revoke_source(0)

    def test_reference_source_impact_invalidates_owned_event(self):
        self.revoke_source(1)

    def test_unrelated_active_impact_keeps_pending_and_diagnostic_count(self):
        case=self.pending(index=44,speech_s=12.)
        f=case[0]
        self.assertEqual(f.coach.active['id'],'C0')
        count=f.coach.comparison_retraction
        self.changed(case,lmu_last_impact_et=f.coach.active['entry_at']+.1)
        self.assertFalse(f.coach.active['clean'])
        self.assertGreater(f.coach.comparison_retraction,count)
        self.retained(case)

    def test_unlocated_other_lap_verdict_keeps_pending_pair(self):
        for verdict in ({'lmu_lap_invalidated':True},{'lmu_count_lap_flag':0}):
            with self.subTest(verdict=verdict):
                case=self.pending()
                self.changed(case,**verdict)  # Current lap3; focus sources are lap2/lap1.
                self.retained(case)

    def test_repeat_impact_does_not_change_pending_id_deadline_or_cooldown(self):
        case=self.pending(); f=case[0]
        source=f.coach.references['C0'][0]
        impact=(source['entry_at']+source['exit_at'])/2
        self.changed(case,lmu_last_impact_et=impact)
        count=f.coach.comparison_retraction
        self.retained(case)
        f.tick(case[4]+2,3,lmu_last_impact_et=impact)
        case[1].corner_revision=f.coach.speech_revision
        case[1].latest=f.last; case[1].last_sample=f.t
        self.assertEqual(f.coach.comparison_retraction,count)
        self.retained(case)

    def test_global_condition_scope_still_invalidates_old_event(self):
        case=self.pending()
        self.changed(case,tire_set_id=2)
        self.assertFalse(case[1].valid(case[2],case[0].t))
        self.assertEqual(case[2],case[5])

    def test_global_run_boundary_still_invalidates_old_event(self):
        case=self.pending()
        self.changed(case,run_id='next-run')
        self.assertFalse(case[1].valid(case[2],case[0].t))
        self.assertEqual(case[2],case[5])

    def test_global_geometry_change_still_invalidates_old_event(self):
        case=self.pending(); f=case[0]
        old=f.coach.revision
        f.coach.lookup=lambda _:[{**d,'exit_pct':d['exit_pct']+.001} for d in self.definitions]
        f.coach.checked_at=f.t-31.  # Saved geometry becomes due for the normal lookup.
        self.changed(case)
        self.assertNotEqual(f.coach.revision,old)
        self.assertFalse(case[1].valid(case[2],f.t))
        self.assertEqual(case[2],case[5])


if __name__=='__main__': unittest.main(verbosity=2)
