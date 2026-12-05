"""Offline/replay slip jobs owned by the existing driving-learning worker.

No game attachment, separate polling thread, live instructions or audio. A job
may save its original session history but may only publish to its own epoch.
"""
from __future__ import annotations
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
import threading
import time

from slip_actions import FEATURES, action_group, evaluate, trial_feature
from slip_history import SlipHistory, clean_pass


@dataclass(frozen=True)
class SlipJob:
    generation: int
    rows: tuple
    invalidate_lap: tuple | None = None


class SlipPipeline:
    def __init__(self, path=None, *, clock=time.time):
        self.history = SlipHistory(path, clock=clock)
        self.clock = clock
        self._lock = threading.RLock()
        self.generation = 0
        self.result = None
        self.failure = None
        self.processed = 0
        self.stale_results = 0
        self.dropped = 0

    def reset(self):
        with self._lock:
            self.generation += 1
            self.result = None
            self.failure = None

    def job(self, rows=(), *, invalidate_lap=None):
        # Only bounded completed summaries cross the thread boundary.
        if not isinstance(rows, (list, tuple)) or len(rows) > 64:
            return None
        cleaned = [clean_pass(row) for row in rows]
        if any(row is None for row in cleaned):
            return None
        with self._lock:
            return SlipJob(self.generation, tuple(cleaned), invalidate_lap)

    def process(self, job):
        if not isinstance(job, SlipJob):
            raise TypeError('SlipJob required')
        # Called on the existing worker, never under the SDK buffer lock.
        if not self.history.update(job.rows, invalidate_lap=job.invalidate_lap):
            self._publish(job, None, self.history.status)
            return
        snapshot = self.history.snapshot()
        if not snapshot['readable']:
            self._publish(job, None, snapshot['status'])
            return
        rows = snapshot['rows']
        previous = {t['group']: t for t in snapshot['trials']}
        groups = defaultdict(list)
        features = {key: trial_feature(trial) for key, trial in previous.items()}
        for row in rows:
            for feature in FEATURES:
                if feature == 'entry_speed' and row['game'] != 'iracing':
                    continue
                key = action_group(row, feature)
                groups[key].append(row)
                features[key] = feature
        results, trials = [], []
        # Keep a terminal protocol while its data is retained; never silently
        # turn a failed validation batch into new discovery after a restart.
        keys = list(dict.fromkeys([*previous, *groups]))[-64:]
        for key in keys:
            outcome = evaluate(groups.get(key, []), previous.get(key), now=self.clock(), feature=features[key])
            if outcome.get('trial'):
                trials.append(outcome['trial'])
            elif key in previous:
                trials.append(dict(previous[key], state='STALE'))
            results.append(dict(group=key, **outcome))
        if not self.history.update(trials=trials, expected_revision=snapshot['revision']):
            self._publish(job, None, self.history.status)
            return
        view = dict(mode='OFFLINE_REPLAY', coaching_eligible=False, observations=len(rows),
                    models=results, sessions=self.history.summaries(rows), store_status=self.history.status,
                    source_revision=self.history.revision)
        self._publish(job, view, None)

    def _publish(self, job, result, failure):
        with self._lock:
            if job.generation != self.generation:
                self.stale_results += 1
                return False
            self.result, self.failure = result, failure
            if result is not None:
                self.processed += len(job.rows)
            return True

    def view(self):
        with self._lock:
            return dict(generation=self.generation, result=deepcopy(self.result), failure=self.failure,
                        processed=self.processed, stale_results=self.stale_results, dropped=self.dropped)
