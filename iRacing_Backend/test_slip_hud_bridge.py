"""Isolated transport validation; fixtures do not establish actual live readiness."""
from copy import deepcopy
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from unittest.mock import patch
import sys
import queue
import subprocess
import textwrap

from overlay_control import OverlayController
from overlay_studio import normalize
from slip_feedback import FLAGS
from slip_hud_bridge import LiveSlipValidation, SlipHudBridge
from scripts.overlay_commands import merge_display_patch
from scripts.overlay_slip_live import NativeSlipLive
from test_slip_events import passes


def evidence(rows):
    row = rows[-1]
    return LiveSlipValidation('run-test', **{k: row[k] for k in
        ('source', 'session', 'method', 'geometry', 'calibration')},
        source_report='fixture-only-source', origin_report='fixture-only-origin',
        geometry_report='fixture-only-geometry', safety_window_report='fixture-only-window')


def live_view(now=15., **safety_changes):
    safety = dict.fromkeys((*FLAGS, 'no_radio', 'no_urgent'), True)
    safety.update(observed_at=now, outside_corner=True, reference_age_s=.1,
                  quiet_s=5., since_corner_s=5., next_input_s=8.)
    safety.update(safety_changes)
    return dict(connected=True, run_id='run-test', _observed_at=now, _slip_safety=safety,
                snapshot=dict(on_track=True, on_pit_road=False, is_replay=False,
                              lap_number=9, session_time=now, session_state=4,
                              session_flags=0, speed_mps=30.), points=[])


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.rows = passes(source='IRACING_LIVE')
        self.now = 15.
        self.bridge = SlipHudBridge(evidence(self.rows), clock=lambda: self.now)
        self.preferences = dict(card=True, border=True)

    def offer(self, rows=None, kind='card'):
        rows = rows or self.rows
        return self.bridge.offer_pass(rows[-1], rows[:-1], run_id='run-test',
            epoch=self.bridge.epoch, exit_at=15. if kind == 'border' else 10., kind=kind)

    def test_default_and_json_flags_cannot_authorize_live(self):
        for validation in (None, True, {'live_enabled': True, **vars(evidence(self.rows))}):
            bridge = SlipHudBridge(validation, clock=lambda: self.now)
            self.assertFalse(bridge.live_enabled)
            self.assertIsNone(bridge.sync(live_view(), self.preferences)['active'])
            self.assertFalse(bridge.offer_pass(self.rows[-1], self.rows[:-1],
                run_id='run-test', epoch=bridge.epoch, exit_at=10.))

    def test_actual_source_records_only_with_run_geometry_session_match(self):
        self.bridge.sync(live_view(), self.preferences)
        for source in ('SYNTHETIC', 'IRACING_IBT', 'LMU_PYTHON', 'LMU_DUCKDB'):
            self.assertFalse(self.offer(passes(source=source)))
        for field in ('session', 'geometry', 'calibration'):
            rows = deepcopy(self.rows)
            rows[-1][field] = 'a'*64
            self.assertFalse(self.offer(rows))
        self.assertTrue(self.offer())
        value = self.bridge.sync(live_view(), self.preferences)
        self.assertEqual(value['active']['presentation']['source'], 'IRACING_LIVE')
        self.assertTrue(value['active']['presentation']['replay_only'])
        self.assertEqual(value['active']['remaining_s'], 3.)

    def test_unknown_radio_question_urgent_and_safety_cancel_consumed_event(self):
        for field in ('no_question', 'no_radio', 'no_urgent', 'solo', 'no_warning', 'quiet_inputs'):
            with self.subTest(field=field):
                self.setUp()
                self.bridge.sync(live_view(), self.preferences)
                self.assertTrue(self.offer())
                self.assertIsNotNone(self.bridge.sync(live_view(), self.preferences)['active'])
                self.assertIsNone(self.bridge.sync(live_view(**{field: None}), self.preferences)['active'])
                self.bridge.sync(live_view(), self.preferences)
                self.assertFalse(self.offer())
                self.assertIsNone(self.bridge.sync(live_view(), self.preferences)['active'])

    def test_offer_rechecks_actual_observation_age(self):
        self.bridge.sync(live_view(), self.preferences)
        self.now = 16.
        self.assertFalse(self.offer())
        self.assertIsNone(self.bridge.sync(live_view(16.), self.preferences)['active'])

    def test_rewind_blocks_run_and_preferences_cancel(self):
        self.bridge.sync(live_view(), self.preferences)
        self.assertTrue(self.offer())
        self.assertIsNotNone(self.bridge.sync(live_view(), self.preferences)['active'])
        self.assertIsNone(self.bridge.sync(live_view(), dict(card=False, border=True))['active'])
        self.bridge.reset()
        self.bridge.sync(live_view(), self.preferences)
        self.assertTrue(self.offer())
        older = live_view(); older['snapshot']['session_time'] = 1.
        self.assertIsNone(self.bridge.sync(older, self.preferences)['active'])
        self.bridge.reset()
        self.bridge.sync(live_view(), self.preferences)
        self.assertFalse(self.offer())

    def test_controller_full_and_patch_transport_and_cancellation(self):
        with tempfile.TemporaryDirectory() as folder:
            controller = OverlayController(Path(folder)/'overlay.json')
            controller.slip = self.bridge
            controller.auto_show = True
            controller._start_child = Mock()
            controller.command = Mock()
            controller._select_target({})
            controller.studio = normalize({}, 'iracing')
            controller.studio['slip'] = self.preferences
            controller.sync(live_view(), report=False)
            action, full = controller.command.call_args.args
            self.assertEqual(action, 'display')
            self.assertIsNone(full['slip']['active'])
            self.assertTrue(controller.offer_slip_pass(self.rows[-1], self.rows[:-1],
                run_id='run-test', epoch=self.bridge.epoch, exit_at=10., kind='card'))
            controller.sync(live_view(), report=False)
            action, patch = controller.command.call_args.args
            self.assertEqual(action, 'display_patch')
            merged = merge_display_patch(full, patch)
            self.assertIsNotNone(merged['slip']['active'])
            controller.sync(live_view(no_radio=False), report=False)
            cancelled = merge_display_patch(merged, controller.command.call_args.args[1])
            self.assertIsNone(cancelled['slip']['active'])


def packet(kind='card', sequence=1, epoch=1):
    rows = passes(source='IRACING_LIVE')
    from slip_events import build_feedback
    envelope = build_feedback(rows[-1], rows[:-1], epoch=epoch, exit_at=10., kind=kind)
    return dict(mode='live', visible=True, run_id='run-test', snapshot=live_view()['snapshot'],
        studio=dict(slip=dict(card=True, border=True)), studio_session='practice',
        slip=dict(schema_version=1, run_id='run-test', epoch=epoch, sequence=sequence,
                  live_enabled=True, active=dict(presentation=envelope['presentation'],
                                               remaining_s=3. if kind == 'card' else 1.5)))


class NativeLifecycleTests(unittest.TestCase):
    def setUp(self):
        class Hud:
            celebration_started = None
        self.hud = Hud()
        self.hud.draw = Mock()
        self.native = NativeSlipLive(self.hud)

    def test_ttl_never_extended_and_expiry_without_new_telemetry(self):
        value = packet()
        self.native.receive(value, 100.)
        self.assertTrue(self.native.card_active)
        for now in (100.5, 101., 101.5, 102., 102.5):
            value['slip']['sequence'] += 1
            self.native.receive(value, now)
            self.assertEqual(self.native.deadline, 103.)
        self.native.tick(103.)
        self.native.commit()
        self.assertIsNone(self.native.active)
        value['slip']['sequence'] += 1
        self.native.receive(value, 103.1)
        self.assertIsNone(self.native.active)
        self.hud.draw.assert_called_once()

    def test_repeated_packet_is_not_heartbeat(self):
        value = packet()
        self.native.receive(value, 100.)
        self.native.receive(value, 100.9)
        self.native.tick(101.)
        self.assertIsNone(self.native.active)

    def test_border_full_patch_and_disable_no_reappearance(self):
        value = packet('border')
        self.native.receive(value, 100.)
        self.assertFalse(self.native.card_active)
        self.assertIsNotNone(self.native.active)
        value['studio']['slip']['border'] = False
        self.native.receive(value, 100.1)
        self.assertIsNone(self.native.active)
        value['studio']['slip']['border'] = True
        value['slip']['sequence'] += 1
        self.native.receive(value, 100.2)
        self.assertIsNone(self.native.active)

    def test_synthetic_replay_unknown_source_and_malformed_ttl_rejected(self):
        for source in ('SYNTHETIC', 'IRACING_IBT', 'LMU_PYTHON'):
            value = packet()
            value['slip']['active']['presentation']['source'] = source
            self.native.receive(value, 100.)
            self.assertIsNone(self.native.active)

    def test_malformed_wire_containers_close_without_ui_exception(self):
        for field in ('snapshot', 'practice', 'studio'):
            for malformed in ([1], 'wrong', 9):
                self.setUp()
                value = packet(); value[field] = malformed
                self.native.receive(value, 100.)
                self.assertIsNone(self.native.active)
        for ttl in (None, True, float('nan'), 10**500, 3.01):
            self.setUp()
            value = packet(); value['slip']['active']['remaining_s'] = ttl
            self.native.receive(value, 100.)
            self.assertIsNone(self.native.active)

    def test_run_epoch_lap_and_clock_regressions_never_resurrect(self):
        for change in ('run', 'lap', 'clock'):
            self.setUp()
            value = packet(); self.native.receive(value, 100.)
            bad = deepcopy(value); bad['slip']['sequence'] += 1
            if change == 'run':
                bad['run_id'] = bad['slip']['run_id'] = 'other'
            if change == 'lap':
                bad['snapshot']['lap_number'] = 8
            self.native.receive(bad, 99. if change == 'clock' else 100.1)
            self.assertIsNone(self.native.active)
            value['slip']['sequence'] += 2
            self.native.receive(value, 100.2)
            self.assertIsNone(self.native.active)
            self.native.receive(packet(epoch=2), 100.3)
            self.assertIsNotNone(self.native.active)


@unittest.skipUnless(sys.platform == 'win32', 'Windows native text metrics')
class NativeCanvasIntegrationTests(unittest.TestCase):
    def test_destroyed_hud_is_released_before_unrelated_worker_gc(self):
        # A Tcl wrong-thread destructor aborts the interpreter, so isolate this
        # regression in a subprocess instead of crashing the entire suite.
        script = textwrap.dedent('''
            import gc, threading, tkinter as tk, weakref
            from scripts.overlay_slip_live import NativeSlipLive
            class Hud:
                pass
            gc.disable()
            for index in range(3):
                hud = Hud()
                hud.root = tk.Tk()
                hud.root.withdraw()
                hud.slip_renderer = NativeSlipLive(hud)
                ref = weakref.ref(hud)
                hud.root.destroy()
                del hud
                retained = ref() is not None
                worker = threading.Thread(target=gc.collect)
                worker.start()
                worker.join(timeout=10)
                assert not worker.is_alive()
                assert not retained, 'Renderer retained destroyed Tk owner until worker GC'
                assert ref() is None
            print('main-thread-release-and-worker-gc-ok')
        ''')
        root = Path(__file__).resolve().parents[1]
        environment = dict(os.environ)
        environment['PYTHONPATH'] = os.pathsep.join((
            str(root), str(root / 'iRacing_Backend'), str(root / 'scripts'),
            environment.get('PYTHONPATH', '')))
        result = subprocess.run([sys.executable, '-X', 'utf8', '-B', '-c', script],
                                cwd=root, env=environment, capture_output=True,
                                text=True, encoding='utf-8', timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('main-thread-release-and-worker-gc-ok', result.stdout)

    def test_actual_display_patch_tick_restores_graph_and_continuous_border(self):
        from scripts.overlay_preview import PreviewHud, sample_packet, canvas_svg
        from scripts.overlay_sample import OverlaySample

        class HiddenHud(OverlaySample):
            def __init__(self, initial):
                PreviewHud.__init__(self, initial, dict(width=100, height=100, content_opacity=100), 1.)
                self.slip_renderer = NativeSlipLive(self)
                self.hud_visible = True
                self.live_received = None
                self.live_structure = None
                self.live_celebrations = set()
                self.celebration_started = self.celebration_item = None
                self.closed = False
                self.commands = queue.Queue()
                self.publish_state = Mock()

            def dispatch(self, action, values):
                self.commands.put(dict(action=action, values=values))
                self.poll_commands()
                self.root.after_cancel(self.control_timer)

        config = normalize({}, 'iracing')
        config['slip'] = dict(card=True, border=True)
        config['modes']['practice'] = 'inputs'
        for kind in ('card', 'border'):
            with self.subTest(kind=kind):
                value = sample_packet(config, 'practice', 'after', 'personal', 'iracing')
                value.update(packet(kind))
                value['studio'] = config
                initial = deepcopy(value); initial['slip']['active'] = None
                hud = HiddenHud(initial)
                try:
                    with patch('scripts.overlay_sample.monotonic', return_value=100.):
                        hud.dispatch('display', initial)
                    before = canvas_svg(hud, hud.canvas)[0], canvas_svg(hud, hud.background_canvas)[0]
                    footer = [hud.canvas.itemcget(item, 'text') for item in hud.canvas.find_all()
                              if hud.canvas.type(item) == 'text' and hud.canvas.bbox(item)[1] >= hud.y(129)]
                    self.assertIsNotNone(hud.native.frame)
                    value['slip']['sequence'] += 1
                    with patch('scripts.overlay_sample.monotonic', return_value=100.1):
                        hud.dispatch('display_patch', dict(slip=value['slip']))
                    front, texts = canvas_svg(hud, hud.canvas)
                    if kind == 'card':
                        self.assertIsNone(hud.native.frame)
                        self.assertTrue(any('현재 통과' in text for text in texts))
                        for text in footer:
                            self.assertIn(text, texts)
                    else:
                        self.assertIsNotNone(hud.native.frame)
                        self.assertEqual(front.count('<polyline'), 1)
                        lines = [item for item in hud.canvas.find_withtag('slip') if hud.canvas.type(item) == 'line']
                        coords = hud.canvas.coords(lines[0])
                        self.assertEqual(coords[:2], coords[-2:])
                    # No new telemetry: the regular Tk timer closes stale slip
                    # before the existing live HUD watchdog hides the window.
                    with patch('scripts.overlay_sample.monotonic', return_value=101.1):
                        hud.live_received = 101. # keep the ordinary graph visible for this isolated expiry assertion
                        hud.tick()
                    self.assertIsNone(hud.slip_renderer.active)
                    self.assertIsNotNone(hud.native.frame)
                    after = canvas_svg(hud, hud.canvas)[0], canvas_svg(hud, hud.background_canvas)[0]
                    self.assertEqual(after, before)
                    hud.root.after_cancel(hud.animation_timer)
                    value['slip']['sequence'] += 1
                    with patch('scripts.overlay_sample.monotonic', return_value=101.2):
                        hud.display(value)
                    self.assertIsNone(hud.slip_renderer.active)
                finally:
                    hud.fonts.clear()
                    hud.root.destroy()
