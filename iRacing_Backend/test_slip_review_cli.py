"""Offline report boundary: preserve inputs and keep imported labels inert."""
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import review_slip_pair as cli


class ReviewCliTests(unittest.TestCase):
    def test_embedded_source_labels_cannot_execute(self):
        hostile = '</script><script>globalThis.stolen=true</script>'
        value = dict(vehicle=hostile, track='<img src=x onerror=alert(1)>',
                     baseline_lap=26, target_lap=27, corners=[dict(corner_id=hostile)])
        page = cli.render_review(value)
        self.assertNotIn(hostile, page)
        self.assertNotIn('<img src=x', page)
        payload = re.search(r'<script id="review-data" type="application/json">(.*?)</script>', page, re.S).group(1)
        self.assertEqual(json.loads(payload), value)
        self.assertNotIn('.innerHTML', page)

    def test_existing_destination_is_never_replaced(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'report.json'
            source.write_bytes(b'original')
            with patch.object(cli, 'compare_report') as compare:
                with self.assertRaisesRegex(ValueError, 'exists'):
                    cli.review_file(source, 26, 27, source)
            compare.assert_not_called()
            self.assertEqual(source.read_bytes(), b'original')

    def test_nonfinite_json_and_oversized_input_make_no_output(self):
        with tempfile.TemporaryDirectory() as folder:
            source, out = Path(folder) / 'report.json', Path(folder) / 'new'
            source.write_bytes(b'{"value": NaN}')
            with self.assertRaises(ValueError):
                cli.review_file(source, 26, 27, out)
            self.assertFalse(out.exists())
            with patch.object(cli, 'MAX_BYTES', 4):
                with self.assertRaisesRegex(ValueError, 'exceeds'):
                    cli.review_file(source, 26, 27, out)
            self.assertFalse(out.exists())

    def test_writes_only_new_artifacts_and_keeps_input_bytes_mtime(self):
        with tempfile.TemporaryDirectory() as folder:
            source, out = Path(folder) / 'report.json', Path(folder) / 'new'
            content = b'{"observations": []}'
            source.write_bytes(content)
            before = source.stat().st_mtime_ns
            review = dict(vehicle='car', track='track', baseline_lap=26, target_lap=27,
                          corners=[], live_enabled=False, learning_eligible=False)
            with patch.object(cli, 'compare_report', return_value=review) as compare:
                result = cli.review_file(source, 26, 27, out)
            compare.assert_called_once_with(dict(observations=[]), 26, 27)
            self.assertEqual(result['input_sha256'], hashlib.sha256(content).hexdigest())
            self.assertEqual(json.loads((out / 'comparison.json').read_text('utf-8')), result)
            self.assertEqual({p.name for p in out.iterdir()}, {'comparison.json', 'index.html'})
            self.assertEqual(source.read_bytes(), content)
            self.assertEqual(source.stat().st_mtime_ns, before)
            self.assertFalse(result['live_enabled'])


if __name__ == '__main__':
    unittest.main()
