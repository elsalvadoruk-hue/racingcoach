"""Declared-unit, measured-validity and canonical-selection regression contracts."""
import math
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

# Set all stores before any backend import, including direct unittest execution.
_stores = tempfile.TemporaryDirectory(prefix='lmu-contracts-')
_ISOLATED = Path(_stores.name)
_import_environment = {_key: os.environ.get(_key) or str(_ISOLATED / _name) for _key, _name in {
    'IRACING_DATA_DIR': '.', 'IRACING_TUNER_DB_PATH': 'analysis.sqlite3',
    'IRACING_VOICE_DB_PATH': 'voice.sqlite3', 'IRACING_FILE_INDEX_PATH': 'index.sqlite3',
    'IRACING_CORNER_DEFINITIONS_PATH': 'corners.json', 'IRACING_PIT_KNOWLEDGE_PATH': 'pit.json',
    'IRACING_EXTERNAL_REFERENCE_DIR': 'references', 'IRACING_RADIO_AUDIO_DIR': 'radio_audio',
    'IRACING_SPOTTER_AUDIO_DIR': 'spotter_audio', 'IRACING_LMU_STEERING_PATH': 'steering.json',
    'IRACING_LMU_CAR_MODELS_PATH': 'models.json', 'IRACING_LMU_LAP_VERDICTS_PATH': 'verdicts.json',
    'LMU_SETTINGS_PATH': 'settings.json',
}.items()}
_import_environment.update(IRACING_AI_ENABLED='0', GARAGE61_AUTO_COLLECT='0', IRACING_SLIP_SHADOW='0')

with patch.dict(os.environ, _import_environment):
    from test_lmu_ibt import duckdb, make_circuit, SPEED, START, LAP_S
    from lmu_ibt import LmuIbtReader
    from lmu_telemetry import LmuTelemetryReader


@unittest.skipUnless(duckdb, 'DuckDB unavailable')
class LmuDeclaredSupportContracts(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'recording.duckdb'
        make_circuit(self.path, off_lap=99)

    def parse(self):
        return LmuIbtReader(self.path).parse()

    def test_speed_units_match_native_policy(self):
        for unit, value in [('km/h', 144.), ('m/s', 40.)]:
            with self.subTest(unit=unit), duckdb.connect(str(self.path)) as db:
                db.execute('UPDATE "Ground Speed" SET value=?', [value])
                db.execute("UPDATE channelsList SET unit=? WHERE channelName='Ground Speed'", [unit])
            parsed = self.parse()
            np.testing.assert_allclose(parsed.channels['Speed'][100:1000], SPEED)
            native = LmuTelemetryReader(self.path).analysis_lap(1)
            np.testing.assert_allclose(native.channels['speed_mps'].values, SPEED)

    def test_every_consumed_declared_channel_withdraws_unknown_units(self):
        names = ['Ground Speed', 'Throttle Pos', 'Brake Pos', 'Steering Pos', 'Fuel Level',
                 'Lap Dist', 'GPS Latitude', 'GPS Longitude', 'Path Lateral', 'Track Edge']
        for name in names:
            with duckdb.connect(str(self.path)) as db:
                original = db.execute('SELECT unit FROM channelsList WHERE channelName=?', [name]).fetchone()[0]
            for unit in ('mystery', ''):
                with self.subTest(name=name, unit=unit):
                    with duckdb.connect(str(self.path)) as db:
                        db.execute('UPDATE channelsList SET unit=? WHERE channelName=?', [unit, name])
                    parsed = self.parse()
                    info = parsed.metadata['lmu_channel_support'][name]
                    self.assertEqual(info['status'], 'UNSUPPORTED_UNIT')
                    for channel in info['output_channels']:
                        values = parsed.channels.get(channel)
                        self.assertTrue(values is None or not np.any(np.isfinite(values)), channel)
            with duckdb.connect(str(self.path)) as db:
                db.execute('UPDATE channelsList SET unit=? WHERE channelName=?', [original, name])

    def test_optional_scalar_units_are_validated(self):
        for source, unit, output in [('Engine RPM', 'RPM', 'RPM'), ('Track Temperature', 'C', 'TrackTempCrew'),
                                     ('Ambient Temperature', 'degC', 'AirTemp'), ('Wind Speed', 'm/s', 'WindVel')]:
            with duckdb.connect(str(self.path)) as db:
                db.execute('INSERT INTO channelsList VALUES (?,?,?)', [source, 1., unit])
                db.execute(f'CREATE TABLE "{source}" AS SELECT 10.0 AS value FROM range(130)')
            self.assertEqual(self.parse().channels[output][60], 10.)
            for bad in ('', 'unsupported'):
                with duckdb.connect(str(self.path)) as db:
                    db.execute('UPDATE channelsList SET unit=? WHERE channelName=?', [bad, source])
                self.assertNotIn(output, self.parse().channels)

    def test_ratio_percent_sign_stage_and_invalid_ranges(self):
        for unit in ('%', 'ratio', '1'):
            with duckdb.connect(str(self.path)) as db:
                for source, value in [('Throttle Pos', 80.), ('Brake Pos', 0.), ('Steering Pos', -20.)]:
                    native = value if unit == '%' else value*.01
                    db.execute(f'UPDATE "{source}" SET value=?', [native])
                    db.execute('UPDATE channelsList SET unit=? WHERE channelName=?', [unit, source])
            parsed = self.parse()
            np.testing.assert_allclose(parsed.channels['Throttle'][100:1000], .8)
            np.testing.assert_allclose(parsed.channels['Brake'][100:1000], 0.)
            self.assertGreater(parsed.channels['SteeringWheelAngle'][100], 0.)
            self.assertEqual(parsed.metadata['lmu_channel_support']['Throttle Pos']['input_stage'], 'GAME_PROCESSED')
        with duckdb.connect(str(self.path)) as db:
            db.execute('INSERT INTO channelsList VALUES (?,?,?)', ['Throttle Pos Unfiltered', 50., '%'])
            db.execute('CREATE TABLE "Throttle Pos Unfiltered" AS SELECT 10.0 AS value FROM range(6400)')
            db.execute('UPDATE "Throttle Pos" SET value=2 WHERE rowid=100')
        parsed = self.parse()
        self.assertTrue(np.isnan(parsed.channels['Throttle'][120]))
        self.assertAlmostEqual(parsed.channels['Throttle'][300], .8)
        native = LmuTelemetryReader(self.path).analysis_lap(1)
        self.assertEqual(native.support['throttle_ratio']['input_stage'], 'UNFILTERED')
        np.testing.assert_allclose(native.channels['throttle_ratio'].values, .1)

    def test_missing_safety_channels_individually_and_combined(self):
        for absent in [('In Pits',), ('Path Lateral',), ('Track Edge',), ('In Pits', 'Path Lateral', 'Track Edge')]:
            with self.subTest(absent=absent):
                copy = self.path.with_name('missing.duckdb')
                shutil.copy2(self.path, copy)
                with duckdb.connect(str(copy)) as db:
                    for name in absent:
                        db.execute(f'DROP TABLE "{name}"')
                        db.execute('DELETE FROM channelsList WHERE channelName=?', [name])
                parsed = LmuIbtReader(copy).parse()
                self.assertFalse(any(lap.valid for lap in parsed.laps))
                self.assertFalse(np.any(parsed.channels['PlayerTrackSurface'] == 3))
                self.assertFalse(np.any(parsed.channels['IsOnTrack'] == 1))
                if 'In Pits' in absent:
                    self.assertTrue(np.all(np.isnan(parsed.channels['OnPitRoad'])))
                    self.assertTrue(all(lap.pit_samples is None for lap in parsed.laps))
                copy.unlink()

    def test_missing_evidence_is_ineligible_through_visibility_and_reference(self):
        self.enterContext(patch.dict(os.environ, IRACING_SLIP_SHADOW='0'))
        with duckdb.connect(str(self.path)) as db:
            db.execute('DROP TABLE "In Pits"')
        parsed = self.parse()
        import backend_api
        from workspace_personal_reference import index_telemetry, validate_personal_reference
        visible = backend_api.telemetry_file_visibility(self.path, parsed)
        self.assertFalse(visible['eligible'])
        self.assertFalse(visible['coaching_ready'])
        self.assertFalse(visible['comparison_ready'])
        from unittest.mock import Mock
        index = Mock()
        index_telemetry(parsed, index)
        self.assertFalse(any(row['eligible'] for row in index.index_recording.call_args.args[3]))
        with self.assertRaises(ValueError):
            validate_personal_reference(parsed, parsed.laps[0], parsed, parsed.laps[0])

    def test_partial_safety_support_never_bridges_nan_or_extrapolates(self):
        with duckdb.connect(str(self.path)) as db:
            db.execute('UPDATE "Path Lateral" SET value=NULL WHERE rowid BETWEEN 100 AND 500')
            db.execute('DELETE FROM "Track Edge" WHERE rowid>=950')
            db.execute('DELETE FROM "In Pits"')
            db.execute('INSERT INTO "In Pits" VALUES (?,0)', [START+5])
        parsed = self.parse()
        t = parsed.channels['SessionTime']
        self.assertTrue(np.all(np.isnan(parsed.channels['OnPitRoad'][t < START+5])))
        self.assertTrue(np.all(np.isnan(parsed.channels['PlayerTrackSurface'][(t >= START+11) & (t <= START+49)])))
        self.assertTrue(np.all(np.isnan(parsed.channels['PlayerTrackSurface'][t > START+95])))
        self.assertTrue(np.any(parsed.channels['PlayerTrackSurface'] == 3))
        self.assertTrue(np.any(np.isfinite(parsed.channels['Speed'])))
        self.assertFalse(any(lap.valid for lap in parsed.laps if lap.lap_number in (0, 1, 3)))
        self.assertTrue(parsed.laps[2].valid)

    def test_required_clock_units_refuse_instead_of_inventing_an_axis(self):
        from lmu_telemetry import LmuTelemetryFormatError
        for unit in ('', 'ms'):
            with duckdb.connect(str(self.path)) as db:
                db.execute("UPDATE channelsList SET unit=? WHERE channelName='GPS Time'", [unit])
            with self.subTest(unit=unit), self.assertRaisesRegex(LmuTelemetryFormatError, '단위'):
                self.parse()

    def test_initial_race_timing_identity_survives_safety_unknowns(self):
        from test_lmu_race_first_lap import make_race_file
        race = self.path.with_name('race.duckdb')
        make_race_file(race)
        native = LmuTelemetryReader(race).summary().laps
        shared = LmuIbtReader(race).parse()
        self.assertEqual([lap.lap_number for lap in shared.laps], [lap.lap_number for lap in native])
        self.assertEqual([lap.lap_time_s for lap in shared.laps], [10.,9.])
        # The frozen shared adapter independently snaps to the measured line;
        # the native timed start remains 110s. Preserve both existing clocks.
        self.assertEqual([(lap.start_idx,lap.end_idx) for lap in shared.laps], [(594,1193),(1194,1732)])
        self.assertAlmostEqual(shared.channels['SessionTime'][shared.laps[0].start_idx], 109.9275)
        self.assertEqual(native[0].start_time_s, 110.)
        self.assertFalse(any(lap.valid for lap in shared.laps))

    def test_declared_event_units_and_missing_abs_preserve_unknown(self):
        with duckdb.connect(str(self.path)) as db:
            db.execute('DROP TABLE "ABS"')
            db.execute('INSERT INTO channelsList VALUES (?,?,?)', ['In Pits', 1., 'unsupported'])
        parsed = self.parse()
        self.assertTrue(np.all(np.isnan(parsed.channels['BrakeABSactive'])))
        self.assertTrue(np.all(np.isnan(parsed.channels['OnPitRoad'])))
        self.assertFalse(parsed.metadata['history_input_sampling']['pit_state_available'])
        self.assertIsNone(parsed.metadata['history_input_sampling']['pit_state_start_s'])
        self.assertFalse(any(lap.valid for lap in parsed.laps))

    def test_native_safety_unknowns_between_uniform_ticks_remain_unknown(self):
        for source in ('In Pits', 'Path Lateral'):
            with self.subTest(source=source):
                copy = self.path.with_name('native-gap.duckdb')
                shutil.copy2(self.path, copy)
                with duckdb.connect(str(copy)) as db:
                    if source == 'In Pits':
                        db.execute('INSERT INTO "In Pits" VALUES (?,NULL),(?,0)', [START+10.001, START+10.002])
                    else:
                        db.execute('DROP TABLE "Path Lateral"')
                        db.execute('CREATE TABLE "Path Lateral" AS SELECT '
                                   'CASE WHEN i=10001 THEN NULL ELSE 0.0 END AS value FROM range(128000) r(i)')
                        db.execute("UPDATE channelsList SET frequency=1000 WHERE channelName='Path Lateral'")
                parsed = LmuIbtReader(copy).parse()
                self.assertFalse(parsed.laps[0].valid)
                self.assertEqual(parsed.laps[0].status, 'VALIDITY_UNKNOWN')
                self.assertFalse(parsed.metadata['lmu_lap_support'][0]['clean_claim_supported'])
                if source == 'In Pits':
                    # This native gap contains no output tick. Actual held0
                    # observations stay0; interval evidence refuses the lap.
                    np.testing.assert_array_equal(parsed.channels['OnPitRoad'], 0.)
                    self.assertEqual(parsed.metadata['lmu_pit_interval_support']['unknown_intervals_s'],
                                     [[START+10.001, START+10.002]])
                    self.assertFalse(parsed.metadata['lmu_lap_support'][0]['full_native_pit_support'])
                else:
                    self.assertTrue(np.any(np.isnan(parsed.channels['PlayerTrackSurface'][:parsed.laps[0].end_idx])))
                self.assertTrue(any(lap.valid for lap in parsed.laps[1:]))
                copy.unlink()

    def test_supported_clean_zero_pit_and_native_verdicts(self):
        parsed = self.parse()
        self.assertTrue(all(lap.valid for lap in parsed.laps))
        self.assertTrue(all(lap.pit_samples == 0 for lap in parsed.laps))
        self.assertTrue(np.all(parsed.channels['OnPitRoad'] == 0))
        with patch('lmu_lap_verdicts.verdicts_for', return_value={1:(True,LAP_S)}):
            self.assertTrue(all(not lap.valid for lap in self.parse().laps[:3]))
        with duckdb.connect(str(self.path)) as db:
            db.execute('DROP TABLE "In Pits"')
        with patch('lmu_lap_verdicts.verdicts_for', return_value={i:(False,LAP_S) for i in range(5)}):
            parsed = self.parse()
        self.assertFalse(any(lap.valid for lap in parsed.laps))
        self.assertTrue(all(r['native_verdict_invalid'] is False for r in parsed.metadata['lmu_lap_support']))

    def test_known_pit_and_invalid_boolean_samples_do_not_become_clean(self):
        with duckdb.connect(str(self.path)) as db:
            db.execute('UPDATE "In Pits" SET value=1')
        self.assertFalse(any(lap.valid for lap in self.parse().laps))
        for invalid in (None, -1., 2.):
            with duckdb.connect(str(self.path)) as db:
                db.execute('UPDATE "In Pits" SET value=?', [invalid])
            parsed = self.parse()
            self.assertTrue(np.all(np.isnan(parsed.channels['OnPitRoad'])))
            self.assertFalse(any(lap.valid for lap in parsed.laps))


@unittest.skipUnless(duckdb, 'DuckDB unavailable')
class LmuCanonicalSelectionContracts(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder/'recording.duckdb'
        make_circuit(self.path, off_lap=99)

    def client(self, reader_factory=LmuTelemetryReader, paths=None):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from lmu_routes import LmuRoutesServices, register_routes
        from lmu_practice_store import LmuPracticeStore
        from lmu_corner_names import LmuCornerNamesStore
        app = FastAPI()
        register_routes(app, LmuRoutesServices(discover_dirs=lambda: (), list_files=lambda _: paths or [self.path],
            reader_factory=reader_factory, dependency_check=lambda: None,
            practice_store=LmuPracticeStore(self.folder/'practice.sqlite3'),
            corner_names_store=LmuCornerNamesStore(self.folder/'corners.json')))
        client = TestClient(app)  # No lifespan entry or real backend service.
        self.addCleanup(client.close)
        return client

    @staticmethod
    def request(client, route, keys, laps):
        root = '/api/lmu/telemetry/'
        if route in ('replay', 'corner-consistency'):
            return client.post(root+route, json={'selections': [dict(file_id=k, lap_number=n) for k,n in zip(keys,laps)]})
        names = ('reference_lap', 'target_lap') if route == 'compare-files' else ('reference_lap_number', 'target_lap_number')
        return client.get(root+route, params=dict(reference_file_id=keys[0], target_file_id=keys[1],
            **{names[0]:laps[0], names[1]:laps[1]}, channel_name='Fuel Level'))

    def test_all_four_routes_reject_filename_and_legacy_aliases(self):
        from lmu_routes import _file_id
        client = self.client()
        for route in ('replay', 'corner-consistency', 'compare-files', 'vehicle-comparison'):
            keys, laps = [_file_id(self.path), self.path.name], [1,1]
            if route == 'corner-consistency':
                keys += [_file_id(self.path)]
                laps += [2]
            with self.subTest(route=route):
                result = self.request(client, route, keys, laps)
                self.assertEqual(result.status_code, 422, result.text)
                self.assertIn('같은', result.json()['detail'])

    def test_all_four_routes_preserve_distinct_measured_laps_and_legacy_forms(self):
        from lmu_routes import _file_id
        client = self.client()
        for route in ('replay', 'corner-consistency', 'compare-files', 'vehicle-comparison'):
            keys, laps = [_file_id(self.path), self.path.name], [1,2]
            if route == 'corner-consistency':
                keys += [self.path.name]
                laps += [3]
            with self.subTest(route=route):
                result = self.request(client, route, keys, laps)
                self.assertEqual(result.status_code, 200, result.text)
                if route == 'vehicle-comparison':
                    self.assertEqual(result.json()['comparison']['status'], 'AVAILABLE')

    def test_windows_case_and_content_copy_aliases_are_one_measurement(self):
        from lmu_routes import _file_id, _path_identity
        self.assertEqual(_path_identity(self.path), _path_identity(self.folder/'sub'/ '..' /self.path.name))
        copy = self.folder/'copy.duckdb'
        shutil.copy2(self.path, copy)
        client = self.client(paths=[self.path, copy])
        for alias in (self.path.stem.upper()+'.duckdb', copy.name, _file_id(copy)):
            for route in ('replay', 'corner-consistency', 'compare-files', 'vehicle-comparison'):
                keys, laps = [self.path.name, alias], [1,1]
                if route == 'corner-consistency':
                    keys += [self.path.name]
                    laps += [2]
                with self.subTest(alias=alias, route=route):
                    result = self.request(client, route, keys, laps)
                    self.assertEqual(result.status_code, 422, result.text)

    def test_actual_segment_identity_precedes_duplicate_counting(self):
        class LabelAliasReader(LmuTelemetryReader):
            def analysis_lap(self, number):
                return super().analysis_lap(1 if number == 2 else number)
        client = self.client(reader_factory=LabelAliasReader)
        for route in ('replay', 'corner-consistency', 'compare-files', 'vehicle-comparison'):
            laps = [1,2,3] if route == 'corner-consistency' else [1,2]
            with self.subTest(route=route):
                result = self.request(client, route, [self.path.name]*len(laps), laps)
                self.assertEqual(result.status_code, 422, result.text)

    def test_same_size_mtime_content_change_is_refused_before_next_parse(self):
        original = self.path.read_bytes()
        class ChangedReader(LmuTelemetryReader):
            def analysis_lap(reader, number):
                result = super(ChangedReader, reader).analysis_lap(number)
                stat = reader.path.stat()
                data = bytearray(reader.path.read_bytes())
                data[-1] ^= 1
                reader.path.write_bytes(data)
                os.utime(reader.path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                return result
        client = self.client(reader_factory=ChangedReader)
        for route in ('replay', 'corner-consistency', 'compare-files', 'vehicle-comparison'):
            self.path.write_bytes(original)
            laps = [1,2,3] if route == 'corner-consistency' else [1,2]
            with self.subTest(route=route):
                result = self.request(client, route, [self.path.name]*len(laps), laps)
                self.assertEqual(result.status_code, 422, result.text)
                self.assertIn('파일이 변경', result.json()['detail'])

    def test_resolver_missing_and_reader_source_substitution(self):
        other = self.folder/'other.duckdb'
        make_circuit(other, off_lap=99)
        client = self.client(reader_factory=lambda _: LmuTelemetryReader(other))
        result = self.request(client, 'replay', [self.path.name]*2, [1,2])
        self.assertEqual(result.status_code, 422)
        self.assertIn('원본', result.json()['detail'])
        result = self.request(client, 'replay', ['missing.duckdb', self.path.name], [1,2])
        self.assertEqual(result.status_code, 404)


@unittest.skipUnless(duckdb, 'DuckDB unavailable')
class LmuHeldSafetyBoundaryContracts(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def circuit(self, name, clock_phase=0.):
        """Full native format with three exactly aligned ten-second laps."""
        path = self.folder/(name+'.duckdb')
        start = 10.+clock_phase
        with duckdb.connect(str(path)) as db:
            db.execute('CREATE TABLE metadata(key VARCHAR,value VARCHAR)')
            db.executemany('INSERT INTO metadata VALUES (?,?)', [
                ('TrackName','Aligned boundary circuit'), ('CarName','Boundary GT3'), ('SessionType','Practice')])
            db.execute('CREATE TABLE channelsList(channelName VARCHAR,frequency DOUBLE,unit VARCHAR)')
            for source,unit,values in [
                ('GPS Time','s',start+np.arange(3201)/100),
                ('Lap Dist','m',np.mod(np.arange(3201)/100,10)*100),
                ('Ground Speed','m/s',np.full(3201,100.)),
                ('Path Lateral','m',np.zeros(3201)), ('Track Edge','m',np.full(3201,6.))]:
                db.execute('INSERT INTO channelsList VALUES (?,?,?)', [source,100,unit])
                db.execute(f'CREATE TABLE "{source}" AS SELECT unnest(?)::DOUBLE AS value', [values.tolist()])
            for source,rows in {
                'Lap':[(start+10*i,i) for i in range(4)],
                'Lap Time':[(start,0)]+[(start+10*i,10) for i in range(1,4)], 'In Pits':[(start,0)]}.items():
                db.execute(f'CREATE TABLE "{source}" (ts DOUBLE,value DOUBLE)')
                db.executemany(f'INSERT INTO "{source}" VALUES (?,?)', rows)
        return path

    def held_case(self, clean, name, start, end, expected):
        path = self.folder/(name+'.duckdb')
        shutil.copy2(clean, path)
        with duckdb.connect(str(path)) as db:
            db.execute('DELETE FROM "In Pits" WHERE ts=?', [start])
            db.execute('INSERT INTO "In Pits" VALUES (?,NULL),(?,0)', [start,end])
        baseline = LmuIbtReader(clean).parse()
        parsed = LmuIbtReader(path).parse()
        times = parsed.channels['SessionTime']
        self.assertEqual([lap.valid for lap in parsed.laps], expected)
        self.assertEqual([(lap.start_idx,lap.end_idx,lap.lap_time_s) for lap in parsed.laps],
                         [(lap.start_idx,lap.end_idx,lap.lap_time_s) for lap in baseline.laps])
        np.testing.assert_array_equal(times, baseline.channels['SessionTime'])
        # Check every held tick on both sides, including early restoration
        # before the next tick. Native interval support must still see gaps
        # even when none of these actual output ticks falls inside them.
        unknown = (times >= start) & (times < end)
        np.testing.assert_array_equal(parsed.channels['OnPitRoad'][~unknown], 0.)
        self.assertTrue(np.all(np.isnan(parsed.channels['OnPitRoad'][unknown])))
        np.testing.assert_array_equal(parsed.channels['PlayerTrackSurface'][~unknown], 3.)
        np.testing.assert_array_equal(parsed.channels['IsOnTrack'][~unknown], 1.)
        contract = parsed.metadata['lmu_pit_interval_support']
        self.assertEqual(contract, dict(schema_version=1, policy='NATIVE_HELD_INTERVALS_V1',
            source_name='In Pits', time_unit='s', interval_semantics='[start,end)',
            coverage_s=[float(times[0]), float(times[0]+32)],
            unknown_intervals_s=[[start,end]], pit_intervals_s=[]))
        for lap,wanted,info in zip(parsed.laps,expected,parsed.metadata['lmu_lap_support']):
            self.assertEqual(lap.status, 'VALID' if wanted else 'VALIDITY_UNKNOWN')
            self.assertEqual(lap.pit_samples, 0 if wanted else None)
            self.assertEqual(info['full_native_pit_support'], wanted)
            window = slice(lap.start_idx,lap.end_idx+1)
            supported = int(np.count_nonzero(np.isfinite(parsed.channels['OnPitRoad'][window])))
            self.assertEqual(info['pit_supported_samples'], supported)
            self.assertEqual(info['full_pit_support'], wanted and supported == info['sample_count'])
        self.assertTrue(parsed.laps[-1].valid, 'A later supported lap must recover')
        return parsed

    def test_full_parser_held_half_open_boundaries_at_multiple_clock_phases(self):
        for clock_phase in (0., .003, .01, .016):
            clean = self.circuit('clean-'+str(clock_phase),clock_phase)
            control = LmuIbtReader(clean).parse()
            self.assertEqual([lap.valid for lap in control.laps], [True,True,True])
            start = 10.+clock_phase
            cases = [
                ('at-left',start,start+.001,[False,True,True]),
                ('at-right',start+10,start+10.001,[True,False,True]),
                ('after-right',start+10.001,start+10.002,[True,False,True]),
                ('crossing-right',start+9.999,start+10.001,[False,False,True]),
                ('interior-subtick',start+5.001,start+5.002,[False,True,True])]
            for name,left,right,expected in cases:
                with self.subTest(clock_phase=clock_phase,case=name):
                    parsed = self.held_case(clean,name+'-'+str(clock_phase),left,right,expected)
                    if name in ('at-right','after-right'):
                        self.assertEqual(parsed.channels['OnPitRoad'][599], 0.)
                        self.assertEqual(parsed.metadata['lmu_lap_support'][0]['pit_supported_samples'],600)
                        self.assertEqual(parsed.channels['SessionTime'][599],start+599/60)

    def test_full_parser_interior_1ms_gaps_at_multiple_uniform_phases(self):
        clean = self.circuit('interior-clean')
        for phase in (0., .001, .003, 1/240, 1/120, 1/60-.0005, 1/60):
            start = 15.+phase
            with self.subTest(phase=phase):
                self.held_case(clean,'interior-'+str(phase),start,start+.001,[False,True,True])

    def test_full_parser_wave1_restoration_and_second_lap_boundary(self):
        for phase in (0., .003, .01, .016):
            clean = self.circuit('wave1-clean-'+str(phase),phase)
            at = 10.+phase
            boundary = at+10
            # Original wave1's six cases at each of four clock phases.
            cases = [
                ('restore-before',boundary-.001,boundary-.0005,[False,True,True]),
                ('restore-at',boundary-.001,boundary,[False,True,True]),
                ('at-boundary',boundary,boundary+.001,[True,False,True]),
                ('crossing',boundary-.001,boundary+.001,[False,False,True]),
                ('interior-1ms',at+5.001,at+5.002,[False,True,True]),
                ('left-1ms',at,at+.001,[False,True,True]),
                ('second-restore-before',at+19.999,at+19.9995,[True,False,True]),
                ('second-restore-at',at+19.999,at+20,[True,False,True])]
            for name,left,right,expected in cases:
                with self.subTest(phase=phase,case=name):
                    self.held_case(clean,name+'-'+str(phase),left,right,expected)

    def test_full_parser_final_lap_unknown_at_and_across_second_boundary(self):
        clean = self.circuit('second-boundary-clean')
        for name,left,right,expected in [
                ('at',30.,30.001,[True,True,False]),
                ('after',30.001,30.002,[True,True,False]),
                ('crossing',29.999,30.001,[True,False,False])]:
            with self.subTest(case=name):
                path = self.folder/('second-boundary-'+name+'.duckdb')
                shutil.copy2(clean,path)
                with duckdb.connect(str(path)) as db:
                    db.execute('INSERT INTO "In Pits" VALUES (?,NULL),(?,0)',[left,right])
                parsed = LmuIbtReader(path).parse()
                self.assertEqual([lap.valid for lap in parsed.laps],expected)
                times = parsed.channels['SessionTime']
                np.testing.assert_array_equal(parsed.channels['OnPitRoad'][(times<left)|(times>=right)],0.)
                self.assertEqual([r['full_native_pit_support'] for r in parsed.metadata['lmu_lap_support']],expected)

    def test_full_parser_interval_metadata_missing_unsupported_prefix_and_pit(self):
        for name,rows,unit,unknown,pit in [
                ('absent',None,None,[[10.,42.]],[]),
                ('empty',[],None,[[10.,42.]],[]),
                ('unsupported',[(10.,0.)],'unsupported',[[10.,42.]],[]),
                ('prefix',[(10.001,0.)],None,[[10.,10.001]],[]),
                ('tail',[(10.,0.),(39.999,None)],None,[[39.999,42.]],[]),
                ('pit-subtick',[(10.,0.),(15.001,1.),(15.002,0.)],None,[],[[15.001,15.002]]),
                ('clipped',[(9.,None),(10.001,0.),(41.999,1.),(43.,0.)],None,
                 [[10.,10.001]],[[41.999,42.]]),
                ('invalid-coalesced',[(10.,0.),(15.001,-1.),(15.002,None),(15.003,2.),(15.004,0.)],None,
                 [[15.001,15.004]],[])]:
            with self.subTest(case=name):
                path = self.circuit('metadata-'+name)
                with duckdb.connect(str(path)) as db:
                    db.execute('DROP TABLE "In Pits"')
                    if rows is not None:
                        db.execute('CREATE TABLE "In Pits"(ts DOUBLE,value DOUBLE)')
                        if rows:
                            db.executemany('INSERT INTO "In Pits" VALUES (?,?)',rows)
                    if unit:
                        db.execute('INSERT INTO channelsList VALUES (?,?,?)',['In Pits',1.,unit])
                parsed = LmuIbtReader(path).parse()
                contract = parsed.metadata['lmu_pit_interval_support']
                self.assertEqual(contract,dict(schema_version=1,policy='NATIVE_HELD_INTERVALS_V1',
                    source_name='In Pits',time_unit='s',interval_semantics='[start,end)',
                    coverage_s=[10.,42.],unknown_intervals_s=unknown,pit_intervals_s=pit))
                times = parsed.channels['SessionTime']
                if not rows or unit:
                    self.assertTrue(np.all(np.isnan(parsed.channels['OnPitRoad'])))
                elif rows:
                    stamps = np.array([r[0] for r in rows])
                    values = np.array([np.nan if r[1] not in (0.,1.) else r[1] for r in rows])
                    indices = np.searchsorted(stamps,times,side='right')-1
                    expected = np.full(len(times),np.nan)
                    known = indices>=0
                    expected[known] = values[indices[known]]
                    np.testing.assert_array_equal(parsed.channels['OnPitRoad'],expected)
                if name in ('absent','empty','unsupported'):
                    self.assertFalse(any(lap.valid for lap in parsed.laps))
                elif name == 'pit-subtick':
                    np.testing.assert_array_equal(parsed.channels['OnPitRoad'],0.)
                    self.assertFalse(parsed.laps[0].valid)
                    self.assertTrue(parsed.laps[1].valid)

    def test_full_parser_interval_coverage_stops_at_verified_clock_prefix(self):
        path = self.circuit('clock-prefix')
        with duckdb.connect(str(path)) as db:
            db.execute('UPDATE "GPS Time" SET value=42.7 WHERE rowid=3200')
        parsed = LmuIbtReader(path).parse()
        self.assertEqual(parsed.metadata['analysis_clock_status'],'VERIFIED_PREFIX')
        self.assertEqual(parsed.metadata['lmu_pit_interval_support']['coverage_s'],[10.,10.+3199/100])
        self.assertEqual(parsed.metadata['lmu_pit_interval_support']['unknown_intervals_s'],[])
        self.assertTrue(all(lap.valid for lap in parsed.laps))

    def test_full_parser_continuous_unknown_keeps_interpolation_neighbor_support_rule(self):
        path = self.circuit('continuous')
        with duckdb.connect(str(path)) as db:
            db.execute('UPDATE "Path Lateral" SET value=NULL WHERE rowid=1000')
        parsed = LmuIbtReader(path).parse()
        self.assertEqual([lap.valid for lap in parsed.laps], [False,False,True])
        self.assertEqual(parsed.channels['OnPitRoad'][599],0.)
        self.assertTrue(np.isnan(parsed.channels['PlayerTrackSurface'][599]))
        self.assertTrue(np.isnan(parsed.channels['PlayerTrackSurface'][600]))
        self.assertFalse(parsed.metadata['lmu_lap_support'][0]['full_native_edge_support'])
        self.assertTrue(parsed.laps[2].valid)


if __name__ == '__main__':
    unittest.main()
