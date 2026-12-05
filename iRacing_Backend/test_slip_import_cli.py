"""Import boundary tests: no invented timestamps, output or source mutation."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import import_slip_passes as importer


class SlipImportTests(unittest.TestCase):
    def test_missing_capture_keeps_observations_without_history(self):
        telemetry = SimpleNamespace(metadata=dict(track_length_m=5000), laps=[])
        observed = dict(rows=[], observations=[], reason_codes=[])
        with patch.object(importer, 'build_passes', return_value=observed) as build:
            telemetry.channels = {}
            result = importer.inspect_telemetry(telemetry)
        self.assertIsNone(build.call_args.kwargs['occurrence_offset_s'])
        self.assertIsNone(build.call_args.kwargs['session_key'])
        self.assertIsNone(build.call_args.kwargs['occurrence_range_s'])
        self.assertFalse(result['live_enabled'])
        self.assertIn('OCCURRENCE_TIME_UNAVAILABLE', result['reason_codes'])

    def test_output_collision_preserves_source(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)/'original.ibt'
            source.write_bytes(b'original source')
            with patch.object(importer, 'IBTReader') as reader:
                with self.assertRaisesRegex(ValueError, 'exists'):
                    importer.import_recording(source, None, source)
            reader.assert_not_called()
            self.assertEqual(source.read_bytes(), b'original source')

    def test_changed_source_never_creates_output(self):
        with tempfile.TemporaryDirectory() as folder:
            source, output = Path(folder)/'original.ibt', Path(folder)/'out'
            source.write_bytes(b'finished')
            def changed(*args):
                source.write_bytes(b'still recording')
                return dict(rows=[])
            with patch.object(importer, 'IBTReader'), patch.object(importer, 'inspect_telemetry', side_effect=changed):
                with self.assertRaisesRegex(ValueError, 'changed'):
                    importer.import_recording(source, None, output)
            self.assertFalse(output.exists())

    def test_html_escapes_source_labels_and_keeps_unknown(self):
        report = dict(rows=[], observations=[dict(lap=1, corner_id='<script>x</script>',
                     summary={'sample_count':2}, reason_codes=['MISSING'])], vehicle='<script>alert(1)</script>',
                     anchor=dict(matched_rows=0, identity_quality='UNAVAILABLE'))
        rendered = importer.render_report(report)
        self.assertNotIn('<script>', rendered)
        self.assertIn('&lt;script&gt;', rendered)
        self.assertIn('관측 부족', rendered)

    def test_existing_worker_receives_rows_and_closes(self):
        result = importer.replay([])
        self.assertEqual(result['input_passes'], 0)
        self.assertFalse(result['live_coaching_enabled'])
        self.assertIsNone(result['diagnostics']['failure'])


if __name__ == '__main__':
    unittest.main()
