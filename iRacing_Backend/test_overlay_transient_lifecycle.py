"""Transient text must expire even while a cached native HUD body stays still."""
from time import monotonic
from types import MethodType,SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from overlay_studio import defaults
from scripts.overlay_sample import OverlaySample
from scripts.overlay_studio_view import draw_coaching,draw_formation


def coach_hud(session='practice'):
    config=defaults();config['modes'][session]='coach'
    presentation={'state':'busy','layout':{'ids':[],'waiting':'straight'},'items':{}}
    font=SimpleNamespace(measure=lambda text:len(str(text))*6,metrics=lambda key:12)
    return SimpleNamespace(display_mode='live',live_view={'studio':config,'studio_session':session,
        'dashboard':{'presentation':presentation}},coaching_ticket=None,scale_x=1.,scale_y=1.,
        canvas=Mock(),background_canvas=Mock(),font_at_pixels=lambda *a:font,
        x=lambda v:v,y=lambda v:v,draw_footer_notice=Mock(),live_labels={},
        active_speech_caption=Mock(return_value=None))


class CoachingFooterTests(unittest.TestCase):
    def test_cached_coach_body_still_refreshes_expired_transcript_footer(self):
        hud=coach_hud()
        draw_coaching(hud)
        hud.canvas.reset_mock();hud.draw_footer_notice.reset_mock()
        draw_coaching(hud)
        hud.canvas.delete.assert_not_called()
        hud.draw_footer_notice.assert_called_once_with(None)

    def test_cached_formation_body_also_refreshes_the_footer(self):
        hud=coach_hud('formation')
        model={'state':'formation','formation':True,'grid':{'text':'출발 클래스 5위 · 전체 9위'},
               'layout':{'ids':[],'waiting':'data'},'items':{}}
        draw_formation(hud,model,hud.live_view['studio'])
        hud.draw_footer_notice.reset_mock();hud.canvas.reset_mock()
        draw_formation(hud,model,hud.live_view['studio'])
        hud.canvas.delete.assert_not_called()
        hud.draw_footer_notice.assert_called_once_with(None)

    def test_static_practice_result_tick_runs_independent_footer_refresh(self):
        app=Mock(closed=False,display_mode='live',live_received=monotonic(),hud_visible=True,
                 celebration_started=None,live_view={'practice':{'phase':'RESULT'}})
        app.scene.get.return_value='result'
        OverlaySample.tick(app)
        app.draw_trace.assert_not_called()
        app.refresh_footer.assert_called_once_with()

    def test_urgent_footer_is_not_dropped_by_a_practice_result(self):
        warning={'kind':'fuel','color':'warning','text':'이번 랩 피트'}
        app=Mock(live_view={'practice':{'phase':'RESULT'},'card':warning},live_labels={})
        OverlaySample.update_live_labels(app)
        app.draw_footer_notice.assert_called_once_with(warning)


class NativeCaptionStateTests(unittest.TestCase):
    def app(self):
        app=Mock(display_mode='live',hud_visible=True,notice_ticket=None,
                 live_view={'run_id':'run'},celebration_started=None)
        for name in ('active_speech_caption','clear_footer_notice','refresh_footer'):
            setattr(app,name,MethodType(getattr(OverlaySample,name),app))
        return app

    def test_no_caption_packet_consumes_old_caption_and_replay_cannot_rearm_it(self):
        app=self.app();caption={'id':1,'text':'다음 코너 연료','remaining_ms':2500}
        app.live_view['speech_caption']=caption
        with patch('scripts.overlay_rendering.monotonic',return_value=10.):
            self.assertIsNotNone(app.active_speech_caption())
        app.live_view['speech_caption']=None
        with patch('scripts.overlay_rendering.monotonic',return_value=10.2):
            self.assertIsNone(app.active_speech_caption())
        app.live_view['speech_caption']=caption
        with patch('scripts.overlay_rendering.monotonic',return_value=10.3):
            self.assertIsNone(app.active_speech_caption())
        app.live_view['speech_caption']={**caption,'id':2}
        with patch('scripts.overlay_rendering.monotonic',return_value=10.3):
            self.assertIsNotNone(app.active_speech_caption())

    def test_hidden_hud_clears_transient_items_and_cannot_resume_the_same_caption(self):
        app=self.app();app.live_view['speech_caption']={'id':1,'text':'연료','remaining_ms':2500}
        with patch('scripts.overlay_rendering.monotonic',return_value=10.):app.active_speech_caption()
        app.hud_visible=False
        with patch('scripts.overlay_rendering.monotonic',return_value=10.1):app.refresh_footer()
        app.canvas.delete.assert_called_with('footer-notice')
        app.hud_visible=True
        with patch('scripts.overlay_rendering.monotonic',return_value=10.2):
            self.assertIsNone(app.active_speech_caption())

    def test_repeated_receipts_do_not_extend_deadline(self):
        app=self.app();app.live_view['speech_caption']={'id':1,'text':'연료','remaining_ms':2500}
        with patch('scripts.overlay_rendering.monotonic',return_value=10.):app.active_speech_caption()
        with patch('scripts.overlay_rendering.monotonic',return_value=11.):app.active_speech_caption()
        self.assertEqual(app._speech_caption_until,12.5)
        with patch('scripts.overlay_rendering.monotonic',return_value=12.6):
            self.assertIsNone(app.active_speech_caption())

    def test_replaced_caption_cannot_appear_again_after_a_newer_utterance(self):
        app=self.app();old={'id':1,'text':'처음','remaining_ms':2500}
        with patch('scripts.overlay_rendering.monotonic',return_value=10.):app.active_speech_caption(old)
        with patch('scripts.overlay_rendering.monotonic',return_value=10.1):
            self.assertIsNotNone(app.active_speech_caption({**old,'id':2,'text':'다음'}))
        with patch('scripts.overlay_rendering.monotonic',return_value=10.2):
            self.assertIsNone(app.active_speech_caption(old))


if __name__=='__main__':unittest.main()
