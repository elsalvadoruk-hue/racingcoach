"""Private live HUD delivery with separate descriptive and validated capabilities.

Practical observations consume only the source owner's current publication.
They do not grant physical validation, learning or action/coaching permission.
"""
from __future__ import annotations

from dataclasses import dataclass
from copy import deepcopy
from time import monotonic

from slip_delivery import SlipDeliveryReplay
from slip_events import build_exit_feedback, build_feedback, clean_exit_observation
from slip_history import clean_pass, finite, digest
from slip_practical import build_practical_feedback, build_practical_exit_feedback, clean_practical_presentation, practical_source_allowed


class PracticalSlipDelivery:
    """Bounded display policy for descriptive estimates, independent of a reference."""
    def __init__(self):
        self.reset(0)

    def reset(self, epoch):
        self.epoch, self.lap = epoch, None
        self.pending, self.active, self.seen = [], None, set()
        self.invalidated = set()
        self.last_now = self.last_card_at = None
        self.cards = 0
        self.blocked = False
        self.last_reason = 'WAITING_FOR_OBSERVATION'

    def clear(self, reason):
        self.pending.clear()
        self.active = None
        self.last_reason = reason

    def invalidate_lap(self, session, lap):
        if (not isinstance(session, str) or not 0 < len(session) <= 256
                or type(lap) is not int or not 0 <= lap <= 100000):
            return
        self.invalidated.add((session, lap))
        self.invalidated = set(sorted(self.invalidated, key=lambda pair: pair[1])[-256:])
        def affected(item):
            return (session, lap) in item['laps']
        self.pending = [item for item in self.pending if not affected(item)]
        if self.active and affected(self.active):
            self.active = None
        self.last_reason = 'LAP_INVALIDATED'

    def _prepare(self, now, context, preferences):
        if not isinstance(context, dict) or finite(now) is None or now < 0:
            self.clear('INVALID_CONTEXT'); return False
        epoch, lap = context.get('epoch'), context.get('lap')
        if (type(epoch) is not int or epoch != self.epoch or type(lap) is not int
                or not 0 <= lap <= 100000):
            self.clear('INVALID_SCOPE'); return False
        if (self.last_now is not None and now < self.last_now
                or self.lap is not None and lap < self.lap):
            self.blocked = True
        self.last_now = now
        if self.blocked:
            self.clear('CLOCK_GENERATION_BLOCKED'); return False
        if lap != self.lap:
            self.clear('LAP_CHANGED')
            self.lap, self.cards, self.seen = lap, 0, set()
        self.pending = [item for item in self.pending if preferences.get(item['presentation']['kind']) is True]
        if self.active and preferences.get(self.active['presentation']['kind']) is not True:
            self.active = None
        required = ('enabled', 'on_track', 'not_replay', 'source_fresh', 'no_warning',
                    'practical_no_flags', 'practical_no_overlap',
                    'practical_no_question', 'practical_no_radio', 'practical_no_urgent')
        if not all(context.get(key) is True for key in required):
            self.clear('PRIORITY_OR_SAFETY'); return False
        # A new observation may wait for corner exit/steady inputs. Once shown,
        # the same conditions cancel it immediately and its identity stays seen.
        return True

    @staticmethod
    def _ready(context, kind, *, active=False):
        if context.get('outside_corner') is not True or context.get('quiet_inputs') is not True:
            return False
        clear = finite(context.get('practical_clear_s'))
        quiet = finite(context.get('quiet_s'))
        since = finite(context.get('since_corner_s'))
        # An accelerating approach can reduce predicted clearance faster than
        # wall time. Once active, shorten the deadline instead of flashing off
        # on every small prediction change; half a second ends the display.
        return (clear is not None and (clear > .5 if active else clear >= (2.5 if kind == 'card' else 2.))
                and quiet is not None and quiet >= (.5 if kind == 'card' else .2)
                and since is not None and since >= (.5 if kind == 'card' else .1))

    def offer(self, envelope, now, context, preferences):
        safe = self._prepare(now, context, preferences)
        if not isinstance(envelope, dict):
            return False
        event = envelope.get('event')
        presentation = clean_practical_presentation(envelope.get('presentation'), event)
        if presentation is None or not isinstance(event, dict):
            self.last_reason = 'INVALID_PRESENTATION'; return False
        kind = presentation['kind']
        at = finite(event.get('exit_at'))
        if (presentation['epoch'] != self.epoch or presentation['lap'] != self.lap
                or at is None or now < at or now-at >= (2. if kind == 'border' else 30.)
                or kind == 'border' and presentation['reference_state'] != 'range'):
            self.last_reason = 'EXPIRED_OR_UNAVAILABLE'; return False
        key = (presentation['corner'], presentation['lap'], kind)
        if key in self.seen or len(self.seen) >= 128:
            self.last_reason = 'DUPLICATE_OR_LIMIT'; return False
        self.seen.add(key)
        if not safe or preferences.get(kind) is not True:
            return False
        current = envelope.get('current_lap')
        support = envelope.get('support_laps')
        if (not isinstance(current, (list, tuple)) or len(current) != 2
                or not isinstance(support, (list, tuple)) or len(support) > 120
                or any(not isinstance(pair, (list, tuple)) or len(pair) != 2 for pair in support)
                or any(not isinstance(pair[0], str) or not 0 < len(pair[0]) <= 256
                       or type(pair[1]) is not int or not 0 <= pair[1] <= 100000
                       for pair in (current, *support))
                or current[1] != presentation['lap']):
            self.last_reason = 'INVALID_SUPPORT'; return False
        item = dict(presentation=presentation, exit_at=at,
                    laps=tuple(tuple(pair) for pair in [current, *support]))
        # Publication and invalidation are separate source snapshots. A newly
        # read invalidation must also defeat a first offer from the older one.
        if any(pair in self.invalidated for pair in item['laps']):
            self.last_reason = 'LAP_INVALIDATED'; return False
        self.pending.append(item)
        if len(self.pending) > 8:
            self.pending.pop(0)
        self.last_reason = 'WAITING_FOR_SAFE_WINDOW'
        return True

    def tick(self, now, context, preferences):
        if not self._prepare(now, context, preferences):
            return None
        if self.active:
            if now >= self.active['until'] or not self._ready(context, self.active['presentation']['kind'], active=True):
                self.active = None
                self.last_reason = 'FINISHED_OR_SUPPRESSED'
            else:
                self.active['until'] = min(self.active['until'],now+context['practical_clear_s']-.25)
                return dict(self.active['presentation'], until=self.active['until'])
        self.pending = [item for item in self.pending
                        if now-item['exit_at'] < (2. if item['presentation']['kind'] == 'border' else 30.)
                        and (item['presentation']['kind'] != 'card' or now+2. <= item['exit_at']+30.)
                        and context.get('entered_corner') not in
                            (item['presentation']['corner'],item['presentation']['corner_label'])]
        # Short-lived exit signals get first use of a safe window; otherwise
        # recap the most recent completed corner within the unchanged age cap.
        for item in sorted(self.pending,key=lambda item:
                           (item['presentation']['kind'] != 'border',-item['exit_at'])):
            kind = item['presentation']['kind']
            if not self._ready(context, kind):
                continue
            if kind == 'card' and (self.cards >= 2 or self.last_card_at is not None and now-self.last_card_at < 15):
                continue
            self.pending.remove(item)
            duration = min(3., finite(context['practical_clear_s'])-.5) if kind == 'card' else 1.5
            self.active = dict(item, until=min(now+duration,
                                               item['exit_at']+(30. if kind == 'card' else 3.5)))
            if kind == 'card':
                self.cards += 1
                self.last_card_at = now
            self.last_reason = 'DISPLAYING_ESTIMATE'
            return dict(item['presentation'], until=self.active['until'])
        return None


@dataclass(frozen=True)
class LiveSlipValidation:
    run_id: str
    session: str
    source: str
    method: str
    geometry: str
    calibration: str
    source_report: str
    origin_report: str
    geometry_report: str
    safety_window_report: str

    def valid(self):
        return (self.source == 'IRACING_LIVE'
                and self.method in ('body_rear_v1', 'body_beta_v1')
                and all(isinstance(value, str) and 0 < len(value) <= 256
                        and all(char.isprintable() for char in value)
                        for value in vars(self).values()))


class SlipHudBridge:
    def __init__(self, validation=None, *, clock=monotonic, practical=False):
        # A JSON flag, saved preference, replay envelope or subclass is not a
        # validation record. Production currently constructs this with None.
        self.validation = validation if type(validation) is LiveSlipValidation and validation.valid() else None
        self.practical = practical is True
        self.practical_delivery = PracticalSlipDelivery()
        self.clock = clock
        self.delivery = SlipDeliveryReplay()
        self.epoch = 0
        self.sequence = 0
        self.run_id = None
        self.context = None
        self.view = None
        self.preferences = {}
        self.last_session_time = None
        self.last_lap = None
        self.blocked_run = None
        self.last_publication = None
        self.last_invalidated = None
        self.last_offer_reason = 'LIVE_VALIDATION_REQUIRED'
        self.source_generation = None
        self.source_game = None

    @property
    def live_enabled(self):
        return self.practical or self.validation is not None

    def reset(self):
        self.epoch += 1
        self.delivery.reset(self.epoch)
        self.practical_delivery.reset(self.epoch)
        self.context = None
        self.view = None
        self.last_session_time = self.last_lap = None
        self.last_publication = None
        self.last_invalidated = None
        self.source_generation = None

    def _context(self, view, now):
        snapshot = view.get('snapshot') or {}
        observed = finite(view.get('_observed_at'))
        safety = view.get('_slip_safety')
        # These values come from actual owner observations. Practical visual
        # safety uses backend idle state plus any fresh frontend busy veto.
        context = dict(safety) if isinstance(safety, dict) else {}
        lap = snapshot.get('lap_number')
        session_time = finite(snapshot.get('session_time'))
        if ((self.last_session_time is not None and session_time is not None
             and session_time < self.last_session_time)
                or (type(lap) is int and self.last_lap is not None and lap < self.last_lap)):
            self.blocked_run = self.run_id
        if session_time is not None:
            self.last_session_time = session_time
        if type(lap) is int:
            self.last_lap = lap
        safety_at = finite(context.pop('practical_observed_at' if self.practical else 'observed_at', None))
        fresh_safety = safety_at is not None and 0 <= now-safety_at < 1
        if not fresh_safety:
            context.clear()
        context.update(epoch=self.epoch, lap=lap,
                       on_track=snapshot.get('on_track') is True and snapshot.get('on_pit_road') is False,
                       not_replay=snapshot.get('is_replay') is False,
                       source_fresh=view.get('connected') is True and observed is not None and 0 <= now-observed < 1,
                       enabled=self.live_enabled and (self.practical or self.validation.run_id == self.run_id)
                       and self.blocked_run != self.run_id
                       and not view.get('race_result')
                       and (view.get('practice') or {}).get('phase') != 'RESULT'
                       and view.get('studio_session') != 'formation')
        # Raw flags may veto an observation, never manufacture positive safety.
        if not self.practical and snapshot.get('session_flags') != 0:
            context['no_flags'] = False
        if self.practical and (view.get('identity') or {}).get('game') not in (None, 'iracing', 'lmu'):
            context['enabled'] = False
        return context

    def sync(self, view, preferences):
        now = self.clock()
        run_id = view.get('run_id')
        game = (view.get('identity') or {}).get('game')
        game = 'iracing' if game is None else game
        if (self.practical and run_id == self.run_id and self.source_game is not None
                and game != self.source_game):
            self.blocked_run = run_id
            self.reset()
        generation = view.get('_slip_generation')
        valid_generation = type(generation) is int and 0 <= generation <= 2**31-1
        if (self.practical and run_id == self.run_id and self.source_generation is not None
                and valid_generation and generation < self.source_generation):
            self.blocked_run = run_id
        if (run_id != self.run_id or self.practical and self.source_generation is not None
                and valid_generation and generation > self.source_generation):
            self.reset()
            self.run_id = run_id
        if valid_generation:
            self.source_generation = max(self.source_generation or 0, generation) if run_id == self.run_id else generation
        self.source_game = game
        self.preferences = {key: (preferences or {}).get(key) is True for key in ('card', 'border')}
        self.view = {key: deepcopy(view.get(key)) for key in
                     ('run_id', 'connected', '_observed_at', '_slip_safety', 'snapshot', 'identity',
                      'practice', 'race_result', 'studio_session')}
        self.context = self._context(self.view, now)
        if self.practical and (not valid_generation or generation != self.source_generation):
            self.context['enabled'] = False
        self._invalidate_publication(view)
        self._offer_publication(view, now)
        active = (self.practical_delivery if self.practical else self.delivery).tick(now, self.context, self.preferences)
        self.sequence += 1
        frame = None
        if active and self.context['enabled']:
            # Keep the replay policy/presentation intact. The additional live
            # transport capability follows source+run+validation checks here;
            # changing replay_only on an input cannot authorize it.
            frame = dict(presentation=active, remaining_s=max(0., active['until']-now))
        return dict(schema_version=2 if self.practical else 1, epoch=self.epoch, sequence=self.sequence,
                    run_id=self.run_id, live_enabled=self.live_enabled,
                    capability='estimated_observation' if self.practical else 'validated_comparison',
                    active=frame, **({'game': 'lmu'} if self.practical and game == 'lmu' else {}))

    def _invalidate_publication(self, view):
        value = view.get('_slip_invalidated')
        if (not isinstance(value,(tuple,list)) or len(value) != 3
                or value[0] != self.run_id or type(value[1]) is not int
                or value[1] != view.get('_slip_generation')
                or not isinstance(value[2],(tuple,list)) or len(value[2]) > 256):
            return
        key = (value[0],value[1],tuple(value[2]))
        if key == self.last_invalidated:
            return
        self.last_invalidated = key
        for item in value[2]:
            if isinstance(item,(tuple,list)) and len(item) == 2:
                self.delivery.invalidate_lap(item[0],item[1])
                self.practical_delivery.invalidate_lap(item[0],item[1])

    def _offer_publication(self, view, now):
        value = view.get('_slip_publication')
        if not isinstance(value, dict):
            return
        key = value.get('run_id'), value.get('generation'), value.get('serial')
        if key == self.last_publication:
            return
        if (key[0] != self.run_id or type(key[1]) is not int or key[1] != view.get('_slip_generation')
                or type(key[2]) is not int or not 0 <= key[2] <= 2**53-1
                or self.practical and key[1] != self.source_generation):
            self.last_offer_reason = 'STALE_PUBLICATION'
            return
        if (self.last_publication is not None and key[:2] == self.last_publication[:2]
                and key[2] <= self.last_publication[2]):
            self.last_offer_reason = 'STALE_PUBLICATION'
            return
        self.last_publication = key
        if self.practical:
            self._offer_practical_publication(value, now)
            return
        if not self.live_enabled:
            self.last_offer_reason = 'LIVE_VALIDATION_REQUIRED'
            return
        self.last_offer_reason = 'PASS_NOT_COMPARABLE'
        publication_kind = value.get('kind')
        if publication_kind not in ('exit', 'outcome'):
            self.last_offer_reason = 'INVALID_PUBLICATION_KIND'
            return
        exit_only = publication_kind == 'exit'
        rows = value.get('exit_rows') if exit_only else value.get('rows')
        history = value.get('history')
        if not isinstance(rows,(list,tuple)) or len(rows)>3 or not isinstance(history,(list,tuple)) or len(history)>1800:
            return
        for row in rows:
            if self._offer(row, history, run_id=self.run_id, epoch=self.epoch, exit_at=value.get('exit_at'),
                     kind='border' if exit_only else 'card', exit_only=exit_only, now=now, window_label='결과 구간',
                     corner_label=value.get('corner_label','코너')):
                self.last_offer_reason = 'OFFERED'
                break

    def _offer_practical_publication(self, value, now):
        """Only this in-process source publication route can authorize estimates.

        offer_pass/offer_exit remain the validated-only API; a caller cannot
        promote a stored/synthetic presentation by setting practical JSON flags.
        """
        if value.get('kind') not in ('outcome', 'exit'):
            self.last_offer_reason = 'INVALID_PUBLICATION_KIND'
            return
        exit_only = value['kind'] == 'exit'
        rows, history = value.get('exit_rows') if exit_only else value.get('rows'), value.get('history')
        if (not isinstance(rows, (list, tuple)) or len(rows) > 3
                or not isinstance(history, (list, tuple)) or len(history) > 1800):
            self.last_offer_reason = 'INVALID_PUBLICATION'; return
        valid = [row for row in rows if isinstance(row, dict)
                 and row.get('game') == self.source_game and practical_source_allowed(row)
                 and row.get('lap') == self.context.get('lap')
                 and isinstance(row.get('practical'), dict)
                 and row['practical'].get('run_hash') == digest(self.run_id)]
        if rows and not valid:
            self.last_offer_reason = 'SOURCE_PAIR_MISMATCH'
        valid.sort(key=lambda row: finite((row.get('metrics') or {}).get('peak_deg'))
                   if isinstance(row.get('metrics'), dict) and finite(row['metrics'].get('peak_deg')) is not None
                   else -180., reverse=True)
        for row in valid:
            offered = False
            for kind in (('border',) if exit_only else ('card',)):
                builder = build_practical_exit_feedback if exit_only else build_practical_feedback
                options = dict(epoch=self.epoch, run_id=self.run_id, exit_at=value.get('exit_at'),
                               corner_label=value.get('corner_label', '코너'), trusted_live=True)
                if not exit_only:
                    options['kind'] = kind
                envelope = builder(row, history, **options)
                if envelope.get('event') is None:
                    self.last_offer_reason = (envelope.get('reason_codes') or ['OBSERVATION_UNAVAILABLE'])[0]
                    continue
                offered = self.practical_delivery.offer(envelope, now, self.context, self.preferences) or offered
            if offered:
                self.last_offer_reason = 'OFFERED_ESTIMATE'
                return

    def offer_pass(self, row, history, *, run_id, epoch, exit_at, kind='card',
                   corner_label='코너', window_label='결과 구간'):
        return self._offer(row, history, run_id=run_id, epoch=epoch, exit_at=exit_at, kind=kind,
                           corner_label=corner_label, window_label=window_label, exit_only=False)

    def offer_exit(self, row, history, *, run_id, epoch, exit_at,
                   corner_label='코너', window_label='결과 구간'):
        return self._offer(row, history, run_id=run_id, epoch=epoch, exit_at=exit_at, kind='border',
                           corner_label=corner_label, window_label=window_label, exit_only=True)

    def _offer(self, row, history, *, run_id, epoch, exit_at, kind,
               corner_label, window_label, exit_only, now=None):
        validation = self.validation
        if (validation is None or self.context is None or run_id != self.run_id
                or run_id != validation.run_id or epoch != self.epoch):
            return False
        try:
            current = clean_exit_observation(row) if exit_only else clean_pass(row)
        except (TypeError, ValueError, OverflowError, RecursionError):
            return False
        if current is None or any(current[key] != getattr(validation, key)
                                  for key in ('source', 'session', 'method', 'geometry', 'calibration')):
            return False
        if exit_only:
            envelope = build_exit_feedback(current, history, epoch=epoch, exit_at=exit_at,
                                           corner_label=corner_label, window_label=window_label)
        else:
            envelope = build_feedback(current, history, epoch=epoch, exit_at=exit_at,
                                      kind=kind, corner_label=corner_label, window_label=window_label)
        if envelope['event'] is None:
            self.last_offer_reason = envelope['reason_codes'][0]
            return False
        now = self.clock() if now is None else now
        self.context = self._context(self.view, now)
        return self.delivery.offer(envelope, now, self.context, self.preferences)

    def status(self):
        if self.practical:
            supported = (self.view or {}).get('identity') or {}
            game = supported.get('game')
            supported = game in (None, 'iracing', 'lmu')
            return dict(live_enabled=True, capability='estimated_observation', physical_validation=False,
                        supported_source='LMU_PYTHON' if game == 'lmu' else 'IRACING_LIVE', source_supported=supported,
                        learning_eligible=False, epoch=self.epoch,
                        active_count=int(self.practical_delivery.active is not None),
                        pending_count=len(self.practical_delivery.pending),
                        last_offer_reason=self.last_offer_reason,
                        reason=self.practical_delivery.last_reason if supported else 'SOURCE_UNSUPPORTED')
        return dict(live_enabled=self.live_enabled, epoch=self.epoch,
                    active_count=int(self.delivery.policy.active is not None),
                    pending_count=len(self.delivery.policy.pending),
                    last_offer_reason=self.last_offer_reason,
                    reason=None if self.live_enabled else 'LIVE_VALIDATION_REQUIRED')
