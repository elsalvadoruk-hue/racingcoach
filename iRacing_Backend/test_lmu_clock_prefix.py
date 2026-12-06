"""Validate selected native prefixes without repairing irregular GPS clocks."""
from pathlib import Path
import hashlib
import os
import tempfile
import unittest
from unittest.mock import patch
import numpy as np

from test_lmu_telemetry import duckdb,make_comparison_file
from test_lmu_ibt import make_circuit
from lmu_telemetry import LmuTelemetryReader,LmuTelemetryFormatError
from lmu_ibt import LmuIbtReader


@unittest.skipUnless(duckdb,'LMU optional dependency unavailable')
class ClockPrefixTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.folder=Path(temp.name);self.path=self.folder/'native.duckdb'
        make_comparison_file(self.path);self.reader=LmuTelemetryReader(self.path)

    def mutate(self,sql):
        with duckdb.connect(str(self.path)) as c:c.execute(sql)

    def test_tail_phase_change_does_not_revoke_earlier_native_laps_or_mixed_rate_values(self):
        before=[self.reader.analysis_lap(n) for n in (1,2)]
        comparison=self.reader.compare_laps(1,2)
        self.mutate('UPDATE "GPS Time" SET value=value+.0075 WHERE rowid>=2990')
        digest=hashlib.sha256(self.path.read_bytes()).hexdigest();mtime=self.path.stat().st_mtime_ns
        after=[self.reader.analysis_lap(n) for n in (1,2)]
        for a,b in zip(before,after):
            self.assertEqual(set(a.channels),set(b.channels))
            for name in a.channels:
                np.testing.assert_array_equal(a.channels[name].time_s,b.channels[name].time_s)
                np.testing.assert_array_equal(a.channels[name].values,b.channels[name].values)
                np.testing.assert_array_equal(a.channels[name].valid_mask,b.channels[name].valid_mask)
        actual=self.reader.compare_laps(1,2)
        self.assertEqual(comparison,actual)
        # The raw native channel still contains the discontinuity, verbatim.
        gps=self.reader.read_channel('GPS Time')
        self.assertAlmostEqual(gps[2990]-gps[2989],.0175)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),digest)
        self.assertEqual(self.path.stat().st_mtime_ns,mtime)

    def test_crossing_and_after_break_laps_are_rejected_even_if_later_clock_recovers(self):
        self.mutate('UPDATE "GPS Time" SET value=value+.0075 WHERE rowid=1200')
        for number in (1,2):
            with self.subTest(number=number),self.assertRaisesRegex(LmuTelemetryFormatError,'GPS Time'):
                self.reader.analysis_lap(number)
        with self.assertRaisesRegex(LmuTelemetryFormatError,'GPS Time'):self.reader.compare_laps(1,2)
        summary=self.reader.summary()
        self.assertTrue(all(lap.status=='SOURCE_CLOCK_UNVERIFIED' for lap in summary.laps if lap.lap_number in (1,2)))

    def test_reverse_missing_and_duplicate_tail_keep_whole_recording_rejection(self):
        for sql in ('UPDATE "GPS Time" SET value=value-50 WHERE rowid>=2990',
                    'UPDATE "GPS Time" SET value=NULL WHERE rowid=2990',
                    'UPDATE "GPS Time" SET value=129.9175 WHERE rowid=2990'):
            with self.subTest(sql=sql):
                path=self.folder/('case'+str(len(list(self.folder.glob('case*.duckdb'))))+'.duckdb')
                make_comparison_file(path)
                with duckdb.connect(str(path)) as c:c.execute(sql)
                reader=LmuTelemetryReader(path)
                with self.assertRaisesRegex(LmuTelemetryFormatError,'GPS Time'):reader.analysis_lap(2)
                with self.assertRaisesRegex(LmuTelemetryFormatError,'GPS Time'):reader.compare_laps(1,2)
                with self.assertRaisesRegex(LmuTelemetryFormatError,'GPS Time'):LmuIbtReader(path).parse()

    def test_shared_analysis_limits_grid_to_verified_prefix_and_keeps_native_history_fault(self):
        path=self.folder/'circuit.duckdb';make_circuit(path)
        env={'IRACING_LMU_STEERING_PATH':str(self.folder/'steering.json'),
             'IRACING_LMU_CAR_MODELS_PATH':str(self.folder/'models.json')}
        with patch.dict(os.environ,env):gold=LmuIbtReader(path).parse()
        with duckdb.connect(str(path)) as c:
            count=c.execute('SELECT count(*) FROM "GPS Time"').fetchone()[0]
            c.execute('UPDATE "GPS Time" SET value=value-.0025 WHERE rowid>=?', [count-100])
        with patch.dict(os.environ,env):actual=LmuIbtReader(path).parse()
        self.assertEqual(actual.metadata['analysis_clock_status'],'VERIFIED_PREFIX')
        self.assertLess(actual.record_count,gold.record_count)
        self.assertEqual([l.lap_time_s for l in actual.laps],[l.lap_time_s for l in gold.laps])
        self.assertEqual([l.valid for l in actual.laps],[l.valid for l in gold.laps])
        for left,right in zip(gold.laps,actual.laps):
            self.assertEqual((left.start_idx,left.end_idx),(right.start_idx,right.end_idx))
            for name in ('SessionTime','LapDistPct','Speed','Throttle','Brake','SteeringWheelAngle'):
                np.testing.assert_array_equal(gold.channels[name][left.start_idx:left.end_idx+1],
                                              actual.channels[name][right.start_idx:right.end_idx+1])
        self.assertIsNotNone(actual._driver_history_lmu_clock)

    def test_no_complete_prefix_lap_still_fails_shared_comparison_parser(self):
        path=self.folder/'early.duckdb';make_circuit(path)
        with duckdb.connect(str(path)) as c:c.execute('UPDATE "GPS Time" SET value=value+.0075 WHERE rowid>=1000')
        with self.assertRaisesRegex(LmuTelemetryFormatError,'GPS Time'):LmuIbtReader(path).parse()

    def test_vehicle_native_uses_same_prefix_for_valid_lap_and_rejects_crossing_lap(self):
        from lmu_vehicle import read_vehicle_native
        self.mutate("INSERT INTO channelsList VALUES ('FrontRideHeight',13,'m')")
        self.mutate('CREATE TABLE FrontRideHeight AS SELECT i/13.*.001+.01 AS value FROM range(390) r(i)')
        before_report,before=read_vehicle_native(self.reader,1,'FrontRideHeight')
        self.assertTrue(before)
        self.mutate('UPDATE "GPS Time" SET value=value+.0075 WHERE rowid>=2990')
        after_report,after=read_vehicle_native(self.reader,1,'FrontRideHeight')
        self.assertEqual(before_report,after_report)
        for key in ('time_s','values'):np.testing.assert_array_equal(before[key],after[key])
        self.mutate('UPDATE "GPS Time" SET value=value+.0075 WHERE rowid=1500')
        report,native=read_vehicle_native(self.reader,1,'FrontRideHeight')
        self.assertEqual(report['status'],'UNAVAILABLE');self.assertEqual(native,{})
        self.assertIn('GPS Time',report['reason'])

    def test_missing_native_channel_rows_do_not_shift_low_frequency_time_axis(self):
        self.mutate('DELETE FROM "Throttle Pos" WHERE rowid=1')
        with self.assertRaisesRegex(LmuTelemetryFormatError,'원본 행'):
            self.reader.analysis_lap(1)
        with self.assertRaisesRegex(LmuTelemetryFormatError,'원본 행'):
            self.reader.compare_laps(1,2)
        path=self.folder/'row-gap.duckdb';make_circuit(path)
        with duckdb.connect(str(path)) as c:c.execute('DELETE FROM "Throttle Pos" WHERE rowid=1')
        with self.assertRaisesRegex(LmuTelemetryFormatError,'원본 행'):LmuIbtReader(path).parse()

    def test_monotonic_phase_fault_does_not_hide_distance_storage_overrun(self):
        from lmu_vehicle import read_vehicle_native
        self.mutate("INSERT INTO channelsList VALUES ('FrontRideHeight',13,'m')")
        self.mutate('CREATE TABLE FrontRideHeight AS SELECT i/13.*.001+.01 AS value FROM range(390) r(i)')
        self.mutate('UPDATE "GPS Time" SET value=value+.0075 WHERE rowid>=2990')
        self.mutate('INSERT INTO "Lap Dist" SELECT 0.0 FROM range(5)')
        with self.assertRaisesRegex(LmuTelemetryFormatError,'거리 채널'):self.reader.analysis_lap(1)
        with self.assertRaisesRegex(LmuTelemetryFormatError,'거리 채널'):self.reader.compare_laps(1,2)
        result,native=read_vehicle_native(self.reader,1,'FrontRideHeight')
        self.assertEqual(result['status'],'UNAVAILABLE');self.assertFalse(native)
        self.assertIn('거리 채널',result['reason'])


if __name__=='__main__':unittest.main()
