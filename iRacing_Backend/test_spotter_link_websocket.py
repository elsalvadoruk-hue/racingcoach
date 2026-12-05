"""Real ASGI WebSocket serialization with synthetic link observations only."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from live_telemetry import LiveTelemetry
from voice_coach import register_voice_routes


class SpotterLinkWebSocketTests(unittest.TestCase):
    def test_source_health_get_does_not_start_sdk_or_prepare_audio(self):
        now=[100.]
        sdk_factory=MagicMock(side_effect=AssertionError('No SDK connection'))
        live=LiveTelemetry(sdk_factory=sdk_factory,clock=lambda:now[0])
        self.addCleanup(live.driving_learning.close)
        live._note_link('OFF_TRACK',SimpleNamespace(game='iracing'))
        coach=SimpleNamespace(live=live,speech=None)
        app=FastAPI()
        with patch('voice_coach.SpotterAudio') as clips:
            register_voice_routes(app,coach,None,None,None,None)
        result=TestClient(app).get('/api/live-coach/spotter/link-health')
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.json()['version'],1)
        self.assertEqual(result.json()['link_state'],'OFF_TRACK')
        self.assertFalse(result.json()['connected'])
        sdk_factory.assert_not_called();clips.return_value.prepare.assert_not_called()

    def check_stream(self, compact):
        now = [100.]
        sdk_factory = MagicMock(side_effect=AssertionError('A WebSocket reader must not attach to the SDK'))
        live = LiveTelemetry(sdk_factory=sdk_factory, clock=lambda: now[0])
        self.addCleanup(live.driving_learning.close)
        sdk = SimpleNamespace(game='iracing')
        live._note_link('REPLAY', sdk)
        coach = SimpleNamespace(live=live, speech=None)
        app = FastAPI()
        with patch('voice_coach.SpotterAudio') as clips:
            register_voice_routes(app, coach, None, None, None, None)
        observed = []

        with TestClient(app).websocket_connect('/api/live-coach/spotter/events' + ('?compact=1' if compact else '')) as ws:
            ready = ws.receive_json()
            self.assertEqual(ready['type'], 'ready')
            self.assertEqual(ready['link_state'], 'REPLAY')
            self.assertEqual(ready.get('compact', False), compact)
            observed.append(ready['link_state'])

            def expect_link(expected):
                # Buffered prior frames are allowed. The normal heartbeat bounds
                # each failed expectation without talking to a real network/server.
                for _ in range(15):
                    frame = ws.receive_json()
                    self.assertEqual(frame['type'], 'spotter')
                    self.assertIn('link_state', frame)
                    self.assertFalse(frame['active'])
                    self.assertEqual(frame['radio']['events'], [])
                    if frame['link_state'] == expected:
                        observed.append(expected)
                        return
                self.fail(f'Link state {expected!r} did not reach the {"compact" if compact else "full"} stream')

            expect_link('REPLAY')
            # Spotter activity remains unchanged so link state itself must travel.
            for state in ('OFF_TRACK', 'DRIVING'):
                with live.lock:
                    now[0] += .1
                    live._note_link(state, sdk)
                expect_link(state)
            with live.lock:
                now[0] += 1.
            expect_link(None)
            with live.lock:
                live._note_link('OFF_TRACK', sdk)
            expect_link('OFF_TRACK')
            with live.lock:
                live._note_link('UNKNOWN', sdk)
            expect_link(None)
            with live.lock:
                live._note_link('DISCONNECTED', sdk)
            expect_link('DISCONNECTED')
            with live.lock:
                now[0] -= .01
            expect_link(None)

        sdk_factory.assert_not_called()
        clips.return_value.prepare.assert_not_called()
        self.assertIsNone(live.thread)
        print('SPOTTER_LINK_WEBSOCKET ' + json.dumps(dict(compact=compact, states=observed,
                                                       sdk_calls=0, audio_preparation_calls=0)))

    def test_full_stream_transmits_link_transition_unknown_expiry_and_clock_rewind(self):
        self.check_stream(False)

    def test_compact_stream_transmits_link_transition_unknown_expiry_and_clock_rewind(self):
        self.check_stream(True)


if __name__ == '__main__':
    unittest.main()
