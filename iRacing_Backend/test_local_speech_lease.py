"""Owner-scoped lease transport; no microphone, ASR model, or SDK access."""
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi import APIRouter, FastAPI, HTTPException, WebSocketDisconnect
from fastapi.testclient import TestClient

from local_speech import register
from local_speech_runtime import LocalSpeechRuntime


class SpeechLeaseTests(unittest.TestCase):
    def setUp(self):
        app, router = FastAPI(), APIRouter()
        self.service = register(router, SimpleNamespace(), None)
        app.include_router(router)
        self.client = TestClient(app)
        self.runtime = Mock(owner='lease-owner')
        self.service._runtime = self.runtime
        self.runtime.heartbeat.side_effect = lambda owner: self.assertEqual(owner, self.runtime.owner)
        for target, value in [('local_speech.LEASE_INTERVAL_S', .01), ('local_speech.LEASE_ACK_TIMEOUT_S', .1)]:
            resource = patch(target, value); resource.start(); self.addCleanup(resource.stop)
        consent = patch('local_speech.require_logs', return_value=1000.)
        self.consent = consent.start(); self.addCleanup(consent.stop)

    def connect(self):
        return self.client.websocket_connect('/local-speech/lease')

    def test_server_challenges_renew_existing_owner_without_browser_timers_or_activation(self):
        with self.connect() as socket:
            socket.send_json({'owner':'lease-owner'})
            challenge = socket.receive_json()
            for _ in range(4):
                socket.send_json(challenge)
                challenge = socket.receive_json()
            self.assertEqual(self.runtime.heartbeat.call_count, 4)
        self.runtime.activate.assert_not_called()
        self.runtime.recognize.assert_not_called()
        self.runtime.deactivate.assert_not_called()

    def test_open_socket_without_challenge_ack_does_not_renew(self):
        with self.connect() as socket:
            socket.send_json({'owner':'lease-owner'})
            self.assertIn('lease', socket.receive_json())
            with self.assertRaises(WebSocketDisconnect):
                socket.receive_json()
        self.runtime.heartbeat.assert_not_called()
        self.runtime.activate.assert_not_called()

    def test_replaying_an_old_ack_does_not_extend_lease(self):
        with self.connect() as socket:
            socket.send_json({'owner':'lease-owner'})
            previous = socket.receive_json()
            socket.send_json(previous)
            socket.receive_json()
            socket.send_json(previous)
            self.assertIn('error', socket.receive_json())
        self.assertEqual(self.runtime.heartbeat.call_count, 1)

    def test_missing_runtime_never_constructs_a_recognizer(self):
        self.service._runtime = None
        with patch('local_speech.LocalSpeechRuntime') as factory, self.connect() as socket:
            socket.send_json({'owner':'lease-owner'})
            self.assertIn('error', socket.receive_json())
        factory.assert_not_called()

    def test_wrong_owner_and_disallowed_origin_cannot_renew(self):
        with self.connect() as socket:
            socket.send_json({'owner':'other-owner'})
            self.assertIn('error', socket.receive_json())
        with self.assertRaises(WebSocketDisconnect), self.client.websocket_connect(
                '/local-speech/lease', headers={'origin':'https://example.invalid'}):
            pass
        self.runtime.heartbeat.assert_not_called()
        self.runtime.deactivate.assert_not_called()

    def test_owner_loss_and_consent_revocation_end_the_stream(self):
        with self.connect() as socket:
            socket.send_json({'owner':'lease-owner'})
            challenge = socket.receive_json()
            self.runtime.heartbeat.side_effect = ValueError('마이크를 다시 준비하세요.')
            socket.send_json(challenge)
            self.assertIn('error', socket.receive_json())
        self.runtime.heartbeat.reset_mock(side_effect=True)
        self.consent.side_effect = HTTPException(403, '로그 동의가 변경됐습니다.')
        with self.connect() as socket:
            socket.send_json({'owner':'lease-owner'})
            socket.send_json(socket.receive_json())
            self.assertIn('로그', socket.receive_json()['error'])
        self.runtime.heartbeat.assert_not_called()
        self.runtime.deactivate.assert_called_once_with('lease-owner')

    def test_sixty_second_background_timer_gap_expires_existing_forty_five_second_lease(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = LocalSpeechRuntime(directory)
            self.addCleanup(runtime.close)
            runtime.owner = 'lease-owner'
            process = Mock(); process.poll.return_value = None
            runtime.process = process
            now = time.monotonic()
            runtime.expires = now + 45
            with patch('local_speech_runtime.time.monotonic', return_value=now + 60), self.assertLogs('local_speech_runtime', 'INFO') as logged:
                self.assertEqual(runtime.status()['state'], 'off')
            self.assertIn('lease expired', logged.output[0])
            self.assertIsNone(runtime.owner)
            process.kill.assert_called_once()

    def test_rejection_diagnostics_distinguish_missing_owner_from_owner_changed_without_logging_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = LocalSpeechRuntime(directory)
            self.addCleanup(runtime.close)
            with self.assertLogs('local_speech_runtime', 'INFO') as logged, self.assertRaises(ValueError):
                runtime.heartbeat('private-owner-one')
            self.assertIn('inactive', logged.output[0])
            self.assertNotIn('private-owner', logged.output[0])
            runtime.owner = 'private-owner-two'
            with self.assertLogs('local_speech_runtime', 'INFO') as logged, self.assertRaises(ValueError):
                runtime.heartbeat('private-owner-one')
            self.assertIn('owner_changed', logged.output[0])
            self.assertNotIn('private-owner', logged.output[0])


if __name__ == '__main__':
    unittest.main()
