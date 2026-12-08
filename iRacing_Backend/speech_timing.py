"""Read timing from the exact selected audio bytes; never synthesize or mutate audio."""
import base64
from collections import OrderedDict
import hashlib
import io
import math
import threading

MAX_ENCODED_BYTES = 8 * 1024 * 1024
MAX_PARTS = 32
MAX_TIMING_CACHE_ENTRIES = 512
_TIMING_CACHE = OrderedDict()
_TIMING_CACHE_LOCK = threading.Lock()
_NOT_CACHED = object()


def _part_info(encoded):
    if not isinstance(encoded, str) or not 0 < len(encoded) <= MAX_ENCODED_BYTES:
        return None
    # Validate before hashing the argument. A malformed local payload
    # has unknown timing; it must not reject an otherwise usable manifest.
    return _encoded_part_info(encoded)


def _encoded_part_info(encoded):
    if encoded.startswith('data:'):
        _, separator, payload = encoded.partition(',')
        if not separator:
            return None
    else:
        payload = encoded
    try:
        key = (len(payload), hashlib.sha256(payload.encode('ascii')).digest())
    except UnicodeEncodeError:
        return None
    # Keep only content identities and small timing metadata. Selected audio
    # buffers belong to the caller, including when a voice pack is replaced.
    with _TIMING_CACHE_LOCK:
        cached = _TIMING_CACHE.get(key, _NOT_CACHED)
        if cached is not _NOT_CACHED:
            _TIMING_CACHE.move_to_end(key)
            return cached
    result = None
    try:
        import soundfile as sf
        raw = base64.b64decode(payload, validate=True)
        seconds = sf.info(io.BytesIO(raw)).duration
        if math.isfinite(seconds) and 0 < seconds <= 120:
            result = seconds, hashlib.sha256(raw).hexdigest()
    except (ImportError, OSError, RuntimeError, TypeError, ValueError):
        pass
    # Decode outside the lock: unrelated clips can be measured concurrently.
    with _TIMING_CACHE_LOCK:
        _TIMING_CACHE[key] = result
        _TIMING_CACHE.move_to_end(key)
        if len(_TIMING_CACHE) > MAX_TIMING_CACHE_ENTRIES:
            _TIMING_CACHE.popitem(last=False)
    return result


def prepared_clip_seconds(encoded):
    info = _part_info(encoded)
    return info[0] if info else None


def prepared_audio_timing(audio):
    """All retained parts, in playback order; one unknown part withdraws timing."""
    parts = audio if isinstance(audio, (list, tuple)) else [audio]
    if not 0 < len(parts) <= MAX_PARTS:
        return None
    measured = [_part_info(part) for part in parts]
    if any(part is None for part in measured):
        return None
    return {'version': 1, 'basis': 'selected_audio_bytes',
            'duration_s': round(sum(part[0] for part in measured), 6),
            'part_seconds': [round(part[0], 6) for part in measured],
            'part_sha256': [part[1] for part in measured]}


def timed_spotter_manifest(manifest):
    """Only measured clips gain timing; old/unreadable manifests remain usable."""
    def timed(clip):
        result = {key: value for key, value in clip.items() if key != 'audio_timing'}
        timing = prepared_audio_timing(clip.get('audio_base64'))
        if timing is not None:
            result['audio_timing'] = timing
        if clip.get('variants'):
            result['variants'] = [timed(variant) for variant in clip['variants']]
        return result
    return {**manifest, 'clips': {key: timed(clip) for key, clip in manifest.get('clips', {}).items()}}
