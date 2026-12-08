"""Allowlisted, finite capture metadata shared by API storage and export."""
from typing import Literal
from pydantic import BaseModel, Field, ValidationError
from uuid import UUID


class InputSettings(BaseModel):
    echoCancellation: bool | None = Field(default=None, strict=True)
    noiseSuppression: bool | None = Field(default=None, strict=True)
    autoGainControl: bool | None = Field(default=None, strict=True)
    sampleRate: int | None = Field(default=None, ge=8000, le=384000, strict=True)
    channelCount: int | None = Field(default=None, ge=1, le=32, strict=True)


class InputProcessing(BaseModel):
    profile: Literal['standard', 'echo_off', 'echo_only', 'raw'] | None = None
    requested: InputSettings | None = None
    effective: InputSettings | None = None


class CaptureDiagnostics(BaseModel):
    capture_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False, strict=True)
    open_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False, strict=True)
    input_ready_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False, strict=True)
    context_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False, strict=True)
    release_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False, strict=True)
    finish_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False, strict=True)
    ready_cue_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False, strict=True)
    shortcut_queue_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False, strict=True)
    shortcut_transport_ms: float | None = Field(default=None, ge=0, le=120000, allow_inf_nan=False, strict=True)
    source: Literal['native', 'keyboard', 'button'] | None = None
    frontend_asset: str | None = Field(default=None, pattern=r'^main\.[a-fA-F0-9]{8,64}\.js$')
    frontend_version: str | None = Field(default=None, max_length=24, pattern=r'^\d+\.\d+\.\d+$')
    processing: InputProcessing | None = None
    track_state: Literal['live', 'ended'] | None = None
    track_muted: bool | None = Field(default=None, strict=True)
    track_enabled: bool | None = Field(default=None, strict=True)
    context_state: Literal['running', 'suspended', 'interrupted', 'closed'] | None = None


class AudioQuality(BaseModel):
    version: Literal[1] | None = None
    sample_count: int | None = Field(default=None, ge=1, le=160000, strict=True)
    duration_ms: float | None = Field(default=None, ge=0, le=10000, allow_inf_nan=False, strict=True)
    rms: float | None = Field(default=None, ge=0, le=16, allow_inf_nan=False, strict=True)
    peak: float | None = Field(default=None, ge=0, le=16, allow_inf_nan=False, strict=True)
    max_window_rms: float | None = Field(default=None, ge=0, le=16, allow_inf_nan=False, strict=True)
    active_ms: float | None = Field(default=None, ge=0, le=10000, allow_inf_nan=False, strict=True)
    longest_active_ms: float | None = Field(default=None, ge=0, le=10000, allow_inf_nan=False, strict=True)
    zero_ratio: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False, strict=True)
    clipped_ratio: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False, strict=True)
    threshold: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False, strict=True)
    window_ms: Literal[20] | None = None
    minimum_active_ms: Literal[120] | None = None
    gate: Literal['full_clip', 'sustained_window', 'below_threshold', 'invalid_signal'] | None = None
    basis: Literal['decoded_pcm', 'denoised_pcm'] | None = None


def trace_id(value):
    if not isinstance(value, str) or not 32 <= len(value) <= 36:
        return None
    try:
        return str(UUID(value))
    except ValueError:
        return None


def safe_fields(detail):
    output = {}
    for key, model in (('capture', CaptureDiagnostics), ('audio_quality', AudioQuality)):
        raw = detail.get(key)
        if isinstance(raw, BaseModel):
            raw = raw.model_dump(exclude_none=True)
        if isinstance(raw, dict):
            try:
                value = model.model_validate(raw).model_dump(exclude_none=True)
            except (ValidationError, ValueError):
                continue
            if value:
                output[key] = value
    fingerprint = detail.get('recognizer_fingerprint')
    if isinstance(fingerprint, str) and len(fingerprint) == 64 and all(c in '0123456789abcdef' for c in fingerprint):
        output['recognizer_fingerprint'] = fingerprint
    return output


def metadata(payload, result):
    return safe_fields({'capture': getattr(payload, 'delivery', None),
                        'audio_quality': result.get('audio_quality'),
                        'recognizer_fingerprint': result.get('recognizer_fingerprint')})


def input_guidance(quality):
    if not quality or quality.get('gate') != 'below_threshold':
        return ''
    if quality.get('peak') == 0 and quality.get('rms') == 0 and quality.get('zero_ratio') == 1:
        return '녹음에 소리 신호가 없습니다. 선택한 마이크와 음소거 설정을 확인하세요.'
    return '녹음 음량이 작아 인식을 시작하지 못했습니다. 마이크를 가까이 두고 준비음 뒤에 한 문장 말해주세요.'
