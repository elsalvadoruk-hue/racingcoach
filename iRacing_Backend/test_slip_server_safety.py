"""Server queues are observed without opening SDK, audio, or private stores."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from live_telemetry import LiveTelemetry
from radio_buttons import ButtonRadio
from slip_safety import SafetyIdentity, SafetyObservation, server_idle_observation
from test_slip_safety import FRONT, sample


class ServerSafetyTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_700_000_000.
        self.live = LiveTelemetry(clock=lambda:self.now)
        self.live.ingest(dict(session_id='1',subsession_id='2',track_id='3',car_id='4',
                              car_path='test-car',track_path='test-track'), sample(10.))
        self.run = self.live.run_id
        self.identity = dict(owner='server-safety-test',game=self.live.game,run_id=self.run)
        token = self.live.slip_safety.claim(SafetyIdentity(**self.identity))['token']
        self.live.slip_safety.observe(SafetyObservation(**self.identity,token=token,sequence=1,**FRONT))
        self.live.slip_safety.observe_telemetry(sample(10.),run_id=self.run,game=self.live.game,
                                               observed_at=self.now,now=self.now)
        self.live.radio.pending.clear()
        self.live.slip_server_idle = lambda *_:dict(no_question=True,no_radio=True,no_urgent=True)

    def view(self):
        return self.live._slip_safety_context(self.run,self.live.game,now=self.now)

    def test_actual_pending_radio_vetoes_fresh_frontend_idle(self):
        self.live.radio.emit('repair',self.now,ttl=3)
        self.assertTrue(any(self.live.radio.valid(e,self.now) for e in self.live.radio.pending))
        value=self.view()
        self.assertFalse(value['no_radio'])
        self.assertFalse(value['no_urgent'])

    def test_unavailable_server_observer_does_not_claim_idle(self):
        del self.live.slip_server_idle
        self.assertFalse(self.view()['no_radio'])

    def buttons(self):
        coach=SimpleNamespace(live=self.live,cloud_lock=asyncio.Lock(),report_lock=asyncio.Lock())
        buttons=ButtonRadio(coach)
        self.live.slip_server_idle=lambda run,game:server_idle_observation(coach,buttons,run,game,clock=lambda:10.)
        return coach,buttons

    def test_real_button_emit_and_claimed_render_veto_then_expire(self):
        _,buttons=self.buttons()
        self.assertTrue(self.view()['no_radio'])
        with patch('radio_buttons.time.monotonic',return_value=10.):
            buttons.emit(dict(items=['fuel']),self.live.game)
        self.assertIsNotNone(buttons.pending)
        for claimed in (False,True):
            buttons.pending['claimed']=claimed
            self.assertFalse(self.view()['no_radio'])
        buttons.pending['expires']=10.
        self.assertTrue(self.view()['no_radio'])

    def test_other_run_game_and_expired_radio_do_not_hold_forever(self):
        _,buttons=self.buttons()
        for run,game in [('other-run',self.live.game),(self.run,'lmu')]:
            buttons.pending=dict(run=run,game=game,expires=15.,claimed=True)
            self.assertTrue(self.view()['no_radio'])
        self.live.radio.emit('repair',self.now,ttl=3)
        self.live.radio.pending[-1]['expires_at']=self.now
        self.assertTrue(self.view()['no_radio'])
        self.live.radio.pending[-1]['expires_at']=self.now+3
        self.live.radio.pending[-1]['run_id']='other-run'
        self.assertTrue(self.view()['no_radio'])

    def test_real_async_locks_block_question_and_report_preparation(self):
        coach,_=self.buttons()
        asyncio.run(coach.cloud_lock.acquire())
        self.assertFalse(self.view()['no_question'])
        coach.cloud_lock.release()
        asyncio.run(coach.report_lock.acquire())
        value=self.view()
        self.assertTrue(value['no_question']);self.assertFalse(value['no_radio'])
        coach.report_lock.release()
        self.assertTrue(self.view()['no_radio'])

    def test_malformed_pending_stale_radio_and_callback_error_are_unknown(self):
        _,buttons=self.buttons()
        for pending in ([],{},dict(run=self.run,game=self.live.game,expires=float('nan'))):
            buttons.pending=pending
            self.assertFalse(self.view()['no_radio'])
        buttons.pending=None
        self.live.radio.last_sample=self.now-.5
        self.assertFalse(self.view()['no_radio'])
        self.live.radio.last_sample=self.now
        def unavailable(*_):raise RuntimeError('unavailable')
        self.live.slip_server_idle=unavailable
        self.assertFalse(self.view()['no_radio'])
        self.assertIn('SERVER_NO_RADIO_UNKNOWN',self.view()['reason_codes'])

    def test_idle_server_never_overrides_missing_frontend(self):
        self.buttons()
        self.live.slip_safety.frontend=None
        for key in ('no_radio','no_urgent','no_question'):
            self.assertFalse(self.view()[key])

    def test_overlay_uses_combined_context_and_does_not_take_coach_lock(self):
        coach,buttons=self.buttons()
        class ForbiddenLock:
            def __enter__(self):raise AssertionError('lock inversion')
        coach.lock=ForbiddenLock()
        buttons.pending=dict(run=self.run,game=self.live.game,expires=15.,claimed=True)
        value=self.live.overlay_state(detail=False,graph=False)['_slip_safety']
        self.assertFalse(value['no_radio'])
        self.assertIn('SERVER_NO_RADIO_BUSY',value['reason_codes'])


if __name__ == '__main__':unittest.main()
