"""Synthetic QPC windows and a real, isolated Windows helper. No game or device."""
import json
import os
import time
import unittest
from unittest.mock import patch

from live_delay_probe import DelayProbe, cpu_sample, cpu_delta, compare_pulses


class DelayTests(unittest.TestCase):
    def setUp(self):
        self.regular = [n / 40 for n in range(39, 83)]
        self.late = [t for t in self.regular if not 1.1 < t < 1.5]

    def compare(self, a, b):
        result = compare_pulses(1., 2., a, b)
        json.dumps(result, allow_nan=False)
        return result

    def test_which_heartbeat_also_stopped(self):
        self.assertEqual(self.compare(self.regular, self.regular)['pattern'], 'reader_only')
        self.assertEqual(self.compare(self.late, self.regular)['pattern'], 'backend_also')
        self.assertEqual(self.compare(self.regular, self.late)['pattern'], 'reference_also')
        together = self.compare(self.late, self.late)
        self.assertEqual(together['pattern'], 'both_also')
        self.assertEqual(together['joint_ms'], 400)
        other = [t for t in self.regular if not 1.55 < t < 1.95]
        self.assertEqual(self.compare(self.late, other)['pattern'], 'mixed')

    def test_insufficient_coverage_is_not_a_healthy_reference(self):
        for bad in [[], self.regular[3:], self.regular[:-8], [1., float('nan'), 2.],
                    [1., 1.4, 1.3, 2.]]:
            self.assertEqual(self.compare(self.regular, bad)['pattern'], 'unknown')
        self.assertEqual(self.compare(self.regular, [1., 1.5, 2.])['reference_ms'], 500)
        near = [t for t in self.regular if not 1.1 < t < 1.175]
        self.assertEqual(self.compare(self.regular, near)['pattern'], 'mixed')

    def test_cpu_clocks_can_be_missing_or_span_more_than_one_core(self):
        self.assertEqual(cpu_delta((2., 1.), (3.5, 1.25)), [1500., 250.])
        for bad in (None, (1., 1.), (3., float('inf')), (3., .5)):
            self.assertIsNone(cpu_delta((2., 1.), bad))
        with patch('live_delay_probe.time.process_time', side_effect=OSError):
            self.assertIsNone(cpu_sample())

    @unittest.skipUnless(os.name == 'nt', 'Windows worker')
    def test_windows_worker_and_cleanup(self):
        with DelayProbe() as probe:
            deadline = time.perf_counter() + 4
            while time.perf_counter() < deadline and probe.status() != 'ready':
                time.sleep(.02)
            self.assertEqual(probe.status(), 'ready')
            start = time.perf_counter()
            time.sleep(.2)
            end = time.perf_counter()
            time.sleep(.1)
            self.assertNotEqual(probe.measure(start, end)['pattern'], 'unknown')
            worker = probe.worker
        self.assertIsNotNone(worker.poll())
        self.assertFalse(probe.thread.is_alive())

    @unittest.skipUnless(os.name == 'nt', 'Windows worker')
    def test_denied_helper_is_optional(self):
        with patch('live_delay_probe.subprocess.Popen', side_effect=PermissionError):
            with DelayProbe() as probe:
                probe.thread.join(2)
                self.assertEqual(probe.status(), 'unavailable')
                self.assertEqual(probe.measure(1., 2.)['pattern'], 'unknown')
