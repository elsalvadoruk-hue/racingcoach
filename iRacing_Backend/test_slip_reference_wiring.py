"""Real internal reference/live/overlay code with synthetic data and no SDK or HUD process."""
import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from application_runtime import managed_lifespan
from live_telemetry import LiveTelemetry
from overlay_control import OverlayController
from overlay_reference import OverlayReference
from slip_safety import SafetyIdentity, SafetyObservation
from test_overlay_timing import reference
from test_slip_safety import FRONT, ZONES, sample


def fixture(folder, now):
    live=LiveTelemetry(clock=lambda:now[0])
    live.run_id='reference-wiring-test'; live.state='CONNECTED'; live.game='iracing'
    live.identity=dict(game='iracing',car_id='4',track_id='3',car_path='synthetic-test-car',track_path='synthetic-test-track')
    row=dict(sample(now[0]),session_state=4,run_id=live.run_id,wall_time=now[0])
    live.samples.append(row)
    live.radio.run_id=live.run_id;live.radio.last_sample=now[0]
    live.radio.latest=dict(row)
    live.radio.metadata.update(track_length_m=5000.,session_type='Practice')
    live.corners.definitions=ZONES
    live.slip_server_idle=lambda *_:dict(no_question=True,no_radio=True,no_urgent=True)
    live.slip_safety.observe_telemetry(row,run_id=live.run_id,game=live.game,corner_zones=ZONES,
                                      traffic_context='SOLO',observed_at=now[0],now=now[0])
    identity=dict(owner='reference-wiring-owner',game=live.game,run_id=live.run_id)
    token=live.slip_safety.claim(SafetyIdentity(**identity))['token']
    live.slip_safety.observe(SafetyObservation(**identity,token=token,sequence=1,**FRONT))
    ref=OverlayReference(folder,lambda _:None)
    ref.reference=reference(channel=None)
    ref.state=dict(state='READY',source='PERSONAL',coverage=0.)
    ref.observe=Mock()  # Freeze selection; enrich/clearance are the real implementation.
    controller=OverlayController(Path(folder)/'overlay.json',ref)
    controller.auto_show=True
    controller._start_child=Mock();controller.command=Mock()
    controller.slip.clock=lambda:now[0]
    controller.slip_reference_observer=getattr(live,'observe_slip_reference',None)
    return live,controller,identity,token


class ReferenceWiringTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.now=[100.]
        self.live,self.controller,self.identity,self.token=fixture(temporary.name,self.now)
        self.addCleanup(self.live.stop)

    def sync(self,view=None):
        self.controller.sync(self.live.overlay_state() if view is None else view,report=False)
        return self.controller.slip.context

    def test_actual_reference_enrich_live_observer_and_hud_context_are_connected(self):
        context=self.sync()
        self.assertTrue(context['reference_covered'])
        self.assertEqual(context['reference_source'],'OVERLAY_CARD_WINDOW')
        self.assertEqual(context['reference_age_s'],0.)
        self.assertEqual(context['reference_clearance_s'],12.)
        self.assertEqual(context['next_input_s'],10.)
        self.assertTrue(context['no_question'])
        self.assertTrue(context['enabled'])
        self.assertTrue(self.controller.slip.live_enabled)
        self.assertIsNone(self.controller.slip.validation)
        packet=self.controller.command.call_args.args[1]
        self.assertIsNone(packet['slip']['active'])
        self.assertIsNotNone(packet['comparison'])
        self.assertTrue(self.live.overlay_state(detail=False,graph=False)['_slip_safety']['reference_covered'])

    def test_question_and_pending_radio_veto_survive_reference_callback(self):
        self.live.radio.emit('repair',self.now[0],ttl=3)
        self.assertFalse(self.sync()['no_radio'])
        self.live.slip_safety.observe(SafetyObservation(**self.identity,token=self.token,sequence=2,
                                                       **dict(FRONT,question_idle=False)))
        self.assertFalse(self.sync()['no_question'])

    def test_absent_reference_replaces_earlier_positive_coverage(self):
        self.assertTrue(self.sync()['reference_covered'])
        self.controller.reference.reference=None
        self.controller.reference.state=dict(state='LOADING')
        self.assertFalse(self.sync()['reference_covered'])

    def test_callback_failure_or_malformed_return_keeps_main_hud_and_withholds_slip(self):
        self.sync()
        for observer in (Mock(side_effect=RuntimeError('fixture')),Mock(return_value=None),Mock(return_value=[])):
            with self.subTest(observer=observer):
                self.controller.slip_reference_observer=observer
                self.assertFalse(self.sync().get('reference_covered',False))
                self.assertIn('REFERENCE_OBSERVER_FAILED',self.controller.slip.view['_slip_safety']['reason_codes'])
                # Subsequent frames can use the existing display_patch path.
                packet=self.controller.display_baseline[1]
                self.assertIsNotNone(packet['comparison'])
                self.assertIsNone(packet['slip']['active'])

    def test_old_run_or_stopped_source_never_receives_current_safe_context(self):
        self.sync();view=self.controller.reference.enrich(self.live.overlay_state())
        old=dict(view,run_id='old-run')
        result=self.live.observe_slip_reference(old)
        self.assertFalse(result['reference_covered']);self.assertFalse(result['source_fresh'])
        self.assertTrue(self.live.slip_safety.context(self.live.run_id,self.live.game)['reference_covered'])
        for state in ('WAITING','STOPPED'):
            self.live.state=state
            self.assertFalse(self.live.observe_slip_reference(view)['reference_covered'])

    def test_stale_sample_republication_does_not_acquire_fresh_receipt_time(self):
        view=self.controller.reference.enrich(self.live.overlay_state())
        self.assertTrue(self.live.observe_slip_reference(view)['reference_covered'])
        self.now[0]+=1.
        self.assertFalse(self.live.observe_slip_reference(view)['reference_covered'])

    def test_late_older_view_cannot_borrow_newer_reference_safety(self):
        old=self.controller.reference.enrich(self.live.overlay_state())
        self.now[0]+=.05
        row=dict(self.live.samples[-1],session_time=self.now[0],wall_time=self.now[0])
        self.live.samples.append(row)
        self.live.slip_safety.observe_telemetry(row,run_id=self.live.run_id,game=self.live.game,
            corner_zones=ZONES,traffic_context='SOLO',observed_at=self.now[0],now=self.now[0])
        new=self.controller.reference.enrich(self.live.overlay_state())
        self.assertTrue(self.live.observe_slip_reference(new)['reference_covered'])
        self.assertFalse(self.live.observe_slip_reference(old)['reference_covered'])
        self.assertTrue(self.live.slip_safety.context(self.live.run_id,self.live.game)['reference_covered'])

    def test_live_lock_is_held_after_reference_condition_has_been_released(self):
        original=self.live.slip_safety.observe_reference
        def observed(*args,**kwargs):
            self.assertTrue(self.live.lock._is_owned())
            self.assertFalse(self.controller.reference.condition._is_owned())
            return original(*args,**kwargs)
        with patch.object(self.live.slip_safety,'observe_reference',side_effect=observed) as observer:
            self.sync()
        observer.assert_called_once()


class LifespanReferenceWiringTests(unittest.TestCase):
    def test_callback_is_bound_before_monitor_starts_and_released_after_monitor_closes(self):
        live=SimpleNamespace(start=Mock(),stop=Mock(),overlay_state=Mock(),observe_slip_reference=Mock(),
            local_speech_runtime=None,drill=SimpleNamespace(stop=Mock(),history=SimpleNamespace(close=Mock())),
            practice=SimpleNamespace(reset=Mock()))
        overlay=SimpleNamespace(slip_reference_observer=None,close=Mock())
        live.overlay_updated = object()
        def start_monitor(*args):
            self.assertIs(overlay.slip_reference_observer,live.observe_slip_reference)
            self.assertIs(args[2], live.overlay_updated)
        overlay.start_monitor=Mock(side_effect=start_monitor)
        async def use():
            async with managed_lifespan(live,overlay,Mock()):
                self.assertIs(overlay.slip_reference_observer,live.observe_slip_reference)
        # Replace the module reference, not threading.Thread process-wide:
        # asyncio.to_thread must still be able to run lifecycle cleanup.
        import threading
        thread=Mock()
        thread.return_value.is_alive.return_value=False
        with (patch('application_runtime.threading',SimpleNamespace(Thread=thread,Event=threading.Event)),
              patch('application_runtime.AsgiWatchdog',autospec=True) as watchdog):
            watchdog.return_value.start.return_value=None
            watchdog.return_value.close.return_value={'closed':True,'shutdown_debt':[]}
            asyncio.run(use())
        self.assertIsNone(overlay.slip_reference_observer)
        live.start.assert_called_once();live.stop.assert_called_once();overlay.close.assert_called_once()
        thread.return_value.start.assert_called_once()


if __name__=='__main__':unittest.main()
