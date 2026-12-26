"""Own the optional tire window independently of the coaching HUD."""
from __future__ import annotations

import json
import hashlib
import math
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, StrictBool, Field, StrictInt, StrictFloat, model_validator

ROOT = Path(__file__).resolve().parents[1]
ADVICE_INTERVAL_S = 30   # recompute pressure advice at most this often for the same context
ADVICE_PIT_LAPS = 3      # say the next-stop advice when the pit wall has this many fuel laps left
STINT_MIDDLE_S = 30 * 60  # advice targets the middle of a typical stint after the stop (or the start)
TRACK_CHANGE_C = 3.      # forecast track temperature change worth a call before the next stop
ERRORS = {
    'dependencies_missing': '타이어 OCR 패키지가 없습니다. 설치.bat을 실행한 뒤 다시 켜 주세요.',
    'ocr_unavailable': 'Windows OCR을 시작하지 못했습니다. Windows 언어의 OCR 기능을 확인한 뒤 다시 켜 주세요.',
    'process_exited': '타이어 오버레이가 종료되었습니다. 다시 켜기를 눌러 주세요.',
}


def _cleanup_all(actions, records=None):
    """Attempt independent leaves, retaining the caller's primary exception."""
    primary = sys.exception()
    failures = []
    for label, action in actions:
        try:
            action()
        except BaseException as error:
            error.add_note('Tire cleanup: ' + label)
            failures.append(error)
            if records is not None:
                records.append({'resource': label, 'error_type': type(error).__name__, 'message': str(error)[:200]})
                del records[:-32]
    if failures:
        if primary is not None:
            for error in failures:
                primary.add_note(f'Secondary tire cleanup failure: {type(error).__name__}: {error}')
        else:
            raise BaseExceptionGroup('Tire cleanup failures', failures)
    return failures


class TireOverlayController:
    def __init__(self, path=None, *, popen=subprocess.Popen, game='iracing', audio=None, run_link=lambda snapshot:'', driving_context=lambda snapshot:None,
                 pit_window=lambda:None, telemetry_dirs=()):
        if game not in ('iracing', 'lmu'):
            raise ValueError('Unsupported tire game')
        self.game, self.audio = game, audio
        self.run_link = run_link
        self.driving_context = driving_context
        # Laps of fuel left from the pit wall's own calculation, for timing the next-stop call.
        self.pit_window = pit_window
        self.advice, self.advice_key, self.advice_due, self.advice_busy = None, None, 0., False
        # Each car's lowest setup cold pressure, learned from the driver's .ibt / .duckdb files.
        self.telemetry_dirs = telemetry_dirs if callable(telemetry_dirs) else tuple(telemetry_dirs)
        self.floors = None
        self.path = Path(path) if path is not None else None
        self.popen = popen
        self.operation_lock = threading.RLock()
        self.condition = threading.Condition(threading.RLock())
        self.process = None
        self.enabled, self.fixed, self.loaded = False, False, False
        self.voice_enabled = False
        self.lmu_open_setup = False  # LMU only: the driver confirms open setups, so pressure advice may run
        # LMU only: keep recording tire history with the window and voice off. Shared memory
        # costs no screen capture, and advice needs the evidence.
        self.lmu_record = game == 'lmu'
        self.logged_status = None
        from tire_reader.advisor import TireAdvisor
        self.advisor = TireAdvisor(prepared=self._prepared)
        self.snapshot = None
        self.history = None
        self.appearance = {'background_opacity': 85, 'content_opacity': 100, 'radius': 12}
        self.ready, self.error, self.current = False, None, {}
        self.sequence, self.replies = 0, {}
        self.ocr, self.digit_reader = None, None
        self.lifecycle = 0
        self.closed = False
        self._advice_context = self._advice_binding = None
        self._last_source_t = self._source_received_at = None
        self._source_scope = None
        self._job_serial = 0
        self._job_ticket = None
        self._advice_workers = {}
        self.reader_thread = None
        self.shutdown_debt = []
        self.cleanup_errors = []

    def _floors(self):
        if self.floors is None:
            from tire_reader import pressure_floor as found
            # LMU folders are looked up when first needed (Steam libraries, imports).
            dirs = self.telemetry_dirs() if callable(self.telemetry_dirs) else self.telemetry_dirs
            if self.game == 'iracing' and dirs:
                self.floors = found.PressureFloors(self._path().with_name('tires-floors.json'), dirs)
            elif self.game == 'lmu' and dirs:
                self.floors = found.PressureFloors(self._path().with_name('tires-floors.json'), dirs,
                    reader=found.read_lmu_setup, pattern='*.duckdb', resolve=found.lmu_car)
        return self.floors

    def _path(self):
        if self.path is None:
            from app_settings import data_dir
            self.path = data_dir() / 'overlay' / self.game / 'tires.json'
        return self.path

    def _load(self):
        if self.loaded:
            return
        try:
            path = self._path()
            saved = json.loads(path.read_text(encoding='utf-8')) if path.stat().st_size < 4096 else {}
            if isinstance(saved, dict):
                self.enabled = saved.get('enabled') is True
                self.voice_enabled = saved.get('voice_enabled') is True
                self.fixed = saved.get('fixed') is True
                self.lmu_open_setup = self.game == 'lmu' and saved.get('lmu_open_setup') is True
                self.lmu_record = self.game == 'lmu' and saved.get('lmu_record') is not False
                for key, maximum in (('background_opacity', 100), ('content_opacity', 100), ('radius', 32)):
                    value = saved.get(key)
                    if type(value) is int and 0 <= value <= maximum:
                        self.appearance[key] = value
        except (OSError, ValueError):
            pass
        self.loaded = True

    def _save(self):
        path = self._path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix('.tmp')
        try:
            temporary.write_text(json.dumps({'enabled': self.enabled, 'voice_enabled': self.voice_enabled,
                'fixed': self.fixed, 'lmu_open_setup': self.lmu_open_setup, 'lmu_record': self.lmu_record,
                **self.appearance}), encoding='utf-8')
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def _position_path(self):
        return self._path().with_name('tires-position.json')

    def _targets(self):
        from tire_reader.targets import TireTargets
        return TireTargets(self._path().with_name('tires-targets.json'))

    def _state_source(self, car, targets):
        """How tire states are judged for this car; None means voice has nothing to judge."""
        from tire_reader.color_state import PROFILES
        if self.game == 'iracing' and car in PROFILES:
            return 'dash_color'
        if targets.get('pressure_low_bar') is not None or targets.get('temp_low_c') is not None:
            return 'targets'
        return None

    def status(self):
        with self.operation_lock, self.condition:
            self._load()
            self._sync_advice()
            running = self.process is not None and self.process.poll() is None
            car = self.current.get('car_path')
            targets = self._targets().get(car)
            performance = dict(self.advisor.performance.view)
            if not running or self.snapshot is None or not 0 <= time.monotonic()-self.snapshot.observed_at < 2.5:
                performance.update(status='learning',reason='measurement_gap',front=False,rear=False)
            return {'version': 1, 'supported': sys.platform == 'win32', 'enabled': self.enabled,
                    'game': self.game, 'voice_enabled': self.voice_enabled,
                    'voice_audio_ready': self.audio.ready() if self.voice_enabled and hasattr(self.audio, 'ready') else None,
                    'state_source': self._state_source(car, targets) if car else None,
                    'ocr_language': self.ocr['language'] if self.ocr else None,
                    'digit_reader': self.digit_reader,
                    'advice': self.advice,
                    'advice_owner': self._advice_binding,
                    'shutdown_debt': list(self.shutdown_debt),
                    'cleanup_errors': list(self.cleanup_errors),
                    'lmu_open_setup': self.lmu_open_setup if self.game == 'lmu' else None,
                    'lmu_record': self.lmu_record if self.game == 'lmu' else None,
                    'pressure_floor_files': self.floors.status() if self.floors is not None else None,
                    'advice_audio_ready': self.audio.advice_ready() if self.voice_enabled and hasattr(self.audio, 'advice_ready') else None,
                    'targets': targets,
                    'target_temperature_kind': next((v.temp_kind for v in self.snapshot.wheels.values() if v.temp_kind), None) if self.snapshot else None,
                    'history_error': bool(self.history and self.history.error),
                    'coaching': dict(self.advisor.coaching.view),
                    'performance': performance,
                    'voice_event': self.advisor.current(time.monotonic()) if self.voice_enabled and running else None,
                    'fixed': self.fixed, **self.appearance, 'running': running, 'ready': self.ready and running,
                    **self.current, 'visible': self.enabled and running and self.current.get('visible') is True,
                    'error': self.error, 'unit': 'bar', 'temperature_unit': 'C', 'interval_s': 1, 'warmup_s': 10}

    def _read(self, process):
        try:
            for line in process.stdout:
                if len(line) > 16384:
                    break
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                with self.condition:
                    if self.process is not process:
                        return
                    kind = message.get('type')
                    if kind == 'ready':
                        self.ready = True
                        tags = message.get('ocr_languages')
                        tags = [t[:16] for t in tags if isinstance(t, str)][:16] if isinstance(tags, list) else None
                        self.ocr = {'language': message['ocr_language'][:16] if isinstance(message.get('ocr_language'), str) else None,
                                    'languages': tags} if tags is not None else None
                    elif kind == 'state':
                        from tire_reader.snapshot import TireSnapshot
                        data = message.get('tire_snapshot')
                        previous = self.snapshot
                        raw = None
                        self.snapshot = None
                        if isinstance(data, dict):
                            try:
                                raw = TireSnapshot.from_dict(data)
                                self.snapshot = self._targets().apply(raw)
                            except (ValueError, KeyError, TypeError):
                                pass
                        context = self.driving_context(self.snapshot) if self.snapshot else None
                        if self.snapshot is not None and (self.enabled or self.voice_enabled):
                            self.advisor.performance.attach(self._path().with_name('tires-performance.json'))
                        self.advisor.observe(self.snapshot.to_dict() if self.snapshot else None,
                                             enabled=self.voice_enabled, context=context, analyze=self.enabled)
                        self._send_performance()
                        self._schedule_advice()
                        if self.snapshot is not None or previous is not None:
                            from tire_reader.history import TireHistoryWriter
                            from tire_reader.log_export import diagnostics
                            if self.history is None:
                                self.history = TireHistoryWriter(self._path().with_name('tires-history.sqlite3'))
                            selected = self.snapshot or previous
                            detail=diagnostics(message,self.snapshot,raw,self._targets().get(selected.car),
                                    enabled=self.enabled,voice_enabled=self.voice_enabled)
                            detail['coaching']=dict(self.advisor.coaching.view)
                            detail['performance']=dict(self.advisor.performance.view)
                            status = message.get('status')
                            # An unsupported car (no tire page) is logged only when the status changes, so long
                            # sessions in it do not push supported-car evidence out of the bounded history.
                            if status != 'unsupported_car':
                                self.history.submit(self.snapshot,run_id=self.run_link(selected),diagnostics=detail)
                            elif status != self.logged_status:
                                self.history.submit(None,run_id=self.run_link(selected),diagnostics=detail)
                            self.logged_status = status
                        self.current = {key: message.get(key) for key in
                            ('visible', 'status', 'warmup_remaining_s', 'car_name', 'pressure',
                             'temperature', 'display_status', 'temperature_kind', 'car_path', 'measurement')}
                        digits = message.get('digit_reader')
                        if isinstance(digits, dict):
                            self.digit_reader = {'mode': digits.get('mode') if digits.get('mode') in ('learning', 'self') else None,
                                **{k: digits.get(k) for k in ('compared', 'needed', 'digits_learned', 'values_seen',
                                   'values_needed', 'verify_disagreements') if type(digits.get(k)) is int},
                                'agreement': digits.get('agreement') if isinstance(digits.get('agreement'), float) else None}
                    elif kind == 'fatal':
                        self.error = ERRORS.get(message.get('code'), ERRORS['ocr_unavailable'])
                    elif kind == 'reply' and type(message.get('id')) is int:
                        self.replies[message['id']] = message.get('ok') is True
                    elif kind == 'user_disabled':
                        self.enabled = False
                        try:
                            self._save()
                        except OSError:
                            self.error = '타이어 오버레이 설정을 저장하지 못했습니다.'
                        threading.Thread(target=self.update, kwargs={'enabled': False}, daemon=True).start()
                    self.condition.notify_all()
        finally:
            with self.condition:
                if self.process is process:
                    self.ready = False
                    self.current = {}
                    self.snapshot = None
                    self._invalidate_advice()
                    if self._wants_process(self.enabled, self.voice_enabled) and not self.error:
                        self.error = ERRORS['process_exited']
                    self.condition.notify_all()

    def _start(self):
        if sys.platform != 'win32':
            raise RuntimeError('타이어 OCR 오버레이는 Windows에서 사용할 수 있습니다.')
        if self.closed:
            self.closed = False
            self.lifecycle += 1
        if self.process is not None:
            if self.process.poll() is None and self.ready:
                return
            self._stop()
        executable = Path(sys.executable)
        windowless = executable.with_name('pythonw.exe')
        if windowless.is_file():
            executable = windowless
        self.error, self.current, self.ready = None, {}, False
        args = [str(executable), str(ROOT / 'scripts' / 'tire_overlay.py'),
                '--position', str(self._position_path()), '--game', self.game]
        if not self.enabled:
            args.append('--hidden')
        if self.fixed:
            args.append('--fixed')
        for key, value in self.appearance.items():
            args.extend(['--' + key.replace('_', '-'), str(value)])
        try:
            process = self.popen(args, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, encoding='utf-8', bufsize=1,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except OSError as error:
            self.error = str(error)
            raise
        with self.condition:
            self.process = process
            self.reader_thread = threading.Thread(target=self._read, args=(process,), name='tire-overlay-state', daemon=True)
            self.reader_thread.start()
            deadline = time.monotonic() + 12
            while not self.ready and not self.error and process.poll() is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.condition.wait(min(remaining, .2))
            started = self.ready
            error = self.error or '타이어 오버레이 시작 시간이 초과되었습니다. 다시 켜 주세요.'
        if not started:
            self._stop()
            self.error = error
            raise RuntimeError(error)

    def _command(self, action, **payload):
        with self.condition:
            process = self.process
            if process is None or process.poll() is not None or not self.ready:
                raise RuntimeError(ERRORS['process_exited'])
            self.sequence += 1
            ticket = self.sequence
            try:
                process.stdin.write(json.dumps({'id': ticket, 'action': action, **payload}) + '\n')
                process.stdin.flush()
            except (OSError, ValueError) as error:
                raise RuntimeError(ERRORS['process_exited']) from error
            deadline = time.monotonic() + 3
            while ticket not in self.replies and process.poll() is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.condition.wait(min(remaining, .1))
            if not self.replies.pop(ticket, False):
                raise RuntimeError('타이어 오버레이에 설정을 적용하지 못했습니다. 다시 켜 주세요.')

    def _stop(self):
        with self.condition:
            process = self.process
            self.ready, self.current, self.replies = False, {}, {}
            self.snapshot = None
        def invalidate():
            with self.condition:
                self._invalidate_advice(reset_source=True)
        actions = [('advice invalidation', invalidate), ('advisor reset', self.advisor.reset)]
        if process is not None:
            def reap():
                if process.poll() is None:
                    try:
                        process.wait(timeout=3)
                    except (OSError, subprocess.TimeoutExpired):
                        try:
                            process.terminate()
                            process.wait(timeout=2)
                        except (OSError, subprocess.TimeoutExpired):
                            process.kill()
                            process.wait(timeout=2)
                if process.poll() is not None:
                    self.process = None
            actions.extend([('child stdin', lambda: process.stdin.close() if process.stdin else None),
                            ('child wait/terminate/kill', reap),
                            ('child stdout', lambda: process.stdout.close() if process.stdout else None)])
        _cleanup_all(actions, self.cleanup_errors)

    def _wants_process(self, enabled, voice):
        """The measurement process runs for the window, the voice, or LMU record-only history."""
        return enabled or voice or self.game == 'lmu' and self.lmu_record

    def start(self):
        with self.operation_lock:
            self._load()
            # LMU's record-only mode runs too, so its minimum is learned before the first garage visit.
            if self._wants_process(self.enabled, self.voice_enabled) and self._floors() is not None:
                self.floors.scan_in_background()  # ready before the first garage visit
            if self._wants_process(self.enabled, self.voice_enabled):
                try:
                    self._start()
                except (OSError, RuntimeError) as error:
                    self.error = str(error)

    def update(self, *, enabled=None, voice_enabled=None, fixed=None, background_opacity=None, content_opacity=None, radius=None,
               lmu_open_setup=None, lmu_record=None):
        with self.operation_lock:
            self._load()
            if (lmu_open_setup is not None or lmu_record is not None) and self.game != 'lmu':
                raise ValueError('LMU 설정입니다.')
            if lmu_open_setup is not None:
                self.lmu_open_setup, self.advice, self.advice_key = lmu_open_setup, None, None
            if lmu_record is not None:
                self.lmu_record = lmu_record
            appearance = {key: value for key, value in dict(background_opacity=background_opacity,
                content_opacity=content_opacity, radius=radius).items() if value is not None}
            target_enabled = self.enabled if enabled is None else enabled
            target_voice = self.voice_enabled if voice_enabled is None else voice_enabled
            if not self._wants_process(target_enabled, target_voice):
                self._stop()
            if fixed is not None and fixed != self.fixed:
                if self.process is not None and self.process.poll() is None:
                    self._command('fixed', fixed=fixed)
                self.fixed = fixed
            if appearance:
                if self.process is not None and self.process.poll() is None:
                    self._command('appearance', **appearance)
                self.appearance.update(appearance)
            previous = self.enabled, self.voice_enabled
            already_running = self.process is not None and self.process.poll() is None and self.ready
            self.enabled, self.voice_enabled = target_enabled, target_voice
            try:
                if self._wants_process(target_enabled, target_voice):
                    self._start()
                    if already_running and previous[0] != target_enabled:
                        self._command('display', enabled=target_enabled)
            except (OSError, RuntimeError):
                self.enabled, self.voice_enabled = previous
                raise
            if not self.voice_enabled:
                self.advisor.reset()
            self._save()
            if not self._wants_process(target_enabled, target_voice):
                self.error = None
            return self.status()

    def reset_position(self):
        with self.operation_lock:
            if self.process is not None and self.process.poll() is None:
                self._command('reset_position')
            else:
                from tire_reader.positions import TirePositions
                TirePositions(self._position_path()).reset()
            return self.status()

    def close(self):
        with self.operation_lock:
            self.closed = True
            def invalidate():
                with self.condition:
                    self._invalidate_advice()
            def history_close():
                if self.history is not None:
                    result = self.history.close()
                    if not isinstance(result, dict) or not result.get('shutdown_debt'):
                        self.history = None
            def join_workers():
                workers = [self.reader_thread, *self._advice_workers.values()]
                deadline = time.monotonic() + 2
                for worker in workers:
                    if worker is not None and worker is not threading.current_thread() and worker.ident is not None:
                        worker.join(timeout=max(0., deadline-time.monotonic()))
            try:
                _cleanup_all([('retained advice', invalidate), ('controller stop', self._stop), ('history', history_close),
                              ('performance', self.advisor.performance.close), ('workers', join_workers)], self.cleanup_errors)
            finally:
                self.shutdown_debt = ([{'resource': 'child'}] if self.process is not None else [])
                for label, worker in [('reader', self.reader_thread), *[(f'advice:{k}', v) for k,v in self._advice_workers.items()]]:
                    if worker is not None and worker.is_alive():
                        self.shutdown_debt.append({'resource': label})
                if self.history is not None:
                    self.shutdown_debt.append({'resource': 'history'})
            return {'closed': not self.shutdown_debt, 'shutdown_debt': list(self.shutdown_debt)}

    def _fixed_setup(self, s):
        """iRacing tells; LMU does not, so the driver states that the session uses open setups."""
        if self.game == 'iracing':
            return s.fixed_setup
        return False if self.lmu_open_setup else None

    def _advice_kind(self, s):
        if s is None or not s.car or not s.track or self.game == 'lmu' and not self.lmu_open_setup:
            return None
        if s.in_garage is True:
            return 'garage'
        if s.active and s.on_pit_road is False and s.session_type in ('Race', 'Practice', 'Offline Testing'):
            return 'next_pit'
        return None

    def _invalidate_advice(self, *, reset_source=False):
        """Caller holds condition; invalidate tickets and retained media together."""
        self.lifecycle += 1
        self.advice = self.advice_key = self._advice_binding = self._advice_context = None
        self.advice_due = 0.
        self.advice_busy = False
        self._job_ticket = None
        self.advisor.advice_event = None
        if reset_source:
            self._last_source_t = self._source_received_at = self._source_scope = None
        self._send_advice(None)

    @staticmethod
    def _forecast_for_advice(s):
        from tire_reader.sdk import finite
        view = s.weather_forecast
        if (not isinstance(view, dict) or not view.get('entries') or not s.weather_owner
                or view.get('owner') != s.weather_owner or finite(s.session_time_of_day_s) is None):
            return None
        forecast_t, source_t = finite(view.get('source_time')), finite(s.t)
        if forecast_t is None or source_t is None or not 0 <= source_t - forecast_t < 2.5:
            return None
        return view

    def _dependency_key(self, s, kind):
        # Source time and host receive time are not dependency identity. Advancing
        # observations of the same setup must not starve an asynchronous job.
        owner = (*s.identity, s.native_session_ref, self.run_link(s))
        usable = self._forecast_for_advice(s) is not None
        # Only the forecast fallback uses air temperature. Its output has 0.1 C
        # precision. Do not restart history work for every tiny sensor change.
        # The calculation itself uses the snapshot's full precision.
        air = round(s.air_temp_c, 1) if usable and s.air_temp_c is not None else None
        dependencies = dict(kind=kind, setup=s.cold_pressure_kpa, installed=s.installed_cold_kpa,
            installed_source=s.installed_cold_source, installed_lap=s.installed_lap,
            stop=(s.pit_snapshot or {}).get('stop'), fixed_setup=self._fixed_setup(s),
            targets=self._targets().get(s.car),
            forecast={k:v for k,v in (s.weather_forecast or {}).items() if k != 'source_time'},
            forecast_owner=s.weather_owner, forecast_usable=usable,
            track_temp=s.track_temp_c, air_temp=air)
        digest = hashlib.sha256(json.dumps(dependencies, sort_keys=True, separators=(',', ':'),
                                          allow_nan=False).encode()).hexdigest()
        return owner, digest

    def _sync_advice(self):
        """Revoke before scheduling, publication, status, render and ACK."""
        s, now = self.snapshot, time.monotonic()
        kind = self._advice_kind(s)
        valid = (not self.closed and s is not None and kind is not None and s.game == self.game
                 and bool(s.session_key) and type(s.t) in (int, float) and math.isfinite(s.t)
                 and type(s.observed_at) in (int, float) and math.isfinite(s.observed_at)
                 and 0 <= now-s.observed_at < 2.5)
        key = self._dependency_key(s, kind) if valid else None
        owner_changed = valid and key[0] != self._source_scope
        rewind_or_gap = (valid and not owner_changed and self._last_source_t is not None
                         and (s.t < self._last_source_t or s.t-self._last_source_t > 2.5))
        if valid and (owner_changed or s.t != self._last_source_t):
            self._source_scope = key[0]
            self._last_source_t, self._source_received_at = s.t, now
        if valid and self._source_received_at is not None and not 0 <= now-self._source_received_at < 2.5:
            key = None
        if key != self._advice_context or rewind_or_gap:
            self._invalidate_advice()
            self._advice_context = key
        return key

    def _begin_advice(self, s, kind):
        key = self._sync_advice()
        if key is None or key != self._dependency_key(s, kind):
            return None
        self._job_serial += 1
        ticket = (self.lifecycle, self._job_serial, key)
        self._job_ticket = ticket
        self.advice_busy = True
        return ticket

    def _schedule_advice(self):
        """Called with the condition held; the database work runs on its own thread."""
        s = self.snapshot
        current_key = self._sync_advice()
        kind = self._advice_kind(s)
        if kind is None or current_key is None:
            return
        key = current_key
        now = time.monotonic()
        if self.advice is not None and self._advice_binding == (self.lifecycle, key):
            self._send_advice(self.advice if kind == 'garage' and self.advice.get('status') == 'ready' else None)
        if self.advice_busy or key == self.advice_key and now < self.advice_due:
            return
        if sum(w.is_alive() for w in self._advice_workers.values()) >= 2:
            return
        ticket = self._begin_advice(s, kind)
        if ticket is None:
            return
        self.advice_key, self.advice_due = key, now + ADVICE_INTERVAL_S
        worker = threading.Thread(target=self._compute_advice, args=(s, kind, ticket), name='tire-advice', daemon=True)
        self._advice_workers[ticket[1]] = worker
        try:
            worker.start()
        except BaseException:
            self._advice_workers.pop(ticket[1], None)
            if self._job_ticket == ticket:
                self._job_ticket, self.advice_busy = None, False
            raise

    def _expected_track(self, s, kind, laps):
        """Track temperature for the middle of the stint the advice is for, and how it was found."""
        from tire_reader.weather_panel import Forecast, expected_track, learned_offset
        view = self._forecast_for_advice(s)
        forecast = Forecast.from_view(view) if view is not None else None
        now = s.session_time_of_day_s
        if forecast is None or not forecast.entries or now is None:
            return s.track_temp_c, {'basis': 'current', 'track_now_c': s.track_temp_c}
        ahead = 0.
        if kind == 'next_pit' and isinstance(laps, (int, float)) and isinstance(s.lap_last_s, (int, float)):
            ahead = laps * s.lap_last_s  # until the stop, then half of a typical stint
        at = now + ahead + STINT_MIDDLE_S
        air = forecast.air_at(at)
        learned = (learned_offset(self._path().with_name('tires-history.sqlite3'), s.game, s.track, at)
                   if air is not None else None)
        value, basis = expected_track(forecast, at_s=at, air_now=s.air_temp_c, track_now=s.track_temp_c, learned=learned)
        return value, {'basis': basis or 'current', 'minutes_ahead': round((at - now) / 60), 'air_c': air,
                       'track_c': value, 'track_now_c': s.track_temp_c, 'recent_misses_c': forecast.misses[-4:]}

    def _compute_advice(self, s, kind, ticket=None):
        with self.condition:
            if ticket is None:
                ticket = self._begin_advice(s, kind)
            if ticket is None:
                return
        try:
            self._calculate_advice(s, kind, ticket)
        finally:
            with self.condition:
                self._advice_workers.pop(ticket[1], None)
                if self._job_ticket == ticket:
                    self._job_ticket, self.advice_busy = None, False

    def _calculate_advice(self, s, kind, ticket):
        from tire_reader.pressure_advice import recommendation
        laps = None
        if kind == 'next_pit':
            try:
                laps = (self.pit_window() or {}).get('fuel_laps')
            except Exception:
                laps = None
        try:
            track_temp, forecast = self._expected_track(s, kind, laps)
            history = self._path().with_name('tires-history.sqlite3')
            # Compared with the setup in the garage, and with the tires on the car during a run.
            setup = {w: v for w, v in s.cold_pressure_kpa.items() if v is not None}
            current = setup if kind == 'garage' and setup else s.installed_cold_kpa
            floors = self._floors()
            if floors is not None:
                floors.scan_in_background()  # new telemetry files since the last scan
            file_lowest = floors.lowest(s.car)[0] if floors is not None else None
            result = recommendation(history, game=s.game, car=s.car,
                track=s.track, targets=self._targets().get(s.car), fixed_setup=self._fixed_setup(s),
                track_temp=track_temp, kind=kind, installed=s.installed_cold_kpa,
                installed_sources=s.installed_cold_source, forecast=forecast, current=current,
                file_lowest=file_lowest)
            if kind == 'next_pit':
                from tire_reader.stint_wear import projection
                result['double_stint'] = projection(history, s, fuel_laps=laps)
        except Exception as error:  # advice must never stop measurement or voice
            result = {'kind': kind, 'status': 'withheld', 'reason': 'advice_error', 'error_type': type(error).__name__}
            forecast = None
        with self.condition:
            key = self._sync_advice()
            self._advice_workers.pop(ticket[1], None)
            if ticket != self._job_ticket:
                return
            self._job_ticket, self.advice_busy = None, False
            if self.closed or ticket[0] != self.lifecycle or ticket[2] != key:
                return
            self.advice = {**result, 'car': s.car, 'fuel_laps': laps if isinstance(laps, (int, float)) else None}
            self._advice_binding = (self.lifecycle, key)
            # Speak only when a pressure should actually move; "stay at the minimum" is screen-only.
            ready = result.get('status') == 'ready' and result.get('action') == 'change'
            if ready and self.voice_enabled and kind == 'garage':
                self.advisor.offer('advice_garage', s.session_key, garage=True, game=s.game)
            elif ready and self.voice_enabled and isinstance(laps, (int, float)) and laps <= ADVICE_PIT_LAPS:
                self.advisor.offer('advice_next_pit', f"{s.session_key}:{(s.pit_snapshot or {}).get('stop')}",
                                   garage=False, game=s.game)
            change = (forecast or {}).get('track_c'), (forecast or {}).get('track_now_c')
            if (ready and kind == 'next_pit' and self.voice_enabled and str((forecast or {}).get('basis')).startswith('forecast')
                    and all(isinstance(v, (int, float)) for v in change) and abs(change[0] - change[1]) >= TRACK_CHANGE_C):
                self.advisor.offer('track_temp_change', f"{s.session_key}:{(s.pit_snapshot or {}).get('stop')}",
                                   garage=False, game=s.game)
            self._send_advice(result if kind == 'garage' and result.get('status') == 'ready' else None)

    def _send_advice(self, result):
        """Garage numbers for the tire window (bar, two decimals). Fire-and-forget; caller holds the condition."""
        process = self.process
        if process is None or process.poll() is not None or not self.ready:
            return
        values = ({w: (f"{v['cold_kpa'] / 100:.2f}" if isinstance(v.get('cold_kpa'), (int, float)) else None)
                   for w, v in result['wheels'].items()} if result else None)
        try:
            s = self.snapshot
            advisory = ({'version': 1, 'owner': [*s.identity, s.native_session_ref],
                         'source_t': s.t, 'lease_s': 2.5, 'lifecycle': self.lifecycle,
                         'dependency': self._advice_context[1], 'values': values}
                        if result and s is not None and self._advice_context is not None else None)
            process.stdin.write(json.dumps({'id': 0, 'action': 'advice', 'advisory': advisory}) + '\n')
            process.stdin.flush()
        except (OSError, ValueError):
            pass

    def _send_performance(self):
        """One bounded pipe update per observation; the child independently expires it."""
        process, s = self.process, self.snapshot
        if not self.ready or process is None or process.poll() is not None:
            return
        view = {k:self.advisor.performance.view.get(k) for k in ('status','front','rear','mode')}
        if s is not None:
            view.update(game=s.game,car=s.car,session_key=s.session_key,epoch=s.epoch,updated_at=s.observed_at)
        try:
            process.stdin.write(json.dumps({'id':0,'action':'performance','view':view})+'\n')
            process.stdin.flush()
        except (OSError, ValueError):
            pass

    def reset_digit_learning(self):
        with self.operation_lock:
            car = self.current.get('car_path')
            if not car:
                raise ValueError('측정 중인 차량이 없습니다.')
            self._command('reset_digits', car=car)
            return self.status()

    def _prepared(self, text):
        try:
            return bool(self.audio.available(text))
        except (AttributeError, OSError, ValueError, KeyError):
            return False  # observing the tires goes on; every wheel is then named by itself

    def render_voice(self, identifier):
        with self.operation_lock, self.condition:
            self._sync_advice()
            event = self.advisor.current(time.monotonic()) if self.voice_enabled else None
            if not event or event['id'] != identifier or self.audio is None:
                return {'event': None}
            text = event['text']
        try:
            encoded = self.audio(text)  # Prepared clips only; no runtime synthesis.
        except (OSError, ValueError, KeyError):
            return {'event': None, 'missing_prepared_audio': True}
        with self.operation_lock, self.condition:
            self._sync_advice()
            current = self.advisor.current(time.monotonic()) if self.voice_enabled else None
            if not current or current['id'] != identifier:
                return {'event': None}
            return {'event': {**current,'run_id':self.run_link(self.snapshot)}, 'audio_base64': encoded, 'audio_mime': 'audio/mpeg'}

    def acknowledge_voice(self, identifier):
        with self.operation_lock, self.condition:
            self._sync_advice()
            return {'accepted': self.advisor.ack(identifier, time.monotonic()) if self.voice_enabled else False}

    def update_targets(self, body):
        with self.operation_lock, self.condition:
            if body.car != self.current.get('car_path'):
                raise ValueError('차량이 바뀌었습니다. 현재 차량을 확인한 뒤 저장해 주세요.')
            kind = next((v.temp_kind for v in self.snapshot.wheels.values() if v.temp_kind), None) if self.snapshot else None
            if body.temp_low_c is not None and not kind:
                raise ValueError('이 차량의 타이어 온도를 확인한 뒤 저장해 주세요.')
            values = body.model_dump(exclude={'car'}, exclude_none=True)
            if body.temp_low_c is not None:
                values['temperature_kind'] = kind
            self._targets().save(body.car, values)
            self.advisor.reset()
            return self.status()


class TireOverlays:
    """Separate settings, windows and position maps for the two simulators."""
    def __init__(self, *, audio=None, run_link=lambda snapshot:'', driving_context=lambda snapshot:None, pit_window=lambda:None,
                 telemetry_dirs=(), lmu_telemetry_dirs=()):
        dirs = {'iracing': telemetry_dirs, 'lmu': lmu_telemetry_dirs}
        self.controllers = {game: TireOverlayController(game=game, audio=audio,run_link=run_link,
            driving_context=driving_context, pit_window=pit_window, telemetry_dirs=dirs[game])
            for game in ('iracing', 'lmu')}

    def log_extra(self, run):
        from session_log import Extra
        from tire_reader.log_export import tire_data
        controller = self.controllers.get(run.get('game'))
        if controller is None:
            return Extra('tire_data',info={'reason':'unknown_game'})
        # No controller/live lock held while waiting for the bounded writer.
        writer = controller.history
        extra = tire_data(controller._path().with_name('tires-history.sqlite3'),
                          prepare=writer.flush if writer else lambda:True)(run)
        extra.info['collection_current']={'scope':'current_at_export',
            'display_enabled':controller.enabled,'voice_enabled':controller.voice_enabled,
            'writer_error':bool(writer and writer.error),'writer_dropped_total':writer.dropped if writer else 0}
        return extra

    def start(self):
        for controller in self.controllers.values():
            controller.start()

    def close(self):
        self.cleanup_errors = getattr(self, 'cleanup_errors', [])
        _cleanup_all([(game, controller.close) for game, controller in self.controllers.items()], self.cleanup_errors)
        return {'closed': all(not getattr(c, 'shutdown_debt', []) for c in self.controllers.values()),
                'shutdown_debt': {game: list(c.shutdown_debt) for game,c in self.controllers.items() if getattr(c, 'shutdown_debt', [])}}


class TireSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: StrictBool | None = None
    voice_enabled: StrictBool | None = None
    fixed: StrictBool | None = None
    background_opacity: StrictInt | None = Field(None, ge=0, le=100)
    content_opacity: StrictInt | None = Field(None, ge=0, le=100)
    radius: StrictInt | None = Field(None, ge=0, le=32)
    lmu_open_setup: StrictBool | None = None
    lmu_record: StrictBool | None = None


class TireTargetSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    car: str = Field(min_length=1, max_length=180)
    pressure_low_bar: StrictFloat | None = Field(None, ge=.4, le=4)
    pressure_high_bar: StrictFloat | None = Field(None, ge=.4, le=4)
    temp_low_c: StrictFloat | None = Field(None, ge=-50, le=250)
    temp_high_c: StrictFloat | None = Field(None, ge=-50, le=250)
    pressure_min_cold_bar: StrictFloat | None = Field(None, ge=.4, le=4)  # the car's lowest allowed setup pressure

    @model_validator(mode='after')
    def ranges(self):
        for low, high in ((self.pressure_low_bar,self.pressure_high_bar),(self.temp_low_c,self.temp_high_c)):
            if (low is None) != (high is None) or low is not None and low >= high:
                raise ValueError('하한과 상한을 함께 입력하고 상한을 더 크게 지정해 주세요.')
        return self


def routes(controller):
    router = APIRouter(prefix='/api/tire-overlay', tags=['Additional tire overlay'])

    def selected(game):
        return controller.controllers[game] if isinstance(controller, TireOverlays) else controller

    @router.get('/voice/{identifier}/render')
    def render_voice(identifier: str, game: Literal['iracing', 'lmu'] = 'iracing'):
        return selected(game).render_voice(identifier)

    @router.post('/voice/{identifier}/ack')
    def acknowledge_voice(identifier: str, game: Literal['iracing', 'lmu'] = 'iracing'):
        return selected(game).acknowledge_voice(identifier)

    @router.get('')
    def status(game: Literal['iracing', 'lmu'] = 'iracing'):
        return selected(game).status()

    @router.put('/settings')
    def settings(body: TireSettings, game: Literal['iracing', 'lmu'] = 'iracing'):
        try:
            return selected(game).update(**body.model_dump(exclude_none=True))
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except (OSError, RuntimeError) as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @router.put('/targets')
    def targets(body: TireTargetSettings, game: Literal['iracing', 'lmu'] = 'iracing'):
        try:
            return selected(game).update_targets(body)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except OSError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @router.post('/digits/reset')
    def reset_digits(game: Literal['iracing', 'lmu'] = 'iracing'):
        try:
            return selected(game).reset_digit_learning()
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except (OSError, RuntimeError) as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @router.post('/reset-position')
    def reset_position(game: Literal['iracing', 'lmu'] = 'iracing'):
        try:
            return selected(game).reset_position()
        except (OSError, RuntimeError) as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    return router
