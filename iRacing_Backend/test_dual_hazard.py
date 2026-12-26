"""First timed lap, with 1 Hz scoring and no lap-time reference."""
import unittest

from race_radio import RaceRadio
from spotter_context import HazardWatch


LENGTH = 3933.4
STATION = .93361


def scoring(t, gap, *, travel=0., **changes):
    own = dict(idx=0, class_id=1, distance_pct=STATION - gap / LENGTH,
               lap_completed=1, last_lap_s=-1., track_surface=3, on_pit_road=False)
    rival = dict(own, idx=1, distance_pct=STATION + travel / LENGTH)
    row = dict(game='lmu', track_length_m=LENGTH, session_type='Practice',
               sample_time=t, scoring_sample_time=t, position_source='OBSERVED',
               position_age_s=0., player_idx=0, cars=[own, rival])
    return {**row, **changes}


class FirstLapHazardTests(unittest.TestCase):
    def test_watkins_approach_uses_measured_closing_speed(self):
        watch = HazardWatch()
        for t, gap, expected in [(0, 159, []), (1, 124, [3.5]), (2, 86, [2.3]), (3, 46, [])]:
            watch.ingest(scoring(t, gap), 100 + t)
            self.assertEqual([h['gap_estimate_s'] for h in watch.view(100 + t)], expected)
        self.assertFalse(watch.rates)

    def test_sebring_260m_without_explicit_scoring_clock_needs_observed_positions(self):
        for source in ('OBSERVED', 'EXTRAPOLATED', 'UNKNOWN'):
            watch = HazardWatch()
            for t in (0, 1):
                row = scoring(t, 0, track_length_m=5820.3, position_source=source)
                row.pop('scoring_sample_time')
                row['cars'][0]['distance_pct'] = (4902 - 64*(1-t)) / 5820.3
                row['cars'][1]['distance_pct'] = (4902 + 260) / 5820.3
                watch.ingest(row, t)
            self.assertEqual(bool(watch.view(1)), source == 'OBSERVED')

    def test_start_line_requires_continuous_progress_and_same_player(self):
        for lap, player, expected in [(1, 0, True), (0, 0, False), (1, 2, False)]:
            watch = HazardWatch()
            for t in (0, 1):
                row = scoring(t, 0, player_idx=player if t else 0, session_type='Race')
                row['cars'][0].update(idx=row['player_idx'], lap_completed=lap if t else 0,
                                      distance_pct=.005 if t else .995)
                row['cars'][1]['distance_pct'] = .04
                watch.ingest(row, t)
            self.assertEqual(bool(watch.view(1)), expected)

    def test_projected_lmu_adapter_verge_needs_current_yellow_and_continuous_surface(self):
        from lmu_irsdk import LmuIrsdk
        from race_engineer import read_race

        for mode in ('verge', 'on_track', 'no_yellow', 'old_yellow', 'single', 'pit', 'held',
                     'remote', 'stale', 'moving', 'detached', 'new_slot', 'new_class', 'unknown_class'):
            with self.subTest(mode=mode):
                sdk = LmuIrsdk(source_factory=lambda: None)
                sdk._car = lambda *_: ('', '')  # No model store or live connection.
                watch = HazardWatch()
                for t in (0, 1):
                    own = dict(vehicle_id=0, class_id=7, total_laps=0, overall_position=2,
                               speed_mps=35., lap_distance_m=1000. + 35*t, in_pits=False, control_code=0)
                    rival = dict(own, vehicle_id=2 if mode == 'new_slot' and t else 1,
                                 class_id=None if mode == 'unknown_class' else 8 if mode == 'new_class' and t else 7,
                                 overall_position=1, speed_mps=0., in_pits=mode == 'pit',
                                 control_code=-1 if mode == 'detached' else 1, track_edge_m=6.,
                                 path_lateral_m=0. if mode == 'on_track' or mode == 'single' and not t else 10.,
                                 lap_distance_m=1500. if mode == 'remote' else 1160. + (12*t if mode == 'moving' else 0))
                    yellow = (mode == 'old_yellow') if not t else mode not in ('old_yellow', 'no_yellow', 'on_track')
                    frame = dict(own, scoring_et=10. + t, telemetry_et=10. + t + (.7 if mode == 'stale' else .2),
                                 session_phase=5, session_type_code=10, primary_flag=0, under_yellow=yellow,
                                 scoring_held=mode == 'held', track_length_m=LENGTH, scoring_cars=[own, rival])
                    sdk._translate(frame, None)
                    race = read_race(sdk, sdk.var_headers_names, 0)
                    self.assertIs(type(race['flags']), float)
                    self.assertEqual(race['position_source'], 'HELD' if mode == 'held' else 'EXTRAPOLATED')
                    watch.ingest(race, t)
                expected = {'verge': ['hazard_off_ahead'], 'on_track': ['hazard_slow_ahead']}
                self.assertEqual([h['kind'] for h in watch.view(1)], expected.get(mode, []))
                if mode == 'verge':
                    watch.ingest(dict(race, flags=4.), 1.1)
                    self.assertFalse(watch.view(1.1))

    def test_projected_positions_use_sample_time_but_need_new_scoring(self):
        watch = HazardWatch()
        watch.ingest(scoring(0, 159), 0)
        watch.ingest(scoring(.4, 145, scoring_sample_time=0, position_age_s=.4,
                             position_source='EXTRAPOLATED'), .4)
        self.assertFalse(watch.view(.4))
        watch.ingest(scoring(1, 124, travel=2, scoring_sample_time=.8, position_age_s=.2,
                             position_source='EXTRAPOLATED'), 1)
        self.assertEqual([h['gap_estimate_s'] for h in watch.view(1)], [3.8])
        watch.ingest(scoring(1, 124), 2)
        self.assertFalse(watch.view(2))

    def test_first_lap_only_and_no_evidence_shared_with_paced_path(self):
        for game in ('iracing', None, 'unknown'):
            watch = HazardWatch()
            for t in (0, 1):
                watch.ingest(scoring(t, 159 - 35*t, game=game), t)
            self.assertFalse(watch.view(1))
        for reference in ('last_lap_s', 'class_est_lap_s'):
            watch = HazardWatch()
            for t in range(4):
                row = scoring(t, 210 - 35*t)
                if t >= 2:
                    row['cars'][0][reference] = 100.
                watch.ingest(row, t)
                self.assertEqual(bool(watch.view(t)), t in (1, 3))

    def test_ineligible_or_discontinuous_cars_break_the_pair(self):
        for car, changes in [
            (0, dict(on_pit_road=True)), (0, dict(track_surface=0)), (0, dict(lap_completed=2)),
            (1, dict(on_pit_road=True)), (1, dict(on_pit_road=None)), (1, dict(is_pace_car=True)),
            (1, dict(track_surface=-1)), (1, dict(track_surface=1)), (1, dict(track_surface=0)),
            (1, dict(position=0)), (1, dict(is_spectator=True)), (1, dict(idx=None)),
            (1, dict(is_ghost=True)), (1, dict(idx=2)), (1, dict(class_id=2)),
            (1, dict(distance_pct=None)), (1, dict(lap_completed=None)), (1, dict(lap_completed=3)),
        ]:
            for bad in (0, 1):
                with self.subTest(car=car, changes=changes, bad=bad):
                    watch = HazardWatch()
                    for t in (0, 1):
                        row = scoring(t, 159 - 35*t)
                        if t == bad:
                            row['cars'][car].update(changes)
                        watch.ingest(row, t)
                    self.assertFalse(watch.view(1))

    def test_no_call_for_grid_reverse_teleport_normal_behind_or_remote(self):
        for start, end, travel in [(159, 159, 0), (159, 150, 0), (124, 159, 0),
                                   (310, 124, 0), (159, 124, -1), (159, 124, 10),
                                   (159, 124, 35), (-20, -55, 0), (420, 360, 0)]:
            with self.subTest(start=start, end=end, travel=travel):
                watch = HazardWatch()
                watch.ingest(scoring(0, start), 0)
                watch.ingest(scoring(1, end, travel=travel), 1)
                self.assertFalse(watch.view(1))

    def test_metre_and_closing_time_boundaries(self):
        for start, end, travel, expected in [
            (159, 124, 3, True), (159, 124, 3.1, False), (159, 139, 0, True), (159, 139.1, 0, False),
            (355, 300, 0, True), (355, 300.1, 0, False), (100, 60, 0, True), (100, 59.9, 0, False),
            (275, 250, 0, True), (275, 250.1, 0, False),
        ]:
            with self.subTest(start=start, end=end, travel=travel):
                watch = HazardWatch()
                watch.ingest(scoring(0, start), 0)
                watch.ingest(scoring(1, end, travel=travel), 1)
                self.assertEqual(bool(watch.view(1)), expected)

    def test_unknown_geometry_or_stale_or_changed_scope_requires_fresh_pair(self):
        for changes in [dict(track_length_m=x) for x in (None, -1, 0, float('nan'), 5000)] + [
            dict(scoring_sample_time=None), dict(position_source='HELD'), dict(position_age_s=.6),
            dict(scoring_sample_time=.3), dict(sample_time=None), dict(scoring_sample_time=0),
            dict(track_name='elsewhere'), dict(session_type='Race'), dict(state=3)]:
            with self.subTest(changes=changes):
                watch = HazardWatch()
                watch.ingest(scoring(0, 159), 0)
                watch.ingest(scoring(1, 124, **changes), 1)
                self.assertFalse(watch.view(1))
        watch = HazardWatch()
        watch.ingest(scoring(0, 159), 0, run_id='a')
        watch.ingest(scoring(1, 124), 1, run_id='b')
        self.assertFalse(watch.view(1))
        watch.ingest(scoring(2, 86), 2, run_id='b')
        self.assertTrue(watch.view(2))
        watch.ingest(scoring(2, 86), 3, run_id='b')
        self.assertFalse(watch.view(4))

    def test_duplicate_held_or_lost_cars_revoke_and_do_not_bridge_new_evidence(self):
        for change in ('held', 'pit', 'missing', 'duplicate', 'jump', 'reverse', 'stale'):
            with self.subTest(change=change):
                watch = HazardWatch()
                watch.ingest(scoring(0, 159), 0)
                watch.ingest(scoring(1, 124), 1)
                self.assertTrue(watch.view(1))
                row = scoring(1, 124)
                if change == 'held':
                    row['position_source'] = 'HELD'
                elif change == 'pit':
                    row['cars'][1]['on_pit_road'] = True
                elif change == 'missing':
                    row['cars'].pop()
                elif change == 'duplicate':
                    row['cars'].append(dict(row['cars'][1]))
                elif change == 'jump':
                    row['cars'][1]['distance_pct'] -= .1
                elif change == 'reverse':
                    row.update(sample_time=-1., scoring_sample_time=-1.)
                else:
                    row['sample_time'] += .6
                watch.ingest(row, 1.1)
                self.assertFalse(watch.view(1.1))
                watch.ingest(scoring(2, 86), 2)
                self.assertFalse(watch.view(2))

    def test_radio_priority_yellow_scope_and_revocation(self):
        for surface, flags, expected in [
            (3, 4, 'hazard_slow_ahead'), (3, 12, 'hazard_slow_ahead'), (3, 0x4000, None), (3, 0x10, None),
            (0, 4, None), (0, 0x100, None), (0, 12, 'hazard_off_ahead'), (0, 0x4008, None), (0, 0x18, None),
        ]:
            with self.subTest(surface=surface, flags=flags):
                radio = RaceRadio()
                for i in range(31):
                    t = i / 30
                    sample = dict(session_time=t, session_state=4, session_flags=flags,
                                  on_track=True, is_replay=False, on_pit_road=False,
                                  track_surface=3, speed_mps=35., car_left_right=1,
                                  distance_pct=STATION - (159 - 35*t) / LENGTH)
                    row = scoring(t, 159 - 35*t, flags=float(flags)) if i in (0, 30) else None
                    if row:
                        row['cars'][1]['track_surface'] = surface
                    radio.ingest(sample, 'run', t, row, game='lmu')
                events = {e['key']: e for e in radio.view(1)['events']}
                self.assertNotIn('yellow', events)
                self.assertEqual([k for k in events if k.startswith('hazard_')], [expected] if expected else [])
                if expected:
                    event = events[expected]
                    self.assertEqual(event['priority'], 2)
                    row['position_source'] = 'HELD'
                    radio.ingest(dict(sample, session_time=1.1), 'run', 1.1, row, game='lmu')
                    self.assertIsNone(radio.get(event['id'], 1.1))

class HeldScoringTests(unittest.TestCase):
    def test_held_lmu_positions_cannot_grant_lap_or_corner_clearance(self):
        from spotter_context import lap_traffic_context, comparison_traffic_context
        row = scoring(10., 159.)
        row['cars'] = row['cars'][:1]
        row['cars'][0]['last_lap_s'] = 100.
        row.update(position_source='HELD', position_age_s=.2, scoring_sample_time=9.8)
        self.assertEqual(lap_traffic_context(row, 10.), 'UNKNOWN')
        self.assertEqual(comparison_traffic_context(row, 10., 1), 'UNKNOWN')
        row.update(position_source='EXTRAPOLATED')
        self.assertEqual(lap_traffic_context(row, 10.), 'CLEAR')

    def test_nobody_else_on_track_is_solo_before_the_first_lap_time(self):
        from spotter_context import traffic_context
        row = scoring(10., 159.)
        others, row['cars'] = row['cars'][1:], row['cars'][:1]
        row['cars'][0].update(last_lap_s=-1., class_est_lap_s=None)
        self.assertEqual(traffic_context(row, 10.), 'SOLO')
        row['cars'] += others
        self.assertTrue(others)
        self.assertEqual(traffic_context(row, 10.), 'UNKNOWN')

    @staticmethod
    def send(radio, t, row=None, flags=4, **extra):
        s = dict(session_time=t, session_state=4, session_flags=flags,
                 on_track=True, is_replay=False, on_pit_road=False,
                 track_surface=3, speed_mps=35., car_left_right=1,
                 distance_pct=STATION - (159 - 35*t) / LENGTH)
        radio.ingest({**s, **extra}, 'run', t, row, game='lmu')

    def test_held_between_rows_invalidates_positions_until_new_observation(self):
        from spotter_context import comparison_traffic_context
        radio = RaceRadio()
        for t, held, fresh, expected in [(0, False, True, 'CLEAR'), (.1, True, False, 'UNKNOWN'),
                                         (.2, False, False, 'UNKNOWN'), (.3, False, True, 'CLEAR')]:
            row = scoring(t, 159.)
            row['cars'] = [dict(row['cars'][0], last_lap_s=100.)]
            self.send(radio, t, row if fresh else None, lmu_scoring_held=held)
            with self.subTest(time=t):
                self.assertEqual(radio.view(t)['lap_window']['traffic'], expected)
                self.assertEqual(comparison_traffic_context(radio.metadata, t, 1), expected)

    def test_held_revokes_and_requires_two_new_scoring_points(self):
        radio = RaceRadio()
        for i in range(61):
            t = i / 20
            self.send(radio, t, scoring(t, 175 - 35*t) if i % 20 == 0 else None,
                      lmu_scoring_held=(i == 22))
            events = [e for e in radio.view(t)['events'] if e['key'] == 'hazard_slow_ahead']
            if i == 20:
                old = events[0]['id']
            if i in (22, 40):
                with self.subTest(time=t):
                    self.assertFalse(events)
                    self.assertIsNone(radio.get(old, t))
        self.assertNotEqual(old, events[0]['id'])

    def test_yellow_withdrawal_between_rows_only_revokes_dependent_hazard(self):
        for surface in (0, 3):
            radio = RaceRadio()
            for i in range(21):
                t = i / 20
                row = scoring(t, 159 - 35*t, flags=12)
                row['cars'][1]['track_surface'] = surface
                self.send(radio, t, row if i in (0, 20) else None, flags=12)
            old = next(e['id'] for e in radio.view(1)['events'] if e['key'].startswith('hazard_'))
            for t, flags in [(1.1, 4), (1.2, 12)]:
                self.send(radio, t, flags=flags)
                with self.subTest(surface=surface, time=t):
                    self.assertEqual(bool(radio.get(old, t)), surface == 3)
                    self.assertEqual(bool(radio.view(t)['hazards']), surface == 3)

    def test_expiry_alone_does_not_repeat_the_same_hazard(self):
        for ack in (2.8, 4.2, None):
            radio = RaceRadio()
            ids = set()
            for i in range(101):
                t = i / 20
                row = scoring(t, 285 - 35*t, flags=12)
                row['cars'][1]['track_surface'] = 0
                self.send(radio, t, row if not i % 20 else None, flags=12)
                ids.update(e['id'] for e in radio.view(t)['events'] if e['key'] == 'hazard_off_ahead')
                if t == ack:
                    radio.ack(next(iter(ids)), t)
                if t == 4:
                    self.assertIsNone(radio.get(min(ids), t))
            with self.subTest(ack=ack):
                self.assertEqual(len(ids), 1)

    def test_expired_cooldown_is_specific_to_continuous_evidence(self):
        from unittest.mock import patch
        for replacement in (None, 'epoch', 'car'):
            radio = RaceRadio()
            hazard = dict(kind='hazard_slow_ahead', idx=3, evidence_epoch=11)
            ids = []
            self.send(radio, 0)
            with patch.object(radio.hazard, 'view', return_value=[hazard]):
                for i in range(81):
                    t = i / 5
                    if i == 17 and replacement:
                        hazard['idx' if replacement == 'car' else 'evidence_epoch'] += 1
                    self.send(radio, t)
                    for event in radio.view(t)['events']:
                        if event['key']=='hazard_slow_ahead' and event['id'] not in [x[1] for x in ids]:
                            ids.append((t,event['id']))
            with self.subTest(replacement=replacement):
                self.assertEqual([x[0] for x in ids], [0., 3.4 if replacement else 15.])

    def test_expired_warning_must_not_hide_a_new_nearer_car(self):
        for game in ('iracing', 'lmu'):
            radio = RaceRadio()
            events = {}
            for i in range(161):
                t = i / 20
                sample = dict(session_time=t, session_state=4, session_flags=4, on_track=True,
                              is_replay=False, on_pit_road=False, track_surface=3, speed_mps=39.334,
                              car_left_right=1, distance_pct=.1 + t / 100)
                row = None
                if i % 20 == 0:
                    row = scoring(t, 0, game=game, session_type='Race')
                    row['cars'][0].update(last_lap_s=100., distance_pct=sample['distance_pct'])
                    row['cars'][1].update(distance_pct=.19)
                    if t >= 3:
                        row['cars'].append(dict(row['cars'][1], idx=2, distance_pct=.18))
                radio.ingest(sample, 'run', t, row, game=game)
                for event in radio.view(t)['events']:
                    if event['key'] == 'hazard_slow_ahead':
                        car = radio.get(event['id'], t)['condition'][1][0]
                        events.setdefault(event['id'], (t, car))
            with self.subTest(game=game):
                self.assertEqual(list(events.values()), [(1., 1), (4., 2)])
