"""A source-only capture must not become a full traffic/radio replay."""
import json
from pathlib import Path
import tempfile
import unittest
from scripts.replay_lmu_live import JournalSource


class ReplayGuardTests(unittest.TestCase):
    def recording(self,**header):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        path=Path(folder.name)/'drive.jsonl'
        rows=[dict(type='LIFECYCLE',reason_code='STARTED',**header),
              dict(type='SNAPSHOT',snapshot=dict(telemetry_et=10.))]
        path.write_text(''.join(json.dumps(row)+'\n' for row in rows),encoding='utf-8')
        return path

    def test_lightweight_slip_capture_is_rejected_before_radio_replay(self):
        path=self.recording(capture_profile='slip-test',capture_payload='slip-source-v2',radio_replay_supported=False)
        with self.assertRaisesRegex(ValueError,'경량 슬립.*무전 재생'):
            JournalSource(path)

    def test_full_legacy_slip_and_standard_captures_keep_existing_replay_contract(self):
        for header in ({},{'capture_profile':'slip-test'}):
            source=JournalSource(self.recording(**header))
            self.assertEqual(len(source.rows),1)
            self.assertEqual(source.read()['telemetry_et'],10.)


if __name__=='__main__':unittest.main()
