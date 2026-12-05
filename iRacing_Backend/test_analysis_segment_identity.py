from dataclasses import replace
import unittest
from unittest.mock import patch
import numpy as np
from test_slip_analysis import api,slip_telemetry
from slip_analysis import corner_summary


class SegmentIdentityTests(unittest.TestCase):
    def data(self):
        data=slip_telemetry()
        full=data.laps[0]
        fragment=replace(full,end_idx=20,complete=False,valid=False,status='PARTIAL',lap_time_s=None,end_pct=.003)
        data.laps=[fragment,*data.laps]
        return data,fragment,full

    def test_grid_raw_slip_and_auxiliary_use_the_actual_segment(self):
        data,fragment,full=self.data();analyzer=api.TelemetryAnalyzer(data)
        full_grid=analyzer._lap_grid(full)
        raw=analyzer._raw_lap_for(full_grid)
        self.assertEqual(len(raw.time_s),full.end_idx-full.start_idx+1)
        self.assertEqual(len(analyzer._slip_lap_for(full_grid).time_s),len(raw.time_s))
        fragment_grid=analyzer._lap_grid(fragment)
        self.assertIsNot(full_grid,fragment_grid)
        self.assertEqual(len(analyzer._raw_lap_for(fragment_grid).time_s),21)
        self.assertEqual(len(analyzer._slip_lap_for(fragment_grid).time_s),21)
        self.assertIs(analyzer._lap_grid(full),full_grid)
        analyzer._corner_metrics(full_grid,100,500,900)

    def test_clean_grid_never_replaces_complete_grid_in_shared_cache(self):
        data,fragment,full=self.data();first=api.TelemetryAnalyzer(data)
        full_grid=first._lap_grid(full)
        clean_grid=first._coaching_grid(fragment)
        self.assertIsNot(full_grid,clean_grid)
        self.assertIs(first._lap_grid(full),full_grid)
        second=api.TelemetryAnalyzer(data)
        self.assertIs(second._lap_grid(full),full_grid)
        self.assertEqual(len(second._raw_lap_for(full_grid).time_s),6001)

    def test_mismatched_native_clock_is_unavailable_instead_of_broadcasting_or_resizing(self):
        data,fragment,full=self.data();analyzer=api.TelemetryAnalyzer(data)
        full_grid=analyzer._lap_grid(full);raw=analyzer._raw_lap_for(analyzer._lap_grid(fragment))
        trace=analyzer._slip_for_lap(full)
        result=corner_summary(trace,.1,.2,.3,raw=raw)
        self.assertFalse(result['comparison_eligible'])
        self.assertIn('INPUT_CLOCK_MISMATCH',result['reason_codes'])

    def test_partial_fragment_does_not_inherit_full_lap_roles_or_reproducibility(self):
        data,fragment,full=self.data();analyzer=api.TelemetryAnalyzer(data)
        rows=analyzer._lap_table({'target_lap':1,'target_sample_range':[full.start_idx,full.end_idx],
                                 'profiles':[{'lap_number':1,'reproducible':True}]})
        self.assertEqual(rows[0]['selection_roles'],[])
        self.assertFalse(rows[0]['reproducible'])
        self.assertEqual(rows[1]['selection_roles'],['TARGET'])

    def test_same_length_different_clock_and_short_input_are_not_phase_evidence(self):
        data,fragment,full=self.data();analyzer=api.TelemetryAnalyzer(data)
        raw=analyzer._raw_lap_for(analyzer._lap_grid(full))
        trace=analyzer._slip_for_lap(full)
        for damaged in (replace(raw,time_s=raw.time_s+1),
                        replace(raw,channels={**raw.channels,'Throttle':raw.channels['Throttle'][:20]})):
            with self.subTest(samples=len(damaged.channels['Throttle'])):
                result=corner_summary(trace,.1,.2,.3,raw=damaged)
                self.assertFalse(result['comparison_eligible'])
                self.assertIn('INPUT_CLOCK_MISMATCH',result['reason_codes'])


if __name__=='__main__':unittest.main()
