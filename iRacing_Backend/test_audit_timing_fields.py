"""Synthetic LMU timing provenance for drive_audit and the unchanged iRacing layout."""
from pathlib import Path
import tempfile
import unittest

import log_pack
from test_timing_log import race
from timing_log import TimingLog
from spotter_context import position_observation


class TimingSourceTests(unittest.TestCase):
    def test_record_and_pack(self):
        for game in ('iracing','lmu'):
            with self.subTest(game=game), tempfile.TemporaryDirectory() as tmp:
                log = TimingLog(Path(tmp))
                try:
                    for t,source,age in [(1,'OBSERVED',0.), (2,'EXTRAPOLATED',.1), (3,'HELD',.2),
                                         (4,'invalid',None)]:
                        data = dict(race(t), game=game, position_source=source, position_age_s=age,
                                    scoring_sample_time=t-age if age is not None else None)
                        log.record(data,'test',t,identity=dict(game=game),wall_time=100+t)
                finally:
                    log.close()
                raw = log_pack.read_lines(next(Path(tmp).glob('*.gz')))
                head,rows = log_pack.unpack(log_pack.pack(*raw))
                self.assertEqual((head,rows),raw)
                if game=='iracing':
                    for row in rows:
                        self.assertEqual(set(row),{'t','state','flags','own','remain_s','c'})
                    continue
                self.assertEqual([r['position_source'] for r in rows],['OBSERVED','EXTRAPOLATED','HELD',None])
                self.assertEqual([r['scoring_sample_time'] for r in rows],[1.,1.9,2.8,None])
                self.assertEqual([r['position_age_s'] for r in rows],[0.,.1,.2,None])
                self.assertEqual([position_observation(dict(r,sample_time=r['t'],cars=r['c']),r['t'])['status']
                                  for r in rows],['CURRENT','CURRENT','UNKNOWN','UNKNOWN'])

if __name__=='__main__':
    unittest.main()
