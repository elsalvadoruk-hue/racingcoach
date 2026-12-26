"""Regressions from log001-005; synthetic inputs, never the driver's data."""
from types import SimpleNamespace
import unittest
import numpy as np
from race_radio import RaceRadio
from lmu_ibt import LmuIbtReader


def sample(**changes):
    return dict(session_time=10., on_track=True, is_replay=False, on_pit_road=False,
                session_state=4, session_flags=0, speed_mps=30., brake=0.,
                throttle=.9, steering_rad=0., **changes)


class StartSessionTests(unittest.TestCase):
    def flag(self, kind, flag):
        radio = RaceRadio()
        radio.ingest(sample(), 'run', 10., {'session_type': kind})
        radio.ingest({**sample(), 'session_time': 10.1, 'session_flags': flag},
                     'run', 10.1, {'session_type': kind})
        return radio

    def test_start_flags_only_belong_to_races(self):
        for kind in ('Offline Testing', 'Practice', 'Warmup', '', 'Lone Qualify', 'Open Qualify', 'Race'):
            for key, flag in (('one_to_green', 0x200), ('start_ready', 0x20000000), ('start_set', 0x40000000)):
                with self.subTest(kind=kind, key=key):
                    radio = self.flag(kind, flag)
                    self.assertEqual(key in [e['key'] for e in radio.view(10.1)['events']], kind == 'Race')

    def test_safety_flags_and_race_restart_are_kept(self):
        for kind in ('Offline Testing', 'Practice', 'Race'):
            radio = self.flag(kind, 0x8 | 0x10000 | 0x200)
            keys = {e['key'] for e in radio.view(10.1)['events']}
            self.assertTrue({'yellow', 'black'} <= keys)
            self.assertEqual('one_to_green' in keys, kind == 'Race')

    def test_queued_start_is_invalid_after_session_metadata_changes(self):
        radio = self.flag('Race', 0x200)
        event = next(e for e in radio.pending if e['key'] == 'one_to_green')
        radio.metadata['session_type'] = 'Practice'
        self.assertFalse(radio.valid(event, 10.1))

    def test_state_transition_without_green_is_race_only(self):
        for kind in ('Offline Testing', 'Practice', 'Race'):
            radio = RaceRadio()
            radio.ingest({**sample(), 'session_state': 3}, 'run', 10., {'session_type': kind})
            said = lambda: 'race_started' in [e['key'] for e in radio.pending]
            for tick in range(20):
                now = 10.1 + tick / 10
                radio.ingest({**sample(), 'session_time': now}, 'run', now, {'session_type': kind})
                self.assertFalse(said())                 # a green may still follow
            radio.ingest({**sample(), 'session_time': 12.2}, 'run', 12.2, {'session_type': kind})
            self.assertEqual(said(), kind == 'Race')

    def test_the_green_replaces_the_start_notice(self):
        # Every recorded start: the race state first, the green up to .2 s later.
        for wait in (0., .1, 1.9):
            with self.subTest(wait=wait):
                radio, keys = RaceRadio(), set()
                radio.ingest({**sample(), 'session_state': 3}, 'run', 10., {'session_type': 'Race'})
                for tick in range(60):
                    now = 10.1 + tick / 10
                    flags = 0x4 if wait <= tick / 10 < wait + 1 else 0
                    radio.ingest({**sample(), 'session_flags': flags, 'session_time': now}, 'run', now, {'session_type': 'Race'})
                    keys |= {e['key'] for e in radio.pending}
                self.assertIn('green', keys)
                self.assertNotIn('race_started', keys)

    def test_a_late_green_withdraws_a_waiting_start_notice(self):
        radio = RaceRadio()
        radio.ingest({**sample(), 'session_state': 3}, 'run', 10., {'session_type': 'Race'})
        for tick in range(23):
            now = 10.1 + tick / 10
            radio.ingest({**sample(), 'session_flags': 0x4 if tick == 22 else 0, 'session_time': now}, 'run', now, {'session_type': 'Race'})
            if tick == 21:
                self.assertIn('race_started', [e['key'] for e in radio.view(now)['events']])
        keys = [e['key'] for e in radio.view(now)['events']]
        self.assertIn('green', keys)
        self.assertNotIn('race_started', keys)
        radio.ingest({**sample(), 'session_time': 13.}, 'run', 13., {'session_type': 'Race'})
        self.assertNotIn('race_started', [e['key'] for e in radio.view(13.)['events']])   # gone for good

    def test_the_start_notice_is_dropped_when_the_race_state_goes_back(self):
        radio = RaceRadio()
        for now, state in ((10., 3), (10.1, 4), (11., 3), (12.5, 3), (13., 3)):
            radio.ingest({**sample(), 'session_state': state, 'session_time': now}, 'run', now, {'session_type': 'Race'})
        self.assertNotIn('race_started', [e['key'] for e in radio.pending])
        for tick in range(23):
            radio.ingest({**sample(), 'session_time': 13.1 + tick / 10}, 'run', 13.1 + tick / 10, {'session_type': 'Race'})
        self.assertIn('race_started', [e['key'] for e in radio.pending])
        radio.ingest({**sample(), 'session_state': 3, 'session_time': 15.4}, 'run', 15.4, {'session_type': 'Race'})
        self.assertNotIn('race_started', [e['key'] for e in radio.pending])

    def test_a_start_notice_that_was_already_sounding_is_not_said_again(self):
        # The page's word that it began can arrive after the race state went back.
        for heard in (None, 'started', 'completed'):
            with self.subTest(heard=heard):
                radio = RaceRadio()
                def run(first, count, state):
                    for tick in range(count):
                        now = round(first + tick / 10, 1)
                        radio.ingest({**sample(), 'session_state': state, 'session_time': now}, 'run', now, {'session_type': 'Race'})
                run(10., 1, 3)
                run(10.1, 22, 4)
                event = next(e for e in radio.pending if e['key'] == 'race_started')
                run(12.3, 3, 3)
                self.assertNotIn('race_started', [e['key'] for e in radio.pending])
                if heard:
                    radio.delivery(event['id'], heard, now=12.5)
                run(12.6, 3, 3)
                run(12.9, 23, 4)
                self.assertEqual('race_started' in [e['key'] for e in radio.pending], not heard)

    def test_a_start_notice_queued_again_is_withdrawn_once_the_first_was_heard(self):
        radio = RaceRadio()
        def run(first, count, state):
            for tick in range(count):
                now = round(first + tick / 10, 1)
                radio.ingest({**sample(), 'session_state': state, 'session_time': now}, 'run', now, {'session_type': 'Race'})
        run(10., 1, 3)
        run(10.1, 22, 4)
        first = next(e for e in radio.pending if e['key'] == 'race_started')
        run(12.3, 3, 3)
        run(12.6, 23, 4)
        self.assertIn('race_started', [e['key'] for e in radio.pending])
        radio.delivery(first['id'], 'completed', now=14.9)
        self.assertNotIn('race_started', [e['key'] for e in radio.pending])


class TrackLengthTests(unittest.TestCase):
    def test_partial_distance_is_not_a_track_length(self):
        for maximum in (2496.6, 3109.4, 4441.2):
            distance = (np.arange(100.), np.linspace(0., maximum, 100))
            self.assertIsNone(LmuIbtReader._track_length(SimpleNamespace(laps=[]), distance))

    def test_only_finite_positive_complete_lap_measurements_confirm_length(self):
        laps = [SimpleNamespace(status=status, distance_m=value) for status, value in (
            ('VALIDITY_UNKNOWN', 5000.), ('VALIDITY_UNKNOWN', 5002.),
            ('VALIDITY_UNKNOWN', float('nan')), ('VALIDITY_UNKNOWN', -3.),
            ('INCOMPLETE', 1200.), ('DISTANCE_DISCONTINUITY', 9000.))]
        self.assertEqual(LmuIbtReader._track_length(SimpleNamespace(laps=laps), None), 5001.)

    def test_unknown_length_preserves_native_distance_without_invented_wrap(self):
        axis = np.arange(4.)
        distance = np.array([1200., 1300., 0., 100.])
        result = LmuIbtReader._lap_distance(axis, (axis, distance), None)
        np.testing.assert_array_equal(result, distance)
