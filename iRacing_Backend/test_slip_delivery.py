"""Delivery priority and payload lifecycle tests without a game or audio."""
import unittest

from slip_delivery import SlipDeliveryReplay
from slip_feedback import FLAGS
from slip_history import digest


def context(**changes):
    result = dict.fromkeys(FLAGS, True)
    result.update(epoch=1, lap=9, no_radio=True, no_urgent=True, outside_corner=True,
                  reference_age_s=0., quiet_s=5., since_corner_s=5., next_input_s=8.)
    result.update(changes)
    return result


def envelope(index=1, **changes):
    event = dict(epoch=1, lap=9, pass_id=digest(['pass', index]), model_id=digest(['model', index]),
                 corner=digest(['corner', index]), window=digest('window'), kind='card',
                 comparison='above', exit_at=10., delta_s=.15, outcome_ready=True)
    event.update(changes)
    presentation = {name: event[name] for name in
                    ('epoch', 'lap', 'pass_id', 'model_id', 'corner', 'window', 'kind', 'comparison')}
    presentation.update(schema_version=1, source='SYNTHETIC', method='body_rear_v1',
                        method_label='뒤 슬립 추정', peak_deg=4.8, low_deg=3.3, high_deg=3.9,
                        tolerance_deg=.5, fast_count=3, delta_s=event['delta_s'], phase_label='턴인',
                        corner_label='T5', window_label='진입→출구 100m 뒤',
                        replay_only=True, sample=False, success_claim=False)
    return dict(event=event, presentation=presentation)


PREFERENCES = dict(border=True, card=True)


class SlipDeliveryTests(unittest.TestCase):
    def test_card_has_actual_payload_policy_ttl_and_no_side_effect_capability(self):
        delivery = SlipDeliveryReplay()
        item = envelope()
        item['presentation'].update(until=9999999, action='accelerate', live_coaching_enabled=True)
        self.assertTrue(delivery.offer(item, 15, context(), PREFERENCES))
        item['presentation']['peak_deg'] = 70  # Caller cannot mutate retained content.
        active = delivery.tick(15, context(), PREFERENCES)
        self.assertEqual(active['peak_deg'], 4.8)
        self.assertEqual(active['until'], 18)
        self.assertEqual(active['corner_label'], 'T5')
        self.assertTrue(active['replay_only'])
        self.assertFalse(active['live_coaching_enabled'])
        self.assertFalse(active['success_claim'])
        self.assertIsNone(active['action'])
        active['peak_deg'] = 60
        self.assertEqual(delivery.tick(16, context(), PREFERENCES)['peak_deg'], 4.8)
        self.assertIsNone(delivery.tick(18, context(), PREFERENCES))
        self.assertEqual(delivery.snapshot()['payload_count'], 0)

    def test_question_radio_urgent_and_safety_cancel_active_and_pending(self):
        for flag in (*FLAGS, 'no_radio', 'no_urgent', 'outside_corner'):
            with self.subTest(flag=flag):
                delivery = SlipDeliveryReplay()
                self.assertTrue(delivery.offer(envelope(1), 15, context(), PREFERENCES))
                self.assertIsNotNone(delivery.tick(15, context(), PREFERENCES))
                self.assertTrue(delivery.offer(envelope(2), 15, context(), PREFERENCES))
                self.assertIsNone(delivery.tick(16, context(**{flag: None}), PREFERENCES))
                self.assertEqual(delivery.snapshot()['payload_count'], 0)
                self.assertEqual(delivery.snapshot()['pending_count'], 0)
                self.assertIsNone(delivery.tick(17, context(), PREFERENCES))
                self.assertFalse(delivery.offer(envelope(2), 17, context(), PREFERENCES))

    def test_offer_during_radio_is_consumed_and_cannot_appear_later(self):
        delivery = SlipDeliveryReplay()
        self.assertFalse(delivery.offer(envelope(), 15, context(no_radio=False), PREFERENCES))
        self.assertFalse(delivery.offer(envelope(), 16, context(), PREFERENCES))
        self.assertIsNone(delivery.tick(16, context(), PREFERENCES))

    def test_preferences_require_exact_true_and_cancel_only_matching_kind(self):
        for preferences in (None, {}, dict(card=1), dict(card='true')):
            with self.subTest(preferences=preferences):
                delivery = SlipDeliveryReplay()
                self.assertFalse(delivery.offer(envelope(), 15, context(), preferences))
                self.assertIsNone(delivery.tick(15, context(), PREFERENCES))
                self.assertFalse(delivery.offer(envelope(), 16, context(), PREFERENCES))
        delivery = SlipDeliveryReplay()
        delivery.offer(envelope(1), 10, context(quiet_s=0), PREFERENCES)
        delivery.offer(envelope(2, kind='border'), 10, context(), PREFERENCES)
        active = delivery.tick(10, context(), dict(border=True, card=False))
        self.assertEqual(active['kind'], 'border')
        self.assertEqual(delivery.snapshot()['payload_count'], 1)
        self.assertIsNone(delivery.tick(10.1, context(), {}))

    def test_timing_wait_and_bounded_queue_payloads(self):
        delivery = SlipDeliveryReplay()
        for index in range(20):
            self.assertTrue(delivery.offer(envelope(index), 15, context(quiet_s=4), PREFERENCES))
        snapshot = delivery.snapshot()
        self.assertEqual(snapshot['pending_count'], 8)
        self.assertEqual(snapshot['payload_count'], 8)
        self.assertIsNone(delivery.tick(15, context(quiet_s=4), PREFERENCES))
        self.assertIsNotNone(delivery.tick(16, context(), PREFERENCES))
        self.assertEqual(delivery.snapshot()['payload_count'], 8)
        self.assertIsNone(delivery.tick(40, context(), PREFERENCES))
        self.assertEqual(delivery.snapshot()['payload_count'], 0)

    def test_disabled_border_cannot_evict_a_waiting_card(self):
        delivery = SlipDeliveryReplay()
        preferences = dict(card=True, border=False)
        for index in range(8):
            self.assertTrue(delivery.offer(envelope(index), 10, context(quiet_s=4), preferences))
        self.assertFalse(delivery.offer(envelope(99, kind='border'), 10, context(), preferences))
        self.assertEqual(delivery.snapshot()['pending_count'], 8)
        self.assertEqual(delivery.snapshot()['payload_count'], 8)
        self.assertNotIn('QUEUE_DROPPED', delivery.snapshot()['policy_dropped'])

    def test_rejects_presentation_from_another_pass_or_modified_measurement(self):
        cases = []
        mismatch = envelope(); mismatch['presentation'] = envelope(2)['presentation']; cases.append(mismatch)
        mismatch = envelope(); mismatch['presentation']['delta_s'] = .25; cases.append(mismatch)
        mismatch = envelope(); mismatch['presentation']['comparison'] = 'within'; cases.append(mismatch)
        mismatch = envelope(); mismatch['presentation']['peak_deg'] = float('nan'); cases.append(mismatch)
        cases.extend((None, {}, {'event': None}, {'event': envelope()['event']}))
        for item in cases:
            with self.subTest(item=item):
                delivery = SlipDeliveryReplay()
                self.assertFalse(delivery.offer(item, 15, context(), PREFERENCES))
                self.assertIsNone(delivery.tick(15, context(), PREFERENCES))

    def test_epoch_lap_rewind_stale_context_and_malformed_context_clear(self):
        for value, now in ((context(epoch=2), 16), (context(lap=10), 16), (context(), 14),
                           (context(epoch=0), 16), (None, 16), (context(), float('nan')),
                           (context(lap=True), 16), (context(epoch=True), 16)):
            with self.subTest(value=value, now=now):
                delivery = SlipDeliveryReplay()
                delivery.offer(envelope(), 15, context(), PREFERENCES)
                delivery.tick(15, context(), PREFERENCES)
                self.assertIsNone(delivery.tick(now, value, PREFERENCES))
                self.assertEqual(delivery.snapshot()['payload_count'], 0)

    def test_rewind_blocks_same_epoch_even_after_clock_moves_forward(self):
        delivery = SlipDeliveryReplay()
        delivery.offer(envelope(), 15, context(), PREFERENCES)
        self.assertIsNotNone(delivery.tick(15, context(), PREFERENCES))
        self.assertIsNone(delivery.tick(14, context(), PREFERENCES))
        for now in (14, 14.1, 16):
            self.assertFalse(delivery.offer(envelope(), now, context(), PREFERENCES))
            self.assertFalse(delivery.offer(envelope(2), now, context(), PREFERENCES))
            self.assertIsNone(delivery.tick(now, context(), PREFERENCES))
        self.assertEqual(delivery.snapshot()['blocked_epoch'], 1)
        # A malformed newer frame must not unlock the old clock generation.
        self.assertIsNone(delivery.tick(16, context(epoch=2, lap=None), PREFERENCES))
        self.assertFalse(delivery.offer(envelope(2), 16, context(), PREFERENCES))
        delivery.reset(1)
        self.assertFalse(delivery.offer(envelope(2), 16, context(), PREFERENCES))
        self.assertTrue(delivery.offer(envelope(2, epoch=2), 16, context(epoch=2), PREFERENCES))
        self.assertIsNotNone(delivery.tick(16, context(epoch=2), PREFERENCES))
        self.assertIsNone(delivery.snapshot()['blocked_epoch'])

    def test_malformed_clock_or_context_cannot_resurrect_consumed_event(self):
        for now, invalid in ((float('nan'), context()), (16, None),
                             (16, context(lap=True)), (16, context(epoch=-1))):
            with self.subTest(now=now, invalid=invalid):
                delivery = SlipDeliveryReplay()
                delivery.offer(envelope(), 15, context(), PREFERENCES)
                delivery.tick(15, context(), PREFERENCES)
                self.assertIsNone(delivery.tick(now, invalid, PREFERENCES))
                self.assertFalse(delivery.offer(envelope(), 16, context(), PREFERENCES))
                self.assertIsNone(delivery.tick(16, context(), PREFERENCES))

    def test_lap_regression_blocks_old_pass_until_new_epoch(self):
        delivery = SlipDeliveryReplay()
        delivery.offer(envelope(), 15, context(), PREFERENCES)
        delivery.tick(15, context(), PREFERENCES)
        self.assertIsNone(delivery.tick(16, context(lap=10), PREFERENCES))
        self.assertFalse(delivery.offer(envelope(), 17, context(), PREFERENCES))
        self.assertIsNone(delivery.tick(30, context(), PREFERENCES))
        self.assertEqual(delivery.snapshot()['blocked_epoch'], 1)
        self.assertFalse(delivery.offer(envelope(2, lap=10), 31, context(lap=10), PREFERENCES))
        self.assertTrue(delivery.offer(envelope(2, epoch=2), 31, context(epoch=2), PREFERENCES))
        self.assertIsNotNone(delivery.tick(31, context(epoch=2), PREFERENCES))

    def test_stale_epoch_never_reopens_old_or_current_consumed_event(self):
        delivery = SlipDeliveryReplay()
        delivery.offer(envelope(), 15, context(), PREFERENCES)
        delivery.tick(15, context(), PREFERENCES)
        self.assertIsNone(delivery.tick(16, context(epoch=0), PREFERENCES))
        self.assertFalse(delivery.offer(envelope(epoch=0), 17, context(epoch=0), PREFERENCES))
        self.assertFalse(delivery.offer(envelope(), 17, context(), PREFERENCES))
        self.assertIsNone(delivery.tick(17, context(), PREFERENCES))

    def test_reference_freshness_and_same_corner_entry_remove_payload(self):
        for changes in ({'reference_age_s': 2.01}, {'reference_age_s': None},
                        {'entered_corner': envelope()['event']['corner']}):
            with self.subTest(changes=changes):
                delivery = SlipDeliveryReplay()
                delivery.offer(envelope(), 15, context(), PREFERENCES)
                delivery.tick(15, context(), PREFERENCES)
                self.assertIsNone(delivery.tick(16, context(**changes), PREFERENCES))
                self.assertEqual(delivery.snapshot()['payload_count'], 0)

    def test_reset_discards_all_state_and_rejects_invalid_epoch(self):
        delivery = SlipDeliveryReplay()
        delivery.offer(envelope(), 15, context(), PREFERENCES)
        delivery.reset(2)
        self.assertEqual(delivery.snapshot()['payload_count'], 0)
        self.assertEqual(delivery.snapshot()['seen_count'], 0)
        self.assertFalse(delivery.offer(envelope(), 16, context(), PREFERENCES))
        for epoch in (None, -1, True, 1.0):
            with self.assertRaises(ValueError):
                delivery.reset(epoch)


if __name__ == '__main__':
    unittest.main()
