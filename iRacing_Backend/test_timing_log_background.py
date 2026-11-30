"""Production timing writes must not block telemetry or silently mix race sessions."""
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from live_telemetry import LiveTelemetry
from test_timing_log import race
from timing_log import FLUSH_ROWS, KEEP_FILES, TimingLog, read


class BackgroundTimingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.log = TimingLog(Path(self.temp.name) / 'timing', background=True)
        self.addCleanup(self.log.close)

    def block_writer(self):
        entered, release = threading.Event(), threading.Event()
        original = self.log._write_rows

        def slow(run, rows):
            entered.set()
            if not release.wait(5):
                raise TimeoutError('Test did not release the writer')
            return original(run, rows)

        patcher = patch.object(self.log, '_write_rows', side_effect=slow)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(release.set)
        return entered, release

    def test_record_flush_and_export_leave_live_lock_available_during_slow_disk(self):
        entered, release = self.block_writer()
        live = LiveTelemetry()
        live.timing_log = self.log
        self.log.record(race(1), 'a', 1)
        self.log.flush()
        self.assertTrue(entered.wait(1))
        self.log.record(race(2), 'a', 2)
        result = []
        exporter = threading.Thread(target=lambda: result.append(live.flush_race_timing('a')))
        exporter.start()
        self.addCleanup(exporter.join, 3)
        acquired = live.lock.acquire(timeout=.5)
        self.assertTrue(acquired, 'Export held telemetry lock while disk was blocked')
        if acquired:
            live.lock.release()
        self.assertFalse(self.log.flush_wait(timeout=.01))
        release.set()
        exporter.join(2)
        self.assertEqual(result, [True])
        self.assertEqual([row['t'] for row in read(self.log.path)[1]], [1, 2])

    def test_queue_is_bounded_and_reports_drops_without_losing_the_header(self):
        self.log.MAX_PENDING_ROWS = 2 * FLUSH_ROWS
        entered, release = self.block_writer()
        for t in range(FLUSH_ROWS):
            self.log.record(race(t), 'a', t)
        self.assertTrue(entered.wait(1))
        for t in range(FLUSH_ROWS, 10 * FLUSH_ROWS):
            self.log.record(race(t), 'a', t)
        self.assertLessEqual(self.log.queued_rows, 2 * FLUSH_ROWS)
        self.assertGreater(self.log.dropped_rows, 0)
        release.set()
        self.log.close()
        header, rows = read(self.log.path)
        self.assertEqual(header['run_id'], 'a')
        self.assertEqual(len(rows) + self.log.dropped_rows, 10 * FLUSH_ROWS)
        self.assertFalse(self.log.flush_wait())
        self.assertEqual(rows[-1]['t'], 10 * FLUSH_ROWS - 1)
        self.log.resume()
        self.log.record(race(1), 'healthy', 1)
        self.log.flush()
        self.assertTrue(self.log.flush_wait())
        self.assertFalse(self.log.flush_wait(run_id='a'))

    def test_sessions_keep_separate_headers_and_tail_before_export(self):
        for run, stamp in [('a', 50), ('b', 1), ('c', 500)]:
            self.log.record(race(stamp), run, stamp)
        self.log.flush()
        self.assertTrue(self.log.flush_wait())
        recordings = {header['run_id']: rows for header, rows in
                      (read(path) for path in self.log.folder.glob('*.gz'))}
        self.assertEqual({run: [r['t'] for r in rows] for run, rows in recordings.items()},
                         {'a': [50], 'b': [1], 'c': [500]})

    def test_disk_failure_stops_only_affected_run_and_export_reports_failure(self):
        with patch.object(self.log, '_write_rows', side_effect=PermissionError('isolated test')):
            with self.assertLogs('iRacingLive', level='ERROR') as logs:
                self.log.record(race(1), 'failed', 1)
                self.log.flush()
                self.assertFalse(self.log.flush_wait())
            self.log.record(race(2), 'failed', 2)
            self.assertEqual(self.log.rows, [])
            self.assertEqual(len(logs.output), 1)
        self.log.record(race(1), 'next', 1)
        self.log.flush()
        self.assertTrue(self.log.flush_wait())
        self.assertEqual(read(self.log.path)[0]['run_id'], 'next')
        self.assertEqual(self.log.write_failures, 1)
        self.assertFalse(self.log.flush_wait(run_id='failed'))

    def test_resume_during_slow_shutdown_reuses_writer_and_accepts_new_rows(self):
        entered, release = self.block_writer()
        self.log.record(race(1), 'a', 1)
        self.log.flush()
        self.assertTrue(entered.wait(1))
        worker = self.log.worker
        with patch.object(self.log, 'CLOSE_TIMEOUT_S', .01):
            self.log.close()
        self.assertTrue(worker.is_alive())
        self.log.resume()
        self.assertIs(self.log.worker, worker)
        self.log.record(race(2), 'a', 2)
        self.log.flush()
        release.set()
        self.assertTrue(self.log.flush_wait())
        self.assertEqual([r['t'] for r in read(self.log.path)[1]], [1, 2])

    def test_close_flushes_and_resume_keeps_continuity_without_a_second_writer(self):
        self.log.record(race(1), 'a', 1)
        self.log.close()
        self.assertFalse(self.log.worker.is_alive())
        self.log.resume()
        worker = self.log.worker
        self.log.resume()
        self.assertIs(self.log.worker, worker)
        self.log.record(race(2), 'a', 2)
        self.log.close()
        self.assertEqual([r['t'] for r in read(self.log.path)[1]], [1, 2])

    def test_retention_is_applied_by_writer_and_foreign_files_remain(self):
        self.log.folder.mkdir()
        foreign = self.log.folder / 'personal.json'
        foreign.write_text('preserve', encoding='utf8')
        for i in range(KEEP_FILES + 2):
            self.log.record(race(1), str(i), 1)
            self.log.flush()
            self.assertTrue(self.log.flush_wait())
        self.assertEqual(len(list(self.log.folder.glob('timing-*.jsonl.gz'))), KEEP_FILES)
        self.assertEqual(foreign.read_text('utf8'), 'preserve')


if __name__ == '__main__':
    unittest.main()
