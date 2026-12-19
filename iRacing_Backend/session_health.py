"""Small local session diagnostics, independent of voice and the 30 Hz reader.

The two-second sampler is not a playback monitor or a precise disconnect clock.
It writes on state changes and every 30 seconds while receiving fresh samples.
Control snapshots include three server-side alert flags. They contain no
driver names, questions, audio, device identifiers or voice pack names.
"""
from __future__ import annotations

import logging
import math
import threading
import time
from collections import Counter, deque

logger = logging.getLogger(__name__)
MAX_RUNS, MAX_SAMPLES = 64, 128


def retain_samples(health):
    """Keep transitions and endpoints before evenly thinning heartbeats."""
    samples = health['samples']
    previous = None
    for sample in samples:
        if 'retention' not in sample:
            changed = previous is None or any(sample.get(k) != previous.get(k) for k in
                ('state','on_track','is_replay','on_pit_road','backend_version','traffic_failed','traffic_dropped_rows'))
            sample['retention'] = 'transition' if changed else 'heartbeat'
        previous = sample
    while len(samples) > MAX_SAMPLES:
        index = min(range(1, len(samples)-1), key=lambda i: (samples[i].get('retention') == 'transition',
                    abs(samples[i+1]['at']-samples[i-1]['at'])))
        del samples[index]
        health['dropped_samples'] += 1
    health['retention_policy'] = 'transitions_then_heartbeat_v1'


POLL_SECONDS, HEARTBEAT_SECONDS = 2., 30.
IDENTITY_KEYS = ('game', 'track_name', 'track_path', 'track_config', 'car_name', 'car_path')
OVAL_IDENTITY_KEYS = ('track_id', 'track_type', 'track_direction', 'track_category',
                      'course_cautions', 'restarts', 'standing_start')
FEEDBACK_FIELDS = ('session_time', 'lap_number', 'distance_pct', 'on_track', 'is_replay',
                   'on_pit_road', 'session_state', 'session_flags', 'speed_mps', 'brake', 'throttle',
                   'steering_rad', 'steering_lock_ratio', 'workload_in_s', 'lap_workload_in_s', 'brief_workload_in_s', 'corner_in_s', 'speech_hold_s',
                   'car_left_right')


def scalar(value):
    return value if value is None or isinstance(value, bool) or type(value) in (int, float) and math.isfinite(value) else None


def control_inputs(sample, radio):
    """Availability on the current heartbeat, independent of any radio event."""
    def measured(key):
        value = sample.get(key)
        return type(value) in (int,float) and math.isfinite(value)

    flags = getattr(radio,'wall_alerts',None)
    flags = flags if isinstance(flags,dict) else {}
    known = radio.metadata.get('car_rule_set_known') is True
    rule = radio.metadata.get('car_rule_set')
    return {
        'wheels': sum(measured(w+'_wheel_speed') for w in ('LF','RF','LR','RR')),
        'tc_value': measured('tc_setting'), 'tc2_value': measured('tc_setting_2'),
        'abs_value': measured('abs_setting'), 'bias_value': measured('brake_bias'),
        'abs_signal': type(sample.get('abs_active')) is bool, 'tc_signal': type(sample.get('tc_active')) is bool,
        'control_window': measured('control_workload_in_s'),
        'rule_known': known,
        'restriction': rule if known and rule in ('NOABSTC','NOTC','NOABS') else None,
        'fixed': sample.get('setup_fixed') if type(sample.get('setup_fixed')) is bool else None,
        'alert_flags': {name: flags[key] if type(flags.get(key)) is bool else None
                        for name,key in (('tc','tc'),('abs','abs'),('brake_bias','bbal'))},
    }


def feedback_context(live, run_id, now):
    """Caller holds live.lock. Latest state is explicitly NOT the original decision."""
    context = {'captured_at': now, 'scope': 'LATEST_AT_FEEDBACK', 'matched_run': bool(run_id and run_id == live.run_id)}
    radio = getattr(live, 'radio', None)
    if context['matched_run'] and radio is not None:
        context['sample'] = {key: scalar(radio.latest.get(key)) for key in FEEDBACK_FIELDS}
        context['sample_age_s'] = max(0., now - radio.last_sample) if radio.last_sample is not None else None
        diagnostics = getattr(live, 'pipeline_diagnostics', None)
        pipeline = diagnostics.snapshot() if diagnostics is not None else None
        if pipeline is not None and pipeline.get('run_id') == run_id:
            context['pipeline'] = pipeline
    return context


_ROUTINE_PATH_REASONS = frozenset(('candidate', 'no_candidate'))


def routine_radio_observation(event):
    """Only compact validated queue deltas which contain no exceptional counters."""
    obs = event.observation
    return (event.status == 'observed' and event.key == 'radio_path_observation'
            and obs is not None and obs.reason in _ROUTINE_PATH_REASONS
            and obs.reason in obs.counts and _ROUTINE_PATH_REASONS.issuperset(obs.counts))


def compact_feedback_context(live, run_id, now, *, event_at=None):
    """Client observation to batch capture lag, independent of telemetry freshness."""
    context = {'captured_at': now, 'scope': 'RADIO_PATH_OBSERVATION',
               'matched_run': bool(run_id and run_id == live.run_id)}
    if context['matched_run']:
        lag = now - event_at if type(event_at) in (int, float) else None
        context['context_lag_ms'] = round(lag * 1000., 3) if lag is not None and 0 <= lag <= 120 else None
    return context


CONTROL_STAGES = frozenset((
    'measured', 'rejected', 'general_pass', 'unknown_inputs', 'traffic', 'gap', 'uncalibrated',
    'trial_evidence', 'observation', 'conditions_changed', 'no_window', 'disabled', 'unverified_map',
    'map_unobserved', 'cooldown', 'missing_signals', 'engaged', 'insufficient_support', 'screen_only',
    'audio_pending', 'audio_missing', 'audio_ready', 'occupied', 'displayed', 'queued', 'retry',
    'started', 'completed', 'partial', 'failed', 'expired', 'interrupted', 'cancelled', 'muted',
    'applied', 'not_applied', 'inconclusive', 'worse', 'recheck', 'no_repeat', 'conflict', 'retracted',
))


class ControlTrialDiagnostics:
    """Keep legacy GT3 counts separate from all-game passage and delivery observations."""
    def __init__(self):
        self.run = None
        self.dirty = {}
        self.revision = 0

    def observe(self, run, identity, session, now):
        self.now = now
        if self.run == run and (not session or self.session == session):
            return
        from race_wheelspin import MAPS
        from race_braking import BIAS_STEP, DRY_ABS
        from temerario_controls import CAR as TEMERARIO, PRACTICE_SESSIONS
        if self.run != run:
            self.run = run
            self.identity = {k:v[:200] for k in IDENTITY_KEYS if isinstance(v := identity.get(k),str)}
            self.started = now
            self.counts = {k:Counter() for k in ('tc','abs','brake_bias')}
            self.seen = {k:{} for k in self.counts}
            self.withheld = {k:Counter() for k in self.counts}
            self.withheld_seen = {k:{} for k in self.counts}
            self.practice_counts = {k:Counter() for k in self.counts}
            self.practice_seen = {k:{} for k in self.counts}
            self.paths = {k:Counter() for k in self.counts}
            self.path_seen = {k:{} for k in self.counts}
            self.levels = {k:{} for k in self.counts}
            self.sequence = 0
            self.recent = deque(maxlen=32)
        self.session = session
        if session:
            self.identity['session_type'] = session
        car = identity.get('car_path') if identity.get('game')=='iracing' and str(session).lower()=='race' else None
        self.eligible = {'tc':car in MAPS or car == TEMERARIO, 'abs':car in DRY_ABS, 'brake_bias':car in BIAS_STEP}
        practice_car = (identity.get('car_path') if identity.get('game')=='iracing'
                        and str(session).strip().lower() in PRACTICE_SESSIONS else None)
        self.practice_eligible = {'tc':practice_car in MAPS or practice_car == TEMERARIO,
                                  'abs':practice_car in DRY_ABS, 'brake_bias':practice_car in BIAS_STEP}
        self._changed()

    def _changed(self):
        self.revision += 1
        self.dirty[self.run] = (self.revision, self.started, self.now, self.identity, self.eligible,
                               self.counts, self.withheld, self.practice_counts, self.practice_eligible,
                               self.paths, self.recent, self.levels)
        if len(self.dirty) > MAX_RUNS:
            del self.dirty[next(iter(self.dirty))]

    def mark(self, control, opportunity, stage):
        if self.run is None or control not in self.eligible:
            return
        if self.eligible[control]:
            seen, counts = self.seen[control], self.counts[control]
        elif self.practice_eligible[control]:
            seen, counts = self.practice_seen[control], self.practice_counts[control]
        else:
            return
        stages = seen.get(opportunity)
        if stages is None:
            if len(seen) >= 128:
                del seen[next(iter(seen))]
            stages = seen[opportunity] = set()
        if stage not in stages:
            stages.add(stage)
            counts[stage] += 1
            self._changed()

    def trace(self, control, key, stage, sample=None, level=None, attempt=None, *,
              initial=None, target=None, required=None, serial=None):
        # Never retain input frames, corner names, arbitrary event IDs or text
        # in the exported trail. The deduplication key is local to this run.
        if not self.run or control not in self.paths or stage not in CONTROL_STAGES:
            return
        seen = self.path_seen[control]
        entry = seen.get(key)
        if entry is None:
            if len(seen)>=128:
                del seen[next(iter(seen))]
            self.sequence += 1
            entry = seen[key] = self.sequence, set()
        sequence, stages = entry
        token = (stage, attempt) if attempt in (1, 2) else stage
        if token in stages:
            return
        stages.add(token)
        self.paths[control][stage]+=1
        if level in ('A','B','C'):
            counts = self.levels[control].get(level)
            if counts is None:
                counts = self.levels[control][level] = Counter()
            counts[stage] += 1
        if stage not in ('measured','rejected','general_pass','unknown_inputs','traffic','gap','uncalibrated',
                         'engaged','missing_signals','insufficient_support'):
            row = {'control':control,'stage':stage,'opportunity':sequence}
            if level in ('A','B','C'):
                row['level'] = level
            if attempt in (1,2):
                row['attempt'] = attempt
            # The run-local suffix of radio.jsonl event_id is sufficient for a
            # join. Never copy the UUID, user text, audio names or input dict.
            if type(serial) is int and 0 < serial < 100_000_000:
                row['event_serial'] = serial
            for field,v in (('initial',initial),('target',target),('speech_required_s',required)):
                if type(v) in (float,int) and math.isfinite(v) and 0 <= v <= 100:
                    row[field] = round(v,4)
            for field in ('session_time','lap_number','distance_pct','workload_in_s','control_workload_in_s'):
                v = (sample or {}).get(field)
                if type(v) in (float,int) and math.isfinite(v) and abs(v)<1.e8:
                    row[field] = round(v,4)
            self.recent.append(row)
        self._changed()

    def pending(self):
        snapshots = []
        for run, (revision, started, at, identity, eligible, counts, withheld, practice_counts,
                  practice_eligible, paths, recent, levels) in self.dirty.items():
            summary = {'version': 1, 'eligible': dict(eligible), 'counts': {k:dict(v) for k,v in counts.items()}}
            if any(paths.values()):
                summary['paths'] = {k:dict(v) for k,v in paths.items()}
                summary['levels'] = {k:{level:dict(counts) for level,counts in rows.items()}
                                     for k,rows in levels.items() if rows}
                # "recent" is reserved for private free-form voice-note context.
                summary['trial_steps'] = list(recent)
            if any(practice_eligible.values()) or any(practice_counts.values()):
                summary['practice_counts'] = {k:dict(v) for k,v in practice_counts.items()}
            if any(withheld.values()):
                summary['withheld'] = {k:dict(v) for k,v in withheld.items() if v}
            snapshots.append((run, revision, started, at, dict(identity), summary))
        return snapshots

    def withhold(self, control, opportunity, reason):
        """Optional exclusion evidence, independent of legacy race eligibility/counts."""
        if self.run is None or control not in self.withheld:
            return
        seen = self.withheld_seen[control]
        reasons = seen.get(opportunity)
        if reasons is None:
            if len(seen)>=128:
                del seen[next(iter(seen))]
            reasons = seen[opportunity] = set()
        if reason not in reasons:
            reasons.add(reason)
            self.withheld[control][reason] += 1
            self._changed()

    def saved(self, run, revision):
        if run in self.dirty and self.dirty[run][0] == revision:
            del self.dirty[run]


class SessionHealthRecorder:
    def __init__(self, live, store, backend_version, clock=time.time):
        self.live, self.store, self.backend_version, self.clock = live, store, backend_version, clock
        self.stopping = threading.Event()
        self.summary_lock = threading.Lock()
        self.thread = None
        self.last_signature, self.last_at = None, None
        self.last_error = -math.inf

    def start(self):
        if self.thread is not None and self.thread.is_alive():
            return
        self.stopping.clear()
        self.store.flush_control_trials = self.flush_control_trials
        self.thread = threading.Thread(target=self._loop, name='session-health', daemon=True)
        self.thread.start()

    def stop(self):
        self.stopping.set()
        if self.thread is not None:
            self.thread.join(timeout=3)
            if self.thread.is_alive():
                return
        self.run_once(stopping=True)
        self.store.flush_control_trials = None

    def _loop(self):
        while not self.stopping.is_set():
            self.run_once()
            self.stopping.wait(POLL_SECONDS)

    def run_once(self, *, stopping=False):
        self._flush_procedures()
        self.flush_control_trials()
        now = self.clock()
        live = self.live
        if not live.lock.acquire(timeout=.05):
            return False
        try:
            if not live.run_id or not live.samples:
                return False
            sample = live.samples[-1]
            age = max(0., now - sample['wall_time'])
            state = 'STALE' if live.state == 'CONNECTED' and age >= 2 else live.state
            if stopping:
                state = 'BACKEND_STOPPING'
            run_id = live.run_id
            shadow = getattr(live, 'banter', None)
            banter = shadow.expired(now) if shadow is not None else []
            identity = {key: value[:200] for key in IDENTITY_KEYS
                        if isinstance(value := live.identity.get(key), str)}
            if identity.get('game') == 'iracing':
                from oval_spotter import classify, POLICY_VERSION
                identity.update({key: value[:200] for key in OVAL_IDENTITY_KEYS
                                 if isinstance(value := live.identity.get(key), str)})
                identity['spotter_profile'], identity['spotter_profile_reason'] = classify(live.identity)
                identity['spotter_policy'] = POLICY_VERSION
            kind = live.radio.metadata.get('session_type')
            if isinstance(kind, str):
                identity['session_type'] = kind[:80]
            event = {'at': now, 'state': state, 'sample_age_s': round(age, 3),
                     'backend_version': self.backend_version,
                     **{key: scalar(sample.get(key)) for key in ('session_time', 'lap_number', 'on_track', 'is_replay', 'on_pit_road')}}
            if (state == 'CONNECTED' and age < .5 and event['on_track'] is True and event['is_replay'] is False
                    and sample.get('input_fresh') is not False):
                event['control_inputs'] = control_inputs(sample, live.radio)
            formation = getattr(live, 'formation', None)
            if formation and formation.run == run_id and (formation.active or formation.origin is not None):
                event['formation'] = formation.diagnostics()
            diagnostics = getattr(live, 'pipeline_diagnostics', None)
            pipeline = diagnostics.snapshot() if diagnostics is not None else None
            if pipeline is not None and pipeline.get('run_id') == run_id:
                event['pipeline'] = pipeline
                probe = getattr(live, '_delay_probe', None)
                if probe is not None:
                    try:
                        event['delay_probe'] = probe.status()
                    except Exception:
                        event['delay_probe'] = 'unavailable'
                counts = diagnostics.full_gc_summary()
                if counts is not None:
                    event['gen2_since_first_read'] = counts
            if identity.get('spotter_profile') == 'ASPHALT_OVAL':
                from oval_spotter import OVAL_FIELDS
                event['oval'] = {key: scalar(sample.get(key)) for key in OVAL_FIELDS}
                traffic = getattr(live, 'traffic_log', None)
                event['traffic_dropped_rows'] = scalar(getattr(traffic, 'dropped_rows', None))
                event['traffic_failed'] = scalar(getattr(traffic, 'failed', None))
        finally:
            live.lock.release()
        if banter:
            try:
                self.store.record_banter(banter)
                with live.lock:
                    shadow.saved(banter)
            except Exception:
                logger.exception('Shadow-only banter diagnostics could not be saved')
        signature = (run_id, state, event['on_track'], event['is_replay'], event['on_pit_road'])
        if signature == self.last_signature and (state != 'CONNECTED' or self.last_at is not None and 0 <= now - self.last_at < HEARTBEAT_SECONDS):
            return False
        try:
            # No live lock, SDK read, network or main-reader I/O during persistence.
            self.store.record_session_health(run_id, identity, event)
        except Exception:
            if now - self.last_error >= 60:
                self.last_error = now
                logger.exception('Local session health could not be saved; live collection continues')
            return False
        self.last_signature, self.last_at = signature, now
        return True

    def _flush_procedures(self):
        # Also runs after disconnect, when live.run_id/samples have already been cleared.
        if not self.live.lock.acquire(timeout=.05):
            return
        try:
            shadow = getattr(self.live, 'oval_procedures', None)
            records = shadow.pending() if shadow is not None else []
        finally:
            self.live.lock.release()
        if records:
            try:
                self.store.record_oval_procedures(records)
                with self.live.lock:
                    shadow.saved(records)
            except Exception:
                if self.clock() - self.last_error >= 60:
                    self.last_error = self.clock()
                    logger.exception('Shadow-only oval observations could not be saved')

    def flush_control_trials(self):
        # Finish an in-flight sampler write before an export takes its snapshot.
        with self.summary_lock:
            if not self.live.lock.acquire(timeout=.05):
                return
            try:
                trials = getattr(getattr(self.live, 'radio', None), 'control_trials', None)
                summaries = trials.pending() if trials is not None else []
                diagnostics = getattr(self.live, 'pipeline_diagnostics', None)
                gaps = diagnostics.pending_gaps() if diagnostics is not None else []
            finally:
                self.live.lock.release()
            for run, revision, started, at, identity, summary in summaries:
                try:
                    summary['backend_version'] = self.backend_version
                    self.store.record_session_health(run, identity, None, control_trials=(started, at, summary))
                    with self.live.lock:
                        trials.saved(run, revision)
                except Exception:
                    if self.clock() - self.last_error >= 60:
                        self.last_error = self.clock()
                        logger.exception('Setting recommendation counts could not be saved')
            # The same periodic, shutdown and pre-export flush also runs after
            # run_id and the live buffer have been cleared. No I/O on the reader.
            for run, peaks in gaps:
                try:
                    self.store.record_session_health(run, {'game': peaks['game']}, None,
                        read_gaps=dict(peaks, backend_version=self.backend_version))
                    with self.live.lock:
                        diagnostics.gaps_saved(run, peaks)
                except Exception:
                    if self.clock() - self.last_error >= 60:
                        self.last_error = self.clock()
                        logger.exception('Read gap diagnostics could not be saved')
