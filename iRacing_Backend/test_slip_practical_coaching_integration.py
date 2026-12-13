"""Ordinary slip cue integration with isolated, approved prepared audio.

Rows/safety/clock are explicit synthetic source fixtures; clips are read-only
copies of released 2.7.0 takes. No SDK, ASR, synthesis or physical playback.
"""
import base64
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from driving_service import DrivingLearningService
from live_telemetry import LiveTelemetry
from slip_audio import LINES
from slip_history import CHECKS, clean_pass, digest
from slip_live_passes import VERSION
from test_driving_observations import CORNERS, IDENTITY, frames
from test_slip_pipeline import NOW, passes
from voice_coach import VoiceCoach
from voice_notes import VoiceNoteStore


def source_fixture(service, *, action='slip_turnin_brake_lower'):
    sample = dict(frames()[0], lap_number=5, distance_pct=.01, speed_mps=20.,
                  setup_fingerprint='a'*24, session_time=500., steering_rad=0.,
                  brake=0., throttle=1., session_flags=0x10040000,
                  pit_optional_repair_left_s=0., speech_hold_s=1.,
                  workload_in_s=None, brief_workload_in_s=None, speech_window_s=None)
    service.ingest(IDENTITY, sample, 'run', CORNERS, 1000., NOW)
    producer = service.slip_live
    producer.configure(IDENTITY, 'run', CORNERS, 1000.)
    producer.previous = dict(sample)
    rows = []
    for raw in passes(4):
        raw.update(source='IRACING_LIVE', session=producer.session,
                   scope=digest(producer.identity),
                   corner=digest([VERSION, producer.corners['C1']]),
                   window=digest([VERSION, producer.definitions[0]]),
                   start_s=NOW-500+raw['lap']*100,
                   end_s=NOW-490+raw['lap']*100)
        raw['checks'] = dict.fromkeys(CHECKS, False)
        raw['checks'].update(source_verified=True, solo=True, undamaged=True)
        raw['conditions'].update(temp=35.)
        raw['controls'] = dict(bb=52., abs=3., tc=5.)
        raw['practical'] = dict(schema_version=1, run_hash=digest('run'),
            measurement_basis=service.current[1]['measurement_basis'],settling_state='not_observed',
            producer_generation=producer.generation,
            stint_id=producer.practical_stint_id, window_complete=True,
            phase_complete=True, phase_method='native_input_phase_v1', traffic_clear=True,
            exit_speed_mps=45.)
        if action == 'slip_entry_speed_lower':
            raw['metrics'].update(brake_at_turnin=.2,
                                  entry_speed=38. if raw['lap'] % 2 else 43.)
        rows.append(clean_pass(raw))
    shadow = service.slip_shadow
    shadow.run_id = 'run'
    shadow.rows = {row['id']: row for row in rows}
    shadow.completed = {(row['session'], row['lap']) for row in rows}
    shadow.producer = producer.status()
    shadow.processed = 1
    safety = dict(source_fresh=True, on_track=True, not_replay=True,
        solo=True, no_warning=True, quiet_inputs=True, quiet_s=1.,
        outside_corner=True, since_corner_s=1., practical_clear_s=7.1,
        practical_observed_at=NOW, practical_no_flags=True,
        practical_no_overlap=True, practical_no_question=True,
        practical_no_radio=True, practical_no_urgent=True,
        practical_no_radio_without_pending=True,
        practical_no_urgent_without_pending=True,
        observed_at=None, reference_covered=False, no_flags=False,
        no_question=False, no_radio=False, no_urgent=False)
    service.slip_coaching.observe(shadow, safety)
    service.slip_coaching.process(shadow, producer, service.definitions, now=NOW)
    return sample, producer, shadow, rows, safety


class PracticalCoachingIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[1]
        manifest = cls.root/'releases/voice-2.7.0.json'
        if not manifest.is_file():
            raise unittest.SkipTest('Local approved recording inventory is unavailable.')
        released = json.loads(manifest.read_text(encoding='utf8'))['files']
        # Keep the approved wording independent of the live catalog and cache code.
        wordings = {
            'coach_improved': '구간 시간 단축. 탈출 속도 유지됨.',
            'coach_unclear': '아직 뚜렷한 개선은 확인되지 않았습니다.',
            'coach_conditions': '주행 조건이 달라 개선 여부는 보류합니다.',
            'slip_recent_observation': '방금 코너. 관측값 화면 표시.',
            'slip_recent_above': '방금 코너. 뒤 슬립 기준보다 높음.',
            'slip_recent_within': '방금 코너. 뒤 슬립 기준 범위 내.',
            'slip_recent_below': '방금 코너. 뒤 슬립 기준보다 낮음.',
            'slip_reference_review': '방금 코너. 슬립 기준 재검토 중.',
            'slip_recent_unavailable': '방금 코너. 아직 비교 불가.',
            'slip_turnin_brake_lower': '다음 코너. 턴인 제동량 조금 줄여요.',
            'slip_entry_speed_lower': '다음 코너. 진입 속도 조금 낮춰요.',
            'data_unavailable': '아직 데이터가 부족함.',
        }
        cls.recordings = {}
        for key, text in wordings.items():
            binding = json.dumps(['ko-KR-Chirp3-HD-Algenib', text], ensure_ascii=False)
            path = 'data/radio_audio/' + hashlib.sha256(binding.encode()).hexdigest() + '.mp3'
            cls.recordings[key] = dict(role='coach', text=text, path=path, sha256=released[path])
        cls.actions = ('slip_turnin_brake_lower', 'slip_entry_speed_lower')
        if any(key not in cls.recordings or not (cls.root/cls.recordings[key]['path']).is_file()
               for key in cls.actions):
            raise unittest.SkipTest('Local approved action recordings are unavailable.')

    @contextmanager
    def fixture(self, *, action='slip_turnin_brake_lower'):
        with tempfile.TemporaryDirectory(prefix='slip-practical-integration-') as folder:
            temp = Path(folder)
            with patch.dict(os.environ, {'IRACING_RADIO_AUDIO_DIR': str(temp/'audio')}):
                live = LiveTelemetry(clock=lambda: NOW)
                live.driving_learning.close()
                service = DrivingLearningService(path=temp/'history.json', slip_path=temp/'slip.json')
                live.driving_learning = service
                try:
                    sample, producer, shadow, rows, safety = source_fixture(service, action=action)
                    live.run_id = live.radio.run_id = 'run'
                    live.radio.last_sample = NOW
                    live.corners.definitions = CORNERS
                    live.corners.focus = {'id': 'C1'}
                    live.radio.metadata['track_length_m'] = 1000.
                    live.radio.latest = sample
                    live.radio.driving_valid = lambda token, now: service.valid(token, now)
                    live.radio.driving_result_valid = lambda token, now: service.valid_result(token, now)
                    speech = Mock()
                    speech.synthesize.side_effect = AssertionError('Synthesis forbidden')
                    coach = VoiceCoach(live, VoiceNoteStore(temp/'notes.sqlite3'), speech=speech)
                    for key, record in self.recordings.items():
                        source = self.root/record['path']
                        if not source.is_file():
                            continue
                        raw = source.read_bytes()
                        self.assertEqual(hashlib.sha256(raw).hexdigest(), record['sha256'])
                        target = coach.fixed_audio.path(record['role'], record['text'])
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(raw)
                    live.slip_safety.context = lambda *args, **kwargs: dict(safety)
                    live.slip_server_idle = lambda *args: dict(no_question=True, no_radio=True, no_urgent=True)
                    yield SimpleNamespace(live=live, service=service, producer=producer,
                        shadow=shadow, rows=rows, safety=safety, sample=sample,
                        coach=coach, speech=speech, action=action)
                    speech.synthesize.assert_not_called()
                finally:
                    service.close()

    def enqueue(self, fixture):
        fixture.live._coach_driving(IDENTITY, fixture.sample, 'SOLO', NOW)
        events = [event for event in fixture.live.radio.pending
                  if event['condition'][0] == 'driving_learning']
        self.assertEqual(len(events), 1, fixture.service.slip_coaching.status())
        return events[0]

    def test_ordinary_source_without_physical_approval_reaches_actual_prepared_audio(self):
        for action in self.actions:
            with self.subTest(action=action), self.fixture(action=action) as f:
                before = deepcopy(f.rows)
                event = self.enqueue(f)
                self.assertTrue(event['prepared_only'])
                self.assertEqual(event['speech_text'], LINES[action][1])
                self.assertIsNone(f.service.slip_coaching.validation)
                self.assertTrue(f.service.slip_coaching.status()['automatic_enabled'])
                self.assertFalse(f.service.slip_coaching.status()['live_validated'])
                self.assertEqual(f.rows, before)
                self.assertTrue(f.live.radio.valid(event, NOW))
                self.assertTrue(f.coach.prepared_report_ready(event))
                raw = base64.b64decode(f.coach.fixed_audio.read_prepared('coach', event['speech_text']))
                self.assertEqual(hashlib.sha256(raw).hexdigest(), self.recordings[action]['sha256'])

    def test_actual_clip_budget_without_generic_learned_workload(self):
        for action in self.actions:
            with self.subTest(action=action), self.fixture(action=action) as f:
                self.assertIsNone(f.sample['workload_in_s'])
                duration = f.live.radio.prepared_seconds('coach', LINES[action][1], LINES[action][1])
                f.safety['practical_clear_s'] = duration+.6
                f.service.slip_coaching.observe(f.shadow, f.safety)
                event = self.enqueue(f)
                self.assertAlmostEqual(event['speech_required_s'], duration+.5)
                self.assertTrue(f.live.radio.valid(event, NOW))
                f.safety['practical_clear_s'] = duration+.49
                f.service.slip_coaching.observe(f.shadow, f.safety)
                self.assertFalse(f.live.radio.valid(event, NOW))

    def test_actual_render_route_preserves_exact_clip_and_budget(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from voice_coach import register_voice_routes
        for action in self.actions:
            with self.subTest(action=action), self.fixture(action=action) as f:
                event = self.enqueue(f)
                app = FastAPI()
                register_voice_routes(app, f.coach, None, None, None, None)
                with TestClient(app) as client:
                    response = client.post('/api/live-coach/spotter/radio/'+event['id']+'/render')
                self.assertEqual(response.status_code, 200)
                result = response.json()
                self.assertEqual(result['event']['speech_text'], LINES[action][1])
                self.assertEqual(result['event']['speech_required_s'], event['speech_required_s'])
                self.assertEqual(hashlib.sha256(base64.b64decode(result['audio_base64'])).hexdigest(),
                                 self.recordings[action]['sha256'])
                self.assertEqual(result['dropped_parts'], 0)
                self.assertIsNone(f.service.assessment)

    def test_source_change_during_real_audio_readback_withdraws_render_response(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from voice_coach import register_voice_routes
        with self.fixture() as f:
            event = self.enqueue(f)
            app = FastAPI()
            register_voice_routes(app, f.coach, None, None, None, None)
            original = f.coach.fixed_audio.read_prepared
            def changed(*args, **kwargs):
                data = original(*args, **kwargs)
                f.shadow.invalidated.update((row['session'], row['lap']) for row in f.rows)
                f.service.slip_coaching.observe(f.shadow, f.safety)
                return data
            with patch.object(f.coach.fixed_audio, 'read_prepared', side_effect=changed), TestClient(app) as client:
                result = client.post('/api/live-coach/spotter/radio/'+event['id']+'/render').json()
            self.assertEqual(result, {'event': None})
            self.assertIsNone(f.service.assessment)

    def test_self_pending_survives_hidden_frontend_but_external_busy_cancels(self):
        with self.fixture() as f:
            event = self.enqueue(f)
            for _ in range(3):
                observed = f.live._slip_safety_context('run', 'iracing', now=NOW)
                self.assertFalse(observed['practical_no_radio'])
                self.assertEqual(observed['sole_driving_token'], event['condition'][1])
                f.service.slip_coaching.observe(f.shadow, observed)
                self.assertTrue(f.live.radio.valid(event, NOW))
            for field in ('practical_no_question', 'practical_no_radio_without_pending',
                          'practical_no_urgent_without_pending', 'practical_no_overlap',
                          'practical_no_flags'):
                changed = dict(observed, **{field: False})
                f.service.slip_coaching.observe(f.shadow, changed)
                self.assertFalse(f.service.valid(event['condition'][1], NOW), field)
            f.service.slip_coaching.observe(f.shadow, observed)
            f.service.delivery(event['id'], 'started')
            self.assertIsNone(f.service.assessment)
            f.service.delivery(event['id'], 'completed')
            self.assertEqual(f.service.assessment['state'], 'OBSERVING')
            self.assertFalse(f.service.assessment['causal'])

    def test_queued_clip_missing_or_private_pack_cannot_trigger_synthesis(self):
        for cause in ('missing', 'private'):
            with self.subTest(cause=cause), self.fixture() as f:
                event = self.enqueue(f)
                if cause == 'missing':
                    f.coach.fixed_audio.path(*LINES[f.action]).unlink()
                else:
                    selected = 'isolated-private@1'
                    f.coach.custom_packs.selections = {'coach': selected}
                    f.coach.custom_packs.loaded = {selected: ({'entries': []}, {})}
                self.assertFalse(f.live.radio.valid(event, NOW))
                self.assertFalse(f.coach.prepared_report_ready(event))
                self.assertIsNone(f.service.assessment)

    def test_builtin_short_uses_existing_approved_action_without_new_binding(self):
        from builtin_radio import PACKS
        selected = next(key for key, (role, _) in PACKS.items() if role == 'coach')
        for action in self.actions:
            with self.subTest(action=action), self.fixture(action=action) as f:
                f.coach.custom_packs.selections = {'coach': selected}
                f.coach.custom_packs.loaded = {selected: ({'name': 'Isolated builtin', 'entries': []}, {})}
                event = self.enqueue(f)
                self.assertTrue(f.live.driving_audio_ready(LINES[action][1]))
                self.assertTrue(f.coach.prepared_report_ready(event))
                raw = base64.b64decode(f.coach.fixed_audio.read_prepared('coach', event['speech_text']))
                self.assertEqual(hashlib.sha256(raw).hexdigest(), self.recordings[action]['sha256'])

    def test_actual_streaming_producer_measurements_enter_coaching_only_with_observed_clear_traffic(self):
        from test_slip_live_passes import IDENTITY as real_identity, CORNERS as real_corners, SETUP, sample
        for traffic in ('SOLO', 'TRAFFIC_PRESENT', None):
            with self.subTest(traffic=traffic), self.fixture() as f:
                current = dict(f.sample, lap_number=4)
                f.service.ingest(real_identity, current, 'run-live', real_corners, 1000., NOW)
                producer = f.service.slip_live
                producer.configure(real_identity, 'run-live', real_corners, 1000., setup=SETUP)
                jobs, invalid, completed = [], [], []
                stamp = 100.
                for index in range(1205):
                    lap, pct = 1+index//400, (index % 400)/400
                    step = .0525 if lap == 3 else .05
                    if index:
                        stamp += step
                    frame = sample(index, lap=lap, pct=pct, stamp=stamp)
                    steer = .4*max(0., min(1., (pct-.15)/.15, (.7-pct)/.1))
                    frame.update(traffic_context=traffic, steering_rad=steer,
                        brake=(.3 if lap == 3 else .1) if .2 <= pct < .38 else 0.,
                        speed_mps=2.5/step)
                    frame['slip_observation'].update(vx_mps=2.5/step, vy_mps=-1.5 if lap == 3 else -.5)
                    batch = producer.ingest(frame, now=stamp+1000., occurred_at=NOW+stamp-100.)
                    jobs.extend(batch['jobs']); invalid.extend(batch['invalidate_laps'])
                    completed.extend(batch['completed_laps'])
                now = NOW+stamp-100.
                shadow = f.service.slip_shadow
                job = shadow.job('run-live', dict(jobs=tuple(jobs), invalidate_laps=tuple(invalid),
                    completed_laps=tuple(completed)), f.safety, producer.status())
                shadow.process(job)
                # Use the actual final source conditions, not the unrelated
                # hand-built fixture's temperature/control values.
                current.update(frame, traffic_context='SOLO')
                f.service.ingest(real_identity, current, 'run-live', real_corners, 1000., now)
                safety = dict(f.safety, practical_observed_at=now)
                f.service.slip_coaching.observe(shadow, safety)
                f.service.slip_coaching.process(shadow, producer, f.service.definitions, now=now)
                rows = list(shadow.rows.values())
                self.assertTrue(rows)
                self.assertTrue(all(row['checks']['origin_verified'] is False for row in rows))
                self.assertTrue(all(row['checks']['geometry_verified'] is False for row in rows))
                self.assertTrue(all(row['checks']['full_window'] is False for row in rows))
                for row in rows:
                    expected_speed = 2.5/(.0525 if row['lap'] == 3 else .05)
                    self.assertAlmostEqual(row['practical']['exit_speed_mps'], expected_speed)
                candidates = f.service.slip_coaching.candidates(f.service.current, f.service.definitions,
                    now, f.live.driving_audio_ready,
                    lambda text: f.live.radio.prepared_seconds('coach', text, text))
                self.assertEqual(bool(candidates), traffic == 'SOLO', f.service.slip_coaching.status())
                if candidates:
                    self.assertEqual(candidates[0]['action'], 'slip_turnin_brake_lower')
                    self.assertGreater(candidates[0]['gain_s'], 0.)

    def completed_result(self, f, *, exit_speed=45., expected_state='IMPROVED'):
        event = self.enqueue(f)
        f.service.delivery(event['id'], 'started')
        f.service.delivery(event['id'], 'completed')
        self.assertEqual(f.service.assessment['state'], 'OBSERVING')
        later = []
        for lap in (5, 6, 7):
            row = deepcopy(f.rows[0])
            row.update(lap=lap, start_s=NOW+(lap-4)*20., end_s=NOW+(lap-4)*20.+10.)
            row['metrics'].update(time_s=9.8, brake_at_turnin=.1, peak_deg=3.)
            row['practical']['exit_speed_mps'] = exit_speed
            later.append(clean_pass(row))
        f.shadow.rows = {row['id']: row for row in [*f.rows, *later]}
        f.shadow.completed.update((row['session'], row['lap']) for row in later)
        f.shadow.processed += 1
        now = NOW+80.
        f.sample.update(lap_number=8, session_time=580.)
        f.producer.previous = dict(f.sample)
        f.shadow.producer = f.producer.status()
        f.safety['practical_observed_at'] = now
        f.service.slip_coaching.observe(f.shadow, f.safety)
        f.service.slip_coaching.process(f.shadow, f.producer, f.service.definitions, now=now)
        f.live.clock = lambda: now
        f.live.radio.last_sample = now
        f.live.radio.latest = f.sample
        f.live._coach_driving(IDENTITY, f.sample, 'SOLO', now)
        self.assertEqual(f.service.assessment['state'], expected_state)
        if exit_speed is not None:
            self.assertEqual(f.service.assessment['compared_passes'], 3)
        self.assertFalse(f.service.assessment['causal'])
        self.assertEqual(f.service.slip_coaching.status()['candidate_count'], 0)
        events = [item for item in f.live.radio.pending if item.get('condition', (None,))[0] == 'driving_result']
        if expected_state == 'INSUFFICIENT_COMPARISONS':
            self.assertFalse(events)
            return None, later, now
        self.assertEqual(len(events), 1, f.service.slip_coaching.status())
        return events[0], later, now

    def test_three_later_passes_emit_real_result_even_when_action_candidate_disappears(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from voice_coach import register_voice_routes
        with self.fixture() as f:
            event, later, now = self.completed_result(f)
            for _ in range(3):
                observed = f.live._slip_safety_context('run', 'iracing', now=now)
                self.assertEqual(observed['sole_driving_result_token'], event['condition'][1])
                self.assertFalse(observed['practical_no_radio'])
                f.service.slip_coaching.observe(f.shadow, observed)
                self.assertTrue(f.live.radio.valid(event, now))
            app = FastAPI()
            register_voice_routes(app, f.coach, None, None, None, None)
            with TestClient(app) as client:
                result = client.post('/api/live-coach/spotter/radio/'+event['id']+'/render').json()
            self.assertEqual(result['event']['speech_text'], self.recordings['coach_improved']['text'])
            self.assertEqual(hashlib.sha256(base64.b64decode(result['audio_base64'])).hexdigest(),
                             self.recordings['coach_improved']['sha256'])
            f.service.delivery(event['id'], 'completed')
            self.assertIsNone(f.service.result_call(now))
            self.assertEqual(f.service.assessment['compared_passes'], 3)

    def test_result_audio_missing_busy_or_late_invalidation_is_withheld(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from voice_coach import register_voice_routes
        for cause in ('missing_clip', 'private_pack', 'question', 'late_invalid'):
            with self.subTest(cause=cause), self.fixture() as f:
                event, later, now = self.completed_result(f)
                if cause == 'missing_clip':
                    f.coach.fixed_audio.path('coach', event['speech_text']).unlink()
                elif cause == 'private_pack':
                    selected = 'isolated-private@1'
                    f.coach.custom_packs.selections = {'coach': selected}
                    f.coach.custom_packs.loaded = {selected: ({'entries': []}, {})}
                elif cause == 'question':
                    f.safety['practical_no_question'] = False
                    f.service.slip_coaching.observe(f.shadow, f.safety)
                else:
                    f.shadow.invalidated.add((later[-1]['session'], later[-1]['lap']))
                    f.service.slip_coaching.observe(f.shadow, f.safety)
                app = FastAPI()
                register_voice_routes(app, f.coach, None, None, None, None)
                with TestClient(app) as client:
                    result = client.post('/api/live-coach/spotter/radio/'+event['id']+'/render').json()
                self.assertIsNone(result.get('event'), cause)
                self.assertFalse(result.get('audio_base64'), cause)
                if cause == 'late_invalid':
                    self.assertEqual(f.service.assessment['state'], 'CONDITIONS_CHANGED')

    def test_lower_corner_exit_speed_does_not_claim_retained_exit_at_later_equal_end_speed(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from voice_coach import register_voice_routes
        with self.fixture() as f:
            event, later, now = self.completed_result(f, exit_speed=43., expected_state='NO_CLEAR_CHANGE')
            self.assertTrue(all(row['metrics']['end_speed'] == 45. for row in later))
            self.assertTrue(all(row['practical']['exit_speed_mps'] == 43. for row in later))
            self.assertEqual(event['speech_text'], self.recordings['coach_unclear']['text'])
            app = FastAPI()
            register_voice_routes(app, f.coach, None, None, None, None)
            with TestClient(app) as client:
                result = client.post('/api/live-coach/spotter/radio/'+event['id']+'/render').json()
            self.assertEqual(hashlib.sha256(base64.b64decode(result['audio_base64'])).hexdigest(),
                             self.recordings['coach_unclear']['sha256'])

    def test_missing_actual_corner_exit_speed_keeps_measured_time_without_success_audio(self):
        with self.fixture() as f:
            event, later, now = self.completed_result(f, exit_speed=None, expected_state='INSUFFICIENT_COMPARISONS')
            self.assertIsNone(event)
            self.assertTrue(all(row['metrics']['end_speed'] == 45. for row in later))
            self.assertTrue(all(row['practical']['exit_speed_mps'] is None for row in later))
            self.assertIsNone(f.service.result_call(now))
            self.assertFalse(f.service.assessment['causal'])

    def test_late_invalidated_or_changed_stint_completion_does_not_start_assessment(self):
        for cause in ('invalidated', 'stint', 'next_lap'):
            with self.subTest(cause=cause), self.fixture() as f:
                event = self.enqueue(f)
                if cause == 'invalidated':
                    f.shadow.invalidated.update((row['session'], row['lap']) for row in f.rows)
                elif cause == 'stint':
                    f.producer._split_practical_stint()
                    f.shadow.producer = f.producer.status()
                else:
                    f.service.current[1]['lap_number'] += 1
                f.service.slip_coaching.observe(f.shadow, f.safety)
                f.service.delivery(event['id'], 'completed')
                self.assertIsNone(f.service.assessment, cause)

    def test_partial_or_failed_delivery_does_not_count_as_a_completed_instruction(self):
        for status, dropped in (('failed', 0), ('completed', 1), ('interrupted', 0)):
            with self.subTest(status=status, dropped=dropped), self.fixture() as f:
                event = self.enqueue(f)
                f.service.delivery(event['id'], 'started')
                f.service.delivery(event['id'], status, dropped)
                self.assertIsNone(f.service.assessment)


if __name__ == '__main__':
    unittest.main()
