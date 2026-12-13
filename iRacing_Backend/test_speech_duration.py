"""Exact selected audio budgets; synthetic PCM only and no application stores."""
import asyncio
import base64
import io
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock
import wave

from voice_coach import VoiceCoach, register_voice_routes
from radio_audio import RadioAudioCache
from radio_policy import report_speech_budget
from speech_timing import prepared_audio_timing, prepared_clip_seconds, timed_spotter_manifest


def pcm(seconds, rate=24000):
    stream = io.BytesIO()
    with wave.open(stream, 'wb') as audio:
        audio.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        audio.writeframes(b'\0\0' * round(seconds * rate))
    return base64.b64encode(stream.getvalue()).decode('ascii')


class SelectedAudioDurationTests(unittest.TestCase):
    def setUp(self):
        self.event = {'id': 'run:1', 'key': 'position', 'engineer': 'spotter', 'priority': 1,
                      'speech_text': 'selected', 'speech_required_s': 9.}
        self.audio = {'selected': pcm(2.6)}
        self.coach = VoiceCoach.__new__(VoiceCoach)
        self.coach.custom_packs = SimpleNamespace(selected=None, selections={}, generation=0,
            has_selection=lambda role: False, has_binding=lambda role, text: False)
        self.coach.cloud_lock = asyncio.Lock()
        self.coach.fixed_audio = SimpleNamespace(cached=lambda role, text: text in self.audio,
            phrase=lambda role, text: self.audio[text], read_prepared=lambda role, text: self.audio[text])
        self.coach.fixed_audio.custom_packs = self.coach.custom_packs
        self.coach.fixed_audio.rendition = RadioAudioCache.rendition.__get__(self.coach.fixed_audio)
        self.coach.speech = MagicMock()
        self.coach.live = SimpleNamespace(lock=threading.RLock(), clock=lambda: 1.,
                                          radio=SimpleNamespace(get=lambda *args: self.event))
        app = SimpleNamespace(include_router=lambda router: setattr(app, 'routes', router.routes))
        register_voice_routes(app, self.coach, None, None, None, None)
        self.render = next(r.endpoint for r in app.routes if r.path.endswith('/radio/{identifier}/render'))

    def test_selected_payload_has_measured_timing_without_rewriting_estimate(self):
        result = asyncio.run(self.render('run:1'))
        self.assertEqual(result['event']['speech_required_s'], 9.)
        timing = result['audio_timing']
        self.assertEqual(timing['basis'], 'selected_audio_bytes')
        self.assertAlmostEqual(timing['duration_s'], 2.6)
        self.assertEqual(timing['part_seconds'], [2.6])
        self.assertEqual(len(timing['part_sha256'][0]), 64)
        self.coach.speech.synthesize.assert_not_called()

    def test_multipart_measures_only_retained_parts_in_playback_order(self):
        self.event.update(speech_parts=['selected', 'optional', 'last'])
        self.audio['last'] = pcm(1.2)
        # Optional missing clips follow the existing omission behavior.
        self.coach.fixed_audio.phrase = lambda role, text: self.audio[text] if text in self.audio else (_ for _ in ()).throw(ValueError('missing'))
        self.coach.fixed_audio.cached = lambda role, text: text in self.audio
        result = asyncio.run(self.render('run:1'))
        self.assertEqual(result['dropped_parts'], 1)
        self.assertEqual(result['audio_timing']['part_seconds'], [2.6, 1.2])
        self.assertAlmostEqual(result['audio_timing']['duration_s'], 3.8)

    def test_replacement_bytes_invalidate_cached_duration_identity(self):
        first = asyncio.run(self.render('run:1'))['audio_timing']
        self.audio['selected'] = pcm(4.1)
        changed = asyncio.run(self.render('run:1'))['audio_timing']
        self.assertAlmostEqual(changed['duration_s'], 4.1)
        self.assertNotEqual(first['part_sha256'], changed['part_sha256'])

    def test_unknown_payload_does_not_claim_measured_duration(self):
        self.audio['selected'] = 'not an audio payload'
        result = asyncio.run(self.render('run:1'))
        self.assertNotIn('audio_timing', result)
        self.assertEqual(result['event']['speech_required_s'], 9.)

    def test_one_unknown_or_prepended_fallback_withdraws_whole_payload_measurement(self):
        self.assertIsNone(prepared_audio_timing([pcm(1.), 'unknown-fallback']))
        self.assertIsNone(prepared_audio_timing([]))
        self.assertIsNone(prepared_audio_timing([pcm(1.)] * 33))

    def test_non_string_clip_is_unknown_before_duration_cache_lookup(self):
        for audio in ({'audio': 'bad'}, ['bad'], bytearray(b'bad')):
            with self.subTest(kind=type(audio).__name__):
                self.assertIsNone(prepared_clip_seconds(audio))

    def test_unhashable_part_withdraws_whole_timing_without_rejecting_the_call(self):
        for part in ({'bad': 'audio'}, ['bad'], bytearray(b'bad')):
            with self.subTest(kind=type(part).__name__):
                self.assertIsNone(prepared_audio_timing([pcm(1.), part]))

    def test_malformed_manifest_payload_withdraws_stale_timing_without_raising(self):
        original = {'clips': {'bad': {'audio_base64': {}, 'audio_timing': {'duration_s': .1}},
                              'good': {'audio_base64': pcm(.8)}}}
        result = timed_spotter_manifest(original)
        self.assertNotIn('audio_timing', result['clips']['bad'])
        self.assertEqual(result['clips']['good']['audio_timing']['duration_s'], .8)
        self.assertIn('audio_timing', original['clips']['bad'])

    def test_manifest_measures_selected_variants_and_removes_stale_metadata(self):
        original = {'clips': {'clear': {'audio_base64': pcm(.8), 'variants': [
            {'audio_base64': pcm(1.2)}, {'audio_base64': pcm(.9)}]},
            'bad': {'audio_base64': 'unknown', 'audio_timing': {'duration_s': .1}}}}
        result = timed_spotter_manifest(original)
        self.assertEqual(result['clips']['clear']['audio_timing']['duration_s'], .8)
        self.assertEqual([v['audio_timing']['duration_s'] for v in result['clips']['clear']['variants']], [1.2, .9])
        self.assertNotIn('audio_timing', result['clips']['bad'])
        self.assertIn('audio_timing', original['clips']['bad'])

    def test_urgent_fixed_reports_are_not_gated_by_whole_sentence_budget(self):
        for priority in (2, 3):
            with self.subTest(priority=priority):
                self.assertIsNone(report_speech_budget({'priority': priority, 'key': 'urgent',
                    'engineer': 'strategy', 'spoken_text': '연료 기록이 적어 아직 잠정 계산입니다.',
                    'text': 'urgent'}))


if __name__ == '__main__':
    unittest.main()
