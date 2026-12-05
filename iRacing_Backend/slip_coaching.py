"""Private, prepared-only slip input adapter for the existing one-cue slot.

Production constructs this with validation=None. No replay model, JSON setting,
angle, clip availability, or completed delivery can grant a live capability.
All fitting runs on the existing worker; the main reader consumes snapshots.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from statistics import median

from slip_actions import action_group, evaluate, ineligibility, matched
from slip_events import build_feedback
from slip_feedback import FLAGS
from slip_frequency import SlipFrequencyReplay
from slip_history import CHECKS, _HASH, clean_pass, digest, finite, group_key

ACTION_FEATURES = {'slip_turnin_brake_lower': 'brake_at_turnin', 'slip_entry_speed_lower': 'entry_speed'}
REPORT_FIELDS = ('source_report', 'origin_report', 'geometry_report', 'safety_window_report', 'action_protocol_report')


@dataclass(frozen=True)
class LiveSlipCoachingValidation:
    run_id: str
    generation: int
    session: str
    scope: str
    setup: str
    setup_fingerprint: str
    method: str
    geometry: str
    calibration: str
    source_report: str
    origin_report: str
    geometry_report: str
    safety_window_report: str
    action_protocol_report: str

    def valid(self):
        return (isinstance(self.run_id, str) and 0 < len(self.run_id) <= 256
                and type(self.generation) is int and self.generation >= 0
                and self.method in ('body_rear_v1', 'body_beta_v1')
                and isinstance(self.setup_fingerprint, str)
                and len(self.setup_fingerprint) in (24, 64)
                and all(char in '0123456789abcdef' for char in self.setup_fingerprint)
                and all(isinstance(getattr(self, key), str) and _HASH.fullmatch(getattr(self, key))
                        for key in ('session', 'scope', 'setup', 'geometry', 'calibration', *REPORT_FIELDS)))


def _approved_text(action):
    # Registration and synthesis are owned by the separately approved catalog.
    # This adapter never asks a synthesizer to make a missing recording.
    from slip_audio import LINES
    binding = LINES.get(action)
    text = binding[1] if isinstance(binding,(tuple,list)) and len(binding) == 2 and binding[0] == 'coach' else None
    return text if isinstance(text, str) and text else None


def _identity(identity):
    return {key: value if isinstance(value, str) and len(value) <= 256 else
            str(value) if type(value) is int else None for key, value in
            ((key, identity.get(key)) for key in ('game','car_path','car_id','track_path','track_id','track_config'))}


class SlipCoaching:
    def __init__(self, validation=None):
        self.validation = validation if type(validation) is LiveSlipCoachingValidation and validation.valid() else None
        self.reset()

    def reset(self):
        self.serial = getattr(self, 'serial', 0)+1
        self._observed = None
        self._published = None
        self._consumed = None
        self._trials = {}
        self.frequency = SlipFrequencyReplay()
        self.reason = 'LIVE_VALIDATION_REQUIRED'

    def observe(self, shadow, safety):
        """Only source-owned lifecycle and fresh safety; called after shadow.job."""
        if self.validation is None:
            self.reason = 'LIVE_VALIDATION_REQUIRED'
            return
        with shadow.lock:
            value = dict(run_id=shadow.run_id, generation=shadow.generation,
                         invalidated=frozenset(shadow.invalidated), safety=deepcopy(safety))
        self._observed = value

    def _row_allowed(self, row, now):
        v = self.validation
        return (v is not None and row['source'] == 'IRACING_LIVE' and row['game'] == 'iracing'
                and row['phase'] == 'entry' and not ineligibility(row, now)
                and all(row[key] == getattr(v, key) for key in
                        ('session','scope','setup','method','geometry','calibration'))
                and all(value is not None for value in row['controls'].values()))

    def process(self, shadow, producer, definitions, *, now):
        """Existing worker only. It never consumes SlipPipeline/replay results."""
        v, serial = self.validation, self.serial
        if v is None:
            return
        with shadow.lock:
            key = (shadow.run_id, shadow.generation)
            state = (shadow.processed, frozenset(shadow.invalidated), frozenset(shadow.completed))
            rows = tuple(shadow.rows.values())[-1800:]
        if key != (v.run_id, v.generation) or producer.run_id != v.run_id or producer.session != v.session:
            self.reason = 'SOURCE_GENERATION_CHANGED'
            return
        from slip_live_passes import VERSION as SOURCE_VERSION
        bindings = {}
        active = {item['id']: item for item in definitions if item.get('kind') == 'corner'}
        for window in producer.definitions:
            member = window['members'][0]
            corner = producer.corners.get(member)
            if corner and window['id'] in active and active[window['id']] == window:
                bindings[(digest([SOURCE_VERSION, corner]), digest([SOURCE_VERSION, window]))] = (corner, window)
        groups = defaultdict(list)
        for raw in rows:
            row = clean_pass(raw)
            if (row is not None and row['source'] == 'IRACING_LIVE'
                    and (row['session'], row['lap']) not in state[1]
                    and (row['corner'], row['window']) in bindings):
                groups[group_key(row)].append(row)
        candidates, trials, retained, feedback = [], {}, [], []
        for group, values in list(groups.items())[-64:]:
            allowed = [row for row in values if self._row_allowed(row, now)]
            retained.extend(allowed)
            if not allowed:
                continue
            # Band selection remains on the worker. The main reader only
            # applies at most five completed envelopes per bounded model.
            for row in sorted(allowed,key=lambda r:(r['end_s'],r['id']))[-5:]:
                envelope = build_feedback(row,allowed,epoch=v.generation,exit_at=row['end_s'])
                if envelope['event'] is not None:
                    feedback.append((envelope['frequency'],envelope['event']))
            corner, window = bindings[(allowed[0]['corner'], allowed[0]['window'])]
            for action, feature in ACTION_FEATURES.items():
                trial_key = action_group(allowed[0], feature)
                outcome = evaluate(values, self._trials.get(trial_key), now=now, feature=feature)
                if outcome.get('trial'):
                    trials[trial_key] = outcome['trial']
                if outcome['state'] != 'CONFIRMED' or not outcome['trial']['preferred_low']:
                    continue
                evidence = set(outcome['evidence_ids'])
                support = [row for row in allowed if row['id'] in evidence]
                if len(support) != 8 or len({row['physical_id'] for row in support}) != 8:
                    continue
                split = outcome['trial']['split']
                good = [row['metrics'][feature] for row in support if row['metrics'][feature] < split]
                candidates.append(dict(state='CONFIRMED', kind='corner', window=window['id'],
                    members=list(window['members']), entry_pct=corner['entry_pct'], action=action, feature=feature,
                    text='별도 후속 비교에서 입력 감소와 더 짧은 결과 시간이 함께 관측됐습니다.',
                    gain_s=outcome['observed_gain_s'], margin_s=outcome['trial']['margin_s'],
                    validation_pairs=outcome['validation_pairs'], evidence_ids=outcome['evidence_ids'],
                    observed_range=[min(good), max(good)], support=support, causal=False,
                    _slip=True, _slip_group=group, _slip_trial=outcome['trial']['id'],
                    _slip_serial=serial, _slip_generation=v.generation,
                    _slip_slot=(support[0]['corner'],support[0]['window'],support[0]['phase'])))
        publication = dict(key=key, state=state, serial=serial, rows=tuple(retained[-1800:]),
                           models=tuple(candidates[:64]), invalidated=state[1], feedback=tuple(feedback))
        with shadow.lock:
            if (serial != self.serial or self.validation is not v or key != (shadow.run_id,shadow.generation)
                    or state != (shadow.processed, frozenset(shadow.invalidated), frozenset(shadow.completed))):
                return
            self._trials = trials
            self._published = publication

    def _current(self, current, now, *, token=None):
        v, observed, published = self.validation, self._observed, self._published
        if v is None:
            self.reason = 'LIVE_VALIDATION_REQUIRED'; return False
        if not current or not observed or not published:
            self.reason = 'LIVE_EVIDENCE_UNAVAILABLE'; return False
        identity, frame, run = current
        key = (run, v.generation)
        if (key != (v.run_id,v.generation) or key != (observed['run_id'],observed['generation'])
                or key != published['key'] or published['serial'] != self.serial
                or digest(_identity(identity)) != v.scope or frame.get('setup_fingerprint') != v.setup_fingerprint):
            self.reason = 'SOURCE_GENERATION_CHANGED'; return False
        safety = dict(observed['safety']) if isinstance(observed['safety'], dict) else {}
        if (isinstance(token,str) and safety.get('sole_driving_token') == token
                and safety.get('no_radio_without_pending') is True
                and safety.get('no_urgent_without_pending') is True):
            # Exempt exactly this queued cue, never another queued item,
            # frontend playback, button/report preparation or unknown state.
            safety['no_radio'] = safety['no_urgent'] = True
        stamp = finite(safety.get('observed_at'))
        if (stamp is None or not 0 <= now-stamp < 1
                or any(safety.get(key) is not True for key in
                       (*(key for key in FLAGS if key != 'enabled'),'no_radio','no_urgent','outside_corner'))):
            self.reason = 'SAFETY_UNCONFIRMED'; return False
        for session, lap in observed['invalidated']:
            self.frequency.invalidate_lap(session, lap)
        self._consume(published, frame)
        return True

    def _consume(self, publication, frame):
        key = (publication['serial'], publication['key'], publication['state'])
        if self._consumed == key:
            return
        # No fitting or band/history traversal on the telemetry/main reader.
        for packet,event in publication['feedback']:
            if event['lap'] >= frame.get('lap_number', -1):
                continue
            self.frequency.apply(packet,event)
        self._consumed = key

    def applicable(self, model, current, now):
        if not self._current(current, now,token=model.get('_slip_token')) or model.get('_slip_serial') != self.serial:
            return False
        publication = self._published
        if not any(row['_slip_trial'] == model.get('_slip_trial') and row['action'] == model.get('action')
                   for row in publication['models']):
            return False
        _, frame, _ = current
        lap = frame.get('lap_number')
        if type(lap) is not int or frame.get('traffic_context') != 'SOLO':
            return False
        invalid = self._observed['invalidated']
        support = model.get('support') or []
        if not support or any(row['lap'] >= lap or (row['session'],row['lap']) in invalid for row in support):
            return False
        probe = deepcopy(support[0])
        probe['lap'] = lap
        probe['conditions'] = {key: finite(frame.get(field)) for key,field in
            (('fuel','fuel_l'),('temp','track_temp_c'),('compound','tire_compound'),('wet','track_wetness'))}
        probe['controls'] = {key: finite(frame.get(field)) for key,field in
            (('bb','brake_bias'),('abs','abs_setting'),('tc','tc_setting'))}
        # Current speed on the straight is not measured corner-entry speed.
        # Matching the candidate's conditions here uses its verified entry
        # support; actual subsequent entry is checked only after completion.
        return (any(matched(row, probe, feature='entry_speed') for row in support)
                and (model.get('_slip_cue_claimed') is True
                     or self.frequency.allow_cue(*model['_slip_slot'], lap)))

    def approved_texts(self, action):
        """Strict adapter keeps its two separately approved slip recordings.

        Ordinary coaching may override this finite catalog, without adding a
        new action to the physically validated adapter or making new audio.
        """
        text = _approved_text(action)
        return (text,) if text else ()

    def reconcile(self, candidates, current, now):
        """Ordinary observational conflict checks belong to the subclass."""
        return list(candidates)

    def conflicts(self, model, current, now):
        return False

    def candidates(self, current, definitions, now, audio_ready, audio_seconds=None):
        if not self._current(current, now):
            return []
        active = {item['id'] for item in definitions}
        result = []
        for model in self._published['models']:
            if model['window'] not in active or not self.applicable(model, current, now):
                continue
            self.reason = 'AUDIO_UNAVAILABLE'
            for text in self.approved_texts(model['action']):
                if not callable(audio_ready) or audio_ready(text) is not True:
                    continue
                duration = finite(audio_seconds(text)) if callable(audio_seconds) else None
                if duration is None or not 0 < duration <= 4:
                    self.reason = 'AUDIO_DURATION_UNVERIFIED'
                    continue
                result.append(dict(model, _prepared_speech=text, _prepared_seconds=duration))
                break
        if result:
            self.reason = 'CANDIDATE_READY'
        return result

    def audio_valid(self, model, audio_ready, audio_seconds=None):
        text = model.get('_speech')
        duration = finite(audio_seconds(text)) if text and callable(audio_seconds) else None
        return (text in self.approved_texts(model.get('action')) and callable(audio_ready)
                and audio_ready(text) is True and duration is not None and 0 < duration <= 4
                and duration == model.get('_prepared_seconds'))

    def receipt_current(self, model, current):
        observed, publication = self._observed, self._published
        return (self.validation is not None and current is not None and observed is not None and publication is not None
                and model.get('_slip_serial') == self.serial and model.get('_slip_generation') == observed['generation']
                and model.get('_run') == current[2] == observed['run_id'] == self.validation.run_id
                and model.get('_lap') == current[1].get('lap_number')
                and not any((r['session'],r['lap']) in observed['invalidated'] for r in model['support'])
                and any(r['_slip_trial'] == model['_slip_trial'] and r['action'] == model['action'] for r in publication['models']))

    def claim_cue(self, model):
        allowed = self.frequency.allow_cue(*model['_slip_slot'], model['_lap'], claim=True)
        if allowed:
            model['_slip_cue_claimed'] = True
        return allowed

    def assess(self, assessment):
        if not assessment or not assessment['_model'].get('_slip'):
            return
        model = assessment['_model']
        published, observed = self._published, self._observed
        if (published is None or observed is None or model['_slip_serial'] != self.serial
                or model['_slip_generation'] != observed['generation']
                or any((r['session'],r['lap']) in observed['invalidated'] for r in model['support'])
                or any(lap in observed['invalidated'] for lap in assessment.get('_slip_compared_laps',()))):
            assessment.pop('_result',None)
            assessment['state'] = 'CONDITIONS_CHANGED'; return
        if assessment['state'] != 'OBSERVING':
            return
        for row in sorted(published['rows'], key=lambda r:(r['end_s'],r['id'])):
            if (group_key(row) != model['_slip_group'] or row['start_s'] < model['_delivered_at']
                    or row['lap'] < model['_lap'] or row['physical_id'] in assessment['_seen']):
                continue
            assessment['_seen'].add(row['physical_id'])
            reference = [old for old in model['support'] if matched(old,row,feature=model['feature'])]
            if not reference or (row['session'],row['lap']) in observed['invalidated']:
                assessment['excluded_passes'] += 1
                continue
            metrics = row['metrics']
            baseline = median(old['metrics']['time_s'] for old in reference)
            safe = (metrics['end_speed'] >= median(old['metrics']['end_speed'] for old in reference)-.5
                    and all(metrics[key] <= median(old['metrics'][key] for old in reference)+tolerance
                            for key,tolerance in (('corrections',1),('relifts',1),('settling_s',.3))))
            assessment['_deltas'].append(metrics['time_s']-baseline)
            assessment.setdefault('_slip_compared_laps',[]).append((row['session'],row['lap']))
            assessment['_followed'].append(model['observed_range'][0] <= metrics[model['feature']] <= model['observed_range'][1])
            assessment['_safe'].append(safe)
            assessment['_errors'].append(metrics['time_error_s']+max(old['metrics']['time_error_s'] for old in reference))
            assessment['compared_passes'] += 1
            if assessment['compared_passes'] >= 3:
                assessment['delta_s'] = round(median(assessment['_deltas']),3)
                assessment['state'] = ('IMPROVED' if assessment['delta_s'] < -(model['margin_s']+median(assessment['_errors']))
                                       and all(assessment['_followed']) and all(assessment['_safe']) else 'NO_CLEAR_CHANGE')
                return
        if assessment['excluded_passes'] >= 3:
            assessment['state'] = 'CONDITIONS_CHANGED'

    def status(self):
        return dict(live_validated=self.validation is not None, reason=self.reason,
                    candidate_count=len(self._published['models']) if self._published else 0,
                    automatic_enabled=False)
