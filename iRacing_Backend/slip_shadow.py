"""Bounded live slip diagnostics on the existing driving worker, never coaching."""
from __future__ import annotations
from collections import deque
from copy import deepcopy
from dataclasses import dataclass
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import threading
from time import monotonic

from slip_history import clean_pass
from slip_events import build_exit_feedback, build_feedback, clean_exit_observation
from slip_live_passes import analyze_live_pass, LiveSlipAttempt, LiveSlipWindow, corner_key, VERSION as SOURCE_VERSION
from slip_history import digest
from slip_lmu_passes import LmuSlipWindow, analyze_lmu_pass
from slip_question_context import completed_packet
from slip_question_comparison import SlipQuestionComparison


@dataclass(frozen=True)
class SlipShadowJob:
    generation: int
    run_id: str
    windows: tuple
    invalidated: tuple
    completed: tuple
    safety: dict
    refresh_only: bool = False


def _diagnostic_chunks(value):
    """Keep the original JSON format without materializing the full history twice."""
    def encode(item):
        return json.dumps(item, ensure_ascii=False, allow_nan=False)

    yield b'{'
    for index, (key, item) in enumerate(value.items()):
        prefix = (', ' if index else '') + encode(key) + ': '
        if key not in ('recent', 'passes', 'attempts') or not isinstance(item, list):
            yield (prefix + encode(item)).encode('utf-8')
            continue
        yield (prefix + '[').encode('utf-8')
        step = 4 if key == 'recent' else 32
        for start in range(0, len(item), step):
            if start:
                yield b', '
            yield encode(item[start:start+step])[1:-1].encode('utf-8')
        yield b']'
    yield b'}'


class SlipShadow:
    """Only the worker writes disk; telemetry publishes bounded immutable jobs."""
    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.lock = threading.RLock()
        self.generation = 0
        self.question_comparison = SlipQuestionComparison(practical=True)
        self.reset()

    def reset(self):
        with self.lock:
            self.question_comparison.reset()
            self.generation += 1
            self.run_id = None
            self.rows = {}
            self.attempts = {}
            self.attempt_revision = 0
            self.invalidated = set()
            self.completed = set()
            self.recent = deque(maxlen=64)
            self.processed = self.dropped = self.stale = 0
            self.failure = None
            self.producer = {}
            self.safety = {}
            self.publication = None
            self.question = None
            self.diagnostic_at = float('-inf')
            self._invalidation_at = float('-inf')
            self._invalidation_drops = 0
            self._pending_quality = False

    def job(self, run_id, batch, safety, producer):
        with self.lock:
            if self.run_id != run_id:
                self.reset()
                self.run_id = run_id
            previous = self.producer
            self.producer = dict(producer)
            self.safety = deepcopy(safety)
            windows = tuple(batch.get('jobs', ()))
            attempts = tuple(batch.get('attempts', ()))
            if not attempts:
                # Internal replay callers may pass completed windows directly.
                attempts = tuple(LiveSlipAttempt(w.run_id,w.generation,w.session,w.lap,
                    corner_key(w.corner,w.window),digest([SOURCE_VERSION,w.window]),w.practical_stint_id,
                    w.frames[-1]['session_time']) for w in windows if isinstance(w,LiveSlipWindow)
                    and w.kind == 'outcome' and w.frames and
                    type(w.frames[-1].get('session_time')) in (int,float))
            if attempts:
                updated = dict(self.attempts)
                for item in attempts[:384]:
                    if (not isinstance(item,LiveSlipAttempt) or item.run_id != run_id
                            or item.generation != producer.get('generation')):
                        continue
                    key = item.session,item.corner,item.window,item.stint_id
                    value = dict(session=item.session,corner=item.corner,window=item.window,
                                 stint_id=item.stint_id,lap=item.lap,source_time_s=item.source_time_s)
                    old = updated.get(key)
                    if old is None or (item.lap,item.source_time_s) > (old['lap'],old['source_time_s']):
                        updated[key] = value
                updated = dict(sorted(updated.items(),key=lambda p:(p[1]['source_time_s'],p[1]['lap']))[-384:])
                if updated != self.attempts:
                    self.attempts = updated  # Immutable snapshots shared with the source owner.
                    self.attempt_revision += 1
            invalidated = tuple(batch.get('invalidate_laps', ()))
            completed = tuple(batch.get('completed_laps', ()))
            new_invalid = any(key not in self.invalidated for key in invalidated)
            # Lifecycle evidence must survive a full worker queue. Invalidation
            # dominates completion, including for a currently running old job.
            if new_invalid:
                self.invalidated.update(invalidated)
            if completed:
                self.completed.update(completed)
                self._pending_quality = True
            if invalidated:
                # Even a repeat must revoke answers published since the last tick.
                self.question_comparison.invalidate(invalidated)
                self.publication = None
                self.question = None
                self.question_comparison.reset()
            if new_invalid:
                self.rows = {key:self._quality(row) for key,row in self.rows.items()}
            self._bound_laps()
            if not windows and not completed and not attempts:
                now = monotonic()
                if invalidated:
                    # A pit or reverse can repeat the same invalidation at 30 Hz.
                    # Coaching still needs the new stint and source on every job.
                    changed = any(previous.get(k) != producer.get(k)
                                  for k in ('generation', 'blocked', 'paused'))
                    if (not new_invalid and not changed and self._invalidation_drops == self.dropped
                            and now-self._invalidation_at < 5):
                        return SlipShadowJob(self.generation, run_id, (), invalidated, (), deepcopy(self.safety),
                                             refresh_only=True)
                    self._invalidation_at = now
                    self._invalidation_drops = self.dropped
                else:
                    if now-self.diagnostic_at < 5:
                        return None
                    self.diagnostic_at = now
            return SlipShadowJob(self.generation, run_id, windows, invalidated, completed, deepcopy(safety))

    def _bound_laps(self):
        for name in ('invalidated', 'completed'):
            laps = getattr(self, name)
            if len(laps) > 256:
                setattr(self, name, set(sorted(laps, key=lambda p:p[1])[-256:]))

    def _quality(self, row):
        key = (row['session'], row['lap'])
        if key in self.invalidated:
            return row if row['validity'] == 'INVALID' else dict(row,validity='INVALID')
        elif key in self.completed and row['validity'] == 'PROVISIONAL':
            return dict(row,validity='VALID')
        return row

    def process(self, job):
        results = [analyze_lmu_pass(window) if isinstance(window,LmuSlipWindow)
                   else analyze_live_pass(window) for window in job.windows]
        readiness_jobs = []
        question_jobs = []
        with self.lock:
            if job.generation != self.generation or job.run_id != self.run_id:
                self.stale += 1
                return
            if job.refresh_only and not self._pending_quality:
                return
            self.invalidated.update(job.invalidated)
            self.completed.update(job.completed)
            self.rows = {key:self._quality(row) for key,row in self.rows.items()}
            self._pending_quality = False
            for window, result in zip(job.windows, results):
                added = []
                outcome_rows = result.get('rows', []) if getattr(window,'kind','outcome') == 'outcome' else []
                for raw in outcome_rows:
                    # Do not let clean_pass strip an exit-only marker and turn
                    # a wrongly placed measurement into completed history.
                    if isinstance(raw,dict) and (raw.get('observation_kind') == 'exit'
                                                  or raw.get('outcome_ready') is False):
                        continue
                    row = clean_pass(raw)
                    if row is not None:
                        row = self._quality(row)
                        self.rows[row['id']] = row
                        added.append(row)
                # Exit evidence is transient and cannot be promoted by lap
                # completion or inserted into the completed-result history.
                exits = []
                if getattr(window,'kind','outcome') == 'exit':
                    for raw in result.get('exit_rows', [])[:3]:
                        row = clean_exit_observation(raw)
                        if row is not None and (row['session'],row['lap']) not in self.invalidated:
                            exits.append(row)
                reasons = set(result.get('reason_codes', ()))
                reasons.update(('LIVE_VALIDATION_REQUIRED', 'SHADOW_ONLY'))
                reasons.update(job.safety.get('unknown_reasons', ()))
                recent = dict(lap=window.lap, kind=getattr(window, 'kind', 'outcome'),
                    corner=str(window.corner.get('id', ''))[:96],
                    observations=deepcopy(result.get('observations', []))[:3],
                    row_count=len(result.get('rows', [])), exit_row_count=len(exits), reason_codes=sorted(reasons),
                    safety=deepcopy(job.safety), would_display=False,
                    automatic_display=False, learning_eligible=False, readiness=[])
                self.recent.append(recent)
                self.processed += 1
                # A connected result is coaching evidence, not the last single
                # corner. It must not replace a corner HUD or question packet.
                if getattr(window,'window',{}).get('kind') == 'chain':
                    continue
                self.publication = dict(run_id=job.run_id,generation=job.generation,serial=self.processed,
                    rows=tuple(added),exit_rows=tuple(exits),history=tuple(list(self.rows.values())[-1800:]),
                    exit_at=getattr(window,'exit_at',None),kind=getattr(window,'kind','outcome'),
                    corner_label=str(window.corner.get('id','코너'))[:32])
                packet = completed_packet(added, window, run_id=job.run_id, generation=job.generation)
                if packet is not None:
                    packet['reason_codes'] = sorted(reasons)[:64]
                # Any later source window supersedes the previous answer,
                # including a partial or invalid new corner with no packet.
                self.question = packet
                self.question_comparison.reset()
                if packet is not None:
                    question_jobs.append((packet,tuple(added),self.publication['history'],window))
                readiness_jobs.append((recent, tuple((exits if recent['kind'] == 'exit' else added)[:3]),
                                       self.publication['history'], self.publication['exit_at']))
            # Bound even a very long session and retain invalidation dominance.
            self.rows = dict(sorted(self.rows.items(), key=lambda p:(p[1]['end_s'],p[0]))[-1800:])
            self._bound_laps()
            self.failure = None
            readiness_state = (self.processed, frozenset(self.invalidated), frozenset(self.completed))
        # Reuse the actual event selection, outside the telemetry/status lock.
        # Keep only bounded codes/counts; no event can authorize live display.
        evaluated = []
        comparisons = [(packet,self.question_comparison.build(packet,rows,history,window,
                         invalidated=readiness_state[1])) for packet,rows,history,window in question_jobs]
        for recent, rows, history, exit_at in readiness_jobs:
            builder = build_exit_feedback if recent['kind'] == 'exit' else build_feedback
            diagnostics = [dict(builder(row, history, epoch=job.generation,
                                        exit_at=exit_at)['readiness'], phase=row['phase']) for row in rows]
            if recent['kind']!='exit':
                # Reuse the production comparison gates on this worker. This
                # detached diagnostic cannot add a candidate or live permission.
                from slip_practical import _clean, _group
                from slip_practical_coaching import _select_with_readiness, _shadow_select
                # The private history contains only clean_pass results. Restrict
                # revalidation to phases that could contribute to this diagnostic.
                targets = [(_clean(row), diagnostic) for row, diagnostic in zip(rows, diagnostics)]
                wanted = {(row['corner'], row['window'], row['phase'])
                          for row, _ in targets if row is not None}
                cleaned_history = {}
                if wanted:
                    for raw in history:
                        if (raw['corner'], raw['window'], raw['phase']) not in wanted:
                            continue
                        candidate = _clean(raw)
                        if candidate is not None:
                            cleaned_history.setdefault(_group(candidate), []).append(candidate)
                for cleaned, diagnostic in targets:
                    if cleaned is None:
                        continue
                    prior=[candidate for candidate in cleaned_history.get(_group(cleaned),())
                           if candidate['end_s']<=cleaned['end_s']]
                    _,coaching=_select_with_readiness(prior,cleaned['end_s'])
                    if coaching is not None:
                        _,hypotheses=_shadow_select(prior,cleaned['end_s'])
                        coaching['actions'].extend(hypotheses)
                        diagnostic['coaching']=coaching
            evaluated.append((recent, diagnostics))
        with self.lock:
            if job.generation != self.generation or job.run_id != self.run_id:
                self.stale += 1
                return
            current_state = (self.processed, frozenset(self.invalidated), frozenset(self.completed))
            for packet,proposed in comparisons:
                if current_state == readiness_state and self.question is packet:
                    self.question = self.question_comparison.publish(packet,proposed)
            replacements = {}
            for recent, diagnostics in evaluated:
                if current_state == readiness_state:
                    replacements[id(recent)] = dict(recent, readiness=diagnostics)
                else:
                    # A pause, invalidation or later window won the race.
                    replacements[id(recent)] = dict(recent, reason_codes=sorted(
                        set(recent['reason_codes']) | {'READINESS_SUPERSEDED'}))
            # Preserve immutable snapshot references held by concurrent readers
            # and slow saves; never edit an already published event in place.
            if replacements:
                self.recent = deque((replacements.get(id(recent), recent) for recent in self.recent), maxlen=64)
            saved = self._snapshot(details=True) if self.path else None
        if saved is not None:
            self._save(saved)

    def failed(self, job):
        with self.lock:
            if job.generation == self.generation:
                self.failure = 'SLIP_SHADOW_PROCESSING_FAILED'
                self.question = None
                self.question_comparison.reset()

    def question_context(self):
        """Read one detached packet plus the latest source-owned corner scope."""
        with self.lock:
            position = self.producer.get('question_position') or {}
            packet = self.question
            matches = (packet is not None and position.get('lap') == packet['lap']
                       and position.get('corner_id') == packet['corner_id'])
            game = 'lmu' if self.producer.get('source') == 'LMU_PYTHON' else 'iracing'
            scope = dict(run_id=self.run_id, game=game, generation=self.generation,
                         producer_generation=self.producer.get('generation'),
                         practical_stint_id=self.producer.get('practical_stint_id'),
                         lap=position.get('lap'), corner_id=position.get('corner_id'),
                         observed_at=position.get('observed_at'),
                         distance_pct=position.get('distance_pct'),next_corner_pct=position.get('next_corner_pct'),
                         corner_in_progress=not matches or position.get('inside_corner') is not False)
            return dict(slip_question=deepcopy(packet), slip_question_scope=scope)

    def view(self, *, details=False):
        with self.lock:
            value = self._snapshot(details=details)
        return deepcopy(value)

    def invalidation_context(self):
        """Immutable lifecycle snapshot for the private bridge, no raw history."""
        with self.lock:
            return self.run_id, self.generation, tuple(sorted(self.invalidated))

    def _snapshot(self, *, details):
        # Stored rows/events are replaced, never edited after publication.
        value = dict(mode='LIVE_SHADOW', run_id=self.run_id, generation=self.generation,
            processed_windows=self.processed, rows=len(self.rows), dropped=self.dropped,
            stale_results=self.stale, failure=self.failure, producer=self.producer,
            safety=self.safety, latest=self.recent[-1] if self.recent else None,
            live_enabled=False, learning_eligible=False)
        if details:
            value.update(recent=list(self.recent), passes=list(self.rows.values()),
                         attempts=list(self.attempts.values()),attempt_revision=self.attempt_revision)
        return value

    def _save(self, value):
        path = self.path
        if path is None:
            return
        # One rolling diagnostic, not a second raw telemetry collector. No names,
        # voice, SDK commands, model promotion or reads of previous personal data.
        temporary = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=path.parent, prefix=path.name+'.', suffix='.tmp',
                                    delete=False) as stream:
                temporary = Path(stream.name)
                written = 0
                for chunk in _diagnostic_chunks(value):
                    written += len(chunk)
                    if written > 4_000_000:
                        self._save_failure(value, 'SLIP_SHADOW_SIZE_LIMIT')
                        return
                    if stream.write(chunk) != len(chunk):
                        raise OSError('incomplete diagnostic write')
            # Reset can occur while serializing. Never hold the telemetry lock
            # during file I/O, including a potentially slow Windows replacement.
            with self.lock:
                if (value['generation'] != self.generation or value['run_id'] != self.run_id
                        or path != self.path):
                    return
            os.replace(temporary, path)
            temporary = None
        except OSError:
            self._save_failure(value, 'SLIP_SHADOW_SAVE_FAILED')
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    self._save_failure(value, 'SLIP_SHADOW_SAVE_FAILED')

    def _save_failure(self, value, reason):
        with self.lock:
            if value['generation'] == self.generation and value['run_id'] == self.run_id:
                self.failure = reason
