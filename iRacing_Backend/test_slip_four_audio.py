"""Selected prepared driving recordings used by ordinary slip coaching.

Read-only source audio copies, isolated packs, no synthesis/SDK/physical output.
The adapter probe isolates the audio boundary; source/action validity is tested
by the practical-coaching and producer suites.
"""
import base64
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from builtin_radio import PACKS
from driving_phrases import VARIANTS
from live_telemetry import LiveTelemetry
from radio_audio import RadioAudioCache
from slip_coaching import SlipCoaching
from voice_coach import VoiceCoach, _prepared_clip_seconds
from voice_notes import VoiceNoteStore

ACTIONS = ('release_earlier', 'release_later', 'throttle_earlier',
           'throttle_later', 'chain_entry_slower')


class AudioBoundary(SlipCoaching):
    def approved_texts(self, action):
        return VARIANTS.get(action, super().approved_texts(action))

    def _current(self, *_args, **_kwargs):
        return True

    def applicable(self, *_args, **_kwargs):
        return True


def raw_audio(encoded):
    return base64.b64decode(encoded.split(',', 1)[1] if encoded.startswith('data:') else encoded)


class SlipFourAudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1]/'data'
        cls.short_key = next(key for key, (role, _) in PACKS.items() if role == 'coach')
        manifest_path = root/'short_radio'/cls.short_key/'manifest.json'
        if not manifest_path.is_file():
            raise unittest.SkipTest('Optional local approved driving audio is unavailable.')
        manifest = json.loads(manifest_path.read_text(encoding='utf8'))
        rows = {(row['role'], row['sourceText']): row for row in manifest['entries']}
        source = RadioAudioCache(Mock(), root/'radio_audio')
        cls.recordings = {}
        for action in ACTIONS:
            for text in VARIANTS[action]:
                path = source.path('coach', text)
                row = rows.get(('coach', text))
                short_path = root/'short_radio'/cls.short_key/row['audio'] if row else None
                if not path.is_file() or short_path is None or not short_path.is_file():
                    raise unittest.SkipTest('Optional complete approved driving audio is unavailable.')
                cls.recordings[text] = dict(normal=path.read_bytes(), row=row, short=short_path.read_bytes())

    @contextmanager
    def fixture(self, style='default'):
        with tempfile.TemporaryDirectory(prefix='slip-four-audio-') as directory:
            root = Path(directory)
            with patch.dict(os.environ, {'IRACING_RADIO_AUDIO_DIR': str(root/'audio')}):
                live = LiveTelemetry(clock=lambda: 1700000000.)
                live.driving_learning.close()
                speech = Mock()
                speech.synthesize.side_effect = AssertionError('Synthesis forbidden')
                coach = VoiceCoach(live, VoiceNoteStore(root/'notes.sqlite3'), speech=speech)
                try:
                    rows = []
                    for text, recording in self.recordings.items():
                        path = coach.fixed_audio.path('coach', text)
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(recording['normal'])
                        row = recording['row']; rows.append(row)
                        short_path = coach.custom_packs._folder(self.short_key)/row['audio']
                        short_path.parent.mkdir(parents=True, exist_ok=True)
                        short_path.write_bytes(recording['short'])
                    if style == 'short':
                        coach.custom_packs.selections = {'coach': self.short_key}
                        coach.custom_packs.loaded = {self.short_key: ({'entries': rows},
                            {(row['role'], row['sourceText']): row for row in rows})}
                    elif style == 'private':
                        coach.custom_packs.selections = {'coach': 'isolated-private@1'}
                        coach.custom_packs.loaded = {'isolated-private@1': ({'entries': []}, {})}
                    adapter = AudioBoundary()
                    seconds = lambda text: coach.prepared_race_seconds('coach', text, text)
                    yield SimpleNamespace(coach=coach, live=live, speech=speech, adapter=adapter,
                                          seconds=seconds, root=root)
                    speech.synthesize.assert_not_called()
                finally:
                    live.driving_learning.close()

    def candidate(self, fixture, action):
        fixture.adapter._published = {'models': ({'action': action, 'window': 'C1'},)}
        return fixture.adapter.candidates(None, [{'id': 'C1'}], 1700000000.,
                                          fixture.live.driving_audio_ready, fixture.seconds)

    def test_actual_pack_duration_and_first_usable_equivalent_wording(self):
        for style in ('default', 'short'):
            with self.subTest(style=style), self.fixture(style) as f:
                for action in ACTIONS:
                    choices = []
                    for text in VARIANTS[action]:
                        encoded = f.coach.fixed_audio.read_prepared('coach', text)
                        duration = _prepared_clip_seconds(encoded)
                        self.assertEqual(f.seconds(text), duration)
                        self.assertTrue(f.live.driving_audio_ready(text))
                        if duration <= 4:
                            choices.append((text, duration))
                    model, = self.candidate(f, action)
                    self.assertEqual((model['_prepared_speech'], model['_prepared_seconds']), choices[0])
                    model['_speech'] = model['_prepared_speech']
                    self.assertTrue(f.adapter.audio_valid(model, f.live.driving_audio_ready, f.seconds))

    def test_strict_adapter_does_not_gain_new_actions(self):
        strict = SlipCoaching()
        for action in ACTIONS:
            self.assertEqual(strict.approved_texts(action), ())
        self.assertEqual(len(strict.approved_texts('slip_turnin_brake_lower')), 1)

    def test_practical_catalog_contains_all_existing_variants_only(self):
        from slip_practical_coaching import PracticalSlipCoaching
        adapter = PracticalSlipCoaching()
        for action in ACTIONS:
            self.assertEqual(adapter.approved_texts(action), VARIANTS[action])
        self.assertEqual(adapter.approved_texts('unapproved_throttle_smoother'), ())

    def test_missing_private_and_short_pack_never_borrow_default_clip(self):
        for style in ('private', 'short'):
            with self.subTest(style=style), self.fixture(style) as f:
                key = f.coach.custom_packs.selections['coach']
                f.coach.custom_packs.loaded[key] = ({'entries': []}, {})
                for action in ACTIONS:
                    for text in VARIANTS[action]:
                        self.assertTrue(f.coach.fixed_audio.path('coach', text).is_file())
                        self.assertFalse(f.live.driving_audio_ready(text))
                        self.assertIsNone(f.seconds(text))
                    self.assertEqual(self.candidate(f, action), [])

    def test_missing_corrupt_or_long_clips_withhold_whole_action_without_synthesis(self):
        for change in ('missing', 'corrupt', 'long'):
            with self.subTest(change=change), self.fixture() as f:
                long = self.recordings[VARIANTS['throttle_earlier'][0]]['normal']
                for text in VARIANTS['release_earlier']:
                    path = f.coach.fixed_audio.path('coach', text)
                    if change == 'missing':
                        path.unlink()
                    else:
                        path.write_bytes(b'invalid-recording'*30 if change == 'corrupt' else long)
                self.assertEqual(self.candidate(f, 'release_earlier'), [])

    def test_exact_original_wording_and_duration_rechecked_when_queued(self):
        with self.fixture() as f:
            model, = self.candidate(f, 'release_earlier')
            model['_speech'] = model['_prepared_speech']
            original = model['_speech']; path = f.coach.fixed_audio.path('coach', original)
            stamp = path.stat()
            self.assertTrue(f.adapter.audio_valid(model, f.live.driving_audio_ready, f.seconds))
            # Same path/mtime cannot preserve the cached duration of old bytes.
            path.write_bytes(self.recordings[VARIANTS['throttle_later'][0]]['normal'])
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertFalse(f.adapter.audio_valid(model, f.live.driving_audio_ready, f.seconds))
            path.write_bytes(self.recordings[original]['normal'])
            model['_speech'] = VARIANTS['release_later'][0]
            self.assertFalse(f.adapter.audio_valid(model, f.live.driving_audio_ready, f.seconds))

    def test_selected_private_audio_measured_and_integrity_checked(self):
        import soundfile as sf
        with self.fixture('private') as f:
            text = VARIANTS['throttle_later'][0]
            samples, rate = sf.read(io.BytesIO(self.recordings[text]['normal']), dtype='int16')
            buffer = io.BytesIO(); sf.write(buffer, samples, rate, format='WAV', subtype='PCM_16')
            raw = buffer.getvalue(); checksum = hashlib.sha256(raw).hexdigest()
            row = dict(id='approved-throttle-later', role='coach', sourceText=text,
                       text=text, spoken=text, audio=f'clips/{checksum}.wav',
                       sha256=checksum, duration=len(samples)/rate)
            packs = f.coach.custom_packs; key = packs.selections['coach']
            path = packs._folder(key)/row['audio']; path.parent.mkdir(parents=True); path.write_bytes(raw)
            packs.loaded[key] = ({'entries': [row]}, {('coach', text): row})
            model, = self.candidate(f, 'throttle_later')
            self.assertEqual(model['_prepared_seconds'], len(samples)/rate)
            self.assertEqual(raw_audio(f.coach.fixed_audio.read_prepared('coach', text)), raw)
            path.write_bytes(raw[:-2]+b'XX')
            self.assertIsNone(f.seconds(text))
            self.assertEqual(self.candidate(f, 'throttle_later'), [])

    def test_actual_render_route_returns_selected_approved_bytes_and_no_synthesis(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from voice_coach import register_voice_routes
        for style in ('default', 'short'):
            with self.subTest(style=style), self.fixture(style) as f:
                app = FastAPI(); register_voice_routes(app, f.coach, None, None, None, None)
                with TestClient(app) as client:
                    for action in ACTIONS:
                        model, = self.candidate(f, action); text = model['_prepared_speech']
                        event = dict(id=action, key='learned_chain' if action.startswith('chain') else 'learned_technique',
                                     text=text, speech_text=text, engineer='coach', prepared_only=True)
                        with patch.object(f.live.radio, 'get', return_value=event):
                            response = client.post('/api/live-coach/spotter/radio/'+action+'/render')
                        self.assertEqual(response.status_code, 200)
                        result = response.json()
                        self.assertEqual(result['event']['speech_text'], text)
                        expected = self.recordings[text]['short' if style == 'short' else 'normal']
                        self.assertEqual(raw_audio(result['audio_base64']), expected)
                        self.assertEqual(result['dropped_parts'], 0)
                        self.assertTrue(result['event']['prepared_only'])


if __name__ == '__main__':
    unittest.main()
