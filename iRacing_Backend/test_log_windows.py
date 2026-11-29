"""Export excerpts never join gaps or pick an ambiguous clock epoch."""
import unittest

from log_windows import select_windows


class WindowTests(unittest.TestCase):
    def test_clock_rewind_does_not_assign_radio_to_an_arbitrary_epoch(self):
        rows=[{'t':i/10} for i in range(100)]*2
        selected,meta=select_windows({},rows,[dict(key='fuel_critical',session_time=5)],2)
        self.assertEqual(meta['source_segments'],2)
        self.assertEqual(meta['unaligned_radio_events'],1)
        self.assertFalse(meta['complete_history'])
        self.assertEqual(selected,[r for s in meta['segments'] for r in rows[s['start']:s['stop']]])
        self.assertTrue(all(s['stop']<=100 or s['start']>=100 for s in meta['segments']))

    def test_pit_and_large_gap_preserve_original_rows_and_discontinuities(self):
        header={'own_fields':['on_pit_road']}
        rows=[{'t':i/10 if i<50 else i/10+10,'own':[40<=i<60]} for i in range(100)]
        selected,meta=select_windows(header,rows,[],8)
        self.assertTrue(all(rows[i] in selected for i in (0,39,40,49,50,59,60,99)))
        self.assertEqual(meta['source_segments'],2)
        self.assertTrue(all(s['stop']<=50 or s['start']>=50 for s in meta['segments']))
        self.assertEqual(meta['omitted_rows'],100-len(selected))


if __name__=='__main__':
    unittest.main()
