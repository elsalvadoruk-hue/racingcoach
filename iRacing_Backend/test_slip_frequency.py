"""Five independent comparable outcomes, separate from display delivery success."""
import copy
import unittest

from slip_delivery import SlipDeliveryReplay
from slip_events import build_feedback, build_exit_feedback
from slip_frequency import SlipFrequencyReplay
from slip_history import digest
from test_slip_pipeline import passes
from test_slip_delivery import context, PREFERENCES


def fixture(count=16):
    rows = passes(count)
    for row in rows:
        row['metrics'].update(time_s=10, peak_deg=3, brake_at_turnin=.2)
    return rows


def packet(row, reference):
    return build_feedback(row, reference, epoch=1, exit_at=0)


class SlipFrequencyTests(unittest.TestCase):
    def test_recent_five_independent_outcomes_reduce_stages(self):
        rows = fixture(); p = SlipFrequencyReplay()
        for i, row in enumerate(rows[8:13], 1):
            e = packet(row, rows[:8]); result = p.apply(e['frequency'], e['event'])
            self.assertEqual(result['comparable_count'], i)
            self.assertEqual(result['qualified_count'], i)
            self.assertEqual(result['stage'], 'LEARNING' if i <= 2 else 'CONSOLIDATING' if i < 5 else 'MANUAL_ONLY')
            self.assertFalse(result['coaching_eligible'])
        self.assertFalse(result['automatic_card'])
        self.assertFalse(result['automatic_border'])
        self.assertTrue(result['manual_question_allowed'])

    def test_within_alone_time_speed_and_stability_each_prevent_qualification(self):
        for metric, value in (('time_s', 10.05), ('end_speed', 44), ('corrections', 2),
                               ('relifts', 2), ('settling_s', .6)):
            p = SlipFrequencyReplay(); rows = fixture()
            for row in rows[8:13]:
                row['metrics'][metric] = value
                e = packet(row, rows[:8]); result = p.apply(e['frequency'], e['event'])
            self.assertEqual(result['comparable_count'], 5, metric)
            self.assertEqual(result['qualified_count'], 0, metric)

    def test_missing_measurement_and_exit_do_not_count(self):
        rows = fixture(); p = SlipFrequencyReplay()
        rows[8]['metrics']['time_error_s'] = None
        e = packet(rows[8], rows[:8]); r = p.apply(e['frequency'], e['event'])
        self.assertEqual(r['comparable_count'], 0)
        row = copy.deepcopy(rows[9])
        row.update(validity='PROVISIONAL', observation_kind='exit', outcome_ready=False,
                   corner_complete=True, phase_complete=True, lap_valid_so_far=True)
        row['checks']['full_window'] = False
        for key in ('time_s','time_error_s','end_speed','corrections','relifts','settling_s'): row['metrics'][key] = None
        e = build_exit_feedback(row, rows[:8], epoch=1, exit_at=0)
        r = p.apply(e['frequency'], e['event'])
        self.assertEqual(r['comparable_count'], 0)

    def test_duplicate_conflict_and_late_invalidations_do_not_inflate(self):
        rows = fixture(); p = SlipFrequencyReplay()
        for row in rows[8:13]:
            e = packet(row, rows[:8]); p.apply(e['frequency'], e['event'])
        self.assertEqual(p.apply(e['frequency'], e['event'])['qualified_count'], 5)
        p.invalidate_lap(rows[8]['session'], rows[8]['lap'])
        self.assertEqual(p.apply(e['frequency'], e['event'])['qualified_count'], 4)
        row = copy.deepcopy(rows[12]); row['metrics']['time_s'] = 9
        conflict = packet(row, rows[:8]); r = p.apply(conflict['frequency'], conflict['event'])
        self.assertEqual(r['qualified_count'], 3)
        self.assertEqual(p.apply(e['frequency'], e['event'])['qualified_count'], 3)

    def test_conditions_model_method_session_and_epoch_reset(self):
        for change in ('fuel', 'temp', 'controls', 'method', 'session', 'model', 'epoch'):
            rows = fixture(); p = SlipFrequencyReplay()
            for row in rows[8:11]:
                e = packet(row, rows[:8]); p.apply(e['frequency'], e['event'])
            current, reference = copy.deepcopy(rows[11]), copy.deepcopy(rows[:8])
            if change in ('fuel', 'temp'):
                amount = 7 if change == 'fuel' else 4
                for row in [*reference, current]: row['conditions'][change] += amount
            elif change == 'controls':
                for row in [*reference, current]: row['controls']['bb'] += 1
            elif change in ('method', 'session'):
                for row in [*reference, current]: row[change] = 'body_beta_v1' if change == 'method' else digest(['newsession'])
            elif change == 'model': reference[0]['metrics']['time_s'] = 9.9
            e = packet(current, reference)
            if change == 'epoch':
                e['event']['epoch'] = 2
            r = p.apply(e['frequency'], e['event'])
            self.assertEqual(r['comparable_count'], 1, change)

    def test_stable_support_identity_ignores_unselected_history(self):
        rows = fixture(); current = rows[12]
        a = packet(current, rows[:8])
        rows[8]['metrics']['time_s'] = 11
        b = packet(current, rows[:9])
        self.assertEqual(a['event']['model_id'], b['event']['model_id'])
        rows[0]['metrics']['peak_deg'] += .1
        c = packet(current, rows[:9])
        self.assertNotEqual(a['event']['model_id'], c['event']['model_id'])

    def test_delivery_suppresses_after_three_and_no_display_is_not_a_success(self):
        rows = fixture(); d = SlipDeliveryReplay()
        for row in rows[8:13]:
            now = row['lap']*40.
            e = build_feedback(row, rows[:8], epoch=1, exit_at=now-5)
            accepted = d.offer(e, now, context(lap=row['lap']), PREFERENCES)
            self.assertEqual(accepted, row['lap'] <= 10)
            self.assertEqual(d.tick(now, context(lap=row['lap']), PREFERENCES) is not None, row['lap'] <= 10)
        state = d.snapshot()['frequency']
        self.assertEqual(state['stages']['MANUAL_ONLY'], 1)
        d = SlipDeliveryReplay()
        for row in rows[8:13]:
            now = row['lap']*40.; e = build_feedback(row, rows[:8], epoch=1, exit_at=now-5)
            c = context(lap=row['lap']); c['no_question'] = False
            d.offer(e, now, c, PREFERENCES)
        self.assertEqual(d.snapshot()['frequency']['comparable_count'], 0)

    def test_latest_five_roll_forward_and_cue_cadence_does_not_consume_queries(self):
        rows = fixture(20); p = SlipFrequencyReplay()
        for row in rows[8:11]:
            e = packet(row, rows[:8]); r = p.apply(e['frequency'], e['event'])
        identity = [rows[10][key] for key in ('corner', 'window', 'phase')]
        self.assertTrue(p.allow_cue(*identity, 11))
        self.assertTrue(p.allow_cue(*identity, 11, claim=True))
        self.assertFalse(p.allow_cue(*identity, 12, claim=True))
        self.assertTrue(p.allow_cue(*identity, 13, claim=True))
        for row in rows[11:13]:
            e = packet(row, rows[:8]); r = p.apply(e['frequency'], e['event'])
        self.assertFalse(p.allow_cue(*identity, 20, claim=True))
        for row in rows[13:18]:
            row['metrics']['time_s'] = 11
            e = packet(row, rows[:8]); r = p.apply(e['frequency'], e['event'])
        self.assertEqual(r['comparable_count'], 5)
        self.assertEqual(r['qualified_count'], 0)
        self.assertEqual(r['stage'], 'LEARNING')

    def test_reference_invalidation_withdraws_progress_and_explicit_reset_clears(self):
        rows = fixture(); p = SlipFrequencyReplay()
        for row in rows[8:13]:
            e = packet(row, rows[:8]); p.apply(e['frequency'], e['event'])
        p.invalidate_lap(rows[0]['session'], rows[0]['lap'])
        e = packet(rows[13], rows[:8]); r = p.apply(e['frequency'], e['event'])
        self.assertEqual(r['comparable_count'], 0)
        self.assertIn('REFERENCE_INVALIDATED', r['reason_codes'])
        p.reset(2)
        self.assertEqual(p.snapshot()['scope_count'], 0)
        r = p.apply(e['frequency'], e['event'])
        self.assertIn('OLD_GENERATION', r['reason_codes'])

    def test_phase_duplicate_and_late_packets_never_add_independent_passes(self):
        rows = fixture(); p = SlipFrequencyReplay()
        for row in rows[8:11]:
            e = packet(row, rows[:8]); p.apply(e['frequency'], e['event'])
        # Use an earlier, formerly valid completed packet from the same model.
        older = packet(rows[8], rows[:8]); older['frequency']['row']['metrics']['peak_deg'] = 3.1
        r = p.apply(older['frequency'], older['event'])
        self.assertEqual(r['comparable_count'], 2)  # Conflicting old evidence is withdrawn.
        mid = copy.deepcopy(rows)
        for row in mid: row['phase'] = 'mid'
        e = packet(mid[11], mid[:8]); r = p.apply(e['frequency'], e['event'])
        self.assertEqual(r['comparable_count'], 1)
        self.assertEqual(p.snapshot()['scope_count'], 2)

    def test_condition_drift_against_fixed_anchor_resets_without_new_support(self):
        rows = fixture(); p = SlipFrequencyReplay()
        for i, row in enumerate(rows[8:12]):
            row['conditions']['fuel'] = 34+i*2
            e = packet(row, rows[:8]); r = p.apply(e['frequency'], e['event'])
        self.assertEqual(r['comparable_count'], 4)
        rows[12]['conditions']['fuel'] = 42
        e = packet(rows[12], rows[:8]); r = p.apply(e['frequency'], e['event'])
        self.assertEqual(r['comparable_count'], 1)

    def test_malformed_or_incomplete_frequency_never_claims_progress(self):
        rows = fixture(); original = packet(rows[8], rows[:8]); p = SlipFrequencyReplay()
        for key, value in (('row', []), ('reference_end_s', float('inf')), ('model_id', 'wrong'),
                            ('support_laps', [1, 1, 1]), ('reference_metrics', [])):
            packet_copy = copy.deepcopy(original['frequency']); packet_copy[key] = value
            r = p.apply(packet_copy, original['event'])
            self.assertEqual(r['comparable_count'], 0)
            self.assertFalse(r['success_claim'])

    def test_exit_after_completed_pass_does_not_conflict_and_new_model_resets_at_exit(self):
        rows = fixture(); p = SlipFrequencyReplay()
        for row in rows[8:13]:
            e = packet(row, rows[:8]); p.apply(e['frequency'], e['event'])
        def at_exit(row, reference):
            row = copy.deepcopy(row)
            row.update(validity='PROVISIONAL', observation_kind='exit', outcome_ready=False,
                       corner_complete=True, phase_complete=True, lap_valid_so_far=True)
            row['checks']['full_window'] = False
            for key in ('time_s', 'time_error_s', 'end_speed', 'corrections', 'relifts', 'settling_s'):
                row['metrics'][key] = None
            return build_exit_feedback(row, reference, epoch=1, exit_at=0)
        e = at_exit(rows[12], rows[:8]); r = p.apply(e['frequency'], e['event'])
        self.assertEqual(r['qualified_count'], 5)
        self.assertEqual(p.snapshot()['invalid_lap_count'], 0)
        reference = copy.deepcopy(rows[:8]); reference[0]['metrics']['peak_deg'] += .1
        e = at_exit(rows[13], reference); r = p.apply(e['frequency'], e['event'])
        self.assertEqual(r['qualified_count'], 0)
        self.assertEqual(r['stage'], 'LEARNING')

    def test_late_invalidation_clears_active_delivery_and_never_reappears(self):
        rows = fixture(); d = SlipDeliveryReplay(); row = rows[8]
        e = packet(row, rows[:8]); c = context(lap=row['lap'])
        self.assertTrue(d.offer(e, 5, c, PREFERENCES))
        self.assertIsNotNone(d.tick(5, c, PREFERENCES))
        self.assertTrue(d.invalidate_lap(row['session'], row['lap']))
        self.assertIsNone(d.tick(6, c, PREFERENCES))
        self.assertFalse(d.offer(e, 6, c, PREFERENCES))
        self.assertEqual(d.snapshot()['frequency']['comparable_count'], 0)

    def test_replay_state_is_bounded_and_outside_card_still_surfaces(self):
        rows = fixture(140); p = SlipFrequencyReplay()
        for row in rows[8:]:
            e = packet(row, rows[:8]); p.apply(e['frequency'], e['event'])
        self.assertEqual(p.snapshot()['retained_pass_count'], 120)
        self.assertEqual(p.snapshot()['comparable_count'], 5)
        outside = copy.deepcopy(rows[-1]); outside['lap'] += 1
        outside['start_s'] += 10; outside['end_s'] += 10; outside['metrics']['peak_deg'] = 5
        e = packet(outside, rows[:8]); r = p.apply(e['frequency'], e['event'])
        self.assertEqual(r['qualified_count'], 4)
        self.assertTrue(r['automatic_card'])
        for i in range(65):
            reference, current = copy.deepcopy(rows[:8]), copy.deepcopy(rows[8])
            for row in [*reference, current]: row['corner'] = digest(['corner', i])
            e = packet(current, reference); p.apply(e['frequency'], e['event'])
        self.assertEqual(p.snapshot()['scope_count'], 64)


if __name__ == '__main__': unittest.main()
