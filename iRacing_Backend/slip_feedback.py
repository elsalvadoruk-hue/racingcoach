"""Deterministic HUD policy for offline replay, with no UI/audio side effects.

Production integration remains disabled until actual source and display checks.
The caller supplies monotonic time and the existing safety/timing observations.
"""
from __future__ import annotations
from copy import deepcopy
from slip_history import finite

FLAGS = ('on_track', 'not_replay', 'solo', 'no_flags', 'no_warning', 'no_question',
         'quiet_inputs', 'source_fresh', 'reference_covered', 'enabled')


class SlipFeedbackReplay:
    def __init__(self):
        self.epoch = 0
        self.reset(0)

    def reset(self, epoch):
        self.epoch = epoch
        self.pending = []
        self.active = None
        self.seen = set()
        self.lap = None
        self.last_now = None
        self.last_card_at = None
        self.cards = 0
        self.dropped = {}

    def _drop(self, reason):
        self.dropped[reason] = self.dropped.get(reason, 0)+1

    def _context(self, now, context):
        if (finite(now) is None or now < 0 or type(context.get('lap')) is not int or context['lap'] < 0
                or type(context.get('epoch')) is not int or context['epoch'] < self.epoch):
            self.active = None
            self.pending.clear()
            return False
        if context.get('epoch') != self.epoch or (self.last_now is not None and now < self.last_now):
            self.reset(context.get('epoch'))
        if self.lap != context['lap']:
            self.pending.clear()
            self.active = None
            self.seen.clear()
            self.cards = 0
            self.lap = context['lap']
        self.last_now = now
        return True

    def offer(self, event, now, context):
        if not self._context(now, context) or not isinstance(event, dict):
            return False
        if event.get('epoch') != self.epoch or event.get('lap') != self.lap:
            self._drop('EPOCH_MISMATCH')
            return False
        kind = event.get('kind')
        if kind not in ('border', 'card') or event.get('comparison') not in ('above', 'within', 'below'):
            return False
        if any(not isinstance(event.get(k), str) or not 0 < len(event[k]) <= 96
               for k in ('pass_id', 'model_id', 'corner', 'window')):
            return False
        exit_at = finite(event.get('exit_at'))
        if exit_at is None or now < exit_at or (now-exit_at > .5 if kind == 'border' else now-exit_at >= 30):
            self._drop('EXPIRED')
            return False
        if kind == 'card' and (event.get('outcome_ready') is not True or finite(event.get('delta_s')) is None):
            self._drop('OUTCOME_PENDING')
            return False
        key = (event['corner'], event['lap'], kind)
        if key in self.seen or len(self.seen) >= 128:
            self._drop('DUPLICATE_OR_LIMIT')
            return False
        self.seen.add(key)
        kept = {k: event[k] for k in ('epoch', 'lap', 'pass_id', 'model_id', 'corner', 'window', 'comparison', 'kind')}
        kept.update(exit_at=exit_at, delta_s=finite(event.get('delta_s')), outcome_ready=event.get('outcome_ready') is True)
        self.pending.append(kept)
        if len(self.pending) > 8:
            self.pending.pop(0)
            self._drop('QUEUE_DROPPED')
        return True

    def _safe(self, context, kind):
        if not all(context.get(k) is True for k in FLAGS) or context.get('outside_corner') is not True:
            return False
        age = finite(context.get('reference_age_s'))
        if age is None or not 0 <= age <= 2:
            return False
        if kind == 'border':
            return context.get('outside_corner') is True
        for key, minimum in (('quiet_s', 5), ('since_corner_s', 5), ('next_input_s', 8)):
            value = finite(context.get(key))
            if value is None or value < minimum:
                return False
        return True

    def tick(self, now, context):
        if not self._context(now, context):
            return None
        if self.active:
            if (now >= self.active['until'] or not self._safe(context, self.active['kind'])
                    or context.get('entered_corner') == self.active['corner']):
                self._drop('FINISHED_OR_SUPPRESSED')
                self.active = None
            else:
                return deepcopy(self.active)
        remaining = []
        for event in self.pending:
            expired = (now-event['exit_at'] > .5 if event['kind'] == 'border' else now-event['exit_at'] >= 30)
            if expired or context.get('entered_corner') == event['corner']:
                self._drop('NO_SAFE_WINDOW')
            else:
                remaining.append(event)
        self.pending = remaining
        ready = [e for e in remaining if self._safe(context, e['kind'])
                 and (e['kind'] != 'card' or (self.cards < 2
                      and (self.last_card_at is None or now-self.last_card_at >= 15)))]
        if not ready:
            return None
        # Only rank time differences measured over the SAME outcome window.
        window = ready[0]['window']
        same = [e for e in ready if e['window'] == window]
        event = max(same, key=lambda e: (e['delta_s'] if e['delta_s'] is not None else float('-inf'), e['exit_at']))
        self.pending.remove(event)
        duration = 3 if event['kind'] == 'card' else 1.5
        until = now+duration if event['kind'] == 'border' else min(now+duration, event['exit_at']+30)
        self.active = dict(event, until=until, replay_only=True, success_claim=False,
                           action=None, restore_graph_on_close=True)
        if event['kind'] == 'card':
            self.cards += 1
            self.last_card_at = now
        return deepcopy(self.active)
