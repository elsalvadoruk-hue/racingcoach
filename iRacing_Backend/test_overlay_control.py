"""Overlay preferences and route validation with temporary files and no real processes."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from overlay_control import OverlayController, routes
from overlay_preferences import DEFAULTS, PreferencesStore, fit_position
from overlay_visibility import VisibilityStore, driving


class OverlayPipeTests(unittest.TestCase):
    def setUp(self):
        self.controller = OverlayController()
        self.controller.status = Mock(return_value={'ready':True})
        self.child = self.controller.process = Mock()
        self.child.poll.return_value = None

    def read(self, *messages):
        self.child.stdout = [msg if isinstance(msg,str) else json.dumps(msg) for msg in messages]
        self.controller._read(self.child)

    def test_reader_ignores_malformed_state_and_unsolicited_reply_ids(self):
        self.read('broken', [], {}, {'state': []}, {'state': {}, 'id': []},
                  {'state': {'visible':True}}, {'id':1, 'state':{'visible':False}})
        self.assertEqual(self.controller.current, {'visible':True})
        self.assertFalse(self.controller.replies)

    def test_expired_replies_cannot_drive_state_or_accumulate(self):
        self.read({'state': {'visible':True}},
                  *({'id':n, 'state':{'visible':False}} for n in range(2500)))
        self.assertFalse(self.controller.replies)
        self.assertTrue(self.controller.current['visible'])

    def test_only_first_matching_integer_reply_can_finish_command(self):
        def respond(payload):
            request_id = json.loads(payload)['id']
            self.read({'id':True, 'state':{}, 'error':'boolean'},
                      {'id':request_id+1, 'state':{}, 'error':'future'},
                      {'id':request_id, 'state':{'accepted':True}},
                      {'id':request_id, 'state':{}, 'error':'duplicate'})
        self.child.stdin.write.side_effect = respond
        self.assertEqual(self.controller.command('display', {}), {'ready':True})
        self.assertEqual(self.controller.current, {'accepted':True})
        self.assertFalse(self.controller.replies)

    def test_response_reader_can_drain_pipe_before_parent_write_finishes(self):
        completed = threading.Event()
        readers = []
        def respond(payload):
            def send():
                self.read({'id': json.loads(payload)['id'], 'state': {'visible':True}})
                completed.set()
            thread = threading.Thread(target=send)
            readers.append(thread)
            thread.start()
            self.assertTrue(completed.wait(.5), 'reader blocked behind command write')
        self.child.stdin.write.side_effect = respond
        try:
            self.controller.command('display', {'visible':True})
        finally:
            for thread in readers:
                thread.join(1)
        self.assertTrue(self.controller.current['visible'])

    def test_reader_from_replaced_process_cannot_change_new_state(self):
        old = self.child
        self.controller.process = Mock()
        self.controller.current = {'visible':True}
        old.stdout = [json.dumps({'state': {'visible':False}})]
        self.controller._read(old)
        self.assertEqual(self.controller.current, {'visible':True})

    def test_only_an_explicit_child_capability_enables_column_patches(self):
        self.read({'state':{}, 'comparison_columns':1})
        self.assertFalse(self.controller._comparison_columns)
        self.read({'state':{}, 'id':100, 'comparison_columns':True})
        self.assertFalse(self.controller._comparison_columns)
        self.read({'state':{'visible':True}, 'comparison_columns':True})
        self.assertTrue(self.controller._comparison_columns)
        self.assertFalse(self.controller._packed_columns)
        self.read({'state':{}, 'packed_columns':True})
        self.assertFalse(self.controller._packed_columns)
        self.read({'state':{}, 'comparison_columns':True, 'packed_columns':1})
        self.assertFalse(self.controller._packed_columns)
        self.read({'state':{}, 'comparison_columns':True, 'packed_columns':True})
        self.assertTrue(self.controller._packed_columns)
        self.assertNotIn('comparison_columns', self.controller.current)
        self.child.poll.return_value = 0
        self.child.stdout = None
        self.controller.stop()
        self.assertFalse(self.controller._comparison_columns)
        self.assertFalse(self.controller._packed_columns)

    def test_native_child_advertises_columns_outside_the_visible_state(self):
        from scripts.overlay_commands import OverlayCommands
        child = OverlayCommands()
        child.appearance = Mock(return_value={})
        child.goal_key = Mock()
        child.goal_key.get.return_value = 'abs'
        child.scene = Mock()
        child.scene.get.return_value = 'during'
        child.display_mode = 'live'
        child.hud_visible = False
        child.last_published = None
        with patch('builtins.print') as emit:
            child.publish_state(1)
        message = json.loads(emit.call_args.args[0])
        self.assertIs(message['comparison_columns'], True)
        self.assertIs(message['packed_columns'], True)
        self.assertNotIn('packed_columns', message['state'])
        self.assertNotIn('comparison_columns', message['state'])
        self.assertEqual(message['id'], 1)

    def test_eof_write_errors_and_timeouts_release_request_slot(self):
        from time import monotonic
        for mode in ('eof', 'broken', 'timeout', 'encoding'):
            controller = OverlayController()
            controller.process = child = Mock()
            child.poll.return_value = None
            if mode == 'eof':
                child.stdout = []
                child.stdin.write.side_effect = lambda _: controller._read(child)
            elif mode == 'broken':
                child.stdin.write.side_effect = BrokenPipeError()
            data = {'invalid':object()} if mode == 'encoding' else {}
            with self.subTest(mode=mode), patch('overlay_control.OVERLAY_COMMAND_TIMEOUT_S', .05):
                before = monotonic()
                with self.assertRaises(TypeError if mode == 'encoding' else RuntimeError):
                    controller.command('display', data)
                self.assertLess(monotonic()-before, 1)
                self.assertIsNone(controller._pending_request)
                self.assertFalse(controller.replies)

    def test_blocked_input_is_cut_off_only_for_owned_process_and_guard_stops(self):
        child = self.child
        release = threading.Event()
        child.terminate.side_effect = release.set
        child.stdin.write.side_effect = lambda _: release.wait(1)
        child.stdout.closed = child.stdin.closed = False
        child.poll.side_effect = lambda: 1 if release.is_set() else None
        controller = self.controller
        with patch('overlay_control.OVERLAY_COMMAND_TIMEOUT_S', .06):
            controller._start_write_guard(child)
            guard = controller._write_guard
            try:
                with self.assertRaises(RuntimeError):
                    controller.command('display', {})
                child.terminate.assert_called_once()
            finally:
                controller.stop()
        self.assertFalse(guard.is_alive())
        self.assertFalse(controller.shutdown_debt)

    def test_inactive_hud_retires_child_after_stdout_eof_without_retrying_hide(self):
        controller = self.controller
        controller.settings_target = ('iracing', None)
        controller.current = {'visible': True}
        controller.auto_show = True
        controller._reader_closed = True
        self.child.poll.side_effect = lambda: 0 if self.child.wait.called else None
        for _ in range(3):
            controller.sync({'connected': False, 'snapshot': None}, report=False)
        self.child.stdin.write.assert_not_called()
        self.child.wait.assert_called_once()
        self.assertIsNone(controller.process)
        self.assertIsNone(controller.current)

    def test_close_cancels_only_stalled_monitor_write_after_join_grace(self):
        controller = self.controller
        controller.settings_target = ('iracing', None)
        controller.current = {'visible': True}
        controller.auto_show = True
        entered, exited = threading.Event(), threading.Event()

        def blocked(_):
            entered.set()
            if not exited.wait(2):
                raise OSError('test write limit')
            raise BrokenPipeError('owned child exited')

        self.child.stdin.write.side_effect = blocked
        self.child.terminate.side_effect = exited.set
        self.child.wait.side_effect = lambda **kw: exited.set()
        self.child.poll.side_effect = lambda: 0 if exited.is_set() else None
        with self.assertNoLogs('iRacingOverlay', level='ERROR'):
            controller.start_monitor(active, active)
            try:
                self.assertTrue(entered.wait(2))
            finally:
                self.assertTrue(controller.close()['closed'])
        self.child.terminate.assert_called_once()
        self.assertFalse(controller.monitor.is_alive())
        self.assertIsNone(controller._pending_request)
        self.assertIsNone(controller.process)

    def test_existing_child_monitor_avoids_unused_status_and_still_checks_replies(self):
        controller = self.controller
        controller.settings_target = ('iracing', None)
        controller.current = {'visible':True}
        controller.auto_show = True
        def respond(payload):
            command = json.loads(payload)
            controller.replies[command['id']] = 'stale' if command['id'] == 3 else None
        self.child.stdin.write.side_effect = respond
        for step in range(2):
            controller.sync(active(speed_mps=step), report=False)
        with self.assertRaisesRegex(RuntimeError, 'stale'):
            controller.sync(active(speed_mps=5), report=False)
        self.assertIsNone(controller.display_baseline)
        controller.status.assert_not_called()
        self.assertEqual(controller.sync(active()), {'ready':True})
        controller.status.assert_called_once()
        self.assertEqual(self.child.stdin.write.call_count, 4)

    def test_close_interrupts_monitor_waiting_for_child_reply(self):
        controller = self.controller
        controller.settings_target = ('iracing', None)
        controller.auto_show = True
        controller.current = {'visible':True}
        written, exited = threading.Event(), threading.Event()
        self.child.stdin.write.side_effect = lambda _: written.set()
        self.child.wait.side_effect = lambda **kwargs: exited.set()
        self.child.poll.side_effect = lambda: 0 if exited.is_set() else None
        with self.assertNoLogs('iRacingOverlay', level='ERROR'), \
                patch('overlay_control.OVERLAY_COMMAND_TIMEOUT_S', 1.5):
            controller.start_monitor(active, active)
            try:
                self.assertTrue(written.wait(2))
            finally:
                self.assertTrue(controller.close()['closed'])
        self.assertFalse(controller.monitor.is_alive())
        self.assertIsNone(controller._pending_request)
        self.assertFalse(controller.replies)
        self.assertTrue(exited.is_set())
        self.child.stdin.write.assert_called_once()

    def test_write_guard_start_failure_releases_owned_process(self):
        with tempfile.TemporaryDirectory() as folder:
            controller = self.controller
            controller.path = Path(folder)/'settings.json'
            controller.log_directory = Path(folder)
            controller.process = None
            self.child.poll.side_effect = lambda: 0 if self.child.wait.called else None
            self.child.stdout.closed = self.child.stdin.closed = False
            with patch('overlay_control.subprocess.Popen', return_value=self.child), \
                 patch.object(controller, '_start_write_guard', side_effect=RuntimeError('guard')):
                with self.assertRaisesRegex(RuntimeError, 'guard'):
                    controller._start_child()
            self.child.wait.assert_called_once()
            self.assertIsNone(controller.process)
            self.assertFalse(controller.shutdown_debt)

    def test_close_wakes_monitor_even_before_initial_child_response(self):
        with tempfile.TemporaryDirectory() as folder:
            controller = self.controller
            controller.path = Path(folder)/'fake.json'
            controller.log_directory = Path(folder)
            controller.process = None
            controller.auto_show = True
            reading, exited = threading.Event(), threading.Event()

            def listen(process):
                reading.set()
                exited.wait(3)

            self.child.poll.side_effect = lambda: 0 if exited.is_set() else None
            self.child.wait.side_effect = lambda **kwargs: exited.set()
            controller._read = listen
            with self.assertNoLogs('iRacingOverlay', level='ERROR'), \
                    patch('overlay_control.subprocess.Popen', return_value=self.child) as spawn:
                controller.start_monitor(active, active)
                try:
                    self.assertTrue(reading.wait(2))
                finally:
                    self.assertTrue(controller.close()['closed'])
                spawn.assert_called_once()
            self.assertTrue(exited.is_set())
            self.assertIsNone(controller.process)
            self.assertIsNone(controller._write_guard)
            self.assertFalse(controller.reader_thread.is_alive())
            self.assertFalse(controller.monitor.is_alive())


class OverlayImportTests(unittest.TestCase):
    def test_package_and_direct_hud_imports_do_not_depend_on_other_tests(self):
        root = Path(__file__).resolve().parents[1]
        for folder, prefix in ((root, 'scripts.'), (root / 'scripts', '')):
            with self.subTest(package=prefix):
                # Fresh interpreter, no PYTHONPATH additions and no Tk window.
                code = (f'import {prefix}overlay_sample as live\n'
                        f'import {prefix}overlay_preview as preview\n'
                        f'import {prefix}overlay_slip as slip\n'
                        f'import {prefix}overlay_slip_replay as replay\n'
                        'assert replay.draw_slip is slip.draw_slip\n'
                        'assert live.OverlayRendering is preview.OverlayRendering\n'
                        'assert live.COLORS is preview.COLORS is slip.THEME')
                result = subprocess.run([sys.executable, '-E', '-B', '-X', 'utf8', '-c', code],
                                        cwd=folder, capture_output=True, encoding='utf-8', timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)


class PreferenceTests(unittest.TestCase):
    def test_packed_columns_preserve_offsets_gaps_missing_angles_and_float_bits(self):
        from overlay_control import display_patch
        from scripts.overlay_commands import merge_display_patch
        n = 201
        previous = dict(points=[], comparison=None)
        for length in (0, 1, 47, 48, 49, n):
            with self.subTest(length=length):
                reference = {'offset':[i/3-10. for i in range(length)], 'break':[i==0 for i in range(length)],
                             'brake':[.42]*length, 'throttle':[None]*length, 'steering_deg':[None]*length}
                current = {'offset':[(i-length+1)/30 if i<length-1 else 0 for i in range(length)],
                           'break':[i%21==0 for i in range(length)],
                           'brake':[0. if i%2 else -0. for i in range(length)],
                           'throttle':[None if i%7 else .4 for i in range(length)],
                           'steering_deg':[-0. if not i else i/7 for i in range(length)]}
                frame = dict(points=[],comparison=dict(current=current,reference=reference))
                snapshot = json.dumps(frame)
                plain = display_patch(previous,frame)
                packed = display_patch(previous,frame,packed=True)
                if length==n:
                    self.assertLess(len(json.dumps(packed)),len(json.dumps(plain))*.7)
                    self.assertIsInstance(plain['comparison_columns']['reference']['offset'],list)
                restored = [merge_display_patch(previous,json.loads(json.dumps(msg))) for msg in (plain,packed)]
                self.assertEqual(json.dumps(restored[0]),json.dumps(restored[1]))
                self.assertEqual(json.dumps(frame),snapshot)

    def test_bad_packed_channel_never_replaces_a_valid_display(self):
        import base64, struct
        from scripts.overlay_commands import merge_display_patch
        one = lambda f: base64.b64encode(struct.pack('<d',f)).decode('ascii')
        previous = {'comparison':None, 'points':[{'brake':.5}]}
        trace = {'offset':[0.], 'break':[True], 'brake':[.2], 'throttle':[.9], 'steering_deg':[None]}
        for key,channel in [('offset',{'f64le':'?'}),('offset',{'f64le':'AA=='}),
                            ('offset',{'f64le':one(float('nan'))}),('offset',{'f64le':1}),
                            ('offset',{'same':.7}), ('offset',{'f64le':one(.2),'last_zero':True}),
                            ('offset',{'f64le':one(.2),'extra':True}),('break',{'same':True}),
                            ('throttle',{'same':'1'}),('steering_deg',{'f64le':one(float('inf'))}),
                            ('steering_deg',{'f64le':one(.2),'last_zero':True})]:
            data = {'reference':trace, 'current':dict(trace,**{key:channel})}
            with self.subTest(key=key,channel=channel), self.assertRaises(ValueError):
                merge_display_patch(previous,{'comparison_columns':data,'point_patch':[1,[]]})
        self.assertEqual(previous,{'comparison':None,'points':[{'brake':.5}]})

    def test_packed_markers_require_nonempty_columns_and_matching_types(self):
        import base64, struct
        from scripts.overlay_commands import COMPARISON_FIELDS, merge_display_patch
        one = base64.b64encode(struct.pack('<d', -.25)).decode('ascii')
        empty = {key: [] for key in COMPARISON_FIELDS}
        row = dict(offset=[0], brake=[.2], throttle=[None], steering_deg=[-.0], **{'break':[True]})
        previous = {'comparison': {'reference':[], 'current':[]}, 'points':[{'brake':.5}]}
        snapshot = json.dumps(previous)
        for trace, key, bad in (
            (empty, 'offset', {'f64le':''}), (empty, 'break', {'first':True}),
            (empty, 'brake', {'same':None}), (empty, 'steering_deg', {'f64le':''}),
            (row, 'offset', {'f64le':'', 'last_zero':True}),
            (row, 'offset', {'f64le':one, 'last_zero':False}),
            (row, 'steering_deg', {'f64le':one, 'last_zero':False}),
            (row, 'brake', {'same':False}), (row, 'brake', {'same':0.}),
            (row, 'break', {'first':1}), (row, 'offset', [None]), (row, 'break', [1]),
            (row, 'brake', [True]), (row, 'throttle', ['0']), (row, 'steering_deg', [float('nan')]),
        ):
            data = {'reference': trace, 'current': dict(trace, **{key:bad})}
            with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                merge_display_patch(previous, {'comparison_columns':data, 'point_patch':[1,[]]})
        self.assertEqual(json.dumps(previous), snapshot)

    def test_malformed_column_patch_cannot_partially_replace_display(self):
        from scripts.overlay_commands import COMPARISON_FIELDS, merge_display_patch
        previous = {'comparison':None, 'points':[{'brake':.5}]}
        track = {k:[None] for k in COMPARISON_FIELDS}
        for bad in (None, [], {}, {'current':{}}, {'reference':track, 'current':[]},
                    {'reference':track, 'current':dict(track,offset='0')},
                    {'reference':track, 'current':dict(track,offset=[])},
                    {'reference':track, 'current':dict(track,other=[])}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                merge_display_patch(previous, {'comparison_columns':bad, 'point_patch':[1,[]]})
        with self.assertRaises(ValueError):
            merge_display_patch(previous, {'comparison':None, 'comparison_columns':{'reference':track, 'current':track}})
        self.assertEqual(previous, {'comparison':None, 'points':[{'brake':.5}]})

    def test_comparison_patch_keeps_wire_order_and_no_per_point_lists(self):
        from overlay_control import display_patch
        previous = dict(points=[], comparison=None)
        row = dict(throttle=.6, brake=.4, offset=-.25, steering_deg=None, **{'break':True})
        current = dict(points=[], comparison=dict(reference=[row], current=[]))
        patch_data = display_patch(previous,current)
        self.assertIsInstance(patch_data['comparison_rows']['reference'][0],tuple)
        self.assertEqual(json.loads(json.dumps(patch_data)),
                         {'comparison_rows': {'reference':[[-.25,.4,.6,True,None]], 'current':[]}})
        self.assertEqual(display_patch(current,current),{})
        self.assertEqual(display_patch(current,previous),{'comparison':None})

    def test_saved_appearance_is_restored_and_unknown_fields_are_omitted(self):
        with tempfile.TemporaryDirectory() as folder:
            store = PreferencesStore(Path(folder)/"overlay.json")
            self.assertEqual(store.load(), DEFAULTS)
            values = {**DEFAULTS, "width": 121, "height": 122, "x": -700, "y": 55,
                      "fixed": True, "content_opacity": 70, "background_opacity": 0, "unrelated": "omit"}
            store.save(values)
            self.assertEqual(store.load(), {key: values[key] for key in DEFAULTS})
            self.assertNotIn("unrelated", json.loads(store.path.read_text()))

    def test_invalid_file_and_types_use_safe_defaults_and_bounded_values(self):
        with tempfile.TemporaryDirectory() as folder:
            store = PreferencesStore(Path(folder)/"overlay.json")
            store.path.write_text("broken")
            self.assertEqual(store.load(), DEFAULTS)
            self.assertIsNotNone(store.load_error)
            store.path.write_text(json.dumps({"version": 1, "width": True, "height": 800,
                                              "fixed": "false", "content_opacity": -50}))
            loaded = store.load()
            self.assertEqual((loaded["width"], loaded["height"], loaded["content_opacity"], loaded["fixed"]),
                             (100, 200, 0, False))

    def test_failed_atomic_save_preserves_the_previous_file(self):
        with tempfile.TemporaryDirectory() as folder:
            store = PreferencesStore(Path(folder)/"overlay.json")
            store.save({**DEFAULTS, "width": 121})
            with patch("overlay_preferences.os.replace", side_effect=PermissionError("busy")):
                with self.assertRaises(PermissionError):
                    store.save({**DEFAULTS, "width": 199})
            self.assertEqual(store.load()["width"], 121)
            self.assertEqual(list(Path(folder).glob("*.tmp")), [])

    def test_missing_monitor_recovers_the_entire_hud_and_preserves_negative_monitor_positions(self):
        areas = [(-1920, 0, 0, 1080), (0, 0, 1920, 1040)]
        self.assertEqual(fit_position(-1500, 50, 600, 230, areas), (-1500, 50))
        self.assertEqual(fit_position(6000, -500, 600, 230, areas), (1320, 0))
        self.assertEqual(fit_position(1800, 1000, 600, 230, areas), (1320, 810))


class OverlayRouteTests(unittest.TestCase):
    def setUp(self):
        self.controller = Mock()
        self.controller.operation_lock = threading.RLock()
        self.controller.command.return_value = {"running": True}
        app = FastAPI()
        app.include_router(routes(self.controller))
        self.client = TestClient(app)

    def test_settings_reject_invalid_ranges_booleans_and_unrecognized_fields(self):
        for body in ({"width": 201}, {"height": 74}, {"content_opacity": 101},
                     {"background_opacity": -1}, {"x": True}, {"width": "120"}, {"program": "other.exe"}):
            self.assertEqual(self.client.put("/api/overlay/settings", json=body).status_code, 422)
        self.controller.command.assert_not_called()

    def test_fixed_conflict_is_reported_and_no_persistence_is_claimed(self):
        self.controller.command.side_effect = RuntimeError("먼저 고정을 해제하세요.")
        response = self.client.put("/api/overlay/settings", json={"width": 121})
        self.assertEqual(response.status_code, 409)
        self.assertIn("고정을 해제", response.json()["detail"])

    def test_scene_validation_and_explicit_save_command(self):
        self.assertEqual(self.client.post("/api/overlay/demo", json={"goal": "unknown"}).status_code, 422)
        self.assertEqual(self.client.post("/api/overlay/fixed", json={"fixed": True}).status_code, 200)
        self.controller.command.assert_called_once_with("fixed", {"fixed": True})

    def test_auto_display_requires_a_real_boolean_and_does_not_change_appearance(self):
        for value in ('true', 1, None):
            self.assertEqual(self.client.put('/api/overlay/visibility', json={'enabled': value}).status_code, 422)
        self.controller.set_visibility.return_value = {'auto_show': False}
        self.assertEqual(self.client.put('/api/overlay/visibility', json={'enabled': False}).json(), {'auto_show': False})
        self.controller.set_visibility.assert_called_once_with(False)
        self.controller.command.assert_not_called()

    def test_idle_status_does_not_spawn_and_shutdown_only_owns_its_child(self):
        with tempfile.TemporaryDirectory() as folder:
            controller = OverlayController(Path(folder)/"overlay.json")
            with patch("overlay_control.subprocess.Popen") as spawn:
                self.assertFalse(controller.status()["running"])
                self.assertFalse(controller.stop()["running"])
                spawn.assert_not_called()


def active(**changes):
    return {'connected': True, 'run_id': 'session-a', 'snapshot': {
        'on_track': True, 'is_replay': False, 'session_state': 4, 'speed_mps': 0, **changes}, 'points': []}


class VisibilityTests(unittest.TestCase):
    def test_close_during_live_build_cancels_only_the_monitor_update(self):
        with tempfile.TemporaryDirectory() as folder:
            controller = OverlayController(Path(folder)/'fake.json')
            controller.auto_show = True
            entered = threading.Event()
            original = controller.dashboard.build

            def build(view):
                entered.set()
                controller.monitor_stop.wait(2)
                return original(view)

            controller.dashboard.build = build
            with self.assertNoLogs('iRacingOverlay', level='ERROR'), \
                    patch('overlay_control.subprocess.Popen') as popen:
                controller.start_monitor(active, active)
                try:
                    self.assertTrue(entered.wait(2))
                finally:
                    self.assertTrue(controller.close()['closed'])
                popen.assert_not_called()
            self.assertFalse(controller.monitor.is_alive())
            with self.assertRaises(RuntimeError):
                controller.start()
            with self.assertRaises(RuntimeError):
                controller.start_monitor(active)

    def test_closing_does_not_hide_unrelated_monitor_failure(self):
        controller = OverlayController()
        entered = threading.Event()

        def fail():
            entered.set()
            controller.monitor_stop.wait(2)
            raise ValueError('invalid telemetry')

        with self.assertLogs('iRacingOverlay', level='ERROR') as captured:
            controller.start_monitor(fail)
            try:
                self.assertTrue(entered.wait(2))
            finally:
                self.assertTrue(controller.close()['closed'])
        self.assertIn('invalid telemetry', captured.output[0])

    def test_monitor_coalesces_queued_samples_and_rechecks_if_source_stalls(self):
        controller = OverlayController()
        data = threading.Event()
        frames, waits = [], []
        state = [0]
        def sync(view, *, full_view, report):
            frames.append(view['sequence'])
            self.assertFalse(report)
            if len(frames) == 1:
                for seq in range(1, 11):
                    state[0] = seq
                    data.set()

        def wait(timeout):
            waits.append((timeout, data.is_set()))
            if len(waits) == 3:
                controller.monitor_stop.set()
            return data.is_set()

        controller.sync = sync
        with patch.object(data, 'wait', side_effect=wait):
            controller.start_monitor(lambda: {}, lambda: {'connected':True, 'sequence':state[0]}, data)
            controller.monitor.join(timeout=1)
        self.assertFalse(controller.monitor.is_alive())
        self.assertEqual(frames, [0, 10, 10])
        self.assertEqual([flag for _, flag in waits], [True, False, False])
        self.assertTrue(all(0 < delay <= .07 for delay, _ in waits))

    def test_exit_still_hides_when_detail_read_fails(self):
        controller = OverlayController()
        controller.latest = active()
        controller.auto_show = True
        controller.settings_target = controller._target({})
        controller.process = Mock()
        controller.process.poll.return_value = None
        controller.current = {'visible': True}
        controller.command = Mock()
        summary = Mock(return_value=active(on_track=False))
        provider = Mock(side_effect=ValueError('synthetic graph error'))
        with patch.object(controller.monitor_stop, 'wait', side_effect=lambda _: controller.monitor_stop.set()), \
                self.assertLogs('iRacingOverlay', level='ERROR') as errors:
            controller.start_monitor(provider, summary)
            controller.monitor.join(timeout=1)
        self.assertFalse(controller.monitor.is_alive())
        self.assertIn('synthetic graph error', errors.output[0])
        controller.command.assert_called_once_with('display', {'mode': 'live', 'visible': False}, report=False)

    def test_visible_monitor_reads_once_and_immediately_hides_on_exit(self):
        controller = OverlayController()
        controller.auto_show = True
        controller._start_child = Mock()
        controller.command = Mock()
        summary = Mock(side_effect=[active(), active(on_track=False)])
        provider = Mock(side_effect=[active(), active(on_track=False)])
        frames = []
        def wait(timeout):
            frames.append(controller.latest)
            if len(frames) == 3:
                controller.monitor_stop.set()
        with patch.object(controller.monitor_stop, 'wait', side_effect=wait):
            controller.start_monitor(provider, summary)
            controller.monitor.join(timeout=1)
        self.assertFalse(controller.monitor.is_alive())
        self.assertEqual([driving(item) for item in frames], [True, False, False])
        self.assertEqual(provider.call_count, 2)
        self.assertEqual(summary.call_count, 2)

    def test_monitor_requests_full_view_only_when_visible_and_resyncs_on_pit_entry(self):
        controller = OverlayController()
        controller._start_child = Mock()
        controller.command = Mock()
        first = active()
        provider = Mock(return_value=first)
        controller.auto_show = False
        controller.sync(first, full_view=provider, report=False)
        provider.assert_not_called()
        controller.command.assert_not_called()
        controller.auto_show = True
        controller.sync(first, full_view=provider, report=False)
        controller.command.assert_called_once()
        self.assertEqual(controller.command.call_args.args[0], 'display')
        second = active()
        second['points'] = [{'session_time': 1.}]
        provider.return_value = second
        controller.sync(second, full_view=provider, report=False)
        self.assertEqual(controller.command.call_args.args[0], 'display_patch')
        self.assertEqual(controller.command.call_args.args[1]['point_patch'], [0, second['points']])
        pit = active(on_pit_road=True)
        provider.return_value = pit
        controller.sync(pit, full_view=provider, report=False)
        self.assertEqual(controller.command.call_args.args[0], 'display')

    def test_monitor_counts_processing_time_inside_frame_interval(self):
        controller = OverlayController()
        now, waits, frames = [0.], [], []

        def sync(view):
            frames.append(now[0])
            now[0] += .012

        def wait(delay):
            waits.append(delay)
            now[0] += delay
            if len(waits) == 3:
                controller.monitor_stop.set()

        controller.sync = sync
        with patch('overlay_control.monotonic', side_effect=lambda: now[0]), \
                patch.object(controller.monitor_stop, 'wait', side_effect=wait):
            controller.start_monitor(lambda: {})
            controller.monitor.join(timeout=1)
        self.assertFalse(controller.monitor.is_alive())
        self.assertEqual(len(frames), 3)
        self.assertAlmostEqual(frames[1]-frames[0], 1/30)
        self.assertAlmostEqual(waits[0], 1/30-.012)

    def test_live_status_uses_child_appearance_without_reading_disk_each_frame(self):
        controller = OverlayController()
        controller.process = Mock()
        controller.process.poll.return_value = None
        controller.current = {'settings': dict(DEFAULTS), 'visible': True}
        controller.auto_show = True
        with patch.object(PreferencesStore, 'load', side_effect=AssertionError('frame disk read')):
            self.assertEqual(controller.status()['settings'], DEFAULTS)

    def test_stationary_cockpit_shows_but_absent_replay_and_finished_states_do_not(self):
        self.assertTrue(driving(active()))
        for changes in ({'on_track': False}, {'on_track': None}, {'is_replay': True}, {'is_replay': None},
                        {'session_state': 0}, {'session_state': 6}, {'session_state': None}, {'session_state': True}):
            self.assertFalse(driving(active(**changes)), changes)
        self.assertFalse(driving({**active(), 'connected': False}))
        self.assertFalse(driving({}))

    def test_automatic_preference_is_independent_and_failed_save_keeps_previous_value(self):
        with tempfile.TemporaryDirectory() as folder:
            store = VisibilityStore(Path(folder)/'visibility.json')
            self.assertTrue(store.load())
            store.save(False)
            with patch('overlay_visibility.os.replace', side_effect=PermissionError('busy')):
                with self.assertRaises(PermissionError):
                    store.save(True)
            self.assertFalse(store.load())
            self.assertEqual(list(Path(folder).glob('*.tmp')), [])
            store.path.write_text('[]')
            self.assertFalse(store.load())

    def test_monitor_input_is_fresh_bounded_and_does_not_rebuild_voice_context(self):
        from live_telemetry import LiveTelemetry
        now = [100.]
        live = LiveTelemetry(clock=lambda: now[0])
        live.state = 'CONNECTED'
        for tick in range(301):
            live.samples.append({'wall_time': 90+tick/30, 'session_time': tick/30,
                                 **active()['snapshot'], 'brake': .2, 'throttle': None,
                                 'workload_in_s': 12., 'corner_in_s': 14.})
        with patch.object(live, 'context', side_effect=AssertionError('heavy context')):
            view = live.overlay_state()
            self.assertTrue(driving(view))
            self.assertLessEqual(len(view['points']), 301)
            self.assertIsNone(view['points'][-1]['throttle'])
            self.assertEqual(view['snapshot']['workload_in_s'], 12.)
            self.assertEqual(view['snapshot']['corner_in_s'], 14.)
            now[0] = 101.
            self.assertFalse(live.overlay_state()['connected'])
            now[0] = 100.
            live.state = 'WAITING'
            self.assertFalse(live.overlay_state()['connected'])

    def fake_child(self, controller):
        def start():
            controller.process = Mock()
            controller.process.poll.return_value = None
            controller.current = controller.current or {'settings': dict(DEFAULTS), 'visible': False}

        def command(action, values, *, report=True):
            if action == 'studio':
                self.assertIn('modes', values['config'])
                return controller.status()
            self.assertEqual(action, 'display')
            controller.current.update(mode=values['mode'], visible=values['visible'])
            return controller.status()

        controller._start_child = Mock(side_effect=start)
        controller.command = Mock(side_effect=command)

    def test_driving_transitions_hide_both_layers_without_browser_polling(self):
        with tempfile.TemporaryDirectory() as folder:
            controller = OverlayController(Path(folder)/'overlay.json')
            self.fake_child(controller)
            controller.sync({'connected': False})
            controller._start_child.assert_not_called()
            controller.sync(active())
            self.assertEqual(controller.current['mode'], 'live')
            self.assertTrue(controller.current['visible'])
            for state in (active(on_track=False), active(is_replay=True), active(session_state=6), {'connected': False}):
                controller.sync(state)
                self.assertFalse(controller.current['visible'])
                controller.sync(active())
                self.assertTrue(controller.current['visible'])

    def test_native_packets_use_frozen_straight_presentation_without_changing_measurements(self):
        from test_overlay_automatic import AutomaticTests
        with tempfile.TemporaryDirectory() as folder:
            controller = OverlayController(Path(folder)/'overlay.json')
            self.fake_child(controller)
            for tick in range(150):
                at = tick/30
                controller.sync(AutomaticTests().view(at, .5 if at < 1 else 0, 0 if at < 1.6 else 1,
                    steering_rad=0., car_left_right=0, session_flags=0, session_state=4))
            packet = controller.command.call_args.args[1]
            presented = packet['dashboard']['presentation']
            self.assertEqual(presented['state'], 'holding')
            self.assertEqual(presented['items']['live']['metric'], '0.60')
            self.assertEqual(packet['dashboard']['items']['live']['metric'], '0.60')
            controller.sync(AutomaticTests().view(5., .5, 0, steering_rad=.3, car_left_right=0, session_flags=0, session_state=4))
            self.assertEqual(controller.command.call_args.args[1]['dashboard']['presentation']['state'], 'busy')

    def test_explicit_preview_overrides_driving_and_closing_returns_to_automatic(self):
        with tempfile.TemporaryDirectory() as folder:
            controller = OverlayController(Path(folder)/'overlay.json')
            self.fake_child(controller)
            controller.start()
            controller.sync({'connected': False})
            self.assertTrue(controller.preview)
            self.assertEqual(controller.current['mode'], 'preview')
            controller.sync(active())
            controller.end_preview()
            self.assertFalse(controller.preview)
            self.assertEqual(controller.current['mode'], 'live')
            self.assertTrue(controller.current['visible'])

    def test_disabled_auto_display_is_restored_without_persisting_appearance(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'overlay.json'
            controller = OverlayController(path)
            self.fake_child(controller)
            controller.sync(active())
            controller.set_visibility(False)
            self.assertFalse(controller.current['visible'])
            self.assertFalse(path.exists())
            restored = OverlayController(path)
            self.assertFalse(restored.enabled())
            self.fake_child(restored)
            restored.sync(active())
            restored._start_child.assert_not_called()

    def test_exited_child_does_not_leave_a_preview_override_or_receive_hide_commands(self):
        with tempfile.TemporaryDirectory() as folder:
            controller = OverlayController(Path(folder)/'overlay.json')
            self.fake_child(controller)
            controller.start()
            controller.process.poll.return_value = 0
            controller.command.reset_mock()
            controller.sync({'connected': False})
            controller.command.assert_not_called()
            self.assertFalse(controller.status()['preview'])


if __name__ == "__main__":
    unittest.main()
