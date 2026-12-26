"""Own the native HUD, driving visibility and offline preview over private pipes."""
from __future__ import annotations

import base64
import importlib.util
import json
import logging
import math
import os
from operator import itemgetter
from pathlib import Path
import struct
import subprocess
import sys
import threading
from time import monotonic, time
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from overlay_preferences import PreferencesStore, default_path, settings_path, car_key
from overlay_visibility import VisibilityStore, driving, preparing
from overlay_cards import SessionCards
from overlay_studio import StudioStore, CoachingDashboard, normalize, session_id
from overlay_presentation import CoachingPresentation
from overlay_preview import OverlayPreview
from slip_hud_bridge import SlipHudBridge
from speech_feedback import RecognitionCaption
from live_pipeline_diagnostics import worker_task

ROOT = Path(__file__).resolve().parents[1]
# The SDK reader produces live samples at 30 Hz.  Keeping the HUD transport at
# that cadence prevents the graph from advancing in visible 100 ms steps.
OVERLAY_UPDATE_INTERVAL_S = 1 / 30
OVERLAY_COMMAND_TIMEOUT_S = 4.
COMPARISON_FIELDS = ('offset', 'brake', 'throttle', 'break', 'steering_deg')
_comparison_row = itemgetter(*COMPARISON_FIELDS)


def _column_traces(comparison):
    return isinstance(comparison, dict) and isinstance(comparison.get('reference'), dict)


def _pack_column(key, values):
    """Skip decimal conversion for long, dense traces on the private HUD pipe."""
    if len(values) < 48:
        return values
    first = values[0]
    if key == 'break':
        if first is True and all(v is False for v in values[1:]):
            return {'first': True}
        return values
    if key != 'offset':
        if first is None and values.count(None) == len(values):
            return {'same': None}
        # Do not conflate signed zeros, integers or booleans.
        if (type(first) is float and first != 0 and math.isfinite(first)
                and all(type(v) is float and v == first for v in values)):
            return {'same': first}
    if key not in ('offset', 'steering_deg'):
        return values
    # The current endpoint is an integer zero. Preserve its JSON type.
    last_zero = key == 'offset' and type(values[-1]) is int and values[-1] == 0
    numbers = values[:-1] if last_zero else values
    if not all(type(v) is float and math.isfinite(v) for v in numbers):
        return values
    raw = struct.pack(f'<{len(numbers)}d', *numbers)
    encoded = {'f64le': base64.b64encode(raw).decode('ascii')}
    if last_zero:
        encoded['last_zero'] = True
    return encoded


def display_patch(previous, current, *, packed=False):
    """Retain the overlapping raw trace; aligned offsets remain exact each frame."""
    patch = {key: value for key, value in current.items()
             if key not in ('points', 'comparison') and previous[key] != value}
    old, new = previous['points'], current['points']
    if old is not new:
        drop = next((idx for idx, row in enumerate(old) if new and row == new[0]), len(old))
        kept = len(old)-drop
        if kept <= len(new) and old[drop:] == new[:kept]:
            if drop or kept != len(new):
                patch['point_patch'] = [drop, new[kept:]]
        else:
            patch['points'] = new
    comparison = current['comparison']
    if previous['comparison'] != comparison:
        if comparison is None:
            patch['comparison'] = None
        elif _column_traces(comparison):
            patch['comparison_columns'] = ({
                name: {k: _pack_column(k, values) for k, values in trace.items()}
                for name, trace in comparison.items()
            } if packed else comparison)
        else:
            patch['comparison_rows'] = {
                # Tuples use the same JSON arrays without allocating a list
                # for every point of both traces on every HUD refresh.
                key: list(map(_comparison_row, rows))
                for key, rows in comparison.items()
            }
    return patch


class _OverlayClosing(RuntimeError):
    """The owner cancelled this frame while shutting down."""


class OverlayController:
    def __init__(self, path=None, reference=None):
        self.path = Path(path) if path is not None else None
        self.reference = reference
        self.cards = SessionCards(footer=True)
        self.process = None
        self.condition = threading.Condition(threading.RLock())
        self.operation_lock = threading.RLock()
        self.current = None
        self.sequence = 0
        self.replies = {}
        self._pending_request = None
        self._reader_closed = False
        self._comparison_columns = False
        self._packed_columns = False
        self._write_deadline = None
        self._monitor_writer = None
        self._write_guard = None
        self.error = None
        self.preview = False
        self.latest = {'connected': False}
        self.auto_show = None
        self.monitor_stop = threading.Event()
        self.monitor = None
        self.reader_thread = None
        self.shutdown_debt = []
        self.closing = False
        self.suspended = False
        self.log_directory = None
        self.settings_target = None
        self.selected_game = 'iracing'
        self.car_name = None
        self.studio = None
        self.dashboard = CoachingDashboard()
        self.presentation = CoachingPresentation()
        self.preview_session = 'practice'
        self.monitor_summary = None
        self.monitor_provider = None
        # In-process callback only. Runtime owns the live instance and its lock.
        self.slip_reference_observer = None
        self.display_baseline = None
        # LiveViews sample and safety observations use the live wall clock.
        # The native receiver applies its own monotonic receipt-time TTL.
        self.slip = SlipHudBridge(clock=time, practical=True)
        self.speech_captions = RecognitionCaption()

    def _target(self, identity):
        game = identity.get('game') or ('iracing' if car_key(identity) else self.selected_game)
        return ('lmu' if game == 'lmu' else 'iracing', car_key(identity))

    def _select_target(self, identity):
        target = self._target(identity)
        if target != self.settings_target:
            if self.preview:
                return
            if self.process is not None and self.process.poll() is None:
                self.stop()
            old_game = (self.settings_target or ('iracing', None))[0]
            self.settings_target = target
            self.cards.reset()
            self.slip.reset()
            self.studio = None
            self.dashboard.reset()
            self.presentation.reset()
            if target[0] != old_game:
                self.auto_show = None
        self.car_name = identity.get('car_name') or identity.get('car_path')

    def select_game(self, game):
        with self.operation_lock:
            self.selected_game = 'lmu' if game == 'lmu' else 'iracing'
            self._select_target(self.latest.get('identity') or {})

    def visibility_store(self):
        legacy = self.path or default_path()
        game = (self.settings_target or (self.selected_game, None))[0]
        return VisibilityStore(settings_path(legacy.parent, game).with_name('visibility.json'),
                               legacy.with_name('overlay-visibility.json'))

    def enabled(self):
        if self.auto_show is None:
            self.auto_show = self.visibility_store().load()
        return self.auto_show

    def store(self):
        legacy = self.path or default_path()
        game, key = self.settings_target or (self.selected_game, None)
        path = settings_path(legacy.parent, game, key)
        return PreferencesStore(path, [settings_path(legacy.parent, game), legacy])

    def slip_capabilities(self, latest=None):
        """Describe installed capabilities, not inferred drive success or permission.

        The production bridge has no validation issuer. More laps or saved
        preferences alone cannot install one. A private validation supplied by
        an integration is still subject to the existing pass and safety gates.
        This view neither evaluates history nor changes any validation state.
        """
        latest = self.latest if latest is None else latest
        game = (self.settings_target or (self.selected_game, None))[0]
        config = self.content().get('slip')
        preferences = config if isinstance(config, dict) else {}
        if getattr(self.slip, 'practical', False):
            supported = game in ('iracing', 'lmu')
            connected = latest.get('connected') is True
            state = 'observing' if connected else 'waiting_connection'
            reasons = [] if connected else ['LIVE_SOURCE_WAITING']
            corner_count = (len(latest['corner_zones']) if isinstance(latest.get('corner_zones'),list)
                            else latest.get('_corner_count'))
            if connected and corner_count == 0:
                state, reasons = 'waiting_corners', ['CORNER_DEFINITIONS_WAITING']
            if not supported:
                state, reasons = 'unsupported', ['SOURCE_UNSUPPORTED_FOR_COMPARISON_HUD']
            return dict(schema_version=2, game=game, capability='estimated_observation',
                comparison=dict(state=state, activation_path='normal_driving',
                    driving_alone_can_enable=supported, runtime_validation_present=False,
                    reason_codes=list(reasons)),
                **{kind:dict(selected=preferences.get(kind) is True,
                    state=state if preferences.get(kind) is True else 'off',
                    reason_codes=list(reasons) if preferences.get(kind) is True else ['DISPLAY_PREFERENCE_OFF'])
                    for kind in ('border','card')},
                observation=dict(first_pass=True, provisional_prior_passes=1, range_prior_passes=3),
                coaching=dict(state='observed_comparison', reason_codes=[]))
        validation = self.slip.validation
        present = self.slip.live_enabled
        scope_matches = (game == 'iracing' and validation.run_id == latest.get('run_id')) if present else None
        reasons = []
        if game != 'iracing':
            reasons.append('SOURCE_UNSUPPORTED_FOR_COMPARISON_HUD')
        if not present:
            reasons.extend(('LIVE_VALIDATION_REQUIRED', 'RUNTIME_VALIDATION_ACTIVATION_NOT_IMPLEMENTED'))
        elif not scope_matches:
            reasons.append('LIVE_VALIDATION_SCOPE_MISMATCH')
        state = 'blocked' if reasons else 'validation_present'
        if not reasons:
            reasons.append('PASS_AND_SAFETY_CHECKS_REQUIRED')
        comparison = dict(state=state, runtime_validation_present=present,
                          validation_scope_matches=scope_matches,
                          activation_path='in_process_validation' if present else 'not_implemented',
                          driving_alone_can_enable=False, reason_codes=reasons)
        modes = {}
        for kind in ('border', 'card'):
            selected = preferences.get(kind) is True
            modes[kind] = dict(selected=selected, state=state if selected else 'off',
                               reason_codes=list(reasons) if selected else ['DISPLAY_PREFERENCE_OFF', *reasons])
        return dict(schema_version=1, game=game,
                    preview=dict(available=True), comparison=comparison, **modes,
                    coaching=dict(state='not_observed', reason_codes=['COACHING_VALIDATION_NOT_OBSERVED']))

    def status(self, *, refresh=False):
        latest = self.latest
        if refresh and self.monitor_summary is not None and not self.suspended and '_history' not in latest:
            latest = self.monitor_summary(detail=True)
        with self.condition:
            running = self.process is not None and self.process.poll() is None
            store = self.store()
            # The child owns the current appearance. Avoid rereading the settings
            # file several times per live frame when its state is already known.
            saved = store.load() if not (running and self.current) else None
            return {"supported": os.name == "nt", "running": running,
                    "ready": running and self.current is not None,
                    **(self.current if running and self.current else {"settings": saved, "goal": "abs", "scene": "during"}),
                    "auto_show": self.enabled(), "preview": self.preview and running,
                    "settings_target": {"game": (self.settings_target or (self.selected_game, None))[0],
                                        "car_key": (self.settings_target or (self.selected_game, None))[1],
                                        "car_name": self.car_name},
                    "driving": not self.suspended and driving(self.latest), "suspended": self.suspended,
                    "visible": bool(running and self.current and self.current.get('visible')),
                    "reference": self.reference.status() if self.reference else None,
                    "practice": latest.get('practice'), "session": latest.get('session'),
                    "content_readiness": {
                        "connected": self.latest.get('connected') is True,
                        "corner_count": len(self.latest['corner_zones'])
                        if isinstance(self.latest.get('corner_zones'), list) else self.latest.get('_corner_count')},
                    "studio": self.content(), "preview_session": self.preview_session,
                    "diagnostics_version": 1,
                    "automatic_version": 1,
                    "slip_preview_version": 1,
                    "slip_live_enabled": self.slip.live_enabled,
                    "slip_delivery": self.slip.status(),
                    "slip_capabilities": self.slip_capabilities(latest),
                    "shutdown_debt": getattr(self, 'shutdown_debt', []),
                    "error": self.error or store.load_error}

    def studio_store(self):
        return StudioStore(self.store().path, (self.settings_target or (self.selected_game, None))[0])

    def content(self):
        if self.studio is None:
            self.studio = self.studio_store().load()
            self.preview_session = self.studio['manual_session']
        return self.studio

    def studio_status(self):
        return {**self.status(refresh=True), 'game_default': self.studio_store().load('game')}

    def save_studio(self, config, scope, target):
        with self.operation_lock:
            current = self.status()['settings_target']
            if target != {k: current[k] for k in ('game', 'car_key')}:
                raise RuntimeError('차량 또는 게임이 바뀌었습니다. 설정을 다시 불러오세요.')
            if scope == 'car' and not current['car_key']:
                raise RuntimeError('현재 차량을 확인한 뒤 차량 설정을 저장하세요.')
            self.studio_store().save(config, scope)
            self.studio = self.studio_store().load()
            self.preview_session = self.studio['manual_session']
            if self.process is not None and self.process.poll() is None:
                self.command('studio', {'config': self.content(), 'session': self.preview_session})
            return self.studio_status()

    def select_preview_session(self, session):
        with self.operation_lock:
            self.content()
            self.preview_session = session
            if self.preview and self.process is not None and self.process.poll() is None:
                self.command('studio', {'config': self.content(), 'session': session})
            return self.status()

    def _read(self, process):
        try:
            for line in process.stdout:
                try:
                    message = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(message, dict) or not isinstance(message.get('state'), dict):
                    continue
                request_id = message.get('id')
                error = message.get('error')
                if error is not None and not isinstance(error, str):
                    continue
                with self.condition:
                    if process is not self.process:
                        return
                    if request_id is not None:
                        # Commands are serialized. An expired or duplicate reply
                        # cannot complete the next one or roll back child state.
                        if (type(request_id) is not int or request_id != self._pending_request
                                or request_id in self.replies):
                            continue
                        self.replies[request_id] = error
                    self.current = message["state"]
                    if "click_through" in self.current:
                        self.error = error
                    self._comparison_columns = message.get('comparison_columns') is True
                    self._packed_columns = self._comparison_columns and message.get('packed_columns') is True
                    self.condition.notify_all()
        except (OSError, ValueError):
            # Closing the owned process can also close a reader at EOF.
            pass
        finally:
            with self.condition:
                if process is self.process:
                    self._reader_closed = True
                    self.condition.notify_all()

    def _start_write_guard(self, process):
        # A stopped child can fill the Windows pipe before the reply timer
        # starts. One sleeping guard per child avoids a timer per HUD frame.
        stop = self._write_stop = threading.Event()

        def watch():
            delay = OVERLAY_COMMAND_TIMEOUT_S
            while not stop.wait(delay):
                with self.condition:
                    if process is not self.process:
                        return
                    deadline = self._write_deadline
                    delay = OVERLAY_COMMAND_TIMEOUT_S if deadline is None else deadline-monotonic()
                    if delay > 0:
                        continue
                    self._reader_closed = True
                    self.condition.notify_all()
                try:
                    process.terminate()
                except OSError:
                    logging.getLogger('iRacingOverlay').exception('Could not stop blocked overlay pipe')
                return

        self._write_guard = threading.Thread(target=watch, name='overlay-write-guard', daemon=True)
        self._write_guard.start()

    def _check_open(self):
        if self.closing:
            raise _OverlayClosing('오버레이 종료를 아직 확인하지 못했습니다.')

    def _start_child(self):
        with self.operation_lock:
            self._check_open()
            if self.shutdown_debt:
                raise RuntimeError('오버레이 종료를 아직 확인하지 못했습니다.')
            if self.process is not None:
                if not self._reader_closed and self.process.poll() is None:
                    return
                self.stop()
                if self.shutdown_debt:
                    raise RuntimeError('오버레이 종료를 아직 확인하지 못했습니다.')
            if os.name != "nt":
                raise RuntimeError("오버레이는 Windows에서 사용할 수 있습니다.")
            if importlib.util.find_spec("PIL") is None:
                raise RuntimeError("오버레이 패키지가 없습니다. scripts/requirements_overlay.txt를 설치하세요.")
            with self.condition:
                self._check_open()
                self.display_baseline = None
                self.current, self.error, self.replies = None, None, {}
                self._pending_request, self._reader_closed = None, False
                self._comparison_columns = False
                self._packed_columns = False
                executable = Path(sys.executable).with_name("pythonw.exe")
                command = [str(executable if executable.exists() else sys.executable),
                           str(ROOT / "scripts/overlay_sample.py"), "--managed", "--paused", "--hidden",
                           "--settings", str(self.store().path)]
                log_dir = self.log_directory or ROOT / "logs"
                log_dir.mkdir(parents=True, exist_ok=True)
                with (log_dir/"overlay-web.stderr.log").open("w", encoding="utf-8") as error_log:
                    self.process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE,
                                                    stdout=subprocess.PIPE, stderr=error_log, text=True,
                                                    encoding="utf-8", bufsize=1,
                                                    creationflags=subprocess.CREATE_NO_WINDOW)
                process = self.process
            try:
                self._start_write_guard(process)
                self.reader_thread = threading.Thread(target=self._read, args=(process,), name="overlay-state", daemon=True)
                self.reader_thread.start()
                deadline = monotonic()+8
                with self.condition:
                    while (self.current is None and not self._reader_closed
                           and process.poll() is None and monotonic() < deadline):
                        self._check_open()
                        self.condition.wait(timeout=min(0.1, max(0, deadline-monotonic())))
                    if self.current is None:
                        raise RuntimeError("오버레이 미리보기를 열지 못했습니다. logs/overlay-web.stderr.log를 확인하세요.")
            except BaseException:
                self.stop()
                raise

    def start(self):
        with self.operation_lock:
            if self.suspended:
                self.speech_captions.clear()
                raise RuntimeError('현재 선택한 게임에서 오버레이를 여세요.')
            self._select_target(self.latest.get('identity') or {})
            self._start_child()
            self.slip.reset()
            self.command('studio', {'config': self.content(), 'session': self.preview_session})
            self.command('display', {'mode': 'preview', 'visible': True})
            self.display_baseline = None
            self.preview = True
            return self.status()

    def end_preview(self):
        with self.operation_lock:
            self.preview = False
            if not (self.enabled() and driving(self.latest)):
                return self.stop()
            return self.sync(self.latest, full_view=self.monitor_provider)

    def set_visibility(self, enabled):
        with self.operation_lock:
            # This preference must never save uncommitted appearance edits.
            self.visibility_store().save(enabled)
            self.auto_show = enabled
            return self.sync(self.latest, full_view=self.monitor_provider)

    def delete_car_settings(self):
        with self.operation_lock:
            if not self.settings_target or not self.settings_target[1]:
                raise RuntimeError('차량을 확인한 뒤 차량 설정을 지울 수 있습니다.')
            self.stop()
            self.store().path.unlink(missing_ok=True)
            return self.status()

    def sync(self, view, *, full_view=None, report=True):
        with self.operation_lock:
            self._check_open()
            if self.suspended:
                self.speech_captions.clear()
                self.latest = {'connected': False, 'snapshot': None, 'points': []}
                self.cards.reset()
                self.slip.reset()
                return self.status() if report else None
            self.latest = view
            running = self.process is not None and self.process.poll() is None
            if self.preview and not running:
                self.preview = False
            self._select_target(view.get('identity') or {})
            if full_view and self.enabled() and driving(view) and not self.preview:
                self.latest = view = full_view()
                self._select_target(view.get('identity') or {})
            config = self.content()
            view = {**view, 'reference_source': config['source'], 'graph_options': config['graph']}
            running = self.process is not None and self.process.poll() is None
            show = self.enabled() and driving(view)
            if self.reference:
                self.reference.observe(view, self.enabled() and preparing(view) and not self.preview)
            if self.preview:
                self.cards.reset()
                self.slip.reset()
                self.speech_captions.clear()
                return self.status() if report else None
            if show:
                if self.reference:
                    if not report and self._comparison_columns and self.display_baseline is not None:
                        view = self.reference.enrich(view, columns=True)
                    else:
                        view = self.reference.enrich(view)
                view = self._slip_reference_view(view)
                card = self.cards.select(view)
                dashboard = self.dashboard.build(view)
                selected_session = dashboard['session'] if config['auto'] else config['manual_session']
                if selected_session == 'formation' and (view.get('snapshot') or {}).get('session_state') not in (1, 2, 3):
                    selected_session = dashboard['session'] if dashboard['session'] != 'formation' else 'race'
                dashboard['presentation'] = self.presentation.build(view, dashboard, config, selected_session)
                self._start_child()
                packet = {'mode': 'live', 'visible': True,
                                        'game': (view.get('identity') or {}).get('game') or 'iracing',
                                        'run_id': view.get('run_id'), 'snapshot': view.get('snapshot'),
                                        'studio': config, 'studio_session': selected_session,
                                        'dashboard': dashboard,
                                        'points': view.get('points', []),
                                        'practice': view.get('practice'), 'session': view.get('session'),
                                        'reference_status': view.get('reference_status'),
                                        'feedback': view.get('feedback'),
                                        'gear_comparison': view.get('gear_comparison'),
                                        'card': card,
                                        'speech_caption': self.speech_captions.view(view),
                                        'race_result': view.get('race_result'),
                                        'control_recommendation': view.get('control_recommendation'),
                                        'slip': self.slip.sync(dict(view, studio_session=selected_session), config.get('slip')),
                                        'comparison': view.get('comparison')}
                scope = (view.get('run_id'), self.settings_target, config, selected_session,
                         (view.get('snapshot') or {}).get('on_pit_road'),
                         view.get('_aligned_reference'), view.get('comparison') is not None)
                baseline, self.display_baseline = self.display_baseline, None
                if not report and baseline is not None and baseline[0] == scope:
                    patch = display_patch(baseline[1], packet, packed=self._packed_columns)
                    self.command('display_patch', patch, report=False)
                else:
                    # A run, child or studio change can require a full display
                    # after enrichment. Full displays always use ordinary rows.
                    full = packet
                    if _column_traces(packet['comparison']):
                        full = dict(packet, comparison={
                            name: [dict(zip(COMPARISON_FIELDS, row)) for row in
                                   zip(*(trace[k] for k in COMPARISON_FIELDS), strict=True)]
                            for name, trace in packet['comparison'].items()})
                    self.command('display', full, report=False)
                if not report:
                    self.display_baseline = scope, packet
            else:
                self.display_baseline = None
                self.speech_captions.clear()
                self.cards.reset()
                self.dashboard.reset()
                self.presentation.reset()
                self.slip.sync({'connected': False}, {})
                # A living child can lose its reply pipe. Retire the owned
                # process instead of retrying a hide it can never acknowledge.
                if running and self._reader_closed:
                    self.stop()
                elif running and self.current and self.current.get('visible'):
                    self.command('display', {'mode': 'live', 'visible': False}, report=False)
            return self.status(refresh=bool(full_view)) if report else None

    def _slip_reference_view(self, view):
        """Refresh safety after reference enrichment; a failure only vetoes slip.

        enrich has already released reference.condition. The callback may take
        live.lock, but never acquires the reference or controller locks itself.
        No HTTP/settings value installs this callback or enables validation.
        """
        observer = self.slip_reference_observer
        if observer is None:
            return view
        try:
            safety = observer(view)
            if not isinstance(safety, dict):
                raise ValueError('Invalid reference safety observation')
        except Exception:
            safety = dict(observed_at=None, source_fresh=False, reference_covered=False,
                          reference_age_s=None, no_question=False, no_radio=False, no_urgent=False,
                          unknown_reasons=['REFERENCE_OBSERVER_FAILED'], reason_codes=['REFERENCE_OBSERVER_FAILED'])
        return {**view, '_slip_safety': safety}

    def offer_slip_pass(self, row, history, **context):
        """Internal producer entry only; no HTTP/replay/config activation path."""
        with self.operation_lock:
            return self.slip.offer_pass(row, history, **context)

    def set_suspended(self, enabled):
        """Pause this controller and close only its owned HUD, preserving preferences."""
        with self.operation_lock:
            self.suspended = bool(enabled)
            if self.suspended:
                self.latest = {'connected': False, 'snapshot': None, 'points': []}
                self.cards.reset()
                return self.stop()
            return self.status()

    def start_monitor(self, provider, summary=None, updated=None):
        if getattr(self, 'closing', False) or getattr(self, 'shutdown_debt', []):
            raise RuntimeError('오버레이 종료를 아직 확인하지 못했습니다.')
        if self.monitor and self.monitor.is_alive():
            return
        self.monitor_stop.clear()
        self.monitor_summary = summary
        self.monitor_provider = provider if summary else None

        def watch():
            worker_task.name = 'overlay'
            while not self.monitor_stop.is_set():
                started = monotonic()
                if updated is not None:
                    updated.clear()
                try:
                    # Predict only the cost of the next read from the previous
                    # frame. sync still checks the fresh view, target, visibility
                    # and preview under its lock before any display command.
                    if (summary and self.auto_show is True and not self.preview
                            and not self.suspended and driving(self.latest)):
                        try:
                            view = provider()
                        except Exception:
                            # A chart failure must not strand the previous HUD
                            # on screen after the driver leaves the car.
                            fallback = summary()
                            if not driving(fallback):
                                self.sync(fallback, report=False)
                            raise
                        self.sync(view, report=False)
                    elif summary:
                        self.sync(summary(), full_view=provider, report=False)
                    else:
                        self.sync(provider())
                except _OverlayClosing:
                    return
                except Exception:
                    logging.getLogger('iRacingOverlay').exception('Overlay update failed')
                    self.monitor_stop.wait(1)
                if self.monitor_stop.is_set():
                    return
                if updated is not None:
                    # A Windows 30 Hz source can wake a scheduler tick late.
                    # Keep checking expiry even if no further frame arrives.
                    updated.wait(1.5 * OVERLAY_UPDATE_INTERVAL_S)
                else:
                    self.monitor_stop.wait(max(0., OVERLAY_UPDATE_INTERVAL_S-(monotonic()-started)))

        self.monitor = threading.Thread(target=watch, name='overlay-visibility', daemon=True)
        self.monitor.start()

    def _join_monitor(self):
        self.monitor.join(timeout=1.0)
        if not self.monitor.is_alive():
            return
        # A full stdin pipe cannot be woken by the reply condition. Only
        # interrupt our own monitor's write after its normal shutdown grace.
        with self.condition:
            process = self._monitor_writer
            if process is None or process is not self.process:
                return
        if process.poll() is None:
            process.terminate()
        self.monitor.join(timeout=1.0)

    def close(self):
        primary = sys.exception()
        errors, debt = [], []
        self.closing = True
        self.monitor_stop.set()
        # A monitor waiting for startup or an acknowledgement holds the
        # operation lock needed by stop(). Cancel its wait before joining.
        if getattr(self, 'condition', None) is not None:
            with self.condition:
                self.condition.notify_all()
        callbacks = []
        if self.monitor and getattr(self.monitor, 'ident', None) is not None:
            callbacks.append(('monitor', self._join_monitor))
        if self.reference:
            callbacks.append(('reference', self.reference.close))
        callbacks.append(('child', self.stop))
        for name, callback in callbacks:
            try:
                result = callback()
                if isinstance(result, dict) and result.get('shutdown_debt'):
                    debt.append(name)
            except BaseException as error:
                errors.append(error)
                debt.append(name)
        if self.monitor and self.monitor.is_alive(): debt.append('monitor')
        reference_worker = getattr(self.reference, 'worker', None) if self.reference is not None else None
        if reference_worker is not None and reference_worker.is_alive(): debt.append('reference_worker')
        self.shutdown_debt = list(dict.fromkeys(debt + getattr(self, 'shutdown_debt', [])))
        if errors:
            if primary is not None:
                for error in errors: primary.add_note(f'Overlay cleanup: {error!r}')
            else:
                raise BaseExceptionGroup('Overlay cleanup failed', errors)
        return {'closed': not self.shutdown_debt, 'shutdown_debt': self.shutdown_debt}

    def _write_command(self, process, request_id, action, values):
        # Do not hold the reply lock while a large graph fills the stdin pipe.
        # The operation lock already serializes writers and stop().
        try:
            payload = json.dumps({"id": request_id, "action": action, "values": values},
                                 separators=(',', ':'))+"\n"
            deadline = monotonic()+OVERLAY_COMMAND_TIMEOUT_S
            with self.condition:
                self._check_open()
                self._write_deadline = deadline
                if threading.current_thread() is self.monitor:
                    self._monitor_writer = process
            process.stdin.write(payload)
            process.stdin.flush()
            return deadline
        except (OSError, ValueError) as error:
            self._check_open()
            raise RuntimeError("오버레이 연결이 종료되었습니다. 미리보기를 다시 켜세요.") from error
        finally:
            with self.condition:
                self._write_deadline = None
                self._monitor_writer = None

    def command(self, action, values, *, report=True):
        with self.operation_lock:
            self._check_open()
            if action == 'demo' and not self.preview:
                raise RuntimeError('샘플 장면은 미리보기에서만 사용할 수 있습니다.')
            with self.condition:
                process = self.process
                if process is None or self._reader_closed or process.poll() is not None:
                    raise RuntimeError("먼저 오버레이 미리보기를 켜세요.")
                self.sequence += 1
                self._pending_request = request_id = self.sequence
            try:
                deadline = self._write_command(process, request_id, action, values)
                with self.condition:
                    while (request_id not in self.replies and not self._reader_closed
                           and process.poll() is None and monotonic() < deadline):
                        self._check_open()
                        self.condition.wait(timeout=min(0.1, max(0, deadline-monotonic())))
                    if request_id not in self.replies:
                        self._check_open()
                        raise RuntimeError("오버레이가 응답하지 않았습니다. 미리보기를 다시 켜세요.")
                    error = self.replies[request_id]
            finally:
                with self.condition:
                    self._pending_request = None
                    self.replies.clear()
            if error:
                raise RuntimeError(error)
            return self.status() if report else None

    def stop(self):
        with self.operation_lock:
            primary = sys.exception()
            errors, debt = [], []
            def attempt(name, callback):
                try: return callback()
                except BaseException as error:
                    errors.append(error); debt.append(name)
            attempt('slip', self.slip.reset)
            guard = getattr(self, '_write_guard', None)
            if guard is not None:
                self._write_stop.set()
                if guard.ident is not None:
                    attempt('write_guard', lambda: guard.join(timeout=1))
                if guard.is_alive():
                    debt.append('write_guard')
                else:
                    self._write_guard = None
            process = self.process
            if process is not None:
                running = True
                try: running = process.poll() is None
                except BaseException as error: errors.append(error); debt.append('process_status')
                if running:
                    if process.stdin is not None: attempt('stdin', process.stdin.close)
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        attempt('terminate', process.terminate)
                        attempt('wait', lambda: process.wait(timeout=1))
                    except BaseException as error:
                        errors.append(error)
                    try:
                        if process.poll() is None:
                            attempt('kill', process.kill)
                            attempt('wait_after_kill', lambda: process.wait(timeout=1))
                    except BaseException as error:
                        errors.append(error); debt.append('process_status')
                for name in ('stdout','stdin'):
                    pipe = getattr(process, name, None)
                    if pipe is not None and not pipe.closed: attempt(name, pipe.close)
                try:
                    if process.poll() is None: debt.append('process')
                except BaseException as error: errors.append(error); debt.append('process_status')
            reader = getattr(self, 'reader_thread', None)
            if reader is not None:
                if reader.ident is not None: attempt('reader', lambda: reader.join(timeout=1))
                if reader.is_alive(): debt.append('reader')
            with self.condition:
                if not debt: self.process = None
                self.current = None
                self._comparison_columns = False
                self._packed_columns = False
                self.preview = False
                self.display_baseline = None
            self.shutdown_debt = debt
            if errors:
                if primary is not None:
                    for error in errors: primary.add_note(f'Overlay child cleanup: {error!r}')
                else:
                    raise BaseExceptionGroup('Overlay child cleanup failed', errors)
            return self.status()


class AppearanceBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    width: int | None = Field(None, ge=75, le=200)
    height: int | None = Field(None, ge=75, le=200)
    x: int | None = Field(None, ge=-100000, le=100000)
    y: int | None = Field(None, ge=-100000, le=100000)
    content_opacity: int | None = Field(None, ge=0, le=100)
    background_opacity: int | None = Field(None, ge=0, le=100)


class FixedBody(BaseModel):
    fixed: bool


class VisibilityBody(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    enabled: bool


class DemoBody(BaseModel):
    goal: Literal["abs", "throttle", "release", "coast", "brake", "relift", "steering"] | None = None
    scene: Literal["before", "during", "result", "missing"] | None = None
    celebrate: bool = False


class StudioBody(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    config: dict
    scope: Literal['car', 'game']
    target: dict


class SessionBody(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    session: Literal['practice', 'qualify', 'race', 'formation']


class PreviewAppearance(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    width: int = Field(100, ge=75, le=200)
    height: int = Field(100, ge=75, le=200)
    content_opacity: int = Field(100, ge=0, le=100)
    background_opacity: int = Field(85, ge=0, le=100)


class SlipPreviewBody(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    kind: Literal['border', 'card'] = 'card'
    comparison: Literal['above', 'within', 'below'] = 'above'
    state: Literal['visible', 'busy', 'expired', 'missing', 'question', 'disconnected'] = 'visible'


class StudioPreviewBody(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    config: dict
    session: Literal['practice', 'qualify', 'race', 'formation']
    scene: Literal['start','before','after','lap','traffic','missing'] = 'start'
    availability: Literal['none','personal','g61'] = 'personal'
    appearance: PreviewAppearance = Field(default_factory=PreviewAppearance)
    pixel_ratio: float = Field(1., ge=.5, le=3)
    slip_preview: SlipPreviewBody | None = None


def routes(controller, prefix="/api/overlay"):
    router = APIRouter(prefix=prefix)
    preview = OverlayPreview()

    def call(game, operation, *args):
        try:
            with controller.operation_lock:
                controller.select_game(game)
                return operation(*args)
        except (OSError, RuntimeError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @router.get("")
    def status(game: Literal['iracing', 'lmu'] = 'iracing'):
        return call(game, lambda: controller.status(refresh=True))

    @router.get('/studio')
    def studio_status(game: Literal['iracing', 'lmu'] = 'iracing'):
        return call(game, controller.studio_status)

    @router.post('/studio/render')
    def studio_render(body: StudioPreviewBody, game: Literal['iracing','lmu'] = 'iracing'):
        normalized = normalize(body.config, game)
        if 'slip' not in body.config:
            normalized.pop('slip')
        if body.config != normalized:
            raise HTTPException(status_code=422,detail='미리보기 설정의 항목과 범위를 확인하세요.')
        if 'slip' in body.config and (not isinstance(body.config['slip'], dict)
                or any(type(v) is not bool for v in body.config['slip'].values())):
            raise HTTPException(status_code=422, detail='슬립 표시 설정은 켜짐 또는 꺼짐이어야 합니다.')
        try:
            return preview.render({**body.model_dump(),'game':game})
        except RuntimeError as error:
            raise HTTPException(status_code=503,detail=str(error)) from error

    @router.put('/studio')
    def studio_save(body: StudioBody, game: Literal['iracing', 'lmu'] = 'iracing'):
        normalized = normalize(body.config, game)
        if 'selected' not in body.config:
            normalized.pop('selected')  # Older screens can still save their four-item layout.
        if 'slip' not in body.config:
            normalized.pop('slip')
        if body.config != normalized:
            raise HTTPException(status_code=422, detail='표시 설정의 항목과 범위를 확인하세요.')
        if 'slip' in body.config and (not isinstance(body.config['slip'], dict)
                or any(type(v) is not bool for v in body.config['slip'].values())):
            raise HTTPException(status_code=422, detail='슬립 표시 설정은 켜짐 또는 꺼짐이어야 합니다.')
        return call(game, controller.save_studio, body.config, body.scope, body.target)

    @router.put('/studio/session')
    def studio_session(body: SessionBody, game: Literal['iracing', 'lmu'] = 'iracing'):
        return call(game, controller.select_preview_session, body.session)

    @router.post("/preview")
    def start(game: Literal['iracing', 'lmu'] = 'iracing'):
        return call(game, controller.start)

    @router.delete("/preview")
    def stop(game: Literal['iracing', 'lmu'] = 'iracing'):
        return call(game, controller.end_preview)

    @router.put('/visibility')
    def visibility(body: VisibilityBody, game: Literal['iracing', 'lmu'] = 'iracing'):
        return call(game, controller.set_visibility, body.enabled)

    @router.put("/settings")
    def appearance(body: AppearanceBody, game: Literal['iracing', 'lmu'] = 'iracing'):
        return call(game, controller.command, "settings", body.model_dump(exclude_none=True))

    @router.delete('/settings/car')
    def delete_car(game: Literal['iracing', 'lmu'] = 'iracing'):
        return call(game, controller.delete_car_settings)

    @router.post("/fixed")
    def fixed(body: FixedBody, game: Literal['iracing', 'lmu'] = 'iracing'):
        return call(game, controller.command, "fixed", {"fixed": body.fixed})

    @router.post("/demo")
    def demo(body: DemoBody, game: Literal['iracing', 'lmu'] = 'iracing'):
        return call(game, controller.command, "demo", body.model_dump(exclude_none=True))

    return router
