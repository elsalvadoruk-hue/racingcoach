"""Bounded background learning; SDK ingestion never reads/writes a profile or fits models."""
from __future__ import annotations
from collections import deque
from copy import deepcopy
import logging
import queue
import threading
import time
from statistics import median
from driving_learning import DrivingHistory, applicable, comparable, finite, learn
from driving_observations import FRAME_CHANNELS, digest, observation, scope, windows

logger = logging.getLogger('iRacingLive')
GROUPS = ('technique', 'settings', 'chains', 'impacts')


def public_view(result):
    return {k: [{n: deepcopy(v) for n,v in row.items() if n not in ('support','evidence_ids','evidence_laps')}
                for row in value][:24] if k in GROUPS else deepcopy(value) for k,value in result.items()}


class DrivingLearningService:
    def __init__(self, path=None):
        self.history = DrivingHistory(path)
        self.queue = queue.Queue(maxsize=2)
        self.stop_event = threading.Event()
        self.thread = None
        self.results = {}
        self.failure = None
        self.dropped = 0
        self.reset()

    def reset(self):
        self.frames = deque(maxlen=3300)
        self.key = None
        self.definitions = []
        self.previous = None
        self.current = None
        self.calls = {}
        self.receipts = {}
        self.result_receipts = {}
        self.announced = set()
        self.pending_calls = {}
        self.focus = None
        self.assessment = None
        self.completed_passes = deque(maxlen=48)
        self.updated_at = 0.

    def close(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=3)
        self.reset()

    def resume(self):
        if self.thread is None or not self.thread.is_alive():
            self.thread = None
            self.stop_event.clear()

    def _submit(self, job):
        if self.stop_event.is_set():
            return
        if self.thread is None:
            self.thread = threading.Thread(target=self._work, name='driving-learning', daemon=True)
            self.thread.start()
        try:
            self.queue.put_nowait(job)
        except queue.Full:
            self.dropped += 1  # Never delay telemetry or silently count an unprocessed pass.

    def _work(self):
        while not self.stop_event.is_set():
            try:
                job = self.queue.get(timeout=.2)
            except queue.Empty:
                continue
            try:
                identity, run, lap, length, setup, frames, definitions = job
                added, reasons = [], {}
                for definition in definitions:
                    row, reason = observation(frames, definition, identity, run, lap, length, setup=setup)
                    if row:
                        added.append(row)
                    else:
                        reasons[reason] = reasons.get(reason,0)+1
                key = scope(identity,'LIVE')
                rows = self.history.update(added) if added else self.history.rows()
                result = learn([r for r in rows if r['scope'] == key])
                result['last_rejections'] = reasons
                # Single immutable snapshot publication; readers do not take a worker lock.
                self.results = dict(list({**self.results, key: result}.items())[-32:])
                self.completed_passes.extend(added)
                self.failure = None
            except Exception:
                self.failure = 'PROFILE_UNAVAILABLE'
                logger.exception('Driving learning unavailable; telemetry continues')
            finally:
                self.queue.task_done()

    def ingest(self, identity, sample, run, definitions, length, now):
        if identity.get('game') != 'iracing' or not run or finite(length) is None:
            self.current = None
            return
        key = (run, digest([(c.get('id'),c.get('entry_pct'),c.get('apex_pct'),c.get('exit_pct')) for c in definitions]), length)
        if key != self.key:
            self.reset()
            self.key = key
            self.definitions = windows(definitions,length)
        frame = {k: sample.get(k) for k in (*FRAME_CHANNELS,'lap_number','traffic_context','setup_fingerprint',
                                           'speech_hold_s','workload_in_s','speech_window_s')}
        self.current = (dict(identity),frame,run)
        self.updated_at = now
        self._assess_completed()
        if self.assessment and self.assessment['state'] == 'OBSERVING':
            started_lap = self.assessment['_model']['_lap']
            current_lap = finite(frame.get('lap_number'))
            if current_lap is not None and current_lap-started_lap > 5:
                self.assessment['state'] = 'INSUFFICIENT_COMPARISONS'
        previous = self.previous
        self.previous = frame
        pct, stamp = finite(frame.get('distance_pct')), finite(frame.get('session_time'))
        if pct is None or stamp is None or frame.get('is_replay') is not False or frame.get('on_track') is not True:
            self.frames.clear()
            self.previous = None
            return
        if previous and (previous.get('lap_number') != frame.get('lap_number')
                         or finite(previous.get('distance_pct')) is None
                         or pct < previous['distance_pct'] or stamp <= (finite(previous.get('session_time')) or 0)):
            self.frames.clear()
            previous = None
        self.frames.append(frame)
        if not previous:
            return
        finished = [d for d in self.definitions if previous['distance_pct'] < d['end_pct'] <= pct]
        if finished:
            self._submit((dict(identity),run,frame['lap_number'],length,frame.get('setup_fingerprint'),
                          tuple(self.frames),finished))

    def _probe(self, model):
        if self.current is None:
            return None
        identity, frame, run = self.current
        return dict(scope=scope(identity,'LIVE'), source='LIVE', window=model.get('window'), kind=model.get('kind'),
                    run=run, lap=frame.get('lap_number'), setup=frame.get('setup_fingerprint'),
                    conditions={k:frame.get(v) for k,v in (('fuel','fuel_l'),('temp','track_temp_c'),
                                ('compound','tire_compound'),('wet','track_wetness'))},
                    controls={k:frame[v] for k,v in (('bb','brake_bias'),('abs','abs_setting'),('tc','tc_setting')) if frame.get(v) is not None},
                    traffic=frame.get('traffic_context'), metrics={'time_s':1.})

    def _assess_completed(self):
        while self.completed_passes:
            row = self.completed_passes.popleft()
            assessment = self.assessment
            if not assessment or assessment['state'] != 'OBSERVING':
                continue
            model = assessment['_model']
            if (row.get('run') != model['_run'] or row.get('window') != model['window']
                    or row.get('lap', -1) < model['_lap'] or row['id'] in assessment['_seen']):
                continue
            assessment['_seen'].add(row['id'])
            matched = [old for old in model['support'] if comparable(old,row)]
            feature = finite(row.get('metrics',{}).get(model['feature']))
            if not matched or feature is None:
                assessment['excluded_passes'] += 1
                if assessment['excluded_passes'] >= 3:
                    assessment['state'] = 'CONDITIONS_CHANGED'
                continue
            low, high = model['observed_range']
            baseline = median(old['metrics']['time_s'] for old in matched)
            delta = row['metrics']['time_s']-baseline
            end = finite(row['metrics'].get('end_speed'))
            old_end = [old['metrics']['end_speed'] for old in matched if finite(old['metrics'].get('end_speed')) is not None]
            safe = end is not None and bool(old_end) and end >= median(old_end)-.5
            for metric,tolerance in (('corrections',1.),('relifts',1.),('settling_s',.3)):
                reference = [old['metrics'][metric] for old in matched if finite(old['metrics'].get(metric)) is not None]
                observed = finite(row['metrics'].get(metric))
                if reference and (observed is None or observed > median(reference)+tolerance):
                    safe = False
            assessment['_deltas'].append(delta)
            assessment['_followed'].append(low <= feature <= high)
            assessment['_safe'].append(safe)
            assessment['_errors'].append(finite(row['metrics'].get('time_error_s')) or .05)
            assessment['compared_passes'] = len(assessment['_deltas'])
            if assessment['compared_passes'] >= 3:
                assessment['delta_s'] = round(median(assessment['_deltas']),3)
                assessment['state'] = ('IMPROVED' if assessment['delta_s'] < -(model['margin_s']+median(assessment['_errors']))
                                       and all(assessment['_followed']) and all(assessment['_safe']) else 'NO_CLEAR_CHANGE')

    def valid(self, token, now):
        model = self.calls.get(token)
        if not model or self.current is None or not 0 <= now-self.updated_at <= 2:
            return False
        _, frame, run = self.current
        if model['_run'] != run or model['_lap'] != frame.get('lap_number'):
            return False
        if (frame.get('on_track') is not True or frame.get('on_pit_road') is not False
                or frame.get('is_replay') is not False or frame.get('session_flags') is None
                or int(frame['session_flags']) & 0xC108 or frame.get('engine_warnings') != 0
                or frame.get('pit_repair_left_s') != 0 or frame.get('car_left_right') != 1):
            return False
        from radio_policy import quiet_window
        if not quiet_window(frame):
            return False
        if not applicable(model,self._probe(model)):
            return False
        pct, speed = finite(frame.get('distance_pct')), finite(frame.get('speed_mps'))
        if pct is None or speed is None or speed < 5:
            return False
        distance = ((model['entry_pct']-pct)%1)*self.key[2]
        from live_corners import call_seconds
        return call_seconds(model['_speech'])+1.5 < distance/speed < 14

    def choose(self, now, phrases):
        if self.current is None or not self.definitions:
            return None
        identity, frame, run = self.current
        lap_key = (run, frame.get('lap_number'))
        self.calls = {k:m for k,m in self.calls.items() if (m['_run'],m['_lap']) == lap_key}
        self.pending_calls = {identifier: pending for identifier,pending in self.pending_calls.items()
                              if pending['token'] in self.calls and now < pending['expires_at']}
        if lap_key in self.announced:
            return None
        if self.pending_calls:
            return None
        if self.assessment and self.assessment['state'] == 'OBSERVING':
            return None
        if self.result_pending(now):
            return None
        result = self.results.get(scope(identity,'LIVE'),{})
        # A connected outcome takes priority over advice for one of its members.
        candidates = [m for k in ('chains','technique','impacts') for m in result.get(k,[])]
        active = {d['id'] for d in self.definitions}
        candidates = [m for m in candidates if m.get('window') in active and m.get('action') in phrases
                      and finite(m.get('entry_pct')) is not None and applicable(m,self._probe(m))]
        # Connected outcomes supersede their individual members before ranking,
        # otherwise a stronger member could be selected and then vetoed forever.
        chains = [m for m in candidates if m.get('kind') == 'chain']
        candidates = [m for m in candidates if m.get('kind') != 'corner'
                      or not any(set(m.get('members',[])).intersection(c.get('members',[])) for c in chains)]
        # Choose across the whole lap, then wait for that corner's safe window.
        # A weaker nearby pattern must not steal the only coaching slot.
        candidates.sort(key=lambda m: (-(max(0., (finite(m.get('gain_s')) or 0)-(finite(m.get('margin_s')) or 0))),
                                        -(m.get('validation_pairs') or 0), m.get('kind') != 'chain', m['window']))
        if not candidates:
            self.focus = None
            return None
        strongest = candidates[0]
        # Keep one task while its confirmed evidence remains competitive; avoid
        # changing the instruction every lap because two estimates trade places.
        retained = next((m for m in candidates if self.focus and (m['window'],m['action']) == self.focus), None)
        if retained and retained['gain_s']-retained['margin_s'] >= .8*(strongest['gain_s']-strongest['margin_s']):
            strongest = retained
        self.focus = (strongest['window'],strongest['action'])
        candidates = [strongest]
        pct = finite(frame.get('distance_pct'))
        if pct is None:
            return None
        nearest = min((d for d in self.definitions if d['kind']=='corner'),
                      key=lambda d:(d['primary_entry_pct']-pct)%1, default=None)
        for item in candidates:
            action = item.get('action')
            if item.get('window') not in active or action not in phrases or finite(item.get('entry_pct')) is None:
                continue
            if nearest is None or item.get('members',[None])[0] != nearest['members'][0]:
                continue
            if item['kind'] == 'corner' and any(item.get('members',[None])[0] in chain.get('members',[])
                    and applicable(chain,self._probe(chain)) for chain in result.get('chains',[])):
                continue
            token = digest([run,lap_key,item['window'],action,item['evidence_ids']])
            self.calls[token] = dict(item,_run=run,_lap=frame.get('lap_number'),_speech=phrases[action])
            if self.valid(token,now):
                return dict(item,token=token,speech=phrases[action])
            self.calls.pop(token,None)
        return None

    def mark_announced(self):
        if self.current:
            self.announced = {(self.current[2],self.current[1].get('lap_number'))}

    def queued(self, event, token):
        self.pending_calls[event['id']] = dict(token=token, expires_at=event['expires_at'])
        self.receipts[event['id']] = dict(model=deepcopy(self.calls[token]), completed=False)
        while len(self.receipts)>8:
            del self.receipts[next(iter(self.receipts))]

    def delivery(self, identifier, status, dropped_parts=0):
        result_token = self.result_receipts.get(identifier)
        result = (self.assessment or {}).get('_result')
        if result_token and result and result['token'] == result_token:
            if status == 'completed' and not dropped_parts:
                result['delivered'] = True
            elif status in ('completed', 'failed', 'cancelled', 'expired', 'interrupted', 'muted'):
                result['retry_at'] = self.updated_at + 2
            return
        receipt = self.receipts.get(identifier)
        model = receipt['model'] if receipt else None
        if not model or receipt['completed'] or self.current is None or model['_run'] != self.current[2]:
            return
        if status == 'started':
            self.announced = {(model['_run'],model['_lap'])}
        if status in ('completed','failed','cancelled','expired','interrupted'):
            self.pending_calls.pop(identifier, None)
            if status == 'completed' and not dropped_parts:
                receipt['completed'] = True
                self.announced = {(model['_run'],model['_lap'])}
                if self.assessment and self.assessment['_model']['_lap'] >= model['_lap']:
                    return
                self.assessment = dict(state='OBSERVING', window=model['window'], members=model.get('members',[]),
                                       action=model['action'], text=model['text'], compared_passes=0, excluded_passes=0,
                                       causal=False, _delivery_id=identifier, _model=deepcopy(model), _seen=set(), _deltas=[], _followed=[], _safe=[], _errors=[])

    def result_pending(self, now):
        from precision_audio import RESULT_LINES, wording
        assessment = self.assessment
        if not assessment or assessment['state'] not in RESULT_LINES or self.current is None:
            return False
        model = assessment['_model']
        if self.current[2] != model['_run']:
            return False
        result = assessment.get('_result')
        if result is None:
            key = 'learned_chain' if model['kind'] == 'chain' else 'learned_impact' if model['action'] == 'impact_less' else 'learned_technique'
            result = assessment['_result'] = dict(
                token=digest([model['_run'], assessment['_delivery_id'], assessment['state']]),
                text=wording(RESULT_LINES[assessment['state']])[1], key=key,
                lap=self.current[1].get('lap_number'), until=now+120., retry_at=now, attempts=0, delivered=False)
        lap, initial = finite(self.current[1].get('lap_number')), finite(result['lap'])
        return (not result['delivered'] and now < result['until'] and lap is not None and initial is not None
                and 0 <= lap-initial <= 2 and (result['attempts'] < 3 or now < result['retry_at']))

    def valid_result(self, token, now):
        if not self.result_pending(now) or not 0 <= now-self.updated_at <= 2:
            return False
        result = self.assessment['_result']
        if token != result['token']:
            return False
        frame = self.current[1]
        if (frame.get('on_track') is not True or frame.get('on_pit_road') is not False
                or frame.get('is_replay') is not False or frame.get('traffic_context') != 'SOLO'
                or frame.get('session_flags') is None or int(frame['session_flags']) & 0xC108
                or frame.get('engine_warnings') != 0 or frame.get('pit_repair_left_s') != 0
                or frame.get('car_left_right') != 1 or (finite(frame.get('speed_mps')) or 0) < 5):
            return False
        from radio_policy import speech_ok, information_fits, speech_seconds
        return speech_ok(frame) and information_fits(frame, speech_seconds(result['text'])+.5)

    def result_call(self, now):
        if not self.result_pending(now):
            return None
        result = self.assessment['_result']
        if now < result['retry_at'] or result['attempts'] >= 3 or not self.valid_result(result['token'], now):
            return None
        from radio_policy import speech_seconds
        return {k:result[k] for k in ('token','text','key')} | {'required_s':speech_seconds(result['text'])+.5}

    def result_queued(self, event, token, now):
        result = (self.assessment or {}).get('_result')
        if not result or result['token'] != token:
            return
        result['attempts'] += 1
        result['retry_at'] = event['expires_at']+2
        self.result_receipts[event['id']] = token
        while len(self.result_receipts)>8:
            del self.result_receipts[next(iter(self.result_receipts))]

    def supersedes(self, corner_id):
        if not self.current:
            return False
        result = self.results.get(scope(self.current[0],'LIVE'),{})
        active = {d['id'] for d in self.definitions}
        return any(item['window'] in active and corner_id in item.get('members',[]) and applicable(item,self._probe(item))
                   for kind in ('chains','technique') for item in result.get(kind,[]))

    def view(self):
        if self.current is None:
            return {'state':'WAITING','observations':0,'eligible':0}
        result = self.results.get(scope(self.current[0],'LIVE'), {'state':'LEARNING','observations':0,'eligible':0})
        return dict(public_view(result), dropped_windows=self.dropped, failure=self.failure,
                    automatic_focus={'window':self.focus[0], 'action':self.focus[1]} if self.focus else None,
                    assessment={k:deepcopy(v) for k,v in self.assessment.items() if not k.startswith('_')} if self.assessment else None)
