"""Offline selected-audio and sustained-rival boundaries; no synthesis or devices."""
import copy
import asyncio
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from live_telemetry import LiveTelemetry
from test_straight_brief import sample
from test_race_engineer import race_fixture
from race_engineer import RaceEngineer
from voice_coach import VoiceCoach, register_voice_routes
from voice_notes import VoiceNoteStore
from test_speech_duration import pcm


def timing(*seconds):
    return dict(version=1, basis='selected_audio_bytes', duration_s=sum(seconds),
                part_seconds=list(seconds), part_sha256=['a' * 64] * len(seconds))


class PreparedBriefTests(unittest.TestCase):
    def setUp(self):
        self.live = LiveTelemetry(clock=lambda: 100.)
        self.sample = sample(50, workload_in_s=4., corner_in_s=4.)
        self.live.radio.ingest(self.sample, 'run', 100., {'session_type': 'Race'})
        self.live.radio.pending.clear()
        self.live.brief_audio_ready = lambda *_: True
        self.live.radio.brief_audio_timing = lambda role, parts: timing(*([2.] * len(parts)))
        self.live._brief_options = lambda *_: ([('time', 'spotter', [['prepared']])], {})

    def event(self):
        self.live._brief_straight(self.sample, 100.)
        return next((e for e in self.live.radio.pending if e['key'] == 'straight_brief'), None)

    def test_measured_short_sentence_can_finish_in_four_seconds(self):
        event = self.event()
        self.assertIsNotNone(event)
        self.assertAlmostEqual(event['speech_required_s'], 2.5)

    def test_unknown_length_never_uses_zero_or_text_estimate(self):
        self.sample['workload_in_s'] = 30.
        self.live.radio.brief_audio_timing = lambda *_: None
        self.assertIsNone(self.event())

    def test_whole_required_group_must_fit_and_optional_group_can_be_omitted(self):
        self.live._brief_options = lambda *_: ([('time', 'spotter', [['label', 'number'], ['optional']])], {})
        self.assertIsNone(self.event())
        self.live._brief_attempts.clear()
        self.sample.update(workload_in_s=5., corner_in_s=5.)
        event = self.event()
        self.assertEqual(event['speech_parts'], ['label', 'number'])

    def test_source_age_and_next_brake_withdraw_old_candidate(self):
        event = self.event()
        self.assertIsNotNone(event)
        self.live.radio.latest.update(workload_in_s=2.7, corner_in_s=2.7)
        self.assertFalse(self.live.radio.valid(event, 100.3))

    def test_actual_speed_and_generation_are_rechecked(self):
        self.live.radio.brief_playback = {'spotterRate': 1.4}
        self.live.radio.brief_audio_timing = lambda *_: timing(4.)
        event = self.event()
        self.assertIsNotNone(event)
        self.live.radio.brief_playback = {'spotterRate': 1.}
        self.assertFalse(self.live.radio.valid(event, 100.))

    def test_braking_steering_overlap_pit_and_flags_preserve_safety(self):
        for change in ({'brake': .1}, {'steering_rad': .2}, {'car_left_right': 2},
                       {'on_pit_road': True}, {'session_flags': 8}):
            self.setUp()
            self.sample.update(change)
            self.assertIsNone(self.event(), change)


class RivalEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.wall = RaceEngineer()
        self.race = race_fixture()
        self.wall.ingest(self.race, 'run', 0.)
        self.wall.paces = {i: deque([100.] * 3) for i in range(3)}
        self.snapshot = sample(0, run_id='run')

    def anchor(self, lap, gap):
        # Continuous one-second metadata; the crossing itself is two seconds.
        for at in range(int(self.wall.race_at) + 1, lap * 100 - 1):
            self.wall.ingest(copy.deepcopy(self.wall.race), 'run', at)
        for pct, at in ((.98, lap * 100 - 2), (.01, lap * 100)):
            race = copy.deepcopy(self.race)
            own = lap + (2 if pct == .98 else 3)
            race['cars'][1].update(lap_completed=own, distance_pct=pct)
            behind = own + pct - gap / 100
            race['cars'][2].update(lap_completed=int(behind), distance_pct=behind % 1)
            self.wall.ingest(race, 'run', at)
        self.snapshot = sample(at, run_id='run', lap_number=lap + 4)

    def reports(self):
        view = self.wall.view(self.snapshot)
        return {r['key'] for r in self.wall.candidates(view, self.snapshot, {})}

    def test_c10_pace_advantage_is_not_closing(self):
        for lap, gap in enumerate([4.3, 4.15, 4.], 1):
            self.anchor(lap, gap)
        self.wall.paces[2] = deque([99.29] * 3)
        self.assertNotIn('approach', self.reports())
        self.assertNotIn('battle_behind', self.reports())
        view = self.wall.view(self.snapshot)
        # C10's sanitized observed state is steady despite a 0.71 s/lap pace advantage.
        for trend in ('steady', 'opening', None):
            car = {**view['behind'], 'gap_trend': trend, 'gap_change_s_per_lap': -.15,
                   'pace_advantage_s': .71, 'pace_samples': 3, 'gap_estimate_s': 4.}
            observed = {**view, 'behind': car, 'pace_samples': 3}
            self.assertNotIn('approach', {r['key'] for r in self.wall.candidates(observed, self.snapshot, {})})

    def test_c08_abrupt_rate_and_subsecond_gap_are_withheld(self):
        for gaps in ([9.96, 6.98, 4.], [1.8, 1.3, .8], [1.96, 1.46, .96]):
            self.setUp()
            for lap, gap in enumerate(gaps, 1):
                self.anchor(lap, gap)
            self.assertNotIn('battle_behind', self.reports())

    def test_source_gap_stale_position_and_class_change_withdraw_history(self):
        for mutation in ('gap', 'stale', 'class', 'clock', 'pit', 'incident'):
            self.setUp()
            for lap, gap in enumerate([4., 3.5, 3.], 1):
                self.anchor(lap, gap)
            self.assertIn('battle_behind', self.reports())
            race = copy.deepcopy(self.wall.race)
            stamp = 304 if mutation == 'gap' else 299 if mutation == 'clock' else 301
            if mutation == 'stale': race['position_age_s'] = 3.
            if mutation == 'class':
                for car in race['cars']: car['class_id'] = 20
            if mutation == 'pit': race['cars'][2]['on_pit_road'] = True
            if mutation == 'incident': race['cars'][2]['track_surface'] = 0
            self.wall.ingest(race, 'run', stamp)
            self.snapshot['session_time'] = stamp
            self.assertNotIn('battle_behind', self.reports(), mutation)

    def test_two_observations_remain_silent_and_two_seconds_boundary_is_inclusive(self):
        self.anchor(1, 7.)
        self.anchor(2, 5.)
        self.assertNotIn('battle_behind', self.reports())
        self.anchor(3, 3.)
        self.assertIn('battle_behind', self.reports())

    def test_live_catch_defend_share_closing_evidence_and_gap_boundary(self):
        live = LiveTelemetry(clock=lambda: 100.)
        live.pit_wall = self.wall
        for lap, gap in enumerate([4., 3.5, 3.], 1):
            self.anchor(lap, gap)
        base = self.wall.view(self.snapshot)
        for side in ('ahead', 'behind'):
            for gap, trend, change, valid in [(3., 'closing', -.5, True), (.99, 'closing', -.5, True),
                                            (3., 'steady', -.15, True), (3., 'opening', .5, True),
                                            (3., None, None, False), (3., 'closing', -2.01, True),
                                            (1., 'closing', -2., True)]:
                car = {**base['behind'], 'gap_estimate_s': gap, 'gap_trend': trend,
                       'gap_change_s_per_lap': change, 'gap_evidence_valid': valid}
                view = {**base, 'ahead': None, 'behind': None, side: car, 'remaining_laps': None}
                with patch.object(self.wall, 'view', return_value=view):
                    options, _ = live._brief_options(self.snapshot, 30.)
                keys = [part[0] for _, _, groups in options for group in groups for part in group if isinstance(part, tuple)]
                claim = 'catch_rate' if side == 'ahead' else 'gap_behind_closing'
                self.assertNotIn('lose_rate', keys)
                self.assertNotIn('caught_in', keys)
                expected = valid and trend == 'closing' and gap >= (3 if side == 'ahead' else 1) and change >= -2
                self.assertEqual(claim in keys, expected, (side, gap, trend, change))
                if gap < 1: self.assertNotIn('brief_gap_' + side, keys)


class PreparedAudioIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.now = 100.
        self.live = LiveTelemetry(clock=lambda: self.now)
        self.coach = VoiceCoach(self.live, VoiceNoteStore(str(Path(self.folder.name) / 'notes.sqlite3')))
        self.audio = {'label': pcm(1.), 'number': pcm(2.)}
        self.coach.fixed_audio.read_prepared = lambda role, text: self.audio[text]
        self.coach.fixed_audio.cached = lambda role, text: text in self.audio
        self.coach.speech.synthesize = lambda *_a, **_k: self.fail('No synthesis allowed')
        self.sample = sample(50, workload_in_s=4., corner_in_s=4.)
        self.live.radio.ingest(self.sample, 'run', self.now, {'session_type': 'Race'})
        self.live.radio.pending.clear()
        app = SimpleNamespace(include_router=lambda router: setattr(app, 'routes', router.routes))
        register_voice_routes(app, self.coach, None, None, None, None)
        self.render = next(r.endpoint for r in app.routes if r.path.endswith('/radio/{identifier}/render'))

    def read(self, parts):
        for _ in range(100):
            result = self.coach.brief_audio_timing('spotter', parts)
            if result is not None: return result
            time.sleep(.005)
        self.fail('Prepared metadata reader did not finish')

    def event(self):
        metadata = self.read(['label', 'number'])
        event = self.live.radio.emit('straight_brief', self.now, 'label number', role='spotter', ttl=4,
            speech_text='label number', speech_parts=['label', 'number'], condition=('straight', 3.55), prepared_only=True)
        event.update(brief_audio_timing=metadata, speech_required_s=3.55)
        return event

    def test_selected_whole_parts_and_changed_bytes_rechecked_at_render_return(self):
        event = self.event()
        result = asyncio.run(self.render(event['id']))
        self.assertEqual(result['audio_timing']['part_seconds'], [1., 2.])
        self.audio['number'] = pcm(8.)
        self.assertIsNone(asyncio.run(self.render(event['id']))['event'])

    def test_missing_numeric_piece_is_terminal_and_never_falls_back(self):
        event = self.event()
        del self.audio['number']
        result = asyncio.run(self.render(event['id']))
        self.assertTrue(result['missing_prepared_audio'])
        self.assertIsNone(result['event'])

    def test_short_selected_pack_measures_its_bytes_and_never_reads_public_fallback(self):
        import base64
        import hashlib
        import json
        import struct
        from custom_voice_packs import CustomVoicePacks

        root = Path(self.folder.name) / 'custom-packs'
        folder = root / 'fixture-short@1'
        (folder / 'clips').mkdir(parents=True)
        paths, entries, audio = {}, [], {}
        for text in self.audio:
            # Distinct valid RIFF metadata keeps the two bindings independently removable.
            tag = text.encode('ascii')
            data = base64.b64decode(pcm(.6)) + b'JUNK' + struct.pack('<I', len(tag)) + tag + b'\0' * (len(tag) % 2)
            data = data[:4] + struct.pack('<I', len(data) - 8) + data[8:]
            digest = hashlib.sha256(data).hexdigest()
            path = paths[text] = folder / 'clips' / (digest + '.wav')
            path.write_bytes(data)
            audio[text] = base64.b64encode(data).decode('ascii')
            entries.append(dict(id=text, role='spotter', sourceText=text, text=text, spoken=text,
                                audio='clips/' + path.name, sha256=digest, duration=.6))
        (folder / 'manifest.json').write_text(json.dumps(dict(format='racingcoach-custom-voice-pack',
            schemaVersion=3, packId='fixture-short', version='1', name='Synthetic short fixture',
            targets=['spotter'], radioStyle=dict(length='short', voice='Fenrir'), entries=entries)), encoding='utf8')

        class BoundAudio(dict):
            def __delitem__(self, text):
                paths[text].unlink()
                super().__delitem__(text)
        self.audio = BoundAudio(audio)
        packs = self.coach.custom_packs = CustomVoicePacks(root)
        self.coach.fixed_audio.custom_packs = packs
        packs.configure({'spotter': 'fixture-short@1'})
        self.coach.fixed_audio.read_prepared = lambda *_: self.fail('Public fallback is forbidden')
        metadata = self.read(['label', 'number'])
        self.assertEqual(metadata['part_seconds'], [.6, .6])
        event = self.event()
        result = asyncio.run(self.render(event['id']))
        self.assertEqual(result['audio_timing']['part_seconds'], [.6, .6])
        del self.audio['number']
        self.assertTrue(asyncio.run(self.render(event['id']))['missing_custom_audio'])

    def test_late_preparation_and_selected_pack_aba_withdraw_old_event(self):
        event = self.event()
        original = self.coach.fixed_audio.read_prepared
        def delayed(role, text):
            self.now = 100.49
            return original(role, text)
        self.coach.fixed_audio.read_prepared = delayed
        self.assertIsNone(asyncio.run(self.render(event['id']))['event'])
        self.now = 100.
        self.coach.custom_packs.selections = {}
        self.assertFalse(self.live.radio.valid(event, self.now))

    def test_pending_reader_is_bounded_and_generation_change_rejects_late_metadata(self):
        entered, release = threading.Event(), threading.Event()
        original = self.coach.fixed_audio.read_prepared
        def delayed(role, text):
            entered.set()
            if not release.wait(2.): raise ValueError('fixture timeout')
            return original(role, text)
        self.coach.fixed_audio.read_prepared = delayed
        self.assertIsNone(self.coach.brief_audio_timing('spotter', ['label']))
        self.assertTrue(entered.wait(1.))
        for n in range(100): self.coach.brief_audio_timing('spotter', [f'missing{n}'])
        self.assertLessEqual(len(self.coach._brief_jobs), 64)
        self.coach.custom_packs.selections = {}
        release.set()
        for _ in range(100):
            if not self.coach._brief_reader_running: break
            time.sleep(.005)
        self.assertFalse(self.coach._brief_reader_running)
        self.assertIsNone(self.coach.brief_audio_timing('spotter', ['label']))
        self.assertEqual(self.read(['label'])['part_seconds'], [1.])


if __name__ == '__main__':
    unittest.main()
