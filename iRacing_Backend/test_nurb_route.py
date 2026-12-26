import unittest

from nurb_route import NurbRoute


def approach(lap=1, pit=False, dt=.1, wet=1):
    # Offset by half a sample so both the gate and the line need interpolation.
    for i in range(502):
        pct = .8999 + .0002*i
        yield dict(session_time=lap*500 + i*dt, distance_pct=pct % 1,
                   lap_completed=lap + int(pct >= 1), track_wetness=wet,
                   track_surface=2 if pit and pct >= .995 else 3,
                   on_pit_road=pit and pct >= .997, on_track=True, is_replay=False,
                   session_flags=0x10040000, session_state=4, speed_mps=48.,
                   tow_time_s=0., incidents=0, fuel_l=3., pit_sv_flags=16)


def stop(last):
    for i in range(1, 21):
        yield dict(last, session_time=last['session_time'] + i*.1, speed_mps=.01,
                   fuel_l=3+i*.08, track_surface=1)
    yield dict(last, session_time=last['session_time']+2.1, speed_mps=15.,
               on_pit_road=False, fuel_l=4.6, distance_pct=.00016)


def feed(route, samples):
    for s in samples:
        route.observe(s)


class NurbRouteTests(unittest.TestCase):
    def test_corrected_frame_revokes_only_its_own_approach_or_exit(self):
        from live_telemetry import LiveTelemetry
        identity = dict(game='iracing', session_id='1', subsession_id='1', track_id='262', car_id='sim')
        pit = list(approach(3, True, .12))
        for frames, index, change in ((list(approach(2)), 200, dict(session_flags=8)),
                                      (list(approach(2)), 200, dict(speed_mps=0.)),
                                      (pit+list(stop(pit[-1])), len(pit)+5, dict(speed_mps=4.)),
                                      (list(approach(2)), 501, dict(tow_time_s=10.)),
                                      (pit+list(stop(pit[-1])), len(pit)+20, dict(on_pit_road=True))):
            live = LiveTelemetry(clock=lambda: 1000.)
            for run in (list(approach()), frames):
                for i, s in enumerate(run):
                    s = dict(s, lap_number=s['lap_completed']+1, session_num=0, session_tick=1000+i)
                    live.ingest(identity, s, None)
                    if run is frames and i == index:
                        live.ingest(identity, dict(s, **change), None)
                        live.ingest(identity, dict(s, **change), None)
            est = live.pit_wall.nurb_route.estimate(.94, 1)
            self.assertEqual((est['laps'], est['visits']), (1, 0))

    def test_interpolates_before_braking_and_line_without_learning_on_query(self):
        route = NurbRoute()
        feed(route, approach())
        for pct in (.9, .923456, .94, .985, .99):
            est = route.estimate(pct, 1)
            self.assertAlmostEqual(est['road_s'], (1-pct)*500)
            self.assertIsNone(est['pit_s'])
            self.assertIsNone(est['fast_pit_s'])
            self.assertEqual(est['laps'], 1)
            est.clear()
            self.assertEqual(route.estimate(pct, 1)['laps'], 1)
        for pct, wet in ((.899, 1), (.999, 1), (.94, 2), (.94, None), (.94, True),
                         (float('nan'), 1), (None, 1), (.94, 0)):
            self.assertIsNone(route.estimate(pct, wet))

    def test_selection_bit_is_not_entry_and_line_precedes_confirmed_refuel(self):
        route = NurbRoute()
        feed(route, approach())
        frames = list(approach(2, True, .12))
        feed(route, frames)
        self.assertEqual(route.estimate(.94, 1)['visits'], 0)
        feed(route, stop(frames[-1]))
        feed(route, frames)
        feed(route, stop(frames[-1]))
        feed(route, approach(3, dt=.08))
        result = route.estimate(.94, 1)
        self.assertEqual((result['visits'], result['laps']), (1, 2))
        for field, value in dict(pit_s=36, fast_pit_s=36, road_s=27, fast_road_s=24).items():
            self.assertAlmostEqual(result[field], value)

    def test_invalid_transition_discards_whole_approach(self):
        samples = list(approach())
        for change in (dict(tow_time_s=1), dict(is_replay=True), dict(on_track=False),
                       dict(track_surface=0), dict(session_flags=8), dict(session_flags=0x4000),
                       dict(session_state=5), dict(distance_pct=.91), dict(distance_pct=.98),
                       dict(session_time=540), dict(session_time=519.9), dict(incidents=1),
                       dict(track_wetness=2), dict(speed_mps=-1), dict(fuel_l=4.),
                       dict(lap_completed=2), dict(pit_repair_left_s=3), dict(session_flags=None)):
            with self.subTest(change=change):
                route = NurbRoute()
                feed(route, samples[:200])
                route.observe(dict(samples[200], **change))
                feed(route, samples[201:])
                self.assertIsNone(route.estimate(.94, 1))

    def test_no_partial_wrap_or_ambiguous_pit_sequence(self):
        samples = list(approach(pit=True))
        service = list(stop(samples[-1]))
        for other in (samples[15:], samples[:-1]+[dict(samples[-1], lap_completed=1)],
                      [dict(s, on_pit_road=False) for s in samples],
                      samples[:495]+[dict(samples[495], fuel_l=4.)]+samples[496:]):
            route = NurbRoute()
            feed(route, other + service)
            self.assertIsNone(route.estimate(.94, 1))
        for change in (dict(tow_time_s=2), dict(is_replay=True), dict(track_wetness=2),
                       dict(speed_mps=4.), dict(track_surface=2), dict(fuel_l=50.)):
            route = NurbRoute()
            feed(route, samples + [dict(service[0], **change)] + service[1:])
            self.assertIsNone(route.estimate(.94, 1))
        route = NurbRoute()
        feed(route, samples + [dict(s, fuel_l=3.) for s in service])
        self.assertIsNone(route.estimate(.94, 1))

    def test_duplicates_and_bounded_history(self):
        route = NurbRoute()
        for lap in range(1, 36):
            for s in approach(lap):
                route.observe(s)
                route.observe(s)
        self.assertEqual(route.estimate(.94, 1)['laps'], 32)
