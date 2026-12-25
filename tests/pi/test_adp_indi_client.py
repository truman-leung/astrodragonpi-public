"""adp_indi.IndiClient against a server that stops reading: every send is bounded.

The peer is a real localhost socket that accepts and never reads, with small buffers on both ends.
"""
from __future__ import annotations

import socket
import sys
import threading
import time
import unittest
from pathlib import Path

PI_DIR = Path(__file__).resolve().parents[2] / "pi"
if str(PI_DIR) not in sys.path:
    sys.path.insert(0, str(PI_DIR))

import adp_indi  # noqa: E402

DEVICE = "LX200 OnStep"
BIG = "<!--" + "x" * (8 << 20) + "-->"
VECTOR = (f'<defNumberVector device="{DEVICE}" name="EQUATORIAL_EOD_COORD" state="Ok">'
          '<defNumber name="RA">11.5</defNumber></defNumberVector>').encode()


class SilentPeer:
    """Accepts connections and never reads them."""

    def __init__(self):
        self.listener = socket.socket()
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(4)
        self.port = self.listener.getsockname()[1]
        self.sockets: list[socket.socket] = []

    def accept(self) -> socket.socket:
        self.listener.settimeout(5.0)
        sock, _ = self.listener.accept()
        self.sockets.append(sock)
        return sock

    def close(self) -> None:
        for sock in (*self.sockets, self.listener):
            sock.close()


class SendTimeoutTests(unittest.TestCase):
    def setUp(self):
        self.peer = SilentPeer()
        self.addCleanup(self.peer.close)

    def client(self, timeout) -> adp_indi.IndiClient:
        client = adp_indi.IndiClient("127.0.0.1", self.peer.port, timeout=timeout)
        self.addCleanup(client.close)
        client.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        return client

    def raised_by(self, call, within: float) -> BaseException | None:
        """What ``call`` raised; run on a thread so an unbounded send fails the test, not the run."""
        caught: list = [None]

        def run():
            try:
                call()
            except Exception as exc:
                caught[0] = exc

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(within)
        self.assertFalse(thread.is_alive(), f"still blocked after {within:g} s")
        return caught[0]

    def test_a_send_to_a_server_that_never_reads_is_bounded(self):
        client = self.client(0.3)
        self.peer.accept()
        first = self.raised_by(lambda: client.send(BIG), 3.0)
        self.assertIsInstance(first, adp_indi.IndiWriteTimeout)
        self.assertIsInstance(first, adp_indi.IndiError)     # both kinds of caller keep working
        self.assertIsInstance(first, OSError)
        self.assertIn("stopped reading", str(first))
        self.assertEqual(len(str(first).splitlines()), 1)

        # half a message may be on the wire: nothing else is ever sent or waited for
        started = time.monotonic()
        again = self.raised_by(lambda: client.new_vector(
            DEVICE, "TELESCOPE_MOTION_WE", "Switch", {"MOTION_WEST": "Off"}), 3.0)
        self.assertIsInstance(again, adp_indi.IndiWriteTimeout)
        self.assertIsInstance(self.raised_by(lambda: client.pump(5.0), 3.0), adp_indi.IndiError)
        self.assertIsInstance(self.raised_by(
            lambda: client.wait_until(lambda: False, 5.0, "anything"), 3.0), adp_indi.IndiError)
        self.assertLess(time.monotonic() - started, 0.25)

    def test_reading_is_unchanged_with_and_without_a_timeout(self):
        for timeout in (0.2, None):
            with self.subTest(timeout=timeout):
                client = self.client(timeout)
                peer = self.peer.accept()
                started = time.monotonic()
                client.pump(0.4)                             # nothing to read: just returns
                self.assertGreaterEqual(time.monotonic() - started, 0.35)
                peer.sendall(VECTOR)
                client.wait_until(lambda: client.prop(DEVICE, "EQUATORIAL_EOD_COORD") is not None,
                                  2.0, "the vector")
                self.assertIsNone(client.broken)


if __name__ == "__main__":
    unittest.main()
