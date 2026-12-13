"""Silent input validation, source-clock hygiene, and bounded channel diagnostics (M7/P8).

Raw presence never certifies physical polarity, wheel contact, or coaching
eligibility. Missing or invalid inputs remain None and are never coerced to
0 or False. Source timestamps are never replaced with wall or monotonic clocks.
"""
from __future__ import annotations

import math

MAX_ENGINE_RPM = 30000.0
MAX_WHEEL_ROTATION_RADPS = 1000.0
STALE_GAP_SECONDS = 0.5
CLOCK_SKEW_TOLERANCE_SECONDS = 0.05
CLUTCH_POLARITY_STATUS = 'UNVERIFIED_RAW'
ADAPTER_QUALITY_STATES = frozenset((
    'OK', 'ZERO_STOPPED', 'ZERO_UNCONFIRMED', 'ACTIVE', 'INACTIVE', 'MISSING', 'INVALID',
))


def _finite_real(value):
    if type(value) not in (int, float):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def valid_rpm(value):
    """Finite engine RPM in [0, 30000]; 0.0 is valid normal engine stop."""
    num = _finite_real(value)
    return num if num is not None and 0.0 <= num <= MAX_ENGINE_RPM else None


def valid_clutch(value):
    """Finite raw clutch ratio in [0, 1]; polarity is unverified across games."""
    num = _finite_real(value)
    return num if num is not None and 0.0 <= num <= 1.0 else None


def valid_bool_flag(value):
    """Strict bool or exact int 0/1; floats, other ints, strings and None stay None."""
    if type(value) is bool:
        return value
    if type(value) is int and value in (0, 1):
        return bool(value)
    return None


def valid_wheel_rotation_radps(value):
    """Finite wheel angular velocity in rad/s; sign is physically unverified."""
    num = _finite_real(value)
    return num if num is not None and abs(num) <= MAX_WHEEL_ROTATION_RADPS else None


def valid_source_timestamp(value):
    """Finite non-negative source clock timestamp in seconds."""
    num = _finite_real(value)
    return num if num is not None and num >= 0.0 else None


def valid_individual_phase(value):
    """LMU 1.5 mIndividualPhase integer in [0, 11]; never coerce bool."""
    return value if type(value) is int and 0 <= value <= 11 else None


def valid_session_tick(value):
    """Non-negative integer SDK tick counter; never coerce bool."""
    return value if type(value) is int and value >= 0 else None


def classify_rpm(raw_value):
    if raw_value is None:
        return None, 'MISSING'
    cleaned = valid_rpm(raw_value)
    if cleaned is None:
        return None, 'INVALID'
    return cleaned, ('ZERO_STOPPED' if cleaned == 0.0 else 'OK')


def classify_clutch(raw_value):
    if raw_value is None:
        return None, 'MISSING'
    cleaned = valid_clutch(raw_value)
    if cleaned is None:
        return None, 'INVALID'
    return cleaned, ('ZERO_UNCONFIRMED' if cleaned == 0.0 else 'OK')


def classify_bool_flag(raw_value, *, supported=True):
    if not supported:
        return None, 'UNSUPPORTED'
    if raw_value is None:
        return None, 'MISSING'
    cleaned = valid_bool_flag(raw_value)
    if cleaned is None:
        return None, 'INVALID'
    return cleaned, ('ACTIVE' if cleaned else 'INACTIVE')


def adapter_channel_quality(raw_value, cleaned_value, kind):
    """Bounded adapter quality enum preserving INVALID vs MISSING without leaking bad values.

    If raw_value is already None (absent or already nulled upstream), returns
    MISSING rather than fabricating INVALID.
    """
    if kind == 'rpm':
        if cleaned_value is not None:
            return 'ZERO_STOPPED' if cleaned_value == 0.0 else 'OK'
        return 'INVALID' if raw_value is not None else 'MISSING'
    if kind == 'clutch':
        if cleaned_value is not None:
            return 'ZERO_UNCONFIRMED' if cleaned_value == 0.0 else 'OK'
        return 'INVALID' if raw_value is not None else 'MISSING'
    if kind in ('abs_active', 'tc_active'):
        if cleaned_value is True:
            return 'ACTIVE'
        if cleaned_value is False:
            return 'INACTIVE'
        return 'INVALID' if raw_value is not None else 'MISSING'
    return 'MISSING'


def idle_input_channels_view():
    """Bounded unavailable status view when disconnected, stale, or reset."""
    return {
        'available': False,
        'run_id': None,
        'game': None,
        'ticks_observed': 0,
        'fresh_ticks': 0,
        'retransmitted_ticks': 0,
        'gap_ticks': 0,
        'stale_ticks': 0,
        'rewound_ticks': 0,
        'missing_source_time_ticks': 0,
        'last_source_time_s': None,
        'last_gap_s': None,
        'last_fresh': None,
        'last_retransmitted': None,
        'last_held': None,
        'last_stale': None,
        'last_rewound': None,
        'last_after_gap': None,
        'clutch_polarity': CLUTCH_POLARITY_STATUS,
        'physics_verified': False,
        'channels': {
            'rpm': InputChannelTracker._new_numeric_stats(),
            'clutch': InputChannelTracker._new_numeric_stats(),
            'abs_active': InputChannelTracker._new_flag_stats(),
            'tc_active': InputChannelTracker._new_flag_stats(),
        },
    }


def sanitize_run_metadata(meta):
    """Bound non-PII run metadata keys for journal LIFECYCLE rows."""
    if not isinstance(meta, dict):
        return None
    out = {}
    for key in ('track_path', 'car_path'):
        value = meta.get(key)
        if isinstance(value, str) and 0 < len(value.strip()) <= 256:
            out[key] = value.strip()
    version = meta.get('game_version')
    if type(version) is int and version > 0:
        out['game_version'] = version
    session_key = meta.get('session_key')
    if isinstance(session_key, str) and len(session_key) == 64 and all(c in '0123456789abcdef' for c in session_key):
        out['session_key'] = session_key
    return out or None


class InputChannelTracker:
    """Bounded O(1) per-run input validation and source-clock freshness observer."""

    def __init__(self):
        self.reset()

    def reset(self, run_id=None, game=None):
        self.run_id = run_id
        self.game = game
        self._last_source_time_s = None
        self._last_session_tick = None
        self.ticks_observed = 0
        self.fresh_ticks = 0
        self.retransmitted_ticks = 0
        self.gap_ticks = 0
        self.stale_ticks = 0
        self.rewound_ticks = 0
        self.missing_source_time_ticks = 0
        self.last_source_time_s = None
        self.last_gap_s = None
        self.last_fresh = None
        self.last_retransmitted = None
        self.last_held = None
        self.last_stale = None
        self.last_rewound = None
        self.last_after_gap = None
        self._channels = {
            'rpm': self._new_numeric_stats(),
            'clutch': self._new_numeric_stats(),
            'abs_active': self._new_flag_stats(),
            'tc_active': self._new_flag_stats(),
        }

    @staticmethod
    def _new_numeric_stats():
        return {'valid_count': 0, 'zero_count': 0, 'missing_count': 0,
                'invalid_count': 0, 'unsupported_count': 0,
                'last_state': None, 'last_source_time_s': None}

    @staticmethod
    def _new_flag_stats():
        return {'true_count': 0, 'false_count': 0, 'missing_count': 0,
                'invalid_count': 0, 'unsupported_count': 0,
                'last_state': None, 'last_source_time_s': None}

    def observe(self, *, run_id, game, session_time, raw_rpm, raw_clutch,
                raw_abs_active, raw_tc_active,
                telemetry_sample_time=None, telemetry_sample_time_present=False,
                telemetry_updated=None, session_tick=None, adapter_quality=None):
        if run_id != self.run_id or game != self.game:
            self.reset(run_id=run_id, game=game)

        if game == 'lmu' and telemetry_sample_time_present:
            source_time_s = valid_source_timestamp(telemetry_sample_time)
        else:
            source_time_s = valid_source_timestamp(session_time)

        tick = valid_session_tick(session_tick)
        gap_s = (source_time_s - self._last_source_time_s
                 if source_time_s is not None and self._last_source_time_s is not None else None)
        rewound = gap_s is not None and gap_s < 0.0
        same_time = gap_s is not None and gap_s == 0.0
        same_tick = (tick is not None and self._last_session_tick is not None
                     and tick == self._last_session_tick)
        retransmitted = (telemetry_updated is False) or same_time or same_tick
        held = retransmitted
        after_gap = gap_s is not None and gap_s > STALE_GAP_SECONDS
        session_t = valid_source_timestamp(session_time)
        clock_lag_stale = (
            game == 'lmu' and source_time_s is not None and session_t is not None
            and (session_t - source_time_s > STALE_GAP_SECONDS
                 or source_time_s - session_t > CLOCK_SKEW_TOLERANCE_SECONDS)
        )
        stale = (source_time_s is None) or rewound or retransmitted or clock_lag_stale
        fresh = (source_time_s is not None) and (not retransmitted) and (not rewound) and (not stale)

        self.ticks_observed += 1
        if source_time_s is None:
            self.missing_source_time_ticks += 1
        if retransmitted:
            self.retransmitted_ticks += 1
        if rewound:
            self.rewound_ticks += 1
        if after_gap:
            self.gap_ticks += 1
        if stale:
            self.stale_ticks += 1
        if fresh:
            self.fresh_ticks += 1

        if source_time_s is not None and not rewound:
            self._last_source_time_s = source_time_s
        if tick is not None:
            self._last_session_tick = tick

        rounded_gap = round(gap_s, 6) if gap_s is not None else None
        self.last_source_time_s = source_time_s
        self.last_gap_s = rounded_gap
        self.last_fresh = fresh
        self.last_retransmitted = retransmitted
        self.last_held = held
        self.last_stale = stale
        self.last_rewound = rewound
        self.last_after_gap = after_gap

        rpm_val, rpm_state = classify_rpm(raw_rpm)
        clutch_val, clutch_state = classify_clutch(raw_clutch)
        abs_val, abs_state = classify_bool_flag(raw_abs_active, supported=True)
        # Never guess an iRacing TC-active variable; only verified LMU adapter key is accepted.
        tc_val, tc_state = classify_bool_flag(raw_tc_active, supported=(game == 'lmu'))

        # Preserve bounded INVALID rejection reason from LMU adapter when public value is None.
        # Never fabricate INVALID from MISSING and never override iRacing TC UNSUPPORTED.
        if game == 'lmu' and isinstance(adapter_quality, dict):
            if rpm_state == 'MISSING' and adapter_quality.get('rpm') == 'INVALID':
                rpm_state = 'INVALID'
            if clutch_state == 'MISSING' and adapter_quality.get('clutch') == 'INVALID':
                clutch_state = 'INVALID'
            if abs_state == 'MISSING' and adapter_quality.get('abs_active') == 'INVALID':
                abs_state = 'INVALID'
            if tc_state == 'MISSING' and adapter_quality.get('tc_active') == 'INVALID':
                tc_state = 'INVALID'

        self._record_numeric('rpm', rpm_state, source_time_s)
        self._record_numeric('clutch', clutch_state, source_time_s)
        self._record_flag('abs_active', abs_state, source_time_s)
        self._record_flag('tc_active', tc_state, source_time_s)

        return {
            'rpm': rpm_val,
            'clutch': clutch_val,
            'abs_active': abs_val,
            'tc_active': tc_val,
            'input_sample_time_s': source_time_s,
            'input_gap_s': rounded_gap,
            'input_fresh': fresh,
            'input_retransmitted': retransmitted,
            'input_held': held,
            'input_stale': stale,
            'input_rewound': rewound,
            'input_after_gap': after_gap,
        }

    def _record_numeric(self, name, state, source_time_s):
        stats = self._channels[name]
        stats['last_state'] = state
        if state == 'OK':
            stats['valid_count'] += 1
            stats['last_source_time_s'] = source_time_s
        elif state in ('ZERO_STOPPED', 'ZERO_UNCONFIRMED'):
            stats['valid_count'] += 1
            stats['zero_count'] += 1
            stats['last_source_time_s'] = source_time_s
        elif state == 'MISSING':
            stats['missing_count'] += 1
        elif state == 'INVALID':
            stats['invalid_count'] += 1
        elif state == 'UNSUPPORTED':
            stats['unsupported_count'] += 1

    def _record_flag(self, name, state, source_time_s):
        stats = self._channels[name]
        stats['last_state'] = state
        if state == 'ACTIVE':
            stats['true_count'] += 1
            stats['last_source_time_s'] = source_time_s
        elif state == 'INACTIVE':
            stats['false_count'] += 1
            stats['last_source_time_s'] = source_time_s
        elif state == 'MISSING':
            stats['missing_count'] += 1
        elif state == 'INVALID':
            stats['invalid_count'] += 1
        elif state == 'UNSUPPORTED':
            stats['unsupported_count'] += 1

    def snapshot(self):
        return {
            'run_id': self.run_id,
            'game': self.game,
            'ticks_observed': self.ticks_observed,
            'fresh_ticks': self.fresh_ticks,
            'retransmitted_ticks': self.retransmitted_ticks,
            'gap_ticks': self.gap_ticks,
            'stale_ticks': self.stale_ticks,
            'rewound_ticks': self.rewound_ticks,
            'missing_source_time_ticks': self.missing_source_time_ticks,
            'last_source_time_s': self.last_source_time_s,
            'last_gap_s': self.last_gap_s,
            'last_fresh': self.last_fresh,
            'last_retransmitted': self.last_retransmitted,
            'last_held': self.last_held,
            'last_stale': self.last_stale,
            'last_rewound': self.last_rewound,
            'last_after_gap': self.last_after_gap,
            'clutch_polarity': CLUTCH_POLARITY_STATUS,
            'physics_verified': False,
            'channels': {name: dict(stats) for name, stats in self._channels.items()},
        }
