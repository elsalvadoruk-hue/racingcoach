"""Receiver diagnostics distinguish simulation gaps, local waits and work cost."""
import unittest
import json
from pathlib import Path
from unittest.mock import patch

from live_pipeline_diagnostics import PipelineDiagnostics, source_fingerprint


class PipelineDiagnosticsTests(unittest.TestCase):
    def test_current_formation_and_server_fixes_participate_in_disk_fingerprint(self):
        accessed = []
        def read(path):
            accessed.append(path.name)
            return b'synthetic source'
        source_fingerprint.cache_clear()
        try:
            with patch.object(Path, 'read_bytes', read):
                source_fingerprint()
            self.assertTrue({'live_formation.py', 'radio_button_input.py', 'radio_buttons.py', 'asgi_watchdog.py',
                             'application_runtime.py', 'speech_shortcuts.py', 'speech_timing.py',
                             'speech_window_cache.py', 'local_speech.py', 'local_question_dialogue.py',
                             'radio_audio.py', 'spotter.py', 'number_splice.py', 'local_speech_worker.py',
                             'speech_input.py', 'speech_capture_diagnostics.py'}.issubset(accessed))
        finally:
            source_fingerprint.cache_clear()

    def test_source_and_local_time_axes_are_separate_and_run_scoped(self):
        d = PipelineDiagnostics()
        d.observe('a', 'iracing', 10., 1000., 200., .004)
        d.observe('a', 'iracing', 10.05, 1000.1, 200.1, .007)
        view = d.snapshot()
        self.assertEqual(view['run_id'], 'a')
        self.assertAlmostEqual(view['source_gap_ms'], 50.)
        self.assertAlmostEqual(view['read_start_gap_ms'], 100.)
        self.assertEqual(view['read_elapsed_ms'], 7.)
        self.assertEqual(view['samples'], 2)
        d.observe('b', 'lmu', 2., 1001., 201., .002)
        view = d.snapshot()
        self.assertEqual(view['samples'], 1)
        self.assertIsNone(view['source_gap_ms'])
        self.assertIsNone(view['read_start_gap_ms'])

    def test_repeated_or_reversed_source_is_not_a_fabricated_positive_gap(self):
        d = PipelineDiagnostics()
        for source in (10., 10., 9.):
            d.observe('a', 'lmu', source, 1000., 200., .001)
        self.assertIsNone(d.snapshot()['source_gap_ms'])
        self.assertEqual(d.snapshot()['source_nonadvancing'], 2)

    def test_no_identifiers_other_than_bounded_run_and_game_or_unbounded_history(self):
        d = PipelineDiagnostics()
        self.assertIsNone(d.snapshot())
        for i in range(1000):
            d.observe('a', 'iracing', i/30, 1000.+i/30, 200.+i/30, .001)
        view = d.snapshot()
        self.assertEqual(view['samples'],1000)
        self.assertLess(len(str(view)),1100)
        self.assertNotIn('history',view)

    def test_extreme_durations_are_bounded_and_strict_json_safe(self):
        d=PipelineDiagnostics()
        d.observe('a','iracing',1e308,1e308,1e308,1e308)
        json.dumps(d.snapshot(),allow_nan=False)
        self.assertEqual(d.snapshot()['read_elapsed_ms'],604800000.)
        d.observe('a','iracing',None,1e308,1e308,1.)
        self.assertEqual(d.snapshot()['source_basis'],'unavailable_this_read')
        self.assertIsNone(d.snapshot()['source_gap_ms'])


if __name__ == '__main__':
    unittest.main()
