"""Synthetic pit-wall decisions for the two games. No audio or simulator required."""
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from race_engineer import RaceEngineer, measured_answer
from voice_coach import VoiceCoach, register_voice_routes
from voice_notes import VoiceNoteStore


class FuelFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.wall = RaceEngineer()

    def poll(self, lap, use=2.9, target=2.9, *, mode='finish', reserve=.5, held=False,
             game='iracing', stops=0, shortfall=0., deliver=False):
        at = 34 + lap * 100
        snapshot = dict(session_time=at, lap_number=lap + 1, speech_hold_s=-1)
        view = dict(active=True, game=game, fuel_laps=10., remaining_laps=10.,
                    fuel_to_add_l=0., fuel_finish_shortfall_l=shortfall, own_stops=stops,
                    fuel_save_mode=mode, reserve_laps=reserve)
        rows = [dict(lap=i, at=at - (lap - i) * 100, use_l=use, target_l=target,
                     mode=mode, reserve_laps=reserve)
                for i in range(lap - 2 if held else lap, lap + 1)]
        candidates = self.wall.candidates(view, snapshot, dict(fuel_feedback=rows))
        report = self.wall.select(candidates, snapshot, 'all', cached_audio=True)
        if report:
            self.assertEqual(report['key'], 'fuel_feedback')
            if deliver:
                self.wall.delivered(report, at, audio_completed=True)
        return report

    def test_hockenheim_rounded_repeats_then_first_three_lap_success(self):
        for game in ('iracing', 'lmu'):
            with self.subTest(game=game):
                self.wall.reset()
                first = self.poll(8, 2.913, 2.902, game=game, deliver=True)
                self.assertEqual(first['token'], '8:finish')
                self.assertEqual(first['spoken_text'].count('2.9리터'), 2)
                self.assertIsNone(self.poll(10, 2.895, 2.906, game=game))
                self.assertIsNone(self.poll(11, 2.912, 2.891, game=game))
                success = self.poll(12, game=game, held=True, deliver=True)
                self.assertEqual(success['speech_key'].split('#')[0], 'fuel_save_held')
                self.assertIsNone(self.poll(13, 2.8, game=game, held=True))
                self.assertIsNotNone(self.poll(14, game=game))

    def test_millilitre_boundary_matches_display_and_three_lap_call(self):
        for game in ('iracing', 'lmu'):
            self.assertEqual(self.poll(3, 2.93, held=True, game=game)['fuel_comparison']['advice'][3], 'held')
            for amount, result, word in ((2.93, 'near', '비슷하게'), (2.931, 'over', '더')):
                r = self.poll(4, amount, held=amount > 2.93, game=game)
                self.assertEqual(r['fuel_comparison']['advice'][3], result)
                self.assertIn(word, r['text'])

    def test_only_delivery_moves_the_baseline(self):
        self.assertIsNotNone(self.poll(8))
        self.assertIsNotNone(self.poll(9, deliver=True))
        self.assertIsNotNone(self.poll(10, 3.0))
        self.assertIsNone(self.poll(11))
        self.assertIsNotNone(self.poll(12, 3.0, deliver=True))
        self.assertIsNone(self.poll(13, 3.0))
        self.assertIsNotNone(self.poll(14))

    def test_note_only_does_not_set_or_replace_the_last_heard_comparison(self):
        self.wall.delivered(self.poll(8), 834)
        self.assertIsNotNone(self.poll(9, deliver=True))
        self.wall.delivered(self.poll(10, 3.0), 1034, audio_completed=False)
        self.assertIsNone(self.poll(11))
        self.assertIsNotNone(self.poll(12, 3.0))

    def test_new_goal_or_stint_and_session_reset(self):
        changes = dict(target=2.8, mode='reserve', reserve=1.)
        for lap, goal in enumerate(({}, dict(target=2.8), dict(target=2.8, mode='reserve'), changes), 8):
            self.assertIsNotNone(self.poll(lap, deliver=True, **goal))
        self.assertIsNone(self.poll(12, stops=None, **changes))
        self.assertIsNotNone(self.poll(13, stops=1, deliver=True, **changes))
        self.wall.fuel_plan_stop += 1
        self.assertIsNotNone(self.poll(14, stops=1, deliver=True, **changes))
        self.wall.reset()
        self.assertIsNotNone(self.poll(1, stops=1, **changes))

    def test_new_miss_and_worsening_despite_identical_spoken_numbers(self):
        self.poll(8, deliver=True)
        self.assertIsNone(self.poll(9, 2.93))
        self.assertIsNotNone(self.poll(10, 2.931))
        self.assertIsNotNone(self.poll(10, 2.94, deliver=True))
        self.assertIsNone(self.poll(11, 2.94))
        self.assertIsNotNone(self.poll(12, 2.94, shortfall=.5, deliver=True))
        self.assertIsNone(self.poll(13, 2.94, shortfall=.5))
        self.assertIsNotNone(self.poll(14, 2.94, shortfall=.8))
        self.assertIsNotNone(self.poll(15, 2.90, deliver=True))
        self.assertIsNotNone(self.poll(16, 2.86))

    def test_spoken_number_changes_without_a_change_of_assessment(self):
        self.poll(8, 2.84, deliver=True)
        self.assertIsNotNone(self.poll(9, 2.74, deliver=True))
        self.assertIsNotNone(self.poll(10, 2.74, 3.0))

    def test_lap_excess_grows_with_both_numbers_still_rounding_to_2_9(self):
        self.poll(8, 2.94, deliver=True)
        self.assertIsNotNone(self.poll(9, 2.94, 2.86, deliver=True))
        self.assertIsNone(self.poll(10, 2.94, 2.86))

    def test_routine_suppression_leaves_explicit_answers_and_critical_calls_available(self):
        self.poll(8, deliver=True)
        self.assertIsNone(self.poll(9))
        view = dict(active=True, fuel_save_mode='finish', fuel_laps=.7, remaining_laps=3.,
                    fuel_to_add_l=6., fuel_finish_shortfall_l=6.,
                    fuel_last_lap=dict(use_l=2.91, target_l=2.9, mode='finish'))
        self.assertIn('2.91리터', measured_answer('strategy', '절약 목표', view))
        snapshot = dict(session_time=935, lap_number=10, distance_pct=.8)
        row = dict(view['fuel_last_lap'], at=934, lap=9)
        reports = self.wall.candidates(view, snapshot, dict(fuel_feedback=[row]))
        self.assertEqual(self.wall.select(reports, snapshot, 'all')['key'], 'fuel_critical')


class FuelDeliveryTests(unittest.TestCase):
    path = '/api/live-coach/reports'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        env = patch.dict(os.environ, IRACING_RADIO_AUDIO_DIR=str(root/'radio'),
                         IRACING_SPOTTER_AUDIO_DIR=str(root/'spotter'))
        env.start()
        self.addCleanup(env.stop)
        self.live = Mock(lock=threading.RLock())
        self.coach = VoiceCoach(self.live, VoiceNoteStore(root/'notes.sqlite3'), speech=Mock())
        self.addCleanup(self.coach.audio_preparation.close)
        self.coach.fixed_audio.rendition = Mock()
        app = FastAPI()
        register_voice_routes(app, self.coach, None, None, None, None)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def start(self, game):
        self.wall = self.live.pit_wall = RaceEngineer()
        self.wall.run_id = game
        self.wall.race = dict(game=game)
        self.live.race_view.return_value = dict(active=True, game=game, fuel_save_mode='finish',
            fuel_laps=10., remaining_laps=10., fuel_to_add_l=0., own_stops=0)

    def report(self, lap, *, speak=True, fail=False, delay=0):
        at = lap * 100
        game = self.wall.run_id
        snapshot = dict(game=game, run_id=game, session_time=at+delay, lap_number=lap+1, speech_hold_s=-1)
        self.live.context.return_value = dict(connected=True, game=game, snapshot=snapshot,
            fuel_feedback=[dict(lap=lap, at=at, use_l=2.9, target_l=2.9, mode='finish')])
        self.coach.fixed_audio.rendition.side_effect = OSError('missing clip') if fail else (
            lambda role, text, **kw: dict(audio_base64='SUQz', spoken_text=text))
        response = self.client.post(self.path, json=dict(level='all', speak=speak, basic_spotter=False))
        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()['report']
        if report:
            self.assertEqual(report['note']['context']['report_key'], 'fuel_feedback')
        return report

    def ack(self, report, completed):
        url = self.path + '/' + report['note']['id'] + '/ack'
        response = self.client.post(url, json=dict(audio_completed=completed))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_text_delivery_keeps_cooldown_but_allows_next_lap_audio(self):
        for game in ('iracing', 'lmu'):
            for speak, completed in ((True, False), (False, False), (True, True)):
                with self.subTest(game=game, speak=speak, completed=completed):
                    self.start(game)
                    first = self.report(8, speak=speak, fail=speak)
                    self.assertFalse(first['audio_base64'])
                    self.assertEqual(bool(first['warning']), speak)
                    ack = self.ack(first, completed)
                    self.assertTrue(ack['accepted'])
                    self.assertEqual(ack['note']['context']['report_delivery'], 'DELIVERED')
                    self.assertEqual(self.wall.last_report, 800)
                    self.assertIsNone(self.report(8, delay=25))
                    second = self.report(9)
                    self.assertIsNotNone(second)
                    self.assertTrue(second['audio_base64'])

    def test_interruption_retries_until_completed_and_then_suppresses_repeat(self):
        for game in ('iracing', 'lmu'):
            with self.subTest(game=game):
                self.start(game)
                first = self.report(8)
                self.assertTrue(first['audio_base64'])
                # Failed or interrupted playback sends no ACK. A rejected ACK is also inert.
                self.assertEqual(self.report(8)['note']['id'], first['note']['id'])
                with patch.object(self.coach.store, 'deliver_auto_report', return_value=None):
                    self.assertFalse(self.ack(first, True)['accepted'])
                self.assertFalse(self.wall.reported)
                again = self.report(8)
                self.assertEqual(again['note']['id'], first['note']['id'])
                self.assertTrue(self.ack(again, True)['accepted'])
                self.assertIsNone(self.report(9))

    def test_decision_fallback_requires_completion_even_with_audio(self):
        for completed in (False, True):
            with self.subTest(completed=completed):
                self.start('iracing')
                first = self.report(8)
                self.assertTrue(first['audio_base64'])
                del self.coach.pending_report['audible']
                self.assertTrue(self.ack(first, completed)['accepted'])
                self.assertEqual(self.report(9) is None, completed)
