"""Prepared-only fixed slip audio, private packs and question failure handling."""
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from radio_audio import RadioAudioCache, fixed_catalog
from slip_audio import LINES, read
from local_speech import LocalQuestion
import test_slip_question as fixtures


class SlipAudioCacheTests(unittest.TestCase):
    def test_bulk_synthesis_list_excludes_prepared_only_slip_without_hiding_library(self):
        from voice_coach import AudioPreparation
        with patch('voice_coach.radio_phrases.catalog',return_value=[]):
            job=AudioPreparation(SimpleNamespace(custom_packs=None))
            self.assertTrue(job.items())
            self.assertFalse(set(job.items()).intersection(LINES.values()))
            self.assertTrue(set(LINES.values()).issubset(set(fixed_catalog())))

    def test_all_approved_lines_are_catalogued_and_missing_never_synthesizes(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ',{'IRACING_RADIO_AUDIO_DIR':''}):
            provider=Mock(); cache=RadioAudioCache(provider,Path(folder))
            for role,text in LINES.values():
                self.assertIn((role,text),fixed_catalog())
                with self.assertRaises(FileNotFoundError):cache.phrase(role,text)
            provider.synthesize.assert_not_called()

    def test_builtin_short_uses_exact_take_but_private_missing_never_changes_voice(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ',{'IRACING_RADIO_AUDIO_DIR':''}):
            cache=RadioAudioCache(Mock(),Path(folder))
            text=LINES['slip_recent_unavailable'][1]
            cache.path('coach',text).write_bytes(b'existing-recording'*20)
            cache.custom_packs=SimpleNamespace(selections={'coach':'short'},has=lambda *a:False,is_builtin=lambda key:key=='short')
            self.assertTrue(cache.read_prepared('coach',text))
            cache.custom_packs.selections['coach']='private'
            with self.assertRaises(FileNotFoundError):cache.read_prepared('coach',text)
            cache.speech.synthesize.assert_not_called()


class SlipAudioQuestionTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.SlipQuestionServiceTests.setUp

    async def test_missing_audio_preserves_measured_display_and_never_uses_other_text(self):
        with patch.object(self.buttons,'read_clip',side_effect=FileNotFoundError) as audio:
            result=await self.service.ask(LocalQuestion(owner='test-owner',capture_id='missing-slip-clip',text='방금 코너 어땠어'))
        self.assertFalse(result['audio_parts'])
        self.assertIn('2.1도',result['note']['reply'])
        self.assertIn('음원 없음',result['warning'])
        audio.assert_called_once_with('slip_recent_observation','coach','방금 코너. 관측값 화면 표시.')

    async def test_speak_false_retains_reason_and_does_not_request_unavailable_audio(self):
        self.context['slip_question_scope']['corner_in_progress']=True
        with patch.object(self.buttons,'read_clip') as audio:
            result=await self.service.ask(LocalQuestion(owner='test-owner',capture_id='silent-unavailable',text='방금 코너 어땠어',speak=False))
        self.assertFalse(result['audio_parts']);self.assertFalse(result['spoken_text'])
        self.assertIn('관측하는 중',result['warning']);audio.assert_not_called()

    async def test_unavailable_target_change_while_preparing_cancels_audio(self):
        self.context['slip_question_scope']['corner_in_progress']=True
        def changed(*args):
            self.context['slip_question_scope']['corner_id']='next'
            return 'prepared'
        self.buttons.read_clip=changed
        result=await self.service.ask(LocalQuestion(owner='test-owner',capture_id='unavailable-switch',text='방금 코너 어땠어'))
        self.assertEqual(result['note']['context']['local_question']['result'],'stale')
        self.assertFalse(result['audio_parts']);self.assertFalse(result['spoken_text'])


if __name__=='__main__':unittest.main()
