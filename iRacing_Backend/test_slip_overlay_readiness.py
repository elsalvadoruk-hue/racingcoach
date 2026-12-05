"""Capability status cannot install validation or claim live display readiness."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from overlay_control import OverlayController
from overlay_studio import normalize
from slip_hud_bridge import LiveSlipValidation, SlipHudBridge


class SlipOverlayReadinessTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.controller = OverlayController(Path(self.folder.name) / 'overlay.json')
        self.controller.auto_show = False
        self.controller.studio = normalize({}, 'iracing')

    def validation(self, run='run-fixture'):
        return LiveSlipValidation(run, 'session-fixture', 'IRACING_LIVE', 'body_beta_v1',
            'geometry-fixture', 'calibration-fixture', 'source-fixture',
            'origin-fixture', 'geometry-report-fixture', 'safety-fixture')

    def test_default_status_enables_estimates_without_claiming_physical_validation(self):
        result = self.controller.status()
        self.assertEqual(result['slip_preview_version'], 1)
        self.assertTrue(result['slip_live_enabled'])
        self.assertEqual(result['slip_delivery'], self.controller.slip.status())
        capability = result['slip_capabilities']
        self.assertEqual(capability['schema_version'],2)
        self.assertFalse(capability['comparison']['runtime_validation_present'])
        self.assertTrue(capability['comparison']['driving_alone_can_enable'])
        self.assertEqual(capability['comparison']['activation_path'], 'normal_driving')
        self.assertEqual(capability['comparison']['state'],'waiting_connection')
        self.assertIsNone(self.controller.slip.validation)

    def test_status_reads_do_not_install_validation_or_publish_fake_rows(self):
        self.controller.studio['slip'] = dict(border=True, card=True)
        self.controller.latest = dict(connected=True, run_id='actual-run',
            slip_live_enabled=True, slip_validation=vars(self.validation()),
            _slip_publication=dict(rows=[{}]*3, history=[{}]*100),
            snapshot=dict(on_track=True, is_replay=False, lap_number=100))
        before = deepcopy(self.controller.latest)
        for _ in range(3):
            capability = self.controller.slip_capabilities()
            for kind in ('border', 'card'):
                self.assertTrue(capability[kind]['selected'])
                self.assertEqual(capability[kind]['state'], 'observing')
        self.assertIsNone(self.controller.slip.validation)
        self.assertEqual(self.controller.latest, before)
        self.assertEqual(self.controller.slip.epoch, 0)

    def test_private_validation_is_not_claimed_as_complete_pass_or_safety_readiness(self):
        self.controller.slip = SlipHudBridge(self.validation())
        self.controller.latest = dict(run_id='run-fixture')
        self.controller.studio['slip'] = dict(border=True, card=False)
        capability = self.controller.slip_capabilities()
        self.assertTrue(capability['comparison']['validation_scope_matches'])
        self.assertEqual(capability['comparison']['state'], 'validation_present')
        self.assertEqual(capability['border']['state'], 'validation_present')
        self.assertEqual(capability['card']['state'], 'off')
        self.assertEqual(capability['comparison']['reason_codes'], ['PASS_AND_SAFETY_CHECKS_REQUIRED'])
        self.assertIsNone(self.controller.slip.context)

    def test_changed_run_or_game_cannot_reuse_validation_readiness(self):
        self.controller.slip = SlipHudBridge(self.validation())
        self.controller.studio['slip'] = dict(border=True, card=True)
        self.controller.latest = dict(run_id='different-run')
        capability = self.controller.slip_capabilities()
        self.assertFalse(capability['comparison']['validation_scope_matches'])
        self.assertIn('LIVE_VALIDATION_SCOPE_MISMATCH', capability['border']['reason_codes'])
        self.controller.settings_target = ('lmu', None)
        self.controller.latest = dict(run_id='run-fixture')
        capability = self.controller.slip_capabilities()
        self.assertEqual(capability['comparison']['state'], 'blocked')
        self.assertIn('SOURCE_UNSUPPORTED_FOR_COMPARISON_HUD', capability['card']['reason_codes'])

    def test_readiness_is_detached_and_reads_only_strict_boolean_preferences(self):
        self.controller.studio['slip'] = dict(border='true', card=1)
        capability = self.controller.slip_capabilities()
        self.assertFalse(capability['border']['selected'])
        self.assertFalse(capability['card']['selected'])
        capability['border']['reason_codes'].clear()
        capability['comparison']['reason_codes'].append('EXTERNAL_VALUE')
        next_value = self.controller.slip_capabilities()
        self.assertNotIn('EXTERNAL_VALUE', next_value['comparison']['reason_codes'])
        self.assertTrue(next_value['border']['reason_codes'])

    def test_connected_track_without_corner_geometry_explains_preparation(self):
        self.controller.latest = dict(connected=True,_corner_count=0)
        self.assertEqual(self.controller.slip_capabilities()['comparison']['state'],'waiting_corners')
        self.controller.latest['corner_zones']=[dict(id='C1')]
        self.assertEqual(self.controller.slip_capabilities()['comparison']['state'],'observing')

    def test_refresh_status_uses_refreshed_scope_without_changing_live_snapshot(self):
        self.controller.slip = SlipHudBridge(self.validation())
        self.controller.latest = dict(run_id='old-run')
        self.controller.monitor_summary = Mock(return_value=dict(run_id='run-fixture'))
        capability = self.controller.status(refresh=True)['slip_capabilities']
        self.controller.monitor_summary.assert_called_once_with(detail=True)
        self.assertTrue(capability['comparison']['validation_scope_matches'])
        self.assertEqual(self.controller.latest, dict(run_id='old-run'))


if __name__ == '__main__':
    unittest.main()
