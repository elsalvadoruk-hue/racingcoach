"""LMU unlocated yellow speech must not replace measured personal warnings."""
import unittest

from race_radio import RaceRadio


def sample(at=0., flags=0, **changes):
    return dict(session_time=at, session_num=0, session_state=4,
                session_flags=flags, on_track=True, is_replay=False,
                on_pit_road=False, car_left_right=1, speed_mps=50.,
                brake=0., throttle=1., steering_rad=0., lap_number=4,
                lap_completed=3, lap_last_s=100., lap_best_s=99.,
                class_position=2, incidents=0, fuel_l=30., **changes)


def metadata(game=None, at=0., others=()):
    own = dict(idx=0, class_id=1, lap_completed=3,
               distance_pct=.2 + at * .01, last_lap_s=100.,
               track_surface=3, on_pit_road=False)
    result = dict(session_type='Race', sample_time=at, player_idx=0, cars=[own, *others])
    if game is not None:
        result['game'] = game
    return result


def stopped(idx=1, pct=.26, surface=3, **changes):
    return dict(idx=idx, class_id=1, lap_completed=3, distance_pct=pct,
                last_lap_s=100., track_surface=surface,
                on_pit_road=False, **changes)


class LmuYellowScopeTests(unittest.TestCase):
    def keys(self, radio, at):
        return [event['key'] for event in radio.view(at)['events']]

    def ingest(self, radio, at=0., flags=0, game='lmu', run='run',
               meta=True, source=True, **changes):
        point = sample(at, flags)
        point.update(changes)
        options = {'game': game} if source else {}
        radio.ingest(point, run, at, metadata(game, at) if meta else None, **options)
        return point

    def test_unlocated_lmu_yellow_does_not_emit_or_change_raw_flags(self):
        for flags in (0x8, 0x100, 0x108):
            with self.subTest(flags=flags):
                radio = RaceRadio()
                point = self.ingest(radio, flags=flags)
                self.assertNotIn('yellow', self.keys(radio, 0.))
                self.assertEqual(point['session_flags'], flags)
                self.assertEqual(radio.latest['session_flags'], flags)
                self.assertNotIn('yellow', radio.sent)
                self.assertNotIn('yellow', radio.variant_counts)

    def test_direct_emit_cannot_bypass_the_lmu_policy(self):
        radio = RaceRadio()
        self.ingest(radio, flags=0x8)
        self.assertIsNone(radio.emit('yellow', 0., priority=2,
                                     condition=('flag', 0x8), cooldown=0))
        self.assertNotIn('yellow', radio.sent)

    def test_explicit_metadata_also_establishes_the_source_game(self):
        radio = RaceRadio()
        self.ingest(radio, flags=0x8, source=False)
        self.assertNotIn('yellow', self.keys(radio, 0.))

    def test_source_game_wins_over_inconsistent_metadata(self):
        radio = RaceRadio()
        radio.ingest(sample(flags=0x8), 'run', 0., metadata('iracing'), game='lmu')
        self.assertNotIn('yellow', self.keys(radio, 0.))

    def test_same_run_gap_without_metadata_cannot_restore_generic_yellow(self):
        radio = RaceRadio()
        self.ingest(radio)
        for at in (1., 4., 35.):
            point = sample(at, 0x8)
            radio.ingest(point, 'run', at)
            self.assertNotIn('yellow', self.keys(radio, at))
            self.assertIsNone(radio.emit('yellow', at, cooldown=0))

    def test_same_run_explicit_reset_retains_the_source_game(self):
        radio = RaceRadio()
        self.ingest(radio)
        radio.reset(keep_run=True)
        radio.ingest(sample(.1, 0x8), 'run', .1)
        self.assertNotIn('yellow', self.keys(radio, .1))

    def test_new_run_and_actual_game_switch_restore_iracing_local_warning(self):
        for next_run in ('run', 'another-run'):
            with self.subTest(run=next_run):
                radio = RaceRadio()
                self.ingest(radio, flags=0x8)
                self.ingest(radio, .1, 0x8, game='iracing', run=next_run)
                self.assertIn('yellow', self.keys(radio, .1))
                self.ingest(radio, .2, 0x8, game='lmu', run=next_run)
                self.assertNotIn('yellow', self.keys(radio, .2))

    def test_metadata_game_switch_clears_the_previous_scope(self):
        radio = RaceRadio()
        self.ingest(radio, flags=0x8, source=False)
        self.ingest(radio, .1, 0x8, game='iracing', source=False)
        self.assertIn('yellow', self.keys(radio, .1))

    def test_unknown_legacy_game_keeps_existing_local_yellow_behavior(self):
        radio = RaceRadio()
        radio.ingest(sample(flags=0x8), 'run', 0., metadata())
        self.assertIn('yellow', self.keys(radio, 0.))

    def test_pending_yellow_cannot_survive_late_lmu_provenance(self):
        radio = RaceRadio()
        radio.ingest(sample(flags=0x8), 'run', 0., metadata())
        old = next(event for event in radio.pending if event['key'] == 'yellow')
        self.assertIsNotNone(radio.get(old['id'], 0.))
        self.ingest(radio, .1, 0x8)
        self.assertFalse(radio.valid(old, .1))
        self.assertIsNone(radio.get(old['id'], .1))
        self.assertNotIn('yellow', self.keys(radio, .1))

    def test_full_course_caution_and_red_keep_emergency_priority(self):
        for flags, key in ((0xC108, 'caution'), (0x18, 'red')):
            with self.subTest(key=key):
                radio = RaceRadio()
                self.ingest(radio, flags=flags, brake=1., workload_in_s=0.)
                events = radio.view(0.)['events']
                event = next(event for event in events if event['key'] == key)
                self.assertGreaterEqual(event['priority'], 2)
                self.assertNotIn('speech_required_s', event)
                self.assertNotIn('yellow', [event['key'] for event in events])

    def test_pit_grid_and_slow_motion_do_not_restore_generic_lmu_yellow(self):
        for changes in ({'on_pit_road': True}, {'session_state': 3}, {'speed_mps': .2}):
            with self.subTest(changes=changes):
                radio = RaceRadio()
                self.ingest(radio, flags=0x8, **changes)
                self.assertNotIn('yellow', self.keys(radio, 0.))

    def test_stopped_and_off_track_ahead_are_still_announced(self):
        for surface, expected in ((3, 'hazard_slow_ahead'), (0, 'hazard_off_ahead')):
            with self.subTest(surface=surface):
                radio = RaceRadio()
                for index, at in enumerate((0., .45)):
                    point = sample(at, 0x8)
                    point['distance_pct'] = .2 + index * .01
                    race = metadata('lmu', float(index), [stopped(surface=surface)])
                    radio.ingest(point, 'run', at, race, game='lmu')
                events = radio.view(.45)['events']
                self.assertIn(expected, [event['key'] for event in events])
                self.assertNotIn('yellow', [event['key'] for event in events])
                self.assertGreaterEqual(next(event for event in events if event['key'] == expected)['priority'], 2)

    def test_ahead_warning_withdraws_when_the_hazard_clears(self):
        radio = RaceRadio()
        for index, at in enumerate((0., .45)):
            radio.ingest(sample(at, 0x8), 'run', at,
                         metadata('lmu', float(index), [stopped()]), game='lmu')
        hazard = next(event for event in radio.pending if event['key'] == 'hazard_slow_ahead')
        radio.ingest(sample(.9, 0x8), 'run', .9, metadata('lmu', 2.), game='lmu')
        self.assertIsNone(radio.get(hazard['id'], .9))

    def test_behind_far_away_and_pit_vehicles_do_not_create_an_ahead_warning(self):
        for car in (stopped(pct=.15), stopped(pct=.6),
                    {**stopped(), 'on_pit_road': True}):
            with self.subTest(car=car):
                radio = RaceRadio()
                for index, at in enumerate((0., .45)):
                    radio.ingest(sample(at, 0x8), 'run', at,
                                 metadata('lmu', float(index), [car]), game='lmu')
                self.assertFalse(any(key.startswith('hazard_') or key == 'yellow'
                                     for key in self.keys(radio, .45)))


if __name__ == '__main__':
    unittest.main()
