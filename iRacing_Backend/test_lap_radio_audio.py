"""Lap render regressions with real registered routes and isolated prepared PCM."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
import wave

from fastapi.testclient import TestClient
from custom_voice_pack_format import FORMAT
import number_splice
import radio_phrases
import voice_coach
import test_race_radio as radio_fixtures


def pcm(seconds=.6, value=1200):
    output = io.BytesIO()
    with wave.open(output, 'wb') as audio:
        audio.setparams((1, 2, 24000, 0, 'NONE', ''))
        audio.writeframes(int(value).to_bytes(2, 'little', signed=True) * int(seconds * 24000))
    return output.getvalue()


class LapRadioAudioTests(unittest.TestCase):
    setUp = radio_fixtures.RadioRouteTests.setUp

    def wording(self, key='lap_time', seconds=125., seed=0):
        return radio_phrases.build('personal_best_read' if key.startswith('personal_best') else 'lap_time_read', seed, lap=seconds)['text']

    def pieces(self, text, seconds=.2):
        paths = []
        for index, piece in enumerate(number_splice.plan(text)[0]):
            path = self.coach.fixed_audio.pieces().path('spotter', piece.key).with_suffix('.wav')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(pcm(seconds, 1200 + index * 600))
            paths.append(path)
        return paths

    def pack(self, key='standard-short-spotter-fenrir@2.5.0', bindings=(), voice='Fenrir', role='spotter', style=True):
        packs = self.coach.custom_packs
        folder = packs._folder(key)
        rows = []
        for index, (source, wording) in enumerate(bindings or [('준비된 문장', '준비된 문장')]):
            raw = pcm(.6 + .1 * index, 3000 + index * 500)
            digest = hashlib.sha256(raw).hexdigest()
            row = dict(id=f'take{index}', role=role, sourceText=source, text=wording, spoken=wording,
                       audio=f'clips/{digest}.wav', sha256=digest, duration=.6 + .1 * index)
            path = folder / row['audio']; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(raw)
            rows.append(row)
        ident, version = key.split('@')
        manifest = dict(format=FORMAT, schemaVersion=3, packId=ident, version=version,
                        name='Isolated PCM', targets=[role], entries=rows)
        if style: manifest['radioStyle'] = {'length': 'short', 'voice': voice}
        (folder / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')
        # Use the actual manifest validator and configure path; suppress its persistent check-cache write.
        with patch.object(packs, '_save_checks'):
            packs.configure({role: key})
        return rows

    def event(self, key='lap_time', text=None, seconds=125., **fields):
        text = text or self.wording(key, seconds)
        event = self.live.radio.emit(key, self.now[0], '측정 화면 2분 5.00초',
            speech_text=text, speech_parts=[text], prepared_only=True, cooldown=0,
            immediate=not key.endswith('_deferred'), **fields)
        event['lap_content'] = 'numeric_only'
        if key.endswith('_deferred'): event['deferred_lap'] = True
        return event

    def render(self, event, **options):
        with TestClient(self.app) as client:
            response = client.post(f'/api/live-coach/spotter/radio/{event["id"]}/render', **options)
        self.assertEqual(response.status_code, 200, response.text)
        self.speech.synthesize.assert_not_called()
        return response.json()

    def test_builtin_short_all_four_voices_read_compact_numeric_pieces(self):
        for voice in ('Fenrir', 'Algieba', 'Schedar', 'Aoede'):
            with self.subTest(voice=voice), patch.dict(os.environ, IRACING_TTS_SPOTTER_VOICE='ko-KR-Chirp3-HD-' + voice):
                self.pack('standard-short-spotter-' + voice.lower() + '@2.5.0', voice=voice)
                for key in ('lap_time', 'personal_best', 'lap_time_deferred', 'personal_best_deferred'):
                    compact = self.wording(key); self.pieces(compact)
                    event = self.event(key, text=self.wording(key, seed=1))
                    result = self.render(event)
                    self.assertIsNotNone(result['event'])
                    self.assertEqual(result['event']['spoken_text'], compact)
                    self.assertEqual(result['event']['speech_source'], 'prepared_numeric')
                    self.assertFalse(result['event']['numeric_audio_missing'])
                    self.assertEqual(result['event']['lap_content'], 'numeric_only')
                    self.assertEqual(result['audio_timing']['basis'], 'selected_audio_bytes')

    def test_road_america_deferred_can_use_matching_selected_lap_template(self):
        key = 'lap_time_deferred'
        text = self.wording(key, seconds=126.251)
        alternate = self.wording(key, seconds=126.251, seed=1)
        self.assertNotEqual(text, alternate)
        self.pack('custom@1', [(alternate, alternate)], style=False)
        result = self.render(self.event(key, text=text))
        self.assertIsNotNone(result['event'])
        self.assertEqual(result['event']['speech_source'], 'selected_sentence')
        self.assertEqual(result['event']['spoken_text'], alternate)
        self.assertEqual(result['event']['lap_content'], 'numeric_only')

    def test_selected_lap_alternate_never_substitutes_a_wrong_recording(self):
        key = 'lap_time_deferred'
        text = self.wording(key, seconds=126.251)
        alternate = self.wording(key, seconds=126.251, seed=1)
        self.pack('custom@1', [(alternate, self.wording(key, seconds=125.1))], style=False)
        self.assertEqual(self.render(self.event(key, text=text)), {'event': None, 'missing_custom_audio': True})

    def test_missing_numeric_never_uses_fixed_update_clip(self):
        from radio_audio import texts
        update = texts('lap_time')[0]
        self.pack(bindings=[(update, '이번 랩 기록 갱신.')])
        path = self.coach.fixed_audio.path('spotter', update)
        path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(pcm())
        result = self.render(self.event())
        self.assertEqual(result, {'event': None, 'missing_custom_audio': True})

    def test_selected_exact_returns_actual_wording_with_its_bytes(self):
        text = self.wording()
        rows = self.pack('custom@1', [(text, '숫자 대신 다른 녹음입니다.')], style=False)
        result = self.render(self.event(text=text))
        self.assertEqual(result['event']['spoken_text'], rows[0]['text'])
        self.assertEqual(result['event']['speech_source'], 'selected_sentence')
        self.assertTrue(result['event']['numeric_audio_missing'])
        self.assertEqual(result['event']['lap_content'], 'nonnumeric')

    def test_selected_spoken_wording_is_not_replaced_by_numeric_display_metadata(self):
        text = self.wording()
        self.pack('custom@1', [(text, text)], style=False)
        row = self.coach.custom_packs.loaded['custom@1'][1][('spotter', text)]
        row['spoken'] = '녹음은 다른 문장입니다.'
        result = self.render(self.event())
        self.assertEqual(result['event']['spoken_text'], row['spoken'])
        self.assertTrue(result['event']['numeric_audio_missing'])
        self.assertEqual(result['event']['lap_content'], 'nonnumeric')

    def test_unselected_prepared_templates_and_long_values_keep_exact_numbers(self):
        for key in ('lap_time', 'personal_best', 'lap_time_deferred', 'personal_best_deferred'):
            for seconds in (59.96, 125., 685., 3599.8):
                with self.subTest(key=key, seconds=seconds):
                    text = self.wording(key, seconds, seed=2)
                    self.pieces(text)
                    result = self.render(self.event(key, text=text))
                    self.assertEqual(result['event']['spoken_text'], text)
                    self.assertEqual(result['event']['speech_source'], 'prepared_numeric')
                    self.assertFalse(result['event']['numeric_audio_missing'])
                    self.assertEqual(result['event']['text'], '측정 화면 2분 5.00초')
                    raw = base64.b64decode(result['audio_base64'].split(',')[-1])
                    _, rate = number_splice.read_wav(raw)
                    self.assertEqual(rate, 24000)
                    self.assertAlmostEqual(result['audio_timing']['duration_s'], .2 * len(number_splice.plan(text)[0])
                        + sum(number_splice.plan(text)[1]), places=5)

    def test_no_selection_missing_pieces_does_not_use_public_numeric_sentence(self):
        text = self.wording(seconds=685.)
        path = self.coach.fixed_audio.path('spotter', text)
        path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(pcm())
        self.assertEqual(self.render(self.event(text=text)), {'event': None, 'missing_prepared_audio': True})

    def test_opus_numeric_pieces_use_real_prepared_decoder(self):
        import soundfile as sf
        text = self.wording(seconds=133.3); paths = self.pieces(text)
        for path in paths:
            samples, rate = number_splice.read_wav(path.read_bytes())
            sf.write(path.with_suffix('.ogg'), samples, rate, format='OGG', subtype='OPUS')
            path.unlink()
        self.pack()
        result = self.render(self.event(text=text))
        self.assertEqual(result['event']['spoken_text'], text)
        self.assertEqual(result['event']['speech_source'], 'prepared_numeric')
        self.assertAlmostEqual(result['audio_timing']['duration_s'], .4, places=4)

    def test_short_numeric_capability_cannot_expand_to_other_numeric_templates(self):
        self.pack()
        text = '이번 경기 SOF는 약 2300입니다.'
        for piece in number_splice.plan(text)[0]:
            path = self.coach.fixed_audio.pieces().path('spotter', piece.key).with_suffix('.wav')
            path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(pcm(.2))
        self.assertEqual(self.render(self.event(text=text)), {'event': None, 'missing_custom_audio': True})

    def test_arbitrary_custom_and_forged_short_cannot_borrow_pieces_or_public_sentence(self):
        text = self.wording(); self.pieces(text)
        path = self.coach.fixed_audio.path('spotter', text)
        path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(pcm())
        for forged in (False, True):
            with self.subTest(forged=forged):
                self.pack('custom-forged@' + str(int(forged) + 1), style=forged)
                self.assertEqual(self.render(self.event()), {'event': None, 'missing_custom_audio': True})

    def test_builtin_voice_and_loaded_style_mismatch_cannot_borrow_numeric(self):
        text = self.wording(); self.pieces(text)
        self.pack()
        with patch.dict(os.environ, IRACING_TTS_SPOTTER_VOICE='ko-KR-Chirp3-HD-Aoede'):
            self.pieces(text)
            self.assertEqual(self.render(self.event()), {'event': None, 'missing_custom_audio': True})
        manifest = self.coach.custom_packs.manifest
        manifest['radioStyle']['voice'] = 'Aoede'
        self.assertEqual(self.render(self.event()), {'event': None, 'missing_custom_audio': True})

    def test_builtin_other_role_cannot_enable_spotter_numeric(self):
        self.pack('standard-short-race-charon@2.5.0', voice='Charon', role='race')
        # No spotter pack is selected: the existing unselected prepared path remains usable.
        self.pieces(self.wording())
        self.assertEqual(self.render(self.event())['event']['speech_source'], 'prepared_numeric')

    def test_exact_selected_numeric_does_not_require_numeric_pieces(self):
        for key in ('lap_time', 'personal_best', 'lap_time_deferred', 'personal_best_deferred'):
            with self.subTest(key=key):
                self.coach.custom_packs.loaded = {}
                text = self.wording(key)
                rows = self.pack('exact-' + key + '@1', [(text, text)], style=False)
                result = self.render(self.event(key, text=text))
                self.assertEqual(result['event']['speech_source'], 'selected_sentence')
                self.assertEqual(result['event']['lap_content'], 'numeric_only')
                self.assertFalse(result['event']['numeric_audio_missing'])
                raw = base64.b64decode(result['audio_base64'].split(',')[-1])
                self.assertEqual(hashlib.sha256(raw).hexdigest(), rows[0]['sha256'])

    def test_reviewed_takes_atomically_return_actual_each_take_wording(self):
        text = self.wording(); self.pack()
        reviewed = self.coach.custom_packs.reviewed
        entries = []
        for index, spoken in enumerate(('검수된 다른 문장입니다.', text)):
            raw = pcm(.7 + index * .1, 4000 + index * 600)
            digest = hashlib.sha256(raw).hexdigest()
            row = dict(id=f'review{index}', role='spotter', sourceText=f'take{index}', text=spoken,
                       spoken=spoken, sourceTexts=[text], reviewedVoice='Fenrir', eventKey='lap_time',
                       audio=f'clips/{digest}.wav', sha256=digest, duration=.7 + index * .1)
            path = reviewed.directory / row['audio']; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(raw)
            entries.append(row)
        manifest = dict(format=FORMAT, schemaVersion=3, packId='reviewed', version='1',
                        name='Isolated review', targets=['spotter'], entries=entries)
        (reviewed.directory/'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        for index in range(4):
            result = self.render(self.event())
            expected = entries[index % 2]
            self.assertEqual(result['event']['spoken_text'], expected['text'])
            self.assertEqual(result['event']['speech_source'], 'reviewed_sentence')
            self.assertEqual(result['event']['numeric_audio_missing'], index % 2 == 0)
            self.assertEqual(result['event']['lap_content'], 'nonnumeric' if index % 2 == 0 else 'numeric_only')
            self.assertEqual(result['audio_timing']['part_sha256'], [expected['sha256']])

    def test_missing_corrupt_wrong_rate_and_long_piece_never_synthesize_or_write(self):
        from radio_audio import texts
        for fault in ('missing', 'corrupt', 'wrong_rate', 'too_long'):
            with self.subTest(fault=fault):
                text = self.wording(seconds=685.); paths = self.pieces(text)
                if fault == 'missing': paths[-1].unlink()
                elif fault == 'corrupt': paths[-1].write_bytes(b'broken prepared fixture')
                elif fault == 'too_long': paths[-1].write_bytes(pcm(121.))
                else:
                    raw = bytearray(pcm()); raw[24:28] = (16000).to_bytes(4, 'little'); paths[-1].write_bytes(raw)
                update = self.coach.fixed_audio.path('spotter', texts('lap_time')[0])
                update.parent.mkdir(parents=True, exist_ok=True); update.write_bytes(pcm())
                before = {p: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
                          for p in self.coach.fixed_audio.directory.rglob('*') if p.is_file()}
                with patch.object(number_splice.Pieces, 'make', side_effect=AssertionError('No synthesis or repair')), \
                     patch.object(self.coach.fixed_audio, 'phrase', side_effect=AssertionError('No first-use phrase')):
                    self.assertEqual(self.render(self.event(text=text)), {'event': None, 'missing_prepared_audio': True})
                after = {p: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
                         for p in self.coach.fixed_audio.directory.rglob('*') if p.is_file()}
                self.assertEqual(after, before)

    def test_deleting_numeric_piece_after_real_readiness_cannot_fall_through(self):
        from lap_radio_audio import LapRadioAudio
        text = self.wording(); paths = self.pieces(text); self.pack()
        original = LapRadioAudio.ready
        def ready(source):
            result = original(source)
            if result and paths[-1].exists(): paths[-1].unlink()
            return result
        with patch.object(LapRadioAudio, 'ready', ready):
            self.assertEqual(self.render(self.event()), {'event': None, 'missing_custom_audio': True})

    def test_same_size_piece_rewrite_after_readiness_is_not_accepted_as_original(self):
        from lap_radio_audio import LapRadioAudio
        paths = self.pieces(self.wording()); self.pack()
        original = LapRadioAudio.ready
        changed = False
        def ready(source):
            nonlocal changed
            result = original(source)
            if result and not changed:
                changed = True; path = paths[-1]; before = path.stat()
                path.write_bytes(pcm(.2, 7000))
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            return result
        with patch.object(LapRadioAudio, 'ready', ready):
            self.assertEqual(self.render(self.event()), {'event': None, 'missing_custom_audio': True})

    def test_corrupt_builtin_numeric_piece_cannot_use_selected_update_recording(self):
        from radio_audio import texts
        update = texts('lap_time')[0]
        self.pack(bindings=[(update, '이번 랩 기록 갱신.')])
        paths = self.pieces(self.wording()); paths[-1].write_bytes(b'corrupt numeric fixture')
        self.assertEqual(self.render(self.event()), {'event': None, 'missing_custom_audio': True})

    def test_deleting_selected_exact_after_readiness_cannot_borrow_public_sentence(self):
        from lap_radio_audio import LapRadioAudio
        text = self.wording()
        row = self.pack('custom@1', [(text, text)], style=False)[0]
        selected = self.coach.custom_packs._folder('custom@1')/row['audio']
        public = self.coach.fixed_audio.path('spotter', text)
        public.parent.mkdir(parents=True, exist_ok=True); public.write_bytes(pcm())
        original = LapRadioAudio.ready
        def ready(source):
            result = original(source)
            if result and selected.exists(): selected.unlink()
            return result
        with patch.object(LapRadioAudio, 'ready', ready):
            self.assertEqual(self.render(self.event()), {'event': None, 'missing_custom_audio': True})

    def change_selection(self, mode):
        packs = self.coach.custom_packs
        if mode == 'different_key': packs.selections = {'spotter': 'other@1'}
        elif mode == 'same_key': packs.loaded = dict(packs.loaded)
        elif mode == 'same_key_entry':
            key = packs.selected; manifest, bindings = packs.loaded[key]
            packs.loaded[key] = (dict(manifest), dict(bindings))
        elif mode == 'aba':
            saved = dict(packs.selections)
            with patch.object(packs, '_save_checks'):
                packs.configure({}); packs.configure(saved)
        elif mode == 'voice': os.environ['IRACING_TTS_SPOTTER_VOICE'] = 'ko-KR-Chirp3-HD-Aoede'
        elif mode == 'style': packs.manifest['radioStyle']['voice'] = 'Aoede'

    def test_generation_changes_during_each_read_and_timing_withdraw_results(self):
        for phase in ('read', 'timing'):
            for mode in ('different_key', 'same_key', 'same_key_entry', 'aba', 'voice', 'style'):
                with self.subTest(phase=phase, mode=mode), patch.dict(os.environ, IRACING_TTS_SPOTTER_VOICE='ko-KR-Chirp3-HD-Fenrir'):
                    self.coach.custom_packs.selections = {}; self.coach.custom_packs.loaded = {}
                    self.pack(); self.pieces(self.wording())
                    changed = False
                    original = number_splice.read_wav if phase == 'read' else voice_coach.prepared_audio_timing
                    def changing(*args, **kwargs):
                        nonlocal changed
                        result = original(*args, **kwargs)
                        if not changed:
                            changed = True; self.change_selection(mode)
                        return result
                    with patch.object(number_splice if phase == 'read' else voice_coach,
                                      'read_wav' if phase == 'read' else 'prepared_audio_timing', changing):
                        self.assertEqual(self.render(self.event()), {'event': None})
                    self.assertTrue(changed)

    def test_same_key_entry_replacement_during_readiness_is_withdrawn(self):
        self.pack(); self.pieces(self.wording())
        original = number_splice.Pieces.stored
        changed = False
        def stored(path):
            nonlocal changed
            result = original(path)
            if not changed:
                changed = True; self.change_selection('same_key_entry')
            return result
        with patch.object(number_splice.Pieces, 'stored', staticmethod(stored)):
            self.assertEqual(self.render(self.event()), {'event': None})

    def test_file_and_manifest_changes_during_timing_withdraw_results(self):
        for target in ('piece', 'manifest'):
            with self.subTest(target=target):
                self.coach.custom_packs.selections = {}; self.coach.custom_packs.loaded = {}
                self.pack(); paths = self.pieces(self.wording())
                original = voice_coach.prepared_audio_timing
                def changing(*args):
                    result = original(*args)
                    if target == 'piece': paths[-1].write_bytes(pcm(.2, 7000))
                    else:
                        path = self.coach.custom_packs._folder(self.coach.custom_packs.selected)/'manifest.json'
                        path.write_text(path.read_text(encoding='utf-8') + ' ', encoding='utf-8')
                    return result
                with patch.object(voice_coach, 'prepared_audio_timing', changing):
                    self.assertEqual(self.render(self.event()), {'event': None, 'missing_custom_audio': True})

    def test_actual_duration_and_expiration_are_checked_after_async_work(self):
        self.pieces(self.wording(), seconds=1.6)
        result = self.render(self.event(ttl=2.))
        self.assertAlmostEqual(result['audio_timing']['duration_s'], 1.6)
        original = voice_coach.prepared_audio_timing
        def expire(*args):
            value = original(*args); self.now[0] += 2.01; return value
        with patch.object(voice_coach, 'prepared_audio_timing', expire):
            self.assertEqual(self.render(self.event(ttl=2.)), {'event': None})

    def test_optional_missing_sentence_and_exact_binding_classify_retained_media(self):
        text = self.wording(); self.pieces(text)
        event = self.event(); event['speech_parts'] = [text, '준비되지 않은 선택 설명입니다.']
        result = self.render(event)
        self.assertEqual(result['dropped_parts'], 1)
        self.assertEqual(result['event']['lap_content'], 'numeric_only')
        self.assertEqual(result['event']['spoken_text'], text)
        self.assertEqual(len(result['audio_timing']['part_seconds']), 1)

    def test_optional_recording_cannot_overflow_actual_receipt_wording_bound(self):
        text = self.wording(); actual = '가' * 1999
        self.pack('custom@1', [(text, actual), ('추가 설명', '나나나')], style=False)
        event = self.event(); event['speech_parts'] = [text, '추가 설명']
        result = self.render(event)
        self.assertEqual(result['event']['spoken_text'], actual)
        self.assertEqual(result['dropped_parts'], 1)
        self.assertEqual(len(result['audio_parts']), 1)

    def test_retained_numeric_and_other_selected_sentence_is_mixed(self):
        text = self.wording()
        self.pack('custom@1', [(text, text), ('추가 설명', '현재 준비된 설명입니다.')], style=False)
        event = self.event(); event['speech_parts'] = [text, '추가 설명']
        result = self.render(event)
        self.assertEqual(result['event']['spoken_text'], text + ' 현재 준비된 설명입니다.')
        self.assertEqual(result['event']['lap_content'], 'mixed')
        self.assertFalse(result['event']['numeric_audio_missing'])
        self.assertEqual(len(result['audio_parts']), 2)

    def test_unselected_prepared_sentence_preserves_actual_existing_behavior(self):
        text = '최근 페이스가 안정적입니다.'
        path = self.coach.fixed_audio.path('spotter', text)
        path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(pcm(.7))
        result = self.render(self.event(text=text))
        self.assertEqual(result['event']['spoken_text'], text)
        self.assertEqual(result['event']['speech_source'], 'prepared_sentence')
        self.assertFalse(result['event']['numeric_audio_missing'])
        self.assertEqual(result['event']['lap_content'], 'nonnumeric')

    def test_candidate_wording_change_during_timing_withdraws_prior_parts(self):
        self.pieces(self.wording())
        event = self.event()
        original = voice_coach.prepared_audio_timing
        def change(*args):
            result = original(*args); event['speech_text'] = self.wording(seconds=126.3); return result
        with patch.object(voice_coach, 'prepared_audio_timing', change):
            self.assertEqual(self.render(event), {'event': None})

    def test_rendered_receipt_validation_and_real_registered_store_endpoint(self):
        from pydantic import ValidationError
        valid = dict(spoken_text='실제 준비된 문장', source='prepared_numeric', numeric_audio_missing=False, retained_parts=1)
        for invalid in ({'spoken_text':'x' * 2001}, {'source':'path/private'}, {'source':'x' * 65},
                        {'numeric_audio_missing':1}, {'numeric_audio_missing':'false'}, {'retained_parts':True},
                        {'retained_parts':33}, {'retained_parts':-1}, {'retained_parts':1.5}, {'device_id':'private'}):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                voice_coach.RenderedRadioAudio(**{**valid, **invalid})
        row = dict(event_id='synthetic:receipt', run_id=self.live.run_id, key='lap_time', status='observed', text='측정 화면',
                   rendered_audio=valid)
        with TestClient(self.app) as client:
            response = client.post('/api/live-coach/radio-delivery', json={'events':[row]})
            self.assertEqual(response.status_code, 200, response.text)
            rows = client.get('/api/live-coach/radio-delivery').json()
            self.assertIn(valid, [r.get('rendered_audio') for r in rows['events']])
            row['rendered_audio'] = {**valid, 'retained_parts':'1'}
            self.assertEqual(client.post('/api/live-coach/radio-delivery', json={'events':[row]}).status_code, 422)
            del row['rendered_audio']
            self.assertEqual(client.post('/api/live-coach/radio-delivery', json={'events':[row]}).status_code, 200)

    def test_preflight_and_minimum_reader_share_builtin_compatibility(self):
        text = self.wording(seed=1)
        compact = self.wording()
        self.pieces(compact); self.pack()
        event = self.event(text=text)
        self.assertEqual(self.coach.radio_audio_mode(event), (True, True))
        reader = self.coach.minimum_prepared_reader(event)
        raw = reader('spotter', text)
        self.assertEqual(self.render(event)['audio_base64'], raw)
        self.pack('untrusted@1')
        self.assertEqual(self.coach.radio_audio_mode(event), (False, True))
        with self.assertRaises(ValueError): reader('spotter', text)
        with self.assertRaises(FileNotFoundError): self.coach.minimum_prepared_reader(event)('spotter', text)

    def test_same_key_withdrawal_does_not_poison_replaced_generation(self):
        text = self.wording(); self.pieces(text); self.pack()
        event = self.event()
        original = voice_coach.prepared_audio_timing
        def replace(*args):
            result = original(*args)
            self.coach.custom_packs.loaded = dict(self.coach.custom_packs.loaded)
            return result
        with patch.object(voice_coach, 'prepared_audio_timing', replace):
            self.assertEqual(self.render(event), {'event': None})
        self.assertEqual(self.render(event)['event']['speech_source'], 'prepared_numeric')

    def test_unrelated_role_dictionary_replacement_conservatively_withdraws_lap(self):
        self.pack('standard-short-coach-algenib@2.5.0', voice='Algenib', role='coach')
        coach_entry = self.coach.custom_packs.loaded[self.coach.custom_packs.selected]
        self.pack(); self.pieces(self.wording())
        original = voice_coach.prepared_audio_timing
        def replace(*args):
            result = original(*args)
            packs = self.coach.custom_packs
            packs.loaded = {**packs.loaded, 'standard-short-coach-algenib@2.5.0': coach_entry}
            packs.selections = {**packs.selections, 'coach': 'standard-short-coach-algenib@2.5.0'}
            return result
        with patch.object(voice_coach, 'prepared_audio_timing', replace):
            self.assertEqual(self.render(self.event()), {'event': None})

    def test_numeric_reads_never_hold_live_lock(self):
        self.pack(); self.pieces(self.wording())
        original = number_splice.read_wav
        def read(*args):
            self.assertTrue(self.live.lock.acquire(blocking=False))
            self.live.lock.release()
            return original(*args)
        with patch.object(number_splice, 'read_wav', read):
            self.assertIsNotNone(self.render(self.event())['event'])

    def test_ordinary_equal_and_strict_session_best_scalar_rules_stay_unchanged(self):
        from race_radio import RaceRadio
        base = dict(lap_completed=6, lap_last_s=126., lap_best_s=124., lap_current_s=125.,
            incidents=0, on_pit_road=False, session_time=100., speed_mps=40., brake=0.,
            steering_rad=0., car_left_right=1, on_track=True, is_replay=False,
            session_state=4, session_flags=0)
        cases = [(125.,124.,124.,126.,True,'lap_time'),
                 (123.,123.,124.,126.,True,'personal_best'),
                 (124.,124.,124.,126.,True,'lap_time'),
                 (126.,124.,124.,126.,True,'lap_time'),
                 (126.,124.,124.,126.,False,None),
                 (123.,123.,None,126.,True,'lap_time')]
        for last, best, old_best, old_last, reset, expected in cases:
            with self.subTest(last=last, best=best, old_best=old_best, reset=reset):
                radio = RaceRadio(); radio.run_id = 'synthetic'; radio.metadata = {'session_type':'Race'}
                previous = {**base, 'lap_last_s': old_last, 'lap_best_s': old_best,
                            'lap_current_s':125. if reset else .5}
                current = {**base, 'lap_completed':7, 'lap_last_s':last, 'lap_best_s':best,
                           'lap_current_s':.1 if reset else .6}
                radio.latest = current; radio._laps(current, previous, 1000.)
                events = [event for event in radio.pending if event['key'] in ('lap_time','personal_best')]
                self.assertEqual(events[0]['key'] if events else None, expected)


if __name__ == '__main__':
    unittest.main()
