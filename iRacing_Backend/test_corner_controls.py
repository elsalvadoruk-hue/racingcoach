"""Exercise the actual corner geometry, setting attribution, display and silent routing."""
import unittest
from unittest.mock import Mock

from corner_controls import CornerControls
from live_corners import LiveCornerCoach
from race_radio import RaceRadio


CORNERS = [dict(id='C7', call='9번 코너', entry_pct=.3, apex_pct=.34, exit_pct=.39),
           dict(id='C10', call='14번 코너', entry_pct=.7, apex_pct=.74, exit_pct=.79)]


class CornerControlTests(unittest.TestCase):
    def setUp(self):
        self.controls = CornerControls()
        self.corners = LiveCornerCoach(lambda identity: CORNERS)
        self.radio = RaceRadio()
        self.vehicle = dict(game='iracing',car_path='bmwm4gt3')
        self.radio.metadata.update(car_rule_set_known=True,car_rule_set='IMSA',wet_compounds=[1])
        self.s = dict(on_track=True, is_replay=False, on_pit_road=False, session_state=4, session_flags=0,
                      session_time=0., session_num=1, speed_mps=40., track_surface=3, incidents=0, car_left_right=1,
                      fuel_l=30., track_temp_c=24., tire_compound=0, track_wetness=1, brake_bias=51., abs_setting=3,
                      setup_fixed=False, gear=3, vert_accel_mps2=9.81,
                      tc_setting=3, brake=0., throttle=1., steering_rad=0., yaw_rate=0., abs_active=False,
                      workload_in_s=20.)

    def pass_corner(self, lap, corner=0, *, bias=51., seconds=4., context='SOLO', correction=False,
                    brake_correction=False, alter=None):
        d = CORNERS[corner]
        start, end = d['entry_pct'], d['exit_pct']
        for i in range(-1, 62):
            pct = start+(end-start)*i/60
            braking = pct <= d['apex_pct']
            self.s.update(lap_number=lap, session_time=self.s['session_time']+seconds/60, distance_pct=pct,
                          brake_bias=bias, brake=.6 if braking else 0., throttle=0. if braking else .9)
            if alter:
                alter(self.s, i)
            self.corners.ingest(dict(self.s, traffic_context=context), {}, self.s['session_time'], 4000)
            self.controls.ingest(self.corners, self.s, context, brake_correction if braking else correction,length=4000)

    def approach(self, lap, corner=0, *, session='Race', ledger=None, step=.3, **fields):
        self.s.update(dict(lap_number=lap, distance_pct=CORNERS[corner]['entry_pct']-.11,
                           brake=0., throttle=1., steering_rad=0., speed_mps=40.), **fields)
        self.s['session_time'] += step
        self.controls.update_card(self.corners, self.s, self.s['session_time'], 4000, session, 'SOLO', self.radio, False, ledger, self.vehicle)
        return self.controls.view()

    def test_screen_only_corner_trial_respects_observation_limit(self):
        from control_recommendations import ControlRecommendations
        for lap in range(1, 4):
            self.pass_corner(lap, correction=True)
        ledger = ControlRecommendations()
        item = dict(control='tc', action='observe', screen_only=True, call=None)
        ledger.present(ledger.choose([item], self.s, {}, 15.), 15.)
        ledger.observe(self.s, 45., set())
        self.assertFalse(ledger.occupied())
        self.assertTrue(ledger.available('tc', 45.))
        self.s['session_time'] = 614.4
        self.assertIsNone(self.approach(4, session='Practice', ledger=ledger))
        self.assertEqual(ledger.sent, {})
        self.s['session_time'] = 614.7
        card = self.approach(4, session='Practice', ledger=ledger)
        self.assertEqual((card['action'], card['delivery']), ('observe', 'screen'))
        self.assertEqual(ledger.observation_shown_at, {'tc': 615.})
        self.assertEqual(ledger.sent, {})
        self.assertTrue(ledger.available('tc', 615.))
        self.assertFalse(ledger.available('tc', 615., screen_only=True))
        self.assertFalse(self.radio.pending)

    def test_faster_bias_alone_never_bypasses_physical_comparison(self):
        for lap in range(1,9):
            bias = 51. if lap%2 else 50.75
            self.pass_corner(lap, 0, bias=bias, seconds=4. if lap%2 else 3.65)
            self.pass_corner(lap, 1, bias=bias, seconds=3.65 if lap%2 else 4.)
        self.assertIsNone(self.approach(9, brake_bias=50.75))
        self.assertIsNone(self.approach(9, brake_bias=51.))
        self.assertIsNone(self.approach(9, 1, brake_bias=50.75))
        self.assertFalse(self.radio.pending)

    def test_two_corners_prefer_opposite_values_and_the_return_is_observed(self):
        for lap in range(1,9):
            self.s['tc_setting']=4 if lap%2 else 3
            for corner in (0,1):
                improved = lap%2==corner
                self.pass_corner(lap,corner,seconds=3.65 if improved else 4.,
                    alter=lambda s,i:s.update(speed_mps=41. if improved and i>50 else 40.))
        card=self.approach(9,tc_setting=4)
        self.assertEqual((card['target'],card['level']),(3,'C'))
        self.assertIsNone(self.approach(9,tc_setting=3,step=.05))
        self.assertNotIn('tc',self.controls.changed_from)
        self.approach(9,tc_setting=3,step=.05)
        card=self.approach(9,1,tc_setting=3)
        self.assertIn('이전 TC 맵으로 복귀',card['text'])

    def test_clean_same_corner_three_lap_trial_only_practice(self):
        self.vehicle['car_path']='mclaren720sgt3'
        for lap in range(1,4):
            self.pass_corner(lap, correction=True,alter=lambda s,i:s.update(
                LF_wheel_speed=40.,RF_wheel_speed=40.,LR_wheel_speed=44.,RR_wheel_speed=44.))
        self.assertIsNone(self.approach(4))
        card = self.approach(4, session='Practice')
        self.assertIn('9번 코너 탈출',card['text'])
        self.assertEqual((card['target'],card['level']),(4,'B'))
        self.assertEqual(card['action'],'tc')
        self.assertIsNone(self.approach(4, session='Practice', brake=.3))
        self.assertIsNone(self.approach(5, session='Practice', tc_setting=4))
        self.assertFalse(self.radio.pending)

    def test_setting_at_braking_not_knob_position_and_no_mid_phase_change(self):
        self.pass_corner(1, alter=lambda s,i:s.update(brake_bias=50.75 if i>=35 else 51.))
        self.assertEqual(self.controls.rows['C7'][0]['controls']['brake_bias'],51.)
        self.pass_corner(2, alter=lambda s,i:s.update(brake_bias=50.75 if i>=12 else 51.))
        self.assertEqual(len(self.controls.rows['C7']),1)
        self.pass_corner(3, context='TRAFFIC_PRESENT')
        self.pass_corner(4, alter=lambda s,i:s.update(track_surface=0 if i==12 else 3))
        self.assertEqual(len(self.controls.rows['C7']),1)

    def test_later_lap_verdict_retracts_only_that_laps_strict_control_rows(self):
        self.pass_corner(1,correction=True)
        self.pass_corner(2,correction=True)
        self.assertEqual([r['lap'] for r in self.controls.rows['C7']],[1,2])
        self.s.update(lmu_lap_invalidated=True,session_time=self.s['session_time']+.1)
        self.controls.ingest(self.corners,self.s,'SOLO',False)
        self.assertEqual([r['lap'] for r in self.controls.rows['C7']],[1])

    def test_abs_trial_requires_sustained_axle_slip_without_abs(self):
        for lap in range(1,4):
            self.pass_corner(lap,alter=lambda s,i:s.update(LF_wheel_speed=31., RF_wheel_speed=30.,
                LR_wheel_speed=30., RR_wheel_speed=31., abs_active=False))
        card=self.approach(4,session='Practice')
        self.assertEqual(card['action'],'abs')
        self.assertIn('ABS 강화',card['text'])
        self.assertIn('3→4',card['text'])
        self.assertIn('악화 시 3 복귀',card['text'])

    def _first_trial(self, control, *, lengthen=False, durations=None, **changes):
        from test_race_wheelspin import measured_clips
        if control=='tc':
            self.vehicle['car_path']='mclaren720sgt3'
        for lap in (1,2):
            def slip(s,i):
                s.update(LF_wheel_speed=31. if control=='abs' else 40.,
                         RF_wheel_speed=31. if control=='abs' else 40.,
                         LR_wheel_speed=45. if control=='tc' else 31.,
                         RR_wheel_speed=45. if control=='tc' else 31.,abs_active=False)
            self.pass_corner(lap,brake_correction=control=='brake_bias',alter=slip)
        self.radio.run_id='trial'
        self.radio.metadata.update(session_type='Practice',track_length_m=4000.)
        self.radio.control_trials.observe('trial',self.vehicle,'Practice',self.s['session_time'])
        measured_clips(self.radio, 8. if lengthen else 1.2)
        if durations:
            self.radio.brief_audio_state = lambda role,parts: dict(pending=False, timing=dict(
                version=1,basis='selected_audio_bytes',selection_generation='test-selection',
                duration_s=sum(durations),part_seconds=list(durations),part_sha256=['0'*64]*len(parts)))
        card = self.approach(3,session='Practice',distance_pct=.16,**changes)
        self.radio.latest=self.s
        self.radio.last_sample=self.s['session_time']
        self.radio.corner_bias_valid=lambda token,now:self.controls.bias_valid(token,self.s,self.radio,now)
        return card

    def test_practice_trial_uses_only_one_measured_prepared_call_at_the_target(self):
        for k, label in [('tc','control_tc_more'),('abs','control_abs_more'),('brake_bias','control_bias_forward')]:
            with self.subTest(k=k):
                self.setUp()
                card=self._first_trial(k)
                self.assertEqual((card['control'],card['level']),(k,'B'))
                self.assertIn('시험',card['text'])
                self.assertIn('악화 시',card['text'])
                self.assertIn('복귀',card['text'])
                self.assertIn(f"{card['initial']:g}→{card['target']:g}",card['text'])
                now=self.s['session_time']
                for _ in range(2):
                    self.controls.speak_bias(self.s,self.radio,now,lambda part:True,False)
                event,=self.radio.pending
                self.assertEqual(event['key'],label)
                self.assertTrue(event['prepared_only'])
                self.assertEqual(event['control_level'],'B')
                self.assertEqual(event['speech_parts'][0],'다음 9번 코너.')
                if k=='tc':
                    self.assertIn('이번 랩',event['speech_parts'][1])
                    self.assertIn('TC 4번',event['speech_parts'][1])
                self.assertTrue(self.radio.valid(event,now))
                self.s['abs_setting']=5
                self.assertFalse(self.radio.valid(event,now))

    def test_long_bias_recording_can_start_before_the_short_caption_deadline(self):
        # A 1.37 + 5.976 s recording needs 11.896 s on selection. With a
        # 16.8 s approach there is room for a single confirmed expiry retry.
        card = self._first_trial('brake_bias', durations=(1.37,5.976),speed_mps=30.)
        self.assertIsNotNone(card)
        s, radio = self.s, self.radio
        start = s['session_time']
        self.controls.speak_bias(s,radio,start,lambda _:True,False)
        first, = radio.pending
        self.assertAlmostEqual(first['speech_required_s'],11.396)
        for i in range(1,44):
            now = start + i/10
            s.update(session_time=now,distance_pct=.16+i*.1*30/4000,workload_in_s=17-i/10)
            radio.last_sample=now
            self.controls.update_card(self.corners,s,now,4000,'Practice','SOLO',radio,False,vehicle=self.vehicle)
            if i==31:
                self.controls.card['attempt'].feedback(first['id'],'expired',now)
            self.controls.speak_bias(s,radio,now,lambda _:True,False)
        self.assertEqual(radio.pending[-1]['control_attempt'],2)
        self.assertTrue(radio.valid(radio.pending[-1],now))
        s['control_workload_in_s']=11.3
        self.assertFalse(radio.valid(radio.pending[-1],now))

    def test_early_bias_requires_a_real_matching_duration_and_room(self):
        for durations in (None,(1.,1.),(1.,14.)):
            self.setUp()
            self.assertIsNone(self._first_trial('brake_bias',durations=durations,speed_mps=30.))

    def test_presentation_requires_workload_and_voice_requires_duration_and_parts(self):
        self.assertIsNone(self._first_trial('tc',workload_in_s=None))
        for lengthen in (False,True):
            self.setUp()
            self.assertIsNotNone(self._first_trial('abs',lengthen=lengthen))
            self.controls.speak_bias(self.s,self.radio,self.s['session_time'],lambda part:lengthen,False)
            self.assertFalse(self.radio.pending)

    def test_different_corners_can_offer_forward_and_rearward_trials(self):
        for lap in range(1,4):
            self.pass_corner(lap,0,brake_correction=True,alter=lambda s,i:s.update(
                LF_wheel_speed=40., RF_wheel_speed=40., LR_wheel_speed=32., RR_wheel_speed=32.))
            self.pass_corner(lap,1,alter=lambda s,i:s.update(
                LF_wheel_speed=32., RF_wheel_speed=33., LR_wheel_speed=40., RR_wheel_speed=40.))
        self.assertEqual(self.approach(4,0,session='Practice')['action'],'forward')
        self.assertEqual(self.approach(4,1,session='Practice')['action'],'rearward')

    def test_observed_tc_and_abs_map_targets_work_in_both_numeric_directions(self):
        for control in ('tc','abs'):
            with self.subTest(control=control):
                self.setUp()
                field=control+'_setting'
                for lap in range(1,9):
                    self.s[field]=3 if lap%2 else 4
                    self.pass_corner(lap,0,seconds=3.65 if lap%2 else 4.,
                        alter=lambda s,i:s.update(speed_mps=41. if lap%2 and i>50 else 40.))
                    self.pass_corner(lap,1,seconds=4. if lap%2 else 3.65,
                        alter=lambda s,i:s.update(speed_mps=41. if lap%2==0 and i>50 else 40.))
                    if control == 'abs':
                        for key in ('C7','C10'):
                            self.controls.rows[key][-1]['profile']=self.profile()
                self.assertEqual(self.approach(9,0,**{field:4})['target'],3)
                self.assertEqual(self.approach(9,1,**{field:3})['target'],4)

    def test_faster_corner_cannot_excuse_longer_braking_or_no_abs_exposure(self):
        for problem in ('longer', 'inactive', 'missing', 'different_onset'):
            with self.subTest(problem=problem):
                self.setUp()
                for lap in range(1,9):
                    fast=lap%2==0
                    self.s['abs_setting']=4 if fast else 3
                    self.pass_corner(lap,seconds=3.65 if fast else 4.,
                        alter=lambda s,i:s.update(speed_mps=41. if fast and i>50 else 40.))
                    if not fast or problem!='missing':
                        self.controls.rows['C7'][-1]['profile']=self.profile(
                            duration=3.4 if fast and problem=='longer' else 3.,
                            active=problem!='inactive', start=525 if fast and problem=='different_onset' else 500)
                self.assertIsNone(self.approach(9,abs_setting=3))

    @staticmethod
    def profile(duration=3., active=True, start=500):
        from test_abs_efficiency import Feed
        feed=Feed()
        feed.passage(1,duration=duration,active_fraction=.5 if active else 0.,start_x=start)
        return feed.advisor.brake_profile(1, 'C1')

    def test_preferred_setting_cannot_get_credit_for_missing_wheel_signals(self):
        for control in ('tc','abs'):
            with self.subTest(control=control):
                self.setUp()
                for lap in range(1,9):
                    good=lap%2==0
                    self.s[control+'_setting']=4 if good else 3
                    def missing(s,i):
                        v=41. if good and i>50 else 40.
                        s.update(speed_mps=v,LF_wheel_speed=None if good else v, RF_wheel_speed=v,
                                 LR_wheel_speed=v,RR_wheel_speed=v)
                    self.pass_corner(lap,seconds=3.65 if good else 4.,alter=missing)
                self.assertIsNone(self.approach(9,**{control+'_setting':3}))

    def test_different_gear_or_pedal_cannot_prove_a_map_gain(self):
        for control in ('tc','abs'):
            for changed in ('gear','pedal'):
                with self.subTest(control=control,changed=changed):
                    self.setUp()
                    for lap in range(1,9):
                        good = lap%2==0
                        self.s[control+'_setting']=4 if good else 3
                        def different_input(s,i):
                            s.update(gear=4 if good and changed=='gear' else 3,
                                     speed_mps=41. if good and i>50 else 40.)
                            if good and changed=='pedal':
                                if control=='abs' and s['brake']:
                                    s['brake']=.88
                                if control=='tc' and s['throttle']:
                                    s['throttle']=.62
                        self.pass_corner(lap,seconds=3.65 if good else 4.,alter=different_input)
                    self.assertIsNone(self.approach(9,**{control+'_setting':3}))

    def test_authority_change_closes_existing_trial_as_unknown(self):
        self._first_trial('abs')
        self.controls.bind_authority(self.vehicle,dict(self.radio.metadata,car_rule_set='NOABS'),self.s,1,
                                     self.radio.control_trials)
        self.assertIsNone(self.controls.followup.current)
        self.assertIsNone(self.controls.view())
        self.assertEqual(self.radio.control_trials.pending()[0][-1]['levels']['abs']['B']['inconclusive'],1)

    def test_two_changed_controls_or_slower_exit_do_not_qualify_a_race_target(self):
        for confound in (True,False):
            with self.subTest(confound=confound):
                self.setUp()
                for lap in range(1,9):
                    low=lap%2==0
                    self.s['tc_setting']=4 if low and confound else 3
                    def update(s,i):
                        s['speed_mps']=35. if low and not confound and i>40 else 40.
                    self.pass_corner(lap,bias=50.75 if low else 51.,seconds=3.65 if low else 4.,alter=update)
                self.assertIsNone(self.approach(9,brake_bias=51.,tc_setting=3))

    def test_abs_acting_and_fixed_map_prevent_practice_increase(self):
        for lap in range(1,4):
            self.pass_corner(lap,correction=True,alter=lambda s,i:s.update(LF_wheel_speed=40.,RF_wheel_speed=40.,
                LR_wheel_speed=30., RR_wheel_speed=31., abs_active=i<15))
        self.assertNotIn('abs',self.controls.rows['C7'][-1]['signals'])
        self.assertIsNone(self.approach(4,session='Practice',setup_fixed=True))

    def test_unavailable_setting_sentinels_do_not_authorize_a_trial(self):
        for lap in range(1,4):
            self.pass_corner(lap,bias=0.,correction=True,brake_correction=True,
                             alter=lambda s,i:s.update(tc_setting=-1))
        self.assertIsNone(self.approach(4,session='Practice'))

    def test_captions_follow_driver_control_preferences_and_stop_if_disabled(self):
        for lap in range(1,4):
            self.pass_corner(lap,correction=True)
        self.radio.allows=lambda k:False
        self.assertIsNone(self.approach(4,session='Practice'))
        self.radio.allows=lambda k:True
        self.assertIsNotNone(self.approach(4,session='Practice'))
        self.radio.allows=lambda k:False
        self.assertIsNone(self.approach(4,session='Practice'))

    def test_named_track_alone_does_not_cancel_still_valid_general_candidate(self):
        from live_telemetry import LiveTelemetry
        live=LiveTelemetry(clock=lambda:self.s['session_time'])
        identity=dict(game='lmu',car_id='1',track_id='1')
        self.s.update(lap_number=4,distance_pct=.15)
        live.ingest(identity,self.s.copy())
        live.controls=Mock(laps=[{'lap':i} for i in (1,2,3)])
        live.controls.view.return_value=dict(ready=True,advice=[dict(control='tc',action='more',call='control_tc_more')])
        self.s['session_time']+=.1
        live.ingest(identity,self.s.copy())
        queued=next(e for e in live.radio.pending if e['key']=='control_tc_more')
        self.assertTrue(live.radio.valid(queued,self.s['session_time']))
        live.corners.lookup=lambda _:CORNERS
        live.corners.checked_at=-100.
        self.s['session_time']+=.1
        live.ingest(identity,self.s.copy())
        self.assertTrue(live.radio.valid(queued,self.s['session_time']))
        # Retraction is about evidence, not the mere presence of a corner name.
        live.controls.view.return_value=dict(ready=False,advice=[])
        self.s['session_time']+=1.1
        live.ingest(identity,self.s.copy())
        self.assertFalse(live.radio.valid(queued,self.s['session_time']))

    def test_mismatched_conditions_and_crowded_or_late_approach_stay_quiet(self):
        for lap in range(1,4):
            self.pass_corner(lap, correction=True)
        for fields in [dict(fuel_l=5.), dict(car_left_right=2), dict(distance_pct=.296),
                       dict(session_flags=8), dict(steering_rad=.4), dict(on_pit_road=True)]:
            with self.subTest(fields=fields):
                before = self.s.copy()
                self.assertIsNone(self.approach(4,session='Practice',**fields))
                self.s.update(before)
        self.corners.revision += 1
        self.controls.ingest(self.corners,self.s,'SOLO',False)
        self.assertFalse(self.controls.rows)

    def test_live_pipeline_and_native_footer_receive_only_the_draft(self):
        from live_telemetry import LiveTelemetry
        import sys
        from pathlib import Path
        from unittest.mock import patch
        # Backend-only discovery does not normally import the native HUD scripts.
        with patch.object(sys,'path',[str(Path(__file__).resolve().parents[1]/'scripts'),*sys.path]):
            from overlay_rendering import OverlayRendering
        live = LiveTelemetry(clock=lambda: self.s['session_time'])
        identity={'game':'lmu','car_id':'1','track_id':'2'}
        live.corners.lookup=lambda identity:CORNERS
        def tick():
            s=self.s
            live.ingest(identity,s.copy(),dict(player_idx=0,sample_time=s['session_time'],session_type='Practice',
                        track_length_m=4000,cars=[dict(idx=0,lap_completed=s['lap_number'],distance_pct=s['distance_pct'],
                        on_pit_road=False,track_surface=3,class_est_lap_s=100.)]))
        self.s.update(lap_number=4,distance_pct=.19,session_time=100.)
        tick()
        for lap in range(1,4):
            self.pass_corner(lap,correction=True)
        live.corner_controls.rows = self.controls.rows
        self.s.update(lap_number=4,distance_pct=.19,brake=0.,throttle=1.,session_time=120.)
        tick()
        live.corner_controls.rows = self.controls.rows
        self.s['session_time']+=.1
        tick()
        item=live.overlay_state()['control_recommendation']
        self.assertEqual(item['delivery'],'screen')
        self.assertFalse([e for e in live.radio.pending if e['group']=='control_advice'])
        hud=Mock(live_labels={}, scale_x=1., display_mode='live')
        hud.font.return_value.measure.return_value=220
        hud.x.side_effect=lambda v:v
        hud.fit_text.side_effect=lambda v,*args:v
        OverlayRendering.draw_control_recommendation(hud,item)
        self.assertEqual(hud.text.call_args.args[2],item['text'])

    def test_live_sampler_collects_its_own_evidence_in_both_games(self):
        from live_telemetry import LiveTelemetry
        for game in ('iracing','lmu'):
            with self.subTest(game=game):
                sample=self.s.copy()
                live=LiveTelemetry(clock=lambda:sample['session_time'])
                # Isolate strict corner learning from the new general observation
                # card's shared occupancy/cooldown; the estimator itself stays real.
                original_view=live.controls.view
                live.controls.view=lambda:dict(original_view(),advice=[])
                live.corners.lookup=lambda identity:CORNERS
                identity=dict(game=game,car_id='1',track_id='2')
                seen=set()
                for i in range(5*600):
                    pct=(i%600)/600
                    braking=.3<=pct<=.34
                    power=.34<pct<=.39
                    sample.update(lap_number=i//600+1,distance_pct=pct,session_time=i*.1,
                                  brake=.7 if braking else 0.,throttle=0. if braking else .9,
                                  steering_rad=-.2 if power else .1,yaw_rate=.3)
                    race=dict(player_idx=0,sample_time=sample['session_time'],session_type='Practice',track_length_m=3000,
                              cars=[dict(idx=0,lap_completed=i//600,distance_pct=pct,on_pit_road=False,
                                         track_surface=3,class_est_lap_s=60.)]) if i%10==0 else None
                    live.ingest(identity,sample.copy(),race)
                    if live.corner_controls.card:
                        seen.add(live.corner_controls.card['text'])
                live.driving_learning.close()
                self.assertEqual(seen,{'9번 코너 탈출 때 반대 조향이 반복됐습니다.'})
                self.assertFalse([e for e in live.radio.history if e.get('group')=='control_advice'])
