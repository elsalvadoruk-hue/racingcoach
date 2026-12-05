"""Replay-only delivery of observed slip comparisons to an isolated HUD.

This coordinator never starts a game controller or an audio producer. Callers
provide the monotonic replay clock, explicit safety observations and saved
border/card preferences. Missing observations close the display.
"""
from __future__ import annotations

from copy import deepcopy

from slip_events import clean_presentation
from slip_feedback import FLAGS, SlipFeedbackReplay
from slip_frequency import SlipFrequencyReplay
from slip_history import finite

_IDENTITY = ('epoch', 'lap', 'pass_id', 'model_id', 'corner', 'window', 'kind', 'comparison')
_CONTEXT = (*FLAGS, 'no_radio', 'no_urgent', 'epoch', 'lap', 'outside_corner',
            'reference_age_s', 'quiet_s', 'since_corner_s', 'next_input_s', 'entered_corner')


def _key(event):
    return tuple(event.get(name) for name in _IDENTITY)


class SlipDeliveryReplay:
    """Own policy state and at most eight pending plus one active payload.

    Questions, radio, warnings, missing safety and disabled preferences discard
    queued displays, retaining the policy's seen identities for the current lap.
    An interrupted old event therefore cannot return after the interruption.
    Timing margins alone may wait for the existing policy's safe window.
    """

    def __init__(self):
        self.policy = SlipFeedbackReplay()
        self.frequency = SlipFrequencyReplay()
        self._blocked_epoch = None
        self.reset(0)

    def reset(self, epoch):
        if type(epoch) is not int or epoch < 0:
            raise ValueError('Replay epoch must be a nonnegative integer')
        # Explicitly clearing a controller at the same generation cannot make
        # packets from a rewound clock current again.
        if self._blocked_epoch is not None and epoch > self._blocked_epoch:
            self._blocked_epoch = None
        self.policy.reset(epoch)
        self.frequency.reset(epoch)
        self._payloads = {}
        self._dropped = {}

    def _drop(self, reason):
        self._dropped[reason] = min(1_000_000_000, self._dropped.get(reason, 0) + 1)

    def _clear(self, reason):
        if self.policy.pending or self.policy.active:
            self._drop(reason)
        self.policy.pending.clear()
        self.policy.active = None
        self._payloads.clear()

    def _prune(self):
        retained = {_key(row) for row in self.policy.pending}
        if self.policy.active:
            retained.add(_key(self.policy.active))
        self._payloads = {key: value for key, value in self._payloads.items() if key in retained}

    def _prepare(self, now, context, preferences):
        if not isinstance(context, dict) or finite(now) is None or now < 0:
            self._clear('INVALID_CONTEXT')
            return None, False
        current = {key: context.get(key) for key in _CONTEXT}
        epoch = current['epoch']
        if self._blocked_epoch is not None and (type(epoch) is not int or epoch <= self._blocked_epoch):
            self._clear('CLOCK_GENERATION_BLOCKED')
            return None, False
        clock_rewound = self.policy.last_now is not None and now < self.policy.last_now
        lap = current['lap']
        lap_rewound = (type(lap) is int and lap >= 0
                       and self.policy.lap is not None and lap < self.policy.lap)
        if type(epoch) is int and epoch == self.policy.epoch and (clock_rewound or lap_rewound):
            # The low-level policy intentionally supports deterministic rewinds
            # by resetting seen events. Delivery must reject those old packets
            # until the producer supplies a strictly newer clock generation.
            self._blocked_epoch = epoch
            self._clear('CLOCK_REWIND' if clock_rewound else 'LAP_REWIND')
            return None, False
        # Synchronize identities before touching payloads. This is the same
        # context transition used by offer/tick, without selecting a display.
        if not self.policy._context(now, current):
            self._clear('INVALID_CONTEXT')
            return None, False
        if self._blocked_epoch is not None and epoch > self._blocked_epoch:
            self._blocked_epoch = None
        self._prune()
        selected = preferences if isinstance(preferences, dict) else {}
        self.policy.pending = [row for row in self.policy.pending
                               if selected.get(row['kind']) is True]
        if self.policy.active and selected.get(self.policy.active['kind']) is not True:
            self.policy.active = None
            self._drop('PREFERENCE_DISABLED')
        self._prune()
        age = finite(current['reference_age_s'])
        safe = (all(current.get(key) is True for key in (*FLAGS, 'no_radio', 'no_urgent'))
                and current['outside_corner'] is True and age is not None and 0 <= age <= 2)
        if not safe:
            self._clear('PRIORITY_OR_SAFETY')
        return current, safe

    def offer(self, envelope, now, context, preferences):
        current, safe = self._prepare(now, context, preferences)
        if current is None:
            return False
        if not isinstance(envelope, dict) or not isinstance(envelope.get('event'), dict):
            self._drop('INVALID_ENVELOPE')
            return False
        event = envelope['event']
        presentation = clean_presentation(envelope.get('presentation'), event)
        if presentation is None:
            self._drop('INVALID_PRESENTATION')
            return False
        selected = isinstance(preferences, dict) and preferences.get(event['kind']) is True
        frequency = None
        if envelope.get('frequency') is not None:
            frequency = self.frequency.apply(envelope['frequency'], event, observe=safe and selected)
        frequency_allowed = frequency is None or frequency['automatic_'+event['kind']]
        if not safe or not selected or not frequency_allowed:
            # Validate and consume the identity without letting a disabled kind
            # evict another kind from a full queue. Context is already synced.
            pending = self.policy.pending
            self.policy.pending = []
            try:
                accepted = self.policy.offer(event, now, current)
            finally:
                self.policy.pending = pending
            if accepted:
                self._drop('PRIORITY_OR_SAFETY' if not safe else
                           'PREFERENCE_DISABLED' if not selected else 'FREQUENCY_REDUCED')
            self._prune()
            return False
        accepted = self.policy.offer(event, now, current)
        if not accepted:
            self._prune()
            return False
        self._payloads[_key(event)] = presentation
        self._prune()
        return True

    def tick(self, now, context, preferences):
        current, safe = self._prepare(now, context, preferences)
        if current is None or not safe:
            return None
        active = self.policy.tick(now, current)
        self._prune()
        if active is None:
            return None
        presentation = clean_presentation(self._payloads.get(_key(active)), active)
        if presentation is None:
            self.policy.active = None
            self._prune()
            self._drop('PAYLOAD_UNAVAILABLE')
            return None
        # Policy identity, expiry and non-action guarantees always win over
        # display data. Never allow an input payload to extend display time.
        result = dict(presentation, **active)
        result.update(replay_only=True, live_coaching_enabled=False,
                      success_claim=False, action=None, restore_graph_on_close=True)
        return deepcopy(result)

    def invalidate_lap(self, session, lap):
        if self.frequency.invalidate_lap(session, lap):
            self._clear('LAP_INVALIDATED')
            return True
        return False

    def snapshot(self):
        """Bounded diagnostics without raw records, paths, names or arrays."""
        return dict(replay_only=True, live_coaching_enabled=False,
                    epoch=self.policy.epoch, lap=self.policy.lap,
                    blocked_epoch=self._blocked_epoch,
                    pending_count=len(self.policy.pending),
                    active_count=int(self.policy.active is not None),
                    payload_count=len(self._payloads), seen_count=len(self.policy.seen),
                    dropped=dict(self._dropped), policy_dropped=dict(self.policy.dropped),
                    frequency=self.frequency.snapshot())
