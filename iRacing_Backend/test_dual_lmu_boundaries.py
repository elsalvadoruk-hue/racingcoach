import unittest

from race_radio import RaceRadio
from spotter_context import PitBoxGuide


class RadioBoundaryTests(unittest.TestCase):
    def test_pit_distance_uses_native_vehicle_id_range_only_for_lmu(self):
        for game, idx, valid in [('iracing', 127, True), ('iracing', 128, False),
                                 ('lmu', 127, True), ('lmu', 128, True), ('lmu', 65535, True),
                                 ('lmu', 65536, False), ('lmu', -1, False), ('lmu', True, False),
                                 (None, 128, False)]:
            with self.subTest(game=game, idx=idx):
                guide = PitBoxGuide()
                meta = dict(game=game, player_idx=idx, track_length_m=4000, pit_box_pct=.25)
                prev = dict(on_pit_road=False)
                calls = []
                for i in range(8):
                    s = dict(speed_mps=20., on_track=True, is_replay=False, on_pit_road=True,
                             distance_pct=(870 + 5*i) / 4000)
                    call = guide.ingest(s, prev, meta, .25*i)
                    if call is not None:
                        calls.append(call)
                    prev = s
                self.assertEqual(calls, [100] if valid else [])

    def test_pit_hold_signals_are_lmu_only(self):
        for game, blocked in [('lmu', True), ('iracing', False)]:
            for signal in ('sample', 'metadata'):
                with self.subTest(game=game, signal=signal):
                    guide = PitBoxGuide()
                    meta = dict(game=game, player_idx=127, track_length_m=4000, pit_box_pct=.25,
                                position_source='HELD' if signal == 'metadata' else 'OBSERVED')
                    sample = dict(on_track=True, is_replay=False, on_pit_road=True, speed_mps=20.,
                                  distance_pct=.235, lmu_scoring_held=signal == 'sample')
                    guide.ingest(sample, dict(on_pit_road=False), meta, 0.)
                    self.assertEqual(guide.blocked, blocked)

    def test_lmu_pit_box_held_projection_and_normal_scoring(self):
        from lmu_irsdk import LmuIrsdk
        from race_engineer import read_race

        for stall in (False, True):
            sdk = LmuIrsdk(source_factory=lambda: None)
            sdk._car = lambda *_: ('', '')  # No model store.
            radio = RaceRadio()
            radio.pit_box_enabled = True

            # 30 Hz telemetry, 5 Hz scoring. A stalled 940 m anchor loses alignment after 2 s.
            def tick(i, anchor, in_pits=True, origin=0):
                now = 10 + i / 30
                frame = dict(vehicle_id=128, session_key='pit', realtime=True, speed_mps=20.,
                             telemetry_et=now, session_phase=None)
                if anchor is not None:
                    frame.update(scoring_et=10 + anchor / 30, session_phase=5, session_type_code=10,
                                 control_code=0, in_pits=in_pits, track_length_m=4000.,
                                 pit_box_lap_distance_m=1000., lap_distance_m=940 + 20 * (anchor - origin) / 30)
                    frame['scoring_cars'] = [frame.copy()]
                sdk._translate(sdk._hold_scoring(frame), None)
                sample = dict(session_time=now, on_track=sdk['IsOnTrack'], is_replay=sdk['IsReplayPlaying'],
                              speed_mps=sdk['Speed'], distance_pct=sdk['LapDistPct'], on_pit_road=sdk['OnPitRoad'],
                              lmu_scoring_held=sdk['LmuScoringHeld'])
                meta = read_race(sdk, sdk.var_headers_names, 0) if i % 30 == 0 or i == 76 else None
                radio.ingest(sample, 'run', now, meta, game='lmu')
                return {e['key']: e['id'] for e in radio.view(now)['events'] if e['key'].startswith('pit_box_')}

            for i in range(-60, 61):
                anchor = i // 6 * 6
                calls = tick(i, min(anchor, 0) if stall else anchor, i != -60)
            pending = calls['pit_box_20']
            visible = {}
            for i in range(61, 76):
                calls = tick(i, None if stall else i // 6 * 6)
                visible.update(calls)
                if i == 61 and stall:
                    with self.subTest(phase='withdraw'):
                        self.assertIsNone(radio.get(pending, sdk['SessionTime']))
                        self.assertFalse(radio.pit_box.view()['ready'])
            self.assertAlmostEqual(sdk['LapDist'], 990.)
            self.assertIs(sdk['LmuScoringHeld'], stall)
            if not stall:
                self.assertIn('pit_box_10', calls)
                continue
            with self.subTest(phase='held'):
                self.assertEqual(visible, {})
                self.assertNotIn('pit_box_10', [e['key'] for e in radio.pending])
            with self.subTest(phase='recovery'):
                self.assertEqual(tick(76, 76), {})
                self.assertEqual(radio.metadata['position_source'], 'OBSERVED')
                self.assertIsNone(radio.pit_box.distance)
            tick(90, 90, False, origin=90)
            for i in range(91, 166):
                calls = tick(i, i, origin=90)
            self.assertIn('pit_box_10', calls)

    def test_laps_remaining_names_the_source_of_the_count(self):
        for game, expected in [('lmu', '선두 기준'), ('iracing', '내 차량 기준')]:
            with self.subTest(game=game):
                radio = RaceRadio()
                for t, laps in [(0, 6), (.2, 5)]:
                    s = dict(session_time=t, session_state=4, session_flags=4,
                             session_laps_remaining=laps, on_track=True, is_replay=False,
                             on_pit_road=False, track_surface=3, speed_mps=35., car_left_right=1)
                    radio.ingest(s, 'run', t, game=game)
                call = next(e for e in radio.view(.2)['events'] if e['key'] == 'laps_5')
                self.assertIn(expected, call['text'])
