"""Synthetic LMU stream through the worker and existing prepared-audio route.

This exercises software delivery, not physical slip calibration or live driving.
The outer runner must isolate all runtime storage before backend imports.
"""
import base64
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import queue
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from driving_service import DrivingLearningService
from live_telemetry import LiveTelemetry, session_identity
from slip_audio import LINES
from slip_history import CHECKS
from test_slip_lmu_passes import CORNERS, IDENTITY as MINIMAL_IDENTITY, sample
from test_slip_pipeline import NOW
from voice_coach import VoiceCoach, register_voice_routes
from voice_notes import VoiceNoteStore


BASIS = 'lmu_sdk_body_beta_v1'
RUN = 'run-lmu'
ACTION = 'slip_entry_speed_lower'
IDENTITY = dict.fromkeys(('game', 'car_path', 'car_id', 'track_path', 'track_id', 'track_config'))
IDENTITY.update(MINIMAL_IDENTITY)


def safety(now):
    return dict(source_fresh=True, on_track=True, not_replay=True,
        solo=True, no_warning=True, quiet_inputs=True, quiet_s=1.,
        outside_corner=True, since_corner_s=1., practical_clear_s=7.1,
        practical_observed_at=now, practical_no_flags=True,
        practical_no_overlap=True, practical_no_question=True,
        practical_no_radio=True, practical_no_urgent=True,
        practical_no_radio_without_pending=True,
        practical_no_urgent_without_pending=True)


def streamed_source(service, *, traffic='SOLO', flaw=None, identity=None):
    """Only raw LMU fixture inputs enter observe_slip; no finished-row injection."""
    submitted = []
    identity = IDENTITY if identity is None else identity
    stamp = lap_start = 100.
    prior_lap = 1
    with patch.object(service, '_submit_slip_shadow', side_effect=lambda j: submitted.append(j) if j else None):
        for index in range(1605 if flaw == 'newer_incomplete' else 1205):
            lap, pct = 1+index//400, (index % 400)/400
            step = .0525 if lap == 3 else .05
            if index:
                stamp += step
            if lap != prior_lap:
                prior_lap, lap_start = lap, stamp
            frame = sample(index, lap=lap, pct=pct)
            speed = 53. if lap == 3 and .29 <= pct <= .32 else 2.5/step
            frame.update(session_time=stamp, traffic_context=traffic,
                steering_rad=None, steering_lock_ratio=0.,
                brake=(.3 if lap == 3 else .1) if .2 <= pct < .38 else 0.,
                throttle=1. if pct >= .5 or pct < .2 else .1,
                speed_mps=speed, tire_compound=2,
                session_flags=0x10040000, engine_warnings=0,
                pit_repair_left_s=0., pit_optional_repair_left_s=0.,
                car_left_right=1, speech_hold_s=1., workload_in_s=None,
                brief_workload_in_s=None, speech_window_s=None)
            obs = frame['slip_observation']
            obs.update(timestamp_s=stamp, received_monotonic_s=stamp+1000.,
                telemetry_lap_start_s=lap_start, scoring_lap_start_s=lap_start,
                channel_timestamps_s=dict(telemetry=stamp, scoring=stamp-.1,
                                          warning=stamp, wheel=stamp),
                vx_mps=speed, vy_mps=-1.5 if lap == 3 else -.5)
            for wheel in obs['wheels']:
                wheel['timestamp_s'] = stamp
            if flaw == 'invalid' and lap == 2 and pct >= .7:
                obs['lap_invalidated'] = True
            if flaw == 'incomplete' and lap == 2 and .35 <= pct <= .5:
                continue
            if flaw == 'newer_incomplete' and lap == 4 and .475 <= pct < .48:
                continue
            now = NOW+stamp-100.
            service.observe_slip(identity, frame, RUN, CORNERS, 1000., now,
                safety=safety(now), received_now=stamp+1000.)
    # Exercise DrivingLearningService._work itself, without racing source reads
    # against artificial accelerated replay or dropping its bounded live queue.
    service.queue = queue.Queue()
    for job in submitted:
        service.queue.put(job)
    with patch('driving_service.time.time', return_value=now):
        worker = threading.Thread(target=service._work, daemon=True)
        worker.start()
        service.queue.join()
        service.stop_event.set()
        worker.join(timeout=2.)
        if worker.is_alive():
            raise AssertionError('Isolated worker did not stop')
        service.stop_event.clear()
    service.slip_coaching.observe(service.slip_shadow, safety(now))
    service.slip_coaching.process(service.slip_shadow, service.slip_lmu, service.definitions, now=now)
    return frame, now


class LmuSlipAudioPipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[1]
        path = cls.root/'releases/voice-2.7.0.json'
        text = '다음 코너. 진입 속도 조금 낮춰요.'
        binding = json.dumps(['ko-KR-Chirp3-HD-Algenib', text], ensure_ascii=False)
        clip = 'data/radio_audio/' + hashlib.sha256(binding.encode('utf-8')).hexdigest() + '.mp3'
        if not path.is_file() or not (cls.root/clip).is_file():
            raise unittest.SkipTest('Approved local recording inventory is unavailable')
        released = json.loads(path.read_bytes())
        expected = '97a47e5f48d3e1b5e12c86418979710fae773f14ff4a8b612140afcaf664185d'
        if released['version'] != '2.7.0' or released['files'][clip] != expected:
            raise ValueError('Unexpected released coach recording')
        cls.recordings = {ACTION: dict(role='coach', text=text, path=clip, sha256=expected)}

    @contextmanager
    def fixture(self, *, traffic='SOLO', flaw=None, identity=None):
        identity = IDENTITY if identity is None else identity
        with tempfile.TemporaryDirectory(prefix='lmu-slip-audio-') as folder:
            temp = Path(folder)
            with patch.dict(os.environ, {'IRACING_RADIO_AUDIO_DIR': str(temp/'audio')}):
                live = LiveTelemetry(clock=lambda: NOW)
                live.driving_learning.close()
                service = DrivingLearningService(path=temp/'history.json', slip_path=temp/'slip.json')
                live.driving_learning = service
                try:
                    speech = Mock()
                    speech.synthesize.side_effect = AssertionError('Synthesis is forbidden')
                    coach = VoiceCoach(live, VoiceNoteStore(temp/'notes.sqlite3'), speech=speech)
                    record = self.recordings[ACTION]
                    raw = (self.root/record['path']).read_bytes()
                    self.assertEqual(hashlib.sha256(raw).hexdigest(), record['sha256'])
                    target = coach.fixed_audio.path(record['role'], record['text'])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(raw)
                    frame, now = streamed_source(service, traffic=traffic, flaw=flaw, identity=identity)
                    live.clock = lambda: now
                    live.run_id = live.radio.run_id = RUN
                    live.radio.last_sample = now
                    live.radio.latest = frame
                    live.radio.metadata['track_length_m'] = 1000.
                    live.corners.definitions = CORNERS
                    live.corners.focus = {'id': 'C1'}
                    observed = safety(now)
                    live.slip_safety.context = lambda *args, **kwargs: dict(observed)
                    live.slip_server_idle = lambda *args: dict(no_question=True, no_radio=True, no_urgent=True)
                    yield SimpleNamespace(live=live, service=service, producer=service.slip_lmu,
                        shadow=service.slip_shadow, frame=frame, now=now, safety=observed,
                        coach=coach, speech=speech, record=record, identity=identity)
                    speech.synthesize.assert_not_called()
                finally:
                    service.close()

    def enqueue(self, f):
        f.live._coach_driving(f.identity, f.frame, 'SOLO', f.now)
        events = [e for e in f.live.radio.pending if e['condition'][0] == 'driving_learning']
        self.assertEqual(len(events), 1, f.service.slip_coaching.status())
        return events[0]

    def render(self, f, event):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        app = FastAPI()
        register_voice_routes(app, f.coach, None, None, None, None)
        with TestClient(app) as client:
            response = client.post('/api/live-coach/spotter/radio/'+event['id']+'/render')
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_streamed_lmu_reaches_exact_approved_audio_without_physical_promotion(self):
        with self.fixture() as f:
            rows = list(f.shadow.rows.values())
            self.assertTrue(rows)
            before = deepcopy(rows)
            self.assertTrue(all(row['game'] == 'lmu' and row['source'] == 'LMU_PYTHON' for row in rows))
            self.assertTrue(all(row['practical']['source_basis'] == BASIS for row in rows))
            self.assertTrue(all(row['metrics']['brake_at_turnin'] is None for row in rows))
            self.assertTrue(all(set(row['checks']) == set(CHECKS) and not any(row['checks'].values()) for row in rows))
            event = self.enqueue(f)
            self.assertTrue(event['prepared_only'])
            self.assertEqual(event['speech_text'], LINES[ACTION][1])
            result = self.render(f, event)
            self.assertEqual(hashlib.sha256(base64.b64decode(result['audio_base64'])).hexdigest(), f.record['sha256'])
            self.assertEqual(result['dropped_parts'], 0)
            self.assertEqual(list(f.shadow.rows.values()), before)
            self.assertEqual(f.service.history.rows(), [])
            self.assertIsNone(f.service.assessment)
            f.service.delivery(event['id'], 'started')
            self.assertIsNone(f.service.assessment)
            f.service.delivery(event['id'], 'completed')
            self.assertEqual(f.service.assessment['state'], 'OBSERVING')
            self.assertFalse(f.service.assessment['causal'])

    def live_ingress_identity(self):
        weekend = dict(SessionID='synthetic-session', SubSessionID='synthetic-subsession',
            SeriesID='', TrackID='synthetic-track', TrackName='synthetic-track',
            TrackDisplayName='Synthetic Monza', TrackConfigName='')
        drivers = dict(DriverCarIdx=77, Drivers=[dict(CarIdx=77, CarClassID=100,
            CarID='synthetic-m4', CarPath='synthetic-m4', CarScreenName='Synthetic M4 LMGT3')])
        raw_identity = dict(session_identity(weekend, drivers), game='lmu')
        live = LiveTelemetry(clock=lambda: NOW)
        live.game = 'lmu'
        try:
            initial = sample(0, lap=1, pct=0.)
            initial['session_num'] = 7
            # The actual ingress attaches session_num and retains display/session
            # metadata. Do not canonicalize this fixture before producer ingest.
            live.ingest(raw_identity, initial)
            identity = dict(live.identity)
            self.assertEqual(identity['session_num'], 7)
            self.assertEqual(identity['car_name'], 'Synthetic M4 LMGT3')
            self.assertEqual(identity['track_name'], 'Synthetic Monza')
            self.assertEqual(identity['subsession_id'], 'synthetic-subsession')
        finally:
            live.driving_learning.close()
        return identity

    def test_actual_session_identity_and_ingest_metadata_reach_prepared_audio(self):
        identity = self.live_ingress_identity()
        with self.fixture(identity=identity) as f:
            event = self.enqueue(f)
            rendered = self.render(f, event)
            self.assertEqual(hashlib.sha256(base64.b64decode(rendered['audio_base64'])).hexdigest(), f.record['sha256'])
            self.assertTrue(all(not any(row['checks'].values()) for row in f.shadow.rows.values()))

    def test_unknown_or_present_traffic_cannot_create_a_candidate(self):
        for traffic in (None, 'TRAFFIC_PRESENT'):
            with self.subTest(traffic=traffic), self.fixture(traffic=traffic) as f:
                self.assertTrue(f.shadow.rows)
                candidates = f.service.slip_coaching.candidates(f.service.current, f.service.definitions,
                    f.now, f.live.driving_audio_ready, lambda _: 3.)
                self.assertEqual(candidates, [])

    def test_invalid_or_incomplete_reference_cannot_create_a_candidate(self):
        for flaw in ('invalid', 'incomplete'):
            with self.subTest(flaw=flaw), self.fixture(flaw=flaw) as f:
                candidates = f.service.slip_coaching.candidates(f.service.current, f.service.definitions,
                    f.now, f.live.driving_audio_ready, lambda _: 3.)
                self.assertEqual(candidates, [])

    def test_busy_or_changed_source_withdraws_prepared_render(self):
        for cause in ('traffic', 'overlap', 'game', 'invalid', 'stint', 'unavailable_input'):
            with self.subTest(cause=cause), self.fixture() as f:
                event = self.enqueue(f)
                if cause == 'traffic':
                    f.service.current[1]['traffic_context'] = 'TRAFFIC_PRESENT'
                elif cause == 'overlap':
                    f.safety['practical_no_overlap'] = False
                elif cause == 'game':
                    f.service.current[0]['game'] = 'iracing'
                elif cause == 'invalid':
                    f.shadow.invalidated.update((r['session'], r['lap']) for r in f.shadow.rows.values())
                elif cause == 'stint':
                    f.producer.practical_stint_id = 'a'*64
                    f.shadow.producer = f.producer.status()
                else:
                    f.service.current[1]['brake_raw'] = float('nan')
                f.service.slip_coaching.observe(f.shadow, f.safety)
                self.assertEqual(self.render(f, event), {'event': None})
                self.assertIsNone(f.service.assessment)

    def test_late_invalidation_during_audio_read_withdraws_response(self):
        with self.fixture() as f:
            event = self.enqueue(f)
            original = f.coach.fixed_audio.read_prepared
            def invalidate(*args, **kwargs):
                data = original(*args, **kwargs)
                f.shadow.invalidated.update((r['session'], r['lap']) for r in f.shadow.rows.values())
                f.service.slip_coaching.observe(f.shadow, f.safety)
                return data
            with patch.object(f.coach.fixed_audio, 'read_prepared', side_effect=invalidate):
                self.assertEqual(self.render(f, event), {'event': None})
            self.assertIsNone(f.service.assessment)

    def test_current_basis_and_settings_are_rechecked_before_and_during_render(self):
        changes = dict(measurement_basis='a'*64, setup_fingerprint='b'*64,
                       brake_bias=56., abs_setting=4., tc_setting=4., lap_number=5)
        for when in ('before', 'during'):
            for field, value in changes.items():
                with self.subTest(when=when, field=field), self.fixture() as f:
                    event = self.enqueue(f)
                    original = f.coach.fixed_audio.read_prepared
                    def changed(*args, **kwargs):
                        data = original(*args, **kwargs)
                        f.service.current[1][field] = value
                        return data
                    if when == 'before':
                        f.service.current[1][field] = value
                        result = self.render(f, event)
                    else:
                        with patch.object(f.coach.fixed_audio, 'read_prepared', side_effect=changed):
                            result = self.render(f, event)
                    self.assertEqual(result, {'event': None})
                    self.assertIsNone(f.service.assessment)

    def test_missing_prepared_clip_returns_no_event_without_synthesis(self):
        with self.fixture() as f:
            event = self.enqueue(f)
            f.coach.fixed_audio.path('coach', event['speech_text']).unlink()
            self.assertEqual(self.render(f, event), {'event': None})
            self.assertIsNone(f.service.assessment)

    def test_newer_locally_incomplete_pass_blocks_older_usable_candidate(self):
        with self.fixture(flaw='newer_incomplete') as f:
            self.assertFalse(f.producer.blocked)
            self.assertEqual(f.producer.status()['source_gaps']['local'], 1)
            rows = list(f.shadow.rows.values())
            self.assertTrue(any(row['lap'] == 3 and row['validity'] == 'VALID' for row in rows))
            self.assertTrue(any(row['lap'] == 4 and row['validity'] == 'INVALID' for row in rows))
            self.assertEqual(len({row['practical']['stint_id'] for row in rows}), 1)
            candidates = f.service.slip_coaching.candidates(f.service.current, f.service.definitions,
                f.now, f.live.driving_audio_ready, lambda _: 3.)
            self.assertEqual(candidates, [])

    def test_completed_delivery_after_current_evidence_change_cannot_start_assessment(self):
        with self.fixture() as f:
            event = self.enqueue(f)
            self.assertTrue(self.render(f, event)['audio_base64'])
            f.service.delivery(event['id'], 'started')
            f.service.current[1]['measurement_basis'] = 'a'*64
            f.service.delivery(event['id'], 'completed')
            self.assertIsNone(f.service.assessment)

    def test_failed_or_partial_playback_never_starts_assessment(self):
        for status, dropped in (('failed', 0), ('interrupted', 0), ('expired', 0), ('completed', 1)):
            with self.subTest(status=status, dropped=dropped), self.fixture() as f:
                event = self.enqueue(f)
                f.service.delivery(event['id'], 'started')
                f.service.delivery(event['id'], status, dropped_parts=dropped)
                self.assertIsNone(f.service.assessment)


if __name__ == '__main__':
    unittest.main()
