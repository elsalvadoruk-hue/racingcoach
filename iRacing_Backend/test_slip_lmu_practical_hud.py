"""LMU SDK-point estimates reuse private HUD policy without physics approval."""
from copy import deepcopy
import sys
import unittest
from unittest.mock import Mock

from slip_history import CHECKS
from slip_hud_bridge import SlipHudBridge
from slip_practical import build_practical_feedback, clean_practical_presentation
from test_slip_practical import observations
from test_slip_practical_hud import view, packet as iracing_packet
from scripts.overlay_slip_live import NativeSlipLive


def lmu_rows(count=1):
    rows = observations(count)
    for row in rows:
        row.update(game='lmu', source='LMU_PYTHON', method='body_beta_v1')
        row['checks'] = dict.fromkeys(CHECKS, False)
        row['practical']['source_basis'] = 'lmu_sdk_body_beta_v1'
    return rows


def lmu_view(rows, now=2001.1):
    result = view(rows, now)
    result['identity'] = {'game': 'lmu'}
    return result


def build(rows, **options):
    return build_practical_feedback(rows[-1], rows[:-1], epoch=3, run_id='live-run', exit_at=2000., **options)


def lmu_packet(rows):
    bridge = SlipHudBridge(practical=True, clock=lambda: 2001.1)
    current = lmu_view(rows)
    slip = bridge.sync(current, {'card': True, 'border': True})
    return dict(mode='live', visible=True, game='lmu', run_id='live-run', snapshot=current['snapshot'],
                studio={'slip': {'card': True, 'border': True}}, studio_session='practice', slip=slip)


class LmuPracticalPresentationTests(unittest.TestCase):
    def test_sdk_point_estimate_and_comparison_preserve_all_unverified_checks(self):
        for count in (1, 2, 4):
            with self.subTest(count=count):
                result = build(lmu_rows(count), trusted_live=True)
                self.assertEqual(result['status'], 'available')
                value = result['presentation']
                self.assertEqual(value['source'], 'LMU_PYTHON')
                self.assertEqual(value['game'], 'lmu')
                self.assertEqual(value['source_basis'], 'lmu_sdk_body_beta_v1')
                self.assertEqual(value['method_label'], '차체 슬립각 추정')
                self.assertEqual(value['prior_count'], count-1)
                self.assertTrue(all(value['checks'][key] is False for key in CHECKS))
                self.assertFalse(result['capabilities']['physical_validation'])
                self.assertFalse(result['learning_eligible'])
                self.assertEqual(clean_practical_presentation(value, result['event']), value)

    def test_lmu_basis_source_pair_and_body_method_are_required(self):
        for patch in ({'game': 'iracing'}, {'source': 'LMU_DUCKDB'}, {'source': 'IRACING_LIVE'},
                      {'source': 'LMU_NATIVE'}, {'source': 'SYNTHETIC'}, {'method': 'body_rear_v1'},
                      {'method': 'wheel_pair_mean_v1'}, {'replay_only': True}, {'sample': True}):
            with self.subTest(patch=patch):
                rows = lmu_rows(); rows[-1].update(patch)
                self.assertIsNone(build(rows, trusted_live=True)['event'])
        for basis in (None, 'iracing_native', 1):
            rows = lmu_rows(); rows[-1]['practical']['source_basis'] = basis
            self.assertIsNone(build(rows, trusted_live=True)['event'])
        for check in CHECKS:
            rows = lmu_rows(); rows[-1]['checks'][check] = True
            self.assertIsNone(build(rows, trusted_live=True)['event'])
        for trusted in (False, None, 1, 'true'):
            self.assertIsNone(build(lmu_rows(), trusted_live=trusted)['event'])

    def test_other_game_history_never_enters_lmu_observed_range(self):
        current = lmu_rows(2)
        previous = observations(3)
        result = build([*previous, *current], trusted_live=True)
        self.assertEqual(result['presentation']['prior_count'], 1)
        self.assertEqual(result['presentation']['reference_state'], 'provisional')

    def test_lmu_render_data_rejects_missing_basis_game_and_misleading_label(self):
        good = build(lmu_rows(), trusted_live=True)['presentation']
        self.assertIsNotNone(good)
        for field, value in (('game', 'iracing'), ('source_basis', None), ('method_label', '뒤 슬립 추정')):
            changed = deepcopy(good); changed[field] = value
            self.assertIsNone(clean_practical_presentation(changed))


class LmuPracticalHudTests(unittest.TestCase):
    def test_live_owner_publication_displays_lmu_without_physical_validation(self):
        bridge = SlipHudBridge(practical=True, clock=lambda: 2001.1)
        rows = lmu_rows()
        result = bridge.sync(lmu_view(rows), {'card': True, 'border': True})
        self.assertIsNotNone(result['active'])
        self.assertEqual(result['game'], 'lmu')
        self.assertEqual(result['active']['presentation']['method_label'], '차체 슬립각 추정')
        self.assertEqual(bridge.status()['supported_source'], 'LMU_PYTHON')
        self.assertFalse(bridge.status()['physical_validation'])
        self.assertFalse(bridge.offer_pass(rows[-1], [], run_id='live-run', epoch=bridge.epoch, exit_at=2000.))

    def test_wrong_game_rows_and_game_changes_cannot_carry_an_old_publication(self):
        for rows, game in ((lmu_rows(), 'iracing'), (observations(1), 'lmu')):
            bridge = SlipHudBridge(practical=True, clock=lambda: 2001.1)
            current = view(rows); current['identity'] = {'game': game}
            self.assertIsNone(bridge.sync(current, {'card': True})['active'])
        bridge = SlipHudBridge(practical=True, clock=lambda: 2001.1)
        current = lmu_view(lmu_rows())
        self.assertIsNotNone(bridge.sync(current, {'card': True})['active'])
        current['identity']['game'] = 'iracing'
        self.assertIsNone(bridge.sync(current, {'card': True})['active'])
        current['identity']['game'] = 'lmu'
        self.assertIsNone(bridge.sync(current, {'card': True})['active'])

    def test_native_receiver_checks_game_source_basis_and_unchanged_expiry(self):
        hud = type('Hud', (), {'celebration_started': None})()
        hud.draw = Mock()
        packet = lmu_packet(lmu_rows())
        native = NativeSlipLive(hud); native.receive(packet, 100.)
        self.assertTrue(native.card_active)
        self.assertEqual(native.active['method_label'], '차체 슬립각 추정')
        deadline = native.deadline
        packet['slip']['sequence'] += 1; native.receive(packet, 100.5)
        self.assertEqual(native.deadline, deadline)
        native.tick(deadline); self.assertIsNone(native.active)
        for target in ('outer_game', 'missing_outer_game', 'envelope_game', 'source_basis'):
            changed = lmu_packet(lmu_rows())
            if target == 'outer_game': changed['game'] = 'iracing'
            elif target == 'missing_outer_game': changed.pop('game')
            elif target == 'envelope_game': changed['slip']['game'] = 'iracing'
            else: changed['slip']['active']['presentation']['source_basis'] = None
            native = NativeSlipLive(hud); native.receive(changed, 100.)
            self.assertIsNone(native.active, target)

    def test_native_same_epoch_game_change_blocks_old_and_new_presentations(self):
        hud = type('Hud', (), {'celebration_started': None})()
        native = NativeSlipLive(hud)
        first = lmu_packet(lmu_rows())
        native.receive(first, 100.)
        self.assertTrue(native.card_active)
        other = iracing_packet(observations(1))
        other['slip']['sequence'] += 1
        native.receive(other, 100.1)
        self.assertIsNone(native.active)
        first['slip']['sequence'] += 2
        native.receive(first, 100.2)
        self.assertIsNone(native.active)

    @unittest.skipUnless(sys.platform == 'win32', 'Native text rendering')
    def test_actual_hidden_lmu_canvas_uses_sdk_point_estimate_label(self):
        from overlay_studio import normalize
        from scripts.overlay_preview import PreviewHud, sample_packet
        config = normalize({}, 'lmu'); config['slip'] = {'card': True, 'border': True}
        hud = PreviewHud(sample_packet(config, 'practice', 'after', 'personal', 'lmu'),
                         {'width': 100, 'height': 100, 'content_opacity': 100}, 1.)
        try:
            hud.draw()
            native = NativeSlipLive(hud); native.receive(lmu_packet(lmu_rows()), 100.)
            native.paint()
            text = '\n'.join(hud.canvas.itemcget(item, 'text') for item in hud.canvas.find_withtag('slip')
                             if hud.canvas.type(item) == 'text')
            self.assertIn('차체 슬립각 추정', text)
            self.assertNotIn('뒤 슬립 추정', text)
        finally:
            hud.fonts.clear()
            hud.root.destroy()


if __name__ == '__main__':
    unittest.main()
