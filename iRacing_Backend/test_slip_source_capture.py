"""No SDK connection: explicit fake existing-reader buffers and a fake clock."""
from collections import deque
import json
from pathlib import Path
import tempfile
import threading
import unittest

from scripts.capture_slip_source import BufferDrain, capture, sample_copy


class FakeCollector:
    def __init__(self):
        self.lock = threading.RLock()
        self.identity = dict(game='iracing', car_name='Example car', session_id='123', DriverName='PRIVATE')
        self.run_id = 'run1'
        self.state, self.message = 'CONNECTED', 'sample'
        self.samples = deque(maxlen=5400)
        self.starts = self.stops = 0
        self.append(1.)

    def append(self, stamp):
        self.samples.append(dict(run_id=self.run_id, session_time=stamp, lap_number=1,
                                 on_track=True, on_pit_road=False, is_replay=False,
                                 DriverName='PRIVATE',
                                 slip_observation=dict(source='IRACING_LIVE', supported=True,
                                                       received_monotonic_s=stamp, sample_seq=int(stamp*60),
                                                       vx_mps=30., body_beta_deg=1., reason_codes=[],
                                                       channel_units={'VelocityX':'m/s'}, unit_counts={'VelocityX':1},
                                                       extra_private='PRIVATE')))

    def start(self):
        self.starts += 1

    def stop(self):
        self.stops += 1


class Clock:
    now = 0.
    def __call__(self):
        return self.now
    def wait(self, value):
        self.now += value


class SlipSourceCaptureTests(unittest.TestCase):
    def test_drain_deduplicates_and_retains_only_allowlist(self):
        collector = FakeCollector()
        drain = BufferDrain()
        rows, state = drain.copy(collector)
        self.assertEqual(len(rows), 1)
        self.assertNotIn('PRIVATE', json.dumps(rows))
        self.assertNotIn('PRIVATE', json.dumps(state))
        self.assertEqual(rows[0]['sample']['slip_observation']['channel_units'], {'VelocityX':'m/s'})
        self.assertEqual(drain.copy(collector)[0], [])
        collector.append(2.)
        self.assertEqual(len(drain.copy(collector)[0]), 1)
        self.assertEqual(len(drain.keys), 2)

    def test_capture_duration_flush_and_reader_closed(self):
        clock, collector = Clock(), FakeCollector()
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)/'capture'
            result = capture(folder, 1, collector_factory=lambda: collector, clock=clock, wait=clock.wait)
            self.assertEqual(result['samples'], 1)
            self.assertEqual(result['supported_rows'], 1)
            self.assertEqual(result['stop_reason'], 'DURATION_COMPLETE')
            rows = [json.loads(line) for line in (folder/'source.jsonl').read_text('utf-8').splitlines()]
            self.assertEqual(rows[0]['format'], 'slip-source-capture')
            self.assertEqual(len(rows), 2)
            self.assertEqual(result['bytes'], (folder/'source.jsonl').stat().st_size)
            self.assertEqual(json.loads((folder/'status.json').read_text('utf-8'))['state'], 'STOPPED')
            self.assertEqual(collector.starts, 1)
            self.assertGreaterEqual(collector.stops, 1)

    def test_stop_file_and_existing_folder_protection(self):
        clock, collector = Clock(), FakeCollector()
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)/'capture'
            def wait(value):
                clock.wait(value)
                (folder/'stop').touch()
            result = capture(folder, 10, collector_factory=lambda: collector, clock=clock, wait=wait)
            self.assertEqual(result['stop_reason'], 'STOP_REQUESTED')
            original = (folder/'source.jsonl').read_bytes()
            with self.assertRaises(FileExistsError):
                capture(folder, 1, collector_factory=lambda: collector, clock=clock, wait=wait)
            self.assertEqual((folder/'source.jsonl').read_bytes(), original)

    def test_file_limit_unknown_values_and_backend_guard(self):
        clock, collector = Clock(), FakeCollector()
        for index in range(10):
            collector.append(index+2.)
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)/'capture'
            result = capture(folder, 1, collector_factory=lambda: collector, clock=clock,
                             wait=clock.wait, max_bytes=3000)
            self.assertEqual(result['stop_reason'], 'BYTE_LIMIT')
            self.assertLessEqual((folder/'source.jsonl').stat().st_size, 3000)
            with self.assertRaises(RuntimeError):
                capture(Path(temp)/'blocked', 1, port_check=lambda: True)
            self.assertFalse((Path(temp)/'blocked').exists())
        row = sample_copy(dict(session_time=float('nan'), speed_mps=10**400))
        self.assertIsNone(row['session_time'])
        self.assertIsNone(row['speed_mps'])

    def test_errors_close_reader_and_preserve_status(self):
        clock, collector = Clock(), FakeCollector()
        def fail(_):
            raise OSError('test failure')
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)/'capture'
            with self.assertRaises(OSError):
                capture(folder, 1, collector_factory=lambda: collector, clock=clock, wait=fail)
            result = json.loads((folder/'status.json').read_text('utf-8'))
            self.assertEqual(result['stop_reason'], 'ERROR')
            self.assertEqual(result['errors'], ['OSError'])
            self.assertGreaterEqual(collector.stops, 1)


if __name__ == '__main__':
    unittest.main()
