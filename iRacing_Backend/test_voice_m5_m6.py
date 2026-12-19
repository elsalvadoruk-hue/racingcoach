"""Pass evidence and comparison isolation; synthetic input, no SDK/audio/DB."""
import unittest

from live_controls import ControlAdvisor, control_answer
from control_recommendations import ControlRecommendations


def sample(t=0., pct=.1, lap=1, **changes):
    return dict(session_time=t, distance_pct=pct, lap_number=lap, run_id='run',
                on_track=True, is_replay=False, on_pit_road=False, track_surface=3,
                session_state=4, session_flags=0, incidents=0, car_left_right=1,
                traffic_context='SOLO', speed_mps=40., steering_rad=.2, yaw_rate=.3,
                brake=0., throttle=0., abs_active=False, brake_bias=52., tc_setting=4,
                abs_setting=3, tire_compound=0, track_wetness=1, tire_set_id=0,
                fuel_l=40., track_temp_c=25., **changes)


class PassEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.a = ControlAdvisor()
        self.a.agree = [0., 100.]
        self.t = 0.

    def tick(self, pct, lap=1, **changes):
        s = sample(self.t, pct, lap)
        s.update(changes)
        self.a.ingest(s)
        self.t += .1

    def braking(self, lap=1, start=.1, **changes):
        self.tick(start-.001, lap, **changes)
        for i in range(12):
            self.tick(start+i*.001, lap, brake=.5, steering_rad=-.2 if i%6<4 else .2, **changes)
        self.tick(start+.012, lap, **changes)

    def test_multiple_wobbles_in_one_phase_are_one_pass(self):
        self.braking()
        rows = self.a.view()['passes']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['brake_events'], 1)
        self.assertFalse(self.a.view()['ready'])

    def test_local_incident_keeps_other_clean_passes(self):
        self.braking(start=.1)
        self.tick(.2, brake=.5)
        self.tick(.201, brake=.5, incidents=1)
        self.tick(.202, incidents=1)
        self.braking(start=.3, incidents=1)
        rows = self.a.view()['passes']
        self.assertEqual(len(rows), 2)
        self.assertEqual([round(p['start_pct'], 1) for p in rows], [.1,.3])

    def test_later_lap_invalidation_retracts_stored_passes(self):
        self.braking()
        self.assertEqual(len(self.a.view()['passes']), 1)
        self.tick(.4, lmu_lap_invalidated=True)
        self.assertEqual(self.a.view()['passes'], [])

    def test_unknown_traffic_incidents_and_conditions_never_supply_evidence(self):
        for field in ('incidents', 'track_wetness', 'tire_compound', 'tire_set_id', 'track_surface', 'traffic_context'):
            with self.subTest(field=field):
                self.a.reset()
                self.braking(**{field:None})
                self.assertEqual(self.a.view()['passes'], [])

    def test_unknown_setting_is_not_an_observed_control_and_tyre_change_retires_evidence(self):
        for lap in range(1,4):self.braking(lap=lap,tc_setting=None)
        self.assertNotIn('tc',[a['control'] for a in self.a.view()['advice']])
        self.assertIsNone(self.a.view()['settings']['tc_setting'])
        self.tick(.4,lap=3,tc_setting=None,tire_set_id=3)
        self.assertEqual(self.a.view()['passes'],[])

    def test_abs_has_observed_and_total_braking_denominators(self):
        self.tick(.09)
        for i in range(12):
            self.tick(.1+i*.001, brake=.5, abs_active=True if i<4 else False if i<8 else None)
        self.tick(.12)
        row = self.a.view()['passes'][0]
        self.assertAlmostEqual(row['brake_s'], 1.2)
        self.assertAlmostEqual(row['abs_observed_s'], .8)
        self.assertAlmostEqual(row['abs_s'], .4)
        self.assertIsNone(self.a.view()['abs_duty_pct'])

    def test_intervals_are_charged_to_the_last_known_state(self):
        self.tick(.09)
        self.t=.02
        self.tick(.10,brake=.6,abs_active=True)
        self.tick(.11,brake=.6,abs_active=False)
        self.tick(.12,brake=.6,abs_active=False)
        self.tick(.13)
        row = self.a.view()['passes'][0]
        self.assertAlmostEqual(row['brake_s'],.3)
        self.assertAlmostEqual(row['abs_s'],.1)
        self.assertEqual(self.a.view()['abs_duty_pct'],33)

    def test_gap_within_braking_cannot_supply_a_duty_ratio(self):
        self.tick(.09)
        for i in range(12):
            if i==6:
                self.t+=.15
            self.tick(.1+i*.001,brake=.5,abs_active=True)
        self.tick(.12)
        self.assertFalse(self.a.view()['passes'])
        self.assertIsNone(self.a.view()['abs_duty_pct'])

    def test_setting_change_retires_previous_generation_and_questions_use_passes(self):
        self.braking()
        self.tick(.4, tc_setting=5)
        self.assertEqual(self.a.view()['passes'], [])
        self.assertNotIn('세 랩', control_answer(self.a.view(), 'TC'))

    def test_mapped_pass_is_not_recounted_after_reentry_on_same_lap(self):
        segment=dict(id='C1',entry_pct=.1,apex_pct=.15,exit_pct=.2)
        for _ in range(2):
            self.tick(.09)
            for i in range(12):self.tick(.1+i*.001,brake=.5,control_segment=segment)
            self.tick(.12)
        self.assertEqual(len(self.a.view()['passes']),1)

    def test_delayed_timestamped_impact_retracts_only_its_pass(self):
        self.braking(start=.1)
        impact=self.a.view()['passes'][0]['end_at']-.1
        self.braking(start=.3)
        self.tick(.4,lmu_last_impact_et=impact)
        rows=self.a.view()['passes']
        self.assertEqual(len(rows),1)
        self.assertAlmostEqual(rows[0]['start_pct'],.3)

    def test_three_distinct_passes_produce_honest_screen_observation_only(self):
        for lap in range(1,4):
            self.braking(lap=lap)
        view = self.a.view()
        self.assertTrue(view['ready'])
        self.assertEqual(len(view['passes']), 3)
        self.assertTrue(view['advice'])
        self.assertTrue(all(a.get('call') is None for a in view['advice']))
        self.assertTrue(all(a.get('screen_only') for a in view['advice']))
        self.assertNotIn('랩당', ' '.join(a['text'] for a in view['advice']))


class SharedReservationTests(unittest.TestCase):
    def test_screen_observations_have_their_own_repeat_limit(self):
        for control in ('abs', 'tc', 'brake_bias'):
            with self.subTest(control=control):
                ledger = ControlRecommendations()
                observation = dict(control=control, action='observe', screen_only=True, call=None)
                item = ledger.choose([observation], sample(), {}, 10)
                ledger.present(item, 10)
                self.assertTrue(ledger.occupied())
                self.assertIsNone(ledger.choose([observation], sample(), {}, 39.99))
                ledger.observe(sample(40), 40, set())
                self.assertFalse(ledger.occupied())
                self.assertTrue(ledger.available(control, 40))
                self.assertEqual(ledger.sent, {})
                ledger.cancel()
                self.assertIsNone(ledger.choose([observation], sample(), {}, 609.99))
                other = dict(observation, control='abs' if control != 'abs' else 'tc')
                self.assertIsNotNone(ledger.choose([other], sample(), {}, 609.99))
                ledger.present(ledger.choose([observation], sample(), {}, 610), 610)
                ledger.reset()
                self.assertIsNotNone(ledger.choose([observation], sample(), {}, 611))

    def test_observation_does_not_shorten_delivered_cooldown(self):
        ledger = ControlRecommendations()
        observation = dict(control='abs', action='observe', screen_only=True, call=None)
        ledger.present(ledger.choose([observation], sample(), {}, 10), 10)
        ledger.cancel()
        ledger.reserve_external('wet', 'abs')
        ledger.delivery('wet', 'started', 60)
        ledger.delivery('wet', 'completed', 61)
        ledger.cancel()
        self.assertFalse(ledger.available('abs', 659.99))
        self.assertIsNone(ledger.choose([observation], sample(), {}, 659.99))
        self.assertTrue(ledger.available('abs', 660))
        self.assertIsNotNone(ledger.choose([observation], sample(), {}, 660))

    def test_setup_fallback_keeps_the_shared_limit(self):
        ledger = ControlRecommendations()
        fallback = dict(control='front_arb', setup=True, call='setup', initial=1, current=1)
        ledger.present(fallback, 10)
        ledger.cancel()
        self.assertFalse(ledger.available('front_arb', 609.99))
        other = dict(fallback, control='rear_arb')
        self.assertIsNone(ledger.choose([other], sample(), {}, 609.99))
        self.assertIsNotNone(ledger.choose([other], sample(), {}, 610))

    def test_screen_pass_observation_can_be_chosen_without_clip(self):
        ledger=ControlRecommendations()
        item=dict(control='tc',action='observe',call=None,text='관측',screen_only=True)
        self.assertIsNotNone(ledger.choose([item],sample(),{},10))

    def test_special_delivery_and_card_share_cooldown_but_failed_enqueue_does_not(self):
        ledger=ControlRecommendations()
        ledger.reserve_external('wet', 'abs', corner=None)
        self.assertTrue(ledger.occupied())
        ledger.delivery('wet','failed',10)
        self.assertFalse(ledger.occupied())
        self.assertTrue(ledger.available('abs',11))
        ledger.reserve_external('spin','tc',corner='C1')
        ledger.delivery('spin','started',20)
        self.assertFalse(ledger.available('tc',21))
        ledger.delivery('spin','completed',22)
        self.assertFalse(ledger.occupied())
        ledger.reserve_external('spin','tc',corner='C1')
        ledger.delivery('spin','started',30)
        self.assertEqual(ledger.sent['tc'],20)

    def test_reconcile_reserves_all_special_paths_and_drops_invalid_pending(self):
        from types import SimpleNamespace
        keys=('control_bias_corner','control_tc_wheelspin','control_abs_wet_map')
        for key in keys:
            ledger=ControlRecommendations()
            e=dict(id=key,key=key,group='control_advice',expires_at=20)
            radio=SimpleNamespace(pending=[e],valid=lambda e,now:True)
            ledger.reconcile(radio,10)
            self.assertTrue(ledger.occupied())
            radio.valid=lambda e,now:False
            ledger.reconcile(radio,11)
            self.assertFalse(ledger.occupied())
            self.assertEqual(ledger.sent,{})

    def test_special_corner_reservation_does_not_block_its_own_card(self):
        from types import SimpleNamespace
        ledger=ControlRecommendations()
        event=dict(id='bias',key='control_bias_corner',group='control_advice',expires_at=20,
                   condition=('corner_bias',('corner/C1/4',52.,52.2,1)))
        radio=SimpleNamespace(pending=[event],valid=lambda e,now:True)
        ledger.reconcile(radio,10)
        self.assertFalse(ledger.occupied(owner='corner/C1/4'))
        self.assertTrue(ledger.occupied(owner='corner/C2/4'))
        self.assertTrue(ledger.occupied())


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        from live_corners import LiveCornerCoach
        self.definition=dict(id='C1',call='1번 코너',entry_pct=.2,apex_pct=.23,exit_pct=.26)
        self.coach=LiveCornerCoach(lambda _: [self.definition])
        self.identity=dict(game='iracing',car_id=1,track_id=2,track_config='A')
        self.t=0.
        self.previous_sample=None

    def passage(self, lap=1, **fields):
        # Feed a continuous lap, not a teleport between isolated corner snippets.
        if self.previous_sample is not None and lap==self.previous_sample['lap_number']+1:
            for old_lap,indices in ((lap-1,range(55,200)),(lap,range(0,38))):
                s={**self.previous_sample,'session_time':self.t,'distance_pct':indices.start/200,'lap_number':old_lap}
                for i in indices:
                    s={**s,'session_time':self.t,'distance_pct':i/200}
                    self.coach.ingest(s,self.identity,self.t,4000.)
                    self.t+=.1
        for i in range(17):
            s=sample(self.t,.19+i*.005,lap)
            s.update(comparison_traffic_context='CLEAR',brake=.4 if i<9 else 0.,throttle=0. if i<9 else .8)
            s.update(fields)
            self.coach.ingest(s,self.identity,self.t,4000.)
            self.t+=.1
            self.previous_sample=s
        return self.coach.last_pass

    def test_rear_only_can_compare_without_becoming_strict_learning(self):
        self.passage(1)
        self.coach._lap_finished(1,4000.)
        result=self.passage(2,traffic_context='TRAFFIC_PRESENT',comparison_traffic_context='REAR_ONLY')
        self.assertIsNotNone(result['delta_s'])
        self.assertEqual(result['cause'],'time')
        self.assertEqual(self.coach.last_observation['traffic_context'],'TRAFFIC_PRESENT')
        self.assertIsNone(self.coach.last_measurement)

    def test_unknown_fuel_tyre_or_layout_cannot_supply_comparison(self):
        for fields in (dict(fuel_l=None),dict(tire_set_id=None),dict(track_temp_c=None)):
            with self.subTest(fields=fields):
                self.coach.reset()
                self.passage(1,**fields)
                self.coach._lap_finished(1,4000.)
                self.assertIsNone(self.passage(2)['delta_s'])
        self.coach.reset()
        self.identity.pop('track_config')
        self.passage(1)
        self.coach._lap_finished(1,4000.)
        self.assertIsNone(self.passage(2)['delta_s'])

    def test_run_tyre_wetness_and_entry_mismatch_do_not_mix(self):
        for fields in (dict(run_id='other'),dict(tire_set_id=2),dict(track_wetness=2),
                       dict(fuel_l=44.),dict(track_temp_c=29.),dict(speed_mps=42.)):
            with self.subTest(fields=fields):
                self.coach.reset()
                self.passage(1)
                self.coach._lap_finished(1,4000.)
                self.assertIsNone(self.passage(2,**fields)['delta_s'])

    def test_gap_discards_comparison_reference_but_not_strict_contract(self):
        self.passage(1)
        self.coach._lap_finished(1,4000.)
        strict_revision=self.coach.revision
        speech_revision=self.coach.speech_revision
        self.t+=2.
        self.assertIsNone(self.passage(2)['delta_s'])
        self.assertTrue(self.coach.last_observation['clean'])
        self.assertEqual(self.coach.last_observation['traffic_context'],'SOLO')
        self.assertEqual(self.coach.revision,strict_revision)
        self.assertNotEqual(self.coach.speech_revision,speech_revision)

    def test_late_impact_retracts_a_completed_comparison_reference(self):
        self.passage(1)
        impact=self.coach.last_observation['exit_at']-.2
        self.coach._lap_finished(1,4000.)
        old=self.coach.comparison_retraction
        speech=self.coach.speech_revision
        s={**self.previous_sample,'session_time':self.t,'distance_pct':.275,'lmu_last_impact_et':impact}
        self.coach.ingest(s,self.identity,self.t,4000.)
        self.assertFalse(self.coach.references['C1'])
        self.assertNotEqual(old,self.coach.comparison_retraction)
        self.assertEqual(speech,self.coach.speech_revision)  # No focus owns this reference yet.

    def test_rear_comparison_never_enters_corner_control_rows(self):
        from corner_controls import CornerControls
        controls=CornerControls()
        for i in range(17):
            s=sample(i*.1,.19+i*.005,1)
            s.update(traffic_context='TRAFFIC_PRESENT',comparison_traffic_context='REAR_ONLY',
                     brake=.5 if i<8 else 0.,throttle=0. if i<8 else .8)
            self.coach.ingest(s,self.identity,i*.1,4000.)
            controls.ingest(self.coach,s,'TRAFFIC_PRESENT',True)
        self.assertFalse(controls.rows)
        self.assertEqual(self.coach.last_observation['traffic_context'],'TRAFFIC_PRESENT')

    def test_unknown_boundary_never_revives_earlier_reference(self):
        self.passage(1)
        self.coach._lap_finished(1,4000.)
        s={**self.previous_sample,'session_time':self.t,'distance_pct':.275,'track_temp_c':None}
        self.coach.ingest(s,self.identity,self.t,4000.)
        self.t+=.1
        self.assertIsNone(self.passage(2)['delta_s'])

    def test_comparison_classifier_reuses_coverage_and_preserves_shared_traffic(self):
        from spotter_context import comparison_traffic_context,traffic_context
        own=dict(idx=0,distance_pct=.5,lap_completed=1,last_lap_s=100.,track_surface=3,on_pit_road=False)
        rear=dict(idx=1,distance_pct=.49,lap_completed=1,track_surface=3,on_pit_road=False)
        race=dict(game='iracing',player_idx=0,sample_time=10.,cars=[own,rear])
        self.assertEqual(traffic_context(race,10.),'TRAFFIC_PRESENT')
        self.assertEqual(comparison_traffic_context(race,10.,1),'REAR_ONLY')
        self.assertEqual(comparison_traffic_context(race,12.01,1),'UNKNOWN')
        self.assertEqual(comparison_traffic_context(race,10.,0),'UNKNOWN')
        rear['distance_pct']=.51
        self.assertEqual(comparison_traffic_context(race,10.,1),'BLOCKED')


class ObservationPipelineTests(unittest.TestCase):
    def setUp(self):
        from live_telemetry import LiveTelemetry
        from types import SimpleNamespace
        self.t=10.
        self.live=LiveTelemetry(clock=lambda:self.t)
        self.addCleanup(self.live.driving_learning.close)
        self.identity=dict(game='iracing',car_id=1,track_id=2,track_config='A')
        self.live.corners.lookup=lambda _: [dict(id='C1',call='1번 코너',entry_pct=.3,apex_pct=.35,exit_pct=.4)]
        self.tick()
        self.advice=[dict(control='tc',action='observe',call=None,screen_only=True,text='적격 가속 통과 3회 관측.',
                          evidence_generation=1,evidence_ids=[('run',1,lap,'C1') for lap in (1,2,3)])]
        self.live.controls=SimpleNamespace(ingest=lambda s, *, identity, track_length_m:None,laps=[],countersteer=False,
                                          view=lambda:dict(ready=True,advice=self.advice))

    def tick(self,**changes):
        self.t+=1.1
        s=sample(self.t,.1,4)
        s.update(brake=0.,throttle=1.,steering_rad=0.,session_num=1,workload_in_s=30.,**changes)
        race=dict(player_idx=0,sample_time=self.t,session_type='Race',track_length_m=4000.,
                  cars=[dict(idx=0,lap_completed=3,distance_pct=.1,on_pit_road=False,track_surface=3,last_lap_s=100.)])
        self.live.ingest(self.identity,s,race)

    def test_named_track_allows_honest_observation_without_audio_then_retracts_it(self):
        self.tick()
        card=self.live.control_recommendations.active
        self.assertIsNotNone(card)
        self.assertTrue(card['screen_only'])
        self.assertIsNone(card['target'])
        self.assertFalse([e for e in self.live.radio.pending if e['group']=='control_advice'])
        self.advice.clear()
        self.tick()
        self.assertIsNone(self.live.control_recommendations.active)

    def test_wet_map_can_follow_a_retracted_abs_observation(self):
        from live_telemetry import LiveTelemetry
        from race_braking import ABS_KEY, WET_CHECK
        live = LiveTelemetry(clock=lambda: self.t)
        self.addCleanup(live.driving_learning.close)
        live.driving_audio_ready = lambda text: text == WET_CHECK
        from test_race_wheelspin import measured_clips
        measured_clips(live.radio)
        car = dict(game='iracing', car_path='bmwm4gt3', track_id='1')
        for i in range(651):
            self.t = t = i / 10
            pit = t >= 35
            brake = any(start <= t < start + 1 for start in (10, 20, 30))
            pct = min(t, 35) / 120
            s = sample(t, pct, 1)
            s.update(session_num=0, track_surface=1 if pit else 3, on_pit_road=pit,
                     tow_time_s=0., gear=0 if pit else 3, speed_mps=0. if pit else 45.,
                     track_wetness=5, tire_compound=1, setup_fixed=False, abs_setting=4 if pit else 7,
                     steering_rad=0., yaw_rate=0., brake=1. if pit else .5 if brake else 0.,
                     throttle=0. if brake or pit else .95, vert_accel_mps2=9.81)
            race = dict(session_type='Race', sample_time=t, track_length_m=5400, wet_compounds=[1],
                        car_rule_set='', car_rule_set_known=True, player_idx=0, cars=[dict(idx=0, track_surface=s['track_surface'],
                        on_pit_road=pit, lap_completed=0, distance_pct=pct, class_est_lap_s=120.)])
            live.ingest(car, s, race)
            self.assertFalse(live._corner_failure)
            card = live.control_recommendations.view()
            if t == 31:
                self.assertTrue(card['screen_only'])
                self.assertEqual(card['control'], 'abs')
            if pit:
                self.assertIsNone(card)
            events = [e for e in live.radio.pending if e['key'] == ABS_KEY and live.radio.valid(e, t)]
            if t < 65:
                self.assertFalse(events)
        self.assertEqual([e['speech_text'] for e in events], [WET_CHECK])
        self.assertTrue(live.control_recommendations.occupied())
        self.assertNotIn('abs', live.control_recommendations.sent)
        live.radio_delivery(events[0]['id'], 'started')
        self.assertEqual(live.control_recommendations.sent['abs'], 65)

    def test_pending_special_or_corner_card_owns_the_single_slot(self):
        from unittest.mock import patch
        ledger=self.live.control_recommendations
        radio = self.live.radio
        event = radio.emit('control_abs_wet_map', self.t, 'Synthetic prepared special control',
                           role='coach', ttl=30, cooldown=0, group='control_advice')
        self.assertIsNotNone(event)
        self.assertTrue(radio.valid(event, self.t))
        ledger.reconcile(radio, self.t)
        self.assertIn(event['id'], ledger.external)
        ledger.delivery('unknown-id', 'started', self.t)
        self.assertFalse(ledger.external[event['id']]['started'])
        ledger.delivery(event['id'], 'started', self.t)
        self.assertTrue(ledger.external[event['id']]['started'])
        self.tick()
        self.assertIsNone(ledger.active)
        # This fixture's 1.1 s tick is a RaceRadio data gap; its same-run reset may drop queued
        # control audio, but the started reservation is ledger-owned and still holds the slot.
        self.assertTrue(ledger.external[event['id']]['started'])
        ledger.delivery(event['id'], 'completed', self.t)
        self.assertNotIn(event['id'], ledger.external)
        self.live.corner_controls.card=dict(id='corner',control='tc')
        with patch.object(self.live.corner_controls,'update_card'),patch.object(self.live.corner_controls,'speak_bias'):
            self.tick()
            self.assertIsNone(ledger.active)

    def test_disabled_control_or_new_overlap_withdraws_screen_card(self):
        self.tick()
        self.assertIsNotNone(self.live.control_recommendations.active)
        self.tick(car_left_right=2)
        self.assertIsNone(self.live.control_recommendations.active)
        self.live.control_recommendations.reset()
        from unittest.mock import patch
        with patch.object(self.live.radio,'allows',return_value=False):
            self.tick()
            self.assertIsNone(self.live.control_recommendations.active)
        self.tick()
        self.assertIsNotNone(self.live.control_recommendations.active)


if __name__ == '__main__':
    unittest.main()
