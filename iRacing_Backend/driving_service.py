"""Bounded background learning; SDK ingestion never reads/writes a profile or fits models."""
from __future__ import annotations
from bisect import bisect_right
from collections import deque
from itertools import islice
from operator import itemgetter
from copy import deepcopy
import logging
import queue
import threading
import time
from statistics import median
from driving_learning import DrivingHistory, _fit_snapshot, applicable, comparable, finite, body_evidence_usable
from driving_observations import FRAME_CHANNELS, digest, observation, scope, windows
from slip_runtime import SlipJob, SlipPipeline
from slip_live_passes import SlipLivePassProducer
from slip_lmu_passes import SlipLmuPassProducer
from slip_shadow import SlipShadow, SlipShadowJob
from slip_practical_coaching import PracticalSlipCoaching
from coaching_evidence import sample_optional,frame_basis,current_evidence_usable
from live_pipeline_diagnostics import worker_task

logger = logging.getLogger('iRacingLive')
GROUPS = ('technique', 'settings', 'chains', 'impacts')


def public_view(result):
    return {k: [{n: deepcopy(v) for n,v in row.items() if n not in ('support','evidence_ids','evidence_laps')}
                for row in value][:24] if k in GROUPS else deepcopy(value) for k,value in result.items()}


class DrivingLearningService:
    def __init__(self, path=None, *, slip_path=None, slip_replay_enabled=False):
        self.history = DrivingHistory(path)
        self.queue = queue.Queue(maxsize=2)
        self.slip_queue = queue.Queue(maxsize=1)
        self._jobs_ready = threading.Condition()
        self._lifecycle = threading.Lock()
        self._worker_exiting = False
        self.slip = SlipPipeline(slip_path)
        self.slip_live = SlipLivePassProducer()
        self.slip_lmu = SlipLmuPassProducer()
        self._slip_producer = self.slip_live
        self.slip_shadow = SlipShadow()
        self.slip_coaching = PracticalSlipCoaching()
        self._slip_live_key = None
        self.slip_replay_enabled = slip_replay_enabled is True
        self.stop_event = threading.Event()
        self.thread = None
        self.results = {}
        self.failure = None
        self.dropped = 0
        self.reset()

    def reset(self):
        self.slip_coaching.reset()
        self._slip_audio_ready = None
        self._slip_audio_seconds = None
        self.slip.reset()
        self.slip_live.reset()
        self.slip_lmu.reset()
        self._slip_producer = self.slip_live
        self.slip_shadow.reset()
        self._slip_live_key = None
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
        # Serialize stop/restart only. The worker and the SDK submission path
        # never acquire this lock during a potentially slow join.
        with self._lifecycle:
            with self._jobs_ready:
                self.stop_event.set()
                self._jobs_ready.notify_all()
                worker = self.thread
            if worker:
                worker.join(timeout=3)
            self.reset()

    def resume(self):
        with self._lifecycle, self._jobs_ready:
            # A timed-out worker can still drain the same queues. Replace it
            # only after it has committed to exit under this condition.
            if self._worker_exiting or self.thread is None or not self.thread.is_alive():
                self.thread = None
            self.stop_event.clear()

    def _enqueue(self, target, job):
        # The condition protects admission and sleeping only. Never hold it
        # across storage, fitting or publication on the worker.
        with self._jobs_ready:
            if self.stop_event.is_set():
                return False
            if self.thread is None:
                worker = threading.Thread(target=self._work, name='driving-learning', daemon=True)
                self._worker_exiting = False
                worker.start()
                self.thread = worker
            target.put_nowait(job)
            self._jobs_ready.notify()
            return True

    def _submit(self, job):
        try:
            # Capture the assessment queue at submission. A reset can happen
            # while this job is waiting behind a slow history write.
            self._enqueue(self.queue, (job, self.completed_passes))
        except queue.Full:
            self.dropped += 1  # Never delay telemetry or silently count an unprocessed pass.

    def _next_job(self):
        with self._jobs_ready:
            while True:
                # Drain accepted work before stopping, always driving first.
                for source in (self.queue, self.slip_queue):
                    try:
                        return source, source.get_nowait()
                    except queue.Empty:
                        pass
                if self.stop_event.is_set():
                    self._worker_exiting = True
                    return None, None
                # Standalone replay can also signal stop_event directly.
                self._jobs_ready.wait(timeout=.5)

    def _work(self):
        while True:
            source_queue, job = self._next_job()
            if source_queue is None:
                return
            try:
                worker_task.name = 'slip_learning'
                if isinstance(job, SlipShadowJob):
                    self.slip_shadow.process(job)
                    self.slip_coaching.process(self.slip_shadow, self._slip_producer, self.definitions, now=time.time())
                    continue
                if isinstance(job, SlipJob):
                    self.slip.process(job)
                    continue
                worker_task.name = 'driving_learning'
                self._learn_job(*job)
            except Exception:
                if isinstance(job, SlipShadowJob):
                    self.slip_shadow.failed(job)
                    logger.exception('Slip diagnostics unavailable; driving learning continues')
                elif isinstance(job, SlipJob):
                    self.slip._publish(job, None, 'SLIP_PROCESSING_FAILED')
                    logger.exception('Slip replay unavailable; driving learning continues')
                else:
                    self.failure = 'PROFILE_UNAVAILABLE'
                    logger.exception('Driving learning unavailable; telemetry continues')
            finally:
                worker_task.name = None
                del job
                source_queue.task_done()

    def _learn_job(self, job, completions):
        """Keep frames and the working history out of the idle worker's locals."""
        identity, run, lap, length, setup, frames, definitions = job
        added, reasons = [], {}
        for definition in definitions:
            row, reason = observation(frames, definition, identity, run, lap, length, setup=setup)
            if row:
                added.append(row)
            else:
                reasons[reason] = reasons.get(reason,0)+1
        key = scope(identity,'LIVE')
        rows = (self.history.update(added, scope=key, _for_fit=True) if added
                else self.history.rows(scope=key, _for_fit=True))
        result = _fit_snapshot(rows)
        result['last_rejections'] = reasons
        # Single immutable snapshot publication; readers do not take a worker lock.
        self.results = dict(list({**self.results, key: result}.items())[-32:])
        completions.extend(added)
        self.failure = None

    def submit_slip_replay(self, rows=(), *, invalidate_lap=None):
        """Explicit developer replay only; ingest() does not call this method."""
        if not self.slip_replay_enabled or self.stop_event.is_set():
            return False
        job = self.slip.job(rows, invalidate_lap=invalidate_lap)
        if job is None:
            return False
        try:
            return self._enqueue(self.slip_queue, job)
        except queue.Full:
            self.slip.dropped += 1
            return False

    def observe_slip(self, identity, sample, run, definitions, length, now, *, setup=None, safety=None, received_now=None):
        """Use the existing worker; no fitting, disk I/O or new SDK reads on tick."""
        if self.stop_event.is_set():
            return
        lmu = identity.get('game') == 'lmu'
        if lmu:
            self._lmu_current(identity, sample, run, definitions, length, now)
        producer = self.slip_lmu if lmu else self.slip_live
        if (finite(length) is None and producer.run_id == run
                and getattr(producer,'length',None) is not None):
            # On a quick return from replay, radio metadata may not have been
            # refreshed yet. Hold samples until observed metadata returns.
            self.pause_slip(run,'UNKNOWN',safety or {})
            return
        source = sample.get('slip_observation')
        source = source if isinstance(source,dict) else {}
        source_key = (source.get('source'), source.get('source_session_key'), source.get('player_id')) if lmu else None
        key = (identity.get('game'), run, source_key, sample.get('setup_fingerprint'), length,
               tuple((d.get('id'),d.get('entry_pct'),d.get('apex_pct'),d.get('exit_pct')) for d in definitions))
        if key != self._slip_live_key:
            if lmu:
                producer.configure(identity, run, definitions, length, setup=setup,
                    source_key=source.get('source_session_key'),player_id=source.get('player_id'))
            else:
                producer.configure(identity, run, definitions, length, setup=setup)
            self.slip_shadow.reset()
            self._slip_live_key = key
        self._slip_producer = producer
        batch = producer.ingest(sample, now=time.monotonic() if received_now is None else received_now,
                                      occurred_at=now)
        job = self.slip_shadow.job(run, batch, safety or {}, producer.status())
        self.slip_coaching.observe(self.slip_shadow, safety or {})
        self._submit_slip_shadow(job)

    def pause_slip(self, run, reason, safety):
        """Preserve diagnostics when radio metadata disappears after leaving the car."""
        producer = self._slip_producer
        if self.stop_event.is_set() or producer.run_id != run:
            return
        batch = producer.pause(reason)
        if batch is None:
            return
        job = self.slip_shadow.job(run, batch, safety, producer.status())
        self.slip_coaching.observe(self.slip_shadow, safety)
        self._submit_slip_shadow(job)

    def _submit_slip_shadow(self, job):
        if job is None:
            return
        try:
            self._enqueue(self.slip_queue, job)
        except queue.Full:
            self.slip_shadow.dropped += 1

    def _refresh_windows(self, run, definitions, length):
        # Check the measured inputs, including edits made in place. Only
        # publish the key after a successful rebuild so failures can retry.
        key = (run, digest([(c.get('id'),c.get('entry_pct'),c.get('apex_pct'),c.get('exit_pct'))
                            for c in definitions]), length)
        if key != self.key:
            self.reset()
            self.definitions = windows(definitions, length)
            self.key = key

    def _lmu_current(self, identity, sample, run, definitions, length, now):
        """Keep the slip cue context, with no LMU general-profile learning."""
        if not run or finite(length) is None:
            self.current = None
            return
        self._refresh_windows(run, definitions, length)
        frame = {k: sample.get(k) for k in (*FRAME_CHANNELS, 'lap_number', 'traffic_context',
            'setup_fingerprint', 'speech_hold_s', 'workload_in_s', 'speech_window_s',
            'steering_lock_ratio', 'lmu_parts_detached', 'lmu_overheating')}
        frame.update(raw_evidence_method='processed_only_v1', body_evidence_method='driving_stability_v1')
        frame['measurement_basis'] = frame_basis(frame)
        self.current = (dict(identity), frame, run)
        self.updated_at = now
        self._assess_completed()

    def ingest(self, identity, sample, run, definitions, length, now):
        if identity.get('game') == 'lmu':
            self._lmu_current(identity, sample, run, definitions, length, now)
            return
        if identity.get('game') != 'iracing' or not run or finite(length) is None:
            self.current = None
            return
        self._refresh_windows(run, definitions, length)
        frame = {k: sample.get(k) for k in (*FRAME_CHANNELS,'lap_number','traffic_context','setup_fingerprint',
                                           'speech_hold_s','workload_in_s','speech_window_s')}
        optional=sample_optional(sample)
        for field in ('throttle_raw','brake_raw','pitch_rate','roll_rate','gear'):
            frame[field]=optional.get(field)
        frame['body_evidence_method']=('driving_stability_v2' if any(
            key in optional for key in ('pitch_rate','roll_rate')) else 'driving_stability_v1')
        frame['raw_evidence_method']=('shift_guarded_processed_v1' if
            'throttle_raw' in optional and 'gear' in optional else 'processed_only_v1')
        frame['measurement_basis']=frame_basis(frame)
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
        if (previous and finite(previous.get('lap_number')) is not None
                and frame.get('lap_number') == previous['lap_number'] + 1
                and 0 <= pct < .01 and .99 < previous['distance_pct'] < 1
                and 0 < stamp - previous['session_time'] <= .2
                and (1 + pct - previous['distance_pct']) * length <= 25):
            self.frames.append(dict(frame, distance_pct=1 + pct))
            self._submit_windows(identity, run, previous, length, previous['distance_pct'], 1.)
        if previous and (previous.get('lap_number') != frame.get('lap_number')
                         or finite(previous.get('distance_pct')) is None
                         or pct < previous['distance_pct'] or stamp <= (finite(previous.get('session_time')) or 0)):
            self.frames.clear()
            previous = None
        self.frames.append(frame)
        if not previous:
            return
        self._submit_windows(identity, run, frame, length, previous['distance_pct'], pct)

    def _submit_windows(self, identity, run, frame, length, start_pct, pct):
        finished = [d for d in self.definitions if start_pct < d['end_pct'] <= pct]
        if finished:
            # The lap deque resets on distance regression. Keep the left
            # interpolation bracket for every window, including chains, and
            # preserve observation's minimum length check for short windows.
            start = min(d['start_pct'] for d in finished)
            left = bisect_right(self.frames, start, key=itemgetter('distance_pct')) - 1
            left = max(0, min(left, len(self.frames) - 5))
            self._submit((dict(identity),run,frame['lap_number'],length,frame.get('setup_fingerprint'),
                          tuple(islice(self.frames, left, None)),finished))

    def _probe(self, model):
        if self.current is None:
            return None
        identity, frame, run = self.current
        return dict(scope=scope(identity,'LIVE'), source='LIVE', window=model.get('window'), kind=model.get('kind'),
                    measurement_basis=frame.get('measurement_basis'),
                    run=run, lap=frame.get('lap_number'), setup=frame.get('setup_fingerprint'),
                    conditions={k:frame.get(v) for k,v in (('fuel','fuel_l'),('temp','track_temp_c'),
                                ('compound','tire_compound'),('wet','track_wetness'))},
                    controls={k:frame[v] for k,v in (('bb','brake_bias'),('abs','abs_setting'),('tc','tc_setting'),
                                                      ('tc2','tc_setting_2')) if frame.get(v) is not None},
                    traffic=frame.get('traffic_context'), metrics={'time_s':1.})

    def _assess_completed(self):
        self.slip_coaching.assess(self.assessment)
        while self.completed_passes:
            row = self.completed_passes.popleft()
            assessment = self.assessment
            if not assessment or assessment['state'] != 'OBSERVING':
                continue
            model = assessment['_model']
            if model.get('_slip'):
                continue
            if (row.get('run') != model['_run'] or row.get('window') != model['window']
                    or row.get('lap', -1) < model['_lap'] or row['id'] in assessment['_seen']):
                continue
            assessment['_seen'].add(row['id'])
            matched = [old for old in model['support'] if comparable(old,row)]
            feature = finite(row.get('metrics',{}).get(model['feature']))
            if not matched or feature is None or not body_evidence_usable(row):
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
        if not current_evidence_usable(frame):return False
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
        if self.slip_coaching.conflicts(model, self.current, now):
            return False
        if model.get('_slip'):
            if (not self.slip_coaching.applicable(model,self.current,now)
                    or not self.slip_coaching.audio_valid(model,self._slip_audio_ready,self._slip_audio_seconds)):
                return False
            from radio_policy import information_fits, speech_ok, speech_seconds
            required = (model['_prepared_seconds'] if model.get('_slip_practical')
                        else max(speech_seconds(model['_speech']),model['_prepared_seconds']))+.5
            if not speech_ok(frame) or not information_fits(frame,required):
                return False
        elif not applicable(model,self._probe(model)):
            return False
        pct, speed = finite(frame.get('distance_pct')), finite(frame.get('speed_mps'))
        if pct is None or speed is None or speed < 5:
            return False
        distance = ((model['entry_pct']-pct)%1)*self.key[2]
        from live_corners import call_seconds
        duration = (model['_prepared_seconds'] if model.get('_slip_practical')
                    else max(call_seconds(model['_speech']),model.get('_prepared_seconds',0)))
        return duration+1.5 < distance/speed < 14

    def choose(self, now, phrases, *, audio_ready=None, audio_seconds=None):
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
        self._slip_audio_ready = audio_ready
        self._slip_audio_seconds = audio_seconds
        # A connected outcome takes priority over advice for one of its members.
        candidates = [m for k in ('chains','technique','impacts') for m in result.get(k,[])]
        slip_candidates = self.slip_coaching.candidates(self.current,self.definitions,now,audio_ready,audio_seconds)
        phrases = dict(phrases, **{m['action']:m['_prepared_speech'] for m in slip_candidates})
        candidates.extend(slip_candidates)
        active = {d['id'] for d in self.definitions}
        candidates = [m for m in candidates if m.get('window') in active and m.get('action') in phrases
                      and finite(m.get('entry_pct')) is not None
                      and (self.slip_coaching.applicable(m,self.current,now) if m.get('_slip') else applicable(m,self._probe(m)))]
        candidates = self.slip_coaching.reconcile(candidates, self.current, now)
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
            token = digest([run,lap_key,item['window'],action,item['evidence_ids']])
            self.calls[token] = dict(item,_run=run,_lap=frame.get('lap_number'),_speech=phrases[action])
            if item.get('_slip'):
                self.calls[token]['_slip_token'] = token
            if self.valid(token,now):
                return dict(item,token=token,speech=phrases[action])
            self.calls.pop(token,None)
        return None

    def mark_announced(self):
        if self.current:
            self.announced = {(self.current[2],self.current[1].get('lap_number'))}

    def queued(self, event, token):
        self.pending_calls[event['id']] = dict(token=token, expires_at=event['expires_at'])
        self.receipts[event['id']] = dict(model=deepcopy(self.calls[token]), completed=False, token=token)
        if isinstance(self.slip_coaching,PracticalSlipCoaching):
            self.slip_coaching.record_delivery(event['id'],'queued',self.calls[token],
                current=self.current,now=self.updated_at)
        while len(self.receipts)>8:
            del self.receipts[next(iter(self.receipts))]

    def delivery(self, identifier, status, dropped_parts=0):
        result_token = self.result_receipts.get(identifier)
        if result_token:
            self.result_pending(self.updated_at)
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
        if (not model.get('_slip') and (not current_evidence_usable(self.current[1]) or any(
                support.get('measurement_basis') != self.current[1].get('measurement_basis')
                for support in model.get('support',())))):
            self.pending_calls.pop(identifier,None)
            return
        if self.slip_coaching.conflicts(model, self.current, self.updated_at):
            self.pending_calls.pop(identifier, None)
            return
        if model.get('_slip') and not self.slip_coaching.receipt_current(model,self.current):
            self.pending_calls.pop(identifier,None)
            return
        if isinstance(self.slip_coaching,PracticalSlipCoaching):
            self.slip_coaching.record_delivery(identifier,status,model,current=self.current,
                now=self.updated_at,dropped_parts=dropped_parts)
        if status == 'started':
            self.announced = {(model['_run'],model['_lap'])}
            if model.get('_slip'):
                self.slip_coaching.claim_cue(model)
                if receipt.get('token') in self.calls:
                    self.calls[receipt['token']]['_slip_cue_claimed'] = True
        if status in ('completed','failed','cancelled','expired','interrupted'):
            self.pending_calls.pop(identifier, None)
            if status == 'completed' and not dropped_parts:
                receipt['completed'] = True
                self.announced = {(model['_run'],model['_lap'])}
                if model.get('_slip'):
                    self.slip_coaching.claim_cue(model)
                    model['_delivered_at'] = self.updated_at
                if self.assessment and self.assessment['_model']['_lap'] >= model['_lap']:
                    return
                self.assessment = dict(state='OBSERVING', window=model['window'], members=model.get('members',[]),
                                       evaluation_scope=model.get('evaluation_scope'),
                                       evaluation_members=model.get('evaluation_members',model.get('members',[])),
                                       action=model['action'], text=model['text'], compared_passes=0, excluded_passes=0,
                                       causal=False, _delivery_id=identifier, _model=deepcopy(model), _seen=set(), _deltas=[], _followed=[], _safe=[], _errors=[])

    def result_pending(self, now):
        from precision_audio import RESULT_LINES, wording
        assessment = self.assessment
        self.slip_coaching.assess(assessment)
        if not assessment or assessment['state'] not in RESULT_LINES or self.current is None:
            return False
        model = assessment['_model']
        if not model.get('_slip') and self.current is not None:
            if (not current_evidence_usable(self.current[1]) or any(
                    support.get('measurement_basis')!=self.current[1].get('measurement_basis')
                    for support in model.get('support',()))):
                assessment.pop('_result',None);assessment['state']='CONDITIONS_CHANGED'
                return False
        if model.get('_slip') and assessment['state'] == 'CONDITIONS_CHANGED':
            return False  # Withheld automatic slip comparisons stay silent.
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
        from radio_policy import speech_ok, information_fits, speech_seconds
        required = speech_seconds(result['text'])+.5
        if (self.assessment['_model'].get('_slip_practical')
                and not self.slip_coaching.result_safe(self.assessment['_model'],self.current,now,
                                                      token=token,required_s=required)):
            return False
        frame = self.current[1]
        if (frame.get('on_track') is not True or frame.get('on_pit_road') is not False
                or frame.get('is_replay') is not False or frame.get('traffic_context') != 'SOLO'
                or frame.get('session_flags') is None or int(frame['session_flags']) & 0xC108
                or frame.get('engine_warnings') != 0 or frame.get('pit_repair_left_s') != 0
                or frame.get('car_left_right') != 1 or (finite(frame.get('speed_mps')) or 0) < 5):
            return False
        return speech_ok(frame) and information_fits(frame, required)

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
                   and not self.slip_coaching.conflicts(item, self.current, self.updated_at)
                   for kind in ('chains','technique') for item in result.get(kind,[]))

    def corner_conflicts(self, corner_id, cause, now):
        # The older focus says acceleration was late; suppress that implication
        # when current measured slip/outcome supports waiting before throttle.
        if cause != 'throttle_late':
            return False
        window = next((item for item in self.definitions if item.get('kind') == 'corner'
                       and item.get('members') == [corner_id]), None)
        return bool(window and self.slip_coaching.conflicts(
            dict(window=window['id'],action='throttle_earlier'), self.current, now))

    def view(self):
        if self.current is None:
            return {'state':'WAITING','observations':0,'eligible':0}
        result = self.results.get(scope(self.current[0],'LIVE'), {'state':'LEARNING','observations':0,'eligible':0})
        return dict(public_view(result), dropped_windows=self.dropped, failure=self.failure,
                    slip_coaching=(self.slip_coaching.status(self.current,time.time())
                        if isinstance(self.slip_coaching,PracticalSlipCoaching) else self.slip_coaching.status()),
                    automatic_focus={'window':self.focus[0], 'action':self.focus[1]} if self.focus else None,
                    assessment={k:deepcopy(v) for k,v in self.assessment.items() if not k.startswith('_')} if self.assessment else None)
