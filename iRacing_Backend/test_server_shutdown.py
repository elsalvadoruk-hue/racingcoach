"""Isolate Windows signal replay from the test runner and the real application."""
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock

import application_runtime as runtime


@unittest.skipUnless(os.name == 'nt', 'Windows console signals')
class WindowsServerShutdownTests(unittest.TestCase):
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
