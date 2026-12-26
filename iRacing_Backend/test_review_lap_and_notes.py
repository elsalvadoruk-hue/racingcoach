"""Cross-car note anchors and repeated iRacing lap numbers, isolated files only."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from corner_notes import CornerNotesStore
from test_lap_overlay import api, three_laps
from fastapi import HTTPException


class ReviewLapAndNotesTests(unittest.TestCase):
    def test_note_keeps_exact_apex_for_narrow_corners_without_changing_the_legacy_key(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'notes.json'
            scope = ('iracing', '123', 'GP')
            saved = CornerNotesStore(path).put(*scope, .123, '제동 표식')
            self.assertEqual(saved['pct'], .125)
            self.assertEqual(saved.get('apex_pct'), .123)
            store = CornerNotesStore(path)
            row, = store.list(*scope)
            self.assertEqual(row['apex_pct'], .123)
            store.put(*scope, row['apex_pct'], '')
            self.assertEqual(store.list(*scope), [])

    def test_own_overlay_resolves_repeated_numbers_by_range_without_ambiguous_fallback(self):
        data = three_laps()
        data.laps[2] = replace(data.laps[2], lap_number=1)
        first, _, last = data.laps
        spans = [[lap.start_idx, lap.end_idx] for lap in (first, last)]
        keys = [f'1@{start}:{end}' for start, end in spans]
        def overlay(**kwargs):
            return api.lap_overlay_payload(data, api.LapOverlayRequest(**kwargs))
        out = overlay(laps=[1, 1], lap_ranges=spans, base_key=keys[1])
        self.assertEqual(list(out['series']), keys)
        self.assertEqual(out['base_key'], keys[1])
        self.assertAlmostEqual(out['series'][keys[0]]['delta'][-1], -1, places=2)
        for bad in ({'laps': [1]}, {'laps': [1], 'lap_ranges': [[0, 4]]}, {'laps': [1, 1], 'lap_ranges': spans[:1]}):
            with self.assertRaises(HTTPException) as error:
                overlay(**bad)
            self.assertEqual(error.exception.status_code, 422)

    def test_overlay_file_picker_keeps_both_recorded_sample_ranges(self):
        data = three_laps()
        data.laps[2] = replace(data.laps[2], lap_number=1)
        rows = api.file_laps_payload(data)['laps']
        self.assertEqual([row.get('sample_range') for row in rows if row['lap_number'] == 1], [[0, 2000], [4002, 6002]])
