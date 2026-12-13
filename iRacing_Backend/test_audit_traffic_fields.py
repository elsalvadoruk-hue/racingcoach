"""Recorded LMU steering for offline replay. Synthetic inputs and no services."""
from pathlib import Path
import tempfile
import unittest

import log_pack
from test_traffic_log import fixture
from traffic_log import OWN_FIELDS, TrafficLog, read, traffic_snapshot


class SteeringLogTests(unittest.TestCase):
    def test_lmu_roundtrip_and_iracing_schema(self):
        for game in ('lmu', 'iracing'):
            with self.subTest(game=game), tempfile.TemporaryDirectory() as tmp:
                sdk, sample, identity = fixture()
                sdk.game = game
                log = TrafficLog(Path(tmp))
                try:
                    for i, ratio in enumerate((-.0212345, None, float('nan'))):
                        sample.update(steering_lock_ratio=ratio)
                        log.record(traffic_snapshot(sdk,set(sdk),sample,identity),'test', i+1.)
                finally:
                    log.close()
                header, rows = read(log.path)
                expected = OWN_FIELDS + (['steering_lock_ratio'] if game == 'lmu' else [])
                self.assertEqual(header['own_fields'],expected)
                self.assertEqual(len(OWN_FIELDS),8)
                if game == 'lmu':
                    self.assertEqual([r['own']['steering_lock_ratio'] for r in rows],[-.0212345,None,None])
                raw = log_pack.read_lines(log.path)
                self.assertTrue(all(len(r['own']) == len(expected) for r in raw[1]))
                self.assertEqual(log_pack.unpack(log_pack.pack(*raw)),raw)

