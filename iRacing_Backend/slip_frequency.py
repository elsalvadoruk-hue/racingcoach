"""Bounded replay-only feedback frequency from comparable completed outcomes.

Five independent physical passes are evaluated against one fixed reference.
Display delivery, a missing display, or an angle alone is never a success.
This policy can only suppress automatic feedback; it cannot authorize it.
"""
from __future__ import annotations

from collections import Counter, OrderedDict
from copy import deepcopy

from slip_history import CHECKS, _HASH, clean_pass, digest, finite, group_key

MAX_SCOPES = 64
MAX_PASSES = 120
OUTCOMES = ('time_s', 'time_error_s', 'end_speed', 'corrections', 'relifts', 'settling_s')


def _conditions_match(a, b):
    for key, tolerance in (('fuel', 6), ('temp', 3), ('compound', 0), ('wet', 0)):
        x, y = a['conditions'][key], b['conditions'][key]
        if x is None or y is None or abs(x-y) > tolerance:
            return False
    if any(a['controls'][k] is None or b['controls'][k] is None
           or abs(a['controls'][k]-b['controls'][k]) > 1e-5 for k in a['controls']):
        return False
    x, y = a['metrics']['entry_speed'], b['metrics']['entry_speed']
    return x is not None and y is not None and abs(x-y) <= 3


def _decision(state=None, *, comparison=None, reason=None):
    recent = list(state['passes'].values())[-5:] if state else []
    qualified = sum(item['qualified'] for item in recent)
    stage = 'LEARNING' if qualified <= 2 else 'CONSOLIDATING' if qualified < 5 else 'MANUAL_ONLY'
    return dict(stage=stage, comparable_count=len(recent), qualified_count=qualified,
                automatic_card=stage == 'LEARNING' or stage == 'CONSOLIDATING' and comparison != 'within',
                automatic_border=stage != 'MANUAL_ONLY',
                cue_every_laps=1 if stage == 'LEARNING' else 2 if stage == 'CONSOLIDATING' else None,
                manual_question_allowed=True, coaching_eligible=False, success_claim=False,
                replay_only=True, reason_codes=[reason] if reason else [])


class SlipFrequencyReplay:
    def __init__(self):
        self.reset(0)

    def reset(self, epoch=0):
        self.epoch = epoch
        self._states = OrderedDict()
        self._invalid = OrderedDict()

    def invalidate_lap(self, session, lap):
        if not isinstance(session, str) or not _HASH.fullmatch(session) or type(lap) is not int:
            return False
        identity = (session, lap)
        self._invalid[identity] = True
        while len(self._invalid) > 256:
            self._invalid.popitem(last=False)
        for state in self._states.values():
            # Invalid reference evidence retracts the whole model, not just a
            # later qualifying outcome. The source must rebuild the reference.
            if session == state['session'] and lap in state['support_laps']:
                state['passes'].clear()
                state['reference_invalid'] = True
            state['passes'] = OrderedDict((k, v) for k, v in state['passes'].items()
                                          if v['lap'] != identity)
        return True

    def apply(self, packet, event, *, observe=True):
        """Consume one normalized outcome, or inspect a prior stage at exit.

        Callers pass observe=False for safety/priority/disabled delivery. It
        never manufactures an outcome from an event's displayed/hidden status.
        """
        if not isinstance(packet, dict) or not isinstance(event, dict) or packet.get('schema_version') != 1:
            return _decision(reason='FREQUENCY_EVIDENCE_MISSING')
        try:
            row = clean_pass(packet.get('row'))
        except (TypeError, ValueError, OverflowError, RecursionError):
            row = None
        model = packet.get('model_id')
        epoch = event.get('epoch')
        reference = packet.get('reference_metrics')
        reference_end = finite(packet.get('reference_end_s'))
        support = packet.get('support_laps')
        if (row is None or type(epoch) is not int or not 0 <= epoch <= 2**31-1
                or not isinstance(model, str) or not _HASH.fullmatch(model)
                or event.get('model_id') != model or event.get('pass_id') != row['id']
                or event.get('lap') != row['lap'] or event.get('corner') != row['corner']
                or event.get('window') != row['window']
                or event.get('comparison') not in ('within', 'above', 'below')
                or not isinstance(reference, dict) or reference_end is None
                or reference_end >= row['start_s']
                or not isinstance(support, list) or not 3 <= len(support) <= 30
                or any(type(lap) is not int or not 0 <= lap < row['lap'] for lap in support)
                or len(set(support)) != len(support)):
            return _decision(reason='FREQUENCY_EVIDENCE_INVALID')
        if epoch < self.epoch:
            return _decision(reason='OLD_GENERATION')
        if epoch > self.epoch:
            self.reset(epoch)
        slot = (row['corner'], row['window'], row['phase'])
        state = self._states.get(slot)
        signature = digest([row, reference, model, support, reference_end])
        identity = row['physical_id']
        lap_identity = (row['session'], row['lap'])
        scope = (group_key(row), row['session'], row['setup'], model)
        comparison = event['comparison']
        same_scope = state and state['scope'] == scope
        if same_scope and event.get('outcome_ready') is True and identity in state['passes']:
            if state['passes'][identity]['signature'] != signature:
                self.invalidate_lap(*lap_identity)
                return _decision(state, comparison=comparison, reason='PASS_CONFLICT')
            return _decision(state, comparison=comparison)
        if state and row['end_s'] <= state['last_end_s']:
            return _decision(state, comparison=comparison, reason='LATE_PASS_WITHHELD')
        if lap_identity in self._invalid:
            return _decision(state, comparison=comparison, reason='INVALIDATED_LAP')
        if not observe:
            return _decision(state, comparison=comparison, reason='DELIVERY_WITHHELD')
        if (not state or state['scope'] != scope or not _conditions_match(row, state['anchor'])):
            state = dict(scope=scope, session=row['session'], support_laps=list(support),
                         anchor=deepcopy(row), passes=OrderedDict(), last_end_s=-1.,
                         last_cue_lap=None, reference_invalid=False)
            self._states[slot] = state
            self._states.move_to_end(slot)
            while len(self._states) > MAX_SCOPES:
                self._states.popitem(last=False)
        if (state['reference_invalid']
                or any((row['session'], lap) in self._invalid for lap in support)):
            return _decision(state, comparison=comparison, reason='REFERENCE_INVALIDATED')
        if (event.get('outcome_ready') is not True or row['validity'] != 'VALID'
                or row['setup'] is None or not all(row['checks'][key] for key in CHECKS)
                or not _conditions_match(row, row)
                or row['metrics']['peak_deg'] is None
                or any(row['metrics'][key] is None or finite(reference.get(key)) is None
                       or reference[key] < 0 for key in OUTCOMES)
                or reference['time_s'] <= 0):
            return _decision(state, comparison=comparison, reason='OUTCOME_WITHHELD')
        metrics = row['metrics']
        # Measured boundary errors are the only time tolerance. No arbitrary
        # unseen success, grip-reserve inference, or causal improvement claim.
        qualified = (comparison == 'within'
                     and metrics['time_s'] <= reference['time_s']+metrics['time_error_s']+reference['time_error_s']
                     and metrics['end_speed'] >= reference['end_speed']-.5
                     and all(metrics[key] <= reference[key]+tolerance for key, tolerance in
                             (('corrections', 1), ('relifts', 1), ('settling_s', .3))))
        state['passes'][identity] = dict(signature=signature, lap=lap_identity, qualified=qualified)
        state['last_end_s'] = row['end_s']
        while len(state['passes']) > MAX_PASSES:
            state['passes'].popitem(last=False)
        return _decision(state, comparison=comparison)

    def allow_cue(self, corner, window, phase, lap, *, claim=False):
        """Existing cue selection may query this; only a selected cue claims it.

        This is a suppression gate, not a new audio slot or a live capability.
        Explicit user questions bypass this automatic-frequency policy.
        """
        state = self._states.get((corner, window, phase))
        interval = _decision(state)['cue_every_laps']
        if type(lap) is not int or interval is None:
            return False
        previous = state['last_cue_lap'] if state else None
        allowed = previous is None or lap-previous >= interval
        if allowed and claim and state:
            state['last_cue_lap'] = lap
        return allowed

    def snapshot(self):
        decisions = [_decision(state) for state in self._states.values()]
        return dict(scope_count=len(decisions), comparable_count=sum(r['comparable_count'] for r in decisions),
                    physical_pass_count=len({key for state in self._states.values()
                                             for key in list(state['passes'])[-5:]}),
                    count_basis='PER_MODEL_INDEPENDENT_PHYSICAL_PASSES',
                    stages=dict(Counter(r['stage'] for r in decisions)),
                    retained_pass_count=sum(len(s['passes']) for s in self._states.values()),
                    invalid_lap_count=len(self._invalid), replay_only=True, coaching_eligible=False)
