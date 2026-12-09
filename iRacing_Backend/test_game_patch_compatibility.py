"""2027 S1 / LMU 1.5 boundaries using synthetic files and SDK frames."""
import json
from pathlib import Path
import sqlite3
import struct
import tempfile
import unittest

import numpy as np

from ibt_reader import IBTReader
from analysis_support import FileMetadataIndex
from tire_reader.pressure_floor import PressureFloors, read_ibt_setup
from tire_reader.snapshot import WHEELS


def session_bytes(name='김민수', encoding='utf-8'):
    text = '''---
WeekendInfo:
 Encoding: UTF8
 TrackName: test
SessionInfo:
 Sessions:
 - SessionNum: 0
   SessionType: Race
DriverInfo:
 DriverCarIdx: 70
 Drivers:
 - CarIdx: 70
   UserName: "%s"
   Initials: ?
   CarPath: bmwm4gt3
   CarScreenName: BMW M4 GT3
   CarClassShortName: GT3
   CarClassID: 1
 - CarIdx: 103
   CarClassID: 1
   CarClassShortName: GT3
CarSetup:
 Tires:
  LeftFront:
   StartingPressure: 159 kPa
  RightFront:
   StartingPressure: 159 kPa
  LeftRear:
   StartingPressure: 159 kPa
  RightRear:
   StartingPressure: 159 kPa
...
''' % name
    if encoding != 'utf-8':
        text = text.replace(' Encoding: UTF8\n', '')
    return text.encode(encoding) + b'\0\0'


def write_ibt(path, raw):
    """One 104-car integer array; original sample axis is never resampled."""
    session_at = 144 + 3 * 144
    data_at = session_at + len(raw)
    record_size = 8 + 104 * 8
    header = bytearray(144)
    struct.pack_into('<10i', header, 0, 2, 1, 60, 1, len(raw), session_at, 3, 144, 1, record_size)
    struct.pack_into('<i', header, 40, data_at)
    variables = bytearray(432)
    for i, (kind, offset, count, name) in enumerate(((5, 0, 1, b'SessionTime'), (2, 8, 104, b'CarIdxPosition'),
                                                   (2, 424, 104, b'CarIdxClassPosition'))):
        struct.pack_into('<4i', variables, i * 144, kind, offset, count, 0)
        variables[i * 144 + 16:i * 144 + 16 + len(name)] = name
    records = b''.join(struct.pack('<d208i', at, *range(1, 105), *range(1, 105)) for at in (10., 11., 12.))
    path.write_bytes(header + variables + raw + records)


class SessionEncodingTests(unittest.TestCase):
    def test_utf8_bom_padding_legacy_punctuation_and_placeholder(self):
        import ibt_reader
        import yaml
        for name, encoding in (('김민수', 'utf-8'), ('Łukasz Nowak', 'utf-8'), ('José “Joe” €', 'cp1252')):
            with self.subTest(name=name):
                raw = session_bytes(name, encoding)
                if encoding == 'utf-8':
                    raw = b'\xef\xbb\xbf' + raw
                text = ibt_reader.decode_iracing_session_bytes(raw)
                text, _ = ibt_reader.sanitize_iracing_session_yaml(text)
                info = yaml.load(text, Loader=ibt_reader._YAML_LOADER)
                self.assertEqual(info['DriverInfo']['Drivers'][0]['UserName'], name)
                self.assertEqual(info['DriverInfo']['Drivers'][0]['Initials'], '?')

    def test_undefined_legacy_bytes_do_not_poison_other_session_fields(self):
        import ibt_reader
        import yaml
        text = ibt_reader.decode_iracing_session_bytes(b'DriverInfo:\n Label: Jos\xe9\x81\n')
        self.assertEqual(yaml.safe_load(text)['DriverInfo']['Label'], 'José')

    def test_full_ibt_preserves_setup_unicode_and_104_car_samples(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'new.ibt'
            write_ibt(path, session_bytes())
            original = path.read_bytes()
            parsed = IBTReader(path).parse(requested_channels=('SessionTime', 'CarIdxPosition'))
            self.assertEqual(parsed.session_info['DriverInfo']['Drivers'][0]['UserName'], '김민수')
            self.assertIn('Tires', parsed.setup)
            self.assertEqual(parsed.variables['CarIdxPosition'].count, 104)
            self.assertNotIn('CarIdxPosition', parsed.channels)  # Arrays have a dedicated reader.
            from race_positions import _native
            positions = _native(parsed)
            self.assertEqual(positions['status'], 'READY')
            self.assertEqual({row['id'] for row in positions['series']}, {'70', '103'})
            self.assertEqual(positions['series'][-1]['points'][-1][1], 104)
            np.testing.assert_array_equal(parsed.channels['SessionTime'], [10., 11., 12.])
            self.assertEqual(path.read_bytes(), original)

    def test_fast_file_list_and_pressure_floor_keep_multiplayer_setup(self):
        import backend_api as api
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'new.ibt'
            write_ibt(path, session_bytes())
            self.assertEqual(read_ibt_setup(path), ('bmwm4gt3', dict.fromkeys(WHEELS, 159.)))
            preview = api.quick_file_visibility(path, cache=False)
            self.assertEqual(preview['car_name'], 'BMW M4 GT3')
            self.assertEqual(preview['car_path'], 'bmwm4gt3')

    def test_old_metadata_and_failed_pressure_cache_are_rechecked(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            index = FileMetadataIndex(root / 'index.sqlite3')
            old_ibt, current_lmu = ('old.ibt', 100, 200), ('current.duckdb', 100, 200)
            index.put(current_lmu, {'status': 'READY'})
            with index._connect() as connection:
                connection.execute('INSERT INTO files VALUES (?,?,?,?,?)', (*old_ibt, 5, '{}'))
            self.assertIsNone(index.get(old_ibt))
            self.assertEqual(index.get(current_lmu), {'status': 'READY'})
            path = root / 'new.ibt'
            write_ibt(path, session_bytes())
            cache = root / 'floors.json'
            cache.write_text(json.dumps({'version': 1, 'files': {str(path): {
                'size': path.stat().st_size, 'mtime': path.stat().st_mtime,
                'car': None, 'cold_kpa': {}}}}), encoding='utf-8')
            floors = PressureFloors(cache, [root])
            self.assertEqual(floors.scan(), 1)
            self.assertEqual(floors.lowest('bmwm4gt3')[0], dict.fromkeys(WHEELS, 159.))


class PlayerClassStartTests(unittest.TestCase):
    def test_global_green_waits_for_explicit_player_formation_then_starts(self):
        from test_lmu_irsdk import adapter, frame, read_all
        sdk, now = adapter([frame(individual_phase=3), frame(101., individual_phase=4), frame(102., individual_phase=5)])
        self.addCleanup(sdk.shutdown)
        read_all(sdk, now, 1)
        self.assertEqual(sdk['SessionState'], 3)
        self.assertFalse(sdk['SessionFlags'] & 0x4)
        self.assertTrue(sdk['SessionFlags'] & 0x10000000)
        read_all(sdk, now, 1)
        self.assertEqual(sdk['SessionState'], 3)
        read_all(sdk, now, 1)
        self.assertEqual(sdk['SessionState'], 4)
        self.assertTrue(sdk['SessionFlags'] & 0x4)
        self.assertEqual(sdk.snapshot['session_phase'], 5)
        self.assertEqual(sdk.snapshot['individual_phase'], 5)

    def test_caution_red_finish_pause_and_nonrace_remain_global(self):
        from test_lmu_irsdk import adapter, frame, read_all
        for phase, session, expected in ((6, 10, 4), (7, 10, 4), (8, 10, 5), (5, 1, 4), (3, 10, 3)):
            with self.subTest(phase=phase, session=session):
                sdk, now = adapter([frame(phase=phase, session=session, individual_phase=3)])
                self.addCleanup(sdk.shutdown)
                read_all(sdk, now, 1)
                self.assertEqual(sdk['SessionState'], expected)

    def test_missing_and_special_individual_values_keep_existing_fallback(self):
        from test_lmu_irsdk import adapter, frame, read_all
        from lmu_frame import normalise
        for value in (None, 0, 9, 10, 11, 12, -1, True, '3'):
            with self.subTest(value=value):
                sdk, now = adapter([frame(individual_phase=value)])
                self.addCleanup(sdk.shutdown)
                read_all(sdk, now, 1)
                self.assertEqual(sdk['SessionState'], 4)
        self.assertIsNone(normalise(frame(individual_phase=12)).get('individual_phase'))

    def test_installed_sdk_reads_the_players_phase_not_the_leaders(self):
        from test_lmu_python_reader import base_frame
        from lmu_python_reader import FrameProcessor
        from lmu_sdk_layout import load_layout
        layout = load_layout()
        data = base_frame(layout)
        data.set('scoring.scoringInfo.mGamePhase', 5)
        data.set('scoring.vehScoringInfo[0].mIndividualPhase', 3)
        data.set('scoring.vehScoringInfo[1].mIndividualPhase', 5)
        processor = FrameProcessor(layout)
        result = processor.process_frame(bytes(data.data))
        self.assertEqual(result['session_phase'], 5)
        self.assertEqual(result['individual_phase'], 3)


class ExpandedPacingTests(unittest.TestCase):
    def test_player_above_63_uses_the_published_array_length(self):
        from oval_spotter import read_pacing
        source = {'CarIdxPaceLine': [0] * 104, 'CarIdxPaceRow': [0] * 104, 'CarIdxPaceFlags': [0] * 104}
        source['CarIdxPaceFlags'][70] = 4
        self.assertEqual(read_pacing(source, set(source), 70)['player_pace_flags'], 4)
        self.assertIsNone(read_pacing(source, set(source), 104)['player_pace_flags'])


class CurrentWeatherTests(unittest.TestCase):
    def test_current_track_conditions_cannot_fill_a_missing_air_forecast(self):
        from test_tire_weather_panel import panel_words
        from tire_reader.weather_panel import parse_panel
        words = [(t, x, y, w, h) for t, x, y, w, h in panel_words() if y not in (164,)]
        words += [('Track', 20, 280, 35, 14), ('Temp', 60, 280, 35, 14)]
        for i in range(6):
            words.append(('40C', 237 + i * 65, 280, 30, 14))
        self.assertIsNone(parse_panel(words))

    def test_current_row_does_not_pollute_a_complete_forecast(self):
        from test_tire_weather_panel import panel_words
        from tire_reader.weather_panel import parse_panel
        words = panel_words() + [('Track Temp', 20, 280, 90, 14), ('40C', 237, 280, 30, 14), ('99%', 260, 280, 30, 14)]
        result = parse_panel(words)
        self.assertEqual(result['columns'][0]['air_c'], 19.)
        self.assertEqual(result['columns'][0]['rain_pct'], 0)
        self.assertLess(result['box'][3], 280)
