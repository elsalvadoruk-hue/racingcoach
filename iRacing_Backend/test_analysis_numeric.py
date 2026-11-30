"""Serialization contracts for the measured-analysis response; no stores or cloud clients."""
import json
import math
import unittest
import numpy as np
from analysis_numeric import json_safe, safe_int, parse_number


class MetadataBoundaryTests(unittest.TestCase):
    def test_nonfinite_and_overflowed_metadata_are_missing_not_measurements(self):
        for value in (math.inf, -math.inf, math.nan, 10 ** 400, '9' * 350 + ' kPa'):
            with self.subTest(value_type=type(value).__name__):
                self.assertIsNone(parse_number(value))
        for value in (math.inf, -math.inf, math.nan):
            with self.subTest(value=value):
                self.assertIsNone(safe_int(value))
        for raw, expected in (('180 kPa', 180.), ('-2.5 mm', -2.5), ('0 L', 0.), (2.25, 2.25)):
            self.assertEqual(parse_number(raw), expected)

    def test_corrupt_numeric_ibt_metadata_does_not_abort_or_escape_as_infinity(self):
        from ibt_reader import IBTReader
        # This metadata-only method does not need to open a recording.
        reader = IBTReader.__new__(IBTReader)
        metadata = reader._extract_metadata({
            'WeekendInfo': {'TrackNumTurns': math.inf, 'TrackLength': '9' * 350 + ' km'},
            'DriverInfo': {'DriverCarFuelMaxLtr': 10 ** 400},
        }, '')
        self.assertIsNone(metadata['track_turns'])
        self.assertIsNone(metadata['track_length_m'])
        self.assertIsNone(metadata['fuel_max_l'])
        json.dumps(metadata, allow_nan=False)


class JsonResponseTests(unittest.TestCase):
    def test_numpy_missing_scalars_cannot_escape_into_json_responses(self):
        for kind in (np.float16, np.float32, np.float64, np.longdouble):
            with self.subTest(kind=kind.__name__):
                values = {'value': kind(1.25), 'missing': kind(np.nan),
                          'positive': kind(np.inf), 'negative': kind(-np.inf)}
                self.assertEqual(json.loads(json.dumps(json_safe(values), allow_nan=False)),
                                 {'value': 1.25, 'missing': None, 'positive': None, 'negative': None})

    def test_nested_measurements_remain_json_serializable_without_losing_missing_values(self):
        value = {1: {'trace': np.array([[1.25, np.nan], [np.inf, -np.inf]]),
                     'lap': np.int64(3), 'valid': np.bool_(True), 'missing': None},
                 'tuple': (np.float32(2.5), False, '관측값')}
        result = json_safe(value)
        expected = {'1': {'trace': [[1.25, None], [None, None]], 'lap': 3, 'valid': True, 'missing': None},
                    'tuple': [2.5, False, '관측값']}
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), expected)

    def test_scalar_subclasses_keep_the_previous_conversion_rules(self):
        class DriverLabel(str):
            pass
        class MeasuredFloat(float):
            pass
        label = DriverLabel('드라이버')
        self.assertIs(json_safe(label), label)
        self.assertEqual(json_safe(MeasuredFloat(1.25)), 1.25)
        self.assertIsNone(json_safe(MeasuredFloat(math.inf)))
        self.assertIs(type(json_safe(np.str_('측정'))), str)
        self.assertIs(type(json_safe(np.float64(1.25))), float)


if __name__ == '__main__':
    unittest.main()
