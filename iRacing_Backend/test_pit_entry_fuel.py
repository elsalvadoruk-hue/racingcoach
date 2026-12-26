"""The pit entrance and the timing line are two different observations."""
from collections import deque
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from live_damage import PitStopWatch
from live_telemetry import LiveTelemetry
from live_pit import PitKnowledge
from race_engineer import RaceEngineer
from test_fuel_projection import scoring, vehicle, sample

PROFILE = 'a'*64


def identity(number=40, **extra):
    return dict(dict(game='iracing', track_id='268', track_config='', car_id='132',
                     track_path='lemans full', subsession_id=str(number)), **extra)


def race(t, **extra):
    return scoring(t, vehicle(0, 5.99), **dict(dict(session_duration_s=2100., time_remaining_s=2100.-t,
        pit_speed_limit_kph=60., pit_box_pct=.004, track_length_m=13554.), **extra))


def visit(changes=None, *, live=None, **metadata):
    watch, wall = (live.pit_stop, live.pit_wall) if live else (PitStopWatch(), RaceEngineer())
    for i in range(200):
        t = i / 10
        if i % 10 == 0:
            wall.ingest(race(t, **metadata), 'a', t)
        position = min(6.004, 5.98975+(i-1)*.01025/84)
        fuel = 3. - min(i, 85)*.0004 + min(60, max(0, i-120))*.25
        s = sample(t, position, fuel_l=fuel, on_pit_road=0<i<198,
                   track_surface=1 if 118<=i<185 else 2, speed_mps=0. if 118<=i<185 else 16.6,
                   tow_time_s=0., pit_repair_left_s=0., pit_optional_repair_left_s=0.,
                   pit_sv_fuel=15., pit_sv_flags=16 if i<181 else 0,
                   pit_service_status=0 if i<120 else 1 if i<182 else 2,
                   track_wetness=1, declared_wet=False)
        if changes and i in changes:
            s.update(changes[i])
        if live:
            # The live sample gets its run ID only when appended after this call.
            s.pop('run_id')
            live._track_sectors(live.identity, s, None, t)
        else:
            watch.ingest(s, 50., wall)
    return watch.new_timing


def learn(store, session, timing=None, profile=PROFILE, **who):
    timing = visit() if timing is None else timing
    return store.learn(identity(session, **who), fuel_rate_lps=2.5,
                       fuel_timing=dict(timing, race_duration_s=2100., entry_profile=profile))


class PitEntryTests(TestCase):
    def test_carry_only_a_measured_crossing_through_an_accepted_stop(self):
        segment = visit()['entry_segment']
        self.assertAlmostEqual(segment['entry_pct'], .98975)
        self.assertAlmostEqual(segment['litres'], .0336)
        self.assertNotIn('entry_segment', visit(pit_box_pct=.995))
        self.assertNotIn('entry_segment', visit(session_type='Practice'))
        self.assertNotIn('entry_segment', visit(flags=0x10))
        self.assertIn('entry_segment', visit(flags=0x10040000))
        for change in ({0:dict(track_surface=0)}, {0:dict(distance_pct=.9)}, {0:dict(fuel_l=2.5)},
                       {50:dict(session_flags=0x10000)}, {150:dict(session_flags=0x100000)},
                       {130:dict(pit_sv_flags=31)}, {180:dict(pit_optional_repair_left_s=3.)},
                       {193:dict(is_replay=True)}, {199:dict(on_track=False)}):
            with self.subTest(change=change):
                self.assertNotIn('entry_segment', visit(change) or {})
        for change in (dict(track_wetness=3), dict(incidents=2), dict(session_flags=8), dict(speed_mps=.2),
                       dict(distance_pct=.77), dict(lap_completed=7), dict(fuel_l=2.6),
                       dict(pit_sv_flags=31), dict(pit_repair_left_s=2.), dict(declared_wet=True),
                       dict(session_time=4.85), dict(on_track=False), dict(is_replay=True), dict(tow_time_s=5.)):
            with self.subTest(change=change):
                self.assertNotIn('entry_segment', visit({50:change}) or {})

    def test_only_distinct_prior_races_on_this_exact_layout_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'pit-knowledge.json'
            store = PitKnowledge(path)
            timing = visit()
            for n in (1,1,2,2,40):
                learn(store, n, timing)
            for profile in (None, 'b'*64):
                learn(store, 3, timing, profile)
            self.assertIsNone(store.entry_fuel(identity(), race(100), PROFILE))
            learn(store, 3, timing)
            store = PitKnowledge(path)
            estimate = store.entry_fuel(identity(), race(100), PROFILE)
            self.assertNotIn('fuel_entry_samples', store.car(identity()))
            for profile in (None, 'b'*64):
                self.assertIsNone(store.entry_fuel(identity(), race(100), profile))
            self.assertEqual(estimate['races'], 3)
            self.assertAlmostEqual(estimate['litres'], .0336+.05)
            store.releases = lambda *args: ['268']
            for change in (dict(car_id='188'), dict(track_config='short'), dict(game='lmu'),
                           dict(track_id='262'), dict(subsession_id='0')):
                self.assertIsNone(store.entry_fuel(identity(**change), race(100), PROFILE))
            for change in (dict(pit_box_pct=None), dict(pit_box_pct=.99), dict(pit_speed_limit_kph=80.),
                           dict(session_duration_s=14400.), dict(track_length_m=9000.)):
                self.assertIsNone(store.entry_fuel(identity(), race(100, **change), PROFILE))
            self.assertEqual(store.car(identity())['fuel_rate_lps'], 2.5)

    def test_live_exit_carries_only_the_local_profile_and_measured_timing(self):
        live = LiveTelemetry()
        self.addCleanup(live.stop)
        live.identity, live.race_profile_key = identity(3), PROFILE
        live.pit_knowledge = PitKnowledge()
        for n in (1, 2):
            learn(live.pit_knowledge, n)
        visit(live=live)
        self.assertEqual(live.pit_knowledge.entry_fuel(identity(), race(100), PROFILE)['races'], 3)
        self.assertIsNone(live.pit_knowledge.entry_fuel(live.identity, race(100), PROFILE))

    def test_gate_drift_cost_spread_and_invalid_saved_rows_withdraw_the_estimate(self):
        store = PitKnowledge()
        for n in range(1, 5):
            learn(store, n)
        saved = store.data['cars'][store.car_key(identity())]['fuel_entry_samples']
        old = saved[-1]
        for item in (None, {}, dict(old, litres=.065), dict(old, entry_pct=.99+5/13554),
                     dict(old, litres=float('nan')), dict(old, race=''), dict(old, entry_pct=False)):
            saved[-1] = item
            self.assertIsNone(store.entry_fuel(identity(), race(10), PROFILE))
        saved[-1] = dict(old, litres=.046)
        self.assertAlmostEqual(store.entry_fuel(identity(), race(10), PROFILE)['litres'], .096)


class LeMansOrderTests(TestCase):
    """Exercise both pricing passes against a moving, already serviced lead pair."""
    def setUp(self):
        self.live = LiveTelemetry()
        self.addCleanup(self.live.stop)
        self.live.identity = identity()
        self.live.race_profile_key = PROFILE
        self.live.run_id = 'a'
        self.wall = self.live.pit_wall
        self.live.pit_knowledge = PitKnowledge()
        self.live.pit_knowledge.learn(identity(), transit_loss_s=27.5)
        timing = visit()
        for n in (1, 2, 3):
            learn(self.live.pit_knowledge, n, timing)
        self.live.fuel_history.extend([8.]*5)
        for t in range(900, 1500):
            self.score(t)
        for i in range(3):
            self.wall.stints[i] = dict(since=0, observed_from_start=True, stops=int(i>0))
            self.wall.paces[i] = deque([213. if i else 236.]*3)
        self.wall.field_timing.transit = 27.5
        self.wall.field_timing.entry = .9898
        curve = []
        for i in range(201):
            x = 1-i/200
            curve.extend((min(1., x+min(.01,x)), x))
        self.wall.fuel_profile.laps.extend([curve]*4)

    def score(self, t):
        progress = 5.86+(t-1500)/236
        rival = 10-(781-(t-1500))/213
        self.wall.ingest(race(t, cars=[vehicle(0, progress, 236, position=3),
                                       vehicle(1, rival, 213, position=1, class_id=15),
                                       vehicle(2, rival-.05, 213, position=2, class_id=15)]), 'a', t)
        return progress

    def quote(self, t, *, manual=None, **changes):
        progress = self.score(t) if self.wall.race_at != t else 5.86+(t-1500)/236
        s = sample(t, progress, session_time_remaining_s=2100.-t, fuel_l=3.18-(t-1500)*8/236,
                   track_wetness=1, declared_wet=False, tow_time_s=0., pit_repair_left_s=0.,
                   pit_optional_repair_left_s=0., pit_sv_flags=16, pit_sv_fuel=27.)
        s.update(changes)
        return self.live._pit_view(s, 8., 5, reserve_laps=.5, pit_loss_s=manual)

    def test_reprice_at_same_finish_only_after_independent_samples(self):
        views = [self.quote(t) for t in range(1500, 1505)]
        self.assertEqual([v['fuel_recommended_l'] for v in views], [35, 35, 35, 34, 34])
        self.assertTrue(all(v.get('finish_service_boundary') and v['finish_crossing_lap']==10 for v in views))
        self.assertEqual(views[-1]['pit_entry_fuel_samples'], 3)
        self.assertEqual(views[-1]['fuel_reserve_l'], 4.)
        self.assertEqual(views[-1]['fuel_next_stop_l'], views[-1]['fuel_to_add_l'])
        self.assertAlmostEqual(views[-1]['pit_fuel_flow_s'], 34/2.5)
        self.assertEqual(views[-1]['fuel_finish_shortfall_l'], views[0]['fuel_finish_shortfall_l'])
        self.live.race_profile_key = None
        ordinary = self.quote(1504)
        self.assertEqual(ordinary['fuel_recommended_l'], 35)
        self.assertEqual(views[-1]['fuel_goal_save_pct'], ordinary['fuel_goal_save_pct'])
        self.assertEqual(views[-1]['fuel_evidence']['additional_range'], [33.942, 33.942])

    def test_same_scoring_poll_missing_samples_and_late_approach_are_not_confirmation(self):
        for _ in range(8):
            self.assertEqual(self.quote(1500)['fuel_recommended_l'], 35)
        self.score(1501)
        self.score(1502)
        for t in (1503, 1504, 1505):
            self.assertEqual(self.quote(t)['fuel_recommended_l'], 35)
        self.assertEqual(self.quote(1506)['fuel_recommended_l'], 34)
        self.assertEqual(self.quote(1507, declared_wet=True)['fuel_recommended_l'], 35)
        self.assertIsNone(self.wall.entry_order)
        for t in range(1508, 1519):
            self.quote(t, track_wetness=2)
        for t in range(1519, 1529):
            v = self.quote(t)
            self.assertTrue(v['finish_service_boundary'])
            self.assertEqual(v['fuel_recommended_l'], 35)

    def test_no_discount_for_manual_price_unstable_inputs_wheels_or_damage(self):
        for t, kwargs in enumerate((dict(manual=41.), dict(track_wetness=None), dict(declared_wet=None),
                dict(pit_optional_repair_left_s=5.), dict(pit_repair_left_s=2.), dict(pit_sv_flags=31),
                dict(pit_sv_flags=0), dict(session_flags=8), dict(speed_mps=3.), dict(tow_time_s=2.)), 1500):
            with self.subTest(kwargs=kwargs):
                self.assertNotIn('pit_entry_fuel_samples', self.quote(t, **kwargs))
                self.assertIsNone(self.wall.entry_order)
        self.wall.field_timing.entry = .992
        self.assertEqual(self.quote(1510)['fuel_recommended_l'], 35)
        self.assertIsNone(self.wall.entry_order)
        self.wall.field_timing.entry = .9898
        self.wall.fuel_profile.laps.pop()
        self.wall.fuel_profile.laps.pop()
        self.wall.fuel_profile.laps.append(None)
        self.assertEqual(self.quote(1511)['fuel_recommended_l'], 35)
        self.assertIsNone(self.wall.entry_order)

    def test_a_withdrawn_reduction_is_not_reissued_on_the_same_approach(self):
        orders = [self.quote(t, track_wetness=None if t in (1506, 1516) else 1)['fuel_recommended_l']
                  for t in range(1500, 1521)]
        self.assertEqual(orders, [35]*3 + [34]*3 + [35]*15)
        self.wall.reset()
        self.assertIsNone(self.wall.discounted_approach)

    def test_penalty_or_repair_flags_never_start_a_reduction(self):
        for t, flag in enumerate((0x2, 0x10000, 0x20000, 0x100000)*3, 1500):
            self.assertEqual(self.quote(t, session_flags=flag)['fuel_recommended_l'], 35)
            self.assertIsNone(self.wall.entry_order)
        for t in range(1512, 1516):
            self.score(t)
            self.wall.race['flags'] = 0x10
            self.assertEqual(self.quote(t)['fuel_recommended_l'], 35)
            self.assertIsNone(self.wall.entry_order)

    def test_an_intervening_personal_flag_cancels_only_the_optional_reduction(self):
        for t in range(1500, 1505):
            self.quote(t)
        revision = self.wall.fuel_revision
        old = sample(1504.2, 5.87, session_flags=0, tow_time_s=0., pit_sv_flags=16, pit_sv_fuel=34.)
        self.live._check_fuel_transition(old, dict(old, session_time=1504.23, session_flags=0x40000))
        self.assertTrue(self.wall.entry_order[3])
        pulse = dict(old, session_time=1504.26, session_flags=0x10000)
        self.live._check_fuel_transition(old, pulse)
        self.live._check_fuel_transition(pulse, dict(old, session_time=1504.29))
        self.assertIsNone(self.wall.entry_order)
        self.assertEqual(self.wall.fuel_revision, revision)
        self.assertEqual([self.quote(t)['fuel_recommended_l'] for t in range(1505, 1511)], [35]*6)

    def test_same_clock_correction_with_a_flag_forgets_partial_confirmation(self):
        self.quote(1500)
        old = sample(1500., 5.86, session_flags=0, tow_time_s=0., pit_sv_flags=16, pit_sv_fuel=27.)
        revision = self.wall.fuel_revision
        for i, flag in enumerate((0x2, 0x10000, 0x20000, 0x80000, 0x100000, 0x200000)):
            self.quote(1500+i)
            self.assertIsNotNone(self.wall.entry_order)
            self.live._check_fuel_revision(old, dict(old, session_flags=flag), None)
            self.assertIsNone(self.wall.entry_order)
        self.assertEqual(self.wall.fuel_revision, revision)

    def test_a_single_field_pass_cannot_authorize_the_reduction(self):
        self.live.pit_knowledge.data['tracks'].clear()
        for t in range(1500, 1506):
            self.wall.field_timing.count = 1 if t < 1503 else 2
            v = self.quote(t, session_flags=0x10040000)
            self.assertEqual(v['pit_transit_source'], 'FIELD_TIMING')
            self.assertEqual(v['fuel_recommended_l'], 35)
            self.assertIsNone(self.wall.entry_order)
        self.wall.field_timing.count = 3
        orders = [self.quote(t, session_flags=0x10040000)['fuel_recommended_l'] for t in range(1506, 1510)]
        self.assertEqual(orders, [35, 35, 35, 34])

    def test_optional_failure_keeps_the_actual_priced_order_and_wait(self):
        for t in range(1500, 1504):
            v = self.quote(t)
        self.assertEqual(v['fuel_recommended_l'], 34)
        with patch.object(self.live.pit_knowledge, 'entry_fuel', side_effect=ValueError), self.assertLogs('iRacingLive'):
            v = self.quote(1504)
        self.assertEqual(v['fuel_recommended_l'], 35)
        self.assertTrue(v['finish_service_boundary'])
        self.assertEqual(v['pit_loss_s'], 42.2)
        self.assertIsNone(self.wall.entry_order)
        self.assertEqual(self.quote(1505)['fuel_recommended_l'], 35)

    def test_repricing_must_retain_the_leader_lap_and_the_longer_order(self):
        price = self.live._with_service
        for i, change in enumerate((dict(finish_leader_idx=2), dict(finish_service_boundary=False),
                dict(finish_crossing_lap=9), dict(finish_may_extend=True), dict(fuel_recommended_l=33),
                dict(fuel_spare_l=1.), dict(fuel_next_stop_full=True), dict(fuel_reserve_l=3.))):
            def broken(*args, **kwargs):
                v, facts = price(*args, **kwargs)
                if kwargs.get('require_price'):
                    self.assertEqual(v['fuel_recommended_l'], 34)
                    v = dict(v, **change)
                return v, facts
            with self.subTest(change=change), patch.object(self.live, '_with_service', side_effect=broken) as seen:
                self.assertEqual(self.quote(1500+i)['fuel_recommended_l'], 35)
                self.assertEqual(seen.call_count, 2)
                self.assertIsNone(self.wall.entry_order)
                self.assertFalse(self.live._briefed.get('pit_entry_failed'))
