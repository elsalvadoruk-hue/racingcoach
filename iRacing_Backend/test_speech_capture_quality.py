"""Real worker gating and request/store/export boundaries without devices or ASR models."""
import base64
import io
import json
import os
import struct
import sys
import tempfile
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave
import zipfile

import local_speech_worker as worker
from local_speech import LocalQuestion, register
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
import test_local_speech as fixtures
import speech_diagnostics


def audio(values):
    output = io.BytesIO()
    with wave.open(output, 'wb') as wav:
        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(16000)
        wav.writeframes(struct.pack('<' + 'h' * len(values), *values))
    return base64.b64encode(output.getvalue()).decode('ascii')


def recognize(values):
    calls = []
    segment = SimpleNamespace(text='남은 연료', no_speech_prob=.1, avg_logprob=-.1, compression_ratio=1.)
    class Model:
        def __init__(self, *args, **kwargs): pass
        def transcribe(self, samples, **kwargs):
            calls.append(len(samples))
            return [segment], None
    output = io.StringIO()
    with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ), \
            patch.dict(sys.modules, {'faster_whisper': SimpleNamespace(WhisperModel=Model)}), \
            patch.object(sys, 'argv', ['worker', '--packages', folder, '--model', folder]), \
            patch.object(sys, 'stdin', io.StringIO(json.dumps({'audio': audio(values)}) + '\n')), \
            patch.object(sys, 'stdout', output):
        worker.main()
    return json.loads(output.getvalue().splitlines()[-1]), calls


class WorkerInputQualityTests(unittest.TestCase):
    def test_worker_entrypoint_still_boots_in_isolated_python(self):
        result = subprocess.run([sys.executable, '-I', worker.__file__, '--help'], capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))

    def test_same_quiet_phrase_survives_leading_and_trailing_silence(self):
        phrase = [164, -164] * 8000
        original, first = recognize(phrase)
        padded, second = recognize([0] * 16000 + phrase + [0] * 32000)
        self.assertEqual(original['text'], '남은 연료')
        self.assertEqual(padded['text'], original['text'])
        self.assertEqual(len(first), 1); self.assertEqual(len(second), 1)

    def test_all_zero_audio_is_measured_without_running_model(self):
        result, calls = recognize([0] * 16000)
        self.assertEqual(result['reason'], 'no_speech'); self.assertEqual(calls, [])
        quality = result.get('audio_quality', {})
        self.assertEqual(quality.get('sample_count'), 16000)
        self.assertEqual(quality.get('duration_ms'), 1000)
        self.assertEqual(quality.get('rms'), 0.)
        self.assertEqual(quality.get('zero_ratio'), 1.)
        self.assertEqual(quality.get('gate'), 'below_threshold')

    def test_faint_signal_and_isolated_click_are_not_rescued_by_local_peak(self):
        for values in ([32, -32] * 32000, [0] * 31999 + [2000] + [0] * 32000):
            with self.subTest(kind=max(values)):
                result, calls = recognize(values)
                self.assertEqual(result['reason'], 'no_speech')
                self.assertEqual(calls, [])

    def test_original_pcm_reaches_decoder_without_gain_trimming_or_time_change(self):
        values = [0] * 8000 + [164, -164] * 4000 + [0] * 48000
        result, calls = recognize(values)
        self.assertEqual(calls, [len(values)])
        self.assertEqual(result.get('audio_quality', {}).get('gate'), 'sustained_window')

    def test_nonfinite_processed_audio_never_reaches_model_gate(self):
        from speech_input import analyze_signal
        for value in (float('nan'), float('inf'), -float('inf')):
            self.assertEqual(analyze_signal([value] * 4000)['gate'], 'invalid_signal')


class CaptureBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixtures.QuestionTests.setUp(self)
        self.f = self

    def payload(self, **values):
        return fixtures.QuestionTests.payload(self, **values)

    async def test_capture_timing_and_quality_survive_real_question_store_and_export(self):
        quality = {'sample_count': 16000, 'duration_ms': 1000, 'rms': 0., 'peak': 0.,
                   'zero_ratio': 1., 'clipped_ratio': 0., 'gate': 'below_threshold',
                   'device_id': 'never-export-device', 'audio_base64': 'never-export-audio'}
        self.f.runtime.recognize = lambda *args: {'text': '', 'reason': 'no_speech', 'audio_quality': quality}
        result = await self.f.service.ask(self.f.payload(audio_base64=audio([0]*16000), delivery={
            'capture_ms': 2175, 'open_ms': 100, 'input_ready_ms': 180, 'frontend_asset': 'main.1234abcd.js',
            'device_id': 'never-export-device', 'owner': 'never-export-owner',
            'processing': {'profile': 'echo_off', 'effective': {'noiseSuppression': True, 'deviceId': 'never-export-device'}}}))
        detail = result['note']['context']['local_question']
        self.assertEqual(detail.get('capture', {}).get('capture_ms'), 2175)
        self.assertEqual(detail.get('audio_quality', {}).get('sample_count'), 16000)
        self.assertEqual(detail['result'], 'no_speech')
        batch = speech_diagnostics.batch(self.f.store, {'given_at': 1000}, {}, 9999999999, 'test')
        with zipfile.ZipFile(io.BytesIO(batch['data'])) as archive:
            raw = archive.read('local-speech.jsonl').decode('utf-8')
        exported = json.loads(raw)['recognition']
        self.assertEqual(exported.get('capture', {}).get('capture_ms'), 2175)
        self.assertEqual(exported.get('audio_quality', {}).get('gate'), 'below_threshold')
        for private in ('never-export-device', 'never-export-audio', 'never-export-owner'):
            self.assertNotIn(private, raw)

    async def test_test_endpoint_keeps_same_capture_quality_without_live_car_or_commands(self):
        quality = {'sample_count': 16000, 'duration_ms': 1000, 'rms': 0., 'peak': 0., 'gate': 'below_threshold'}
        self.f.runtime.recognize = lambda *args: {'text': '', 'reason': 'no_speech', 'audio_quality': quality}
        app, router = FastAPI(), APIRouter()
        service = register(router, self.f.coach, self.f.buttons); service._runtime = self.f.runtime
        app.include_router(router)
        with TestClient(app) as client:
            result = client.post('/local-speech/test', json={'owner': 'test-owner', 'audio_base64': audio([0]*16000),
                'delivery': {'capture_ms': 1250, 'frontend_asset': 'main.1234abcd.js'}})
        self.assertEqual(result.status_code, 200)
        detail = self.f.store.list()[0]['context']['local_question']
        self.assertEqual(detail.get('capture', {}).get('capture_ms'), 1250)
        self.assertEqual(detail.get('audio_quality', {}).get('duration_ms'), 1000)
        self.assertEqual(result.json().get('audio_quality', {}).get('gate'), 'below_threshold')

    async def test_missing_diagnostics_remain_compatible_and_no_speech_never_sends_command(self):
        self.f.runtime.recognize = lambda *args: {'text': '피트 급유 15리터', 'reason': 'no_speech'}
        result = await self.f.service.ask(self.f.payload(audio_base64=audio([0]*16000), allow_pit_commands=True))
        self.assertFalse(result.get('command_result'))
        self.assertFalse(result.get('audio_parts'))
        self.assertEqual(result['note']['context']['local_question']['result'], 'no_speech')

    async def test_export_keeps_only_random_capture_and_run_ids_and_valid_numeric_metadata(self):
        run = '382c0c41-8bc9-410f-925b-05226fead30a'
        identifier = '9efc76ee-1ab1-4503-aa9c-39cba25dbd92'
        self.f.context['snapshot']['run_id'] = run
        self.f.runtime.recognize = lambda *args: {'text':'', 'reason':'no_speech',
            'audio_quality': {'rms': float('nan'), 'deviceId': 'private-microphone'}}
        result = await self.f.service.ask(LocalQuestion(owner='test-owner', capture_id=identifier,
            audio_base64=audio([0]*16000), delivery={'capture_ms':1000}))
        batch = speech_diagnostics.batch(self.f.store, {'given_at':1000}, {}, 9999999999, 'test')
        with zipfile.ZipFile(io.BytesIO(batch['data'])) as archive:
            raw = archive.read('local-speech.jsonl').decode('utf-8')
        row = json.loads(raw)
        self.assertEqual(row.get('capture_id'), identifier)
        self.assertEqual(row['snapshot'].get('run_id'), run)
        self.assertNotIn('private-microphone', raw)
        self.assertNotIn('NaN', raw)

    async def test_nonfinite_client_timing_is_rejected_before_recognition(self):
        from pydantic import ValidationError
        for value in (float('nan'), float('inf'), -1, 120001, True):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                self.f.payload(delivery={'capture_ms':value})

    async def test_rounded_tiny_signal_does_not_claim_completely_absent_input(self):
        self.f.runtime.recognize=lambda *args:{'text':'','reason':'no_speech',
            'audio_quality':{'gate':'below_threshold','peak':0.,'rms':0.,'zero_ratio':0.}}
        result=await self.f.service.ask(self.f.payload(audio_base64=audio([0]*16000)))
        self.assertIn('음량이 작아',result['warning'])


if __name__ == '__main__': unittest.main()
