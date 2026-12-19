"""A long HUD history must not retain every raw telemetry channel."""
from collections import deque
import unittest
import weakref
from unittest.mock import patch

from live_telemetry import LiveTelemetry
from overlay_diagnostics import CornerDiagnostics
from overlay_reference import AlignedReference
from scripts.capture_slip_source import BufferDrain, make_collector
from test_overlay_diagnostics import fixture
from test_overlay_reference import Lap


class LiveHistoryTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.
        self.live = LiveTelemetry(clock=lambda: self.now)
        self.addCleanup(self.live.drill.history.close)
        self.addCleanup(self.live.stop)
        self.live.slip_shadow_enabled = False

    def feed(self, tick, *, hz=30, run=1, **changes):
        self.now = 1000. + tick/hz
        row = dict(session_time=tick/hz, session_num=run, lap_number=1, on_track=True,
                   on_pit_road=False, is_replay=False, distance_pct=.39+tick/9000,
                   speed_mps=32., brake=.2, throttle=.8, steering_rad=.1, car_left_right=1,
                   track_temp_c=22., steering_lock_ratio=.4, gear=3, fuel_l=40.,
                   slip_observation=dict(sample_seq=tick, vx_mps=30., reason_codes=[]))
        row.update(changes)
        self.live.ingest({'game': 'iracing', 'car_id': '1'}, row)
        return self.live.samples[-1]

    def test_full_recent_and_slow_reference_graph_survive_compaction(self):
        frames = [self.feed(i) for i in range(991)]
        history = self.live.samples
        self.assertNotIn('slip_observation', history[0])
        self.assertNotIn('slip_observation', history[-602])
        self.assertEqual(history[-601]['slip_observation']['sample_seq'], 390)
        self.assertEqual(len(history), len(frames))
        # A consumer can still hold the previous frame while the reader advances.
        self.assertEqual(frames[0]['slip_observation']['sample_seq'], 0)
        recent = self.live.context()['recent']
        self.assertEqual(recent, frames[390::6])
        self.assertEqual(self.live.status()['buffer_seconds'], 180)
        view = self.live.overlay_state()
        reference = AlignedReference(Lap(), 5000)
        window = reference.window(view)
        self.assertGreater(len(window['current']), 850)
        self.assertEqual(window, reference.window({**view, '_history': tuple(frames)}))
        self.assertEqual(len(view['points']), 481)

    def test_slow_input_keeps_tire_reader_tail_and_resets_on_session_change(self):
        frames = [self.feed(i, hz=2) for i in range(110)]
        self.assertNotIn('slip_observation', self.live.samples[-97])
        self.assertEqual(list(self.live.samples)[-96:], frames[-96:])
        self.assertEqual(self.live.context()['recent'], frames[-41:])
        first = self.feed(0, hz=2, run=2)
        self.assertNotEqual(first['run_id'], frames[-1]['run_id'])
        self.assertEqual(list(self.live.samples), [first])
        self.assertEqual(self.live.overlay_state()['_history'], (first,))

    def test_graph_does_not_keep_compacted_frames_alive_or_cross_a_reset(self):
        class Payload:
            pass

        seed = self.feed(0)
        marker = Payload()
        reference = weakref.ref(marker)
        self.live._append_sample({**seed, 'private_channel': marker})
        del marker
        self.feed(1)
        self.assertEqual(len(self.live.overlay_state()['points']), 3)
        # The HUD can be closed while the reader keeps running.
        for tick in range(2, 730):
            self.now = 1000. + tick/30
            self.live._append_sample({**seed, 'wall_time': self.now, 'session_time': tick/30})
        self.assertNotIn('private_channel', self.live.samples[1])
        self.assertIsNone(reference())
        self.live.overlay_state()
        self.feed(0, run=2)
        self.assertFalse(self.live._overlay_points)
        self.assertEqual(len(self.live.overlay_state()['points']), 1)
        self.live._reset_live('DISCONNECTED')
        self.assertFalse(self.live._overlay_points)

    def test_repeated_overlay_reads_do_not_rescan_recent_history(self):
        class Point(dict):
            lookups = 0
            def get(self, key, default=None):
                if key == 'on_track':
                    Point.lookups += 1
                return super().get(key, default)

        first = self.feed(0)
        for tick in range(1, 480):
            self.now = 1000. + tick/30
            self.live._append_sample(Point(first, wall_time=self.now, session_time=tick/30))
        view = self.live.overlay_state()
        self.assertEqual(len(view['points']), 480)
        view['points'].clear()
        Point.lookups = 0
        self.assertEqual(len(self.live.overlay_state()['points']), 480)
        self.assertLess(Point.lookups, 8)
        self.now += 1
        self.assertFalse(self.live.overlay_state()['connected'])
        self.assertFalse(self.live._overlay_points)

    def test_overlay_follows_clock_wrap_off_track_and_bounded_buffer(self):
        seed = self.feed(0)
        self.live.samples = deque([seed], maxlen=8)
        cases = [(0., {}), (1., {}), (2., {}), (16., {}), (16.1, {}), (15., {}),
                 (16.2, {}), (18., {}), (18.1, {'is_replay': True}), (18.2, {}),
                 (18.3, {'on_track': False}), (18.4, {})]
        cases += [(19.+i/30, {}) for i in range(30)]
        for i, (t, fields) in enumerate(cases):
            self.now = 1000. + t
            self.live._append_sample({**seed, 'session_time': i+1, 'wall_time': self.now, **fields})
            for delay in (0, .25):
                self.now = 1000. + t + delay
                expected = []
                for sample in reversed(self.live.samples):
                    if (sample['wall_time'] < self.now - 16 or sample.get('on_track') is not True
                            or sample.get('is_replay') is not False):
                        break
                    expected.append(sample['session_time'])
                view = self.live.overlay_state()
                self.assertEqual([p['session_time'] for p in view['points']], expected[::-1])

    def test_corner_evidence_and_safety_veto_survive_compaction(self):
        ref, view = fixture()
        for index, point in enumerate(view['_history']):
            self.feed(index, **point)
        for index in range(361, 1050):
            self.feed(index, session_time=100.+index/29., distance_pct=.31+(index-360)/9000)
        retained = list(self.live.samples)[:361]
        self.assertNotIn('slip_observation', retained[-1])
        expected = CornerDiagnostics().build(ref, view)
        self.assertTrue(expected['divergence']['available'])
        self.assertEqual(CornerDiagnostics().build(ref, {**view, '_history': retained}), expected)
        for veto in (dict(session_flags=8), dict(incidents=2), dict(is_replay=True),
                     dict(on_pit_road=True), dict(car_left_right=2), dict(brake=None)):
            with self.subTest(veto=veto):
                unsafe = list(retained)
                unsafe[150] = {**unsafe[150], **veto}
                result = CornerDiagnostics().build(ref, {**view, '_history': unsafe})
                self.assertFalse(any(card['available'] for card in result.values()))

    def test_clock_jump_does_not_expose_partial_voice_samples(self):
        for i in range(721):
            self.feed(i)
        self.now += 240
        self.live.ingest({'game': 'iracing', 'car_id': '1'}, dict(self.live.samples[-1], session_time=25.))
        self.assertIn('slip_observation', self.live.samples[-96])
        self.assertNotIn('slip_observation', self.live.samples[0])
        # After the wall clock is corrected, the raw-only voice API must
        # never return a graph projection as if it were a complete frame.
        self.now = 1010.
        self.live.ingest({'game': 'iracing', 'car_id': '1'}, dict(self.live.samples[-1], session_time=26.))
        recent = self.live.context()['recent']
        self.assertTrue(recent)
        self.assertTrue(all('slip_observation' in sample for sample in recent))

    def test_standalone_diagnostic_drain_keeps_delayed_raw_rows(self):
        with patch('irsdk.IRSDK', side_effect=AssertionError('no live SDK')):
            collector = make_collector()
        self.addCleanup(collector.drill.history.close)
        self.addCleanup(collector.stop)
        collector.clock = lambda: self.now
        collector.slip_shadow_enabled = False
        self.live = collector
        for i in range(110):
            self.feed(i, hz=2)
        rows, _ = BufferDrain().copy(collector)
        self.assertEqual(len(rows), 110)
        self.assertEqual([row['sample']['slip_observation']['sample_seq'] for row in rows], list(range(110)))


if __name__ == '__main__':
    unittest.main()
