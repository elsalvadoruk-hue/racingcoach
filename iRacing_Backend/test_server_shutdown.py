"""Isolate Windows signal replay from the test runner and the real application."""
import asyncio
import os
import threading
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

import application_runtime as runtime


@unittest.skipUnless(os.name == 'nt', 'Windows console signals')
class WindowsServerShutdownTests(unittest.TestCase):
    def test_console_close_waits_for_cleanup_without_stealing_break_or_interrupt(self):
        callbacks, returned = [], []
        class Server:
            should_exit = False
            def run(self, sockets):
                handler, enable = callbacks[0]
                self_test.assertTrue(enable)
                for code in (0, 1, 5, 6):
                    self_test.assertFalse(handler(code))
                self_test.assertFalse(self.should_exit)
                worker = threading.Thread(target=lambda: returned.append(handler(2)))
                worker.start()
                try:
                    for _ in range(100):
                        if self.should_exit:
                            break
                        threading.Event().wait(.005)
                    self_test.assertTrue(self.should_exit)
                    self_test.assertTrue(worker.is_alive())
                finally:
                    self.worker = worker
        def register(handler, enable):
            # Windows may serialize removal behind the active callback.
            if not enable:
                server.worker.join(.75)
                self.assertFalse(server.worker.is_alive(), 'close handler still waiting during removal')
            callbacks.append((handler, enable))
            return True
        server, self_test = Server(), self
        with patch.object(runtime, '_console_registration', return_value=register):
            runtime.run_server(server, None)
        server.worker.join(1)
        self.assertEqual(returned, [1])
        self.assertEqual(callbacks[1], (callbacks[0][0], False))

    @unittest.skipUnless(sys.implementation.name == 'cpython' and sys.version_info[:2] == (3, 12),
                         'CPython 3.12 proactor cleanup')
    def test_reset_during_proactor_shutdown_finishes_socket_cleanup_once(self):
        from asyncio.proactor_events import _ProactorBasePipeTransport
        async def scenario():
            loop = asyncio.get_running_loop()
            original = loop.get_exception_handler()
            prior = Mock()
            loop.set_exception_handler(prior)
            try:
                async with runtime._transport_cleanup():
                    transport = Mock(_called_connection_lost=False)
                    sock, server = transport._sock, transport._server
                    reset = ConnectionResetError('reset')
                    reset.winerror = 10054
                    sock.shutdown.side_effect = reset
                    lost = _ProactorBasePipeTransport._call_connection_lost.__get__(transport)
                    with self.assertLogs('application_runtime', level='WARNING') as logs:
                        loop.call_soon(lost, None)
                        await asyncio.sleep(0)
                    self.assertIn('10054', logs.output[0])
                    prior.assert_not_called()
                    lost(None)
                    transport._protocol.connection_lost.assert_called_once()
                    sock.close.assert_called_once()
                    server._detach.assert_called_once()
                    self.assertIsNone(transport._sock)
                    self.assertIsNone(transport._server)
                    loop.call_exception_handler({'exception': reset, 'message': 'unrelated'})
                    prior.assert_called_once()
                    for attribute in ('_protocol', '_sock'):
                        other = Mock(_called_connection_lost=False)
                        if attribute == '_protocol':
                            other._protocol.connection_lost.side_effect = reset
                        else:
                            other._sock.shutdown.side_effect = OSError('unexpected')
                        loop.call_soon(_ProactorBasePipeTransport._call_connection_lost.__get__(other), None)
                        await asyncio.sleep(0)
                    self.assertEqual(prior.call_count, 3)
                self.assertIs(loop.get_exception_handler(), prior)
            finally:
                loop.set_exception_handler(original)
        asyncio.run(scenario())

    def test_uvicorn_replays_break_and_interrupt_without_aborting(self):
        # The default Windows BREAK action can terminate the interpreter in C.
        # Exercise Uvicorn in a disposable interpreter with no listening socket.
        code = """
import signal, sys, uvicorn
from application_runtime import run_server

class TestServer(uvicorn.Server):
    async def startup(self, sockets=None):
        self.handle_exit(getattr(signal, sys.argv[1]), None)

previous = signal.getsignal(signal.SIGBREAK)
server = TestServer(uvicorn.Config(None, lifespan='off'))
run_server(server, sockets=None)
assert server.should_exit
assert signal.getsignal(signal.SIGBREAK) == previous
print('returned')
"""
        for name in ('SIGBREAK', 'SIGINT'):
            with self.subTest(name=name):
                result = subprocess.run(
                    [sys.executable, '-B', '-c', code, name], cwd=Path(__file__).parent,
                    capture_output=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(b'returned', result.stdout)

    def test_unexpected_interrupt_and_server_errors_propagate(self):
        for error, exiting in ((KeyboardInterrupt(), False), (RuntimeError(), True)):
            with self.subTest(error=error):
                server = Mock(should_exit=exiting)
                server.run.side_effect = error
                with self.assertRaises(type(error)):
                    runtime.run_server(server, sockets=None)
