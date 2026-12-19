"""Offline ABS observations: synthetic coordinates/time, no SDK, DB or audio."""
import copy
import json
import unittest

from live_controls import ControlAdvisor, control_answer


IDENTITY = dict(game='iracing', car_path='lamborghinitemerariogt3', car_id=220,
                car_version='2026.12.07.03', track_id='monza', track_config='GP',
                session_id=1, subsession_id=2)
CORNER = dict(id='C1', entry_pct=.1, apex_pct=.125, exit_pct=.16)


class Feed:
    def __init__(self, advisor=None, identity=None, context=True):
        self.advisor = advisor or ControlAdvisor()
        self.identity = dict(IDENTITY if identity is None else identity)
        self.context = context
        self.samples = []

    def emit(self, lap, at, distance, speed, brake, active, *, mutate=None, index=-1, **changes):
        s = dict(session_time=at, session_num=0, distance_pct=distance/5000., lap_number=lap,
                 speed_mps=speed, brake=brake, throttle=0., abs_active=active,
                 on_track=True, is_replay=False, on_pit_road=False, track_surface=3,
                 session_state=4, session_flags=0, incidents=0, car_left_right=1,
                 traffic_context='SOLO', run_id='offline-run', tire_compound=0,
                 track_wetness=1, tire_set_id=0, brake_bias=58.1, abs_setting=4,
                 tc_setting=4, setup_fingerprint='known-setup', control_geometry=1,
                 control_segment=CORNER if CORNER['entry_pct'] <= distance/5000. < CORNER['exit_pct'] else None,
                 fuel_l=40., track_temp_c=25., steering_rad=None, yaw_rate=None,
                 input_fresh=True, input_retransmitted=False, input_stale=False)
        if self.identity['game']=='lmu':
            s.update(incidents=None, lmu_count_lap_flag=2, lmu_lap_invalidated=False,
                     lmu_telemetry_sample_time=at, lmu_scoring_sample_time=at-.05, lmu_scoring_held=False,
                     lmu_parts_detached=False, lmu_overheating=False)
        s.update(changes)
        if mutate:
            s.update(mutate(index, s) or {})
        self.samples.append(s)
        kwargs = dict(identity=self.identity, track_length_m=5000.) if self.context else {}
        self.advisor.ingest(s, **kwargs)

    def passage(self, lap, duration=3., dt=.05, start_speed=60., drop=30., active_fraction=.5,
                mutate=None, start_x=500., **changes):
        at = lap*100.
        # The first in-corner frame observes a transition from released brake.
        approach_at = at-(start_x-500.)/start_speed
        self.emit(lap, approach_at-dt, 500.-start_speed*dt, start_speed, 0., False, **changes)
        approach_x = 500.
        while approach_x < start_x:
            self.emit(lap, approach_at, approach_x, start_speed, 0., False, **changes)
            step_x = min(start_speed*dt, start_x-approach_x)
            approach_x += step_x
            approach_at += step_x/start_speed
        distance, old_speed = start_x, start_speed
        count = round(duration/dt)
        for i in range(count+1):
            t = i*dt
            speed = start_speed-drop*t/duration
            if i:
                distance += (old_speed+speed)*.5*dt
            self.emit(lap, at+t, distance, speed, .6, i < count*active_fraction,
                      mutate=mutate, index=i, **changes)
            old_speed = speed
        # Observe the release, then the rest of the mapped corner and its exit.
        while distance < 800.:
            at = self.samples[-1]['session_time']+dt
            distance += old_speed*dt
            self.emit(lap, at, distance, old_speed, 0., False, **changes)

    def four(self, durations=(3., 3., 3.3, 3.3), **changes):
        for lap, duration in enumerate(durations, 1):
            self.passage(lap, duration=duration, **changes)
        return self.advisor.view()


class AbsEfficiencyTests(unittest.TestCase):
    def test_live_corner_keeps_only_complete_same_set_profiles_across_abs_changes(self):
        from control_evidence import common_braking
        from live_telemetry import LiveTelemetry

        feed = Feed()
        now = [0.]
        live = LiveTelemetry(clock=lambda: now[0])
        self.addCleanup(live.driving_learning.close)
        live.run_id = live.radio.run_id = 'offline-run'
        live.game = live.radio.source_game = 'iracing'
        live.corners.lookup = lambda _: [dict(CORNER, call='1번 코너')]
        live._coach_driving = lambda *_: False
        live.controls.agree[1] = 25.  # steering sign learned before the approach
        live._corner_failure = False

        def drive(lap, duration, held=False):
            feed.samples.clear()
            feed.passage(lap, duration=duration, abs_setting=lap+2, steering_rad=0., yaw_rate=0.,
                         gear=4, setup_fixed=False, vert_accel_mps2=9.81)
            for sample in feed.samples:
                now[0] = sample['session_time']
                for wheel in ('LF','RF','LR','RR'):
                    sample[wheel+'_wheel_speed'] = sample['speed_mps']
                if held and .12 < sample['distance_pct'] < .122:
                    sample['input_held'] = True
                player = dict(idx=0, lap_completed=lap-1, distance_pct=sample['distance_pct'],
                              on_pit_road=False, track_surface=3, class_est_lap_s=100.)
                live.radio.metadata = dict(player_idx=0, sample_time=now[0], session_type='Practice',
                    track_length_m=5000., cars=[player], car_rule_set_known=True, car_rule_set='IMSA',
                    wet_compounds=[1])
                sample['tire_set_id'] = live.tyres.fitted_lap
                live.radio.latest, live.radio.last_sample = sample, now[0]
                live._coach_corners(IDENTITY, sample, now[0])
                self.assertFalse(live._corner_failure)
            return list(live.corner_controls.rows['C1'])

        # An unknown set cannot be filled in from the first lap seen at connection.
        self.assertIsNone(drive(2, 3.)[0]['profile'])
        live.tyres.fitted_lap = 3
        self.assertEqual(len(drive(3, 3.)), 1)
        before, after = drive(4, 3.3)
        self.assertEqual([row['controls']['abs'] for row in (before, after)], [5, 6])
        first, last = common_braking(before, after)
        self.assertGreater(last[0]-first[0], 10.)
        self.assertAlmostEqual(last[1]-first[1], .15)
        self.assertEqual([row['lap'] for row in drive(5, 3., held=True)], [3, 4])
        live.tyres.fitted_lap = 6
        self.assertEqual([row['lap'] for row in drive(6, 3.)], [6])

    def test_map_evaluation_retains_a_common_speed_interval_across_a_change(self):
        from control_evidence import common_braking
        feed = Feed()
        feed.passage(1)
        before = feed.advisor.brake_profile(1, 'C1')
        self.assertIsNone(feed.advisor.brake_profile(1, 'C2'))
        feed.passage(2, duration=3.3, abs_setting=5)
        after = feed.advisor.brake_profile(2, 'C1')
        self.assertIsNone(feed.advisor.brake_profile(1, 'C1'))
        first, last = common_braking({'profile':before}, {'profile':after})
        self.assertAlmostEqual(last[0]/first[0], 1.1, delta=.002)
        self.assertGreater(last[0]-first[0], 10.)
        self.assertAlmostEqual(first[1], 1.5)
        self.assertAlmostEqual(last[1], 1.65)
        feed.passage(3, mutate=lambda i,s: {'input_held':True} if i==17 else {})
        self.assertIsNone(feed.advisor.brake_profile(3, 'C1'))

    def test_observed_distance_and_duty_use_the_same_interpolated_speed_interval(self):
        feed = Feed()
        view = feed.four()
        result = view['abs_efficiency']
        self.assertTrue(result['available'], result)
        comparison = result['corners'][0]
        self.assertEqual(comparison['laps'], [1, 2, 3, 4])
        self.assertEqual(comparison['comparison'], 'longer')
        self.assertAlmostEqual(comparison['start_speed_mps'], 60.)
        self.assertAlmostEqual(comparison['target_speed_mps'], 32.5)
        # Constant 10m/s^2 synthetic braking: integral(v dt)=(60^2-32.5^2)/20.
        self.assertAlmostEqual(comparison['baseline_distance_m'], 127.1875, places=5)
        self.assertAlmostEqual(comparison['recent_distance_m'], 139.90625, delta=.01)
        first = comparison['passes'][0]
        self.assertAlmostEqual(first['brake_s'], 2.75)
        self.assertEqual(first['brake_s'], first['abs_observed_s'])
        self.assertAlmostEqual(first['abs_s'], 1.5)
        self.assertAlmostEqual(first['abs_duty_pct'], 100*1.5/2.75)
        self.assertGreater(comparison['difference_m'], 12.)
        json.dumps(view, allow_nan=False)

    def test_screen_text_is_factual_and_question_voice_is_unchanged(self):
        feed, legacy = Feed(), Feed(context=False)
        view, original = feed.four(), legacy.four()
        advice = next(a for a in view['advice'] if a['control'] == 'abs')
        self.assertTrue(advice['screen_only'])
        self.assertIsNone(advice['call'])
        self.assertEqual(advice['action'], 'observe')
        self.assertIn('공통 제동 구간', advice['text'])
        self.assertIn('이전 2회 중앙값', advice['text'])
        self.assertIn('설정 변경 효과는 확인하지 않았습니다', advice['text'])
        self.assertEqual(control_answer(view, 'ABS'), control_answer(original, 'ABS'))
        self.assertEqual(control_answer(view, '설정'), control_answer(original, '설정'))
        for forbidden in ('낮춰', '높여', '추천', '손실', '효율이'):
            self.assertNotIn(forbidden, advice['text'])

    def test_no_wheel_speeds_or_steering_angle_are_needed(self):
        feed = Feed()
        self.assertTrue(feed.four()['abs_efficiency']['available'])
        self.assertTrue(all('lf_speed_mps' not in s for s in feed.samples))

    def test_lmu_and_legacy_calls_keep_existing_observations(self):
        for feed in (Feed(identity={**IDENTITY, 'game':'lmu'}), Feed(context=False)):
            with self.subTest(identity=feed.identity, context=feed.context):
                view = feed.four()
                self.assertTrue(view['ready'])
                self.assertEqual(len(view['passes']), 4)
                self.assertFalse(view['abs_efficiency']['available'])
                self.assertTrue(view['advice'])
                self.assertNotIn('공통 제동 구간', control_answer(view, 'ABS'))

    def test_less_than_four_distinct_consecutive_passes_cannot_compare(self):
        feed = Feed()
        for lap in (1, 2, 3):
            feed.passage(lap)
        self.assertFalse(feed.advisor.view()['abs_efficiency']['available'])
        feed.passage(5)
        result = feed.advisor.view()['abs_efficiency']
        self.assertFalse(result['available'])
        self.assertIn('COMPARISON_CONDITIONS_DIFFER', result['reason_codes'])

    def test_zero_abs_is_known_and_duty_is_zero(self):
        result = Feed().four(active_fraction=0.)['abs_efficiency']
        self.assertTrue(result['available'])
        self.assertEqual(result['corners'][0]['recent_abs_duty_pct'], 0.)

    def test_monza_fuel_spread_retains_only_a_descriptive_latest_pass(self):
        feed = Feed()
        for lap, fuel in enumerate((49.74, 45.92, 42.14, 38.32), 1):
            feed.passage(lap, fuel_l=fuel)
        view = feed.advisor.view()
        result = view['abs_efficiency']
        self.assertFalse(result['available'])
        self.assertIn('COMPARISON_CONDITIONS_DIFFER', result['reason_codes'])
        latest = result['latest_pass']
        self.assertEqual(latest['lap'], 4)
        self.assertAlmostEqual(latest['start_speed_mps'], 60.)
        self.assertAlmostEqual(latest['target_speed_mps'], 30.)
        self.assertAlmostEqual(latest['braking_distance_m'], 135.)
        self.assertAlmostEqual(latest['abs_duty_pct'], 50.)
        advice = next(a for a in view['advice'] if a['control'] == 'abs')
        self.assertIn('최근 적격 제동 통과(4랩)', advice['text'])
        self.assertIn('같은 조건의 거리 비교는 보류', advice['text'])
        self.assertNotIn('감속 중 관측', control_answer(view, 'ABS'))

    def test_invalid_recent_pass_cannot_reuse_an_older_comparison_or_fallback(self):
        for change in ({'speed_mps':10.}, {'traffic_context':'UNKNOWN'}, {'abs_active':None}):
            feed = Feed()
            self.assertTrue(feed.four()['abs_efficiency']['available'])
            feed.passage(5, mutate=lambda i, s: change if i == 20 else {})
            result = feed.advisor.view()['abs_efficiency']
            with self.subTest(change=change):
                self.assertFalse(result['available'])
                self.assertIsNone(result['latest_pass'])

    def test_next_lap_or_in_progress_new_corner_does_not_reuse_latest_pass(self):
        feed = Feed()
        self.assertTrue(feed.four()['abs_efficiency']['latest_pass'])
        feed.emit(5, 500., 490., 60., 0., False)
        self.assertIsNone(feed.advisor.view()['abs_efficiency']['latest_pass'])
        feed.emit(5, 500.05, 500., 60., .6, True)
        self.assertIsNone(feed.advisor.view()['abs_efficiency']['latest_pass'])

    def test_raw_throttle_takes_precedence_without_filling_invalid_raw_values(self):
        feed = Feed()
        result = feed.four(throttle_raw=0., mutate=lambda i, s: {'throttle':.5} if i == 20 else {})['abs_efficiency']
        self.assertTrue(result['available'])
        self.assertEqual(result['latest_pass']['throttle_source'], 'throttle_raw')
        for raw in (None, float('nan'), 1.01):
            with self.subTest(raw=raw):
                result = Feed().four(throttle_raw=raw)['abs_efficiency']
                self.assertFalse(result['available'])
                self.assertIsNone(result['latest_pass'])

    def test_initial_raw_throttle_overlap_is_bounded_trimmed_and_labeled(self):
        for frames, accepted in ((6, True), (7, False)):
            feed = Feed()
            view = feed.four(mutate=lambda i, s: {'throttle_raw':.2 if i < frames else 0.})
            result = view['abs_efficiency']
            with self.subTest(frames=frames):
                self.assertEqual(result['available'], accepted, result)
                if accepted:
                    latest = result['latest_pass']
                    self.assertAlmostEqual(latest['initial_overlap_excluded_s'], .3)
                    self.assertLess(latest['start_speed_mps'], 60.)
                    advice = next(a for a in view['advice'] if a['control'] == 'abs')
                    self.assertIn('초기 가속 겹침', advice['text'])
                    self.assertNotIn('초기 가속 겹침', control_answer(view, 'ABS'))
                else:
                    self.assertIsNone(result['latest_pass'])

    def test_real_throttle_later_in_braking_and_a_changed_source_are_rejected(self):
        for mutate in (lambda i, s: {'throttle_raw':.2 if i == 20 else 0.},
                       lambda i, s: {'throttle_raw':0.} if i > 20 else {}):
            result = Feed().four(mutate=mutate)['abs_efficiency']
            self.assertFalse(result['available'])
            self.assertIsNone(result['latest_pass'])

    def test_sustained_deceleration_time_boundary(self):
        for duration, accepted in ((.8, True), (.799, False)):
            result = Feed().four(durations=(duration,)*4, dt=duration/16., drop=16.)['abs_efficiency']
            with self.subTest(duration=duration):
                self.assertEqual(result['available'], accepted, result)

    def test_up_to_25_mps2_is_bounded_and_speed_spikes_still_fail(self):
        for decel, accepted in ((25., True), (25.01, False)):
            result = Feed().four(durations=(1.,)*4, drop=decel)['abs_efficiency']
            with self.subTest(decel=decel):
                self.assertEqual(result['available'], accepted, result)

    def test_gap_or_stale_current_frame_retires_single_pass_display(self):
        for change, jump in (({'input_fresh':False}, .05), ({}, .2), ({}, 30.)):
            feed = Feed()
            self.assertTrue(feed.four()['abs_efficiency']['latest_pass'])
            previous = feed.samples[-1]
            feed.emit(4, previous['session_time']+jump, 805., 30., 0., False, **change)
            with self.subTest(change=change, jump=jump):
                result = feed.advisor.view()['abs_efficiency']
                self.assertIsNone(result['latest_pass'])
                self.assertFalse(result['available'])

    def test_missing_abs_or_numeric_flags_never_fill_coverage(self):
        for value in (None, 1, 0, float('nan')):
            feed = Feed()
            view = feed.four(mutate=lambda i, s: {'abs_active':value} if i == 20 else {})
            with self.subTest(value=value):
                self.assertFalse(view['abs_efficiency']['available'])
                self.assertIsNone(view['abs_duty_pct'])
                self.assertEqual(len(view['passes']), 4)

    def test_weak_deceleration_flat_speed_and_isolated_speed_dips_are_rejected(self):
        cases = [dict(drop=0.), dict(drop=5.), dict(duration=8., drop=12.),
                 dict(mutate=lambda i, s: {'speed_mps':s['speed_mps']-15.} if i == 30 else {})]
        for changes in cases:
            feed = Feed()
            for lap in range(1, 5):
                feed.passage(lap, **changes)
            with self.subTest(changes=changes):
                result = feed.advisor.view()['abs_efficiency']
                self.assertFalse(result['available'])
                self.assertTrue(result['excluded'])

    def test_coordinate_jump_and_stale_source_are_rejected(self):
        for change in ({'distance_pct':.14}, {'input_fresh':False}, {'input_held':True},
                       {'input_stale':True}, {'input_after_gap':True}):
            with self.subTest(change=change):
                feed = Feed()
                result = feed.four(mutate=lambda i, s: change if i == 20 else {})['abs_efficiency']
                self.assertFalse(result['available'])

    def test_high_throttle_and_missing_conditions_do_not_supply_a_comparison(self):
        for change in ({'throttle':.2}, {'fuel_l':None}, {'track_temp_c':None}):
            with self.subTest(change=change):
                result = Feed().four(mutate=lambda i, s: change if i == 20 else {})['abs_efficiency']
                self.assertFalse(result['available'])

    def test_entry_speed_position_and_condition_matching(self):
        for change, code in (({'start_speed':63.}, 'ENTRY_SPEEDS_DIFFER'),
                             ({'start_x':511.}, 'BRAKING_START_POSITIONS_DIFFER'),
                             ({'fuel_l':43.01}, 'COMPARISON_CONDITIONS_DIFFER'),
                             ({'track_temp_c':27.01}, 'COMPARISON_CONDITIONS_DIFFER')):
            feed = Feed()
            for lap in (1, 2):
                feed.passage(lap)
            for lap in (3, 4):
                feed.passage(lap, **change)
            with self.subTest(change=change):
                result = feed.advisor.view()['abs_efficiency']
                self.assertFalse(result['available'])
                self.assertIn(code, result['reason_codes'])

    def test_fuel_temperature_and_entry_speed_tolerances_include_the_boundary(self):
        feed = Feed()
        for lap in (1, 2):
            feed.passage(lap, start_speed=70., drop=45.)
        for lap in (3, 4):
            feed.passage(lap, fuel_l=43., track_temp_c=27., start_speed=72., drop=45.)
        result = feed.advisor.view()['abs_efficiency']
        self.assertTrue(result['available'], result)

    def test_two_recent_distances_must_agree_and_one_outlier_cannot_report_worsening(self):
        result = Feed().four(durations=(3., 3., 3., 3.6))['abs_efficiency']
        self.assertFalse(result['available'])
        self.assertIn('DISTANCE_COMPARISON_INCONSISTENT', result['reason_codes'])

    def test_identical_or_shorter_braking_is_reported_without_inventing_a_loss(self):
        for durations, expected in (((3.,)*4, 'similar'), ((3.3, 3.3, 3., 3.), 'shorter')):
            with self.subTest(expected=expected):
                result = Feed().four(durations=durations)['abs_efficiency']
                self.assertTrue(result['available'])
                self.assertEqual(result['corners'][0]['comparison'], expected)

    def test_context_change_retracts_the_new_diagnostic_immediately(self):
        feed = Feed()
        self.assertTrue(feed.four()['abs_efficiency']['available'])
        feed.identity['game'] = 'lmu'
        last = feed.samples[-1]
        feed.emit(4, last['session_time']+.05, 805., 30., 0., False)
        self.assertFalse(feed.advisor.view()['abs_efficiency']['available'])

    def test_settings_run_tyre_geometry_and_setup_changes_do_not_mix_passes(self):
        for change in ({'abs_setting':5}, {'run_id':'another-run'}, {'tire_set_id':1},
                       {'control_geometry':2}, {'setup_fingerprint':'different'},
                       {'tc_setting':5}, {'brake_bias':58.3}, {'tire_compound':1}):
            feed = Feed()
            for lap in (1, 2):
                feed.passage(lap)
            for lap in (3, 4):
                feed.passage(lap, **change)
            with self.subTest(change=change):
                self.assertFalse(feed.advisor.view()['abs_efficiency']['available'])

    def test_unmapped_and_unobserved_brake_start_cannot_compare(self):
        for mutate in (lambda i, s: {'control_segment':None},
                       lambda i, s: {'control_segment':None} if 0 <= i <= 1 else {}):
            feed = Feed()
            self.assertFalse(feed.four(mutate=mutate)['abs_efficiency']['available'])

    def test_sampling_gap_threshold_is_stricter_than_legacy_eligibility(self):
        for dt, expected in ((.12, True), (.12001, False)):
            result = Feed().four(durations=(3.6,)*4, dt=dt)['abs_efficiency']
            with self.subTest(dt=dt):
                self.assertEqual(result['available'], expected, result)

    def test_existing_safety_eligibility_is_never_weakened(self):
        for change in ({'traffic_context':'UNKNOWN'}, {'car_left_right':2}, {'on_pit_road':True},
                       {'is_replay':True}, {'track_surface':0}, {'session_flags':8},
                       {'incidents':None}, {'lmu_lap_invalidated':True}):
            with self.subTest(change=change):
                feed = Feed()
                view = feed.four(mutate=lambda i, s: change if i == 20 else {})
                self.assertFalse(view['abs_efficiency']['available'])
                self.assertEqual(view['passes'], [])

    def test_cached_views_do_not_recompute_or_recount_passes(self):
        feed = Feed()
        view = feed.four()
        original = copy.deepcopy(view)
        for _ in range(100):
            self.assertIs(feed.advisor.view()['abs_efficiency'], view['abs_efficiency'])
        self.assertEqual(feed.advisor.view(), original)
        self.assertEqual(len(feed.advisor.abs_traces), 4)
        self.assertTrue(all(len(trace['points']) <= 512 for trace in feed.advisor.abs_traces.values()))


if __name__ == '__main__':
    unittest.main()
