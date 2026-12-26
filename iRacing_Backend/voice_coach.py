"""Push-to-talk Korean speech, deterministic facts and persistent voice notes."""
from __future__ import annotations

import asyncio
from speech_feedback import notify_recognition
import base64
import contextlib
import copy
from collections import OrderedDict
from functools import lru_cache, partial
from pathlib import Path
import importlib.util
import io
import itertools
import json
import logging
import math
import os
import random
import threading
import time
import uuid
import wave
import zipfile
from typing import Annotated, Literal

import anyio
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from live_telemetry import live_facts, number
from live_views import LiveViews
from voice_notes import VoiceNoteStore, file_identity, identity_compatible, public_note, recording_key
from voice_context import (coaching_instructions, fuel_range_question, general_question, lap_review_question, recent_conversation,
                           recent_observations, compact_recent, review_question, columnar, corner_facts)
from live_corners import corner_answer, lap_answer
from live_damage import DAMAGE_AUDIO_FALLBACKS
from race_call_audio import CALLS as RACE_CALLS, RACE_AUDIO_DIR, RECORDINGS, selected_race_event
from race_engineer import (ROLES, role_voice, choose_role, measured_answer, damage_answer,
                           fuel_answer_guard, fuel_answer_current, strategy_question)
from spotter import SpotterAudio
from radio_audio import CALLS as FIXED_CALLS, RadioAudioCache, fixed_catalog, shown_text, spoken_form, texts as fixed_texts
import radio_phrases
from radio_policy import HOLD_DEFAULT_S, report_speech_budget, prepared_speech_budget, straight_speech_fits
from speech_timing import prepared_clip_seconds as _prepared_clip_seconds, prepared_audio_timing, timed_spotter_manifest
from instant_answers import instant_answer
from radio_phrases import ACKS
from control_support import answer as control_answer
from voice_alerts import reports_enabled, category
from lap_radio_audio import LapRadioAudio, is_lap as is_lap_radio, lap_number


VOCABULARY = ['언더스티어', '오버스티어', '브레이크 바이어스', '안티롤바', '리어 윙', '디퍼렌셜',
              '브레이크 릴리스', '트레일 브레이킹', '스로틀', '에이펙스', '연석', 'ABS', 'TC', 'iRacing', 'Garage61']

logger = logging.getLogger('iRacingVoiceCoach')
DEFAULT_TTS_VOICE = 'ko-KR-Chirp3-HD-Algenib'
NO_THINKING_MODELS = ('gemini-2.5-flash', 'gemini-3.5-flash')
COMPACT_SPOTTER_AUDIO = 'application/json; spotter=compact'


def rendition_receipt(rendition):
    """JSON-safe provenance for the exact take, without duplicating media bytes."""
    fields = ('source', 'source_text', 'source_texts', 'event_key', 'spoken_text', 'role', 'voice', 'pack', 'style',
              'clip_id', 'clip_revision', 'sha256', 'selection_generation', 'selection_binding')
    return {key:rendition[key] for key in fields if key in rendition}


def read_damage_fallback(cache, role, key, wording):
    try:
        if cache.cached(role, wording):
            return cache.read_prepared(role, wording)
    except (OSError, ValueError):
        pass
    payload = (Path(__file__).with_name('radio_fallbacks') / f'{key}.ogg').read_bytes()
    return 'data:audio/ogg;codecs=opus;base64,' + base64.b64encode(payload).decode('ascii')


def compact_spotter_audio(manifest):
    clips = {}
    for key, clip in manifest['clips'].items():
        first = (clip.get('variants') or [None])[0]
        # Keep legacy overrides and optional single-file calls.
        if first and first.get('audio_base64') and first['audio_base64'] == clip.get('audio_base64'):
            clip = {name: value for name, value in clip.items() if name != 'audio_base64'}
        clips[key] = clip
    return {**manifest, 'clips': clips}


def compact_spotter_frame(view, previous=None):
    frame = dict(view)
    if previous is not None and previous['settings'] == frame['settings']:
        del frame['settings']
    radio = frame['radio'] = dict(view['radio'])
    traffic = radio.pop('traffic', None)
    old_traffic = previous['radio'].get('traffic') if previous is not None else None
    if previous is None or traffic is not old_traffic:
        if traffic is None:
            radio['traffic'] = None
        else:
            # Ahead/behind are the first sorted rows on each side and are
            # derived again by the browser. Shared columns avoid repeated keys.
            rows = traffic['nearby']
            columns = tuple(rows[0]) if rows else ()
            radio['traffic'] = {key: value for key, value in traffic.items() if key not in ('ahead', 'behind', 'nearby')}
            radio['traffic']['columns'] = columns
            radio['traffic']['rows'] = [[row[key] for key in columns] for row in rows]
    return frame


class RadioPlaybackDiagnostics(BaseModel):
    """Ephemeral browser attempts only; never device identifiers or account data."""
    model_config = {'extra': 'forbid'}
    attempt_id: str = Field(min_length=1, max_length=100, pattern=r'^[A-Za-z0-9:._-]+$')
    owner_generation: str = Field(min_length=1, max_length=100, pattern=r'^[A-Za-z0-9:._-]+$')
    game: Literal['iracing', 'lmu']
    created_at: float = Field(ge=0, le=4102444800, allow_inf_nan=False)
    stage: Literal['preparation', 'routing', 'metadata', 'effect', 'play', 'playing']
    started: bool = Field(default=False, strict=True)
    elapsed_ms: float = Field(ge=0, le=604800000, allow_inf_nan=False)
    stage_elapsed_ms: float | None = Field(default=None, ge=0, le=604800000, allow_inf_nan=False)
    part_index: int = Field(default=0, ge=0, le=1024, strict=True)
    output_route: Literal['unsupported', 'selected', 'fallback', 'default'] | None = None
    media_time_s: float | None = Field(default=None, ge=0, le=604800, allow_inf_nan=False)
    duration_s: float | None = Field(default=None, ge=0, le=604800, allow_inf_nan=False)
    ready_state: int | None = Field(default=None, ge=0, le=4, strict=True)
    network_state: int | None = Field(default=None, ge=0, le=3, strict=True)
    media_error: int | None = Field(default=None, ge=1, le=4, strict=True)
    paused: bool | None = Field(default=None, strict=True)
    effect_attached: bool | None = Field(default=None, strict=True)
    context_state: Literal['unavailable', 'suspended', 'running', 'closed', 'interrupted'] | None = None
    recovery_plain: bool | None = Field(default=None, strict=True)
    start_failures: int | None = Field(default=None, ge=0, le=255, strict=True)
    source_kind: Literal['data', 'blob'] | None = None
    source_mime: Literal['audio/mpeg', 'audio/wav', 'audio/ogg', 'other'] | None = None
    source_bytes: int | None = Field(default=None, ge=0, le=16777216, strict=True)
    metadata_received: bool | None = Field(default=None, strict=True)
    data_received: bool | None = Field(default=None, strict=True)
    can_play: bool | None = Field(default=None, strict=True)
    decode_probe: Literal['pending', 'decoded', 'source_failed', 'both_failed', 'timeout', 'unavailable', 'oversize'] | None = None
    decode_probe_attempt_id: str | None = Field(default=None, min_length=1, max_length=100, pattern=r'^[A-Za-z0-9:._-]+$')
    output_test: Literal['progressed', 'stalled', 'no_progress', 'no_metadata', 'routing_failed'] | None = None
    output_test_at: float | None = Field(default=None, ge=0, le=4102444800, allow_inf_nan=False)
    output_test_route: Literal['unsupported', 'selected', 'fallback', 'default'] | None = None
    routing_at: float | None = Field(default=None, ge=0, le=4102444800, allow_inf_nan=False)
    metadata_at: float | None = Field(default=None, ge=0, le=4102444800, allow_inf_nan=False)
    effect_at: float | None = Field(default=None, ge=0, le=4102444800, allow_inf_nan=False)
    play_at: float | None = Field(default=None, ge=0, le=4102444800, allow_inf_nan=False)
    playing_at: float | None = Field(default=None, ge=0, le=4102444800, allow_inf_nan=False)
    started_at: float | None = Field(default=None, ge=0, le=4102444800, allow_inf_nan=False)
    ended_at: float | None = Field(default=None, ge=0, le=4102444800, allow_inf_nan=False)


RadioWaitReason = Literal['radio_disconnected', 'overlap', 'stale_frame', 'processing',
    'playback_pending', 'preparing_audio', 'retry_backoff', 'alerts_disabled', 'close_battle',
    'level_filtered', 'specialists_disabled', 'coach_busy', 'audio_busy', 'workload', 'short_window',
    'call_spacing', 'render_busy', 'queue_priority', 'eligible', 'render_deferred',
    'audio_unavailable', 'playback_declined', 'lap_traffic_unknown', 'lap_safety_hold']


class RadioPreparationDiagnostics(BaseModel):
    model_config = {'extra': 'forbid'}
    requests: int = Field(ge=0, le=255, strict=True)
    responses: int | None = Field(default=None, ge=0, le=255, strict=True)
    media_attempts: int | None = Field(default=None, ge=0, le=255, strict=True)
    render_attempt_id: str | None = Field(default=None, min_length=1, max_length=100, pattern=r'^[A-Za-z0-9:._-]+$')
    media_attempt_id: str | None = Field(default=None, min_length=1, max_length=100, pattern=r'^[A-Za-z0-9:._-]+$')
    selection_generation: int | None = Field(default=None, ge=0, le=2147483647, strict=True)
    requested_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False)
    first_requested_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False)
    response_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False)
    first_response_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False)
    ended_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False)
    first_ended_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False)
    ready_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False)
    elapsed_clock: Literal['wall_ms'] | None = None
    status: Literal['requested', 'requested_response', 'ready', 'deferred', 'unavailable', 'error', 'timeout',
                    'request_timeout', 'deadline_expired', 'cancelled', 'pending', 'missing_custom', 'missing_prepared', 'network_error']
    limit: Literal['event_deadline', 'request_timeout'] | None = None
    deadline_remaining_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False)
    budget_ms: float | None = Field(default=None, ge=0, le=8000, allow_inf_nan=False)
    server_expires_in_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False)
    frame_age_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False)
    transport_age_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False)
    http_status: int | None = Field(default=None, ge=100, le=599, strict=True)
    formation_fallback: bool | None = Field(default=None, strict=True)
    formation_fallback_reason: Literal['timeout', 'network_error', 'server_error', 'render_failed'] | None = None


class RadioWindowDiagnostics(BaseModel):
    model_config = {'extra': 'forbid'}
    gate: Literal['strict', 'brief', 'immediate']
    required_s: float | None = Field(default=None, ge=0, le=120, allow_inf_nan=False)
    available_s: float | None = Field(default=None, ge=0, le=120, allow_inf_nan=False)
    max_available_s: float | None = Field(default=None, ge=0, le=120, allow_inf_nan=False)
    learned_laps: int | None = Field(default=None, ge=0, le=3, strict=True)


class RadioQueueDiagnostics(BaseModel):
    """Bounded browser queue observations; no device/account identifiers."""
    model_config = {'extra': 'forbid'}
    scope: Literal['QUEUE_OBSERVATIONS']
    first_seen_at: float | None = Field(default=None, ge=0, le=4102444800, allow_inf_nan=False)
    clock: Literal['browser_wall_s'] | None = None
    preparation: RadioPreparationDiagnostics | None = None
    window: RadioWindowDiagnostics | None = None
    observations: int = Field(ge=1, le=65535, strict=True)
    elapsed_ms: float = Field(ge=0, le=120000, allow_inf_nan=False)
    reasons: dict[RadioWaitReason, Annotated[int, Field(ge=1, le=65535, strict=True)]] = Field(min_length=1, max_length=26)
    last_reason: RadioWaitReason


class ButtonRequestDiagnostics(BaseModel):
    items: list[Annotated[str, Field(min_length=1, max_length=120, pattern=r'^[A-Za-z0-9_:@.-]+$')]] = Field(default_factory=list, max_length=8)
    missing_data: list[Annotated[str, Field(min_length=1, max_length=120, pattern=r'^[A-Za-z0-9_:@.-]+$')]] = Field(default_factory=list, max_length=8)
    missing_audio: int = Field(default=0, ge=0, le=100000, strict=True)
    items_omitted: int = Field(default=0, ge=0, strict=True)
    missing_data_omitted: int = Field(default=0, ge=0, strict=True)


class SpotterConnectionDiagnostics(BaseModel):
    """Only bounded connection facts, never browser errors, paths or device IDs."""
    model_config = {'extra': 'forbid'}
    scope: Literal['SPOTTER_CONNECTION']
    trigger: Literal['inactive_frame', 'frame_timeout', 'frame_delayed', 'socket_closed', 'socket_error']
    outage_ms: float = Field(ge=0, le=120000, allow_inf_nan=False)
    frame_age_ms: float = Field(ge=0, le=120000, allow_inf_nan=False)
    frame_lag_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False)
    socket_state: int | None = Field(default=None, ge=0, le=3, strict=True)
    reconnects: int = Field(ge=0, le=255, strict=True)
    health_result: Literal['live', 'paused', 'source_unavailable', 'wrong_game', 'timeout',
                           'http_error', 'network_error', 'invalid_response', 'cancelled']
    health_elapsed_ms: float = Field(ge=0, le=120000, allow_inf_nan=False)
    health_http_status: int | None = Field(default=None, ge=100, le=599, strict=True)
    health_sample_age_s: float | None = Field(default=None, ge=0, le=120, allow_inf_nan=False)
    health_game_matches: bool | None = Field(default=None, strict=True)
    health_run_matches: bool | None = Field(default=None, strict=True)


class RadioPathObservation(BaseModel):
    model_config = {'extra': 'forbid'}
    scope: Literal['SPOTTER_QUEUE']
    transport: Literal['websocket_push']
    elapsed_clock: Literal['wall_ms']
    elapsed_ms: float = Field(ge=0, le=120000, allow_inf_nan=False)
    counts: dict[Literal['disabled', 'standby_skip', 'no_candidate', 'candidate', 'disconnected', 'stale_frame', 'safety_hold'],
                 Annotated[int, Field(ge=1, le=65535, strict=True)]] = Field(min_length=1, max_length=7)
    reason: Literal['disabled', 'standby_skip', 'no_candidate', 'candidate', 'disconnected', 'stale_frame', 'safety_hold']
    counter_limit: Literal[65535]
    feedback_capacity: Literal[512]
    game: Literal['iracing', 'lmu']
    generation: int = Field(ge=0, le=2147483647, strict=True)
    selection_generation: int = Field(ge=0, le=2147483647, strict=True)


class RadioAttemptAck(BaseModel):
    """Queue removal with existing attempt evidence, never a delivery commit."""
    model_config = {'extra': 'forbid'}
    status: Literal['completed', 'interrupted', 'failed', 'muted', 'cancelled']
    playback: RadioPlaybackDiagnostics | None = None


class RenderedRadioAudio(BaseModel):
    """Bounded actual-media receipt; absent for clients without this contract."""
    model_config = {'extra': 'forbid'}
    spoken_text: str = Field(max_length=2000, strict=True)
    source: str | None = Field(default=None, max_length=64, pattern=r'^[A-Za-z0-9_-]{1,64}$', strict=True)
    numeric_audio_missing: bool | None = Field(default=None, strict=True)
    retained_parts: int = Field(ge=0, le=32, strict=True)


class RadioDeliveryEvent(BaseModel):
    event_id: str = Field(min_length=1, max_length=160)
    lap_delivery_key: str | None = Field(default=None, min_length=1, max_length=200, pattern=r'^[A-Za-z0-9:._-]+$')
    run_id: str = Field(default='', max_length=80)
    key: str = Field(default='', max_length=80)
    engineer: Literal['spotter', 'race', 'strategy', 'coach'] = 'spotter'
    status: Literal['started', 'completed', 'interrupted', 'failed', 'expired', 'cancelled', 'muted', 'observed']
    observation: RadioPathObservation | None = None
    reason: str = Field(default='', max_length=160)
    text: str = Field(default='', max_length=2000)
    session_time: float | None = Field(default=None, allow_inf_nan=False)
    lap_number: int | None = None
    distance_pct: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    at: float | None = Field(default=None, allow_inf_nan=False)
    dropped_parts: int = Field(default=0, ge=0, strict=True)
    diagnostics_dropped: int = Field(default=0, ge=0, strict=True)
    diagnostics_unconfirmed: int = Field(default=0, ge=0, strict=True)
    playback: RadioPlaybackDiagnostics | None = None
    rendered_audio: RenderedRadioAudio | None = None
    connection: SpotterConnectionDiagnostics | None = None
    waiting: RadioQueueDiagnostics | None = None
    button_request: ButtonRequestDiagnostics | None = None
    frontend_version: str | None = Field(default=None, max_length=64, pattern=r'^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?$')
    frontend_asset: str | None = Field(default=None, max_length=80, pattern=r'^main\.[a-fA-F0-9]{8,64}\.js$')
    backend_version: str | None = Field(default=None, max_length=64, pattern=r'^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?$')


class BanterObservation(BaseModel):
    candidate_id: str = Field(min_length=1, max_length=160)
    run_id: str = Field(min_length=1, max_length=80)
    session_time: float = Field(allow_inf_nan=False)
    audio_busy: bool | None = Field(default=None, strict=True)
    engineer_busy: bool | None = Field(default=None, strict=True)
    pending_audio: bool | None = Field(default=None, strict=True)
    muted: bool | None = Field(default=None, strict=True)


class RadioDeliveryBatch(BaseModel):
    events: list[RadioDeliveryEvent] = Field(max_length=64)
    banter: list[BanterObservation] = Field(default_factory=list, max_length=16)
    oval: list[BanterObservation] = Field(default_factory=list, max_length=16)


class BriefPlayback(BaseModel):
    rate: float = Field(ge=1, le=1.4, allow_inf_nan=False)
    spotterRate: float = Field(ge=1, le=1.4, allow_inf_nan=False)
    pitwallRate: float = Field(ge=1, le=1.4, allow_inf_nan=False)


class SpotterOptions(BaseModel):
    brief_playback: BriefPlayback | None = None
    voice: Literal['Fenrir', 'Algieba', 'Schedar', 'Aoede'] = 'Fenrir'
    custom_pack: str | None = Field(default=None,max_length=193,pattern=r'^[A-Za-z0-9][A-Za-z0-9._-]{0,95}@[A-Za-z0-9][A-Za-z0-9._-]{0,95}$')
    voice_packs: dict[str,str] | None = Field(default=None,max_length=4)
    formation_calls: int = Field(default=5, ge=0, le=8)
    repeat_seconds: float = Field(default=3, ge=1.5, le=8, allow_inf_nan=False)
    clear_delay: float = Field(default=.15, ge=.15, le=.5, allow_inf_nan=False)
    traffic_enabled: bool = True
    pit_box_enabled: bool = False
    alerts: dict[str, bool] | None = Field(default=None, max_length=80)
    wall_alerts: dict[str, bool] | None = Field(default=None, max_length=80)


def speech_region():
    # Chirp 3 Korean is generally available in the us/eu multi-regions.
    return os.getenv('IRACING_SPEECH_REGION', '').strip() or 'us'


def tts_voice():
    return os.getenv('IRACING_TTS_VOICE', '').strip() or DEFAULT_TTS_VOICE


def installed(module):
    try:
        return importlib.util.find_spec(module) is not None
    except (ModuleNotFoundError, ValueError):
        return False


class GoogleSpeech:
    def __init__(self):
        self.recognition_state = 'UNTESTED'
        self.synthesis_state = 'UNTESTED'
        # Channel and credential setup costs more than a short request; keep clients.
        self._clients, self._client_lock = {}, threading.Lock()

    def _client(self, key, factory):
        with self._client_lock:
            if key not in self._clients:
                self._clients[key] = factory()
            return self._clients[key]

    def _drop_client(self, key):
        with self._client_lock:
            self._clients.pop(key, None)

    def status(self):
        enabled = os.getenv('IRACING_AI_ENABLED', '1').lower() not in {'0', 'false', 'off'}
        return {'provider': 'Google Cloud', 'enabled': enabled,
                'recognition_installed': installed('google.cloud.speech_v2'),
                'synthesis_installed': installed('google.cloud.texttospeech'),
                'recognition_model': 'chirp_3', 'language': 'ko-KR',
                'region': speech_region(),
                'voice': tts_voice(),
                'credential_configured': bool(os.getenv('GOOGLE_APPLICATION_CREDENTIALS')),
                'connection_verified': self.recognition_state == 'SUCCESS',
                'recognition_state': self.recognition_state, 'synthesis_state': self.synthesis_state,
                'notice': '패키지·설정 상태입니다. 실제 권한과 연결은 음성 요청 시 확인합니다. 음성 인식·합성은 별도 과금됩니다.'}

    def recognize(self, encoded):
        if not self.status()['enabled']:
            raise ValueError('AI 서비스가 비활성화되어 있습니다. 텍스트 메모를 사용하세요.')
        if not self.status()['recognition_installed']:
            raise ValueError('음성 인식 패키지 설치 필요 · 음성코치_설치.bat를 실행하세요.')
        try:
            audio = base64.b64decode(encoded, validate=True)
            with wave.open(io.BytesIO(audio), 'rb') as wav:
                duration = wav.getnframes() / wav.getframerate()
                if wav.getnchannels() != 1 or wav.getsampwidth() != 2 or wav.getframerate() != 16000 or not .25 <= duration <= 45:
                    raise ValueError('16kHz 모노 음성을 0.25~45초 동안 녹음하세요.')
        except (ValueError, wave.Error, EOFError) as exc:
            raise ValueError('녹음 형식을 확인하세요. 16kHz 모노 WAV, 최대 45초입니다.') from exc
        from google.cloud import speech_v2
        from google.cloud.speech_v2.types import cloud_speech
        from google.api_core.client_options import ClientOptions
        region = speech_region()
        project = os.getenv('GCP_PROJECT_ID', '').strip()
        if not project:
            raise ValueError('Google Cloud 프로젝트가 설정되지 않았습니다. 설정 탭에서 키 파일을 등록하세요.')
        client = self._client(('speech', region), lambda: speech_v2.SpeechClient(
            client_options=ClientOptions(api_endpoint=f'{region}-speech.googleapis.com')))
        config = cloud_speech.RecognitionConfig(
            auto_decoding_config=cloud_speech.AutoDetectDecodingConfig(), language_codes=['ko-KR'], model='chirp_3',
            adaptation=cloud_speech.SpeechAdaptation(phrase_sets=[
                cloud_speech.SpeechAdaptation.AdaptationPhraseSet(inline_phrase_set=cloud_speech.PhraseSet(
                    phrases=[{'value': text} for text in VOCABULARY]))]))
        try:
            response = client.recognize(request=cloud_speech.RecognizeRequest(
                recognizer=f'projects/{project}/locations/{region}/recognizers/_', config=config, content=audio), timeout=25)
        except Exception:
            self._drop_client(('speech', region))  # a broken channel must not outlive this request
            raise
        self.recognition_state = 'SUCCESS'
        # Chirp 3 confidence values are not calibrated; never use them as a truth score.
        text = ' '.join(result.alternatives[0].transcript for result in response.results if result.alternatives).strip()
        if not text:
            raise ValueError('말을 인식하지 못했습니다. 다시 말하거나 텍스트 메모를 남겨주세요.')
        return text[:2000]

    def synthesize(self, text, role='coach', encoding='mp3'):
        if not self.status()['enabled'] or not self.status()['synthesis_installed']:
            raise ValueError('한국어 음성 합성 연결 필요 · 텍스트 답변은 저장되었습니다.')
        if len(text.encode('utf-8')) > 5000:
            raise ValueError('답변이 음성 합성 길이 제한을 넘었습니다. 전체 답변은 대화 기록에서 확인하세요.')
        text = spoken_form(text)
        from google.cloud import texttospeech
        client = self._client('tts', texttospeech.TextToSpeechClient)
        try:
            response = client.synthesize_speech(request={
                # Pause marks are only understood in the markup field (Chirp 3 HD).
                'input': texttospeech.SynthesisInput(markup=text) if '[pause' in text else texttospeech.SynthesisInput(text=text),
                'voice': texttospeech.VoiceSelectionParams(language_code='ko-KR', name=role_voice(role)),
                # Fragments are joined sample by sample, so they are requested uncompressed.
                'audio_config': (texttospeech.AudioConfig(audio_encoding=texttospeech.AudioEncoding.LINEAR16, sample_rate_hertz=24000)
                                 if encoding == 'wav' else texttospeech.AudioConfig(audio_encoding=texttospeech.AudioEncoding.MP3)),
            }, timeout=20)
        except Exception:
            self._drop_client('tts')
            raise
        self.synthesis_state = 'SUCCESS'
        return base64.b64encode(response.audio_content).decode('ascii')


def service_error(exc):
    if isinstance(exc, ValueError):
        return str(exc)
    name = type(exc).__name__
    message = str(exc).lower()
    if name in {'PermissionDenied', 'InvalidArgument', 'NotFound'} and 'region' in message and any(
            text in message for text in ('no longer generally available', 'not available', 'not supported')):
        return '현재 음성 인식 리전에서 한국어 Chirp 3를 사용할 수 없습니다. IRACING_SPEECH_REGION을 us 또는 eu로 설정하고 앱을 재시작하세요.'
    if name in {'PermissionDenied', 'Unauthenticated', 'DefaultCredentialsError'}:
        return 'Google 서비스 인증·권한 또는 API 활성화 상태를 확인하세요.'
    if name in {'ResourceExhausted', 'TooManyRequests'}:
        return 'Google 서비스 사용량 한도에 도달했습니다. 기록은 유지됩니다.'
    return '음성/AI 서비스 요청을 완료하지 못했습니다. 연결·모델 리전을 확인하거나 텍스트 메모를 사용하세요.'


class Utterance(BaseModel):
    capture_id: str | None = None
    text: str = Field(default='', max_length=2000)
    audio_base64: str = Field(default='', max_length=2_000_000)
    reply: bool = True
    speak: bool = True
    analysis_mode: Literal['measured', 'ai'] = 'measured'


class NoteEdit(BaseModel):
    text: str | None = Field(default=None, min_length=1, max_length=2000)
    filename: str | None = Field(default=None, max_length=500)
    lap_number: int | None = Field(default=None, ge=1)
    distance_pct: float | None = Field(default=None, ge=0, le=1)


class ReportAcknowledgement(BaseModel):
    audio_completed: bool = False


def _report_context(live):
    # Full context includes 20 s of history and the complete pit wall.
    # Build it only for a note that reached selection. Alternate data
    # providers retain their own consistency and connection contract.
    if getattr(live.context, '__func__', None) is LiveViews.context:
        return live.report_context()
    return live.context()


_REPORT_REQUEST_IDS = itertools.count(1)


class ReportRequest(BaseModel):
    deferred_report_ids: list[Annotated[str, Field(max_length=128, pattern=r'^[A-Za-z0-9:_-]+$')]] = Field(default_factory=list, max_length=32)
    alerts: dict[str, bool] | None = Field(default=None, max_length=80)
    level: str = Field(default='important', pattern='^(off|important|all)$')
    reserve_laps: float = Field(default=.5, ge=0, le=3, allow_inf_nan=False)
    pit_loss_s: float | None = Field(default=None, gt=0, le=600, allow_inf_nan=False)
    fuel_save_mode: Literal['off', 'finish', 'reserve'] = 'finish'
    plan_run: str | None = Field(default=None, max_length=64)
    pit_lap: int | None = Field(default=None, ge=1, le=2000)
    minimum_stops: int | None = Field(default=None, ge=0, le=20)
    pit_rule: Literal['UNKNOWN', 'CONCURRENT', 'SEQUENTIAL'] = 'UNKNOWN'
    hold_enabled: bool = True
    hold_lead_s: float = Field(default=HOLD_DEFAULT_S, ge=0, le=5, allow_inf_nan=False)
    speak: bool = True
    basic_spotter: bool = False


class AudioPreparation:
    """Synthesizes every engineer wording, with its numbers, before a drive.

    A few worker threads share one queue. Already cached clips cost nothing,
    so it can be started again after a stop or a failure.
    IRACING_AUDIO_WORKERS raises the thread count for a bulk fetch from the scripts (1-16, default 4).
    """
    WORKERS = max(1, min(16, int(os.getenv('IRACING_AUDIO_WORKERS', '4') or 4)))

    def __init__(self, cache):
        self.cache = cache
        self.lock = threading.Lock()
        self.threads = []
        self.stop_event = threading.Event()
        self.progress = {'state': 'IDLE', 'failed': 0, 'message': ''}
        self._items = None
        self._ready = (0., None)
        self._known, self._known_items = set(), None   # clips seen on disk for this list
        from audio_preparation_readiness import ReadinessScanner, default_items
        self.readiness = ReadinessScanner(cache, lambda: iter(self._items) if self._items is not None else default_items())
        self.closed = False
        self.starting = False
        self.shutdown_debt = []

    def items(self):
        if self._items is None:
            from public_audio_recovery import replacement
            from slip_audio import is_fixed as slip_fixed
            from local_question_audio import UNAVAILABLE
            packs = getattr(self.cache, 'custom_packs', None)
            # Approved prepared-only recordings stay out of paid bulk synthesis
            # and retries. They are installed through the voice assets instead.
            self._items = list(dict.fromkeys((role, replacement(role, text, packs))
                for role, text in radio_phrases.catalog() + fixed_catalog()
                if not slip_fixed(role, text) and (role, text) != UNAVAILABLE))
        return self._items

    def running(self):
        return self.starting or any(thread.is_alive() for thread in self.threads)

    def status(self):
        result = self.readiness.status()
        with self.lock:
            running = self.running()
            state = 'RUNNING' if running else result['state']
            if state != 'COMPLETE' and self.progress['state'] in ('FAILED', 'STOPPED'):
                state = self.progress['state']
            return {**result, 'state':state, 'preparation_running':running,
                    'failed':0 if state == 'COMPLETE' else self.progress['failed'],
                    'message':'' if state == 'COMPLETE' else self.progress['message'] or result['message'],
                    'shutdown_debt':[*result['shutdown_debt'], *self.shutdown_debt]}

    def start_readiness(self):
        """Runtime-owned start; status/construction never launch any worker."""
        return self.readiness.start()

    def invalidate_readiness(self):
        self._items = None
        self.readiness.invalidate()

    def close(self, timeout=1.):
        """Bounded independent joins; live handles remain owned on shutdown debt."""
        import sys
        primary = sys.exception()
        self.closed = True
        started = time.monotonic()
        errors = []
        try:
            self.stop()
        except BaseException as exc:
            errors.append(exc)
        try:
            self.readiness.close(timeout)
        except BaseException as exc:
            errors.append(exc)
        for thread in tuple(self.threads):
            try:
                if thread.ident is not None and thread is not threading.current_thread():
                    thread.join(max(0., timeout - (time.monotonic() - started)))
            except BaseException as exc:
                errors.append(exc)
        self.shutdown_debt = [t.name for t in self.threads if t.is_alive()]
        if self.starting:
            self.shutdown_debt.append('radio-audio-prepare-start')
        if errors:
            if primary is not None:
                for error in errors:
                    primary.add_note('Audio preparation cleanup: ' + repr(error))
            else:
                raise BaseExceptionGroup('Audio preparation cleanup failed', errors)
        debt = [*self.readiness.shutdown_debt, *self.shutdown_debt]
        return {'closed':not debt,'shutdown_debt':debt}

    def start(self):
        with self.lock:
            if self.closed or self.running():
                return
            self.stop_event.clear()
            self.progress = {'state': 'RUNNING', 'failed': 0, 'message': '', 'streak': 0}
            self.threads = [threading.Thread(target=self._prepare, name='radio-audio-prepare', daemon=True)]
            thread = self.threads[0]
            self.starting = True
        try:
            if not self.closed:
                thread.start()
        finally:
            with self.lock:
                self.starting = False

    def _prepare(self):
        # Explicit paid work has its own owned worker, separate from the census.
        try:
            pending = iter([item for item in self.items() if not self.stop_event.is_set() and not self.cache.cached(*item)])
            guard = threading.Lock()
            workers = [threading.Thread(target=self._work,args=(pending,guard),
                       name=f'radio-audio-prepare-{n}',daemon=True) for n in range(self.WORKERS)]
            # Register before acquisition. close() retains every live child.
            with self.lock:
                self.threads.extend(workers)
                if self.closed or self.stop_event.is_set():
                    return
            for worker in workers:
                if self.closed or self.stop_event.is_set():
                    break
                worker.start()
            for worker in workers:
                if worker.ident is not None:
                    worker.join()
            with self.lock:
                if self.progress['state'] == 'RUNNING':
                    self.progress.update(state='COMPLETE' if not self.progress['failed'] else 'FAILED',
                        message='' if not self.progress['failed'] else '일부 음성을 받지 못했습니다. 다시 준비하면 빠진 것만 받습니다.')
        except Exception as exc:
            self.stop_event.set()
            with self.lock:
                self.progress.update(state='FAILED',message=service_error(exc))
        finally:
            self.readiness.invalidate()

    def stop(self):
        self.stop_event.set()
        if self.progress['state'] == 'RUNNING':
            self.progress.update(state='STOPPED', message='준비를 멈췄습니다. 받은 음성은 그대로 사용합니다.')

    def join(self, timeout=None):
        for thread in tuple(self.threads):
            if thread.ident is not None:
                thread.join(timeout)

    def _work(self, pending, guard):
        while not self.stop_event.is_set():
            with guard:
                item = next(pending, None)
            if item is None:
                break
            for attempt in range(4):
                try:
                    self.cache.phrase(*item)
                    self.progress['streak'] = 0
                    break
                except Exception as exc:
                    if type(exc).__name__ in ('ResourceExhausted', 'TooManyRequests') and attempt < 3:
                        # Per-minute quota: wait it out instead of failing the batch.
                        if self.stop_event.wait(20):
                            return
                        continue
                    with guard:
                        self.progress['failed'] += 1
                        self.progress['streak'] += 1
                        logger.warning('Radio audio preparation failed (%s) for %r', type(exc).__name__, item[1])
                        if self.progress['streak'] >= 3 and self.progress['state'] == 'RUNNING':
                            # Credentials, quota or network: stop instead of failing thousands of requests.
                            message = service_error(exc)
                            if type(exc).__name__ in ('PermissionDenied', 'Unauthenticated', 'DefaultCredentialsError'):
                                message = ('Google 직접 합성에 필요한 인증·권한 또는 API 설정을 확인하지 못했습니다. '
                                           '스포터·피트월의 배포 음성은 Google 연결 없이 사용할 수 있습니다. '
                                           '설정 → 업데이트 → 빠진 음성 받기를 이용하세요. '
                                           '직접 합성을 사용할 때만 Google 키·권한과 Text-to-Speech API 설정을 확인하세요.')
                            self.progress.update(state='FAILED', message=message)
                            self.stop_event.set()
                    break
        with guard:
            if self.progress['state'] == 'RUNNING' and not any(t.is_alive() for t in self.threads if t is not threading.current_thread()):
                self.progress.update(state='COMPLETE' if not self.progress['failed'] else 'FAILED',
                                     message='' if not self.progress['failed'] else '일부 음성을 받지 못했습니다. 다시 준비하면 빠진 것만 받습니다.')


FEELING_SAVED = '말씀하신 느낌을 저장했습니다. 현재 측정값만으로 원인은 확정할 수 없습니다. 주행 후 해당 구간을 비교하거나 AI 원인 분석을 선택해 설명을 요청하세요.'


def control_question(text):
    """Asking what to do with ABS / TC / brake bias, not what the current value is."""
    upper = ''.join(text.upper().split())
    return (any(word in upper for word in ('ABS', '에이비에스', 'TC', '티씨', '트랙션', '바이어스', '브레이크밸런스', '비밸', 'BB', '비비'))
            and any(word in upper for word in ('추천', '바꿔', '바꿀', '어떻게', '올려', '내려', '올릴', '내릴', '조정', '조절', '괜찮', '적당', '맞아'))
            and not any(word in upper for word in ('얼마', '몇', '현재값', '지금값')))


class VoiceCoach:
    def __init__(self, live, store, ai_client=None, model='gemini-3.5-flash', speech=None):
        self.live, self.store, self.ai_client, self.model = live, store, ai_client, model
        self.speech = speech or GoogleSpeech()
        self.captures = OrderedDict()
        self.lock = threading.RLock()
        self.cloud_lock = asyncio.Lock()
        # Pit wall reports take turns among themselves only. A question holding the cloud lock no longer
        # holds them back when their clips are already on disk (see audio_on_disk).
        self.report_lock = asyncio.Lock()
        self.race_options = {'reserve_laps': .5, 'pit_loss_s': None}
        self.pending_report = None
        self.prepared_reports = []  # At most eight still-undelivered decisions, current run only.
        self.radio_audio = OrderedDict()
        self.fixed_audio = RadioAudioCache(self.speech, self.store.path.parent / 'radio_audio')
        from custom_voice_packs import CustomVoicePacks
        self.custom_packs = CustomVoicePacks(self.store.path.parent / 'custom_voice_packs',self.store.path.parent / 'short_radio')
        self.fixed_audio.custom_packs = self.custom_packs
        # These callbacks also run inside ingest. Never queue the reader behind
        # pack installation, validation or decoding. Both locks are reentrant.
        def live_probe(check, unavailable=False):
            def probe(*args):
                packs = self.custom_packs
                if not packs.lock.acquire(blocking=False):
                    return unavailable
                try:
                    if not packs.reviewed.lock.acquire(blocking=False):
                        return unavailable
                    try:
                        return check(*args)
                    finally:
                        packs.reviewed.lock.release()
                finally:
                    packs.lock.release()
            return probe

        self.live.radio.prepared_seconds = live_probe(self.prepared_race_seconds, None)
        self.live.setup_audio_ready = live_probe(lambda text: self.fixed_audio.cached('coach', text))
        self.live.brief_audio_ready = live_probe(lambda role, parts: bool(parts) and all(
            (not self.custom_packs.has_selection(role) or self.custom_packs.has(role, part))
            and self.fixed_audio.cached(role, part) for part in parts))
        self._brief_timing_lock = threading.Lock()
        self._brief_timings, self._brief_jobs = OrderedDict(), OrderedDict()
        self._brief_reader_running = False
        self._brief_reader_retry_at = 0.
        self._brief_reader_failures = 0
        self._brief_timing_revision = 0
        self._brief_selection_keys = {}
        self.live.radio.brief_audio_timing = self.brief_audio_timing
        self.live.radio.brief_audio_state = self.brief_audio_state
        self.live.radio.brief_audio_revision = lambda: self._brief_timing_revision
        self.live.radio.brief_audio_generation = self.brief_audio_generation
        # A busy pack is different from a missing clip for fuel strategy.
        self.live.finish_save_audio_ready = live_probe(self.finish_save_audio_ready, None)
        def driving_audio_ready(text):
            from precision_audio import is_fixed
            if self.custom_packs.has_selection('coach'):
                if self.custom_packs.has('coach', text):
                    return True
                if not (is_fixed('coach', text) and self.custom_packs.is_builtin(self.custom_packs.selections.get('coach'))):
                    return False
            return self.fixed_audio.cached('coach', text)
        self.live.driving_audio_ready = live_probe(driving_audio_ready)
        self._report_notes = (None, [])
        self.audio_preparation = AudioPreparation(RadioAudioCache(self.speech,self.fixed_audio.directory))
        self.fixed_audio.readiness_failure = self.audio_preparation.readiness.invalidate

    def brief_audio_generation(self, role):
        # configure() replaces these dictionaries. No pack lock or disk I/O is
        # allowed here: this is also called under the live telemetry lock.
        selections, loaded = self.custom_packs.selections, self.custom_packs.loaded
        selected = selections.get(role)
        entry = loaded.get(selected)
        manifest = entry[0] if entry else {}
        style = manifest.get('radioStyle') or {}
        key = (role_voice(role), selected, manifest.get('packId'), manifest.get('version'),
               tuple(manifest.get('targets') or ()), style.get('length'), style.get('voice'))
        with self._brief_timing_lock:
            previous = self._brief_selection_keys.get(role)
            if (previous is None or previous[0] != key
                    or previous[2] is not selections or previous[3] is not loaded or previous[4] is not entry):
                # Keep strong references so CPython cannot recycle a dictionary
                # identity while this generation is still considered current.
                previous = (key, uuid.uuid4().hex, selections, loaded, entry)
                self._brief_selection_keys[role] = previous
            return previous[1]

    def brief_audio_timing(self, role, parts):
        return self.brief_audio_state(role, parts)['timing']

    def brief_audio_state(self, role, parts):
        """Per-sentence metadata; pending is distinct from a measured cache miss."""
        if not parts or len(parts) > 32 or any(not isinstance(p, str) or not p for p in parts):
            return {'timing': None, 'pending': False}
        generation = self.brief_audio_generation(role)
        now = time.monotonic()
        with self._brief_timing_lock:
            measured, pending = [], False
            for part in parts:
                key = (generation, role, part)
                cached = self._brief_timings.get(key)
                age = now - cached[0] if cached is not None else math.inf
                refresh = 30. if cached is not None and cached[1] is not None else 2.
                if (age > refresh or age < 0) and key not in self._brief_jobs and len(self._brief_jobs) < 64:
                    self._brief_jobs[key] = None
                value = cached[1] if cached is not None and 0 <= age <= (60. if cached[1] is not None else 2.) else None
                measured.append(value)
                pending |= value is None and key in self._brief_jobs
            if self._brief_jobs and not self._brief_reader_running and now >= self._brief_reader_retry_at:
                self._brief_reader_running = True
                try:
                    threading.Thread(target=self._read_brief_timings, name='brief-prepared-timing', daemon=True).start()
                except (RuntimeError, OSError):
                    self._brief_reader_running = False
                    self._brief_reader_retry_at = now + 2.
                    self._brief_reader_failures = min(255, self._brief_reader_failures + 1)
                    if self._brief_reader_failures == 1:
                        logger.warning('Prepared briefing reader could not start; retrying on a later opportunity')
            if any(value is None for value in measured):
                return {'timing': None, 'pending': pending}
            seconds = [value['duration_s'] for value in measured]
            return {'pending': False, 'timing': dict(version=1, basis='selected_audio_bytes',
                duration_s=round(sum(seconds), 6), part_seconds=seconds,
                part_sha256=[value['part_sha256'][0] for value in measured], selection_generation=generation)}

    def _read_brief_timings(self):
        while True:
            with self._brief_timing_lock:
                if not self._brief_jobs:
                    self._brief_reader_running = False
                    return
                key = next(iter(self._brief_jobs))
            generation, role, sentence = key
            result = None
            try:
                if generation == self.brief_audio_generation(role):
                    item = {'key': 'straight_brief', 'engineer': role}
                    reader = self.minimum_prepared_reader(item)
                    result = prepared_audio_timing(reader(role, sentence))
                    if result is not None:
                        result = {**result, 'selection_generation': generation}
                if generation != self.brief_audio_generation(role):
                    result = None
            except Exception:
                # Unreadable, missing and unknown-duration clips are all ineligible.
                result = None
            with self._brief_timing_lock:
                self._brief_jobs.pop(key, None)
                self._brief_timings[key] = (time.monotonic(), result)
                self._brief_timings.move_to_end(key)
                while len(self._brief_timings) > 128:
                    self._brief_timings.popitem(last=False)
                self._brief_timing_revision += 1

    def prepared_race_seconds(self, role, normal, short):
        from race_strategy_clips import prepared_seconds
        from slip_audio import is_fixed
        from driving_phrases import VARIANTS as driving_phrases
        item=selected_race_event({'engineer':role,'speech_text':normal,'race_short_text':short},self.custom_packs)
        driving = role == 'coach' and any(item['speech_text'] in choices for choices in driving_phrases.values())
        if is_fixed(role, item['speech_text']) or driving:
            # The driving catalog maps the source sentence to the selected
            # short/private recording. Measure those exact bytes, not the
            # source text's estimated speaking time or another voice's clip.
            # A private or short pack missing its sentence cannot borrow the
            # normal public recording to make this candidate eligible.
            if driving and self.custom_packs.has_selection(role) and not self.custom_packs.has(role,item['speech_text']):
                return None
            try:
                return _prepared_clip_seconds(self.fixed_audio.read_prepared(role, item['speech_text']))
            except (OSError, RuntimeError, ValueError):
                return None
        if self.custom_packs.has_selection(role) and not self.custom_packs.is_builtin(self.custom_packs.selections.get(role)):
            return None
        return prepared_seconds(self.fixed_audio.directory,role,item['speech_text'],self.custom_packs)

    def report_notes(self):
        # Polled every couple of seconds; reread only after the store changed.
        revision = self.store.revision
        if self._report_notes[0] != revision:
            notes = (self.store.reminder_notes() if isinstance(self.store, VoiceNoteStore)
                     else self.store.list(100))
            self._report_notes = (revision, notes)
        return self._report_notes[1]

    def synthesize_answer(self, text, role='coach'):
        # Bounded memory only: private questions/replies never go to disk.
        key = (role_voice(role), text)
        if key not in self.radio_audio:
            audio = self.speech.synthesize(text) if role == 'coach' else self.speech.synthesize(text, role=role)
            self.radio_audio[key] = audio
            while len(self.radio_audio) > 64:
                self.radio_audio.popitem(last=False)
        self.radio_audio.move_to_end(key)
        return self.radio_audio[key]

    def capture(self, hotkey_serial=None):
        context = None
        if hotkey_serial is not None:
            for event in self.live.hotkey_state(after=max(0, hotkey_serial - 1))['hotkey_events']:
                if event['serial'] == hotkey_serial and event['down']:
                    context = event['context']
        context = context or self.live.context()
        identifier = str(uuid.uuid4())
        with self.lock:
            self.captures[identifier] = {'context': context, 'expires': time.time() + 120}
            while len(self.captures) > 64:
                self.captures.popitem(last=False)
        return {'capture_id': identifier, 'context': {k: v for k, v in context.items() if k != 'recent'}}

    def capture_context(self, identifier):
        if not identifier:
            return self.live.context()
        with self.lock:
            capture = self.captures.get(identifier)
            if capture is None or capture['expires'] < time.time():
                raise ValueError('녹음 시작 위치의 유효 시간이 지났습니다. 다시 녹음하거나 텍스트 메모를 남겨주세요.')
            return capture['context']

    def answer(self, text, context, note_id=None, allow_ai=False):
        facts = live_facts(context if context.get('connected') else {})
        if not context.get('connected') and not (allow_ai and self.ai_client is not None and general_question(text)):
            return '실시간 차량 연결이 없어 현재 상태는 확인할 수 없습니다. 메모를 저장했으니 주행 후 파일과 코너를 연결하세요.', 'LOCAL'
        role = context.get('engineer', 'coach')
        # How the corner or lap just driven went is a measured comparison with the
        # driver's own best. The AI mode gets the same facts to explain, not to guess.
        corner_view = context.get('corner_coach') if context.get('connected') else None
        review_kind = review_question(text)
        review = corner_answer(corner_view) if review_kind == 'corner' else lap_answer(corner_view) if review_kind == 'lap' else None
        exit_view = (context.get('controls') or {}).get('tc_exit')
        exit_question = ''.join(text.upper().split()).rstrip('?!.')
        if exit_question in (
                'TC비교해줘', '티씨비교해줘', 'TC비교결과', '티씨비교결과', '탈출속도어때', '방금탈출어땠어'):
            if not exit_view:
                return '지금 확인할 수 있는 코너 탈출 관측이 없습니다.', 'MEASURED'
            if '비교' in exit_question and not exit_view['comparison']:
                return '아직 같은 코너에서 비교할 티씨 설정별 세 쌍이 모이지 않았습니다.', 'MEASURED'
            return exit_view['answer_text'], 'MEASURED'
        if context.get('connected') and control_question(text):
            return control_answer(context.get('controls'), text), 'MEASURED'
        if review:
            if allow_ai and self.ai_client is not None:
                return self.ai_answer(text, context, note_id)
            return review, 'MEASURED'
        from voice_intent_guards import handling_statement
        if handling_statement(text):
            return self.ai_answer(text, context, note_id) if allow_ai and self.ai_client is not None else (FEELING_SAVED, 'LOCAL')
        if role == 'race':
            snapshot = context.get('snapshot') or {}
            if any(w in ''.join(text.split()) for w in ('데미지', '대미지', '손상')):
                return damage_answer(snapshot, game=context.get('game')), 'MEASURED'
            radio = context.get('radio') or {}
            history = radio.get('history') or []
            latest_key = history[0]['key'] if history else None
            compact = ''.join(text.split())
            if any(w in compact for w in ('랩타임', '랩기록')) or latest_key in ('lap_time', 'personal_best', 'pace_detail') and any(w in compact for w in ('왜', '자세히', '그건')):
                from race_radio import duration
                last = number(snapshot.get('lap_last_s'))
                previous = [lap['time'] for lap in radio.get('recent_laps', []) if lap['lap'] != snapshot.get('lap_completed')]
                parts = [f'직전 랩은 {duration(last)}입니다.' if last and last > 0 else '완료된 직전 랩 기록이 아직 없습니다.']
                if last and len(previous) >= 2:
                    import statistics
                    delta = last - statistics.median(previous)
                    parts.append(f'이전 깨끗한 {len(previous)}랩 중앙 기록과 비교하면 {abs(delta):.2f}초 {"느립니다" if delta > 0 else "빠릅니다"}.')
                lap_review = (corner_view or {}).get('last_lap')
                if lap_review and lap_review.get('lap') == snapshot.get('lap_completed'):
                    parts.append(lap_answer(corner_view))
                    parts.append('연료나 트래픽에 따른 차이는 분리하지 않은 비교입니다.')
                else:
                    parts.append('현재 자료만으로 어느 코너가 원인인지, 연료나 트래픽 영향인지 분리할 수 없습니다. 주행 후 IBT 코너 비교에서 감속 위치와 탈출 가속을 확인하겠습니다.')
                return ' '.join(parts), 'MEASURED'
            if any(w in compact for w in ('수리', '패널티', '경고', '고장', '수온', '유온', '오일압력')) or latest_key in ('repair', 'black', 'mandatory_repair'):
                flags = int(number(snapshot.get('session_flags')) or 0)
                parts = []
                if flags & 0x10000:
                    parts.append('블랙 플래그가 표시됐습니다. 패널티 유형과 이행 시간은 현재 채널로 확인되지 않으므로 게임에 표시된 지시를 그대로 따라야 합니다.')
                if flags & 0x100000:
                    parts.append('레드 닷입니다. 차량 수리 지시 확인.' if snapshot.get('on_pit_road') is True
                                 else '레드 닷이 표시됐습니다. 피트 진입과 필수 수리를 준비하세요.')
                for key, label in [('pit_repair_left_s', '필수 수리'), ('pit_optional_repair_left_s', '선택 수리')]:
                    seconds = number(snapshot.get(key))
                    if snapshot.get('on_pit_road') and seconds is not None and seconds >= 0:
                        parts.append(f'{label} 남은 시간 표시는 {seconds:.0f}초입니다.')
                warnings = int(number(snapshot.get('engine_warnings')) or 0)
                labels = [label for bit, label in [(1, '냉각수 온도'), (2, '연료 압력'), (4, '오일 압력'), (0x40, '오일 온도'), (0x80, '필수 수리'), (0x100, '선택 수리')] if warnings & bit]
                if labels:
                    parts.append('현재 ' + ', '.join(labels) + ' 경고가 켜져 있습니다.')
                parts.append('이 신호만으로 손상 부위나 고장 원인을 단정할 수 없습니다. 계기판과 게임의 작업 지시를 확인하세요.')
                return ' '.join(parts), 'MEASURED'
        if role == 'spotter':
            snapshot = context.get('snapshot') or {}
            from race_radio import duration
            if any(w in text for w in ('브리핑', '경기 전', '경기전')):
                return (context.get('radio') or {}).get('briefing') or '경기 브리핑 데이터를 아직 읽지 못했습니다.', 'MEASURED'
            if any(w in text for w in ('랩타임', '랩 타임', '랩 기록', '랩기록')):
                key = 'lap_best_s' if any(w in text for w in ('최고', '베스트', '가장 빠른')) else 'lap_last_s'
                value = duration(snapshot.get(key))
                return (f'{"이번 세션 최고" if key == "lap_best_s" else "직전 랩"} 기록은 {value}입니다.' if value else '완주 랩타임을 아직 읽지 못했습니다.'), 'MEASURED'
            if '피트' in text:
                limit = (context.get('radio') or {}).get('pit_speed_limit_kph')
                return (f'피트 제한속도는 {limit:g}킬로미터입니다.' if limit is not None else '피트 제한속도 데이터를 읽지 못했습니다. 게임의 표시를 확인하세요.'), 'MEASURED'
            if any(w in text for w in ('순위', '몇 등', '몇등')):
                position = number(snapshot.get('position_confirmed')) if 'position_confirmed' in snapshot else number(snapshot.get('class_position'))
                return (f'현재 클래스 {int(position)}위입니다.' if position and position > 0 else '현재 클래스 순위는 확인 중입니다.'), 'MEASURED'
            raw = snapshot.get('car_left_right')
            from spotter import PHRASES, STATE_KEYS
            return (PHRASES[STATE_KEYS[raw]] if raw in STATE_KEYS else '현재 차량 겹침이 없다는 표시입니다.' if raw == 1 else '좌우 차량 데이터를 읽지 못했습니다.'), 'MEASURED'
        if role in ('race', 'strategy') and context.get('pit_wall', {}).get('active'):
            # Questions use the race facts frozen at capture, not later SDK data.
            return measured_answer(role, text, context['pit_wall']), 'MEASURED'
        if role == 'race' or role == 'strategy' and any(w in text for w in ('피트', '급유', '끝까지', '완주', '전략')):
            return measured_answer(role, text, context.get('pit_wall') or {'active': False}), 'LOCAL'
        if fuel_range_question(text):
            use, fuel = number(facts['fuel_l_per_lap']), number(facts['fuel_l'])
            if use is not None and use > 0 and fuel is not None:
                return f"최근 깨끗한 완주 {facts['fuel_observed_laps']}랩 기준으로 약 {math.floor(fuel / use)}랩분입니다. 여유 연료는 포함하지 않은 추정이며 주행에 따라 달라집니다.", 'MEASURED'
            return '아직 깨끗한 완주랩의 연료 소비 기록이 없어 남은 랩수를 계산할 수 없습니다.', 'LOCAL'
        if '연료' in text and not any(word in text for word in ('바퀴', '랩', '얼마나', '갈 수')):
            return (f"현재 연료는 {facts['fuel_l']:.1f}리터입니다." if number(facts['fuel_l']) is not None else '이 차량에서 현재 연료 값을 읽지 못했습니다.'), 'MEASURED'
        for words, key, label in [(['바이어스'], 'brake_bias', '브레이크 바이어스'), (['ABS', '에이비에스'], 'abs_setting', 'ABS'),
                                  (['TC', '티씨', '트랙션'], 'tc_setting', 'TC')]:
            if any(word in text.upper() for word in words) and any(word in text for word in ('얼마', '몇', '현재', '지금 값')):
                value = number(facts[key])
                return (f'현재 {label} 표시값은 {value:g}입니다. 값의 방향은 차량별로 다릅니다.' if value is not None else f'현재 {label} 채널이 없어 측정할 수 없습니다.'), 'MEASURED'
        if '속도' in text and any(word in text for word in ('현재', '지금', '얼마', '몇')):
            value = number(facts['speed_kph'])
            return (f'현재 속도는 {value:g}킬로미터입니다.' if value is not None else '현재 속도 채널을 읽지 못했습니다.'), 'MEASURED'
        if lap_review_question(text):
            return ('현재는 최근 약 20초의 주행만 보고 있어 이전 랩 전체에서 무엇을 고쳐야 하는지는 아직 판단할 수 없습니다. '
                    '주행 후 IBT 분석에서 기준 랩과 브레이크를 놓는 과정, 코너의 최저속도, 가속을 시작한 위치를 비교하겠습니다. '
                    '먼저 시간 손실이 큰 코너 하나를 골라 어떤 입력이 달랐는지 확인하고, 다음 주행에서는 그 입력 하나만 바꿔 '
                    '같은 코너가 더 편해지는지 확인하는 순서가 좋습니다.'), 'LOCAL'
        if not allow_ai:
            return FEELING_SAVED, 'LOCAL'
        if self.ai_client is None:
            return 'AI 분석 연결을 사용할 수 없습니다. 느낌을 저장했으니 주행 후 해당 구간의 속도와 입력을 비교하세요.', 'LOCAL'
        return self.ai_answer(text, context, note_id)

    def ai_answer(self, text, context, note_id=None):
        facts = live_facts(context if context.get('connected') else {})
        instructions = coaching_instructions(text)
        prompt = json.dumps({
            'driver_statement': text, 'connected': context.get('connected', False),
            'facts': facts, 'identity': context.get('identity'),
            'recent_observations': recent_observations(context),
            'lap_corner_comparison': corner_facts(context),
            'conversation_history': recent_conversation(self.store, context, note_id),
            'recent': columnar(compact_recent(context)),
        }, ensure_ascii=False)
        for token_limit in (1024, 2048):
            config = {'temperature': .1, 'max_output_tokens': token_limit, 'system_instruction': instructions, 'http_options': {'timeout': 20000}}
            # Thinking counts against the output budget and costs seconds. Short driving replies
            # do not need it. 2.5 and 3.5 Flash accept a budget of zero; 3.8 Flash ignores it
            # (and then takes 3 to 11 s), which is why it is not the model for spoken answers.
            if any(name in self.model for name in NO_THINKING_MODELS):
                config['thinking_config'] = {'thinking_budget': 0}
            response = self.ai_client.models.generate_content(model=self.model, contents=prompt, config=config)
            candidates = response.candidates or []
            raw_reason = candidates[0].finish_reason if candidates else None
            reason = getattr(raw_reason, 'name', raw_reason)
            if reason == 'MAX_TOKENS':
                logger.warning('Voice answer incomplete: model=%s finish=%s output_limit=%d', self.model, reason, token_limit)
                continue
            if reason and reason != 'STOP':
                raise ValueError('AI 답변이 정상적으로 완료되지 않았습니다. 질문과 위치는 저장되었습니다. 잠시 후 다시 질문하세요.')
            answer = (response.text or '').strip()
            if not answer:
                raise ValueError('AI 답변이 비어 있습니다. 메모는 저장되었습니다.')
            usage = getattr(response, 'usage_metadata', None)
            logger.info('Voice answer tokens: prompt=%s cached=%s output=%s', getattr(usage, 'prompt_token_count', None),
                        getattr(usage, 'cached_content_token_count', None), getattr(usage, 'candidates_token_count', None))
            return answer, 'VERTEX_AI'
        raise ValueError('AI 답변이 길이 제한으로 중단되었습니다. 질문과 위치는 저장되었습니다. 질문을 짧게 나누어 다시 말해주세요.')

    async def utterance(self, payload):
        # One user turn at a time; retries of a capture return its existing note.
        async with self.cloud_lock:
            if not self.store.available:
                raise HTTPException(status_code=503, detail='대화 기록 DB를 사용할 수 없습니다. 저장 경로를 확인하세요.')
            existing = self.store.get(payload.capture_id) if payload.capture_id else None
            if existing:
                return {'note': public_note(existing), 'audio_base64': None, 'reused': True}
            try:
                context = self.capture_context(payload.capture_id)
                text = payload.text.strip()
                source = 'TEXT'
                if not text:
                    if not payload.audio_base64:
                        raise ValueError('질문이나 메모를 입력하세요.')
                    text = await asyncio.to_thread(self.speech.recognize, payload.audio_base64)
                    source = 'VOICE'
                    notify_recognition(self, text, context)
                history = recent_conversation(self.store, context)
                snapshot = context.get('snapshot') or {}
                # A short follow-up may address an unsolicited engineer report.
                for previous in self.store.list(10):
                    old = previous.get('context', {}).get('snapshot') or {}
                    if (context.get('connected') and old.get('run_id') == snapshot.get('run_id')
                            and number(old.get('session_time')) is not None
                            and 0 <= snapshot['session_time'] - old['session_time'] <= 180):
                        history = [*history, {'engineer': previous.get('context', {}).get('engineer', 'coach')}]
                        break
                role = choose_role(text, history)
                radio_history = (context.get('radio') or {}).get('history') or []
                if radio_history and any(w in ''.join(text.split()) for w in ('왜그래', '그건', '더자세히', '자세히설명')):
                    latest_radio = radio_history[0]
                    if 0 <= context.get('captured_at', 0) - latest_radio['at'] <= 120:
                        role = latest_radio['engineer']
                        if role == 'spotter':
                            role = 'strategy' if latest_radio['key'] == 'fuel_low' else 'coach' if latest_radio['key'] == 'incident' else 'race'
                if fuel_range_question(text):
                    role = 'strategy'
                if review_question(text):
                    role = 'coach'
                from voice_intent_guards import handling_statement, VERSION as LEGACY_ROUTING_VERSION
                if handling_statement(text):
                    role = 'coach'
                context = {**context, 'engineer': role, 'analysis_mode': payload.analysis_mode,
                           'legacy_routing_version': LEGACY_ROUTING_VERSION,
                           'backend_version': getattr(self, 'app_version', None)}
            except Exception as exc:
                if payload.audio_base64 and not payload.text:
                    self.speech.recognition_state = 'FAILED'
                detail = service_error(exc)
                logger.warning('Voice recognition/capture failed (%s): %s', type(exc).__name__, detail)
                if payload.audio_base64 and not payload.text:
                    detail += ' 인식되지 않은 음성은 대화 기록으로 저장되지 않았습니다.'
                raise HTTPException(status_code=422, detail=detail) from exc
            note = await asyncio.to_thread(self.store.save, text, context, source, payload.capture_id)
            audio, warning, ack, parts = None, '', None, None
            # A common measured question is answered at once from prepared sentences.
            instant = instant_answer(text, context, self.live) if payload.reply else None
            if instant:
                role = instant[0]
            if payload.reply:
                try:
                    answer, answer_source = ((' '.join(instant[1]), 'MEASURED') if instant else
                                             await asyncio.to_thread(self.answer, text, context, note['id'], payload.analysis_mode == 'ai'))
                    note = await asyncio.to_thread(self.store.update, note['id'], reply=answer, reply_source=answer_source)
                except Exception as exc:
                    warning = service_error(exc)
                    logger.warning('Voice answer failed (%s): %s', type(exc).__name__, warning)
                    note = await asyncio.to_thread(self.store.update, note['id'], reply='메모를 저장했습니다. 주행 후 분석에서 다시 확인하세요.', reply_source='LOCAL', service_error=warning)
                if payload.speak and note.get('reply') and note['reply'] != FEELING_SAVED:
                    try:
                        if instant:
                            parts = [await asyncio.to_thread(self.fixed_audio.phrase, role, sentence) for sentence in instant[1]]
                            audio = parts[0]
                        else:
                            audio = await asyncio.to_thread(self.synthesize_answer, note['reply'], role)
                    except Exception as exc:
                        self.speech.synthesis_state = 'FAILED'
                        warning = service_error(exc)
                        note = await asyncio.to_thread(self.store.update, note['id'], service_error=warning)
            if payload.speak and audio is None and not warning and (not payload.reply or note.get('reply') == FEELING_SAVED):
                # A remark was only recorded: acknowledge it like a pit wall would, in a word or two.
                ack = random.choice(ACKS)
                try:
                    audio = await asyncio.to_thread(self.fixed_audio.phrase, role if role in ROLES else 'coach', ack)
                except Exception as exc:
                    ack, warning = None, service_error(exc)
            reply = {'note': public_note(note), 'audio_base64': audio, 'audio_parts': parts, 'warning': warning, 'audio_stored': False, 'ack': ack}
            wall = context.get('pit_wall') or {}
            if (audio and not ack and not instant and role == 'strategy' and note.get('reply_source') == 'MEASURED'
                    and wall.get('fuel_quantity_status') == 'CURRENT' and not wall.get('finish_provisional')
                    and (purpose := strategy_question(text)) in ('add', 'advice', 'saving')):
                guard = fuel_answer_guard(context, purpose)
                latest = await asyncio.to_thread(self.live.context, include_recent=False)
                if fuel_answer_current(guard, latest):
                    reply['fuel_guard'] = guard
                else:
                    reply.update(audio_base64=None, audio_parts=None, warning='주행 상태가 바뀌었습니다. 현재 급유량을 다시 확인하세요.')
            return reply

    def prepared_lap_fallback(self, item):
        """Missing lap numbers stay screen-only; fixed update clips are misleading."""
        return None

    def audio_on_disk(self, item, optional_parts=True):
        """Whether the mandatory audio is cached and can play during a cloud question.

        Multipart calls keep their first sentence; missing later sentences may be omitted.
        """
        item = selected_race_event(item, getattr(self, 'custom_packs', None))
        cache, role = self.fixed_audio, item.get('engineer')
        if item.get('control_attempt') or item.get('key') in ('control_tc_wheelspin','control_tc_exit','control_bias_corner','control_abs_wet_map'):
            return all(self.live.driving_audio_ready(part) for part in item.get('speech_parts') or [item['speech_text']])
        if item.get('prepared_only') and item.get('key','').startswith('learned_') and item.get('speech_text'):
            # Voice selection can change while an observed recommendation is queued.
            return self.live.driving_audio_ready(item['speech_text'])
        packs = getattr(self, 'custom_packs', None)
        if (item.get('prepared_only') and item.get('key') in ('fuel_critical', 'pit_fuel_plan')
                and packs is not None and packs.has_selection(role)):
            sentences = item.get('speech_parts') or [item.get('speech_text')]
            if optional_parts:
                sentences = sentences[:1]
            return all(sentence and packs.has(role, sentence) for sentence in sentences)
        if item.get('speech_parts'):
            sentences = item['speech_parts'][:1] if optional_parts else item['speech_parts']
            return all(cache.cached(role, sentence) for sentence in sentences)
        if item.get('speech_text'):
            return cache.cached(role, item['speech_text'])
        if item.get('speech_key'):
            base, _, index = item['speech_key'].partition('#')
            try:
                return cache.cached(FIXED_CALLS[base][0], fixed_texts(base)[int(index or 0)])
            except (KeyError, IndexError, ValueError):
                return False
        return False

    def prepared_report_ready(self, item):
        item = selected_race_event(item, getattr(self, 'custom_packs', None))
        if not item.get('prepared_only') or self.audio_on_disk(item, optional_parts=False):
            return True
        specs = item.get('speech_specs') or []
        return (item['key'] == 'fuel_critical' and bool(item.get('speech_parts')) and bool(specs)
                and specs[0][1] in ('box_now', 'box_end_of_lap') and self.audio_on_disk(item))

    def finish_save_audio_ready(self, percent):
        _, role, normal, short = RACE_CALLS[f'finish_save_{percent}']
        return self.audio_on_disk({'engineer': role, 'speech_text': normal, 'race_short_text': short})

    def radio_audio_mode(self, item):
        """(can bypass the cloud lock, omit cold optional clips).

        An idle cloud still prepares first-use optional sentences. During a question,
        a cached first sentence goes out immediately with whichever later clips exist.
        """
        if is_lap_radio(item):
            return LapRadioAudio(self, item).ready(), True
        if item.get('key') == 'straight_brief' or item.get('immediate') or item.get('deferred_lap'):
            role = item.get('engineer', 'spotter')
            parts = item.get('speech_parts') or [item.get('speech_text')]
            required = parts if item.get('key') == 'straight_brief' else parts[:1]
            if self.custom_packs.has_selection(role) and not all(self.custom_packs.has(role, part) for part in required):
                return False, True
            if item.get('key') == 'straight_brief':
                return self.audio_on_disk(item, optional_parts=False), True
        on_disk = self.audio_on_disk(item)
        if item.get('immediate') or item.get('group') == 'race_plan':
            return on_disk, True
        if self.custom_packs.has_selection(item.get('engineer','spotter')):
            return on_disk, True
        cached_only = on_disk and self.cloud_lock.locked()
        if on_disk and item.get('speech_parts') and not cached_only:
            on_disk = all(self.fixed_audio.cached(item['engineer'], text) for text in item['speech_parts'][1:])
        return on_disk, cached_only

    def minimum_prepared_reader(self, item, selected_pack=None):
        role = item.get('engineer', 'spotter')
        if is_lap_radio(item):
            source = LapRadioAudio(self, item)
            def read_lap(role, text):
                if role != source.role or (selected_pack is not None and source.selected != selected_pack):
                    raise ValueError('Voice selection changed during preparation')
                source.require_current()
                if not source.ready():
                    raise FileNotFoundError('Prepared lap audio is missing')
                return source.rendition(source.parts.index(text))['audio_base64']
            return read_lap
        strict = item.get('key') == 'straight_brief' or item.get('immediate') or item.get('deferred_lap')
        if strict and self.custom_packs.has_selection(role):
            # Read the selected pack under its own lock; never fall through to
            # public cache bytes if has() became false after preflight.
            expected = selected_pack if selected_pack is not None else self.custom_packs.selections.get(role)
            def read(role, text):
                with self.custom_packs.lock:
                    if self.custom_packs.selections.get(role) != expected:
                        raise ValueError('Voice selection changed during preparation')
                    return self.custom_packs.audio(role, text)
            return read
        return self.fixed_audio.read_prepared

    async def radio_audio_parts(self, item, cached_only=False, selected_pack=None, current=None):
        parts, spoken, bindings, dropped = [], [], [], 0
        for index, sentence in enumerate(item['speech_parts']):
            if index and cached_only and item.get('key') != 'straight_brief' and not await asyncio.to_thread(self.fixed_audio.cached, item['engineer'], sentence):
                dropped += 1
                continue
            try:
                strict = item.get('key') == 'straight_brief' or item.get('immediate') or item.get('deferred_lap')
                rendition = await asyncio.to_thread(self.fixed_audio.rendition, item['engineer'], sentence,
                    prepared_only=bool(item.get('immediate') or item.get('prepared_only')), require_selected=bool(strict))
                if current is not None and not await asyncio.to_thread(current):
                    raise ValueError('안내 상황 또는 목소리가 변경되었습니다.')
                parts.append(rendition['audio_base64'])
                spoken.append(rendition['spoken_text'])
                bindings.append(rendition_receipt(rendition))
            except Exception:
                if current is not None and not await asyncio.to_thread(current):
                    raise
                if not index or item.get('key') == 'straight_brief':
                    raise
                dropped += 1
        return parts, dropped, spoken, bindings

    def _decision_context(self, context, payload, finish_ready=None):
        radio = self.live.radio
        result = dict(context, blue_enabled=payload.basic_spotter and radio.allows('blue'),
                      class_approach_enabled=payload.basic_spotter and radio.traffic_enabled
                      and radio.allows('traffic_faster_behind'))
        if payload.speak:
            result['finish_save_audio_ready'] = finish_ready or self.finish_save_audio_ready
            result['prepared_fuel'] = True
        return result

    def available_reports(self, candidates, payload, run_id, session_time=None):
        """A client can defer delivery without marking the decision as heard."""
        candidates = [c for c in candidates if not c.get('class_notice')
                      or not self.live.radio.class_notice_recent(*c['class_notice'], session_time)]
        excluded = set(payload.deferred_report_ids)
        if not excluded:
            return candidates
        # Entries are immutable after preparation. Snapshot the list without
        # taking self.lock under live.lock (acknowledgement takes them in reverse).
        deferred = [p['decision'] for p in tuple(self.prepared_reports) if p['run_id'] == run_id
                    and str(p['response']['note']['id']) in excluded]
        return [c for c in candidates if not any(c['key'] == d['key'] and c['token'] == d['token']
                                                and c['text'] == d['text'] for d in deferred)]

    def report_selection(self, role, speak=True):
        if not speak:
            return (None, None, None, False)
        packs = getattr(self, 'custom_packs', None)
        return (getattr(packs, 'generation', 0), packs.selections.get(role) if packs else None,
                role_voice(role), bool(speak))

    def report_is_current(self, pending, *, context=None, view=None):
        """Recheck the original owner/event/binding; never regenerate a decision."""
        with self.live.lock:
            if context is None:
                context = _report_context(self.live)
            snapshot = context.get('snapshot')
            engineer = pending['engineer_owner']
            if (not context.get('connected') or snapshot is None or self.live.pit_wall is not engineer
                    or snapshot.get('run_id') != pending['run_id']
                    or not 0 <= snapshot['session_time'] - pending['at'] <= 1200):
                return False
            decision = pending['decision']
            guard = decision.get('fuel_guard')
            if guard and view is None:
                view = self.live.race_view(**self.live.race_options)
                if not view:
                    return False
            verdict = engineer.report_validity(decision, snapshot, binding=pending['binding'],
                event_id=pending['media_event_id'], selection=self.report_selection(decision['engineer'], pending['speak']),
                fuel_view=view, fuel_feedback=context.get('fuel_feedback') or ())
            return verdict['status'] == 'CURRENT'

    def confirm_fuel_report(self, note_id):
        """Read-only last check. It cannot deliver a note or change a pit setting."""
        with self.lock, self.live.lock:
            pending = self.pending_report
            if (not pending or pending['response']['note']['id'] != note_id
                    or not pending['decision'].get('fuel_guard') or not pending['speak']):
                return {'current': False}
            guard = pending['decision']['fuel_guard']
            view = None
            if guard['litres'] is not None:
                # This is a start deadline. An already audible clip may end
                # inside this window and keeps the ordinary ACK checks.
                view = self.live.race_view(**self.live.race_options)
                eta = number((view or {}).get('pit_entry_in_s'))
                at = number((view or {}).get('fuel_sample_time'))
                if (not view or eta is not None and eta < 6
                        or guard.get('entry_at') is not None and (at is None or guard['entry_at']-at < 6)):
                    return {'current': False}
            if not self.report_is_current(pending, view=view):
                return {'current': False}
            return {'current': True, 'run_id': pending['run_id'], 'note_id': note_id}

    async def report(self, payload):
        options = {'reserve_laps': payload.reserve_laps, 'pit_loss_s': payload.pit_loss_s, 'fuel_save_mode': payload.fuel_save_mode}
        selection_level = 'all' if payload.alerts is not None and payload.level != 'off' else payload.level
        # Assign request order before dispatch. Executor jobs may start out of order.
        request_no = next(_REPORT_REQUEST_IDS)

        def configure_and_read():
            with self.lock, self.live.lock:
                if request_no < getattr(self, '_report_configured_no', 0):
                    return self.live.race_view(**self.live.race_options), None
                self._report_configured_no = request_no
                self.race_options = options
                self.live.race_options = dict(options)
                self.live.plan_options = {'run':payload.plan_run, 'pit_lap':payload.pit_lap, 'mandatory':payload.minimum_stops}
                self.live.speech_hold_s = payload.hold_lead_s if payload.hold_enabled else -1.
                self.live.pit_rule = payload.pit_rule if payload.pit_rule != 'UNKNOWN' else None
                context = _report_context(self.live)
                disabled = payload.level == 'off' or not context.get('connected')
                if disabled or payload != getattr(self, '_report_settings', None):
                    self._report_epoch = object()
                    self._report_settings = payload
                if disabled:
                    self.pending_report = None
                    self.prepared_reports.clear()
                return self.live.race_view(**options), None if disabled else self._report_epoch

        view, epoch = await asyncio.to_thread(configure_and_read)
        result = {'pit_wall': view, 'report': None}
        if epoch is None or self.report_lock.locked() or not self.store.available:
            return result
        async with self.report_lock:
            notes = await asyncio.to_thread(self.report_notes)

            def checked_selection(operation, fallback):
                # Capture only the audio queries while locked. Resolve the whole
                # batch outside both locks, then choose against live state again.
                # Never cache a decision or reuse readiness across publication,
                # voice changes or a new run.
                answers = {}
                pending = {}
                first_owner = None

                def candidates_for(owner, view, context):
                    nonlocal first_owner
                    snapshot = context['snapshot']
                    run = snapshot['run_id']
                    if first_owner is None:
                        first_owner = (owner, run)
                    elif owner is not first_owner[0] or run != first_owner[1]:
                        return None

                    def ready(role, fields, check):
                        key = (run, role, self.report_selection(role), fields)
                        if key not in answers:
                            pending[key] = check
                            return False
                        return answers[key]

                    def finish_ready(percent):
                        role = RACE_CALLS[f'finish_save_{percent}'][1]
                        return ready(role, ('save', percent), partial(self.finish_save_audio_ready, percent))

                    def prepared(item):
                        specs = item.get('speech_specs') or []
                        fields = ('report', item['key'], item.get('speech_key'), item.get('speech_text'),
                                  item.get('race_short_text'), tuple(item.get('speech_parts') or ()),
                                  bool(item.get('prepared_only')), specs[0][1] if specs else None)
                        return ready(item['engineer'], fields, partial(self.prepared_report_ready, item))

                    decision_context = self._decision_context(context, payload, finish_ready)
                    candidates = owner.candidates(view, snapshot, decision_context, notes)
                    if payload.basic_spotter:
                        owned = ('yellow', 'finish', 'class_traffic') if payload.alerts is None and self.live.radio.traffic_enabled else ('yellow', 'finish')
                        candidates = [c for c in candidates if c['key'] not in owned]
                    candidates = reports_enabled(candidates, payload.alerts)
                    candidates = self.available_reports(candidates, payload, run, snapshot['session_time'])
                    if payload.speak:
                        candidates = [c for c in candidates if prepared(c)]
                    return None if pending else candidates

                # A confirmed fuel-saving clip can change the set of candidates.
                # Under continuous changes defer to the next normal poll.
                for attempt in range(3):
                    pending.clear()
                    outcome = operation(candidates_for)
                    if not pending:
                        return outcome
                    if attempt == 2 or self._report_epoch is not epoch:
                        return fallback
                    for key, check in pending.items():
                        answers[key] = check()

            # A queued executor result may reach the event loop after a newer
            # sample. Never return that audio without another live selection.
            def sample_marker():
                samples = getattr(self.live, 'samples', None)
                try:
                    return samples[-1] if samples else None
                except (IndexError, TypeError):
                    # Some view-only providers have no indexable telemetry buffer.
                    return None

            def selected_response(view, pending):
                return {'pit_wall': view, 'report': pending['response'],
                        '_sample': sample_marker(), '_pending': pending}

            async def checked_response(reply):
                if not reply.get('report'):
                    return reply
                pending = reply.pop('_pending')
                marker = reply.pop('_sample')
                if marker is not sample_marker() and self._report_epoch is epoch:
                    # One bounded retry for ordinary updates during dispatch.
                    # Only the original prepared decision can be returned here.
                    fresh = await asyncio.to_thread(select_report)
                    if isinstance(fresh, dict) and fresh.get('_pending') is pending:
                        marker = fresh['_sample']
                        reply['pit_wall'] = fresh['pit_wall']
                if (marker is sample_marker() and self._report_epoch is epoch
                        and self.pending_report is pending):
                    return reply
                def withdraw():
                    with self.lock, self.live.lock:
                        if self.pending_report is pending:
                            self.pending_report = None
                        result['pit_wall'] = self.live.race_view(**self.live.race_options)
                await asyncio.to_thread(withdraw)
                return result

            def select_report():
                return checked_selection(select_candidates, result)

            def select_candidates(candidates_for):
                with self.lock, self.live.lock:
                    if self._report_epoch is not epoch:
                        return result
                    context = _report_context(self.live)
                    view = self.live.race_view(**options)
                    result['pit_wall'] = view
                    if not context.get('connected'):
                        return result
                    snapshot = context['snapshot']
                    candidates = candidates_for(self.live.pit_wall, view, context)
                    if candidates is None:
                        return result
                    report = self.live.pit_wall.select(candidates, snapshot, selection_level, cached_audio=True, fit_audio=payload.speak)
                    if not report:
                        self.pending_report = None
                        return result
                    packs = getattr(self, 'custom_packs', None) if payload.speak else None
                    voice_pack = packs.selections.get(report['engineer']) if packs is not None else None
                    voice = role_voice(report['engineer']) if payload.speak else None
                    # Selection above always rechecks the live situation and workload.
                    # Preparation is not delivery: a long wait must not create a new
                    # note/audio for the same decision on every fifteen-second cycle.
                    self.prepared_reports = [p for p in self.prepared_reports
                        if p['run_id'] == snapshot['run_id'] and 0 <= snapshot['session_time'] - p['at'] <= 1200]
                    pending = next((p for p in reversed(self.prepared_reports)
                        if (p['decision']['key'] == report['key'] and p['decision']['token'] == report['token']
                            and p['decision']['text'] == report['text']
                            and p['decision'].get('speech_parts') == report.get('speech_parts')
                            and p['decision'].get('speech_text') == report.get('speech_text')
                            and p['decision'].get('speech_key') == report.get('speech_key')
                            and p.get('voice_pack') == voice_pack and p.get('voice') == voice and p['speak'] == payload.speak
                            and p['options'] == options and p.get('alerts') == payload.alerts)), None)
                    if pending and self.report_is_current(pending, context=context, view=view):
                        self.pending_report = pending
                        return selected_response(view, pending)
                    self.pending_report = None
                    decision = copy.deepcopy(report)
                    engineer_owner = self.live.pit_wall
                    event_id = uuid.uuid4().hex
                    selection = self.report_selection(report['engineer'], payload.speak)
                    verdict = engineer_owner.report_validity(decision, snapshot, event_id=event_id, selection=selection)
                    issued = dict(run_id=snapshot['run_id'], at=snapshot['session_time'], decision=decision,
                                  engineer_owner=engineer_owner, media_event_id=event_id, binding=verdict['binding'],
                                  selection=selection, speak=payload.speak)
                    if verdict['status'] != 'CURRENT' or not self.report_is_current(issued, context=context, view=view):
                        return result
                    # Bind both possible renditions now, with the same event,
                    # owner, source time and voice. Never issue a new lease
                    # from a later snapshot when a number cannot be read.
                    box_only = None
                    specs = decision.get('speech_specs') or ()
                    guard = decision.get('fuel_guard')
                    if (payload.speak and report['key'] == 'fuel_critical' and guard and guard['litres'] is not None
                            and len(specs) == 2 and specs[0][1] in ('box_now', 'box_end_of_lap')
                            and specs[1][1] in ('pit_fuel_full', 'pit_fuel_add')):
                        box = dict(decision, fuel_guard=dict(guard, litres=None))
                        permit = engineer_owner.report_validity(box, snapshot, event_id=event_id, selection=selection)
                        if permit['status'] == 'CURRENT':
                            box_only = dict(issued, decision=box, binding=permit['binding'])
                    if getattr(self.live.context, '__func__', None) is LiveViews.context:
                        context = self.live.context()
                        if not context.get('connected') or context['snapshot']['run_id'] != snapshot['run_id']:
                            return result
                    return context, view, snapshot, report, packs, voice_pack, voice, engineer_owner, issued, box_only

            selection_result = await asyncio.to_thread(select_report)
            if isinstance(selection_result, dict):
                return await checked_response(selection_result)
            if self._report_epoch is not epoch:
                return result
            context, view, snapshot, report, packs, voice_pack, voice, engineer_owner, issued, box_only = selection_result
            audio, warning, parts = None, '', None
            audible = await asyncio.to_thread(selected_race_event, report, packs)
            renditions = []
            bound_fuel = report['key'] in ('fuel_critical', 'pit_fuel_plan') and report.get('prepared_only')
            if payload.speak:
                on_disk = await asyncio.to_thread(self.audio_on_disk, report, optional_parts=False)
                if report.get('prepared_only') and not on_disk:
                    # An absent optional litre clip must not silence a prepared
                    # urgent pit instruction. Keep the quantity visible and let
                    # its separate plan remain eligible for later delivery.
                    specs = report.get('speech_specs') or []
                    if (report['key'] != 'fuel_critical' or not report.get('speech_parts')
                            or not specs or specs[0][1] not in ('box_now', 'box_end_of_lap')
                            or not await asyncio.to_thread(self.audio_on_disk, report)):
                        return result
                    if box_only is not None:
                        issued = box_only
                    first = report['speech_parts'][0]
                    audible = {**report, 'speech_parts':[first], 'spoken_text':first, 'speech_text':first,
                               'fuel_audio_omitted':True,
                               'alert_categories':[category('fuel_critical')]}
                    on_disk = True
                if not on_disk and self.cloud_lock.locked():
                    return result           # it needs synthesis while a question is using the cloud: the next poll
                try:
                    async with (contextlib.nullcontext() if on_disk else self.cloud_lock):
                        if self._report_epoch is not epoch or not await asyncio.to_thread(self.report_is_current, issued):
                            return result
                        if audible.get('speech_parts'):
                            for sentence in audible['speech_parts']:
                                rendition = await asyncio.to_thread(self.fixed_audio.rendition, audible['engineer'], sentence,
                                                                   prepared_only=bool(audible.get('prepared_only')),
                                                                   **({'require_selected': True} if bound_fuel else {}))
                                if self._report_epoch is not epoch or not await asyncio.to_thread(self.report_is_current, issued):
                                    return result
                                renditions.append(rendition)
                            parts = [r['audio_base64'] for r in renditions]
                            audio = parts[0]
                        elif audible.get('speech_text'):
                            rendition = await asyncio.to_thread(self.fixed_audio.rendition, audible['engineer'], audible['speech_text'],
                                                               prepared_only=bool(audible.get('prepared_only')),
                                                               **({'require_selected': True} if bound_fuel else {}))
                            if self._report_epoch is not epoch or not await asyncio.to_thread(self.report_is_current, issued):
                                return result
                            renditions.append(rendition)
                            audio = rendition['audio_base64']
                        elif report.get('speech_key'):
                            base, _, index = report['speech_key'].partition('#')
                            rendition = await asyncio.to_thread(self.fixed_audio.rendition, report['engineer'],
                                fixed_texts(base)[int(index or 0)], prepared_only=bool(audible.get('prepared_only')))
                            if self._report_epoch is not epoch or not await asyncio.to_thread(self.report_is_current, issued):
                                return result
                            renditions.append(rendition)
                            audio = rendition['audio_base64']
                except Exception as exc:
                    if (bound_fuel and report['key'] == 'fuel_critical' and len(renditions) == 1
                            and len(report.get('speech_specs') or ()) == 2
                            and report['speech_specs'][0][1] in ('box_now','box_end_of_lap')
                            and report['speech_specs'][1][1] in ('pit_fuel_full','pit_fuel_add')):
                        # The first clip was ready and validated, the optional
                        # number failed to load. Revalidate the original owner
                        # and selection again at publication and acknowledgement.
                        if box_only is not None:
                            issued = box_only
                        audio = renditions[0]['audio_base64']
                        parts = [audio]
                        audible = {**audible, 'fuel_audio_omitted':True,
                                   'alert_categories':[category('fuel_critical')]}
                    elif bound_fuel:
                        # The selected pack disappeared or the clip was damaged.
                        # Never acknowledge a missing number as a muted report.
                        return result
                    else:
                        warning = service_error(exc)
            if renditions:
                audible = {**audible,'spoken_text':' '.join(r['spoken_text'] for r in renditions),
                           'speech_parts':[r['spoken_text'] for r in renditions]}

            decision = issued['decision']
            if audible.get('fuel_audio_omitted') and decision.get('fuel_guard'):
                audible = dict(audible, fuel_guard=decision['fuel_guard'])

            def current_decision(candidates_for):
                # Both audio preparation and note storage yield to live updates.
                # Recheck the same decision after each boundary, including its voice.
                with self.live.lock:
                    if self._report_epoch is not epoch:
                        return None
                    latest = _report_context(self.live)
                    if ((packs is not None and packs.selections.get(decision['engineer']) != voice_pack)
                            or (payload.speak and role_voice(decision['engineer']) != voice)
                            or not latest.get('connected') or latest['snapshot']['run_id'] != snapshot['run_id']
                            or not 0 <= latest['snapshot']['session_time'] - snapshot['session_time'] <= 15):
                        return None
                    current_view = self.live.race_view(**options)
                    result['pit_wall'] = current_view
                    if not self.report_is_current(issued, context=latest, view=current_view):
                        return None
                    # Recompute eligibility only. The issued report/binding stays
                    # original; a new candidate never refreshes its ownership.
                    current = candidates_for(engineer_owner, current_view, latest)
                    if current is None:
                        return None
                    selected = self.live.pit_wall.select(current, latest['snapshot'], selection_level, cached_audio=True, fit_audio=payload.speak)
                    fields = ('key', 'token', 'text', 'engineer', 'speech_key', 'speech_text', 'speech_parts')
                    return decision if selected and all(selected.get(key) == decision.get(key) for key in fields) else None

            selected = await asyncio.to_thread(checked_selection, current_decision, None)
            if selected is None:
                return result
            report = audible
            note_context = {**context, 'backend_version': getattr(self, 'app_version', None),
                            'engineer': report['engineer'], 'pit_wall': view, 'report_key': report['key'], 'report_delivery': 'PREPARED',
                            'spoken_text': report.get('spoken_text'), 'speech_source': 'FIXED_CACHE',
                            'media_bindings':[rendition_receipt(r) for r in renditions]}
            note = await asyncio.to_thread(self.store.save, '자동 보고 · ' + ROLES[report['engineer']]['label'], note_context, 'AUTO_REPORT')
            if await asyncio.to_thread(checked_selection, current_decision, None) is None:
                return result
            note = await asyncio.to_thread(self.store.update, note['id'], reply=report['text'], reply_source='LOCAL' if report['engineer'] == 'coach' else 'MEASURED', service_error=warning)
            response = {'note': public_note(note), 'audio_base64': audio, 'audio_parts': parts, 'warning': warning,
                        'alert_categories': report.get('alert_categories') or [category(report['key'])],
                        'engineer': report['engineer'], 'priority': report['priority'],
                        'brief': True, 'spoken_text': report.get('spoken_text'), 'speech_source': 'FIXED_CACHE',
                        'audio_mime': 'audio/mpeg'}
            response['media_bindings'] = [rendition_receipt(r) for r in renditions]
            if selected.get('fuel_guard'):
                response['fuel_guard'] = selected['fuel_guard']
            if selected.get('class_notice'):
                car, side = selected['class_notice']
                response['class_notice'] = {'cars': [car], 'side': side}
            if payload.speak and (required := report_speech_budget(report)) is not None:
                response['speech_required_s'] = required
            def publish_report():
                return checked_selection(publish_checked, result)

            def publish_checked(candidates_for):
                # Recheck eligibility and the original binding in the same critical
                # section as publication, after the final executor queue wait.
                with self.lock, self.live.lock:
                    if current_decision(candidates_for) is None or not self.report_is_current(issued, view=result['pit_wall']):
                        return result
                    self.pending_report = {**issued, 'run_id': snapshot['run_id'], 'at': snapshot['session_time'],
                        'decision': selected, 'response': response, 'speak': payload.speak, 'options': options, 'alerts': payload.alerts,
                        'audible': report, 'voice_pack': voice_pack, 'voice': voice}
                    self.prepared_reports.append(self.pending_report)
                    self.prepared_reports = self.prepared_reports[-8:]
                    return selected_response(result['pit_wall'], self.pending_report)

            published = await asyncio.to_thread(publish_report)
            return await checked_response(published)

    def acknowledge_report(self, note_id, *, audio_completed=False):
        def owns(pending, issued):
            return (self.pending_report is pending and pending.get('engineer_owner') is issued['engineer_owner']
                    and all(pending.get(key) == issued[key] for key in
                            ('decision', 'binding', 'media_event_id', 'run_id', 'at', 'speak'))
                    and pending['response']['note']['id'] == issued['note_id'])

        # A failed compensation retains its original receipt/owner. A later ACK
        # may retry that cleanup, but cannot turn it into a delivered attempt.
        with self.lock:
            prior = getattr(self, '_report_ack_attempts', {}).get(note_id)
            debt = getattr(self, '_report_ack_cleanup_debt', {}).get(prior[1]) if prior else None
            if debt is not None:
                if debt.get('recovering'):
                    return {'accepted': False}
                debt['recovering'] = True
        if debt is not None:
            try:
                self.store.rollback_auto_report(debt['expected'], debt['attempt'])
            finally:
                with self.lock:
                    debt['recovering'] = False
            with self.lock:
                if self._report_ack_cleanup_debt.get(prior[1]) is debt:
                    del self._report_ack_cleanup_debt[prior[1]]
                if self._report_ack_attempts.get(note_id) is prior:
                    del self._report_ack_attempts[note_id]
                if owns(debt['pending'], debt['issued']) and not self.report_is_current(debt['issued']):
                    self.pending_report = None
            return {'accepted': False}
        # Reserve this exact pending object/attempt. No SQLite call holds either
        # coach or live lock: live ingestion must continue through store waits.
        with self.lock:
            pending = self.pending_report
            if not pending or pending['response']['note']['id'] != note_id:
                return {'accepted': False}
            if not hasattr(self, '_report_ack_attempts'):
                self._report_ack_attempts = {}
            if note_id in self._report_ack_attempts:
                return {'accepted': False}
            if not self.report_is_current(pending):
                if self.pending_report is pending:
                    self.pending_report = None
                return {'accepted': False}
            attempt = uuid.uuid4().hex
            ticket = (pending, attempt)
            self._report_ack_attempts[note_id] = ticket
            expected = copy.deepcopy(pending['response']['note'])
            issued = {key:pending[key] for key in ('engineer_owner', 'media_event_id', 'run_id', 'at', 'speak')}
            issued.update(decision=copy.deepcopy(pending['decision']), binding=copy.deepcopy(pending['binding']), note_id=note_id)
            audible = copy.deepcopy(pending.get('audible', pending['decision']))
            audio_present = bool(pending['response'].get('audio_base64'))

        def current():
            with self.lock:
                return (self._report_ack_attempts.get(note_id) is ticket and owns(pending, issued)
                        and self.report_is_current(issued))

        accepted = False
        cleanup_failed = False
        primary = None
        try:
            note = self.store.deliver_auto_report(expected, attempt, issued['media_event_id'], current)
            with self.lock, self.live.lock:
                if note is None or not current():
                    return {'accepted': False}
                # Linearization: the original attempt is still CURRENT after
                # commit/close returned. Only memory effects run in this lock.
                context = _report_context(self.live)
                heard = audio_completed and issued['speak'] and audio_present
                issued['engineer_owner'].delivered(audible, context['snapshot']['session_time'], audio_completed=heard)
                notice = issued['decision'].get('class_notice')
                if notice and heard:
                    self.live.radio.remember_class_notice([notice[0]], notice[1], context['snapshot']['session_time'])
                self.prepared_reports = [p for p in self.prepared_reports if p is not pending]
                if self.pending_report is pending:
                    self.pending_report = None
                accepted = True
                return {'accepted': True, 'note': public_note(note)}
        except BaseException as exc:
            primary = exc
            raise
        finally:
            try:
                if not accepted:
                    # Also covers a helper raising after commit before receipt
                    # return. CAS ownership protects a newer note/attempt/edit.
                    self.store.rollback_auto_report(expected, attempt)
            except BaseException as cleanup:
                cleanup_failed = True
                with self.lock:
                    if not hasattr(self, '_report_ack_cleanup_debt'):
                        self._report_ack_cleanup_debt = {}
                    self._report_ack_cleanup_debt[attempt] = {'pending':pending, 'issued':issued, 'expected':expected,
                        'attempt':attempt, 'event_id':issued['media_event_id'], 'error':repr(cleanup)}
                if primary is None:
                    raise
                primary.add_note('AUTO_REPORT ACK rollback failed: ' + repr(cleanup))
            finally:
                with self.lock:
                    if not cleanup_failed and self._report_ack_attempts.get(note_id) is ticket:
                        del self._report_ack_attempts[note_id]
                    if not cleanup_failed and not accepted and owns(pending, issued) and not self.report_is_current(issued):
                        self.pending_report = None


def register_voice_routes(app, coach, resolve_file, repository, analyzer_type, analyze_request_type):
    backend_version = getattr(app, 'version', None)
    coach.app_version = backend_version
    router = APIRouter(prefix='/api/live-coach')
    from radio_buttons import register as register_radio_buttons
    spotter_audio = SpotterAudio(coach.speech, lambda: role_voice('spotter'))
    buttons = register_radio_buttons(router, coach, spotter_audio)
    from slip_safety import server_idle_observation
    coach.live.slip_server_idle = lambda run_id, game: server_idle_observation(coach, buttons, run_id, game)
    from local_speech import register as register_local_speech
    register_local_speech(router, coach, buttons)
    from slip_safety import register as register_slip_safety
    if getattr(coach.live, 'slip_safety', None) is not None:
        register_slip_safety(router, coach.live.slip_safety,
            lambda: {'run_id':coach.live.run_id, 'game':coach.live.game,
                     'connected':coach.live.slip_shadow_enabled and coach.live.state == 'CONNECTED'})

    @router.get('/slip-shadow')
    def slip_shadow():
        return coach.live.driving_learning.slip_shadow.view(details=True)
    from speech_shortcuts import register as register_speech_shortcuts
    register_speech_shortcuts(router, coach, buttons)
    coach.live.button_owns_f8 = buttons.owns_f8

    @router.get('/race-radio/index.html')
    def race_radio_preview():
        page = Path(__file__).resolve().parents[1] / 'public/race-radio/index.html'
        return FileResponse(page, media_type='text/html', headers={'Cache-Control': 'no-cache'})

    @router.get('/race-radio/{name}')
    def race_radio_preview_clip(name: str):
        folder = coach.fixed_audio.directory / RACE_AUDIO_DIR
        path = folder / name
        if name not in RECORDINGS or not path.is_file() or path.is_symlink():
            raise HTTPException(status_code=404, detail='설정 → 업데이트 → 빠진 음성 받기')
        return FileResponse(path, media_type='audio/ogg')

    @router.get('/custom-voice-packs')
    def custom_pack_list():
        from voice_catalog_diff import current_bindings
        view=coach.custom_packs.list()
        for row in view['packs']:
            if row.get('builtin'):continue
            update=coach.custom_packs.updates(row['key'],current_bindings(),coach.app_version)
            row['updates']={k:v for k,v in update.items() if k in ('baselineKnown','newCount','roles','appVersion')}
        return view

    @router.post('/custom-voice-packs/updates')
    def custom_pack_updates(payload:dict):
        from voice_catalog_diff import current_bindings
        try:return coach.custom_packs.updates(payload['key'],current_bindings(),coach.app_version)
        except (OSError,ValueError,KeyError,TypeError) as exc:raise HTTPException(status_code=422,detail=str(exc)) from exc

    @router.post('/custom-voice-packs/remove')
    def custom_pack_remove(payload:dict):
        try:
            if coach.audio_preparation.running():raise ValueError('기본 음성 준비를 먼저 중단하세요.')
            if type(payload.get('delete',False)) is not bool:raise ValueError('삭제 방법을 선택하세요.')
            return coach.custom_packs.remove(payload['key'],payload.get('delete',False))
        except (OSError,ValueError,KeyError,TypeError) as exc:raise HTTPException(status_code=422,detail=str(exc)) from exc

    @router.post('/custom-voice-packs/import')
    async def custom_pack_import(payload: dict, operation_id: str | None = None):
        source=payload.get('path')
        if not isinstance(source,str) or not 1<=len(source)<=2000:
            raise HTTPException(status_code=422,detail='팩 ZIP 또는 폴더 경로를 입력하세요.')
        from voice_pack_installation import InstallBusy
        status=coach.custom_packs.installation
        try:ident=status.begin(operation_id)
        except InstallBusy as exc:raise HTTPException(status_code=409,detail=str(exc)) from exc
        except ValueError as exc:raise HTTPException(status_code=422,detail=str(exc)) from exc
        try:
            info=await asyncio.to_thread(status.install,ident,coach.custom_packs,source)
            return {'imported':info,**coach.custom_packs.list()}
        except (OSError,ValueError,KeyError,zipfile.BadZipFile) as exc:
            status.fail(ident,exc)
            raise HTTPException(status_code=422,detail=str(exc)) from exc
        except Exception as exc:
            status.fail(ident,'설치를 완료하지 못했습니다. 서버 로그를 확인하세요.')
            raise

    @router.get('/custom-voice-packs/install-status')
    def custom_pack_install_status():
        return coach.custom_packs.installation.snapshot()

    @router.post('/custom-voice-packs/preview')
    def custom_pack_preview(payload: dict):
        try:
            if not isinstance(payload.get('key'),str):raise ValueError('먼저 들어볼 팩을 선택하세요.')
            return coach.custom_packs.preview(payload['key'])
        except (OSError,ValueError,KeyError,TypeError) as exc:
            raise HTTPException(status_code=422,detail=str(exc)) from exc

    @router.post('/custom-voice-packs/upload')
    async def custom_pack_upload(request: Request, operation_id: str | None = None):
        from custom_voice_pack_format import MAX_BYTES
        import tempfile
        from voice_pack_installation import InstallBusy
        status=coach.custom_packs.installation
        try:ident=status.begin(operation_id,'uploading')
        except InstallBusy as exc:raise HTTPException(status_code=409,detail=str(exc)) from exc
        except ValueError as exc:raise HTTPException(status_code=422,detail=str(exc)) from exc
        temp=None
        try:
            coach.custom_packs.root.mkdir(parents=True,exist_ok=True)
            content_length=request.headers.get('content-length','')
            total=int(content_length) if content_length.isdigit() else None
            if total is not None and total>MAX_BYTES:raise ValueError('팩은 최대 2 GiB입니다. WAV 구형 팩은 512 MiB입니다.')
            with tempfile.NamedTemporaryFile(dir=coach.custom_packs.root,suffix='.zip',prefix='.upload-',delete=False) as f:
                temp=Path(f.name);size=0
                async for chunk in request.stream():
                    size+=len(chunk)
                    if size>MAX_BYTES:raise ValueError('팩은 최대 2 GiB입니다. WAV 구형 팩은 512 MiB입니다.')
                    f.write(chunk)
                    status.update(ident,'uploading',done=size,total=total,bytes_done=size)
            ready=temp;temp=None  # The worker owns cleanup even if this request disconnects.
            info=await asyncio.to_thread(status.install,ident,coach.custom_packs,ready,True)
            return {'imported':info,**coach.custom_packs.list()}
        except (OSError,ValueError,KeyError,zipfile.BadZipFile) as exc:
            status.fail(ident,exc)
            raise HTTPException(status_code=422,detail=str(exc)) from exc
        except Exception:
            status.fail(ident,'파일 전송 또는 설치가 중단됐습니다. 연결 상태를 확인하고 다시 시도하세요.')
            raise
        finally:
            if temp is not None:temp.unlink(missing_ok=True)

    def apply_radio_feedback(payload):
        from session_health import compact_feedback_context, feedback_context, routine_radio_observation
        # Which game, track and car the call belonged to, so a session log names them even
        # when the drive left no engineer report. Only for the drive that is running now.
        live = coach.live
        with live.lock:
            run_id, identity = live.run_id, dict(live.identity)
            session_type = (live.pit_wall.race or {}).get('session_type')
            captured_at = time.time()
            contexts, full = [], {}
            for event in payload.events:
                if routine_radio_observation(event):
                    context = compact_feedback_context(live, event.run_id, captured_at, event_at=event.at)
                else:
                    # Current deliveries and anomalies share one sample. A past
                    # run never inherits the current sample or its pipeline.
                    if event.run_id not in full:
                        full[event.run_id] = feedback_context(live, event.run_id, captured_at)
                    context = full[event.run_id]
                contexts.append(context)
            shadow = getattr(live, 'banter', None)
            procedures = getattr(live, 'oval_procedures', None)
            for observation in payload.oval:
                if procedures is not None and observation.run_id == run_id:
                    procedures.feedback(observation.model_dump(), live.clock())
            banter = [record for observation in payload.banter
                      if shadow is not None and observation.run_id == run_id
                      and (record := shadow.feedback(observation.model_dump(), live.clock())) is not None]
            for event in payload.events:
                if event.status == 'observed':
                    continue  # Scope observations are never playback or delivery acknowledgements.
                if event.run_id == run_id and callable(getattr(live, 'radio_delivery', None)):
                    attempt = ({'playback': event.playback.model_dump(exclude_none=True)}
                               if (event.key == 'straight_brief' or event.key.startswith('control_'))
                               and event.playback is not None else {})
                    if event.key.startswith('control_'):
                        attempt['reason'] = event.reason
                        # Missing evidence of playback is not evidence of a
                        # pre-start failure. Do not apply the model default.
                        if event.playback and 'started' not in event.playback.model_fields_set:
                            attempt['playback'].pop('started', None)
                    live.radio_delivery(event.event_id, event.status, dropped_parts=event.dropped_parts,
                                        session_time=event.session_time, **attempt)
        session = {key: identity.get(key) for key in ('game', 'track_name', 'track_path', 'track_config', 'car_name', 'car_path')}
        session['session_type'] = session_type
        events = [{**e.model_dump(), 'feedback_context': contexts[index],
                   **({'waiting': e.waiting.model_dump(exclude_unset=True)} if e.waiting is not None else {}),
                   **({'connection': e.connection.model_dump(exclude_unset=True)} if e.connection is not None else {}),
                   **({'session': session} if run_id and e.run_id == run_id else {})}
                  for index, e in enumerate(payload.events)]
        return events, banter, shadow

    def mark_banter_saved(shadow, banter):
        with coach.live.lock:
            shadow.saved(banter)

    @router.post('/radio-delivery')
    async def record_radio_delivery(payload: RadioDeliveryBatch):
        events, banter, shadow = await asyncio.to_thread(apply_radio_feedback, payload)
        await asyncio.to_thread(coach.store.record_radio, events)
        if banter:
            try:
                await asyncio.to_thread(coach.store.record_banter, banter)
            except Exception:
                logger.exception('Shadow-only banter diagnostics could not be saved')
            else:
                await asyncio.to_thread(mark_banter_saved, shadow, banter)
        return {'recorded': len(payload.events)}

    @router.get('/radio-delivery')
    async def radio_delivery_log(limit: int = 200, run_id: str | None = None):
        return {'events': await asyncio.to_thread(coach.store.radio_log, max(1, min(limit, 5000)), run_id)}

    def use_spotter_voice(name):
        # Read by role_voice wherever a spotter sentence is fetched; clips are kept per voice.
        os.environ['IRACING_TTS_SPOTTER_VOICE'] = radio_phrases.VOICE_PREFIX + name
        coach.audio_preparation.invalidate_readiness()

    def select_custom_pack(payload):
        selections=payload.voice_packs
        if selections is None:
            selections=dict(coach.custom_packs.selections)
            if payload.custom_pack:selections['spotter']=payload.custom_pack
            else:selections.pop('spotter',None)
        if selections==coach.custom_packs.selections:return
        if coach.audio_preparation.running():raise ValueError('진행 중인 음성 미리 합성을 먼저 중단하세요.')
        status=coach.custom_packs.installation
        ident=status.begin(stage='applying',kind='selection')
        try:
            coach.custom_packs.configure(selections,lambda stage,**values:status.update(ident,stage,**values))
            status.complete(ident,selections=dict(coach.custom_packs.selections))
        except Exception as exc:
            status.fail(ident,exc)
            raise
        with coach.lock:coach.pending_report=None

    @router.post('/spotter/prepare')
    async def prepare_spotter(request: Request, payload: SpotterOptions | None = None):
        async with coach.cloud_lock:
            if payload is not None:
                try:await asyncio.to_thread(select_custom_pack,payload)
                except (OSError,ValueError) as exc:raise HTTPException(status_code=422,detail=str(exc)) from exc
                use_spotter_voice(payload.voice)
                def configure():
                    if payload.brief_playback is not None:
                        with coach.live.lock:
                            coach.live.radio.brief_playback = payload.brief_playback.model_dump()
                    coach.live.configure_spotter(payload.model_dump())
                await asyncio.to_thread(configure)
            try:
                selected = (coach.custom_packs.generation, tuple(sorted(coach.custom_packs.selections.items())), role_voice('spotter'))
                def require_selection():
                    if selected != (coach.custom_packs.generation, tuple(sorted(coach.custom_packs.selections.items())), role_voice('spotter')):
                        raise ValueError('준비 중 목소리가 변경되었습니다. 다시 준비하세요.')
                if coach.custom_packs.has_selection('spotter'):
                    manifest = await asyncio.to_thread(coach.custom_packs.spotter, spotter_audio)
                else:
                    manifest = await asyncio.to_thread(spotter_audio.prepare)
                require_selection()
                manifest = await asyncio.to_thread(timed_spotter_manifest, manifest)
                require_selection()
                return compact_spotter_audio(manifest) if request.headers.get('accept') == COMPACT_SPOTTER_AUDIO else manifest
            except Exception as exc:
                raise HTTPException(status_code=422, detail=service_error(exc)) from exc

    @router.put('/spotter/settings')
    def configure_spotter(payload: SpotterOptions):
        try:select_custom_pack(payload)
        except (OSError,ValueError) as exc:raise HTTPException(status_code=422,detail=str(exc)) from exc
        use_spotter_voice(payload.voice)
        if payload.brief_playback is not None:
            with coach.live.lock:
                coach.live.radio.brief_playback = payload.brief_playback.model_dump()
        return {'settings': coach.live.configure_spotter(payload.model_dump())}

    @router.put('/spotter/brief-playback')
    def configure_brief_playback(payload: BriefPlayback):
        with coach.live.lock:
            coach.live.radio.brief_playback = payload.model_dump()
        return {'accepted': True}

    @router.get('/radio-audio')
    def radio_audio_status():
        return {**coach.audio_preparation.status(),'voice_packs':dict(coach.custom_packs.selections),'missingPolicy':'prepared-default'}

    @router.post('/radio-audio/prepare')
    def prepare_radio_audio():
        coach.audio_preparation.start()
        return coach.audio_preparation.status()

    @router.post('/radio-audio/stop')
    def stop_radio_audio():
        coach.audio_preparation.stop()
        return coach.audio_preparation.status()

    @router.post('/spotter/radio/{identifier}/render')
    async def render_radio(identifier: str, prepared: bool = False, formation_fallback: bool = False):
        def current_event():
            with coach.live.lock:
                item = coach.live.radio.get(identifier, coach.live.clock())
            if item is None:
                return None
            # Resolving a public alternative can wait for a pack or read disk.
            packs = getattr(coach, 'custom_packs', None)
            generation = getattr(packs, 'generation', None)
            selected = selected_race_event(item, packs)
            with coach.live.lock:
                if (generation != getattr(packs, 'generation', None)
                        or coach.live.radio.get(identifier, coach.live.clock()) != item):
                    return None
            return selected

        def audio_selection(item):
            role = item.get('engineer', 'spotter')
            selections = getattr(getattr(coach, 'custom_packs', None), 'selections', {})
            selected = selections.get(role) if isinstance(selections, dict) else None
            return role, role_voice(role), selected, (coach.brief_audio_generation(role)
                if item.get('control_attempt') or item.get('key') == 'straight_brief' or is_lap_radio(item) else None), coach.custom_packs.generation

        event = await asyncio.to_thread(current_event)
        if event is None:
            return {'event': None}
        selected_audio = audio_selection(event)
        async def prepared_take(role, text):
            take = await asyncio.to_thread(coach.fixed_audio.rendition, role, text, prepared_only=True,
                                           require_selected=bool(event.get('control_attempt')))
            current = await asyncio.to_thread(current_event)
            if current is None or audio_selection(current) != selected_audio:
                raise ValueError('안내 상황 또는 목소리가 변경되었습니다.')
            return take

        if formation_fallback:
            # A fallback request must never enter any normal rendering path.
            if not (prepared and event.get('key') == 'formation_brief'
                    and event.get('formation_opening') is True and event.get('engineer') == 'race'):
                return {'event': None}

            def prepared_intro():
                role, text = 'race', radio_phrases.build('form_hello', 0)['text']
                packs = coach.custom_packs
                selected = packs.has_selection(role)
                missing = {'event': None, 'missing_custom_audio' if selected else 'missing_prepared_audio': True}
                try:
                    if selected and not packs.has(role, text):
                        return missing
                    if not coach.fixed_audio.cached(role, text):
                        return missing
                    take = coach.fixed_audio.rendition(role, text, prepared_only=True, require_selected=selected)
                    audio, spoken = take['audio_base64'], take['spoken_text']
                    if not isinstance(audio, str) or not audio or not isinstance(spoken, str) or not spoken.strip():
                        return missing
                    timing = prepared_audio_timing(audio)
                    if timing is None:
                        return missing
                except (OSError, ValueError, KeyError, TypeError, RuntimeError):
                    return missing
                current = current_event()
                if current != event or audio_selection(current) != selected_audio:
                    return {'event': None}
                dropped = max(0, len(current.get('speech_parts') or ()) - 1)
                # Return one spoken clip, leaving the original multipart queue entry intact.
                intro = {k: v for k, v in current.items() if k not in ('condition', 'speech_parts')}
                intro.update(text=shown_text(spoken), speech_text=spoken, spoken_text=spoken,
                             speech_source='prepared_fallback')
                return {'event': intro, 'audio_base64': audio, 'audio_parts': None,
                        'audio_mime': 'audio/mpeg', 'dropped_parts': dropped,
                        'audio_fallback_key': 'formation_intro', 'audio_timing': timing,
                        'media_bindings': [rendition_receipt(take)]}

            return await asyncio.to_thread(prepared_intro)

        if is_lap_radio(event):
            source = LapRadioAudio(coach, event)

            def retained_event():
                current = current_event()
                return current if (current is not None and audio_selection(current) == selected_audio
                                   and tuple(current.get('speech_parts') or [current.get('speech_text')]) == source.parts
                                   and source.current()) else None

            def missing_lap():
                if retained_event() is None:
                    return {'event': None}
                return {'event': None, 'missing_custom_audio' if source.selected else 'missing_prepared_audio': True}

            # Readiness and reading share the same bounded source plan. All disk
            # reads are off the event loop and outside the live telemetry lock.
            if await asyncio.to_thread(retained_event) is None:
                return {'event': None}
            ready = await asyncio.to_thread(source.ready)
            if await asyncio.to_thread(retained_event) is None:
                return {'event': None}
            if not ready:
                return await asyncio.to_thread(missing_lap)
            renditions, dropped_parts = [], 0
            for index in range(len(source.parts)):
                if await asyncio.to_thread(retained_event) is None:
                    return {'event': None}
                try:
                    rendition = await asyncio.to_thread(source.rendition, index)
                except (OSError, ValueError, KeyError, RuntimeError):
                    if await asyncio.to_thread(retained_event) is None:
                        return {'event': None}
                    if index == 0:
                        return await asyncio.to_thread(missing_lap)
                    dropped_parts += 1
                    continue
                if await asyncio.to_thread(retained_event) is None:
                    return {'event': None}
                if len(' '.join(row['spoken_text'] for row in [*renditions, rendition])) > 2000:
                    if index == 0:
                        return await asyncio.to_thread(missing_lap)
                    dropped_parts += 1
                    continue
                renditions.append(rendition)
            parts = [row['audio_base64'] for row in renditions]
            timing = await asyncio.to_thread(prepared_audio_timing, parts)
            if await asyncio.to_thread(retained_event) is None:
                return {'event': None}
            if timing is None:
                return await asyncio.to_thread(missing_lap)
            try:
                await asyncio.to_thread(source.validate_files)
            except (OSError, ValueError):
                return await asyncio.to_thread(missing_lap)
            current = await asyncio.to_thread(retained_event)
            if current is None:
                return {'event': None}
            numeric = [row['numeric'] for row in renditions]
            spoken = ' '.join(row['spoken_text'] for row in renditions)
            current = {**current, 'spoken_text': spoken, 'speech_text': spoken,
                       'speech_parts': [row['spoken_text'] for row in renditions],
                       'speech_source': renditions[0]['source'],
                       'numeric_audio_missing': lap_number(source.parts[0], source.key) is not None and not numeric[0],
                       'lap_content': 'numeric_only' if all(numeric) else 'mixed' if any(numeric) else 'nonnumeric'}
            return {'event': {k:v for k,v in current.items() if k != 'condition'},
                    'audio_base64': parts[0], 'audio_parts': parts, 'audio_mime': 'audio/mpeg',
                    'dropped_parts': dropped_parts, 'audio_timing': timing}
        if event.get('key') in ('repair_check', 'damage_check'):
            # Read only complete prepared sentences. A cold numeric detail must
            # neither hold the cloud lock nor trigger automatic synthesis.
            sentences = event.get('speech_parts') or [event.get('speech_text')]
            damage_keys = event.get('damage_part_keys') or ()
            parts, spoken, bindings, dropped, fallback = [], [], [], 0, None
            for index, sentence in enumerate(sentences):
                try:
                    if not sentence or not await asyncio.to_thread(coach.fixed_audio.cached, event['engineer'], sentence):
                        raise FileNotFoundError()
                    take = await prepared_take(event['engineer'], sentence)
                    parts.append(take['audio_base64'])
                    spoken.append(take['spoken_text'])
                    bindings.append(rendition_receipt(take))
                except (OSError, ValueError):
                    current = await asyncio.to_thread(current_event)
                    if current is None or audio_selection(current) != selected_audio:
                        return {'event':None}
                    dropped += 1
                    if index < len(damage_keys) and (wording := DAMAGE_AUDIO_FALLBACKS.get(damage_keys[index])):
                        try:
                            replacement = await asyncio.to_thread(read_damage_fallback, coach.fixed_audio,
                                                                  event['engineer'], damage_keys[index], wording)
                        except OSError:
                            continue
                        parts.append(replacement)
                        spoken.append(wording)
                    if index == 0 and event['key'] == 'repair_check':
                        # These two finite templates come from repair_parts.
                        # The already loaded spotter library owns their generic warnings.
                        if sentence and sentence.startswith(('필수 수리는 ', '필수 수리에 ')):
                            fallback = 'mandatory_repair'
                        elif sentence and sentence.startswith(('선택 수리는 ', '선택 수리에 ')):
                            fallback = 'optional_repair'
                        else:
                            return {'event': None, 'missing_prepared_audio': True}
            timing = (await asyncio.to_thread(prepared_audio_timing, parts)
                      if not fallback and event.get('priority', 0) < 2 else None)
            current = await asyncio.to_thread(current_event)
            if current is None or audio_selection(current) != selected_audio:
                return {'event': None}
            if not parts and not fallback:
                return {'event': None, 'missing_prepared_audio': True}
            return {'event': {k:v for k,v in current.items() if k != 'condition'},
                    'audio_parts': parts, 'audio_base64': parts[0] if parts else None,
                    'audio_fallback_key': fallback, 'spoken_text': ' '.join(spoken),
                    'audio_mime': 'audio/mpeg', 'dropped_parts': dropped,
                    'media_bindings':bindings,
                    'prepared_detail_omitted': bool(dropped), **({'audio_timing': timing} if timing else {})}
        # A cached mandatory sentence can play immediately during a cloud question.
        on_disk, cached_only = await asyncio.to_thread(coach.radio_audio_mode, event)
        current = await asyncio.to_thread(current_event)
        if current is None or audio_selection(current) != selected_audio:
            return {'event': None}
        # Background preparation may read existing audio only. It must never
        # acquire the cloud lock or synthesize while another call is speaking.
        prepared_only = event.get('immediate') or event.get('prepared_only')
        if (coach.custom_packs.has_selection(event.get('engineer','spotter')) and not on_disk
                and (not prepared_only or event.get('key') == 'straight_brief')):
            return {'event': None, 'missing_custom_audio': True}
        if prepared and not on_disk and not prepared_only:
            return {'busy': True, 'prepared_unavailable': True}
        if prepared_only and not on_disk:
            fallback = coach.prepared_lap_fallback(event)
            if fallback is None:
                selected_missing = (event.get('immediate') or event.get('deferred_lap')) and coach.custom_packs.has_selection(event.get('engineer', 'spotter'))
                return {'event': None, 'missing_custom_audio' if selected_missing else 'missing_prepared_audio': True}
            event, on_disk = fallback, True
        if event.get('control_recommendation',{}).get('setup') and not on_disk:
            # Setup advice uses prepared clips only. Never turn a deleted or
            # missing cache file into an automatic paid synthesis.
            return {'event':None}
        if not on_disk and coach.cloud_lock.locked():
            return {'busy': True}
        async with (contextlib.nullcontext() if on_disk else coach.cloud_lock):
            fallback = event if event.get('numeric_audio_missing') else None
            event = await asyncio.to_thread(current_event)
            if event is None or audio_selection(event) != selected_audio:
                return {'event': None}
            if fallback:
                event = fallback
            parts, dropped_parts, spoken, media_bindings = None, 0, None, []
            def render_current():
                latest = current_event()
                return latest is not None and audio_selection(latest) == selected_audio
            try:
                if event.get('control_recommendation',{}).get('setup'):
                    take=await prepared_take(event['engineer'],event['speech_text'])
                    audio=take['audio_base64'];spoken=[take['spoken_text']];media_bindings=[rendition_receipt(take)]
                elif event.get('control_attempt') or event.get('key') in ('control_tc_wheelspin','control_tc_exit','control_bias_corner'):
                    # Both clauses carry meaning. If either file vanished, suppress the whole call.
                    takes = [await prepared_take(event['engineer'], part)
                             for part in event.get('speech_parts') or [event['speech_text']]]
                    parts = [take['audio_base64'] for take in takes]
                    spoken = [take['spoken_text'] for take in takes]
                    media_bindings = [rendition_receipt(take) for take in takes]
                    audio = parts[0]
                elif event.get('speech_parts'):
                    parts, dropped_parts, spoken, media_bindings = await coach.radio_audio_parts(event, cached_only, selected_audio[2], render_current)
                    audio = parts[0]
                elif event.get('speech_text'):
                    rendition = await asyncio.to_thread(coach.fixed_audio.rendition, event['engineer'], event['speech_text'],
                        prepared_only=bool(prepared_only), require_selected=bool(event.get('immediate') or event.get('deferred_lap')))
                    audio = rendition['audio_base64']
                    spoken = [rendition['spoken_text']]
                    media_bindings = [rendition_receipt(rendition)]
                elif event.get('speech_key'):
                    audio = await asyncio.to_thread(coach.fixed_audio.clip, event['speech_key'])
                else:
                    audio = await asyncio.to_thread(coach.synthesize_answer, event['text'], event['engineer'])
            except Exception as exc:
                current = await asyncio.to_thread(current_event)
                if current is None or audio_selection(current) != selected_audio:
                    return {'event': None}
                if prepared_only and isinstance(exc, (OSError, ValueError)):
                    strict = event.get('control_attempt') or event.get('key') == 'straight_brief' or event.get('immediate') or event.get('deferred_lap')
                    selected_missing = strict and coach.custom_packs.has_selection(event.get('engineer', 'spotter'))
                    return {'event': None, 'missing_custom_audio' if selected_missing else 'missing_prepared_audio': True}
                if (event.get('formation_opening') is True and event.get('key') == 'formation_brief'
                        and event.get('engineer') == 'race' and not prepared and not prepared_only
                        and current == event):
                    # Distinguish a failed renderer from unrelated 422 validation errors.
                    raise HTTPException(status_code=422, detail={'code': 'formation_preparation_failed'}) from exc
                raise HTTPException(status_code=422, detail=service_error(exc)) from exc
            # Urgent calls interrupt; measuring their whole sentence must not
            # add another wait to the safety playback path.
            if not await asyncio.to_thread(render_current):
                return {'event':None}
            timing = (await asyncio.to_thread(prepared_audio_timing, parts or audio)
                      if event.get('priority', 0) < 2 else None)
            def checked_audio():
                current = current_event()
                if current is None or audio_selection(current) != selected_audio:
                    return {'event': None}
                if current.get('control_attempt'):
                    with coach.live.lock:
                        radio = coach.live.radio
                        attempt = radio._deliveries.get(current['id'], {}).get('control_attempt')
                        if not attempt or not radio.valid(current, coach.live.clock()):
                            return {'event': None}
                        if dropped_parts or not attempt.same_audio(timing):
                            return {'event': None, 'missing_prepared_audio': True}
                if current.get('key') == 'control_tc_exit':
                    from tc_exit_coach import exit_audio_fits
                    if not exit_audio_fits(timing):
                        return {'event': None}
                if current.get('key') == 'straight_brief':
                    # Recheck actual retained bytes after asynchronous preparation.
                    required = prepared_speech_budget(timing, current['engineer'], getattr(coach.live.radio, 'brief_playback', None))
                    with coach.live.lock:
                        now = coach.live.clock()
                        age = now - coach.live.radio.last_sample if coach.live.radio.last_sample is not None else math.inf
                        if not straight_speech_fits(coach.live.radio.latest, required, age):
                            return {'event': None, **({'missing_prepared_audio': True} if timing is None else {})}
                    current = {**current, 'speech_required_s': required, 'brief_audio_timing': timing}
                return {'event': current}
            checked = await asyncio.to_thread(checked_audio)
            current = checked['event']
            if current is None:
                return checked
            if event.get('numeric_audio_missing'):
                current = {**current, **{key:event[key] for key in ('spoken_text','speech_text','numeric_audio_missing')},
                           'speech_parts':None}
            if spoken:
                current = {**current,'spoken_text':' '.join(spoken),'speech_parts':spoken}
            return {'event': {k: v for k, v in current.items() if k != 'condition'}, 'audio_base64': audio,
                    'audio_parts': parts, 'audio_mime': 'audio/mpeg', 'dropped_parts': dropped_parts,
                    'media_bindings':media_bindings,
                    **({'audio_timing': timing} if timing else {})}

    @router.post('/spotter/radio/{identifier}/ack')
    def acknowledge_radio(identifier: str, payload: RadioAttemptAck | None = None):
        with coach.live.lock:
            evidence = ({'status': payload.status, 'playback': payload.playback.model_dump(exclude_none=True) if payload.playback else None}
                        if payload is not None else {})
            return {'accepted': coach.live.radio.ack(identifier, coach.live.clock(), **evidence)}

    # Create these inside the async context, once per router. A long file read
    # can exhaust asyncio's default executor. Sync HTTP routes can independently
    # exhaust AnyIO's default limiter. Neither should queue the live stream or
    # its health probe. Both still take the live lock off the event loop.
    @lru_cache(maxsize=1)
    def spotter_workers():
        return anyio.CapacityLimiter(2), anyio.CapacityLimiter(1)

    @router.get('/spotter/link-health')
    async def spotter_link_health():
        _, health_workers = spotter_workers()
        return await anyio.to_thread.run_sync(coach.live.spotter_link_health, limiter=health_workers)

    @router.websocket('/spotter/events')
    async def spotter_events(socket: WebSocket):
        await socket.accept()
        def initial_view():
            with coach.live.lock:
                coach.live.radio.welcome(coach.live.clock())
            return coach.live.spotter_status()
        # Waiting for the live lock on the ASGI thread also freezes HTTP health
        # replies and WebSocket close/ping processing, even with a healthy source.
        stream_workers, _ = spotter_workers()
        view = await anyio.to_thread.run_sync(initial_view, limiter=stream_workers)
        serial = view['serial']
        sent_at, signature = time.monotonic(), None
        compact = socket.query_params.get('compact') == '1'
        previous = None

        def should_publish(state):
            nonlocal serial, signature
            serial = state['serial']
            drill = state.get('drill') or {}
            current = (state['active'], state['raw_state'], state['state'], state['run_id'], state.get('link_state'),
                       drill.get('active'), drill.get('serial'), drill.get('cue_serial'))
            if current != signature or state['events'] or time.monotonic() - sent_at >= .1:
                signature = current
                return True
            return False

        try:
            if compact:
                previous = view
                view = {**compact_spotter_frame(view), 'compact': True}
            await socket.send_json({'type': 'ready', **view, 'events': [], 'backend_version': backend_version})
            while True:
                snapshot = partial(coach.live.spotter_status, after=serial, should_publish=should_publish)
                view = await anyio.to_thread.run_sync(snapshot, limiter=stream_workers)
                if view is not None:
                    if compact:
                        previous, view = view, compact_spotter_frame(view, previous)
                    await socket.send_json({'type': 'spotter', **view, 'backend_version': backend_version})
                    sent_at = time.monotonic()
                await asyncio.sleep(.02)
        except (WebSocketDisconnect, RuntimeError, OSError):
            pass

    @router.get('/status')
    def status(request: Request, after: int = 0):
        # Only the desktop poll opts out of the class table. Questions, saved
        # notes, other clients and old screens keep the complete projection.
        panel = request.headers.get('accept') == 'application/json; profile=live-panel'
        live_status = coach.live.status(after=max(0, after), include_class_cars=not panel)
        # Context is retained server-side for /captures; polling only needs key edges.
        live_status['hotkey_events'] = [{k: v for k, v in event.items() if k != 'context'}
                                       for event in live_status['hotkey_events']]
        result = {**live_status, 'radio_buttons_enabled': any(buttons.maps.values()), 'speech': coach.speech.status(),
                  'engineers': {k: {**v, 'voice': coach.custom_packs.loaded[coach.custom_packs.selections[k]][0]['name']
                                    if coach.custom_packs.has_selection(k) else role_voice(k)} for k, v in ROLES.items()},
                  'ai_available': coach.ai_client is not None, 'model': coach.model, 'storage_available': coach.store.available}
        # Encode this bounded snapshot off the ASGI event loop, after releasing
        # live.lock. Keep FastAPI's serializer for non-native extension values.
        headers = {'Cache-Control': 'private, no-store', 'Vary': 'Accept'}
        try:
            return JSONResponse(result, headers=headers)
        except TypeError:
            return JSONResponse(jsonable_encoder(result), headers=headers)

    @router.post('/captures')
    def capture(hotkey_serial: int | None = None):
        return coach.capture(hotkey_serial)

    @router.websocket('/events')
    async def events(socket: WebSocket):
        await socket.accept()
        serial = (await asyncio.to_thread(coach.live.hotkey_state))['hotkey_serial']
        heartbeat = time.monotonic()
        try:
            await socket.send_json({'type': 'ready', 'serial': serial})
            while True:
                status = await asyncio.to_thread(coach.live.hotkey_state, after=serial)
                for event in status['hotkey_events']:
                    serial = event['serial']
                    await socket.send_json({'type': 'ptt', 'serial': serial, 'down': event['down'], 'at': event['at']})
                if time.monotonic() - heartbeat > 1:
                    await socket.send_json({'type': 'heartbeat'})
                    heartbeat = time.monotonic()
                await asyncio.sleep(.03)
        except (WebSocketDisconnect, RuntimeError, OSError):
            pass

    @router.post('/utterances')
    async def utterance(payload: Utterance):
        return await coach.utterance(payload)

    @router.post('/reports')
    async def reports(payload: ReportRequest):
        return await coach.report(payload)

    @router.post('/reports/{note_id}/ack')
    def acknowledge_report(note_id: str, payload: ReportAcknowledgement | None = None):
        return coach.acknowledge_report(note_id, audio_completed=bool(payload and payload.audio_completed))

    @router.post('/reports/{note_id}/fuel-current')
    def confirm_fuel_report(note_id: str):
        return coach.confirm_fuel_report(note_id)

    @router.post('/voices/{role}/test')
    async def test_voice(role: str):
        if role not in ROLES:
            raise HTTPException(status_code=404, detail='엔지니어를 확인하세요.')
        async with coach.cloud_lock:
            try:
                if coach.custom_packs.has_selection(role):
                    sample=await asyncio.to_thread(coach.custom_packs.preview,coach.custom_packs.selections[role],role)
                    return {'engineer':role,**sample}
                audio = await asyncio.to_thread(coach.fixed_audio.clip, 'preview_' + role)
                return {'engineer': role, 'audio_base64': audio}
            except Exception as exc:
                raise HTTPException(status_code=422, detail=service_error(exc)) from exc

    @router.get('/notes')
    def notes():
        return {'notes': [public_note(note) for note in coach.store.list()]}

    @router.patch('/notes/{note_id}')
    def edit(note_id: str, payload: NoteEdit):
        note = coach.store.get(note_id)
        if note is None:
            raise HTTPException(status_code=404, detail='대화 기록을 찾을 수 없습니다.')
        if payload.text is not None and not payload.text.strip():
            raise HTTPException(status_code=422, detail='메모 내용이 비어 있습니다.')
        if payload.filename:
            path = resolve_file(payload.filename)
            if path is None:
                raise HTTPException(status_code=404, detail='연결할 주행 파일을 찾을 수 없습니다.')
            telemetry = repository.load(path)
            identity = file_identity(telemetry)
            original = note.get('context', {}).get('identity') or {}
            if original and not identity_compatible(original, identity):
                raise HTTPException(status_code=422, detail='대화와 파일의 차량·트랙·레이아웃이 다릅니다.')
            if payload.lap_number is None or payload.distance_pct is None or not any(l.lap_number == payload.lap_number for l in telemetry.laps):
                raise HTTPException(status_code=422, detail='해당 파일의 랩과 코너 위치를 선택하세요.')
            key = recording_key(telemetry)
            coach.store.link(note_id, path.name, key, 'MANUAL', payload.lap_number, payload.distance_pct)
        elif payload.lap_number is not None or payload.distance_pct is not None:
            raise HTTPException(status_code=422, detail='위치 수정에는 주행 파일도 필요합니다.')
        if payload.text is not None:
            note = coach.store.update(note_id, text=payload.text.strip())
        return {'note': public_note(note), 'linked': bool(payload.filename)}

    app.include_router(router)
