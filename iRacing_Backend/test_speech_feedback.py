from types import MethodType,SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from speech_feedback import RecognitionCaption,notify_recognition
from scripts.overlay_sample import OverlaySample
from overlay_control import OverlayController
from test_overlay_control import active


def context(game='iracing',run='run'):
    return {'connected':True,'game':game,'identity':{'game':game},'run_id':run,'snapshot':{'run_id':run}}


class CaptionTests(unittest.TestCase):
    def setUp(self):
        self.now=10.
        self.captions=RecognitionCaption(clock=lambda:self.now)

    def test_raw_sentence_displays_once_for_two_and_a_half_seconds(self):
        self.assertTrue(self.captions.offer('피트 타이이어 교체취.',context()))
        row=self.captions.view(context())
        self.assertEqual(row['text'],'피트 타이이어 교체취.')
        self.assertEqual(row['remaining_ms'],2500)
        self.now+=2.4
        self.assertEqual(self.captions.view(context())['id'],row['id'])
        self.now+=.11
        self.assertIsNone(self.captions.view(context()))

    def test_new_utterance_replaces_old_and_old_scope_cannot_reappear(self):
        self.captions.offer('첫 문장',context())
        old=self.captions.view(context())['id']
        self.now+=1
        self.captions.offer('둘째 문장',context())
        self.assertNotEqual(self.captions.view(context())['id'],old)
        self.assertIsNone(self.captions.view(context(run='next')))
        self.assertIsNone(self.captions.view(context()))

    def test_game_change_disconnect_empty_or_unbounded_input_does_not_leak(self):
        self.assertFalse(self.captions.offer('',context()))
        self.assertFalse(self.captions.offer('test',context(run=None)))
        self.captions.offer('a'*500,context())
        self.assertLessEqual(len(self.captions.view(context())['text']),160)
        self.assertIsNone(self.captions.view(context(game='lmu')))
        self.captions.offer('test',context())
        self.assertIsNone(self.captions.view({**context(),'connected':False}))

    def test_observer_failure_never_blocks_a_question(self):
        coach=SimpleNamespace(recognition_listener=Mock(side_effect=RuntimeError('fixture')))
        self.assertFalse(notify_recognition(coach,'test',context()))
        self.assertFalse(notify_recognition(SimpleNamespace(),'test',context()))

    def test_controller_sends_caption_and_removes_it_in_the_next_expired_patch(self):
        controller=OverlayController()
        controller._start_child=Mock();controller.command=Mock();controller.auto_show=True
        controller.speech_captions=self.captions
        data={**active(),'identity':{'game':'iracing'}}
        source={**data,'game':'iracing'}
        self.captions.offer('피트 타이이어 교체취.',source)
        controller.sync(data,report=False)
        self.assertEqual(controller.command.call_args.args[1]['speech_caption']['text'],'피트 타이이어 교체취.')
        self.now+=2.6
        controller.sync(data,report=False)
        self.assertEqual(controller.command.call_args.args[0],'display_patch')
        self.assertIsNone(controller.command.call_args.args[1]['speech_caption'])


class CaptionRenderingTests(unittest.TestCase):
    def app(self):
        app=Mock(display_mode='live',notice_ticket=None,scale_x=1.,scale_y=1.,
                 live_view={'run_id':'run'},live_labels={'reference':'left','detail':'right'})
        app.fit_text.side_effect=lambda text,*_:text
        app.font.return_value.measure.return_value=100
        app.x.side_effect=lambda x:x
        app.draw_speech_caption=MethodType(OverlaySample.draw_speech_caption,app)
        return app

    def test_caption_uses_centered_footer_and_repeated_packets_do_not_extend_ttl(self):
        app=self.app()
        caption={'id':1,'text':'피트 타이이어 교체취.','remaining_ms':2500}
        with patch('scripts.overlay_rendering.monotonic',return_value=10.):
            self.assertTrue(app.draw_speech_caption(caption))
        self.assertEqual(app.text.call_args.args[:3],(195,146,'인식: 피트 타이이어 교체취.'))
        self.assertEqual(app.rect.call_args.args[:4],(6,131,378,18))
        with patch('scripts.overlay_rendering.monotonic',return_value=12.6):
            self.assertFalse(app.draw_speech_caption(caption))
        with patch('scripts.overlay_rendering.monotonic',return_value=12.6):
            self.assertTrue(app.draw_speech_caption({**caption,'id':2}))

    def test_warning_keeps_priority_over_transcript(self):
        app=self.app()
        app.live_view['speech_caption']={'id':1,'text':'연료 얼마','remaining_ms':2500}
        warning={'text':'이번 랩 피트','kind':'fuel','color':'warning'}
        OverlaySample.draw_footer_notice(app,warning)
        self.assertEqual(app.text.call_args.args[2],'이번 랩 피트')


if __name__=='__main__':unittest.main()
