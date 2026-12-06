"""Finite, owner-scoped HUD observations; no SDK, audio, learning or file writes.

Browser statements only describe its own question/audio state. They cannot
assert telemetry, reference coverage, physical validation, or HUD enablement.
"""
from __future__ import annotations

import math
import secrets
import threading
from time import monotonic
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

LEASE_S = 2.
FRESH_S = 1.
MAX_GAP_S = .10
REFERENCE_MAX_AGE_S = 2.
REFERENCE_ALIGNMENT_S = .2
REFERENCE_MAX_CLEAR_S = 12.
PEDAL_FLOAT32_EPS = 2.**-23
# Caution/local yellow plus red, debris, black/DQ/repair and session finish.
# Green and white flags are normal race states, not a visual-feedback veto.
# Servicible (0x40000) is a status qualifier, present throughout ordinary green
# laps; it is not itself a black flag or a request to enter the pits.
PRACTICAL_HAZARD_FLAGS = 0x1BC159


def finite(value):
    if type(value) not in (int, float):
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:
        return None


class SafetyIdentity(BaseModel):
    model_config = ConfigDict(extra='forbid')
    owner: str = Field(min_length=8, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')
    game: Literal['iracing', 'lmu']
    run_id: str = Field(min_length=1, max_length=256)


class SafetyRelease(SafetyIdentity):
    token: str = Field(min_length=32, max_length=32, pattern=r'^[0-9a-f]+$')


class SafetyObservation(SafetyRelease):
    sequence: StrictInt = Field(ge=1, le=2**53-1)
    visible: StrictBool
    focused: StrictBool | None
    audio_owner: StrictBool | None
    question_idle: StrictBool | None
    audio_idle: StrictBool | None
    urgent_idle: StrictBool | None


class SlipSafety:
    def __init__(self, *, clock=monotonic):
        self.clock = clock
        self.lock = threading.RLock()
        self.last_now = None
        self.lease = None
        self.frontend = None
        self.telemetry = None
        self.reference = None
        self.reference_reason = 'REFERENCE_WINDOW_UNOBSERVED'
        self.scope = None
        self.blocked_scope = None
        self.quiet_since = self.corner_exit_at = None
        self.previous = None
        self.last_reset = 'UNOBSERVED'

    def reset(self, reason='SOURCE_RESET'):
        with self.lock:
            self.lease = self.frontend = self.telemetry = self.previous = None
            self.reference = None
            self.reference_reason = 'REFERENCE_WINDOW_UNOBSERVED'
            self.scope = self.blocked_scope = None
            self.quiet_since = self.corner_exit_at = None
            self.last_reset = str(reason)[:96]

    def status(self):
        with self.lock:
            now = self._now()
            front = finite((self.frontend or {}).get('observed_at'))
            sample = finite((self.telemetry or {}).get('observed_at'))
            return dict(available=True, frontend_fresh=bool(self.lease and self.lease['expires'] > now
                        and front is not None and 0 <= now-front < FRESH_S),
                        telemetry_fresh=sample is not None and 0 <= now-sample < FRESH_S,
                        reason=self.last_reset if self.telemetry is None else None)

    def _now(self, now=None):
        actual = self.clock()
        value = actual if now is None else now
        if finite(value) is None or finite(actual) is None:
            raise ValueError('Invalid observation time')
        # Ingest carries the time captured at the start of its sample. An HTTP
        # observation can arrive meanwhile. That older sample is not a system
        # clock rewind and must not revoke the newer browser's finite lease.
        if self.last_now is not None and actual < self.last_now:
            self.lease = self.frontend = self.telemetry = self.previous = None
            self.reference = None
            self.reference_reason = 'REFERENCE_CLOCK_REWIND'
            self.quiet_since = self.corner_exit_at = None
        self.last_now = actual
        return value

    @staticmethod
    def _scope(identity):
        return identity.game, identity.run_id

    def claim(self, identity):
        with self.lock:
            now = self._now()
            if self.lease and self.lease['expires'] > now:
                if self.lease['owner'] != identity.owner or self.lease['scope'] != self._scope(identity):
                    raise ValueError('다른 앱 창의 표시 상태를 확인 중입니다.')
                return {'token': self.lease['token'], 'expires_ms': int(1000*(self.lease['expires']-now))}
            token = secrets.token_hex(16)
            self.lease = dict(owner=identity.owner, scope=self._scope(identity), token=token,
                              expires=now+LEASE_S, sequence=0)
            self.frontend = None
            return {'token': token, 'expires_ms': int(1000*LEASE_S)}

    def observe(self, observation):
        with self.lock:
            now = self._now()
            lease = self.lease
            if (not lease or lease['expires'] <= now or lease['owner'] != observation.owner
                    or lease['scope'] != self._scope(observation) or lease['token'] != observation.token):
                raise ValueError('표시 상태 연결을 다시 확인하세요.')
            if observation.sequence <= lease['sequence']:
                raise ValueError('이전 표시 상태는 적용하지 않습니다.')
            lease.update(expires=now+LEASE_S, sequence=observation.sequence)
            self.frontend = dict(observed_at=now, **{key: getattr(observation, key) for key in
                ('visible', 'focused', 'audio_owner', 'question_idle', 'audio_idle', 'urgent_idle')})
            return {'accepted': True, 'expires_ms': int(1000*LEASE_S)}

    def release(self, identity):
        with self.lock:
            if (self.lease and self.lease['owner'] == identity.owner
                    and self.lease['scope'] == self._scope(identity) and self.lease['token'] == identity.token):
                self.lease = self.frontend = None
                return True
            return False

    @staticmethod
    def _corner(sample, zones):
        pct = finite(sample.get('distance_pct'))
        if pct is None or not 0 <= pct < 1 or not isinstance(zones, (list, tuple)) or not 0 < len(zones) <= 512:
            return None, None
        entered = None
        for index, row in enumerate(zones):
            if not isinstance(row, dict):
                return None, None
            entry, exit_ = finite(row.get('entry_pct')), finite(row.get('exit_pct'))
            if entry is None or exit_ is None or not 0 <= entry < 1 or not 0 <= exit_ <= 1 or entry == exit_:
                return None, None
            inside = entry <= pct <= exit_ if entry < exit_ else pct >= entry or pct <= exit_
            if inside:
                entered = str(row.get('id', index))[:96]
        return entered is None, entered

    @staticmethod
    def _warnings(sample, game):
        warning = sample.get('engine_warnings')
        repair = [finite(sample.get(key)) for key in ('pit_repair_left_s', 'pit_optional_repair_left_s')]
        if type(warning) is not int or warning < 0 or any(value is None or value < 0 for value in repair):
            return None
        if warning or any(value > 0 for value in repair):
            return False
        if game == 'lmu':
            at, session = finite(sample.get('lmu_warning_sample_time')), finite(sample.get('session_time'))
            if (at is None or session is None or not 0 <= session-at < FRESH_S
                    or type(sample.get('lmu_parts_detached')) is not bool
                    or type(sample.get('lmu_overheating')) is not bool):
                return None
            return not sample['lmu_parts_detached'] and not sample['lmu_overheating']
        return True

    def observe_telemetry(self, sample, *, run_id, game, corner_zones=(), traffic_context=None,
                          warning_clear=None, reference_covered=None, reference_age_s=None,
                          observed_at=None, now=None, track_length_m=None):
        with self.lock:
            now = self._now(now)
            scope = game, run_id
            if scope != self.scope:
                self.scope = scope
                self.telemetry = self.previous = None
                self.reference = None
                self.reference_reason = 'REFERENCE_WINDOW_UNOBSERVED'
                self.quiet_since = self.corner_exit_at = self.blocked_scope = None
                if self.lease and self.lease['scope'] != scope:
                    self.lease = self.frontend = None
            at = finite(sample.get('wall_time') if observed_at is None else observed_at)
            session = finite(sample.get('session_time'))
            lap = sample.get('lap_number')
            previous = self.previous
            if (previous and (session is not None and session < previous['session']
                              or type(lap) is int and lap < previous['lap'])):
                self.blocked_scope = scope
            fresh = (game in ('iracing', 'lmu') and isinstance(run_id, str) and bool(run_id)
                     and at is not None and 0 <= now-at < FRESH_S
                     and session is not None and type(lap) is int and lap >= 0 and self.blocked_scope != scope)
            continuous = bool(fresh and previous and 0 < session-previous['session'] <= MAX_GAP_S+1e-8
                              and 0 < at-previous['at'] <= MAX_GAP_S+1e-8)
            outside, entered = self._corner(sample, corner_zones)
            if not continuous:
                self.quiet_since = self.corner_exit_at = None
            if continuous and previous['outside'] is False and outside is True:
                self.corner_exit_at = at
            if outside is not True:
                self.corner_exit_at = None
            speed, brake, throttle, steer = (finite(sample.get(key)) for key in
                                           ('speed_mps', 'brake', 'throttle', 'steering_rad'))
            steer_basis = 'angle'
            steer_limit, steer_rate = .12, .25
            if game == 'lmu' and steer is None:
                # Existing LMU speech policy supports lock ratio when the SDK
                # supplies no wheel range. Do not invent a steering angle.
                steer = finite(sample.get('steering_lock_ratio'))
                steer_basis = 'lock_ratio'
                steer_limit, steer_rate = .034, .25 * (.034 / .12)
            # Match the measured-pedal contract: float32 endpoint rounding is
            # not an abrupt input. The source sample itself remains unchanged.
            if brake is not None and -PEDAL_FLOAT32_EPS <= brake <= 1+PEDAL_FLOAT32_EPS:
                brake = min(1.,max(0.,brake))
            if throttle is not None and -PEDAL_FLOAT32_EPS <= throttle <= 1+PEDAL_FLOAT32_EPS:
                throttle = min(1.,max(0.,throttle))
            inputs = (fresh and speed is not None and speed >= 15 and brake is not None and 0 <= brake < .05
                      and throttle is not None and 0 <= throttle <= 1 and steer is not None and abs(steer) < steer_limit
                      and sample.get('on_track') is True and sample.get('on_pit_road') is False
                      and sample.get('is_replay') is False)
            if inputs and continuous:
                dt = session-previous['session']
                inputs = (previous.get('steer_basis', 'angle') == steer_basis
                          and all(previous[key] is not None and abs(value-previous[key])/dt <= limit
                             for key,value,limit in (('brake',brake,.5),('throttle',throttle,.8),('steer',steer,steer_rate))))
            if inputs:
                if self.quiet_since is None:
                    self.quiet_since = at
            else:
                self.quiet_since = None
            next_values = [finite(sample.get(key)) for key in ('workload_in_s','corner_in_s')]
            next_input = min(next_values) if all(value is not None and value >= 0 for value in next_values) else None
            # Visual feedback uses the actual next corner, independently of a
            # fastest-lap reference. Leave a margin for accelerating approach.
            length, pct = finite(track_length_m), finite(sample.get('distance_pct'))
            clear = None
            if (outside is True and length is not None and 100 <= length <= 100000
                    and pct is not None and speed is not None and speed >= 15):
                distance = min((row['entry_pct']-pct) % 1 for row in corner_zones) * length
                clear = max(0., distance / max(speed*1.15, speed+5.) - .5)
                known = [value for value in next_values if value is not None and value >= 0]
                if known:
                    clear = min(clear, *known)
            flags = sample.get('session_flags')
            warnings = warning_clear if type(warning_clear) is bool else self._warnings(sample, game)
            self.telemetry = dict(observed_at=at, session_time=session, lap_number=lap,
                source_fresh=fresh, on_track=sample.get('on_track') is True
                                  and sample.get('on_pit_road') is False, not_replay=sample.get('is_replay') is False,
                solo=True if traffic_context == 'SOLO' else False if traffic_context == 'TRAFFIC_PRESENT' else None,
                no_flags=flags == 0 if type(flags) is int and flags >= 0 else None, no_warning=warnings,
                outside_corner=outside, entered_corner=entered, quiet_inputs=bool(inputs),
                quiet_s=max(0., at-self.quiet_since) if inputs and self.quiet_since is not None else None,
                since_corner_s=max(0.,at-self.corner_exit_at) if fresh and self.corner_exit_at is not None else None,
                next_input_s=next_input, reference_covered=reference_covered is True,
                reference_age_s=finite(reference_age_s), practical_clear_s=clear,
                practical_no_flags=(flags & PRACTICAL_HAZARD_FLAGS) == 0 if type(flags) is int and flags >= 0 else None,
                practical_no_overlap=sample.get('car_left_right') == 1
                    if type(sample.get('car_left_right')) is int else None)
            self.previous = dict(at=at,session=session,lap=lap,outside=outside,brake=brake,throttle=throttle,
                                 steer=steer,steer_basis=steer_basis) if fresh else None

    def observe_reference(self, view, *, game, now=None):
        """Accept only the existing server-enriched card-window observation.

        This is an in-process contract, never a browser/API assertion. Coverage
        means a measured input-free interval from reference_clearance; the
        reference status's condition-score ``coverage`` is deliberately unused.
        The original telemetry wall/session times, not receipt time, age it.
        """
        with self.lock:
            now = self._now(now)
            if not isinstance(view, dict) or self.scope != (game, view.get('run_id')):
                return False  # An old run must not revoke a newer observation.
            sample = view.get('snapshot')
            sample = sample if isinstance(sample, dict) else {}
            window = view.get('card_window')
            window = window if isinstance(window, dict) else {}
            status = view.get('reference_status')
            identity = view.get('identity')
            at, session, clear = finite(view.get('_observed_at')), finite(sample.get('session_time')), finite(window.get('clear_s'))
            lap = sample.get('lap_number')
            current = self.telemetry or {}
            current_session = finite(current.get('session_time'))
            current_at = finite(current.get('observed_at'))
            old = self.reference
            if old and session is not None and session < old['session_time']:
                return False
            valid = (game in ('iracing','lmu') and view.get('connected') is True
                     and isinstance(identity, dict) and identity.get('game') == game
                     and isinstance(status, dict) and status.get('state') == 'READY'
                     and view.get('_aligned_reference') is not None
                     and sample.get('on_track') is True and sample.get('on_pit_road') is False
                     and sample.get('is_replay') is False
                     and at is not None and 0 <= now-at < FRESH_S
                     and session is not None and session >= 0 and finite(window.get('at')) == session
                     and type(lap) is int and 0 <= lap <= 100000
                     and type(window.get('lap')) is int and window['lap'] == lap
                     and clear is not None and 0 <= clear <= REFERENCE_MAX_CLEAR_S
                     and current.get('source_fresh') is True and self.blocked_scope != self.scope
                     and current_at is not None and 0 <= current_at-at <= REFERENCE_ALIGNMENT_S+1e-8
                     and current.get('lap_number') == lap and current_session is not None
                     and 0 <= current_session-session <= REFERENCE_ALIGNMENT_S+1e-8)
            if not valid:
                self.reference = None
                self.reference_reason = 'REFERENCE_WINDOW_UNVERIFIED'
                return False
            if old and old['lap'] == lap and old['session_time'] == session:
                # Repeated/retimed copies of one source sample cannot extend its
                # lease or claim more clear road. A shorter new observation vetoes.
                at, clear = min(at, old['observed_at']), min(clear, old['clear_s'])
            self.reference = dict(scope=self.scope, observed_at=at, session_time=session, lap=lap, clear_s=clear)
            self.reference_reason = None
            return True

    def _reference_context(self, result, scope, now):
        reference = self.reference
        result.setdefault('reference_covered', False)
        result.setdefault('reference_age_s', None)
        if reference is None:
            return None if result.get('reference_covered') is True else self.reference_reason
        result.update(reference_source='OVERLAY_CARD_WINDOW', reference_covered=False,
                      reference_age_s=None, reference_clearance_s=None)
        session = finite(result.get('session_time'))
        if (reference['scope'] != scope or reference['lap'] != result.get('lap_number')
                or session is None or session < reference['session_time']):
            return 'REFERENCE_SCOPE_OR_CLOCK_CHANGED'
        wall_age, source_age = now-reference['observed_at'], session-reference['session_time']
        if wall_age < 0:
            return 'REFERENCE_CLOCK_REWIND'
        age = max(wall_age, source_age)
        clear = max(0., reference['clear_s']-age)
        result.update(reference_age_s=age, reference_clearance_s=clear)
        # Existing learned workload/corner estimates still have to be present.
        # A reference cannot fill an unknown current safety input or lengthen it.
        lead = finite(result.get('next_input_s'))
        if lead is not None:
            result['next_input_s'] = min(lead, clear)
        if age > REFERENCE_MAX_AGE_S:
            return 'REFERENCE_WINDOW_STALE'
        if result.get('source_fresh') is not True:
            return 'REFERENCE_TELEMETRY_STALE'
        result['reference_covered'] = clear > 0
        return None if clear > 0 else 'REFERENCE_WINDOW_BUSY_OR_GAP'

    def context(self, run_id, game, *, now=None):
        with self.lock:
            now = self._now(now)
            scope = game, run_id
            result = dict(self.telemetry or {}) if self.scope == scope else {}
            at = finite(result.get('observed_at'))
            source_fresh = bool(result.get('source_fresh') is True and at is not None and 0 <= now-at < FRESH_S)
            result['source_fresh'] = source_fresh
            reference_reason = self._reference_context(result, scope, now)
            front = self.frontend or {}
            front_at = finite(front.get('observed_at'))
            front_fresh = bool(self.lease and self.lease['scope'] == scope and self.lease['expires'] > now
                               and front_at is not None and 0 <= now-front_at < FRESH_S)
            front_recent = bool(self.lease and self.lease['scope'] == scope and self.lease['expires'] > now
                                and front_at is not None and 0 <= now-front_at < LEASE_S)
            # Blur can mean the game has focus. It is explicitly observed, not
            # inferred as idle; hidden tabs, unknown focus and other audio owners
            # cannot attest that questions and audio are idle.
            frontend_valid = bool(front_fresh and front.get('visible') is True
                                  and type(front.get('focused')) is bool and front.get('audio_owner') is True)
            for target,key in (('no_question','question_idle'),('no_radio','audio_idle'),('no_urgent','urgent_idle')):
                result[target] = bool(frontend_valid and front.get(key) is True)
                # A hidden game-companion window cannot attest strict audio
                # readiness, but fresh known busy state still vetoes the HUD.
                # LiveViews separately requires observed backend queues idle.
                result['practical_frontend_'+target+'_busy'] = bool(front_recent and front.get(key) is not True)
            result['practical_observed_at'] = at if source_fresh else None
            clear = finite(result.get('practical_clear_s'))
            result['practical_clear_s'] = max(0., clear-(now-at)) if source_fresh and clear is not None else None
            result['observed_at'] = min(at,front_at) if source_fresh and front_fresh else None
            reasons = []
            if reference_reason: reasons.append(reference_reason)
            if not source_fresh: reasons.append('TELEMETRY_STALE_OR_UNKNOWN')
            if not frontend_valid: reasons.append('FRONTEND_STALE_OR_UNKNOWN')
            reasons.extend(key.upper() for key in ('no_question','no_radio','no_urgent','solo','no_flags','no_warning',
                                                   'quiet_inputs','outside_corner','reference_covered')
                           if result.get(key) is not True)
            result['unknown_reasons'] = reasons
            result['reason_codes'] = list(reasons)
            return result


def server_idle_observation(coach, buttons, run_id, game, *, clock=None):
    """Read current server work without taking coach.lock under live.lock.

    Button expiry uses monotonic time, independently of telemetry's wall clock.
    A claimed ticket can still be rendering or waiting to play.
    """
    result = dict(no_question=None, no_radio=None, no_urgent=None)
    try:
        busy = coach.cloud_lock.locked()
        result['no_question'] = not busy if type(busy) is bool else None
    except (AttributeError, TypeError):
        pass
    try:
        report_busy = coach.report_lock.locked()
        pending = buttons.pending
        if pending is None:
            button_busy = False
        elif not isinstance(pending, dict) or not isinstance(pending.get('run'), str) or pending.get('game') not in ('iracing','lmu'):
            button_busy = None
        elif pending['run'] != run_id or pending['game'] != game:
            button_busy = False
        else:
            expires, now = finite(pending.get('expires')), finite((clock or monotonic)())
            button_busy = now < expires if now is not None and expires is not None else None
        if type(report_busy) is bool and type(button_busy) is bool:
            result['no_radio'] = result['no_urgent'] = not (report_busy or button_busy)
    except (AttributeError, TypeError, ValueError, OverflowError):
        pass
    return result


def register(router, safety, context_provider):
    def current(payload):
        context = context_provider()
        if (not isinstance(context, dict) or context.get('connected') is not True
                or context.get('game') != payload.game or context.get('run_id') != payload.run_id):
            raise HTTPException(409, '현재 주행의 표시 상태만 전달할 수 있습니다.')

    @router.post('/slip-safety/claim')
    def claim(payload: SafetyIdentity):
        current(payload)
        try: return safety.claim(payload)
        except ValueError as exc: raise HTTPException(409, str(exc)) from exc

    @router.post('/slip-safety/observe')
    def observe(payload: SafetyObservation):
        current(payload)
        try: return safety.observe(payload)
        except ValueError as exc: raise HTTPException(409, str(exc)) from exc

    @router.post('/slip-safety/release')
    def release(payload: SafetyRelease):
        # A former run can release only its own token; never a newer owner.
        return {'released': safety.release(payload)}

    return safety
