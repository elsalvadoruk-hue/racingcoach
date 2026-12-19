"""Confirmed silent public recordings must never masquerade as delivered speech."""
import base64
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from types import SimpleNamespace
from fastapi.testclient import TestClient
from public_audio_recovery import RECOVERIES, replacement
from radio_audio import RadioAudioCache
from race_call_audio import selected_race_event
from voice_coach import AudioPreparation
import radio_phrases
import test_race_radio


class PublicAudioRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.environment=patch.dict(os.environ, {'IRACING_TTS_SPOTTER_VOICE':'ko-KR-Chirp3-HD-Fenrir',
            'IRACING_TTS_RACE_VOICE':'ko-KR-Chirp3-HD-Charon','IRACING_TTS_VOICE':'ko-KR-Chirp3-HD-Algenib'}, clear=False)
        self.environment.start();self.addCleanup(self.environment.stop)
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.speech=Mock();self.speech.synthesize.side_effect=AssertionError('No synthesis')
        self.cache=RadioAudioCache(self.speech,temporary.name)
        self.cache.directory=Path(temporary.name)

    def test_alternatives_are_existing_same_event_and_measurements(self):
        events={(role,text):key for key,role,text in radio_phrases.catalog_entries(radio_phrases.PHRASES)}
        for (role,old),(_,new) in RECOVERIES.items():
            self.assertEqual(events[role,old],events[role,new])
            self.assertEqual(re.findall(r'\d+(?:\.\d+)?',old),re.findall(r'\d+(?:\.\d+)?',new))
            self.assertNotIn((role,new),RECOVERIES)

    def test_known_silent_clip_cannot_pass_size_check_or_trigger_repair_synthesis(self):
        for role,text in RECOVERIES:
            path=self.cache.path(role,text);path.write_bytes(b'x'*192)
            self.assertFalse(self.cache.cached(role,text))
            for read in (self.cache.read_prepared,self.cache.phrase):
                with self.assertRaisesRegex(ValueError,'무음'):read(role,text)
            self.assertEqual(path.read_bytes(),b'x'*192)
        self.speech.synthesize.assert_not_called()

    def test_actual_spoken_fields_and_budget_change_without_mutating_original_event(self):
        role,old=next(iter(RECOVERIES));new=replacement(role,old)
        event={'engineer':role,'text':old,'speech_text':old,'spoken_text':old,'speech_parts':[old,'정상 문장.'],
               'speech_required_s':.1,'run_id':'same-run'}
        result=selected_race_event(event,None)
        self.assertEqual(result['speech_parts'],[new,'정상 문장.'])
        self.assertEqual(result['spoken_text'],new+' 정상 문장.')
        self.assertTrue(result['prepared_only']);self.assertGreater(result['speech_required_s'],.1)
        self.assertEqual(event['spoken_text'],old);self.assertEqual(result['run_id'],'same-run')

    def test_other_voices_and_neighbouring_values_are_unchanged(self):
        text='클래스 51위로 올라섰습니다.'
        for voice in ('Algieba','Schedar','Aoede'):
            with patch.dict(os.environ,{'IRACING_TTS_SPOTTER_VOICE':'ko-KR-Chirp3-HD-'+voice}):
                self.assertEqual(replacement('spotter',text),text)
        for text in ('클래스 50위로 올라섰습니다.','클래스 51위로 내려갔습니다.'):
            self.assertEqual(replacement('spotter',text),text)

    def test_user_selected_recording_is_preserved_and_missing_custom_does_not_change_voice(self):
        role,old=next(iter(RECOVERIES));packs=Mock();packs.has_selection.return_value=True
        packs.is_builtin.return_value=False
        packs.has.return_value=True;packs.audio.return_value='custom-prepared-audio'
        # The current binding remains selected even when its asset is absent;
        # the real packs.audio refuses it rather than changing the selected voice.
        packs.has_binding.return_value=True
        def selected_audio(*args):
            if not packs.has(*args): raise ValueError('선택한 음원이 없습니다.')
            return 'custom-prepared-audio'
        packs.audio.side_effect=selected_audio
        self.cache.custom_packs=packs
        event={'engineer':role,'speech_text':old,'spoken_text':old}
        self.assertIs(selected_race_event(event,packs),event)
        self.assertTrue(self.cache.cached(role,old))
        self.assertEqual(self.cache.read_prepared(role,old),'custom-prepared-audio')
        packs.has.return_value=False
        self.assertFalse(self.cache.cached(role,old))
        with self.assertRaises(ValueError):self.cache.read_prepared(role,old)

    def test_builtin_short_pack_missing_wording_uses_same_voice_prepared_alternative(self):
        role,old=next(iter(RECOVERIES));packs=Mock();packs.has_selection.return_value=True
        packs.has.return_value=False;packs.is_builtin.return_value=True
        event={'engineer':role,'speech_text':old,'spoken_text':old}
        self.assertEqual(selected_race_event(event,packs)['spoken_text'],replacement(role,old))
        packs.has.return_value=True
        self.assertIs(selected_race_event(event,packs),event)

    def test_preparation_requires_equivalent_recording_instead_of_retrying_silent_catalogue(self):
        role,old=next(iter(RECOVERIES));new=replacement(role,old)
        from audio_preparation_readiness import Dependency
        small_descriptor=lambda *args: iter([(Dependency(self.cache.path(role,new),'size',100),)])
        with patch('voice_coach.radio_phrases.catalog',return_value=[(role,old),(role,new)]),patch('voice_coach.fixed_catalog',return_value=[]), \
                patch('audio_preparation_readiness._strategy_sentences',return_value=[]), \
                patch('pit_command_audio.catalog',return_value=[]), \
                patch('audio_preparation_readiness.descriptor',side_effect=small_descriptor):
            preparation=AudioPreparation(self.cache)
            self.addCleanup(preparation.close)
            self.assertEqual(preparation.items(),[(role,new)])
            self.assertTrue(preparation.start_readiness())
            def wait_for(predicate):
                deadline=time.monotonic()+2.
                while time.monotonic()<deadline:
                    status=preparation.status()
                    if predicate(status): return status
                    time.sleep(.01)
                self.fail('Small owned readiness plan did not converge')
            self.assertEqual(wait_for(lambda state:state['missing']==1 and state['unchecked']==0)['missing'],1)
            self.cache.path(role,new).write_bytes(b'ID3'+b'a'*200)
            self.assertEqual(wait_for(lambda state:state['state']=='COMPLETE')['state'],'COMPLETE')
            self.assertTrue(preparation.close(timeout=1.)['closed'])
        self.speech.synthesize.assert_not_called()

    def button_service(self):
        from custom_voice_packs import CustomVoicePacks
        from radio_buttons import ButtonRadio
        packs=CustomVoicePacks(self.cache.directory/'custom')
        self.cache.custom_packs=packs
        return ButtonRadio(SimpleNamespace(fixed_audio=self.cache,custom_packs=packs)),packs

    def test_saved_fixed_buttons_keep_ids_but_play_and_report_equivalent_wording(self):
        from radio_button_library import clip_id
        service,_=self.button_service()
        for (role,old),(_,new) in RECOVERIES.items():
            with self.subTest(role=role,old=old):
                identifier=clip_id(role,old)
                payload=b'ID3'+new.encode('utf8')*5
                self.cache.path(role,new).write_bytes(payload)
                result=service.render([identifier],{})
                self.assertEqual(result['spoken'],[new])
                self.assertEqual(base64.b64decode(result['parts'][0]),payload)
                self.assertEqual(result['button_request']['items'],[identifier])
                self.assertFalse(result['missing'])
                self.assertEqual(service.library.resolve({identifier})[identifier].source,old)
        self.speech.synthesize.assert_not_called()

    def test_saved_fixed_button_missing_replacement_reports_no_spoken_words(self):
        from radio_button_library import clip_id
        service,_=self.button_service()
        for role,old in RECOVERIES:
            self.cache.path(role,old).write_bytes(b'x'*192)
            result=service.render([clip_id(role,old)],{})
            self.assertFalse(result['parts']);self.assertFalse(result['spoken'])
            self.assertEqual(result['button_request']['missing_audio'],1)
        self.speech.synthesize.assert_not_called()

    def test_saved_custom_button_and_other_voice_do_not_use_public_replacement(self):
        from radio_button_library import clip_id
        service,packs=self.button_service()
        role,old=next(iter(RECOVERIES));key='userpack@1'
        packs.selections={role:key}
        packs.loaded={key:({}, {(role,old):{'text':'사용자 녹음','audio':'take.mp3'}})}
        folder=packs._folder(key);folder.mkdir(parents=True)
        (folder/'take.mp3').write_bytes(b'ID3'+b'c'*300)
        with patch.object(packs,'audio',return_value={'audio_base64':'Y3VzdG9t'}) as read:
            result=service.render([clip_id(role,old,key)],{})
            self.assertEqual(result['spoken'],['사용자 녹음'])
            read.assert_called_once_with(role,old,exact=True)
        packs.selections={};packs.loaded={}
        with patch.dict(os.environ,{'IRACING_TTS_RACE_VOICE':'ko-KR-Chirp3-HD-Orus'}):
            self.cache.path(role,old).write_bytes(b'ID3'+b'o'*300)
            result=service.render([clip_id(role,old)],{})
            self.assertEqual(result['spoken'],[old]);self.assertFalse(result['missing'])
        self.speech.synthesize.assert_not_called()


class PublicAudioRecoveryApiTests(unittest.TestCase):
    setUp=test_race_radio.RadioRouteTests.setUp

    def test_live_probes_skip_busy_voice_locks_then_resume(self):
        packs = self.coach.custom_packs
        packs.selections = {'coach': 'userpack@1'}
        def probe():
            with self.live.lock:
                return (self.live.driving_audio_ready('test'), self.live.setup_audio_ready('test'),
                        self.live.brief_audio_ready('coach', ['test']), self.live.finish_save_audio_ready(1),
                        self.live.radio.prepared_seconds('coach', 'test', None))
        with ThreadPoolExecutor(1) as pool, patch.object(self.coach.fixed_audio, 'cached', return_value=True):
            for lock in (packs.lock, packs.reviewed.lock):
                with lock:
                    self.assertEqual(pool.submit(probe).result(timeout=.5), (False, False, False, None, None))
            with patch.object(packs, 'has', return_value=True):
                self.assertTrue(pool.submit(self.live.driving_audio_ready, 'test').result(timeout=.5))

    def test_replacement_lookup_allows_health_check_and_rejects_expired_event(self):
        old = '클래스 51위로 올라섰습니다.'
        event = self.live.radio.emit('position', self.now[0], old, speech_text=old)
        packs = self.coach.custom_packs
        packs.selections = {'spotter': 'userpack@1'}
        entered, release = Event(), Event()
        def slow_lookup(*args):
            entered.set()
            release.wait(4)
            return False
        with TestClient(self.app) as client, ThreadPoolExecutor(2) as pool, patch.object(packs, 'has', slow_lookup):
            request = pool.submit(client.post, f"/api/live-coach/spotter/radio/{event['id']}/render")
            try:
                self.assertTrue(entered.wait(2))
                pool.submit(self.live.spotter_link_health).result(timeout=.5)
                with self.live.lock:
                    self.now[0] += 120
            finally:
                release.set()
            self.assertEqual(request.result(timeout=2).json(), {'event': None})
        self.speech.synthesize.assert_not_called()

    def test_missing_alternative_is_suppressed_then_exact_prepared_bytes_and_wording_are_returned(self):
        old='클래스 51위로 올라섰습니다.'
        with patch.dict(os.environ,{'IRACING_TTS_SPOTTER_VOICE':'ko-KR-Chirp3-HD-Fenrir'}):
            event=self.live.radio.emit('position',self.now[0],old,speech_text=old)
            new=replacement('spotter',old);path=self.coach.fixed_audio.path('spotter',new)
            self.assertFalse(self.coach.prepared_report_ready(event))
            with TestClient(self.app) as client:
                url=f"/api/live-coach/spotter/radio/{event['id']}/render"
                self.assertEqual(client.post(url).json(),{'event':None,'missing_prepared_audio':True})
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_bytes(b'ID3'+b'a'*300)
                self.assertTrue(self.coach.prepared_report_ready(event))
                result=client.post(url).json()
            self.assertEqual(base64.b64decode(result['audio_base64']),path.read_bytes())
            self.assertEqual(result['event']['spoken_text'],new)
            self.assertTrue(result['event']['prepared_only'])
        self.speech.synthesize.assert_not_called()


if __name__=='__main__':unittest.main()
