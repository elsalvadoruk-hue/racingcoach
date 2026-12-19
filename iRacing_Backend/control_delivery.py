"""One playback attempt at a time for a single, still-current control opportunity."""
from math import isfinite

from control_evidence import fresh, mechanical_settings
from radio_policy import prepared_speech_budget, straight_speech_fits


# The speech budget already includes 0.5 s for prediction error and 50 ms
# per join. Hold an extra half-second at selection for transport/preparation.
DRIVER_SECONDS = 3.5
PREPARE_SECONDS = .5


def tc_trial(level, crossed_line=False):
    """The two existing recordings refer to different laps."""
    if crossed_line:
        return f'이번 랩에서 TC {level}번 써보세요.'
    return f'다음 랩 TC {level}번을 시험해 보세요.'


def selected_timing(radio, parts):
    """Read the bounded asynchronous metadata cache only, never a file."""
    lookup = getattr(radio, 'brief_audio_state', None)
    if not callable(lookup):
        return None, False
    result = lookup('coach', parts)
    timing = result.get('timing')
    if (prepared_speech_budget(timing, 'coach') is None
            or len(timing['part_seconds']) != len(parts)
            or len(timing.get('part_sha256') or ()) != len(parts)
            or timing.get('selection_generation') is None
            or timing['selection_generation'] != radio.brief_audio_generation('coach')):
        return None, bool(result.get('pending'))
    return timing, False


def control_required(timing, *, preparing=False):
    duration = prepared_speech_budget(timing, 'coach')
    if duration is None:
        return None
    return duration + DRIVER_SECONDS + (PREPARE_SECONDS if preparing else 0.)


def control_fits(s, timing, *, age=0., preparing=False, until=None):
    required = control_required(timing, preparing=preparing)
    if required is None:
        return False
    limit = s.get('control_workload_in_s', s.get('workload_in_s'))
    return ((until is None or until >= required)
            and straight_speech_fits(s, required, age)
            and type(limit) in (int, float) and isfinite(limit) and limit-age >= required)


def _signature(radio, sample):
    return (radio.run_id, radio.control_revision, radio.metadata.get('session_type'),
            radio.metadata.get('car_rule_set'), radio.metadata.get('car_rule_set_known'),
            sample.get('session_num'), sample.get('lap_number'), sample.get('setup_fixed'),
            sample.get('tc_setting'), sample.get('abs_setting'),
            sample.get('brake_bias'), sample.get('tire_compound'), sample.get('track_wetness'),
            sample.get('incidents'), sample.get('on_pit_road'), sample.get('tire_set_id'),
            mechanical_settings(sample))


class ControlAttempt:
    """The producer owns the evidence deadline. A queue timeout alone proves no outcome."""

    def __init__(self, radio, sample, control, opportunity):
        self.control = control
        self.opportunity = opportunity
        self.signature = _signature(radio, sample)
        self.last = sample['session_time']
        self.number = 0
        self.retry_at = None
        self.closed = False
        self.started = False
        self.started_id = None

    def register(self, radio, event, timing, *, pit=False, target=None):
        self.number += 1
        self.retry_at = None
        self.pit = pit
        self.timing = timing
        self.identifier = event['id']
        self.expires = event['expires_at']
        event['control_attempt'] = self.number
        self.level = event['control_level']
        event['control_window'] = 'pit' if pit else 'straight'
        event['control_parts'] = len(timing['part_seconds'])
        event['speech_required_s'] = prepared_speech_budget(timing, 'coach') + (0 if pit else DRIVER_SECONDS)
        radio.track_delivery(event)
        radio._deliveries[self.identifier].update(control_attempt=self, attempt_number=self.number)
        log = radio.control_trials
        log.trace(self.control, self.opportunity, 'audio_ready', radio.latest, self.level)
        if self.number > 1:
            log.trace(self.control, self.opportunity, 'retry', radio.latest, self.level, self.number)
        field = {'tc':'tc_setting','abs':'abs_setting','brake_bias':'brake_bias'}[self.control]
        log.trace(self.control, self.opportunity, 'queued', radio.latest, self.level, self.number,
                  initial=radio.latest.get(field), target=target, required=event['speech_required_s'],
                  serial=event['serial'])

    def observe(self, radio, sample):
        stamp = sample['session_time']
        if (not 0 <= stamp - self.last <= .2 or self.signature != _signature(radio, sample)
                or self.timing['selection_generation'] != radio.brief_audio_generation('coach')
                or not fresh(sample)
                or sample.get('on_track') is not True or sample.get('is_replay') is not False):
            self.closed = True
        self.last = stamp

    def ready(self, now):
        return not self.closed and self.retry_at is not None and now >= self.retry_at

    def same_sample_context(self, radio, sample):
        return (fresh(sample) and self.signature == _signature(radio, sample)
                and self.timing['selection_generation'] == radio.brief_audio_generation('coach'))

    def valid(self, radio, sample, event, now):
        return (not self.closed and self.retry_at is None and event['id'] == self.identifier
                and self.same_sample_context(radio, sample)
                and (self.pit or radio.last_sample is not None and
                     control_fits(sample, self.timing, age=now-radio.last_sample)))

    def same_audio(self, timing):
        return (prepared_speech_budget(timing, 'coach') is not None
                and timing.get('part_sha256') == self.timing['part_sha256']
                and timing['part_seconds'] == self.timing['part_seconds'])

    def feedback(self, identifier, status, now, reason='', playback=None):
        # A late negative belongs only to its attempt. A confirmed start consumes
        # this opportunity even when its queue entry has already disappeared.
        if status in ('started', 'completed') or (playback or {}).get('started') is True:
            if self.started_id is None:
                self.started_id = identifier
            self.started = self.closed = True
            return
        if identifier != self.identifier or self.closed:
            return
        if status in ('muted', 'cancelled', 'interrupted'):
            self.closed = True
            return
        if self.retry_at is not None or status not in ('failed', 'expired'):
            return
        before_start = (playback or {}).get('started') is False and not (playback or {}).get('part_index')
        # The browser won't begin a render in its last 250 ms. Wait through
        # the actual queue deadline even if that final report arrives early.
        short_budget = (reason == 'event_deadline_expired' and before_start
                        and now >= self.expires-.25)
        expired = (status == 'expired' and (now >= self.expires or short_budget)
                   and reason in ('', 'event_deadline_expired', 'no_playback_window')
                   and not (playback or {}).get('part_index'))
        failed = (status == 'failed' and before_start and reason in (
            'control_start_failed', 'audio_preparation', 'audio_preparation_busy', 'audio_preparation_timeout'))
        if self.number == 1 and isfinite(now) and (expired or failed):
            self.retry_at = (max(now, self.expires) if expired else now) + 1.
        else:
            self.closed = True
