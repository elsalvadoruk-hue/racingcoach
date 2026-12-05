"""Malformed layouts and incomplete clocks never become complete measurements."""
from pathlib import Path
import csv,math,os,struct,tempfile,unittest
from unittest.mock import patch
import numpy as np
from ibt_reader import IBTReader,IBTFormatError,TelemetryFileBusy
from telemetry_types import VariableHeader
from garage61_reader import Garage61ReferenceReader


def simple_ibt(path, **changes):
    fields=dict(version=2,status=0,tick=60,update=1,session_len=3,session_offset=288,
                num_vars=1,var_offset=144,num_buffers=1,buffer_len=8)
    fields.update(changes)
    header=bytearray(144)
    struct.pack_into('<10i',header,0,*fields.values())
    struct.pack_into('<i',header,40,291)
    variable=bytearray(144);struct.pack_into('<4i',variable,0,5,0,1,0)
    variable[16:27]=b'SessionTime';variable[112:113]=b's'
    path.write_bytes(header+variable+b'{}\n'+struct.pack('<3d',10.,10.02,10.04))


class IbtBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'source.ibt'

    def test_negative_session_pointer_is_a_format_error(self):
        simple_ibt(self.path,session_offset=-1)
        with self.assertRaises(IBTFormatError):IBTReader(self.path).parse()

    def test_truncated_variable_table_is_a_format_error(self):
        simple_ibt(self.path,num_vars=3)
        with self.assertRaises(IBTFormatError):IBTReader(self.path).parse()

    def test_negative_channel_offset_never_reads_previous_record_or_metadata(self):
        simple_ibt(self.path)
        variable=VariableHeader(4,-4,1,False,'Speed','','m/s')
        with self.assertRaises(IBTFormatError):
            IBTReader(self.path)._read_channels({'Speed':variable},291,8,3,['Speed'])

    def test_vector_channels_are_not_silently_exposed_as_their_first_element(self):
        simple_ibt(self.path)
        variable=VariableHeader(4,0,2,False,'Speed','','m/s')
        channels=IBTReader(self.path)._read_channels({'Speed':variable},291,8,3,['Speed'])
        self.assertNotIn('Speed',channels)

    def test_reused_reader_refreshes_file_size_but_rejects_growth_during_read(self):
        simple_ibt(self.path)
        reader=IBTReader(self.path)
        with self.path.open('ab') as output:output.write(struct.pack('<d',10.06))
        self.assertEqual(reader.parse().record_count,4)
        original=reader._read_channels
        def read(**kwargs):
            channels=original(**kwargs)
            with self.path.open('ab') as output:output.write(struct.pack('<d',10.08))
            return channels
        with patch.object(reader,'_read_channels',side_effect=read):
            with self.assertRaises(TelemetryFileBusy):reader.parse()


class CsvClockTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'lap.csv'

    def parse(self,missing=()):
        with self.path.open('w',newline='',encoding='utf-8') as output:
            writer=csv.writer(output);writer.writerow(['LapDistPct','Speed','Brake','Throttle','SteeringWheelAngle','SessionTime'])
            for i in range(500):writer.writerow([i/499,45,.1,.7,.15,'' if i in missing else 1000+i/499*100])
        return Garage61ReferenceReader(self.path,metadata_lookup=lambda _:dict(lap_time_s=100.,track_length_m=5000.)).parse()

    def test_missing_initial_timestamps_do_not_create_zero_time_driving_or_shorten_the_lap(self):
        lap=self.parse(range(75))
        self.assertEqual(lap.metadata['timing_source'],'ORIGINAL_SAMPLE_INDEX')
        self.assertAlmostEqual(lap.sample_time_s[-1],100.)
        self.assertTrue(np.all(np.diff(lap.sample_time_s)>0))
        self.assertEqual(lap.metadata['timing_quality'],'ESTIMATED_FROM_ROW_INDEX')
        self.assertLess(lap.metadata['timestamp_numeric_coverage'],1.)

    def test_internal_timestamp_holes_are_marked_as_estimated(self):
        lap=self.parse(range(150,350))
        self.assertEqual(lap.metadata['timing_source'],'ORIGINAL_SAMPLE_INDEX')
        self.assertIn('MISSING_TIMESTAMP',lap.metadata['timing_reason_codes'])

    def test_complete_source_timestamps_keep_their_original_clock(self):
        lap=self.parse()
        self.assertEqual(lap.metadata['timing_source'],'SessionTime')
        self.assertEqual(lap.metadata['timing_quality'],'RECORDED_TIMESTAMPS')
        self.assertAlmostEqual(lap.sample_time_s[-1],100.)


try:
    import duckdb
except ImportError:
    duckdb=None


@unittest.skipUnless(duckdb,'LMU dependency absent')
class LmuClockBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name);self.path=self.folder/'fixture.duckdb'
        environment=patch.dict(os.environ,{'IRACING_DATA_DIR':str(self.folder),
            'IRACING_LMU_STEERING_PATH':str(self.folder/'steering.json'),
            'IRACING_LMU_CAR_MODELS_PATH':str(self.folder/'models.json'),
            'IRACING_LMU_LAP_VERDICTS_PATH':str(self.folder/'verdicts.json')})
        environment.start();self.addCleanup(environment.stop)
        from test_lmu_ibt import make_circuit
        make_circuit(self.path)

    def test_nonfinite_clock_tail_is_a_format_error_before_axis_allocation(self):
        from lmu_ibt import LmuIbtReader
        from lmu_telemetry import LmuTelemetryFormatError
        with duckdb.connect(str(self.path)) as con:
            con.execute('UPDATE "GPS Time" SET value=CAST(\'NaN\' AS DOUBLE) WHERE rowid=(SELECT MAX(rowid) FROM "GPS Time")')
        with self.assertRaises(LmuTelemetryFormatError):LmuIbtReader(self.path).parse()

    def test_completed_laps_with_clock_resets_cannot_be_promoted_to_valid_resampled_laps(self):
        from lmu_ibt import LmuIbtReader
        from lmu_telemetry import LmuTelemetryFormatError
        with duckdb.connect(str(self.path)) as con:con.execute('UPDATE "GPS Time" SET value=value-1 WHERE rowid=100')
        with self.assertRaises(LmuTelemetryFormatError):LmuIbtReader(self.path).parse()

    def test_completed_laps_with_missing_clock_samples_are_consistent_with_native_analysis(self):
        from lmu_ibt import LmuIbtReader
        from lmu_telemetry import LmuTelemetryFormatError
        with duckdb.connect(str(self.path)) as con:con.execute('DELETE FROM "GPS Time" WHERE rowid BETWEEN 100 AND 199')
        with self.assertRaises(LmuTelemetryFormatError):LmuIbtReader(self.path).parse()

    def test_clock_only_corrupt_duration_cannot_overflow_or_allocate_an_unbounded_axis(self):
        from lmu_ibt import LmuIbtReader
        from lmu_telemetry import LmuTelemetryFormatError
        with duckdb.connect(str(self.path)) as con:
            con.execute('DROP TABLE "Lap"')
            con.execute('UPDATE "GPS Time" SET value=1e308 WHERE rowid=(SELECT MAX(rowid) FROM "GPS Time")')
        with self.assertRaises(LmuTelemetryFormatError):LmuIbtReader(self.path).parse()


if __name__=='__main__':unittest.main()
