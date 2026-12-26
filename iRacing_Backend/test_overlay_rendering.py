"""Changing measurements must reach an already visible card without restarting it."""
import unittest
from types import MethodType
from time import monotonic
from unittest.mock import Mock

from scripts.overlay_sample import OverlaySample


class CardRenderingTests(unittest.TestCase):
    def canvas(self):
        app = Mock(card_ticket=None, scale_x=1., scale_y=1.)
        app.font.return_value.measure.return_value = 0
        app.x.side_effect = lambda value: value
        app.fit_text.side_effect = lambda value, *args: value
        return app

    def card(self):
        return {'id': 'same-event', 'session': '레이스', 'name': '급유 설정', 'caption': '피트 진입 전 확인',
                'value': '급유 설정 부족', 'color': 'warning', 'left': '설정 10L', 'right': '필요 18L'}

    def test_new_measurements_replace_existing_text_with_same_event_id(self):
        app, card = self.canvas(), self.card()
        OverlaySample.draw_session_card(app, card)
        app.text.reset_mock()
        app.canvas.reset_mock()
        app.background_canvas.reset_mock()
        card.update(left='설정 12L', right='필요 17L')
        OverlaySample.draw_session_card(app, card)
        texts = [call.args[2] for call in app.text.call_args_list]
        self.assertIn('설정 12L', texts)
        self.assertIn('필요 17L', texts)
        self.assertNotIn('설정 10L', texts)
        app.canvas.delete.assert_called_once_with('session-card')
        app.background_canvas.delete.assert_called_once_with('session-card')

    def test_unchanged_measurements_reuse_rendered_card(self):
        app, card = self.canvas(), self.card()
        OverlaySample.draw_session_card(app, card)
        app.text.reset_mock()
        OverlaySample.draw_session_card(app, {**card, 'at': 20.})
        app.text.assert_not_called()


class LiveCadenceTests(unittest.TestCase):
    def test_live_packets_keep_the_graph_visible_when_no_celebration_is_active(self):
        app = Mock(
            display_mode='live', hud_visible=True, live_generation=4,
            live_view={'run_id': 'race'}, celebration_started=None, celebration_item=None,
            live_structure=(False, None, False, None, (), None, 'race', None),
        )
        app.cancel_celebration = MethodType(OverlaySample.cancel_celebration, app)
        for index in range(3):
            OverlaySample.display(app, {'mode': 'live', 'visible': True, 'run_id': 'race',
                'points': [{'session_time': index/30, 'throttle': .8, 'brake': 0.}]})
        app.native.clear_image.assert_not_called()
        app.draw.assert_not_called()
        self.assertEqual(app.draw_trace.call_count, 3)

    def test_cancelling_a_rendered_celebration_restores_labels_and_clears_it_once(self):
        app = Mock(celebration_started=12., celebration_item=42)
        OverlaySample.cancel_celebration(app)
        OverlaySample.cancel_celebration(app)
        app.native.clear_image.assert_called_once_with()
        app.canvas.delete.assert_called_once_with('celebration')
        app.canvas.itemconfigure.assert_called_once_with('all', state='normal')
        app.background_canvas.itemconfigure.assert_called_once_with('all', state='normal')
        self.assertIsNone(app.celebration_started)
        self.assertIsNone(app.celebration_item)

    def test_notice_change_keeps_existing_graph_items_and_fast_paint_path(self):
        app = Mock(
            display_mode='live', hud_visible=True, live_generation=4,
            live_view={'run_id': 'race'}, celebration_started=None,
            live_structure=(False, None, False, None, (), None, 'race', None),
        )
        OverlaySample.display(app, {'mode': 'live', 'visible': True, 'run_id': 'race',
            'card': {'id': 'lap-1', 'text': '랩 1:21.350'}, 'points': []})
        app.draw.assert_not_called()
        app.draw_trace.assert_called_once_with()

    def test_live_packet_updates_graph_before_acknowledgement(self):
        app = Mock(
            display_mode='live', hud_visible=True, live_generation=4,
            live_view={'run_id':'race'}, celebration_started=None,
            live_structure=(False, None, False, None, (), None, 'race', None),
        )
        view = {'mode':'live', 'visible':True, 'run_id':'race',
                'points':[{'session_time':23., 'throttle':.8, 'brake':0.}]}
        OverlaySample.display(app, view)
        app.draw_trace.assert_called_once_with()
        app.draw.assert_not_called()
        self.assertIs(app.live_view, view)
        self.assertEqual(app.live_generation, 5)

    def test_live_packet_does_not_paint_over_active_celebration(self):
        practice = {'five_successes':True, 'scope':'practice', 'celebration_id':'five'}
        app = Mock(
            display_mode='live', hud_visible=True, live_generation=4,
            live_view={'practice':practice}, celebration_started=12.,
            live_celebrations={'five'},
            live_structure=(True, 'practice', False, None, (), None, None, None),
        )
        OverlaySample.display(app, {'mode':'live', 'visible':True, 'practice':practice})
        app.draw_trace.assert_not_called()
        app.draw.assert_not_called()

    def test_live_graph_keeps_fast_paint_timer_after_preview_result(self):
        # A preview can leave the scene selector on its result page.  Live
        # practice still needs the animation timer; otherwise it falls back to
        # the 100 ms idle timer and visibly steps between telemetry snapshots.
        app = Mock(
            closed=False, display_mode='live', live_received=monotonic(),
            hud_visible=True, celebration_started=None,
            live_view={'practice': {'phase': 'DURING'}},
        )
        app.scene.get.return_value = 'result'
        OverlaySample.tick(app)
        delay = app.root.after.call_args.args[0]
        self.assertLessEqual(delay, 20)
        app.draw_trace.assert_called_once()


class FooterRenderingTests(unittest.TestCase):
    def app(self, notice=None):
        app = Mock(notice_ticket=None, scale_x=1., scale_y=1.,
                   live_view={'comparison': True, 'feedback': {'delta_s': .12, 'brake_delta_m': 3},
                              'card': notice}, live_labels={'reference': 'left', 'detail': 'right'})
        app.fit_text.side_effect = lambda text, *args: text
        app.font.return_value.measure.return_value = 100
        app.x.side_effect = lambda x: x
        return app

    def test_only_notices_center_and_tint_existing_footer_then_restore_original_labels(self):
        notice = {'text': '이번 랩 피트 · 잔여 연료 0.9랩', 'kind': 'fuel', 'color': 'warning'}
        app = self.app(notice)
        OverlaySample.update_live_labels(app)
        self.assertEqual([c.kwargs['text'] for c in app.canvas.itemconfigure.call_args_list
                          if 'text' in c.kwargs], ['', ''])
        OverlaySample.draw_footer_notice(app, notice)
        self.assertEqual(app.rect.call_args.args[:5], (6, 131, 378, 18, 'notice_warning'))
        self.assertEqual(app.text.call_args.args[:3], (195, 146, notice['text']))
        self.assertEqual(app.text.call_args.kwargs['anchor'], 's')
        app.live_view['card'] = None
        app.canvas.reset_mock()
        OverlaySample.update_live_labels(app)
        self.assertEqual([c.kwargs['text'] for c in app.canvas.itemconfigure.call_args_list
                          if 'text' in c.kwargs], ['직전 코너 +0.12초', '제동 시작 3m 늦음'])
        OverlaySample.draw_footer_notice(app, None)
        app.canvas.delete.assert_called_with('footer-notice')
        self.assertIsNone(app.notice_ticket)

    def test_fallback_reference_says_it_is_reference_only_until_a_corner_is_measured(self):
        app = self.app()
        app.live_view.update(feedback={}, reference_status={'state': 'READY', 'temperature_gap_c': 18.3})
        OverlaySample.update_live_labels(app)
        texts = [c.kwargs['text'] for c in app.canvas.itemconfigure.call_args_list if 'text' in c.kwargs]
        self.assertEqual(texts, ['G61 참고용 · 노면 18°C 차', '제동 시작 —'])

    def test_same_notice_refreshes_text_without_rebuilding_unchanged_tint(self):
        app = self.app()
        notice = {'text': '랩 1:21.350', 'kind': 'lap', 'color': 'text'}
        OverlaySample.draw_footer_notice(app, notice)
        app.text.reset_mock()
        OverlaySample.draw_footer_notice(app, notice)
        app.text.assert_not_called()
        OverlaySample.draw_footer_notice(app, {**notice, 'text': '앞차 접근 · 1.8 → 0.7초', 'kind': 'closing'})
        self.assertEqual(app.rect.call_args.args[4], 'notice_traffic')
        self.assertEqual(app.text.call_args.args[2], '앞차 접근 · 1.8 → 0.7초')


class DrivingControlFooterTests(unittest.TestCase):
    def render(self, item, scale=1.):
        from scripts.overlay_rendering import OverlayRendering
        app = OverlayRendering()
        app.scale_x = app.scale_y = app.scale = scale
        app.live_labels = {}
        app.canvas = Mock()
        app.background_canvas = Mock()
        app.text = Mock()
        app.font = lambda size, bold=False: Mock(measure=lambda s: round(len(s)*size*scale))
        app.draw_control_recommendation(dict(id='advice', shown_at=0, **item))
        return ' '.join(c.args[2] for c in app.text.call_args_list)

    def test_abs_observation_never_looks_like_a_target(self):
        from control_recommendations import ControlRecommendations
        item = ControlRecommendations().choose(
            [dict(control='abs', action='observe', screen_only=True)],
            dict(abs_setting=4), {}, 10.)
        line = self.render(item)
        self.assertIn('ABS 현재 4', line)
        self.assertIn('변경 권장 없음', line)
        self.assertNotIn('→', line)
        self.assertNotIn('관측 근거', line)
        line = self.render(dict(item, current=None))
        self.assertNotIn('현재 4', line)
        self.assertNotIn('→', line)

    def test_corner_trial_keeps_target_and_return_value_ahead_of_long_corner(self):
        for scale in (.7, 1., 2.):
            for key, name, now, value, unit in [('abs','ABS',4,5,''), ('tc','TC',7,6,''),
                                                ('brake_bias','BB',51.25,51.5,'%')]:
                corner = '아주 긴 코너 이름 ' * 10
                card = dict(control=key, timing='corner', initial=now, target=value, call=corner,
                            action=key, text=corner+' 시험', level='B', return_if_worse=now)
                line = self.render(card, scale)
                self.assertIn(name, line)
                self.assertIn(f'{now:g}{unit} → {value:g}{unit}', line)
                self.assertIn('시험', line)
                self.assertIn(f'{now:g}{unit} 복귀', line)
                self.assertNotIn(corner, line)

    def test_corner_observation_and_aborted_trial_have_distinct_labels(self):
        item = dict(control='abs', timing='corner', initial=4, call='6번 코너',
                    text='6번 코너 제동 때 반대 조향이 반복됐습니다.', target=None, action='observe', level='A')
        line = self.render(item)
        self.assertIn('변경 권장 없음', line)
        self.assertIn('반대 조향', line)
        self.assertNotIn('→', line)
        line = self.render(dict(item, action='stop', target=3, level='B'))
        self.assertIn('시험 중단', line)
        self.assertIn('4 → 3', line)
        self.assertIn('복귀', line)

    def test_reserved_pit_value_and_direction_only_setup_are_not_observations(self):
        item = dict(name='좌전 공기압', control='pressure_lf', timing='pit', setup=True, state='reserved',
                    unit='kPa', current=158, target=160)
        line = self.render(item)
        self.assertIn('예약 완료', line)
        self.assertIn('158kPa → 160kPa', line)
        line = self.render(dict(item, timing='live', name='앞 ARB', target=None, direction='부드럽게'))
        self.assertIn('부드럽게', line)
        self.assertNotIn('변경 권장 없음', line)
        self.assertNotIn('→', line)


if __name__ == '__main__':
    unittest.main()
