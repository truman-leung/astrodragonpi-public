"""Late bind addresses (the hotspot at boot) are retried while 127.0.0.1 keeps serving."""
from __future__ import annotations

import http.client
import socket
import tempfile
import unittest
from pathlib import Path

from tests.pi import support


class BindRetryTests(unittest.TestCase):
    def test_address_that_becomes_available_is_bound(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            blocker.bind(("127.0.0.1", 0))
            blocker.listen(1)
            blocked_port = blocker.getsockname()[1]
            server = support.Server(tmp, binds=("127.0.0.1:0", f"127.0.0.1:{blocked_port}"),
                                    bind_retry_s=0.05)
            try:
                with server:
                    self.assertEqual(len(server.app.addresses()), 1)
                    self.assertEqual(server.get_json("/api/status")[0], 200)
                    blocker.close()
                    support.wait_until(lambda: len(server.app.addresses()) == 2, timeout=5.0,
                                       what="the retried bind")
                    targets = server.app.addresses()
                    self.assertIn(blocked_port, {port for _, port in targets})
                    host, port = next((h, p) for h, p in targets if p == blocked_port)
                    conn = http.client.HTTPConnection(host, port, timeout=5.0)
                    try:
                        conn.request("GET", "/api/status")
                        response = conn.getresponse()
                        body = response.read()
                    finally:
                        conn.close()
                    self.assertEqual(response.status, 200)
                    self.assertIn(b'"clock"', body)
            finally:
                server.app.close()

    def test_bind_targets_parse_host_and_host_port(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            config = support.base_config(tmp, binds=("10.42.0.1", "127.0.0.1:8081"), port=80)
            self.assertEqual(config.bind_targets(), [("10.42.0.1", 80), ("127.0.0.1", 8081)])


if __name__ == "__main__":
    unittest.main()
