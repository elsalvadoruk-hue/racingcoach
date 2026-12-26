import json
import tempfile
import unittest
from pathlib import Path

import radio_phrases
from live_pit import PitKnowledge, PitLossWatch, TyreWatch, stall_estimate, tyre_advice

IDENTITY = {'track_id': '523', 'track_config': 'Grand Prix', 'car_id': '132'}


def say(parts):
    return [radio_phrases.build(key, 0, **values)['text'] for key, values in parts]


class TyreAdviceTests(unittest.TestCase):
    def test_unmeasured_pump_may_finish_before_tyres_at_observed_gt3_rates(self):
        self.assertEqual(tyre_advice(9600., 'CONCURRENT', 50., None, None, None, None), (None, []))
        self.assertEqual(tyre_advice(9600., 'CONCURRENT', 50., 2.5, None, None, None)[0], 'change')

    def test_no_pump_measurement_needed_to_compare_a_tyres_only_stop(self):
        for rule in ('CONCURRENT', 'SEQUENTIAL'):
            for wait in (None, 0., 3.5):
                for wear in (None, .9):
                    with self.subTest(rule=rule, wait=wait, wear=wear):
                        def choice(rate):
                            return tyre_advice(7200., rule, 0., rate, wear, 34, 26, True,
                                               stints_on_set=1, lap_s=100., wait_s=wait)
                        self.assertEqual(choice(None), choice(2.5))
            self.assertIsNone(stall_estimate(0., None, False, rule))
            self.assertIsNone(stall_estimate(.01, None, True, rule))

    def test_measured_fuel_only_wait_changes_the_relative_cost_not_the_tyre_service(self):
        args = (9600., 'CONCURRENT', 40., 2.5, None, None, None)
        self.assertIsNone(tyre_advice(*args, wait_s=1.)[0])
        self.assertEqual(tyre_advice(*args, wait_s=2.5)[0], 'change')
        self.assertEqual(stall_estimate(40., 2.5, True, 'CONCURRENT', 2.5), 21.)

    def test_a_sprint_keeps_its_tyres_and_says_so_when_the_change_is_ticked(self):
        decision, parts = tyre_advice(45 * 60, None, 24., 2.5, .9, 13, 8, tyres_ticked=False)
        self.assertEqual((decision, say(parts)), ('keep', ['타이어는 바꾸지 않습니다.']))
        decision, parts = tyre_advice(40 * 60, 'CONCURRENT', 24., 2.5, .9, 13, 8, tyres_ticked=True)
        self.assertEqual(say(parts), ['타이어는 바꾸지 않습니다.', '지금 설정은 타이어 교체입니다.'])

    def test_endurance_needs_the_drivers_pit_rule(self):
        self.assertEqual(tyre_advice(180 * 60, None, 95., 2.5, .77, 24, 24, stints_on_set=1), (None, []))

    def test_a_free_change_is_still_weighed_against_the_cold_set(self):
        # Monza, concurrent: fuelling outlasts the tyres, so a change costs only the cold set, about 4 s.
        # The set is 20 % worn; over 29 laps of 108.8 s it may lose 8.5 s. Changing is the smaller risk.
        decision, parts = tyre_advice(160 * 60, 'CONCURRENT', 108., 2.75, .66, 30, 29, tyres_ticked=False, stints_on_set=1, lap_s=108.8)
        self.assertEqual((decision, say(parts)), ('change', ['타이어도 바꿉니다.', '지금 설정은 타이어 교체 없음입니다.']))
        # The same stop with twelve laps to the flag: the old set may lose 3.5 s, less than the cold set costs.
        self.assertEqual(tyre_advice(160 * 60, 'CONCURRENT', 45., 2.75, .66, 30, 12, stints_on_set=1, lap_s=108.8)[0], 'keep')
        # Nothing measured yet: 60 litres outlast a tyre change at any fuelling speed seen, so change.
        self.assertEqual(tyre_advice(160 * 60, 'CONCURRENT', 60., None, None, None, None)[0], 'change')
        self.assertEqual(tyre_advice(160 * 60, 'CONCURRENT', 20., None, None, None, None), (None, []))   # nothing is known: nothing is said

    def test_where_a_change_costs_standing_time_the_first_stop_keeps_the_set_and_the_next_changes(self):
        spa = (180 * 60, 'SEQUENTIAL', 95., 2.5, .77, 24, 24)
        # Changing costs 24 s here; an 18 % worn set may lose 8 s over the next 24 laps.
        first = tyre_advice(*spa, stints_on_set=1, lap_s=138.7)
        self.assertEqual((first[0], say(first[1])), ('keep', ['타이어는 바꾸지 않습니다.']))
        second = tyre_advice(180 * 60, 'SEQUENTIAL', 95., 2.5, .77, 48, 24, stints_on_set=2, lap_s=138.7)
        self.assertEqual((second[0], say(second[1])), ('change', ['타이어도 바꿉니다.']))     # never a third stint
        self.assertEqual(tyre_advice(*spa, stints_on_set=1, lap_s=138.7, tyres_ticked=True)[1][-1], ('tyre_setting_on', {}))
        # A track that eats tyres: 32 % worn after 26 laps of Road America may lose 15 s over the next 26.
        road_america = tyre_advice(160 * 60, 'CONCURRENT', 30., 2.5, 1.24, 26, 26, stints_on_set=1, lap_s=126.3)
        self.assertEqual(road_america[0], 'change')
        # Wear and pace unknown: the plain rule, keep on the first stint and change after.
        self.assertEqual(tyre_advice(180 * 60, 'SEQUENTIAL', 95., None, None, None, None, stints_on_set=1)[0], 'keep')
        self.assertEqual(tyre_advice(180 * 60, 'SEQUENTIAL', 95., None, None, None, None, stints_on_set=2)[0], 'change')
        self.assertEqual(tyre_advice(180 * 60, 'SEQUENTIAL', 95., None, None, None, None), (None, []))   # joined mid-race

    def test_a_short_last_stint_keeps_even_a_twice_used_set(self):
        decision, parts = tyre_advice(180 * 60, 'SEQUENTIAL', 28., 2.5, .44, 60, 12, stints_on_set=2, lap_s=78.8)   # 32 % at the flag
        self.assertEqual((decision, say(parts)), ('keep', ['타이어는 바꾸지 않습니다.']))
        self.assertEqual(tyre_advice(160 * 60, 'CONCURRENT', 13., 2.5, .6, 43, 10, stints_on_set=1, lap_s=76.4)[0], 'keep')

    def test_rain_leaves_the_tyres_to_the_weather_calls(self):
        self.assertEqual(tyre_advice(45 * 60, None, 24., 2.5, .9, 13, 8, wet=True), (None, []))

    def test_stall_time_follows_the_rule(self):
        self.assertAlmostEqual(stall_estimate(25., 2.5, False, 'CONCURRENT'), 11.5)
        self.assertAlmostEqual(stall_estimate(25., 2.5, True, 'CONCURRENT'), 21.)          # the tyres outlast the fuel
        self.assertAlmostEqual(stall_estimate(100., 2.5, True, 'CONCURRENT'), 41.5)        # the fuel outlasts the tyres
        self.assertAlmostEqual(stall_estimate(100., 2.5, True, 'SEQUENTIAL'), 61.4)
        self.assertIsNone(stall_estimate(100., None, True, 'CONCURRENT'))

    def test_the_plan_is_never_more_than_two_short_prepared_sentences(self):
        prepared = {text for _, text in radio_phrases.catalog()}
        for args, extra in (((45 * 60, None, 24., 2.5, .9, 13, 8, True), {}), ((160 * 60, 'CONCURRENT', 108., 2.75, .66, 30, 29, False), {}),
                            ((180 * 60, 'SEQUENTIAL', 95., 2.5, .77, 24, 24, True), {'stints_on_set': 1}),
                            ((180 * 60, 'SEQUENTIAL', 95., 2.5, .77, 48, 24, False), {'stints_on_set': 2})):
            sentences = say(tyre_advice(*args, **extra)[1])
            self.assertLessEqual(len(sentences), 2)
            for sentence in sentences:
                self.assertIn(sentence, prepared)


class PitKnowledgeTests(unittest.TestCase):
    def test_same_course_filters_known_race_lengths_and_waits_only_on_read(self):
        here = dict(IDENTITY, game='iracing')
        fast = dict(flow_s=14., gain_l=35., race_duration_s=2700., before_s=.6, after_s=.7)
        slow = dict(flow_s=42., gain_l=35., race_duration_s=21600., before_s=1., after_s=1.8)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'pit.json'
            store = PitKnowledge(path)
            for timing in (slow, fast, slow):
                store.learn(here, fuel_rate_lps=35./timing['flow_s'], fuel_timing=timing)
            old = path.read_bytes()
            saved = PitKnowledge(path)
            for length in (2700., 3599.99, 3600., 21600.):
                row = saved.car(here, race_s=length)
                sprint = length < 3600.
                self.assertEqual(row['fuel_seconds_per_litre'], .4 if sprint else 1.2)
                self.assertEqual(row['fuel_wait_s'], 1.3 if sprint else 2.8)
                self.assertEqual(row['fuel_wait_samples'], 1 if sprint else 2)
                self.assertEqual(row['fuel_timing_samples'], [fast] if sprint else [slow, slow])
            self.assertEqual(len(saved.car(here)['fuel_rate_lps_samples']), 3)
            self.assertEqual(path.read_bytes(), old)

    def test_local_classification_preserves_undated_fallback_without_using_a_known_wrong_rate(self):
        store = PitKnowledge()
        here = dict(IDENTITY, game='iracing')
        slow = dict(flow_s=42., gain_l=35., race_duration_s=21600., before_s=1., after_s=1.8)
        store.learn(here, fuel_rate_lps=35./42., fuel_timing=slow)
        self.assertNotIn('fuel_seconds_per_litre', store.car(here, race_s=1800.))
        store.learn(here, fuel_rate_lps=2.)
        row = store.car(here, race_s=1800.)
        self.assertEqual(row['fuel_seconds_per_litre'], .5)
        self.assertNotIn('fuel_wait_s', row)
        store.learn(here, fuel_rate_lps=2.5, fuel_timing=dict(flow_s=10., gain_l=25., race_duration_s=1800.))
        self.assertEqual(store.car(here, race_s=1800.)['fuel_rate_lps_samples'], [2.5])
        self.assertEqual(store.car(here, race_s=7200.)['fuel_seconds_per_litre'], 1.2)
        # A legacy writer can advance only the flow log. A stale detailed
        # visit without a matching rate cannot replace the current samples.
        for _ in range(10):
            store.learn(here, fuel_rate_lps=3.)
        self.assertEqual(store.car(here, race_s=1800.)['fuel_rate_lps_samples'], [3.]*10)
        self.assertNotIn('fuel_wait_s', store.car(here, race_s=21600.))

    def test_only_identified_endurance_stops_drop_out_of_a_remote_sprint_estimate(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'pit.json'
            store = PitKnowledge(path)
            here = dict(IDENTITY, game='iracing')
            first, second = (dict(here, track_id=str(k)) for k in (1, 2))
            fast = dict(flow_s=10., gain_l=25., race_duration_s=2400.)
            slow = dict(flow_s=30., gain_l=25., race_duration_s=21600.)
            for i in (first, first, second):
                store.learn(i, fuel_rate_lps=2.5, fuel_timing=fast)
            self.assertEqual(store.other_course_rate(here), (2.5, 3))
            store.learn(first, fuel_rate_lps=25./30, fuel_timing=slow)
            self.assertEqual(store.other_course_rate(here), (2.5, 3))
            saved = PitKnowledge(path)
            self.assertEqual(saved.other_course_rate(here), (2.5, 3))
            self.assertEqual(saved.car(first)['fuel_timing_samples'][-1], slow)
            self.assertEqual(len(saved.car(first)['fuel_rate_lps_samples']), 3)
            saved.learn(dict(here, track_config='Short'), fuel_rate_lps=25./30, fuel_timing=slow)
            self.assertIsNone(saved.other_course_rate(here))

    def test_remote_pump_cannot_discard_unconfirmed_or_misaligned_service_times(self):
        here = dict(IDENTITY, game='iracing')
        slow = dict(flow_s=30., gain_l=25., race_duration_s=21600.)
        for elapsed in (None, True, float('nan'), -1, 0, '3600', 86401, 3599):
            with self.subTest(duration=elapsed):
                store = PitKnowledge()
                for k in (1, 1, 2):
                    store.learn(dict(here, track_id=str(k)), fuel_rate_lps=2.5)
                store.learn(dict(here, track_id='3'), fuel_rate_lps=25./30,
                            fuel_timing=dict(slow, race_duration_s=elapsed))
                self.assertIsNone(store.other_course_rate(here))
        key = PitKnowledge.car_key(dict(here, track_id='3'))
        for rows in ([slow, slow], [dict(slow, gain_l=50.)], ['bad'], [dict(slow, flow_s=None)]):
            store._load()['cars'][key]['fuel_timing_samples'] = rows
            store._rate_cache = None
            self.assertIsNone(store.other_course_rate(here))

    def test_an_endurance_track_cannot_complete_the_minimum_remote_history(self):
        here = dict(IDENTITY, game='iracing')
        store = PitKnowledge()
        for k in range(16):
            store.learn(dict(here, track_id='1'), fuel_rate_lps=2.5,
                        fuel_timing=dict(flow_s=10., gain_l=25., race_duration_s=2400.))
        store.learn(dict(here, track_id='2'), fuel_rate_lps=2.5,
                    fuel_timing=dict(flow_s=10., gain_l=25., race_duration_s=3600.))
        self.assertIsNone(store.other_course_rate(here))
        store.learn(dict(here, track_id='2'), fuel_rate_lps=2.5,
                    fuel_timing=dict(flow_s=10., gain_l=25., race_duration_s=3599.))
        self.assertEqual(store.other_course_rate(here), (2.5, 11))

    def test_another_layout_here_does_not_count_as_one_of_two_other_tracks(self):
        store = PitKnowledge()
        here = dict(IDENTITY, game='iracing')
        for identity in (dict(here, track_config='Alternate'), dict(here, track_id='2'), dict(here, track_id='2')):
            store.learn(identity, fuel_rate_lps=2.5)
        self.assertIsNone(store.other_course_rate(here))
        store.learn(dict(here, track_id='3'), fuel_rate_lps=2.5)
        self.assertEqual(store.other_course_rate(here), (2.5, 3))
        store.learn(dict(here, track_config='Alternate'), fuel_rate_lps=.833)
        self.assertIsNone(store.other_course_rate(here))

    def test_legacy_layout_anomaly_survives_reload_without_teaching_another_car(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'pit-knowledge.json'
            identity = dict(IDENTITY, game='iracing')
            donor = dict(identity, car_id='19')
            rows = {'19|523|Grand Prix':dict(fuel_rate_lps_samples=[.83]*4)}
            for k in (1, 2, 3):
                for i, rate in ((identity, 2.74), (donor, 2.5)):
                    name = PitKnowledge.car_key(dict(i, track_id=str(k)))
                    rows[name] = dict(fuel_rate_lps_samples=[rate])
            path.write_text(json.dumps(dict(version=1, cars=rows)), encoding='utf8')
            old = path.read_bytes()
            store = PitKnowledge(path)
            self.assertIsNone(store.other_course_rate(identity))
            self.assertEqual(store.car(identity), {})
            self.assertIsNotNone(store.other_course_rate(dict(identity, track_config='Short')))
            self.assertEqual(path.read_bytes(),old)

    def test_time_per_litre_is_not_inverted_from_a_display_rounded_rate(self):
        store = PitKnowledge()
        timing = dict(flow_s=12.7667, gain_l=35., before_s=.633, after_s=1.167)
        store.learn(IDENTITY, fuel_rate_lps=35./12.7667, fuel_timing=timing)
        car = store.car(IDENTITY)
        self.assertEqual(car['fuel_seconds_per_litre'], round(12.7667 / 35., 6))
        self.assertEqual(car['fuel_rate_lps'], 2.742)
        self.assertEqual(car['fuel_wait_s'], 1.8)

    def test_bad_track_history_cannot_stop_pump_learning_or_supply_a_loss(self):
        store = PitKnowledge()
        key = store.track_key(IDENTITY)
        for row in ('broken', dict(transit_loss_s=-12, transit_loss_s_samples='bad', transit_evidence=1),
                    dict(transit_loss_s=500, transit_loss_s_samples=[None, '3'])):
            store._load()['tracks'][key] = row
            self.assertIsNone(store.track(IDENTITY).get('transit_loss_s'))
            self.assertTrue(store.learn(IDENTITY, transit_loss_s=25.4, fuel_rate_lps=2.5))
            self.assertEqual(store.track(IDENTITY)['transit_loss_s'], 25.4)
            self.assertEqual(store.car(IDENTITY)['fuel_seconds_per_litre'], .4)
        store.data['tracks'][key].update(transit_loss_s=49, transit_loss_s_samples=[25.4, None, 25.6])
        self.assertEqual(store.track(IDENTITY)['transit_loss_s'], 25.5)

    def test_old_rate_reused_without_a_write_then_new_service_survives_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'pit-knowledge.json'
            key = PitKnowledge.car_key(IDENTITY)
            legacy = dict(fuel_rate_lps=2.734, fuel_rate_lps_samples=[2.734])
            path.write_text(json.dumps(dict(version=1, cars={key: legacy})), encoding='utf-8')
            old = path.read_bytes()
            store = PitKnowledge(path)
            car = store.car(IDENTITY)
            self.assertAlmostEqual(car['fuel_seconds_per_litre'], 1/2.734, places=5)
            self.assertIsNone(car.get('fuel_wait_s'))
            self.assertEqual(path.read_bytes(), old)
            timing = dict(flow_s=12., gain_l=33., before_s=.7, after_s=1.2)
            self.assertTrue(store.learn(IDENTITY, fuel_rate_lps=2.75, fuel_timing=timing))
            row = json.loads(path.read_text(encoding='utf-8'))['cars'][key]
            self.assertEqual(row['fuel_rate_lps_samples'], [2.734, 2.75])
            self.assertEqual(row['fuel_timing_samples'], [timing])
            again = PitKnowledge(path)
            self.assertAlmostEqual(row['fuel_seconds_per_litre'], (1/2.734 + 12/33)/2, places=5)
            self.assertEqual(again.car(IDENTITY)['fuel_wait_s'], 1.9)
            self.assertEqual(again.car(dict(IDENTITY, track_config='Short')), {})
            self.assertEqual(again.car(dict(IDENTITY, car_id='172')), {})

    def test_only_valid_waits_and_rates_join_the_bounded_course_history(self):
        store = PitKnowledge()
        for i in range(16):
            timing = dict(flow_s=12., gain_l=30., before_s=.8, after_s=1. + i/100)
            store.learn(IDENTITY, fuel_rate_lps=2.5, fuel_timing=timing)
        store.learn(IDENTITY, fuel_rate_lps=2.5, fuel_timing=dict(timing, after_s=11.25))
        c = store.car(IDENTITY)
        self.assertEqual(len(c['fuel_rate_lps_samples']), 10)
        self.assertEqual(len(c['fuel_timing_samples']), 10)
        self.assertNotIn('after_s', c['fuel_timing_samples'][-1])
        self.assertEqual(c['fuel_wait_s'], 1.91)
        self.assertEqual(c['fuel_wait_samples'], 9)
        self.assertEqual(c['fuel_seconds_per_litre'], .4)
        store.data['cars'][store.car_key(IDENTITY)] = dict(fuel_rate_lps='bad',
            fuel_rate_lps_samples=[None], fuel_timing_samples=['bad'], fuel_wait_s=11.)
        self.assertIsNone(store.car(IDENTITY).get('fuel_seconds_per_litre'))
        self.assertIsNone(store.car(IDENTITY).get('fuel_wait_s'))
        store.learn(IDENTITY, fuel_rate_lps=2.)
        self.assertEqual(store.car(IDENTITY)['fuel_seconds_per_litre'], .5)

    def test_measurements_are_kept_per_track_and_car_and_survive_a_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'pit-knowledge.json'
            store = PitKnowledge(path)
            for loss in (16.1, 17.4, 16.3):
                store.learn(IDENTITY, transit_loss_s=loss, fuel_rate_lps=2.5, wear_pct_per_lap=.8)
            store.learn(IDENTITY, transit_loss_s=400.)                         # nonsense is not stored
            again = PitKnowledge(path)
            self.assertEqual(again.track(IDENTITY)['transit_loss_s'], 16.3)    # the median
            self.assertEqual(again.car(IDENTITY)['fuel_rate_lps'], 2.5)
            self.assertEqual(again.track({**IDENTITY, 'track_config': 'Endurance'}), {})
            self.assertEqual(again.car({**IDENTITY, 'car_id': '9'}), {})

    def test_without_a_file_nothing_is_written(self):
        store = PitKnowledge()
        self.assertTrue(store.learn(IDENTITY, transit_loss_s=20.))
        self.assertEqual(store.track(IDENTITY)['transit_loss_s'], 20.)
        self.assertEqual(store.track({}), {})


class PitSegmentTests(unittest.TestCase):
    def visit(self, bad_at=None, patch=None, count=4, ticks=10, *, service=True, game='iracing', changes=None):
        from fuel_projection import FuelProfile
        profile = FuelProfile()
        for lap in range(1, count+1):
            profile.clock_laps.append((lap, 100.))
            profile.laps.append([v for n in range(201) for v in (1.-n/200., 1.-n/200.)])
        watch, found = PitLossWatch(), []
        for k in range(60*ticks):
            t = k/ticks
            pit = 10 <= t < 40
            idle = 20 <= t < 30
            if t < 10:
                pos = .95 - (10-t)*.065/8
            elif t < 40:
                pos = .95 + (min(10., t-10) + max(0., t-30))*.005
            else:
                pos = 1.05 + (t-40)*.0075
            s = dict(game=game, session_time=t+500, on_track=True, is_replay=False,
                     lap_number=count+1+int(pos), distance_pct=pos%1, speed_mps=0. if idle else 18. if pit else 42.,
                     on_pit_road=pit, session_state=4, incidents=0, pit_sv_flags=16 if t<29 else 0,
                     track_surface=1 if idle else 2 if pit else 3, session_flags=0, tow_time_s=0.,
                     pit_repair_left_s=0., pit_optional_repair_left_s=0.,
                     pit_service_status=1 if service and 21<=t<29 else 2 if 29<=t<40 else 0)
            if t == bad_at:
                if patch is None:
                    continue
                s.update(patch)
            if changes and k in changes:
                s.update(changes[k])
            original = dict(s)
            value = watch.ingest(s, 100., False, profile)
            self.assertEqual(s, original)
            if value is not None:
                found.append(watch.last_measurement.copy())
        return found

    def test_optional_repairs_do_not_spoil_the_lane_measurement(self):
        base, = self.visit()
        for k in range(100, 400, 30):
            self.assertEqual(self.visit(k/10, dict(pit_optional_repair_left_s=7.49)), [base], k)
        always = {k: dict(pit_optional_repair_left_s=7.49) for k in range(600)}
        self.assertEqual(self.visit(changes=always), [base])
        self.assertEqual(self.visit(23, dict(pit_repair_left_s=7.49)), [])
        self.assertEqual(self.visit(23, dict(tow_time_s=5.)), [])

    def test_local_loss_removes_normal_travel_and_excludes_stall_once(self):
        for hz in (10, 30, 60):
            row, = self.visit(ticks=hz)
            self.assertEqual(row['source'], 'PIT_SEGMENT')
            self.assertEqual(row['reference_laps'], 3)  # Exclude the standing start.
            self.assertAlmostEqual(row['approach_loss_s'],1.5,delta=.1)
            self.assertAlmostEqual(row['moving_loss_s'],10.,delta=.15)
            self.assertAlmostEqual(row['exit_loss_s'],3.,delta=.1)
            self.assertAlmostEqual(row['transit_s']+row['stall_s'],24.5,delta=.1)
            self.assertFalse(row['tyres_changed'])

    def test_tiny_negative_distance_is_only_zero_on_an_observed_lap_crossing(self):
        for hz in (10, 30, 60):
            self.assertEqual(self.visit(20, dict(distance_pct=-.000062), ticks=hz), self.visit(ticks=hz))
        for at, change in ((20, dict(distance_pct=-.001)), (20, dict(distance_pct=-.00006, lap_number=5)),
                           (21, dict(distance_pct=-.00006)), (12, dict(distance_pct=-.00006)),
                           (20, dict(distance_pct=-.00006, is_replay=True))):
            with self.subTest(at=at, change=change):
                self.assertEqual(self.visit(at, change), [])

    def test_line_roundoff_cannot_lose_one_phase_or_run_past_the_last_pit_bin(self):
        crossing = {599: dict(distance_pct=1.000005), 600: dict(distance_pct=-.000099),
                    601: dict(distance_pct=-.000003)}
        self.assertEqual(self.visit(ticks=30, changes=crossing), self.visit(ticks=30))
        self.assertEqual(self.visit(ticks=30, changes={**crossing, 602: dict(distance_pct=-.000002)}), [])
        for pct in (1., 1.000005):
            self.assertEqual(self.visit(19.9, dict(distance_pct=pct)), self.visit())
        for at, pct in ((19.9, 1.001), (20, 1.), (18, 1.000005), (22, -.00001)):
            with self.subTest(at=at, pct=pct):
                self.assertEqual(self.visit(at, dict(distance_pct=pct)), [])

    def test_a_bad_section_does_not_teach(self):
        for at, change in ((8,dict(incidents=1)),(18,dict(session_flags=8)),(24,dict(pit_repair_left_s=1)),
                           (22,dict(pit_sv_flags=31)), (38,dict(is_replay=True)), (44,dict(tow_time_s=1)),
                           (43,dict(distance_pct=.96)),(45,dict(on_track=False)), (21,dict(speed_mps=None)),
                           (19,dict(session_time=513.)), (14,dict(incidents=None)), (29,dict(track_surface=0))):
            with self.subTest(at=at, change=change):
                self.assertEqual(self.visit(at,change), [])
        self.assertEqual(self.visit(count=2), [])

    def test_local_measurement_needs_one_continuous_iracing_visit(self):
        self.assertEqual(self.visit(service=False), [])
        self.assertEqual(self.visit(game='lmu'), [])
        for at, change in ((14,dict(speed_mps=0.)), (28,dict(pit_service_status=None)),
                           (25,dict(on_pit_road=False)), (23,dict(pit_service_status=2)),
                           (24,dict(pit_sv_flags=16.2)), (24,dict(pit_sv_flags=-16)),
                           (25,dict(tow_time_s=None)), (20,dict(pit_repair_left_s=None)),
                           (28,dict(pit_optional_repair_left_s=None)), (19,dict(speed_mps=-1.)),
                           (42,dict(on_pit_road=True)), (45,dict(session_flags=None))):
            with self.subTest(at=at, change=change):
                self.assertEqual(self.visit(at,change), [])

    def test_stationary_time_has_no_frame_bias(self):
        for hz in (5,10,30,60):
            row, = self.visit(ticks=hz)
            self.assertAlmostEqual(row['stall_s'], 10., places=3)

    def test_a_restarted_service_cannot_restore_the_cancelled_local_measurement(self):
        for hz in (5, 10, 30, 60):
            with self.subTest(hz=hz):
                normal = self.visit(ticks=hz)
                # A pending pulse while positioning precedes actual work.
                pulse = {21*hz - 2: dict(pit_service_status=1)}
                self.assertEqual(self.visit(ticks=hz, changes=pulse), normal)
                # Service resumes and eventually reports a normal completion.
                pause = {k: dict(pit_service_status=0) for k in range(24*hz, 26*hz)}
                self.assertEqual(self.visit(ticks=hz, changes=pause), [])
                early = {k: dict(pit_service_status=0) for k in range(21*hz + 2, 23*hz)}
                self.assertEqual(self.visit(ticks=hz, changes=early), [])

    def test_a_single_positioning_pulse_can_end_while_the_car_is_creeping(self):
        for hz in (10, 30, 60):
            changes = {20*hz: dict(pit_service_status=1, speed_mps=.4)}
            changes.update({k: dict(pit_service_status=0, speed_mps=.6)
                            for k in range(20*hz + 1, 21*hz + hz//5)})
            changes[21*hz + hz//5] = dict(pit_service_status=0)
            row, = self.visit(ticks=hz, changes=changes)
            self.assertAlmostEqual(row['stall_s'], 8.8, places=3)

    def test_fuel_already_flowing_is_not_a_positioning_pulse(self):
        changes = {200:dict(fuel_l=11.), 201:dict(fuel_l=11.2, pit_service_status=1),
                   202:dict(fuel_l=11.3, pit_service_status=0)}
        self.assertEqual(self.visit(changes=changes), [])


class WatchTests(unittest.TestCase):
    def test_whole_lap_fallback_rejects_pace_changes_and_ambiguous_stops(self):
        def drive(*, following=100, extra=False, second_visit=False, cancel=False, restart=False,
                  after=None, short=False):
            watch, found, n = PitLossWatch(), [], 0
            for lap, seconds in enumerate((100, 100, 137, following, 100, 1), 1):
                for i in range(seconds*10):
                    in_lane = lap == 3 and 950 <= i < 1270
                    parked = in_lane and (1050 <= i < 1170 or extra and 980 <= i < 1000)
                    if second_visit and lap == 4 and 20 <= i < 80:
                        in_lane, parked = True, 40 <= i < 70
                    status = 1 if parked else 2 if in_lane and i >= 1170 else 0
                    if cancel and parked and i >= 1100 and (not restart or i < 1120):
                        status = 0
                    if short and parked and 1052 <= i < 1060:
                        status = 0
                    if after and in_lane and i >= 1170:
                        status = after(i)
                    s = self.sample(n/10., lap, on_pit_road=in_lane, speed_mps=0. if parked else 50.,
                                    pit_service_status=status, pit_sv_flags=16, incidents=0, session_flags=0)
                    value = watch.ingest(s, 100.)
                    if value is not None:
                        found.append(value)
                    n += 1
            return found
        self.assertEqual(drive(), [25.])
        self.assertEqual(drive(after=lambda i: 1 if i < 1172 else 2), [25.])
        for status in (None, 0, 1, 102):
            self.assertEqual(drive(after=lambda i: status), [])
        self.assertEqual(drive(short=True), [])
        for kw in (dict(following=115), dict(following=92), dict(extra=True),
                   dict(second_visit=True), dict(cancel=True), dict(cancel=True, restart=True)):
            with self.subTest(kw=kw):
                self.assertEqual(drive(**kw), [])

    def test_connection_identity_selects_the_service_protocol_for_whole_laps(self):
        from live_coaching import LiveCoaching
        from types import SimpleNamespace
        for game, problem, expected in [('lmu', None, True), ('lmu', 'impact', False),
                                         ('iracing', None, False), ('iracing', 'wrong_game', False)]:
            with self.subTest(game=game, problem=problem):
                identity = dict(IDENTITY, game=game)
                noop = SimpleNamespace(ingest=lambda *args: None)
                live = SimpleNamespace(pit_wall=SimpleNamespace(race={}, fuel_profile=None),
                           pit_knowledge=PitKnowledge(), tyres=noop, pit_loss=PitLossWatch(), _stint={},
                           formation_records=SimpleNamespace(records=[{'time':100.}]*3), radio=SimpleNamespace(laps=[]),
                           pit_stop=noop, damage=noop, lap_sectors=noop)
                n = 0
                for lap, duration in enumerate((100,100,137,100,100),1):
                    for i in range(duration*5):
                        pit = lap == 3 and 475 <= i < 635
                        parked = pit and 525 <= i < 585
                        # Native LMU samples include an unavailable status channel and no game key.
                        s = self.sample(n/5.,lap,on_pit_road=pit,speed_mps=0. if parked else 50.,
                                        pit_service_status=None,pit_sv_flags=None,incidents=0,session_flags=0)
                        if problem=='impact' and parked:
                            s['lmu_last_impact_et']=n/5.
                        if problem=='wrong_game':
                            s['game']='lmu'
                        LiveCoaching._track_sectors(live,identity,s,None,n/5.)
                        self.assertEqual('game' in s,problem=='wrong_game')
                        n+=1
                learned=live.pit_knowledge.track(identity).get('transit_loss_s_samples')
                self.assertEqual(learned,[25.] if expected else None)

    def test_starting_set_is_not_a_tyre_change_at_the_first_fuel_stop(self):
        from live_coaching import LiveCoaching
        from types import SimpleNamespace
        for change in (False, True):
            noop = SimpleNamespace(ingest=lambda *args: None)
            live = SimpleNamespace(pit_wall=SimpleNamespace(race={}), pit_knowledge=PitKnowledge(),
                       tyres=TyreWatch(), pit_loss=PitLossWatch(), _stint={},
                       formation_records=SimpleNamespace(records=[{'time':100.}]*3), radio=SimpleNamespace(laps=[]),
                       pit_stop=noop, damage=noop, lap_sectors=noop)
            at = 0
            for lap, duration in ((1,100), (2,100), (3,137), (4,100), (5,100)):
                for tick in range(duration*10):
                    pit = lap == 3 and 950 <= tick < 1270
                    stopped = pit and 1050 <= tick < 1170
                    flags = 31 if change and stopped and tick < 1100 else 16
                    sample = self.sample(at/10., lap, on_pit_road=pit, speed_mps=0. if stopped else 58.,
                                         pit_sv_flags=flags, incidents=0, session_flags=0)
                    LiveCoaching._track_sectors(live, IDENTITY, sample, None, at/10.)
                    at += 1
            track = live.pit_knowledge.track(IDENTITY)
            self.assertAlmostEqual(track['transit_loss_s'], 21. if change else 25., delta=.2)
            self.assertIs(track['transit_evidence'][0]['tyres_changed'], change)

    def sample(self, at, lap, **updates):
        return {'session_time': at, 'lap_number': lap, 'on_track': True, 'on_pit_road': False, 'speed_mps': 60., 'session_state': 4,
                'pit_sv_flags': 0x1f, 'tyre_tread_min': 1., **updates}

    def test_tread_read_in_the_stall_gives_the_wear_rate_and_a_change_restarts_the_set(self):
        watch = TyreWatch()
        watch.ingest(self.sample(0., 1, tyre_tread_min=.99))
        self.assertEqual(watch.laps_on_set(20), 20)
        # Standing in the stall the old value stays for a moment, then the fresh reading arrives;
        # the crew clears the tyres one by one while the fuel flows.
        tread = lambda i: .99 if i < 2 else .82
        flags = [0x1f, 0x1f, 0x1d, 0x1c, 0x14, 0x10, 0x10, 0x10]
        learned = [watch.ingest(self.sample(2000. + i, 24, on_pit_road=True, speed_mps=0., tyre_tread_min=tread(i), pit_sv_flags=flags[i])) for i in range(8)]
        self.assertEqual([round(v, 2) for v in learned if v], [.75])           # 18 % over 24 laps, read once
        watch.ingest(self.sample(2100., 24, tyre_tread_min=.82))
        self.assertEqual(watch.laps_on_set(30), 6)                             # all four were done: a new set
        self.assertEqual(watch.stints, 1)
        fuel_only = TyreWatch()
        fuel_only.ingest(self.sample(0., 1, tyre_tread_min=.99))
        for i in range(4):
            fuel_only.ingest(self.sample(2000. + i, 24, on_pit_road=True, speed_mps=0., tyre_tread_min=tread(i), pit_sv_flags=0x10))
        fuel_only.ingest(self.sample(2100., 24, tyre_tread_min=.82))
        self.assertEqual((fuel_only.laps_on_set(30), round(fuel_only.rate, 2)), (30, .75))
        self.assertEqual(fuel_only.stints, 2)                                  # the same set starts its second stint

    def test_transit_loss_is_the_stop_laps_against_normal_laps_less_the_standing_time(self):
        watch, at, found = PitLossWatch(), 0., []
        def lap(number, seconds, stop_s=0.):
            nonlocal at
            end = at + seconds
            while at < end:
                pit = stop_s and seconds - 30 - stop_s <= at - (end - seconds) < seconds - 10
                stalled = stop_s and seconds - 20 - stop_s <= at - (end - seconds) < seconds - 20
                found.append(watch.ingest(self.sample(at, number, on_pit_road=bool(pit), speed_mps=0. if stalled else 60.), 100.))
                at += 1 / 30
        lap(1, 100.); lap(2, 100.); lap(3, 100.)
        lap(4, 137., stop_s=12.)      # the in-lap holds entry, twelve seconds standing and the exit
        lap(5, 104.)                  # the out-lap still starts in the pit lane? no: a normal lap follows
        lap(6, 100.)
        losses = [v for v in found if v]
        self.assertEqual(len(losses), 1)
        self.assertAlmostEqual(losses[0], 137. - 100. - 12., delta=.2)


if __name__ == '__main__':
    unittest.main()
