"""Exit-only contracts; all positive readiness evidence below is synthetic QA."""
from copy import deepcopy
import sys
import unittest

from slip_delivery import SlipDeliveryReplay
from slip_events import (EXIT_FLAGS, OUTCOME_METRICS, build_exit_feedback,
                         build_feedback, clean_exit_observation, clean_presentation)
from slip_history import CHECKS, MAX_ROWS, digest
from slip_hud_bridge import SlipHudBridge
from test_slip_delivery import context, PREFERENCES
from test_slip_events import passes
from test_slip_hud_bridge import evidence, live_view


def exit_observation(row=None):
    row = deepcopy(passes()[-1] if row is None else row)
    row.update(observation_kind='exit', outcome_ready=False, validity='PROVISIONAL',
               corner_complete=True, phase_complete=True, lap_valid_so_far=True)
    row['checks']['full_window'] = False
    for key in OUTCOME_METRICS:
        row['metrics'][key] = None
    return row


def exit_envelope(row=None, history=None):
    return build_exit_feedback(exit_observation() if row is None else row,
                               passes()[:-1] if history is None else history,
                               epoch=1, exit_at=10., corner_label='C5')


class ExitFeedbackTests(unittest.TestCase):
    def test_exit_angle_uses_completed_references_without_future_result(self):
        current = exit_observation(); history = passes()[:-1]
        before = deepcopy((current, history))
        result = exit_envelope(current, history)
        self.assertEqual(result['status'], 'available')
        self.assertEqual(result['sample_count'], 8)
        self.assertEqual(result['event']['kind'], 'border')
        self.assertEqual(result['event']['comparison'], 'within')
        self.assertIsNone(result['event']['delta_s'])
        self.assertIs(result['event']['outcome_ready'], False)
        self.assertIs(result['presentation']['outcome_ready'], False)
        self.assertEqual(clean_presentation(result['presentation'], result['event']), result['presentation'])
        self.assertIn('OUTCOME_NOT_COMPLETED', result['reason_codes'])
        self.assertIn('SYNTHETIC_EVIDENCE_ONLY', result['reason_codes'])
        self.assertFalse(result['coaching_eligible'])
        self.assertEqual((current, history), before)
        for kind in ('card', 'border'):
            self.assertIsNone(build_feedback(current, history, epoch=1, exit_at=10., kind=kind)['event'])

    def test_exit_cannot_carry_any_outcome_result_or_completed_validity(self):
        for key in OUTCOME_METRICS:
            for value in (0., 1., False, float('nan'), 'unavailable'):
                current = exit_observation(); current['metrics'][key] = value
                self.assertIsNone(clean_exit_observation(current), (key, value))
        for changes in ({'observation_kind': 'outcome'}, {'outcome_ready': True},
                        {'validity': 'VALID'}, {'outcome_ready': 0}):
            self.assertIsNone(exit_envelope(dict(exit_observation(), **changes))['event'])

    def test_corner_phase_and_lap_so_far_require_explicit_independent_evidence(self):
        for field in EXIT_FLAGS:
            for missing in (None, False, 1, 'true'):
                current = exit_observation(); current[field] = missing
                self.assertIsNone(exit_envelope(current)['event'], (field, missing))
        for field in CHECKS:
            current = exit_observation(); current['checks'][field] = None
            self.assertIsNone(exit_envelope(current)['event'], field)
        current = exit_observation(); current['checks']['full_window'] = True
        self.assertIsNone(exit_envelope(current)['event'])
        for container, field in (('metrics', 'entry_speed'), ('metrics', 'peak_deg'),
                                 ('conditions', 'fuel'), ('controls', 'abs')):
            current = exit_observation(); current[container][field] = None
            self.assertIsNone(exit_envelope(current)['event'])

    def test_completed_reference_admission_is_unchanged(self):
        for field in ('source', 'phase', 'method', 'scope', 'corner', 'window',
                      'geometry', 'calibration', 'tyre_epoch', 'setup', 'session'):
            history = passes()[:-1]
            history[0][field] = {'source': 'IRACING_IBT', 'phase': 'mid',
                                  'method': 'body_beta_v1'}.get(field, digest(['other', field]))
            self.assertEqual(exit_envelope(history=history)['sample_count'], 7, field)
        for alteration in ('provisional', 'incomplete', 'stability', 'condition', 'exit'):
            history = passes()[:-1]
            if alteration == 'provisional': history[0]['validity'] = 'PROVISIONAL'
            if alteration == 'incomplete': history[0]['checks']['full_window'] = False
            if alteration == 'stability': history[0]['metrics']['settling_s'] = None
            if alteration == 'condition': history[0]['conditions']['fuel'] = 47
            if alteration == 'exit': history[0] = exit_observation(history[0])
            self.assertIsNone(exit_envelope(history=history)['event'], alteration)

    def test_current_future_duplicates_conflicts_and_invalidations_do_not_count(self):
        history = passes()[:-1]
        self.assertEqual(exit_envelope(history=history[:7]*2)['sample_count'], 7)
        self.assertEqual(exit_envelope(history=history*2)['sample_count'], 8)
        conflict = deepcopy(history[0]); conflict['metrics']['peak_deg'] = 8.
        invalid = dict(history[0], validity='INVALID', phase='exit', source='IRACING_IBT')
        for extra in (conflict, invalid):
            self.assertEqual(exit_envelope(history=history+[extra])['sample_count'], 7)
        for replacement in (passes()[-1], dict(history[0], lap=10),
                            dict(history[0], end_s=exit_observation()['start_s'])):
            self.assertEqual(exit_envelope(history=[replacement]+history[1:])['sample_count'], 7)
        invalid_current = dict(passes()[-1], validity='INVALID', phase='mid')
        self.assertEqual(exit_envelope(history=history+[invalid_current])['reason_codes'], ['INVALIDATED_LAP'])

    def test_malformed_exit_and_context_fail_closed(self):
        for value in (None, [], 'wrong', {}):
            self.assertIsNone(clean_exit_observation(value))
            self.assertIsNone(build_exit_feedback(value, passes()[:-1], epoch=1, exit_at=10.)['event'])
        for field, value in (('metrics', []), ('conditions', []), ('source', []),
                             ('start_s', 10**500), ('end_s', float('nan'))):
            current = exit_observation(); current[field] = value
            self.assertIsNone(exit_envelope(current)['event'])
        for history in ('wrong', {}, [passes()[0]]*(MAX_ROWS+1)):
            self.assertIsNone(exit_envelope(history=history)['event'])
        for args in (dict(epoch=True, exit_at=10.), dict(epoch=1, exit_at=float('nan')),
                     dict(epoch=1, exit_at=10., corner_label='unsafe\nlabel')):
            self.assertIsNone(build_exit_feedback(exit_observation(), passes()[:-1], **args)['event'])

    def test_presentation_requires_exact_pending_delta_contract(self):
        result = exit_envelope(); original = result['presentation']; event = result['event']
        for field, values in {'kind': ['card'], 'delta_s': [0., False, float('nan'), ''],
                              'outcome_ready': [None, True, 0]}.items():
            for value in values:
                self.assertIsNone(clean_presentation(dict(original, **{field: value})), (field, value))
        missing = dict(original); missing.pop('delta_s')
        self.assertIsNone(clean_presentation(missing))
        missing = dict(original); missing.pop('outcome_ready')
        self.assertIsNone(clean_presentation(missing))
        for changes in ({'delta_s': 0.}, {'delta_s': float('nan')}, {'outcome_ready': True},
                        {'outcome_ready': 0}, {'window': digest('other')}):
            self.assertIsNone(clean_presentation(original, dict(event, **changes)), changes)
        card = build_feedback(passes()[-1], passes()[:-1], epoch=1, exit_at=10.)
        self.assertIsNone(clean_presentation(card['presentation'], dict(card['event'], outcome_ready=False)))

    def test_delivery_pending_border_expires_and_question_consumes_it(self):
        for now, accepted in ((10., True), (10.5, True), (10.5001, False)):
            delivery = SlipDeliveryReplay()
            self.assertEqual(delivery.offer(exit_envelope(), now, context(), PREFERENCES), accepted)
            active = delivery.tick(now, context(), PREFERENCES)
            if accepted:
                self.assertIsNone(active['delta_s'])
                self.assertIs(active['outcome_ready'], False)
                self.assertIsNone(delivery.tick(now+1.5, context(), PREFERENCES))
        delivery = SlipDeliveryReplay()
        self.assertFalse(delivery.offer(exit_envelope(), 10., context(no_question=False), PREFERENCES))
        self.assertFalse(delivery.offer(exit_envelope(), 10.1, context(), PREFERENCES))
        self.assertIsNone(delivery.tick(10.1, context(), PREFERENCES))

    def test_completed_card_remains_distinct_after_same_pass_exit_signal(self):
        delivery = SlipDeliveryReplay()
        pending = exit_envelope()
        self.assertTrue(delivery.offer(pending, 10., context(), PREFERENCES))
        self.assertEqual(delivery.tick(10., context(), PREFERENCES)['kind'], 'border')
        self.assertIsNone(delivery.tick(11.5, context(), PREFERENCES))
        completed = build_feedback(passes()[-1], passes()[:-1], epoch=1, exit_at=10.)
        self.assertEqual(completed['event']['pass_id'], pending['event']['pass_id'])
        self.assertTrue(delivery.offer(completed, 15., context(), PREFERENCES))
        active = delivery.tick(15., context(), PREFERENCES)
        self.assertEqual(active['kind'], 'card')
        self.assertTrue(active['outcome_ready'])
        self.assertAlmostEqual(active['delta_s'], .07)
        self.assertEqual(len(delivery.policy.seen), 2)


class ExitBridgeTests(unittest.TestCase):
    def setUp(self):
        self.rows = passes(source='IRACING_LIVE')
        self.current = exit_observation(self.rows[-1])
        self.bridge = SlipHudBridge(evidence(self.rows), clock=lambda: 15.)

    def view(self, **publication_changes):
        publication = dict(run_id='run-test', generation=3, serial=1, kind='exit', exit_at=15.,
                           rows=[], exit_rows=[self.current], history=self.rows[:-1], corner_label='C5')
        publication.update(publication_changes)
        return dict(live_view(), _slip_generation=3, _slip_publication=publication)

    def test_explicit_exit_publication_transports_pending_result_and_no_fallback(self):
        frame = self.bridge.sync(self.view(), PREFERENCES)
        self.assertIsNotNone(frame['active'])
        self.assertEqual(frame['active']['remaining_s'], 1.5)
        self.assertIsNone(frame['active']['presentation']['delta_s'])
        self.assertIs(frame['active']['presentation']['outcome_ready'], False)
        self.assertEqual(self.bridge.status()['last_offer_reason'], 'OFFERED')
        self.assertEqual(self.bridge.sequence, 1)
        self.bridge.sync(self.view(), PREFERENCES)
        self.assertEqual(len(self.bridge.delivery.policy.seen), 1)
        for changes in (dict(exit_rows=[], rows=[self.rows[-1]]), dict(kind='outcome', rows=[self.current]),
                        dict(kind='unknown'), dict(generation=2), dict(run_id='wrong')):
            bridge = SlipHudBridge(evidence(self.rows), clock=lambda: 15.)
            self.assertIsNone(bridge.sync(self.view(**changes), PREFERENCES)['active'], changes)

    def test_default_unverified_source_and_unknown_safety_cannot_display(self):
        default = SlipHudBridge(clock=lambda: 15.)
        self.assertIsNone(default.sync(self.view(), PREFERENCES)['active'])
        self.assertFalse(default.live_enabled)
        for source in ('SYNTHETIC', 'IRACING_IBT', 'LMU_PYTHON'):
            wrong = exit_observation(passes(source=source)[-1])
            self.assertIsNone(self.bridge.sync(self.view(exit_rows=[wrong]), PREFERENCES)['active'])
            self.bridge.reset()
        view = self.view(); view['_slip_safety']['no_radio'] = None
        self.assertIsNone(self.bridge.sync(view, PREFERENCES)['active'])
        self.assertIsNone(self.bridge.sync(self.view(), PREFERENCES)['active'])


@unittest.skipUnless(sys.platform == 'win32', 'Native Windows text metrics')
class ExitNativeTests(unittest.TestCase):
    def test_actual_border_renders_without_time_text_then_restores(self):
        from scripts.overlay_slip_replay import render_replay_frames
        from scripts.overlay_preview import render
        from test_slip_native_replay import options
        value = options()
        presentation = dict(exit_envelope()['presentation'], until=11.5, exit_at=10.)
        frames = render_replay_frames(value, [dict(at=10., active=presentation),
                                              dict(at=11.5, active=presentation)])
        baseline = render(value)
        self.assertTrue(frames[0]['active'])
        self.assertEqual(frames[0]['svg'].count('<polyline'), 1)
        self.assertEqual(frames[0]['texts'], baseline['texts'])
        self.assertFalse(frames[1]['active'])
        self.assertEqual(frames[1]['svg'], baseline['svg'])


if __name__ == '__main__':
    unittest.main()
