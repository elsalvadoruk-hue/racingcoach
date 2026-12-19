"""Isolated settings, read-only API, and real withdrawn-Tk slip presentation."""
from copy import deepcopy
from itertools import product
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from overlay_control import OverlayController, routes
from overlay_studio import defaults, normalize, StudioStore
from scripts.overlay_slip import sample_feedback, draw_slip, MARKS
from scripts.overlay_preview import PreviewHud, sample_packet, canvas_svg, render


def request(game='iracing', **options):
    config = normalize({}, game)
    config['slip'] = dict(border=True, card=True)
    return dict(config=config, game=game, session='practice', scene='after', availability='personal',
                appearance=dict(width=100, height=100, content_opacity=100, background_opacity=85),
                pixel_ratio=1., slip_preview=dict(kind='card', comparison='above', state='visible', **options))


class SlipSettingsTests(unittest.TestCase):
    def test_default_on_exact_bools_and_legacy_persistence(self):
        self.assertEqual(defaults()['slip'], dict(border=True, card=True))
        for invalid in (1, 'true', None, []):
            self.assertTrue(normalize({'slip': {'card': invalid}})['slip']['card'])
        with tempfile.TemporaryDirectory() as folder:
            a = StudioStore(Path(folder)/'iracing/a.json')
            b = StudioStore(Path(folder)/'iracing/b.json')
            lmu = StudioStore(Path(folder)/'lmu/a.json', 'lmu')
            value = defaults(); value['slip'] = dict(border=False,card=True)
            a.save(value, 'game')
            self.assertTrue(b.load()['slip']['card'])
            self.assertFalse(lmu.load()['slip']['card'])
            value['slip']['border'] = True
            a.save(value)
            self.assertFalse(b.load()['slip']['border'])
            old = defaults(); old.pop('slip')
            a.save(old)
            self.assertEqual(a.load()['slip'], dict(border=True, card=True))
            before = a.path.read_bytes()
            a.load()
            self.assertEqual(a.path.read_bytes(), before)

    def test_read_only_preview_and_legacy_api_compatibility(self):
        with tempfile.TemporaryDirectory() as folder:
            controller = OverlayController(Path(folder)/'settings.json')
            app = FastAPI(); app.include_router(routes(controller))
            with TestClient(app) as client, patch('overlay_control.OverlayPreview.render', return_value={}) as renderer:
                value = request(); value.pop('game')
                with patch.object(controller, 'select_game', side_effect=AssertionError('live controller touched')):
                    self.assertEqual(client.post('/api/overlay/studio/render', json=value).status_code, 200)
                    value['config'].pop('slip')
                    self.assertEqual(client.post('/api/overlay/studio/render', json=value).status_code, 200)
                self.assertIsNone(controller.process)
                self.assertFalse(list(Path(folder).rglob('*.json')))
                for invalid in ({'kind': 'voice'}, {'state': 'live'}, {'peak_deg': 8.}, {'enabled': True}):
                    bad = deepcopy(value); bad['slip_preview'].update(invalid)
                    self.assertEqual(client.post('/api/overlay/studio/render', json=bad).status_code, 422)
                for bad_slip in ({'border': False, 'card': 1}, {'border': False, 'card': 'true'},
                                 {'border': False, 'card': False, 'live_enabled': True}, None):
                    bad = deepcopy(value); bad['config']['slip'] = bad_slip
                    self.assertEqual(client.post('/api/overlay/studio/render', json=bad).status_code, 422)
                    self.assertEqual(client.put('/api/overlay/studio', json=dict(config=bad['config'], scope='game', target={'game':'iracing','car_key':None})).status_code, 422)
                self.assertEqual(renderer.call_count, 2)
                self.assertEqual(client.put('/api/overlay/studio', json=dict(config=value['config'], scope='game', target={'game':'iracing','car_key':None})).status_code, 200)
                status = client.get('/api/overlay/studio').json()
                self.assertEqual(status['slip_preview_version'], 1)
                self.assertTrue(status['slip_live_enabled'])
                self.assertIsNone(controller.process)

    def test_policy_closes_on_suppression_and_formation_never_starts(self):
        config = request()['config']
        for kind, comparison in product(('card', 'border'), ('above', 'within', 'below')):
            options = dict(kind=kind, comparison=comparison, state='visible')
            active = sample_feedback(options, config, 'practice')
            self.assertTrue(active['replay_only'])
            self.assertFalse(active['success_claim'])
            self.assertIsNone(active['action'])
            self.assertIsNone(sample_feedback(options, config, 'formation'))
            off = defaults(); off['slip'] = dict(border=False,card=False)
            self.assertIsNone(sample_feedback(options, off, 'practice'))
            for state in ('busy', 'expired', 'missing', 'question', 'disconnected'):
                self.assertIsNone(sample_feedback({**options, 'state':state}, config, 'practice'))


@unittest.skipUnless(sys.platform == 'win32', 'Native Windows text metrics')
class SlipNativeTests(unittest.TestCase):
    def test_border_is_one_closed_rounded_outline_with_uniform_width(self):
        import xml.etree.ElementTree as ET
        for width, height, ratio in product((75, 100, 200), (75, 100, 200), (.5, 1., 1.25, 2., 3.)):
            value = request(); value['config']['modes']['practice'] = 'inputs'
            value['appearance'].update(width=width, height=height)
            packet = sample_packet(value['config'], 'practice', 'after', 'personal', 'iracing')
            hud = PreviewHud(packet, value['appearance'], ratio)
            try:
                hud.draw()
                active = sample_feedback({**value['slip_preview'], 'kind':'border'}, value['config'], 'practice')
                draw_slip(hud, active)
                # A closed native stroke cannot leave the four independent
                # corner gaps seen in the original screenshot.
                strokes = [item for item in hud.canvas.find_withtag('slip') if hud.canvas.type(item) == 'line']
                self.assertEqual(len(strokes), 1, (width, height, ratio))
                stroke = strokes[0]
                points = hud.canvas.coords(stroke)
                self.assertEqual(points[:2], points[-2:])
                self.assertGreater(len(points), 16)
                thickness = float(hud.canvas.itemcget(stroke, 'width'))
                self.assertGreaterEqual(thickness, 1.)
                for x, y in zip(points[::2], points[1::2]):
                    self.assertGreaterEqual(x-thickness/2, 0)
                    self.assertLessEqual(x+thickness/2, hud.x(390))
                    self.assertGreaterEqual(y-thickness/2, 0)
                    self.assertLessEqual(y+thickness/2, hud.y(150))
                svg,_ = canvas_svg(hud, hud.canvas)
                xml = ET.fromstring('<svg>'+svg+'</svg>')
                native = xml.find('polyline')
                self.assertIsNotNone(native)
                self.assertEqual(native.attrib['fill'], 'none')
                self.assertEqual(float(native.attrib['stroke-width']), thickness)
            finally:
                hud.fonts.clear(); hud.root.destroy()

    def test_actual_frames_restore_exactly_and_border_retains_graph_and_text(self):
        for game, mode in product(('iracing', 'lmu'), ('coach', 'inputs')):
            value = request(game); value['config']['modes']['practice'] = mode
            baseline = render({**value, 'slip_preview':None})
            for kind, comparison in product(('card', 'border'), ('above', 'within', 'below')):
                value['slip_preview'].update(kind=kind, comparison=comparison, state='visible')
                active = render(value)
                self.assertTrue(active['slip_preview']['active'])
                if kind == 'border':
                    self.assertEqual(active['texts'], baseline['texts'])
                    self.assertEqual(active['ids'], baseline['ids'])
                    self.assertEqual(active['svg'].count('<image'), baseline['svg'].count('<image'))
                else:
                    self.assertIn('진입→출구 100m 뒤  +0.15초', active['texts'])
                    self.assertIn('샘플 · 0.3초 유지 피크 · 비교 여유 ±0.5°', active['texts'])
                    self.assertNotIn('<image', active['svg'])
                    self.assertEqual(active['ids'], [])
                for state in ('busy', 'expired', 'missing', 'question', 'disconnected'):
                    value['slip_preview']['state'] = state
                    result = render(value)
                    self.assertFalse(result['slip_preview']['active'])
                    self.assertEqual(result['svg'], baseline['svg'])

    def test_native_text_fits_anisotropic_sizes_dpi_and_restores_same_canvas(self):
        for width, height, ratio, size in product((75, 100, 200), (75, 200), (.75, 1., 2.), ('small','normal','large')):
            value = request(); value['config']['size'] = size
            value['config']['modes']['practice'] = 'inputs'
            value['appearance'].update(width=width, height=height)
            packet = sample_packet(value['config'], 'practice', 'after', 'personal', 'iracing')
            hud = PreviewHud(packet, value['appearance'], ratio)
            try:
                hud.draw(); original = canvas_svg(hud, hud.canvas)
                graph = hud.native.frame.tobytes()
                active = sample_feedback(value['slip_preview'], value['config'], 'practice')
                draw_slip(hud, active)
                boxes = [hud.canvas.bbox(item) for item in hud.canvas.find_withtag('slip') if hud.canvas.type(item) == 'text']
                self.assertEqual(len(boxes), 5)
                for box in boxes:
                    self.assertGreaterEqual(box[0], 0)
                    self.assertLessEqual(box[2], hud.x(390))
                    self.assertLessEqual(box[3], hud.y(128))
                for upper, lower in zip(boxes, boxes[1:]):
                    self.assertLessEqual(upper[3], lower[1], (width, height, ratio, size, boxes))
                hud.draw(); draw_slip(hud, None)
                self.assertEqual(canvas_svg(hud, hud.canvas), original)
                self.assertEqual(hud.native.frame.tobytes(), graph)
                active['kind'] = 'border'
                draw_slip(hud, active)
                self.assertEqual(len(hud.canvas.find_withtag('slip')), 1+MARKS['above'])
                for item in hud.canvas.find_withtag('slip')[1:]:
                    self.assertLessEqual(hud.canvas.coords(item)[3], hud.y(7))
                self.assertEqual(hud.native.frame.tobytes(), graph)
            finally:
                hud.fonts.clear(); hud.root.destroy()


if __name__ == '__main__':
    unittest.main()
