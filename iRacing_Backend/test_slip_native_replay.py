"""Real native offline slip frames: values, cancellation and unchanged-packet expiry."""
from copy import deepcopy
import sys
import unittest
from unittest.mock import patch

from slip_history import digest
from overlay_studio import normalize
from scripts.overlay_slip import draw_slip
from scripts.overlay_slip_replay import NativeSlipReplay, render_replay_frames
from scripts.overlay_preview import PreviewHud, sample_packet, canvas_svg, render


def presentation(**changes):
    value = dict(schema_version=1, epoch=1, lap=9, kind='card', comparison='above',
                 peak_deg=5.2, low_deg=3.2, high_deg=3.8, fast_count=3, delta_s=.24,
                 tolerance_deg=.5, phase_label='회전', corner_label='T12', window_label='진입→출구',
                 source='SYNTHETIC', method='body_rear_v1', replay_only=True, sample=False,
                 success_claim=False, until=18., exit_at=10.)
    for name in ('pass_id', 'model_id', 'corner', 'window'):
        value[name] = digest(['NATIVE_REPLAY_TEST', name])
    value.update(changes)
    value['method_label'] = {'body_rear_v1': '뒤 슬립 추정', 'body_beta_v1': '차체 진행각',
                             'wheel_pair_mean_v1': '바퀴 평균 슬립'}.get(value['method'], 'unknown')
    return value


def options():
    config = normalize({}, 'iracing')
    config['modes']['practice'] = 'inputs'
    return dict(config=config, game='iracing', session='practice', scene='after', availability='personal',
                appearance=dict(width=100, height=100, content_opacity=100, background_opacity=85), pixel_ratio=1.)


@unittest.skipUnless(sys.platform == 'win32', 'Native Windows text metrics')
class NativeSlipReplayTests(unittest.TestCase):
    def test_actual_values_method_and_labels_with_unchanged_packet_expiry(self):
        for method, label in (('body_rear_v1', '뒤 슬립 추정'), ('body_beta_v1', '차체 진행각'),
                              ('wheel_pair_mean_v1', '바퀴 평균 슬립')):
            with self.subTest(method=method):
                frame = presentation(method=method)
                frames = render_replay_frames(options(), [dict(at=15., active=frame),
                    dict(at=17.9, active=frame), dict(at=18., active=frame)])
                self.assertEqual([f['active'] for f in frames], [True, True, False])
                self.assertIn('T12 · 회전 · 범위보다 높음', frames[0]['texts'])
                self.assertIn(f'{label} 5.2°', frames[0]['texts'])
                self.assertIn('진입→출구  +0.24초', frames[0]['texts'])
                self.assertIn('합성 재생 · 0.3초 유지 피크 · 비교 여유 ±0.5°', frames[0]['texts'])
                self.assertNotIn('<image', frames[0]['svg'])
                self.assertEqual(frames[2]['svg'], render(options())['svg'])

    def test_border_retains_graph_then_restores_without_new_telemetry(self):
        value = options()
        frame = presentation(kind='border', until=11.5)
        frames = render_replay_frames(value, [dict(at=10., active=frame), dict(at=11.5, active=frame)])
        baseline = render(value)
        self.assertTrue(frames[0]['active'])
        self.assertEqual(frames[0]['texts'], baseline['texts'])
        self.assertIn('<image', frames[0]['svg'])
        self.assertEqual(frames[0]['svg'].count('<polyline'), 1)
        self.assertEqual(frames[1]['svg'], baseline['svg'])

    def test_bad_frame_cancels_and_never_draws_inconsistent_values(self):
        value = options()
        baseline = render(value)
        for changes in (dict(replay_only=False), dict(sample=True), dict(success_claim=True),
                        dict(peak_deg=float('nan')), dict(until=float('inf')), dict(until=True),
                        dict(until=22), dict(comparison='within'), dict(corner_label='bad\nlabel'),
                        dict(method='unknown')):
            with self.subTest(changes=changes):
                active = presentation()
                bad = dict(active, **changes)
                frames = render_replay_frames(value, [dict(at=15., active=active), dict(at=15.1, active=bad)])
                self.assertTrue(frames[0]['active'])
                self.assertFalse(frames[1]['active'])
                self.assertEqual(frames[1]['svg'], baseline['svg'])

    def test_native_cancellation_rewind_priority_and_changed_base(self):
        value = options()
        hud = PreviewHud(sample_packet(value['config'], 'practice', 'after', 'personal', 'iracing'),
                         value['appearance'], 1.)
        controller = NativeSlipReplay(hud)
        try:
            frame = presentation()
            # Mock(wraps=hud.draw) retains the Tk owner in a mock cycle even
            # after destroy(); a later worker GC can then abort Tcl. This
            # acyclic spy records the same calls and releases on this thread.
            draw_count = 0
            native_draw = hud.draw

            def draw():
                nonlocal draw_count
                draw_count += 1
                return native_draw()

            with patch.object(hud, 'draw', new=draw):
                self.assertIsNotNone(controller.tick(frame, 15.))
                self.assertIsNotNone(controller.tick(frame, 15.1))
                self.assertEqual(draw_count, 1)
                self.assertIsNotNone(controller.tick(frame, 15.2, base_changed=True))
                self.assertEqual(draw_count, 2)
                self.assertIsNone(controller.tick(None, 15.3))
                self.assertEqual(draw_count, 3)
                base = canvas_svg(hud, hud.canvas)
                self.assertIsNotNone(controller.tick(frame, 15.4))
                self.assertIsNone(controller.tick(frame, 15.))
                self.assertEqual(canvas_svg(hud, hud.canvas), base)
                frame = dict(frame, epoch=2)
                for key, setting in (('race_result', {'title': 'result'}),
                                     ('practice', {'phase': 'RESULT'}), ('studio_session', 'formation')):
                    original = deepcopy(hud.live_view)
                    hud.live_view[key] = setting
                    self.assertIsNone(controller.tick(frame, 15.5))
                    hud.live_view = original
                self.assertIsNotNone(controller.tick(frame, 16.))
                controller.close()
                self.assertEqual(canvas_svg(hud, hud.canvas), base)
                self.assertIsNone(controller.active)
        finally:
            hud.fonts.clear()
            hud.root.destroy()

    def test_repeated_old_frame_after_rewind_stays_closed_until_new_epoch(self):
        value = options()
        old = presentation(until=17.)
        frames = render_replay_frames(value, [dict(at=15., active=old), dict(at=14., active=old),
            dict(at=14.1, active=old), dict(at=15.1, active=old),
            dict(at=15.2, active=dict(old, epoch=2))])
        self.assertEqual([frame['active'] for frame in frames], [True, False, False, False, True])
        baseline = render(value)['svg']
        for frame in frames[1:4]:
            self.assertEqual(frame['svg'], baseline)

    def test_lap_regression_latches_closed_until_new_epoch(self):
        value = options()
        frame = presentation()
        frames = render_replay_frames(value, [dict(at=15., active=frame),
            dict(at=15.1, active=dict(frame, lap=10)), dict(at=15.2, active=frame),
            dict(at=15.3, active=dict(frame, lap=10)), dict(at=15.4, active=dict(frame, epoch=2))])
        self.assertEqual([entry['active'] for entry in frames], [True, True, False, False, True])
        self.assertEqual(frames[2]['svg'], render(value)['svg'])
        self.assertEqual(frames[3]['svg'], frames[2]['svg'])

    def test_bad_timeline_is_rejected_before_creating_native_hud(self):
        for frames in ([dict(at=float('nan'))], [dict(at=True)], [dict(at=-1)],
                       [dict(at=0)]*241, [None]):
            with self.subTest(frames=frames[:2]), patch('scripts.overlay_preview.PreviewHud') as constructor:
                with self.assertRaises(ValueError):
                    render_replay_frames(options(), frames)
                constructor.assert_not_called()


if __name__ == '__main__':
    unittest.main()
