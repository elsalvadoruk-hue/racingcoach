"""Private-pipe native tire window, with capture/OCR off the Tk and API threads."""
import json
from queue import Empty, Queue
from .pressure_ocr import WHEELS
import sys
import threading
import time
import math


class AdvisoryLease:
    """Child-local lease; no native window is needed to validate this boundary."""
    def __init__(self):
        self.payload = None
        self.received_at = None
        self.last_owner = self.last_t = None
        self.lifecycle = -1

    def accept(self, payload, now):
        if payload is None:
            self.payload = None
            return
        if (not isinstance(payload, dict) or payload.get('version') != 1
                or not isinstance(payload.get('owner'), list) or len(payload['owner']) != 6
                or type(payload.get('lifecycle')) is not int or payload['lifecycle'] < self.lifecycle
                or type(payload.get('lease_s')) not in (int, float) or not 0 < payload['lease_s'] <= 2.5
                or type(payload.get('source_t')) not in (int, float) or not math.isfinite(payload['source_t'])
                or not isinstance(payload.get('values'), dict)):
            return
        self.payload = dict(payload)
        self.lifecycle, self.received_at = payload['lifecycle'], now

    def current(self, snapshot, now):
        s = snapshot or {}
        owner = [s.get(k) for k in ('game', 'car', 'track', 'session_key', 'epoch', 'native_session_ref')]
        at, observed = s.get('t'), s.get('observed_at')
        valid = (type(at) in (int, float) and math.isfinite(at)
                 and type(observed) in (int, float) and math.isfinite(observed)
                 and 0 <= now-observed < 2.5 and (s.get('active') is True or s.get('in_garage') is True))
        if (not valid or self.last_owner is not None and owner != self.last_owner
                or self.last_t is not None and at is not None and at < self.last_t):
            self.payload = None
        self.last_owner, self.last_t = owner, at
        p = self.payload
        if (not p or p['owner'] != owner or not valid or not 0 <= now-self.received_at < p['lease_s']
                or not 0 <= at-p['source_t'] < 2.5 or s.get('in_garage') is not True):
            self.payload = None
            return None
        return {w:p['values'][w][:6] if isinstance(p['values'].get(w), str) else '—' for w in WHEELS}


def run(position_path, *, fixed=False, background_opacity=85, content_opacity=100, radius=12,
        game='iracing', display_enabled=True, sampler_factory=None, input_stream=None, output_stream=None):
    from scripts.overlay_native import NativeWindows
    # Protect creation, deferred Tk mapping and all later callbacks on this GUI
    # thread. The synchronous show guard alone ends before queued map events.
    with NativeWindows().block_activation():
        return _run(position_path, fixed=fixed, background_opacity=background_opacity,
            content_opacity=content_opacity, radius=radius, game=game,
            display_enabled=display_enabled, sampler_factory=sampler_factory,
            input_stream=input_stream, output_stream=output_stream)


def _run(position_path, *, fixed=False, background_opacity=85, content_opacity=100, radius=12,
        game='iracing', display_enabled=True, sampler_factory=None, input_stream=None, output_stream=None):
    import ctypes
    # mss and native dragging both use physical pixels on mixed-DPI monitors.
    ctypes.WinDLL('user32', use_last_error=True).SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    import tkinter as tk
    from .pressure_display import PressureDisplay
    from .pressure_overlay import PressureOverlay

    input_stream, output_stream = input_stream or sys.stdin, output_stream or sys.stdout
    messages, samples, stop = Queue(maxsize=32), Queue(maxsize=1), threading.Event()
    digit_resets = Queue(maxsize=8)  # cars whose local digit learning starts over
    output_lock = threading.Lock()

    def emit(payload):
        with output_lock:
            try:
                output_stream.write(json.dumps(payload, ensure_ascii=True, allow_nan=False) + '\n')
                output_stream.flush()
            except (OSError, ValueError):
                stop.set()

    def read_commands():
        try:
            for line in input_stream:
                if len(line) > 4096:
                    break
                try:
                    message = json.loads(line)
                    if isinstance(message, dict):
                        messages.put(message, timeout=1)
                except (ValueError, TypeError):
                    continue
        finally:
            stop.set()  # Parent exit must also close the native window.

    def measure():
        sampler = None
        try:
            sampler = sampler_factory()
            ocr = getattr(sampler, 'ocr', None)
            # Language tags only, so the app can suggest English Windows OCR.
            emit({'type': 'ready', **({'ocr_language': getattr(ocr, 'language', None),
                  'ocr_languages': list(getattr(ocr, 'languages', None) or [])[:16]} if ocr is not None else {})})
            while not stop.is_set():
                started = time.monotonic()
                while hasattr(sampler, 'reset_digits'):
                    try:
                        sampler.reset_digits(digit_resets.get_nowait())
                    except Empty:
                        break
                row = sampler.sample()
                if stop.is_set():
                    break
                try:
                    samples.get_nowait()
                except Empty:
                    pass
                samples.put_nowait(row)
                # No overlapping measurements or catch-up burst after slow OCR.
                stop.wait(max(0, 1.0 - (time.monotonic() - started)))
        except Exception as error:
            code = 'dependencies_missing' if isinstance(error, ImportError) else 'ocr_unavailable'
            emit({'type': 'fatal', 'code': code})
            stop.set()
        finally:
            if sampler is not None:
                sampler.close()

    if sampler_factory is None:
        try:
            # Load numerical DLLs on the child main thread before Tk starts.
            # On Windows their first import from a worker can stall in the loader.
            if game == 'lmu':
                from .lmu_source import LmuTireReader
                sampler_factory = LmuTireReader
            else:
                import cv2
                from pathlib import Path
                cv2.setNumThreads(1)
                from .digit_model import DigitReader
                from .screen_reader import ScreenTireReader
                # Learned digit shapes stay next to this game's tire settings on this PC.
                digit_folder = Path(position_path).with_name('tires-digits')
                sampler_factory = lambda: ScreenTireReader(digits=DigitReader(digit_folder), weather=True)
        except Exception as error:
            emit({'type': 'fatal', 'code': 'dependencies_missing' if isinstance(error, ImportError) else 'ocr_unavailable'})
            return
    root = overlay = worker = None
    worker_started = closed = False

    def close_gui():
        nonlocal closed
        if closed:
            return
        try:
            if overlay is not None:
                overlay.close()
        finally:
            if root is not None:
                # Tk reports callback exceptions without leaving mainloop.
                # Always destroy/quit here, even when a child's close failed.
                try:
                    root.destroy()
                finally:
                    root.quit()
            closed = True

    try:
        root = tk.Tk()
        root.withdraw()
        visible, epoch, last_capture = False, None, None
        advice = None
        advisory_lease = AdvisoryLease()
        performance, last_snapshot = None, None
        display = PressureDisplay()

        def user_close():
            nonlocal display_enabled, visible
            display_enabled = visible = False
            overlay.hide()
            emit({'type': 'user_disabled'})

        overlay = PressureOverlay(root, position_path, on_stop=user_close,
            background_opacity=background_opacity,content_opacity=content_opacity,radius=radius)
        overlay.set_locked(fixed)
        worker = threading.Thread(target=measure, name='tire-measure', daemon=True)
        worker.start()
        worker_started = True
        threading.Thread(target=read_commands, name='tire-commands', daemon=True).start()

        def tick():
            nonlocal visible, epoch, last_capture, display_enabled, advice, performance, last_snapshot
            if stop.is_set():
                close_gui()
                return
            while True:
                try:
                    command = messages.get_nowait()
                except Empty:
                    break
                action = command.get('action')
                if action == 'display' and type(command.get('enabled')) is bool:
                    display_enabled = command['enabled']
                    if not display_enabled:
                        overlay.hide()
                        visible = False
                elif action == 'fixed' and type(command.get('fixed')) is bool:
                    overlay.set_locked(command['fixed'])
                elif action == 'reset_position':
                    overlay.reset_position(last_capture)
                elif action == 'appearance':
                    patch={key: command[key] for key, maximum in
                           (('background_opacity',100),('content_opacity',100),('radius',32))
                           if type(command.get(key)) is int and 0 <= command[key] <= maximum}
                    if not patch or any(key in command and key not in patch for key in
                                        ('background_opacity','content_opacity','radius')):
                        emit({'type': 'reply', 'id': command.get('id'), 'ok': False})
                        continue
                    overlay.set_appearance(**patch)
                elif action == 'advice':
                    advisory_lease.accept(command.get('advisory'), time.monotonic())
                elif action == 'performance' and isinstance(command.get('view'),dict):
                    performance=command['view']
                elif action == 'reset_digits' and isinstance(command.get('car'), str):
                    try:
                        digit_resets.put_nowait(command['car'][:180])
                    except Exception:
                        emit({'type': 'reply', 'id': command.get('id'), 'ok': False})
                        continue
                elif action == 'shutdown':
                    stop.set()
                else:
                    emit({'type': 'reply', 'id': command.get('id'), 'ok': False})
                    continue
                emit({'type': 'reply', 'id': command.get('id'), 'ok': True})
            try:
                row = samples.get_nowait()
            except Empty:
                row = None
            if row is not None:
                last_snapshot=row.get('tire_snapshot')
                advice = advisory_lease.current(last_snapshot, time.monotonic())
                current_epoch = (row.get('cockpit_epoch'), row.get('car_path'))
                if current_epoch != epoch:
                    if visible:
                        overlay.hide()
                        visible=False
                    display.reset()
                    epoch = current_epoch
                    overlay.set_car(row.get('car_path'))
                display.update(row)
                # Stay hidden until real numbers arrive. Once acquired, temporary OCR
                # misses hold values and never flash the window on/off in this stint.
                ready = display_enabled and row.get('overlay_ready') is True and display.updates > 0
                # In the garage the same window shows the advised cold pressures instead.
                garage = display_enabled and advice is not None and (row.get('tire_snapshot') or {}).get('in_garage') is True
                if ready:
                    last_capture = row.get('capture') or last_capture
                    overlay.render(display)
                    if not visible:
                        overlay.show(last_capture)
                elif garage:
                    overlay.render_advice(advice)
                    if not visible:
                        overlay.show(last_capture)
                elif visible:
                    overlay.hide()
                visible = ready or garage
                emit({'type': 'state', 'visible': visible, 'status': row.get('status'),
                      'warmup_remaining_s': row.get('warmup_remaining_s'),
                      'car_name': row.get('car_name'), 'car_path': row.get('car_path'),
                      'measurement': row.get('measurement'), 'pressure': display.formatted(),
                      'temperature': display.formatted_temperatures(),
                      'display_status': display.status, 'temperature_kind': display.temperature_kind,
                      'digit_reader': row.get('digit_reader'),
                      'tire_snapshot': row.get('tire_snapshot')})
            advice = advisory_lease.current(last_snapshot, time.monotonic())
            if row is None and visible and (last_snapshot or {}).get('in_garage') is True and advice is None:
                overlay.hide()
                visible = False
            if visible and not (advice is not None and (last_snapshot or {}).get('in_garage') is True):
                from .performance import display_learning
                overlay.render_learning(display_learning(performance,last_snapshot,time.monotonic()))
            root.after(40, tick)

        root.after(40, tick)
        root.mainloop()
    finally:
        stop.set()
        try:
            if worker_started:
                worker.join(timeout=2)
        finally:
            close_gui()


def main():
    import argparse
    parser = argparse.ArgumentParser(description='RacingCoach additional tire overlay')
    parser.add_argument('--position', required=True)
    parser.add_argument('--fixed', action='store_true')
    parser.add_argument('--game', choices=('iracing', 'lmu'), default='iracing')
    parser.add_argument('--hidden', action='store_true')
    parser.add_argument('--background-opacity', type=int, default=85)
    parser.add_argument('--content-opacity', type=int, default=100)
    parser.add_argument('--radius', type=int, default=12)
    args = parser.parse_args()
    run(args.position, fixed=args.fixed, background_opacity=args.background_opacity,
        content_opacity=args.content_opacity,radius=args.radius,game=args.game,display_enabled=not args.hidden)
