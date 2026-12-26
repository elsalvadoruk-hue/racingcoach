"""End-of-race cues and existing short recordings, with no SDK or synthesis."""
import unittest
from types import SimpleNamespace

from live_telemetry import LiveTelemetry
from race_call_audio import selected_race_event
from race_engineer import RaceEngineer
from race_radio import RaceRadio, STATIC_CALLS
import radio_phrases
from test_last_lap_call import calls, race_and_sample


class LeaderWhiteTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.
        self.live = LiveTelemetry(clock=lambda: self.now)
        self.addCleanup(self.live.driving_learning.close)
        wall, sample = race_and_sample(own_lap=20, own_pct=.931, leader_lap=20, leader_pct=.91)
        self.race = dict(wall.race, player_idx=0, flags=0, total_laps=None)
        self.sample = dict(sample, position=1, class_position=1, session_flags=0, on_track=True,
                           track_surface=3, is_replay=False, speed_mps=55., car_left_right=1,
                           steering_rad=0., throttle=1., brake=0., session_num=0)
        self.view = dict(active=True, game='iracing', finish_crossing_lap=22, fuel_laps=None,
                         finish_may_extend=True, fuel_to_add_l=None)
        self.identity = dict(game='iracing', track_id='1', car_id='2')

    def tick(self, *, score=False, dt=.05, **patch):
        self.now += dt
        self.sample.update(patch, session_time=self.now - 100)
        self.race.update(flags=self.sample['session_flags'], state=self.sample['session_state'])
        self.live.ingest(self.identity, self.sample, self.race if score else None)
        return self.live.report_context()['snapshot']

    def report(self, **view):
        s = self.live.report_context()['snapshot']
        return calls(self.live.pit_wall, s, {**self.view, **view}).get('last_lap')

    def test_white_edge_between_scoring_updates_waits_for_crossing_and_lap_call(self):
        self.tick(score=True)
        self.tick(session_flags=2, distance_pct=.933)
        self.assertIsNone(self.report())
        self.assertIsNone(self.report(finish_crossing_lap=None))
        self.assertIsNone(self.report(finish_crossing_lap=21))
        white = next(e for e in self.live.radio.pending if e['key'] == 'white')
        self.assertEqual(white['text'], '화이트 플래그 나왔습니다.')
        self.assertEqual(STATIC_CALLS['white'][white['variant']], white['text'])
        self.tick(distance_pct=.998)
        self.tick(distance_pct=.001, lap_number=22)
        self.assertIsNone(self.report())
        self.tick(distance_pct=.002, lap_completed=21)
        self.assertIsNone(self.report())
        for _ in range(19):
            self.tick(dt=.1)
        self.assertIsNone(self.report())
        self.tick(dt=.11, score=True, distance_pct=.025)
        self.assertEqual(self.report()['priority'], 2)
        self.assertIsNotNone(self.report(finish_crossing_lap=23))
        self.tick(session_flags=3)
        self.assertIsNone(self.report())

    def test_late_leader_needs_clear_track_and_current_gap_on_release(self):
        self.tick(score=True)
        self.tick(session_flags=2, distance_pct=.932)
        self.tick(lap_completed=21, lap_number=22, distance_pct=.001)
        for _ in range(22):
            self.tick(dt=.1, car_left_right=2)
        self.assertIsNone(self.report())
        self.tick(car_left_right=1, score=True)
        car = dict(idx=1, gap_estimate_s=.7, pace_advantage_s=None, on_pit_road=False,
                   rival_position_fresh=True, track_surface=3)
        self.assertIn('뒤차', self.report(behind=car)['spoken_text'])
        self.assertNotIn('뒤차', self.report(behind=dict(car, gap_estimate_s=3.))['spoken_text'])
        self.assertNotIn('뒤차', self.report(behind=dict(car, rival_position_fresh=False))['spoken_text'])
        self.assertNotIn('뒤차', self.report(behind=dict(car, on_pit_road=True))['spoken_text'])
        self.tick(dt=12.)
        self.assertIsNotNone(self.report())

    def test_no_invented_edge_at_reconnect_or_new_run(self):
        self.tick(score=True, session_flags=2)
        self.assertIsNotNone(self.report(finish_crossing_lap=21))
        self.tick(session_flags=0)
        self.tick(session_flags=2)
        self.assertIsNone(self.report())
        self.identity['track_id'] = '2'
        self.tick(score=True)
        self.assertIsNotNone(self.report(finish_crossing_lap=21))

    def test_counted_final_and_white_at_start_of_lap_are_not_delayed(self):
        self.race['total_laps'] = 21
        self.tick(score=True)
        self.tick(session_flags=2)
        self.assertIsNotNone(self.report(finish_crossing_lap=21))
        self.race['total_laps'] = None
        self.tick(score=True, session_flags=0)
        self.tick(session_flags=2, distance_pct=.01, lap_completed=21, lap_number=22)
        self.assertIsNotNone(self.report())

    def test_lost_lead_or_missing_lap_does_not_release_early(self):
        self.race['total_laps'] = 0  # No usable lap limit.
        self.tick(score=True)
        self.tick(session_flags=2)
        self.tick(lap_completed=None)
        self.assertIsNone(self.report())
        self.tick(position=2, lap_completed=20)
        self.assertIsNone(self.report(finish_crossing_lap=21, finish_may_extend=False))
        self.tick(position=1, distance_pct=.99)
        self.assertIsNone(self.report())

    def test_lead_changes_between_white_and_line(self):
        self.tick(score=True, position=2)
        self.tick(session_flags=2, distance_pct=.93)
        self.assertIsNone(self.report())
        self.tick(position=1, distance_pct=.95)
        self.assertIsNone(self.report())
        self.tick(lap_completed=21, lap_number=22, distance_pct=.001)
        self.assertIsNone(self.report())
        self.tick(dt=2.01, score=True, distance_pct=.02)
        self.assertIsNotNone(self.report())

    def test_first_sample_after_gap_keeps_an_observed_white_but_does_not_invent_one(self):
        self.tick(score=True, position=2)
        self.tick(session_flags=2, distance_pct=.93)
        self.tick(score=True, dt=.6, position=1, distance_pct=.95)
        self.assertIsNone(self.report())
        self.tick(session_flags=0)
        self.tick(score=True, dt=.6, session_flags=2, distance_pct=.97)
        self.assertIsNotNone(self.report(finish_crossing_lap=21))

    def test_nonleader_crossing_before_a_change_of_position_is_not_delayed(self):
        self.tick(score=True, position=2)
        self.tick(session_flags=2, distance_pct=.93)
        self.assertIsNotNone(self.report(finish_crossing_lap=21, finish_may_extend=False))
        self.tick(position=1, lap_completed=21, lap_number=22, distance_pct=.001)
        self.assertIsNotNone(self.report())

    def test_unrelated_white_at_mid_lap_and_lmu_stay_native(self):
        self.tick(score=True, distance_pct=.42)
        self.tick(session_flags=2)
        self.assertIsNotNone(self.report())
        wall, sample = race_and_sample()
        self.assertIn('last_lap', calls(wall, sample, dict(self.view, game='lmu')))


class ShortAnnouncementTests(unittest.TestCase):
    def test_private_white_only_pack_keeps_its_lmu_choices_and_adds_a_safe_iracing_take(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock, patch
        from custom_voice_packs import CustomVoicePacks
        from spotter import SpotterAudio
        from test_lap_radio_audio import LapRadioAudioTests
        from voice_coach import compact_spotter_audio
        from speech_timing import timed_spotter_manifest

        with TemporaryDirectory() as tmp:
            packs = CustomVoicePacks(Path(tmp) / 'packs', Path(tmp) / 'short')
            fixture = SimpleNamespace(coach=SimpleNamespace(custom_packs=packs))
            speech = Mock()
            default = SpotterAudio(speech, lambda: 'ko-KR-Chirp3-HD-Fenrir')
            default.directory = Path(tmp)
            neutral, final = STATIC_CALLS['white'][2:4]
            default.path(neutral).write_bytes(b'ID3' + b'_cache_' * 60)
            LapRadioAudioTests.pack(fixture, key='external@1', bindings=[(final, final), ('repair', 'repair')], style=False)
            with patch('spotter.VARIANTS', {'white': STATIC_CALLS['white'], 'repair': ('pit', 'repair')}):
                def clip():
                    manifest = timed_spotter_manifest(packs.spotter(default))
                    return compact_spotter_audio(manifest)['clips']['white']

                white = clip()
                self.assertEqual([take['text'] for take in white['variants']], [final])
                self.assertEqual(white['flag_only']['text'], neutral)
                self.assertEqual(white['flag_only']['source'], 'prepared_default')
                default.path(neutral).unlink()
                self.assertIsNone(clip()['flag_only'])
                LapRadioAudioTests.pack(fixture, key='external@2',
                                        bindings=[(neutral, neutral), (final, final), ('repair', 'repair')], style=False)
                self.assertNotIn('flag_only', clip())
                check = STATIC_CALLS['white'][1]
                LapRadioAudioTests.pack(fixture, key='external@3',
                                        bindings=[(final, final), (check, check), ('repair', 'repair')], style=False)
                self.assertEqual(clip()['flag_only']['text'], check)
            speech.synthesize.assert_not_called()

    def test_selected_pack_with_only_the_longer_take_precedes_default(self):
        for key, name, seed, values in [('ve_need_stop', 've_need_stop', 1, {}),
                                        ('time_300', 'time_left', 0, {'min': 5})]:
            with self.subTest(key=key):
                short = radio_phrases.build(name, seed, **values)
                other = radio_phrases.build(name, 1 - seed, **values)['text']
                event = dict(short, key=key, speech_text=short['text'], spoken_text=short['text'],
                             speech_required_s=2., expires_at=12)
                available = {other}
                pack = SimpleNamespace(has_selection=lambda role: role == short['engineer'],
                                       has=lambda role, text: text in available)
                chosen = selected_race_event(event, pack)
                self.assertEqual(chosen['spoken_text'], other)
                self.assertEqual(chosen['expires_at'], 12)
                self.assertGreaterEqual(chosen['speech_required_s'], 2.)
                self.assertEqual(event['speech_text'], short['text'])
                available.add(short['text'])
                self.assertIs(selected_race_event(event, pack), event)
                available.remove(short['text'])
                reminder = dict(event, speech_text='남은 경기 시간은 화면 확인.')
                self.assertIs(selected_race_event(reminder, pack), reminder)
                available.clear()
                self.assertIs(selected_race_event(event, pack), event)

    def test_all_four_thresholds_use_the_short_reading_and_keep_expiry(self):
        radio = RaceRadio()
        meta = dict(game='iracing', session_type='Race')
        sample = dict(session_state=4, session_flags=0, on_track=True, is_replay=False,
                      on_pit_road=False, speed_mps=50., brake=0., steering_rad=0.)
        now = 10.
        for limit in (600, 300, 120, 60):
            for left in (limit + 1, limit - .1):
                now += .1
                radio.ingest(dict(sample, session_time=now, session_time_remaining_s=left), 'a', now, meta)
            event = next(e for e in radio.pending if e['key'] == f'time_{limit}')
            self.assertEqual(event['speech_text'], f'{limit // 60}분 남았습니다.')
            self.assertEqual(event['spoken_text'], event['speech_text'])
            self.assertIsNone(radio.get(event['id'], now + 19))

    def test_energy_reuses_existing_short_clip_and_keeps_the_stint(self):
        wall = RaceEngineer()
        view = dict(active=True, game='lmu', fuel_laps=None, fuel_to_add_l=None,
                    energy_pct=20., energy_laps=3.5, energy_pct_per_lap=5.7,
                    energy_finish_shortfall_pct=8., energy_target_pct_per_lap=3.,
                    remaining_laps=5, energy_stint=9)
        sample = dict(session_time=100., on_pit_road=False)
        for count in (0, 1, 2):
            wall.spoken['ve_need_stop'] = count
            event = calls(wall, sample, view)['ve_need_stop']
            self.assertEqual(event['spoken_text'], radio_phrases.build('ve_need_stop', 1)['text'])
            self.assertEqual((event['priority'], event['token'], event['engineer']), (2, '9', 'strategy'))
        self.assertNotIn('ve_need_stop', calls(wall, sample, dict(view, game='iracing')))
        self.assertNotIn('ve_need_stop', calls(wall, sample, dict(view, energy_target_pct_per_lap=5.5)))
