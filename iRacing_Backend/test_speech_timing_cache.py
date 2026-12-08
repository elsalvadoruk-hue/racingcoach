"""Duration metadata must reuse audio without retaining selected audio buffers."""
import base64
from concurrent.futures import ThreadPoolExecutor
import gc
import hashlib
import io
import unittest
from unittest.mock import patch
import wave
import weakref

import speech_timing


def pcm(frames):
    audio = io.BytesIO()
    with wave.open(audio, 'wb') as stream:
        stream.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
        stream.writeframes(b'\0\0' * frames)
    return base64.b64encode(audio.getvalue()).decode('ascii')


class TimingCacheTests(unittest.TestCase):
    def test_selected_audio_object_is_released_after_measuring(self):
        class SelectedAudio(str):
            pass
        selected = SelectedAudio(pcm(6789))
        reference = weakref.ref(selected)
        result = speech_timing.prepared_audio_timing(selected)
        self.assertAlmostEqual(result['duration_s'], 6789 / 24000, places=6)
        del selected
        gc.collect()
        self.assertTrue(reference() is None, 'Timing cache must retain only small metadata')

    def test_whole_manifest_larger_than_sixteen_reuses_decoded_metadata(self):
        manifest = {'clips': {str(index): {'audio_base64': pcm(9000 + index)}
                              for index in range(40)}}
        with patch('speech_timing.base64.b64decode', wraps=base64.b64decode) as decode:
            first = speech_timing.timed_spotter_manifest(manifest)
            first_reads = decode.call_count
            second = speech_timing.timed_spotter_manifest(manifest)
            self.assertEqual(first_reads, 40)
            self.assertEqual(decode.call_count, first_reads)
        self.assertEqual(first, second)

    def test_data_uri_and_plain_payload_share_metadata_but_changed_bytes_do_not(self):
        first = pcm(7912)
        changed = pcm(7913)
        with patch('speech_timing.base64.b64decode', wraps=base64.b64decode) as decode:
            original = speech_timing.prepared_audio_timing(first)
            wrapped = speech_timing.prepared_audio_timing('data:audio/wav;base64,' + first)
            self.assertEqual(decode.call_count, 1)
            replacement = speech_timing.prepared_audio_timing(changed)
            self.assertEqual(decode.call_count, 2)
        self.assertEqual(original, wrapped)
        self.assertEqual(original['part_sha256'], [hashlib.sha256(base64.b64decode(first)).hexdigest()])
        self.assertNotEqual(original['part_sha256'], replacement['part_sha256'])
        self.assertNotEqual(original['duration_s'], replacement['duration_s'])

    def test_malformed_data_uri_unicode_and_oversized_payload_are_unknown(self):
        for encoded in ('data:audio/wav;base64', '인코딩 아님',
                        'A' * (speech_timing.MAX_ENCODED_BYTES + 1)):
            with self.subTest(prefix=encoded[:40]):
                self.assertIsNone(speech_timing.prepared_audio_timing(encoded))

    def test_cache_evicts_oldest_without_losing_recent_metadata(self):
        limit = getattr(speech_timing, 'MAX_TIMING_CACHE_ENTRIES', 512)
        clips = [pcm(11000 + index) for index in range(limit + 1)]
        for encoded in clips:
            speech_timing.prepared_clip_seconds(encoded)
        with patch('speech_timing.base64.b64decode', wraps=base64.b64decode) as decode:
            self.assertIsNotNone(speech_timing.prepared_clip_seconds(clips[-1]))
            self.assertEqual(decode.call_count, 0)
            self.assertIsNotNone(speech_timing.prepared_clip_seconds(clips[0]))
            self.assertEqual(decode.call_count, 1)

    def test_concurrent_cache_hits_and_misses_keep_exact_part_identity(self):
        clips = [pcm(14500 + index) for index in range(24)]
        with ThreadPoolExecutor(max_workers=8) as workers:
            results = list(workers.map(speech_timing.prepared_audio_timing, clips * 4))
        for index, result in enumerate(results):
            encoded = clips[index % len(clips)]
            self.assertEqual(result['part_sha256'], [hashlib.sha256(base64.b64decode(encoded)).hexdigest()])
            self.assertEqual(result['part_seconds'], [round((14500 + index % len(clips)) / 24000, 6)])


if __name__ == '__main__':
    unittest.main()
