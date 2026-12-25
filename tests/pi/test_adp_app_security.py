"""B5: Host allowlist on every request, Origin allowlist and the response security headers."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.pi import support
from tests.pi.fakes import fake_tools

CSP = ("default-src 'self'; img-src 'self' blob: data:; "
       "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
ALLOWED_NAMES = ("127.0.0.1", "localhost", "10.42.0.1", "astrodragonpi",
                 "astrodragonpi.local", "astroarch.local")


class HostAllowlistTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        static = self.tmp / "static"
        static.mkdir(parents=True, exist_ok=True)
        (static / "index.html").write_text("<!doctype html><title>ADP</title>", encoding="utf-8")
        fake_tools.install(self.tmp / "bin")
        self.server = support.Server(self.tmp)
        self.port = 0

    def tearDown(self):
        self.server.app.close()
        self._tmp.cleanup()

    def test_every_own_name_is_served_with_or_without_a_port(self):
        with self.server:
            _, self.port = self.server.app.addresses()[0]
            for name in ALLOWED_NAMES:
                for value in (name, f"{name}:{self.port}", f"{name}:80"):
                    with self.subTest(host=value):
                        status, body, _, _ = self.server.request(
                            "GET", "/api/status", host_header=value)
                        self.assertEqual(status, 200, body)
                        self.assertIn("clock", body)

    def test_foreign_host_is_refused_on_api_and_static(self):
        with self.server:
            _, self.port = self.server.app.addresses()[0]
            for value in ("evil.example", "evil.example:80", "astrodragonpi.local.evil.example",
                          "127.0.0.2", "10.42.0.1:1", "localhost:443"):
                with self.subTest(host=value):
                    status, body, _, _ = self.server.request(
                        "GET", "/api/status", host_header=value)
                    self.assertEqual(status, 421, body)
                    self.assertEqual(body["error"]["code"], "bad_host")
            status, body, _, _ = self.server.request("GET", "/", host_header="evil.example")
            self.assertEqual(status, 421)
            self.assertEqual(body["error"]["code"], "bad_host")

    def test_missing_host_is_refused(self):
        with self.server:
            status, body, _, _ = self.server.request("GET", "/api/status", send_host=False)
            self.assertEqual(status, 421)
            self.assertEqual(body["error"]["code"], "bad_host")
            status, body, _, _ = self.server.request("GET", "/api/status", host_header="")
            self.assertEqual(status, 421)
            self.assertEqual(body["error"]["code"], "bad_host")

    def test_post_with_a_foreign_host_is_refused_before_the_origin_check(self):
        with self.server:
            status, body, _, _ = self.server.request(
                "POST", "/api/preflight", {}, host_header="evil.example",
                origin="http://evil.example")
            self.assertEqual(status, 421)
            self.assertEqual(body["error"]["code"], "bad_host")

    def test_put_and_delete_also_check_the_host(self):
        with self.server:
            status, body, _, _ = self.server.request(
                "PUT", "/api/status", host_header="evil.example")
            self.assertEqual(status, 421)
            self.assertEqual(body["error"]["code"], "bad_host")
            status, body, _, _ = self.server.request("PUT", "/api/status")
            self.assertEqual(status, 405)
            self.assertEqual(body["error"]["code"], "method_not_allowed")


class OriginAllowlistTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.server = support.Server(self.tmp)
        self.port = 0

    def tearDown(self):
        self.server.app.close()
        self._tmp.cleanup()

    def _stop(self, **kwargs):
        return self.server.request("POST", "/api/stop", **kwargs)[0:2]

    def test_foreign_origin_is_refused(self):
        with self.server:
            for origin in ("http://evil.example", "http://127.0.0.1:1", "null", "x"):
                with self.subTest(origin=origin):
                    status, body = self._stop(origin=origin)
                    self.assertEqual(status, 403)
                    self.assertEqual(body["error"]["code"], "forbidden_origin")

    def test_origin_is_checked_against_the_allowlist_not_the_host(self):
        with self.server:
            _, self.port = self.server.app.addresses()[0]
            # an allowed Origin is accepted even when Host names a different own address
            status, body = self._stop(host_header=f"localhost:{self.port}",
                                      origin=f"http://127.0.0.1:{self.port}")
            self.assertEqual(status, 503, body)          # INDI is not running; the Origin passed
            self.assertEqual(body["error"]["code"], "indi_unreachable")
            # both Host and Origin foreign: the Host is refused first
            status, body = self._stop(host_header="evil.example", origin="http://evil.example")
            self.assertEqual(status, 421)
            self.assertEqual(body["error"]["code"], "bad_host")

    def test_get_needs_no_origin(self):
        with self.server:
            status, body, _, _ = self.server.request("GET", "/api/status")
            self.assertEqual(status, 200)


class HostsConfigTests(unittest.TestCase):
    def test_adp_app_hosts_override(self):
        config = support.adp_app.Config.from_env({"ADP_APP_HOSTS": "myhost, Other.Example"})
        self.assertEqual(config.hosts, ("myhost", "other.example"))
        config = support.adp_app.Config.from_env({"ADP_APP_HOSTS": ""})
        self.assertEqual(config.hosts, support.adp_app.DEFAULT_HOSTS)

    def test_override_is_used_by_the_request_check(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            server = support.Server(Path(tmp_name), hosts=("adp.local",))
            try:
                with server:
                    status, body, _, _ = server.request("GET", "/api/status",
                                                        host_header="127.0.0.1")
                    self.assertEqual(status, 421)
                    self.assertEqual(body["error"]["code"], "bad_host")
                    _, port = server.app.addresses()[0]
                    status, body, _, _ = server.request("GET", "/api/status",
                                                        host_header=f"adp.local:{port}")
                    self.assertEqual(status, 200)
            finally:
                server.app.close()


class SecurityHeaderTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        static = self.tmp / "static"
        static.mkdir(parents=True, exist_ok=True)
        (static / "index.html").write_text("<!doctype html><title>ADP</title>", encoding="utf-8")
        (static / "app.js").write_text("console.log('adp');", encoding="utf-8")
        fake_tools.install(self.tmp / "bin")
        self.server = support.Server(self.tmp)

    def tearDown(self):
        self.server.app.close()
        self._tmp.cleanup()

    def assert_security_headers(self, headers):
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(headers.get("Content-Security-Policy"), CSP)
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_json_static_error_403_and_421_responses(self):
        with self.server:
            for method, path, kwargs in (
                    ("GET", "/api/status", {}),
                    ("GET", "/", {}),
                    ("GET", "/app.js", {}),
                    ("HEAD", "/", {}),
                    ("GET", "/missing.png", {}),
                    ("POST", "/api/stop", {"origin": "http://evil.example"}),
                    ("GET", "/api/status", {"host_header": "evil.example"})):
                with self.subTest(method=method, path=path, kwargs=kwargs):
                    _, _, _, headers = self.server.request(method, path, **kwargs)
                    self.assert_security_headers(headers)

    def test_unsupported_verb_gets_the_safety_headers_and_the_host_check(self):
        with self.server:
            status, _, _, headers = self.server.request("OPTIONS", "/api/status")
            self.assertEqual(status, 501)
            self.assert_security_headers(headers)
            status, body, _, _ = self.server.request("OPTIONS", "/api/status",
                                                     host_header="evil.example")
            self.assertEqual(status, 421)
            self.assertEqual(body["error"]["code"], "bad_host")

    def test_sse_stream_headers(self):
        with self.server:
            conn, response = self.server.open_sse(timeout=5.0)
            try:
                headers = dict(response.getheaders())
            finally:
                response.close()
                conn.close()
            self.assert_security_headers(headers)
            self.assertTrue(headers["Content-Type"].startswith("text/event-stream"))


if __name__ == "__main__":
    unittest.main()