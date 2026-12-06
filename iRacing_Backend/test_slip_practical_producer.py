"""Practical observation evidence stays separate from physical validation."""
from copy import deepcopy
from dataclasses import replace
import unittest

from slip_history import clean_pass, digest
from slip_live_passes import SlipLivePassProducer, analyze_live_pass
from slip_shadow import SlipShadow
from test_slip_live_passes import IDENTITY, CORNERS, SETUP, sample, feed


def configured():
    result = SlipLivePassProducer()
    result.configure(IDENTITY, 'run-live', CORNERS, 1000., setup=SETUP)
    return result


class PracticalProducerTests(unittest.TestCase):
    def test_actual_complete_windows_without_physical_boundary_certification(self):
        producer = configured()
        jobs, _, _ = feed(producer, [sample(i) for i in range(401)])
        for job in jobs:
            result = analyze_live_pass(job)
            rows = result['exit_rows'] if job.kind == 'exit' else result['rows']
            self.assertTrue(rows)
            for row in rows:
                factual = row['practical']
                self.assertTrue(factual['window_complete'])
                self.assertTrue(factual['phase_complete'])
                self.assertEqual(factual['run_hash'], digest('run-live'))
                self.assertEqual(factual['producer_generation'], producer.generation)
                self.assertFalse(row['checks']['full_window'])
                self.assertFalse(row['checks']['origin_verified'])
                self.assertFalse(row['checks']['geometry_verified'])
                self.assertEqual(clean_pass(row)['practical'], factual)

    def test_phase_quality_does_not_require_unrelated_phase_coverage(self):
        producer = configured()
        jobs, _, _ = feed(producer, [sample(i) for i in range(401)])
        changed = []
        for frame in jobs[-1].frames:
            frame = dict(frame)
            if frame['distance_pct'] < .36:
                frame['vy_mps'] = None
            changed.append(frame)
        result = analyze_live_pass(replace(jobs[-1], frames=tuple(changed)))
        self.assertEqual(result['observations'][0]['summary']['quality'], 'PARTIAL')
        exit_row = next(row for row in result['rows'] if row['phase'] == 'exit')
        self.assertTrue(exit_row['practical']['phase_complete'])

    def test_stint_stable_across_laps_but_split_by_actual_changes(self):
        producer = configured()
        frames = [sample(i, lap=1+i//400, pct=(i%400)/400) for i in range(1201)]
        jobs, _, _ = feed(producer, frames)
        stints = {job.practical_stint_id for job in jobs}
        self.assertEqual(len(stints), 1)
        self.assertNotIn(None, stints)
        for change in ('pit', 'compound', 'setup', 'gap', 'pause'):
            with self.subTest(change=change):
                producer = configured()
                before, _, _ = feed(producer, frames[:401])
                rest = deepcopy(frames[401:801])
                if change == 'pit':
                    rest[0]['on_pit_road'] = True
                elif change == 'compound':
                    for frame in rest: frame['tire_compound'] = 1
                elif change == 'setup':
                    for frame in rest: frame['setup_fingerprint'] = 'b'*24
                elif change == 'gap': rest = rest[5:]
                else: producer.pause('REPLAY')
                after, _, _ = feed(producer, rest)
                self.assertTrue(after)
                self.assertNotEqual(before[-1].practical_stint_id, after[-1].practical_stint_id)

    def test_practical_contract_drops_unknown_or_malformed_evidence(self):
        jobs, _, _ = feed(configured(), [sample(i) for i in range(401)])
        row = analyze_live_pass(jobs[-1])['rows'][0]
        for change in ({'run_hash':'personal path'}, {'producer_generation':True},
                       {'stint_id':'x'}, {'phase_method':'invented'}, {'schema_version':2}):
            damaged = deepcopy(row)
            damaged['practical'].update(change)
            self.assertNotIn('practical', clean_pass(damaged))
        old = deepcopy(row)
        old.pop('practical')
        self.assertNotIn('practical', clean_pass(old))

    def test_local_invalid_row_does_not_invalidate_other_corners_or_promote(self):
        producer = configured()
        frames = [sample(i, lap=1+i//400, pct=(i%400)/400) for i in range(801)]
        frames[530]['slip_observation']['vx_mps'] = 10.
        jobs, invalid, completed = feed(producer, frames)
        self.assertNotIn((producer.session, 2), invalid)
        self.assertIn((producer.session, 2), completed)
        shadow = SlipShadow()
        shadow.process(shadow.job('run-live', dict(jobs=tuple(jobs), invalidate_laps=invalid,
            completed_laps=completed), {}, producer.status()))
        invalid_rows = [row for row in shadow.rows.values() if row['lap'] == 2]
        self.assertTrue(invalid_rows)
        self.assertTrue(all(row['validity'] == 'INVALID' for row in invalid_rows))
        self.assertNotIn((producer.session, 2), shadow.invalidation_context()[2])


if __name__ == '__main__':
    unittest.main()
