"""A silent pass can have a pending clear while the road already looks empty."""
import unittest

from live_telemetry import LiveTelemetry
from spotter import Spotter
from voice_coach import compact_spotter_frame


DRIVING = dict(on_track=True, is_replay=False, on_pit_road=False, session_state=4,
               session_num=0, session_flags=0, lap_number=4, speed_mps=50.,
               brake=0., throttle=1., steering_rad=0.)


class CloseClearPriorityTests(unittest.TestCase):
    def setUp(self):
        self.live = LiveTelemetry(clock=lambda: self.now)
        self.addCleanup(self.live.driving_learning.close)

    def frame(self, now, side, gap=None, after=0):
        self.now = now
        pct = .2 + now / 100
        sample = dict(DRIVING, session_time=now, distance_pct=pct, car_left_right=side,
                      side_relative_mps=-3. if side != 1 else None)
        race = None
        if gap is not None:
            car = dict(class_id=1, lap_completed=3, last_lap_s=100., track_surface=3, on_pit_road=False)
            race = dict(session_type='Race', player_idx=0, sample_time=now,
                        cars=[dict(car, idx=0, distance_pct=pct), dict(car, idx=1, distance_pct=pct - gap / 100)])
        self.live.ingest({'game': 'iracing', 'track_id': '9', 'car_id': '7'}, sample, race)
        return compact_spotter_frame(self.live.spotter_status(after=after))

    @staticmethod
    def close(frame):
        return [event for event in frame['radio']['events'] if event['key'] == 'close_behind']

    def test_silent_pass_keeps_the_same_close_event_and_deadline_through_clear(self):
        self.frame(10., 2, .9)
        self.frame(10.4, 2)
        candidate = self.frame(10.45, 1, .4)
        self.assertFalse(candidate['occupied'])
        close, = self.close(candidate)
        self.assertEqual(close['expires_in_ms'], 2000)
        self.assertTrue(candidate.get('clear_pending'))
        self.assertTrue(self.frame(10.59, 1)['clear_pending'])
        clear = self.frame(10.60, 1)
        self.assertEqual([e['key'] for e in clear['events']], ['clear_left'])
        self.assertEqual(clear['events'][0]['expires_in_ms'], 600)
        self.assertFalse(clear['clear_pending'])
        later = self.frame(10.95, 1, .4, after=clear['serial'])
        self.assertEqual(later['events'], [])
        self.assertEqual([(e['id'], e['expires_in_ms']) for e in self.close(later)], [(close['id'], 1500)])
        self.assertEqual(self.close(self.frame(11.45, 1, 1.2)), [])

    def test_only_a_live_enabled_clear_candidate_holds_the_start(self):
        for side, relative, pending in [(2, -3., True), (3, -3., True), (4, 0., True), (1, 0., False)]:
            with self.subTest(side=side):
                spotter = Spotter()
                spotter.clear_delay = .5
                for at, raw in [(0., side), (.4, side), (.45, 1), (.85, 1)]:
                    spotter.ingest(dict(DRIVING, car_left_right=raw, side_relative_mps=relative), 'run', at)
                self.assertIs(spotter.view(.85).get('clear_pending'), pending)
                self.assertFalse(spotter.view(.85, connected=False)['clear_pending'])
                self.assertFalse(spotter.view(1.36)['clear_pending'])
                for disabled in ('clear', 'overlap'):
                    spotter.alerts = {disabled: False}
                    self.assertFalse(spotter.view(.85)['clear_pending'])
                spotter.alerts = {}
                spotter.ingest(dict(DRIVING, car_left_right=1), 'new', .9)
                self.assertFalse(spotter.view(.9)['clear_pending'])
