"""Completed long laps use only prepared, voice-specific fixed recordings."""
import base64
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import number_splice as ns
import radio_phrases
import test_lap_radio_audio as fixtures
from test_number_splice import PausedSpeech


MISSED = (
    ('이번 랩 11분 36초 7입니다.', '11분 36초 7입니다.'),
    ('랩타임은 11분 25초 0입니다.', '11분 25초 0입니다.'),
    ('10분 25초 9 나왔습니다.', '10분 25초 9입니다.'),
)


class LongLapRadioTests(unittest.TestCase):
    setUp = fixtures.LapRadioAudioTests.setUp
    wording = fixtures.LapRadioAudioTests.wording
    pieces = fixtures.LapRadioAudioTests.pieces
    event = fixtures.LapRadioAudioTests.event
    render = fixtures.LapRadioAudioTests.render
    pack = fixtures.LapRadioAudioTests.pack

    def test_three_missed_variants_use_compact_recording_and_preserve_exact_if_present(self):
        for original, compact in MISSED:
            with self.subTest(original=original):
                self.pieces(compact)
                result = self.render(self.event(text=original))
                self.assertIsNotNone(result['event'])
                self.assertEqual(result['event']['spoken_text'], compact)
                self.assertEqual(result['event']['speech_source'], 'prepared_numeric')
                self.assertFalse(result['event']['numeric_audio_missing'])
                self.pieces(original)
                self.assertEqual(self.render(self.event(text=original))['event']['spoken_text'], original)

    def test_no_wording_change_for_nine_minutes_or_thirteen(self):
        for seconds in (599.94, 779.96):
            self.pieces(self.wording(seconds=seconds))
            original = self.wording(seconds=seconds, seed=2)
            self.assertEqual(self.render(self.event(text=original)), {'event': None, 'missing_prepared_audio': True})

    def test_external_never_borrows_compact_or_speaks_wrong_value(self):
        original, compact = MISSED[0]
        self.pieces(compact)
        self.pack('external@1', style=False)
        self.assertEqual(self.render(self.event(text=original)), {'event': None, 'missing_custom_audio': True})
        self.pack('external@2', [(compact, MISSED[1][1])], style=False)
        self.assertEqual(self.render(self.event(text=original)), {'event': None, 'missing_custom_audio': True})
        self.pack('external@3', [(compact, compact)], style=False)
        self.assertEqual(self.render(self.event(text=original))['event']['speech_source'], 'selected_sentence')
        self.pack('external@4', [(original, MISSED[1][1])], style=False)
        self.assertEqual(self.render(self.event(text=original)), {'event': None, 'missing_custom_audio': True})
        custom = '기록은 11분 36초 7입니다.'
        self.pack('external@5', [(original, custom)], style=False)
        self.assertEqual(self.render(self.event(text=original))['event']['spoken_text'], custom)

    def write_plan(self, text):
        files = []
        for i, piece in enumerate(ns.long_lap_plan(text)[0]):
            path = self.coach.fixed_audio.pieces().path('spotter', piece.key).with_suffix('.wav')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(fixtures.pcm(.2, 1000 * (i + 1)))
            files.append(path)
        return files

    def test_minute_rollover_and_pb_in_all_short_voices(self):
        for voice in radio_phrases.SPOTTER_VOICES:
            with patch.dict(os.environ, IRACING_TTS_SPOTTER_VOICE=radio_phrases.VOICE_PREFIX + voice):
                self.pack('standard-short-spotter-' + voice.lower() + '@2.5.0', voice=voice)
                for key, seconds, expected in (
                    ('lap_time', 599.95, '10분 0초 0입니다.'),
                    ('personal_best', 659.96, '세션 베스트입니다. 11분 0초 0입니다.'),
                    ('lap_time_deferred', 729.94, '12분 9초 9입니다.'),
                    ('personal_best_deferred', 779.94, '세션 베스트입니다. 12분 59초 9입니다.'),
                ):
                    with self.subTest(voice=voice, key=key):
                        paths = self.write_plan(expected)
                        event = self.event(key, text=self.wording(key, seconds, seed=1))
                        result = self.render(event)
                        self.assertEqual(result['event']['spoken_text'], expected)
                        self.assertFalse(result['event']['numeric_audio_missing'])
                        samples, rate = ns.read_wav(base64.b64decode(result['audio_base64'].split(',')[-1]))
                        gaps = [.15, 0.] if len(paths) == 3 else [0.]
                        wanted = ns.join([ns.read_wav(p.read_bytes())[0] for p in paths], gaps)
                        self.assertEqual(ns.write_wav(wanted), base64.b64decode(result['audio_base64'].split(',')[-1]))
                        self.assertAlmostEqual(result['audio_timing']['duration_s'], len(samples) / rate)

    def test_missing_corrupt_or_other_voice_short_ending_withdraws_entire_lap(self):
        text = self.wording(seconds=605.2)
        with patch.dict(os.environ, IRACING_TTS_SPOTTER_VOICE='ko-KR-Chirp3-HD-Aoede'):
            self.write_plan(text)
        with patch.dict(os.environ, IRACING_TTS_SPOTTER_VOICE='ko-KR-Chirp3-HD-Fenrir'):
            _, tail = self.write_plan(text)
            tail.unlink()
            with patch.object(ns.Pieces, 'make', side_effect=AssertionError('No repair')):
                self.assertEqual(self.render(self.event(text=text)), {'event': None, 'missing_prepared_audio': True})
                tail.write_bytes(b'broken')
                self.assertEqual(self.render(self.event(text=text)), {'event': None, 'missing_prepared_audio': True})
                tail.write_bytes(fixtures.pcm(.2, 0))
                self.assertEqual(self.render(self.event(text=text)), {'event': None, 'missing_prepared_audio': True})

    def test_existing_short_seconds_and_prior_pb_prefix_are_preferred(self):
        for key in ('lap_time', 'personal_best'):
            compact = self.wording(key, 605.2)
            self.write_plan(compact)
            self.pieces(compact, seconds=.3)
            result = self.render(self.event(key, text=self.wording(key, 605.2, seed=1)))
            self.assertEqual(result['event']['spoken_text'], compact)
            self.assertAlmostEqual(result['audio_timing']['duration_s'], .3 if key == 'lap_time' else .75)


class LongLapPlanTests(unittest.TestCase):
    def test_strict_transcript_accepts_equivalent_spelling_only(self):
        for text in ('5초 1입니다.', '오초 일입니다', '5.1초입니다.'):
            self.assertTrue(ns._long_lap_heard(text, '5초 1입니다.'))
        for text in ('5초 2입니다.', '51초입니다.', '오오초 일입니다.', '1초 5입니다.'):
            self.assertFalse(ns._long_lap_heard(text, '5초 1입니다.'))
        self.assertTrue(ns._long_lap_heard('십일 분.', '11분'))
        self.assertFalse(ns._long_lap_heard('십이 분.', '11분'))

    def test_all_tenths_share_103_extra_keys_with_legacy_seconds_and_pb(self):
        keys = {p.key for p in ns.long_lap_pieces('full')}
        self.assertEqual(len(keys), 103)
        self.assertEqual([p.says for p in ns.long_lap_pieces('observed')], ['10분', '11분'])
        self.assertEqual([p.says for p in ns.long_lap_pieces('minutes')], ['10분', '11분', '12분'])
        used = set()
        intro = ns.plan('세션 베스트입니다. 1분 0초 0입니다.')[0][0].key
        for i in range(6000, 7800):
            minute, rest = divmod(i, 600)
            second, tenth = divmod(rest, 10)
            for prefix in ('', '세션 베스트입니다. '):
                text = prefix + radio_phrases.lap_time(i / 10) + '입니다.'
                pieces, gaps = ns.long_lap_plan(text)
                self.assertEqual(' '.join(p.says for p in pieces), text)
                self.assertEqual(gaps, [.15, 0.] if prefix else [0.])
                if prefix:
                    self.assertEqual(pieces[0].key, intro)
                self.assertEqual(pieces[-2].key, ('lap', 1, 'head', f'{minute}분'))
                if second >= 10:
                    self.assertEqual(pieces[-1].key, ns.plan(f'1분 {second}초 {tenth}입니다.')[0][-1].key)
                else:
                    self.assertIn(pieces[-1].key, keys)
                used.update(p.key for p in pieces)
        self.assertEqual(used.intersection(keys), keys)
        self.assertEqual(len(used), 103 + 500 + 1)
        for invalid in ('9분 59초 9입니다.', '13분 0초 0입니다.', '10분 60초 0입니다.', '10분 5초입니다.'):
            self.assertIsNone(ns.long_lap_plan(invalid))

    def test_offline_preparation_never_accepts_unconfirmed_or_wrong_take(self):
        for piece in (ns.long_lap_pieces('observed')[1], ns.long_lap_pieces('full')[4]):
            for heard in (None, '10분', '01초입니다.'):
                with tempfile.TemporaryDirectory() as folder:
                    speech = PausedSpeech([heard] * ns.TAKES)
                    store = ns.Pieces(speech, Path(folder))
                    with self.assertRaises(ValueError):
                        store.piece('spotter', piece)
                    self.assertFalse(list(Path(folder).iterdir()))
                    self.assertFalse(store.busy)

    def test_cli_status_no_requests_then_only_missing_pieces_once(self):
        with patch.object(sys, 'path', list(sys.path)):
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            from scripts import prepare_radio_audio as cli
        pieces = ns.long_lap_pieces('full')
        speech = PausedSpeech([p.says for p in pieces])
        speech.status = lambda: {'recognition_installed': True}
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, GCP_PROJECT_ID='isolated',
                IRACING_RADIO_AUDIO_DIR=folder, IRACING_TTS_SPOTTER_VOICE='ko-KR-Chirp3-HD-Fenrir'), \
                patch('app_settings.apply_environment'), patch('voice_coach.GoogleSpeech', return_value=speech) as service, \
                redirect_stdout(io.StringIO()):
            argv = ['prepare_radio_audio.py', '--long-lap', 'full']
            with patch.object(sys, 'argv', argv + ['--status']):
                self.assertEqual(cli.main(), 0)
            service.assert_not_called()
            self.assertFalse(list(Path(folder).iterdir()))
            with patch.object(sys, 'argv', argv):
                self.assertEqual(cli.main(), 0)
                self.assertEqual(cli.main(), 0)
            self.assertEqual(len(speech.calls), 103)
            self.assertEqual(speech.asked, 103)
            self.assertEqual(len(list((Path(folder) / 'pieces').glob('*.ogg'))), 103)
            service.assert_called_once()

    def test_cli_reports_failed_keys_keeps_successes_and_resumes_only_missing(self):
        with patch.object(sys, 'path', list(sys.path)):
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            from scripts import prepare_radio_audio as cli
        speech = PausedSpeech([None, '11분'] + ['10분'] * ns.TAKES)
        speech.status = lambda: {'recognition_installed': True}
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, GCP_PROJECT_ID='isolated',
                IRACING_TTS_SPOTTER_VOICE='ko-KR-Chirp3-HD-Fenrir'), patch('app_settings.apply_environment'), \
                patch('voice_coach.GoogleSpeech', return_value=speech), redirect_stdout(output):
            root = Path(folder)
            paths = [ns.Pieces(None, root / 'pieces').path('spotter', p.key) for p in ns.long_lap_pieces('minutes')]
            self.assertEqual(cli.prepare_long_lap(root, 'minutes', False), 1)
            self.assertEqual([p.is_file() for p in paths], [False, True, False])
            self.assertIn(f'실패 · 10분 · {paths[0].name}', output.getvalue())
            self.assertIn(f'실패 · 12분 · {paths[2].name}', output.getvalue())
            self.assertNotIn('실패 · 11분', output.getvalue())
            speech.misheard = ['십분', '십이분']
            speech.calls.clear()
            self.assertEqual(cli.prepare_long_lap(root, 'minutes', False), 0)
            self.assertEqual(len(speech.calls), 2)
            self.assertTrue(all(p.is_file() for p in paths))

    def test_recognition_service_failure_stops_paid_work(self):
        with tempfile.TemporaryDirectory() as folder:
            speech = PausedSpeech()
            store = ns.Pieces(speech, Path(folder))
            with patch.object(speech, 'recognize', side_effect=ConnectionError), self.assertRaises(ConnectionError):
                store.piece('spotter', ns.long_lap_pieces('observed')[0])
            self.assertEqual(len(speech.calls), 1)
            self.assertFalse(list(Path(folder).iterdir()))
