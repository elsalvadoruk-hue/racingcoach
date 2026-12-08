"""Constant-size local pipeline evidence; simulation and wall clocks stay separate."""
import math
import hashlib
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def source_fingerprint():
    digest = hashlib.sha256()
    try:
        for name in ('live_pipeline_diagnostics.py','live_telemetry.py','race_radio.py','radio_policy.py','voice_coach.py',
                     'live_formation.py','radio_button_input.py','radio_buttons.py','speech_shortcuts.py','speech_timing.py','speech_window_cache.py',
                     'application_runtime.py','asgi_watchdog.py','local_speech.py','local_question_dialogue.py',
                     'radio_audio.py','spotter.py','number_splice.py','local_speech_worker.py',
                     'speech_input.py','speech_capture_diagnostics.py'):
            digest.update(name.encode('ascii')+b'\0')
            digest.update(Path(__file__).with_name(name).read_bytes().replace(b'\r\n',b'\n'))
    except OSError:
        return None
    return digest.hexdigest()


def finite(value):
    try:
        return value if type(value) in (int, float) and math.isfinite(value) else None
    except OverflowError:
        return None


def milliseconds(value):
    return round(min(value,604800.)*1000,3) if value is not None and value >= 0 else None


class PipelineDiagnostics:
    def __init__(self):
        self.latest = None
        self.previous_mono = self.previous_source = None
        self.fingerprint = source_fingerprint()

    def observe(self, run, game, source, wall, mono, elapsed):
        if not isinstance(run, str) or not run or len(run) > 100 or game not in ('iracing','lmu'):
            return
        source, wall, mono, elapsed = map(finite, (source, wall, mono, elapsed))
        if wall is None or mono is None or elapsed is None or elapsed < 0:
            return
        previous = self.latest
        if not previous or previous['run_id'] != run or previous['game'] != game:
            previous = None
            self.previous_mono = self.previous_source = None
        gap = mono - self.previous_mono if self.previous_mono is not None else None
        source_gap = source - self.previous_source if source is not None and self.previous_source is not None else None
        self.latest = dict(version=1, scope='LATEST_BACKEND_READ', run_id=run, game=game,
                           source_fingerprint=self.fingerprint, source_fingerprint_basis='disk_at_observer_creation',
                           source_basis='accepted_live_sample_this_read' if source is not None else 'unavailable_this_read',
                           read_started_at=wall, source_session_time_s=source,
                           source_gap_ms=milliseconds(source_gap) if source_gap is not None and source_gap > 0 else None,
                           read_start_gap_ms=milliseconds(gap),
                           read_elapsed_ms=milliseconds(elapsed),
                           samples=(previous['samples'] if previous else 0)+1,
                           source_nonadvancing=(previous['source_nonadvancing'] if previous else 0)
                                + int(source_gap is not None and source_gap <= 0),
                           max_read_gap_ms=max(previous['max_read_gap_ms'] if previous else 0.,
                                               milliseconds(gap) or 0.),
                           max_read_elapsed_ms=max(previous['max_read_elapsed_ms'] if previous else 0.,milliseconds(elapsed)))
        self.previous_mono, self.previous_source = mono, source

    def snapshot(self):
        return dict(self.latest) if self.latest else None
