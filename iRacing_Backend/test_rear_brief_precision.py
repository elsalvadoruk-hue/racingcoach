"""Automatic rear straight briefs, with synthetic telemetry and prepared audio only."""
import asyncio
import base64
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import time
import unittest
from unittest.mock import Mock

import builtin_radio
from custom_voice_packs import CustomVoicePacks
from local_question_answers import wordings as answer
from radio_buttons import wordings as button
from test_straight_brief import sample
import test_voice_p9_p6 as fixtures


CLOSING = '뒤차 1.8초. 가까워지고 있습니다.'
GAP = '뒤차와 1.8초 차.'


class RearBriefTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.PreparedAudioIntegrationTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.live, self.coach = self.f.live, self.f.coach
        self.radio = self.live.radio
        self.car = dict(idx=7, class_id=1, class_position=3, on_pit_road=False, track_surface=3,
                        rival_position_fresh=True, gap_reportable=True, gap_estimate_s=1.8,
                        gap_evidence_valid=True, gap_trend='closing', gap_change_s_per_lap=-1.2,
                        gap_at_line_s=1.2, gap_observations=3)
        self.view = dict(active=True, behind=self.car, remaining_laps=5)
        self.live.pit_wall.view = lambda *_a, **_kw: self.view
        self.live.rival_sectors.compare = lambda *_: []
        self.f.audio = {CLOSING: fixtures.pcm(3.048), GAP: fixtures.pcm(1.2)}

    def pulse(self, window=8.):
        s = sample(self.f.now, workload_in_s=window, corner_in_s=window, session_time_remaining_s=None)
        self.radio.latest, self.radio.last_sample = s, self.f.now
        self.live._brief_straight(s, self.f.now)
        for _ in range(500):
            if not self.coach._brief_reader_running:
                break
            time.sleep(.002)
        self.assertFalse(self.coach._brief_reader_running)
        self.assertNotIn('failed', self.live._briefed)
        return next((e for e in self.radio.pending if e['key'] == 'straight_brief'), None)

    def prepared(self, window=8.):
        self.assertIsNone(self.pulse(window))
        event = self.pulse(window)
        self.assertIsNotNone(event)
        return event

    def test_current_gap_in_one_clip_even_after_multiple_wordings(self):
        self.radio.spoken_counts['gap_behind_closing'] = 3  # the fourth variant adds driving advice
        event = self.prepared()
        self.assertEqual(event['speech_text'], CLOSING)
        self.assertTrue(event['prepared_only'])
        self.assertAlmostEqual(event['speech_required_s'], 3.548)
        self.assertEqual(event['expires_at'], self.f.now + 4.)
        rendered = asyncio.run(self.f.render(event['id']))
        self.assertEqual(rendered['audio_timing']['part_seconds'], [3.048])
        self.assertEqual(rendered['event']['spoken_text'], CLOSING)
        self.assertFalse(self.radio.valid(event, self.f.now + .5))
        self.f.now += 4.
        self.pulse()
        self.assertIsNone(self.radio.get(event['id'], self.f.now))

    def test_prediction_beyond_finish_is_omitted_too(self):
        self.car.update(gap_estimate_s=2.9, gap_at_line_s=3., gap_change_s_per_lap=-.6)
        self.view['remaining_laps'] = 2
        expected = '뒤차 2.9초. 가까워지고 있습니다.'
        self.f.audio = {expected: fixtures.pcm(2.)}
        self.assertEqual(self.prepared()['speech_text'], expected)

    def test_gap_only_when_full_clip_does_not_fit(self):
        event = self.prepared(3.54)
        self.assertEqual(event['speech_text'], GAP)
        self.assertAlmostEqual(event['speech_required_s'], 1.7)
        self.radio.latest['corner_in_s'] = 1.69
        self.assertFalse(self.radio.valid(event, self.f.now))

    def test_changed_target_while_preparing_uses_only_the_new_gap(self):
        self.assertIsNone(self.pulse())
        self.car.update(idx=9, gap_estimate_s=2.1, gap_observations=1, gap_evidence_valid=False)
        self.f.audio['뒤차와 2.1초 차.'] = fixtures.pcm(1.)
        self.assertIsNone(self.pulse())
        self.assertEqual(self.pulse()['speech_text'], '뒤차와 2.1초 차.')

    def test_changed_target_with_identical_gap_withdraws_queued_clip(self):
        event = self.prepared()
        self.car['idx'] = 9
        self.pulse()
        self.assertIsNone(self.radio.get(event['id'], self.f.now))
        self.assertIsNone(asyncio.run(self.f.render(event['id']))['event'])

    def test_same_position_replacement_cannot_inherit_three_observed_laps(self):
        evidence = fixtures.RivalEvidenceTests()
        evidence.setUp()
        for lap, gap in enumerate((4.2, 3., 1.8), 1):
            evidence.anchor(lap, gap)
        self.live.pit_wall = evidence.wall
        self.f.now = evidence.snapshot['session_time']
        event = self.prepared()
        self.assertEqual(event['speech_text'], CLOSING)
        self.pulse()
        self.assertIsNotNone(self.radio.get(event['id'], self.f.now))
        race = deepcopy(evidence.wall.race)
        race['cars'][2]['idx'] = 9
        self.f.now += 1.
        evidence.wall.ingest(race, 'run', self.f.now)
        self.pulse()
        self.assertIsNone(self.radio.get(event['id'], self.f.now))
        options, view = self.live._brief_options(self.radio.latest, 8.)
        self.assertEqual(view['behind']['gap_observations'], 0)
        names = [name for name, _, _ in options]
        self.assertIn('gap_behind', names)
        self.assertNotIn('defend', names)

    def test_changed_current_gap_withdraws_obsolete_number(self):
        event = self.prepared()
        self.car['gap_estimate_s'] = 1.5
        self.pulse()
        self.assertIsNone(self.radio.get(event['id'], self.f.now))

    def test_lost_trend_withdraws_direction_but_not_a_plain_gap(self):
        event = self.prepared()
        self.car.update(gap_trend='steady', gap_evidence_valid=False)
        self.pulse()
        self.assertIsNone(self.radio.get(event['id'], self.f.now))
        self.f.now += 4.1
        plain = self.pulse()
        self.assertEqual(plain['speech_text'], GAP)
        self.car.update(gap_trend='opening')
        self.pulse()
        self.assertIsNotNone(self.radio.get(plain['id'], self.f.now))
        self.car.update(rival_position_fresh=False)
        self.pulse()
        self.assertIsNone(self.radio.get(plain['id'], self.f.now))

    def test_direct_question_and_button_keep_measured_forecast_and_rate(self):
        context = {'pit_wall': self.view}
        self.assertEqual(answer('defend_time', context), [('race', '1랩 뒤에 닿습니다.')])
        self.assertEqual(button('closing_behind', context), [('race', '뒤차가 랩당 1.2초씩 좁히고 있습니다.')])

    def select_pack(self, key, text):
        root = Path(self.f.folder.name)
        packs = CustomVoicePacks(root / 'external', root / 'short')
        self.coach.custom_packs = self.coach.fixed_audio.custom_packs = packs
        folder = packs._folder(key)
        (folder / 'clips').mkdir(parents=True)
        data = base64.b64decode(fixtures.pcm(.8))
        digest = hashlib.sha256(data).hexdigest()
        clip = 'clips/' + digest + '.wav'
        (folder / clip).write_bytes(data)
        pack, version = key.split('@')
        manifest = dict(format='racingcoach-custom-voice-pack', schemaVersion=3, packId=pack,
                        version=version, name='Rear fixture', targets=['race'],
                        entries=[dict(id='rear', role='race', sourceText=text, text=text, spoken=text,
                                      audio=clip, sha256=digest, duration=.8)])
        if packs.is_builtin(key):
            manifest['radioStyle'] = dict(length='short', voice='Charon')
        (folder / 'manifest.json').write_text(json.dumps(manifest), encoding='utf8')
        packs.configure({'race': key})
        self.coach.fixed_audio.read_prepared = Mock(side_effect=AssertionError('Public audio fallback'))

    def test_short_pack_measures_selected_clip_and_rechecks_generation(self):
        self.select_pack(next(k for k, v in builtin_radio.PACKS.items() if v[0] == 'race'), CLOSING)
        event = self.prepared(1.31)
        self.assertEqual(event['speech_text'], CLOSING)
        self.assertAlmostEqual(event['speech_required_s'], 1.3)
        self.assertEqual(asyncio.run(self.f.render(event['id']))['audio_timing']['part_seconds'], [.8])
        self.coach.custom_packs.configure({})
        self.assertFalse(self.radio.valid(event, self.f.now))
        self.coach.fixed_audio.read_prepared.assert_not_called()

    def test_external_pack_missing_direction_only_uses_its_own_gap(self):
        self.select_pack('rear-external@1', GAP)
        event = self.prepared()
        self.assertEqual(event['speech_text'], GAP)
        self.assertEqual(asyncio.run(self.f.render(event['id']))['audio_timing']['part_seconds'], [.8])
        self.coach.fixed_audio.read_prepared.assert_not_called()

    def test_external_pack_missing_both_clips_stays_silent(self):
        self.select_pack('rear-external@1', '뒤차와 2.0초 차.')
        self.assertIsNone(self.pulse())
        self.assertIsNone(self.pulse())
        self.coach.fixed_audio.read_prepared.assert_not_called()
