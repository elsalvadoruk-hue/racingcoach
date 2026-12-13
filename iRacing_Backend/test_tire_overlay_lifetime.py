"""GUI-thread lifetime contracts with injected Tk/native APIs; no real windows."""
from contextlib import contextmanager, ExitStack
import io
from pathlib import Path
import tempfile
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tire_reader import managed_overlay
from tire_reader.pressure_overlay import PressureOverlay
with patch.object(sys,'path',[str(Path(__file__).resolve().parents[1]/'scripts'),*sys.path]):
    from scripts.overlay_sample import OverlaySample
    from scripts import overlay_preview


class LifetimeTests(unittest.TestCase):
    def exercise(self, game='iracing', visible=True, failure=None, callback_failure=False):
        active=[0]
        events=[]
        def event(name):
            events.append((name,active[0]))
            if name==failure:raise RuntimeError(name)
        @contextmanager
        def guard(enabled=True):
            if enabled:active[0]+=1
            try:yield
            finally:
                if enabled:active[0]-=1
        native=Mock()
        native.block_activation.side_effect=guard
        root=Mock()
        overlay=Mock()
        worker=Mock()
        commands=Mock()
        stop=threading.Event()
        scheduled=[]
        root.withdraw.side_effect=lambda:event('root.withdraw')
        root.destroy.side_effect=lambda:event('root.destroy')
        root.quit.side_effect=lambda:event('root.quit')
        worker.start.side_effect=lambda:event('worker.start')
        worker.join.side_effect=lambda **kw:event('worker.join')
        commands.start.side_effect=lambda:event('commands.start')
        def after(*args):
            event('root.after')
            scheduled.append(args[1])
        root.after.side_effect=after
        def construct():
            event('root.create')
            return root
        def panel(*args,**kwargs):
            event('panel.create')
            return overlay
        def close():
            event('panel.close')
            if callback_failure:raise ValueError('child close failed')
        overlay.close.side_effect=close
        def mainloop():
            event('mainloop')
            # Model an ordinary Tk callback error: Tk catches it while staying
            # in mainloop. Shutdown must destroy/quit inside that callback.
            if callback_failure:
                stop.set()
                try:scheduled[-1]()
                except ValueError:
                    self.assertTrue(root.destroy.called)
                    self.assertTrue(root.quit.called)
            event('deferred.map')
        root.mainloop.side_effect=mainloop
        user=SimpleNamespace(SetProcessDpiAwarenessContext=Mock())
        error=None
        with tempfile.TemporaryDirectory() as folder, \
             patch('scripts.overlay_native.NativeWindows',return_value=native), \
             patch('ctypes.WinDLL',return_value=user), \
             patch('tkinter.Tk',side_effect=construct), \
             patch('tire_reader.pressure_overlay.PressureOverlay',side_effect=panel), \
             patch.object(managed_overlay,'threading',SimpleNamespace(
                 Thread=Mock(side_effect=[worker,commands]),Event=lambda:stop,Lock=threading.Lock)):
            try:
                managed_overlay.run(Path(folder)/'positions.json',game=game,display_enabled=visible,
                                    sampler_factory=Mock(),input_stream=io.StringIO(),output_stream=io.StringIO())
            except (RuntimeError,ValueError) as caught:error=caught
        return SimpleNamespace(active=active[0],events=events,root=root,overlay=overlay,
                               worker=worker,stop=stop,error=error)

    def test_both_sources_and_hidden_mode_are_protected_before_tk_through_destroy(self):
        for game in ('iracing','lmu'):
            for visible in (True,False):
                with self.subTest(game=game,visible=visible):
                    state=self.exercise(game,visible)
                    self.assertIsNone(state.error)
                    self.assertTrue(all(depth>0 for _,depth in state.events),state.events)
                    self.assertEqual(state.active,0)
                    state.overlay.close.assert_called_once()
                    state.root.destroy.assert_called_once()
                    state.worker.join.assert_called_once_with(timeout=2)
                    self.assertTrue(state.stop.is_set())

    def test_partial_startup_and_mainloop_failure_clean_up_under_the_guard(self):
        for failure in ('root.create','root.withdraw','panel.create','worker.start',
                        'commands.start','root.after','mainloop','worker.join','panel.close'):
            with self.subTest(failure=failure):
                state=self.exercise(failure=failure)
                self.assertIsInstance(state.error,RuntimeError)
                self.assertTrue(all(depth>0 for _,depth in state.events),state.events)
                self.assertEqual(state.active,0)
                if failure!='root.create':state.root.destroy.assert_called_once()
                if failure in ('root.create','root.withdraw','panel.create','worker.start'):
                    state.worker.join.assert_not_called()
                else:state.worker.join.assert_called_once_with(timeout=2)

    def test_swallowed_shutdown_callback_error_still_destroys_and_quits(self):
        state=self.exercise(callback_failure=True)
        self.assertTrue(all(depth>0 for _,depth in state.events),state.events)
        self.assertEqual(state.active,0)
        state.overlay.close.assert_called_once()
        state.root.destroy.assert_called_once()
        state.root.quit.assert_called_once()


class WindowCleanupTests(unittest.TestCase):
    def test_preview_constructor_preserves_existing_general_hud_adapter(self):
        class HiddenHud(OverlaySample):
            def __init__(self, packet):
                overlay_preview.PreviewHud.__init__(self, packet,
                    dict(width=100,height=100,content_opacity=100),1.)
        root=Mock()
        with patch.object(overlay_preview.tk,'Tk',return_value=root), \
             patch.object(overlay_preview.tk,'Canvas',side_effect=[Mock(),Mock()]):
            packet={'example':True}
            hud=HiddenHud(packet)
            self.assertIs(hud.root,root)
            self.assertIs(hud.live_view,packet)
            self.assertEqual(hud.scale,1.)
            root.withdraw.assert_called_once()
            root.destroy()

    def test_preview_partial_constructor_failure_destroys_its_hidden_root(self):
        root=Mock()
        with patch.object(overlay_preview.tk,'Tk',return_value=root), \
             patch.object(overlay_preview.tk,'Canvas',side_effect=ValueError('canvas startup failure')):
            with self.assertRaisesRegex(ValueError,'canvas startup failure'):
                overlay_preview.PreviewHud({},dict(width=100,height=100),1)
        root.destroy.assert_called_once()

    def test_hidden_studio_render_is_guarded_before_preview_constructor_and_releases_on_failure(self):
        active=[False]
        @contextmanager
        def guard():
            active[0]=True
            try:yield
            finally:active[0]=False
        native=Mock()
        native.block_activation.side_effect=guard
        def construct(*args):
            self.assertTrue(active[0])
            raise ValueError('preview startup failure')
        value=dict(config={},session='practice',scene='start',availability='none',
                   game='iracing',appearance={},pixel_ratio=1)
        with patch('scripts.overlay_native.NativeWindows',return_value=native), \
             patch.object(overlay_preview,'sample_packet',return_value={}), \
             patch.object(overlay_preview,'PreviewHud',side_effect=construct):
            with self.assertRaisesRegex(ValueError,'preview startup failure'):
                overlay_preview.render(value)
        self.assertFalse(active[0])

    def test_general_partial_initialization_destroys_windows_before_unhooking(self):
        active=[False]
        @contextmanager
        def guard(enabled=True):
            active[0]=enabled
            try:yield
            finally:active[0]=False
        native=Mock()
        native.block_activation.side_effect=guard
        root=Mock()
        root.destroy.side_effect=lambda:self.assertTrue(active[0])
        def initialize(owner,*args):
            owner.root=root
            self.assertTrue(active[0])
            raise ValueError('partial GUI startup')
        with patch('scripts.overlay_sample.NativeWindows',return_value=native), \
             patch.object(OverlaySample,'initialize',autospec=True,side_effect=initialize):
            with self.assertRaisesRegex(ValueError,'partial GUI startup'):
                OverlaySample(managed=True)
        root.destroy.assert_called_once()
        native.close_image.assert_called_once()
        self.assertFalse(active[0])

    def test_tire_close_is_idempotent_and_cleans_both_layers_after_save_or_destroy_errors(self):
        for failing in ('save','background'):
            with self.subTest(failing=failing):
                overlay=PressureOverlay.__new__(PressureOverlay)
                overlay.closed=False
                overlay.window=Mock();overlay.background=Mock();overlay._save_position=Mock()
                if failing=='save':overlay._save_position.side_effect=ValueError('save failed')
                else:overlay.background.destroy.side_effect=ValueError('child failed')
                with self.assertRaises(ValueError):overlay.close()
                overlay.window.destroy.assert_called_once()
                overlay.background.destroy.assert_called_once()
                overlay.close()
                overlay.window.destroy.assert_called_once()

    def test_general_early_cancel_or_image_error_still_destroys_root_and_releases_guard(self):
        for failure in ('cancel','image'):
            with self.subTest(failure=failure):
                active=[False]
                @contextmanager
                def guard():
                    active[0]=True
                    try:yield
                    finally:active[0]=False
                overlay=OverlaySample.__new__(OverlaySample)
                overlay.closed=False
                overlay.timer=1;overlay.animation_timer=2;overlay.control_timer=3
                overlay.root=Mock();overlay.native=Mock()
                overlay.window_lifetime=ExitStack()
                overlay.window_lifetime.enter_context(guard())
                def destroy():self.assertTrue(active[0])
                overlay.root.destroy.side_effect=destroy
                if failure=='cancel':overlay.root.after_cancel.side_effect=ValueError('cancel failed')
                else:overlay.native.close_image.side_effect=ValueError('image failed')
                try:
                    with self.assertRaises(ValueError):overlay.close()
                    self.assertFalse(active[0])
                    overlay.native.close_image.assert_called_once()
                    overlay.root.destroy.assert_called_once()
                    overlay.close()
                    overlay.root.destroy.assert_called_once()
                finally:overlay.window_lifetime.close()

    def test_general_run_closes_after_normal_return_or_exception(self):
        for fail in (False,True):
            overlay=OverlaySample.__new__(OverlaySample)
            overlay.root=Mock();overlay.close=Mock()
            if fail:overlay.root.mainloop.side_effect=ValueError('mainloop failed')
            if fail:
                with self.assertRaises(ValueError):overlay.run()
            else:overlay.run()
            overlay.close.assert_called_once()


if __name__=='__main__':unittest.main()
