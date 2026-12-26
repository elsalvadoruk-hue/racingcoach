"""Constant-size local pipeline evidence; simulation and wall clocks stay separate."""
import math
import hashlib
import gc
import sys
from collections import deque
from functools import lru_cache
from pathlib import Path
from time import perf_counter
from threading import get_ident, local
from typing import NamedTuple
from game_sdk import reader_section
from live_delay_probe import cpu_delta

GAP_MIN_MS = 100  # Three nominal periods at 30 Hz.
ACTIVE_PEAKS = 3
LMU_READ_PEAKS = 3
LMU_READ_MIN_MS = 100.
PENDING_RUNS = 64
worker_task = local()

# Only these fixed labels can reach a diagnostic. No filename, thread name,
# request path, function arguments or frame contents are retained.
_WORK_MODULES = {
    'tire_advice': ('tire_reader.pressure_advice', 'tire_reader.recent_observations', 'tire_reader.weather_panel',
                    'tire_reader.stint_wear', 'tire_reader.pressure_floor'),
    'tire_history': ('tire_reader.history', 'tire_reader.performance'),
    'tire_overlay': ('tire_overlay_control', 'tire_reader.advisor', 'tire_reader.coaching', 'tire_reader.snapshot',
                     'tire_reader.installed', 'tire_reader.targets', 'tire_reader.log_export', 'tire_reader.sdk',
                     'tire_reader.lmu_source', 'tire_reader.screen_reader', 'tire_reader.managed_overlay'),
    'formation_history': ('formation_archive', 'live_formation', 'formation_text'),
    'session_health': ('session_health',),
    'traffic_log': ('traffic_log',),
    'timing_log': ('timing_log',),
    'live_view': ('live_views', 'live_reporting', 'live_telemetry', 'overlay_cards'),
    'strategy': ('field_timing', 'fuel_projection', 'fuel_defence', 'race_engineer', 'race_plan', 'live_pit', 'live_damage',
                 'pit_voice_commands', 'local_question_answers', 'local_speech'),
    'radio': ('voice_alerts', 'voice_coach', 'voice_context', 'voice_notes', 'race_radio', 'radio_policy',
              'race_call_audio', 'radio_audio', 'spotter'),
}
_MODULE_TASKS = {module: task for task, modules in _WORK_MODULES.items() for module in modules}
_MODULE_TASKS.update(dict.fromkeys((
    'fastapi.routing', 'fastapi.encoders', 'fastapi.applications', 'starlette.routing',
    'starlette.responses', 'starlette.middleware.base', 'starlette.websockets',
    'uvicorn.protocols.http.h11_impl', 'uvicorn.protocols.websockets.websockets_impl',
    'anyio._backends._asyncio'), 'asgi'))


def _legacy_module_at(depth):
    return sys._getframe(depth + 1).f_globals.get('__name__')


_module_at = getattr(sys, '_getframemodulename', _legacy_module_at)


def _collection_task():
    """Nearest recognized code at gen-2 start. This cannot attribute heap ownership."""
    try:
        # Skip this helper and GCWindow.__call__. Inspection can be refused by
        # the interpreter. Keep the event even if its origin is unavailable.
        for depth in range(2, 26):
            module = _module_at(depth)
            if module is None:
                break
            if type(module) is str and len(module) <= 96:
                task = _MODULE_TASKS.get(module)
                if task is not None:
                    return task
    except Exception:
        pass
    return 'other_thread'


@lru_cache(maxsize=1)
def source_fingerprint():
    digest = hashlib.sha256()
    try:
        files = ('live_pipeline_diagnostics.py','live_delay_probe.py','live_telemetry.py','game_sdk.py','traffic_log.py','session_health.py',
                     'driving_learning.py','driving_service.py','slip_shadow.py','live_views.py','overlay_control.py','overlay_reference.py',
                     'slip_vehicle_geometry.py','slip_live_passes.py','slip_practical.py','slip_angle.py',
                     'slip_practical_coaching.py',
                     'driving_observations.py','telemetry_channels.py','lmu_frame.py','lmu_python_reader.py','lmu_irsdk.py','lmu_sdk_layout.py','race_engineer.py',
                     'live_coaching.py','live_controls.py','corner_controls.py','control_recommendations.py',
                     'control_delivery.py','control_evidence.py','control_followup.py','control_maps.py',
                     'race_wheelspin.py','race_braking.py','temerario_controls.py',
                     'race_radio.py','radio_policy.py','voice_coach.py','voice_notes.py','live_reporting.py',
                     'analysis_support.py','backend_api.py','pit_voice_commands.py','race_plan.py',
                     'live_formation.py','radio_button_input.py','wheel_input.py','radio_buttons.py','speech_shortcuts.py','speech_timing.py','speech_window_cache.py',
                     'application_runtime.py','asgi_watchdog.py','local_speech.py','local_question_dialogue.py',
                     'radio_audio.py','spotter.py','number_splice.py','local_speech_worker.py',
                     'speech_input.py','speech_capture_diagnostics.py')
        modules = (module for group in _WORK_MODULES.values() for module in group)
        files += tuple(module.replace('.', '/') + '.py' for module in modules)
        for name in dict.fromkeys(files):
            digest.update(name.encode('ascii')+b'\0')
            digest.update((Path(__file__).parent / name).read_bytes().replace(b'\r\n',b'\n'))
    except OSError:
        return None
    return digest.hexdigest()


def finite(value):
    try:
        return value if type(value) in (int, float) and math.isfinite(value) else None
    except OverflowError:
        return None


def milliseconds(value):
    return round(min(value,604800.)*1000,3) if value is not None and value >= 0 else None


class GCWindow:
    """Process-wide cyclic GC only. Never take a live lock from a GC callback."""
    SITES = ('DriverInfo', 'SessionInfo', 'reader_other', 'other_thread')
    TASKS = ('driving_learning', 'slip_learning', 'overlay', *_WORK_MODULES, 'asgi')
    LABELS = SITES + TASKS

    def __init__(self):
        self.events = deque(maxlen=64)
        self.started = None
        self.lost_until = -math.inf
        self.reader = get_ident()
        self.full = (0,) * len(self.LABELS) + (0.,)

    def __enter__(self):
        self.reader = get_ident()
        try:
            gc.callbacks.append(self)
        except Exception:
            self.lost_until = math.inf
        return self

    def __exit__(self, *_):
        try:
            gc.callbacks.remove(self)
        except ValueError:
            pass

    def __call__(self, phase, info):
        try:
            now = perf_counter()
            generation = info['generation']
            if phase == 'start':
                site = None
                if generation == 2:
                    site = 'other_thread'
                    if get_ident() == self.reader:
                        section = reader_section()
                        site = section if section in ('DriverInfo', 'SessionInfo') else 'reader_other'
                    else:
                        task = getattr(worker_task, 'name', None)
                        if type(task) is str and task in self.TASKS:
                            site = task
                        else:
                            site = _collection_task()
                self.started = (now, generation, site)
            elif phase == 'stop':
                start, self.started = self.started, None
                if start is None or start[1] != generation or not 0 <= generation <= 2:
                    self.lost_until = now
                    return
                if len(self.events) == self.events.maxlen:
                    self.lost_until = self.events[0][1]
                self.events.append((start[0], now, generation, start[2]))
                if generation == 2:
                    totals = list(self.full)
                    totals[self.LABELS.index(start[2])] += 1
                    totals[-1] += now - start[0]
                    self.full = tuple(totals)
        except Exception:
            self.started = None
            self.lost_until = math.inf

    def overlap(self, begin, end):
        events = tuple(self.events)
        if begin < self.lost_until or (self.started and self.started[0] < end):
            return None
        seconds = [0., 0., 0.]
        for start, stop, generation, _ in reversed(events):
            if stop <= begin:
                break
            seconds[generation] += max(0., min(stop, end) - max(start, begin))
        return [milliseconds(s) for s in seconds]

    def longest_full_site(self, begin, end):
        # Allocation context at collection start, not ownership of the heap.
        longest, site = 0., None
        for start, stop, generation, label in tuple(self.events):
            duration = min(stop, end) - max(start, begin)
            if generation == 2 and duration > longest:
                longest, site = duration, label
        if begin < self.lost_until or (self.started and self.started[0] < end):
            return None
        return site


class ReadWait(NamedTuple):
    tick_returned: float
    requested: float
    before: float
    after: float
    poll: float
    gc_window: GCWindow
    cpu_before: tuple = None
    cpu_after: tuple = None


class PipelineDiagnostics:
    def __init__(self):
        self.latest = None
        self.lock_scope = None
        self.lock_peaks = {}
        self.previous_mono = self.previous_source = None
        self.fingerprint = source_fingerprint()
        self._previous_end = self._ingest = None
        self._peaks = None
        self._lmu_stats = {}
        self._pending = {}
        self._window = self._baseline = self._totals = None
        self._retry_pulse = None

    def full_gc_summary(self):
        """Completed collections between first and latest reads of this run."""
        if self._totals is None:
            return None
        delta = [a - b for a, b in zip(self._totals, self._baseline)]
        result = dict(zip(GCWindow.SITES, delta), total_ms=milliseconds(delta[-1]))
        tasks = {name: count for name, count in zip(GCWindow.TASKS, delta[len(GCWindow.SITES):]) if count}
        if tasks:
            # Preserve the historical aggregate. Task counts are a subset.
            result['other_thread'] += sum(tasks.values())
            result['other_thread_tasks'] = tasks
        return result

    def observe(self, run, game, source, wall, mono, elapsed, *, wait=None, lock_wait=None,
                gc_window=None, cpu=None, probe=None, read_stages=None):
        previous_end, self._previous_end = self._previous_end, None
        ingest, self._ingest = self._ingest, None
        if not isinstance(run, str) or not run or len(run) > 100 or game not in ('iracing','lmu'):
            return
        source, wall, mono, elapsed = map(finite, (source, wall, mono, elapsed))
        if wall is None or mono is None or elapsed is None or elapsed < 0:
            return
        previous = self.latest
        if not previous or previous['run_id'] != run or previous['game'] != game:
            previous = None
            self.previous_mono = self.previous_source = None
            self._peaks = None
            self._lmu_stats = {f'{stage}_{field}': 0 if field == 'count' else 0.
                               for stage in ('hold_timeout', 'data_timeout', 'copy_busy', 'wait_error')
                               for field in ('count', 'ms')} if game == 'lmu' else {}
            self._retry_pulse = None
        if not previous or self._window is not gc_window:
            self._window = gc_window
            self._baseline = gc_window.full if gc_window is not None else None
        self._totals = gc_window.full if gc_window is not None and gc_window.lost_until != math.inf else None
        gap = mono - self.previous_mono if self.previous_mono is not None else None
        source_gap = source - self.previous_source if source is not None and self.previous_source is not None else None
        self.latest = dict(version=2, scope='LATEST_BACKEND_READ', run_id=run, game=game,
                           source_fingerprint=self.fingerprint, source_fingerprint_basis='disk_at_observer_creation',
                           source_basis='accepted_live_sample_this_read' if source is not None else 'unavailable_this_read',
                           read_started_at=wall, source_session_time_s=source,
                           source_gap_ms=milliseconds(source_gap) if source_gap is not None and source_gap > 0 else None,
                           read_start_gap_ms=milliseconds(gap),
                           read_elapsed_ms=milliseconds(elapsed),
                           samples=(previous['samples'] if previous else 0)+1,
                           source_nonadvancing=(previous['source_nonadvancing'] if previous else 0)
                                + int(source_gap is not None and source_gap <= 0),
                           max_read_gap_ms=max(previous['max_read_gap_ms'] if previous else 0.,
                                               milliseconds(gap) or 0.),
                           max_read_elapsed_ms=max(previous['max_read_elapsed_ms'] if previous else 0.,milliseconds(elapsed)))
        if game == 'lmu':
            stages = self._clean_read_stages(read_stages) or {}
            self._observe_lmu_status(stages)
            self.latest['lmu_read_stats'] = dict(self._lmu_stats)
            self.latest['max_lmu_read_ms'] = max(previous['max_lmu_read_ms'] if previous else 0.,
                                                 stages.get('total_ms', 0.))
            # SDK read + adapter are inside the tick. Ingest can independently
            # dominate the tick, so keep the two rankings separate.
            if self.latest['read_elapsed_ms'] >= LMU_READ_MIN_MS:
                if stages:
                    self.latest['lmu_read'] = stages
                self._keep_lmu_read(run, stages, ingest=ingest, lock_wait=lock_wait)
        prior = self.previous_mono
        self.previous_mono, self.previous_source = mono, source
        self._previous_end = (mono + elapsed, milliseconds(finite(lock_wait)),
                              ingest[2:] if ingest and ingest[:2] == (run, game) else None, cpu)
        if self._retry_pulse:
            self._confirm_pulses(run, mono, probe)
        # Only adjacent, successfully observed reads with a normal scheduled wait.
        # A disconnect/backoff can still raise max_read_gap_ms, never these peaks.
        if previous and previous_end and wait and (self.latest['read_start_gap_ms'] or 0.) >= GAP_MIN_MS:
            try:
                self._keep_gap(previous, prior, previous_end, wait, cpu, probe)
            except Exception:
                # Failure of optional evidence must not cause an SDK reset.
                self.latest['gap_observation_failed'] = True

    @staticmethod
    def _clean_read_stages(value):
        if type(value) is not dict:
            return None
        result = {}
        for key in ('total_ms', 'source_total_ms', 'header_ms', 'process_check_ms', 'hold_wait_ms', 'data_wait_ms',
                    'copy_ms', 'decode_ms', 'snapshot_ms', 'adapter_ms'):
            number = finite(value.get(key))
            if number is not None and number >= 0:
                result[key] = round(min(number, 604800000.), 3)
        timeout = value.get('timeout_stage')
        if type(timeout) is str and timeout in ('hold', 'data'):
            result['timeout_stage'] = timeout
        wait_error = value.get('wait_error_stage')
        if type(wait_error) is str and wait_error in ('process', 'hold', 'data'):
            result['wait_error_stage'] = wait_error
        if value.get('copy_busy') is True:
            result['copy_busy'] = True
        return result or None

    def _observe_lmu_status(self, details):
        timeout = details.get('timeout_stage')
        error = details.get('wait_error_stage')
        if timeout:
            stage, field = f'{timeout}_timeout', f'{timeout}_wait_ms'
        elif error:
            stage, field = 'wait_error', 'process_check_ms' if error == 'process' else f'{error}_wait_ms'
        elif details.get('copy_busy'):
            stage, field = 'copy_busy', 'copy_ms'
        else:
            return
        self._lmu_stats[f'{stage}_count'] += 1
        self._lmu_stats[f'{stage}_ms'] = round(self._lmu_stats[f'{stage}_ms'] + details.get(field, 0.), 3)

    def _keep_lmu_read(self, run, details, *, ingest=None, lock_wait=None):
        """Track the peaks behind both max_read_elapsed_ms and max_lmu_read_ms."""
        latest = self.latest
        summary = self._peaks or dict(version=1, clock='perf_counter', game='lmu',
            source_fingerprint=self.fingerprint, active=[], unavailable=None)
        ingest_match = ingest if ingest and ingest[:2] == (run, 'lmu') else None
        row = dict(sample=latest['samples'], started_at=latest['read_started_at'],
                   read_ms=details.get('total_ms'), read_elapsed_ms=latest.get('read_elapsed_ms'),
                   source_total_ms=details.get('source_total_ms'),
                   source_session_time_s=latest.get('source_session_time_s'),
                   source_basis=latest.get('source_basis'),
                   ingest_wait_ms=ingest_match[2] if ingest_match else None,
                   ingest_held_ms=ingest_match[3] if ingest_match else None,
                   diagnostic_lock_wait_ms=milliseconds(finite(lock_wait)), stages=details)
        changes = {}
        for name, metric in (('lmu_reads', 'read_elapsed_ms'), ('lmu_source_reads', 'read_ms')):
            if row[metric] is None or row[metric] < LMU_READ_MIN_MS:
                continue
            rows = summary.get(name, [])
            if len(rows) < LMU_READ_PEAKS or row[metric] > rows[-1][metric]:
                changes[name] = sorted([*rows, row], key=lambda item: -item[metric])[:LMU_READ_PEAKS]
        if not changes:
            return
        self._peaks = dict(summary, **changes)
        self._pending[run] = self._peaks
        if len(self._pending) > PENDING_RUNS:
            del self._pending[next(iter(self._pending))]

    def _keep_gap(self, previous, start, previous_end, wait, cpu, probe):
        current = self.latest
        end, lock_wait, ingest, prior_cpu = previous_end
        stop = self.previous_mono
        if not (start <= end <= wait.tick_returned <= wait.before <= wait.after <= stop
                and 0 <= wait.poll <= stop - wait.after and (finite(wait.requested) or 0.) > 0):
            return
        active = previous['source_session_time_s'] is not None and self.previous_source is not None
        gap = current['read_start_gap_ms']
        summary = self._peaks or dict(version=1, clock='perf_counter', game=current['game'],
            source_fingerprint=self.fingerprint, active=[], unavailable=None)
        rows = summary['active']
        if active:
            if len(rows) == ACTIVE_PEAKS and gap <= rows[-1]['gap_ms']:
                return
        elif summary['unavailable'] and gap <= summary['unavailable']['gap_ms']:
            return
        actual = wait.after - wait.before
        row = dict(sample=current['samples'], gap_ms=gap,
            previous_started_at=previous['read_started_at'], started_at=current['read_started_at'],
            previous_source_s=previous['source_session_time_s'], source_s=self.previous_source,
            previous_read_ms=previous['read_elapsed_ms'], previous_diagnostic_lock_wait_ms=lock_wait,
            previous_ingest_wait_ms=ingest[0] if ingest else None,
            previous_ingest_held_ms=ingest[1] if ingest else None,
            diagnostic_tail_ms=milliseconds(wait.tick_returned - end),
            before_wait_ms=milliseconds(wait.before - wait.tick_returned),
            wait_requested_ms=milliseconds(wait.requested), wait_actual_ms=milliseconds(actual),
            wait_overrun_ms=milliseconds(max(0., actual - wait.requested)),
            after_wait_ms=milliseconds(stop - wait.after), poll_ms=milliseconds(wait.poll),
            gc_by_generation_ms=wait.gc_window.overlap(start, stop),
            longest_gen2_start=wait.gc_window.longest_full_site(start, stop),
            gc_during_wait_ms=wait.gc_window.overlap(wait.before, wait.after),
            gc_overrun_ms=wait.gc_window.overlap(min(wait.before + wait.requested, wait.after), wait.after))
        try:
            # Pairs are backend process CPU and reader CPU, in milliseconds.
            row['cpu_ms'] = dict(gap=cpu_delta(prior_cpu, cpu),
                                 wait=cpu_delta(wait.cpu_before, wait.cpu_after),
                                 before_wait=cpu_delta(prior_cpu, wait.cpu_before))
            if probe is not None:
                # For a late wake compare only the excess, excluding scheduled sleep.
                late = actual - wait.requested >= GAP_MIN_MS / 1000
                left, right = (wait.before + wait.requested, wait.after) if late else (start, stop)
                scope = 'wait_overrun' if late else 'gap'
                evidence = dict(probe.measure(left, right), scope=scope)
                row['pulses'] = evidence
                if evidence['pattern'] == 'unknown':
                    self._retry_pulse = (row, left, right, probe)
        except Exception:
            row['pulses'] = {'pattern': 'unknown'}
        # Replace instead of mutating the snapshot held by an in-flight writer.
        if active:
            rows = sorted([*rows, row], key=lambda r: -r['gap_ms'])[:ACTIVE_PEAKS]
            self._peaks = dict(summary, active=rows)
        else:
            self._peaks = dict(summary, unavailable=row)
        run = current['run_id']
        self._pending[run] = self._peaks
        if len(self._pending) > PENDING_RUNS:
            del self._pending[next(iter(self._pending))]

    def _confirm_pulses(self, run, now, probe):
        # The reader can wake first after a common stall. Recheck once after
        # the witnesses have had time to resume; never wait for them.
        row, left, right, original = self._retry_pulse
        if now - right < .080 and probe is original:
            return
        self._retry_pulse = None
        if probe is not original:
            return
        try:
            pulses = probe.measure(left, right)
            if pulses['pattern'] == 'unknown':
                return
            updated = dict(row, pulses=dict(pulses, scope=row['pulses']['scope']))
            peaks = self._peaks
            if peaks['unavailable'] is row:
                peaks = dict(peaks, unavailable=updated)
            elif any(r is row for r in peaks['active']):
                peaks = dict(peaks, active=[updated if r is row else r for r in peaks['active']])
            else:
                return
            self._pending[run] = self._peaks = peaks
        except Exception:
            pass  # Keep the original, incomplete measurement.

    def pending_gaps(self):
        return list(self._pending.items())

    def gaps_saved(self, run, summary):
        if self._pending.get(run) is summary:
            del self._pending[run]

    def observe_lock(self, run, game, section, wait, held):
        """Completed critical sections only. Call under the live lock."""
        if not run or section not in ('ingest', 'spotter', 'health'):
            return
        if self.lock_scope != (run, game):
            self.lock_scope = (run, game)
            self.lock_peaks.clear()
        for kind, duration in (('wait', wait), ('held', held)):
            key = f'max_{section}_lock_{kind}_ms'
            value = milliseconds(finite(duration))
            if value is not None:
                self.lock_peaks[key] = max(value, self.lock_peaks.get(key, 0.))
        if section == 'ingest':
            self._ingest = (run, game, milliseconds(finite(wait)), milliseconds(finite(held)))

    def snapshot(self):
        if not self.latest:
            return None
        result = dict(self.latest)
        if self.lock_scope == (result['run_id'], result['game']):
            result.update(self.lock_peaks)
        return result
