"""Fake Ekos MCP HTTP server for the adp_ekos tests (made-up tokens only, never the real ones).

Speaks the measured KStars protocol: JSON-RPC 2.0 over POST /mcp, ``Authorization: Bearer``,
``initialize`` then ``tools/call``, one HTTP connection per call. Records every request (tool,
arguments, token, client port) so tests can assert the allowlist, token choice and reconnection.
"""
from __future__ import annotations

import json
import socketserver
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

READ_TOKEN = "fake-read-only-token-0001"
FULL_TOKEN = "fake-full-token-0002"


class _FastHTTPServer(ThreadingHTTPServer):
    """HTTPServer.server_bind calls socket.getfqdn(), which costs a DNS timeout on some hosts."""

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port


class FakeMcpServer:
    """A local MCP server with two tokens; state is mutable between calls."""

    def __init__(self, *, read_token: str = READ_TOKEN, full_token: str = FULL_TOKEN):
        self.read_token = read_token
        self.full_token = full_token
        self.requests: list[dict] = []
        self.initialize_count = 0
        self.ekos_status = {"profile": "ADP Platform", "indi": "Connected", "ekos": "Success",
                            "devices": ["LX200 OnStep", "SVBONY CCD SV705C"]}
        self.mount = {"ra": 11.606, "dec": 90.0, "alt": 45.4, "az": 0.0, "ha": -0.5,
                      "pierSide": "East", "parkStatus": "Unparked", "status": "Tracking"}
        self.image_info = {"filename": "/tmp/ekos/light_001.fits", "hfr": 2.3, "starCount": 42}
        self.catalog = {"query": None}
        self.sync_applied = True          # False: reply success without moving the mount
        self.token_status = 200           # set 401 to simulate a changed token
        self._lock = threading.Lock()
        self._connection_seq = 0
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._url: str | None = None

    # lifecycle
    def start(self) -> "FakeMcpServer":
        server = self
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = "fake-kstars-mcp"

            def setup(self):
                super().setup()
                with outer._lock:
                    outer._connection_seq += 1
                    self._conn_seq = outer._connection_seq

            def log_message(self, fmt, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except ValueError:
                    self._reply(400, {"error": "bad json"})
                    return
                token = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
                if outer.token_status == 401:
                    with outer._lock:
                        outer.requests.append({"id": payload.get("id"), "method": payload.get("method"),
                                               "port": self._conn_seq, "token": token,
                                               "tool": None, "args": None})
                    self._reply(401, {"error": "unauthorized"})
                    return
                response = outer._handle(payload, token, self._conn_seq)
                self._reply(200, response)

            def _reply(self, status: int, body: dict):
                data = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._server = _FastHTTPServer(("127.0.0.1", 0), Handler)
        self._url = f"http://127.0.0.1:{self._server.server_address[1]}/mcp"
        self._thread = threading.Thread(target=self._server.serve_forever, name="fake-mcp", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self._server = None
        self._thread = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc_info):
        self.stop()

    @property
    def port(self) -> int:
        return self._server.server_address[1]

    def url(self) -> str:
        """Stable across stop(): tests keep the address to prove the client fails cleanly."""
        if self._url is None:
            raise RuntimeError("the fake MCP server was never started")
        return self._url

    # inspection
    def calls(self, tool: str | None = None) -> list[dict]:
        with self._lock:
            return [dict(request) for request in self.requests
                    if tool is None or request.get("tool") == tool]

    def connection_ports(self) -> list[int]:
        """One entry per request: the fake's per-connection sequence number."""
        with self._lock:
            return [request["port"] for request in self.requests]

    # protocol
    def _handle(self, payload: dict, token: str, port: int) -> dict:
        request_id = payload.get("id")
        method = payload.get("method")
        with self._lock:
            self.requests.append({"id": request_id, "method": method, "port": port, "token": token,
                                  "tool": (payload.get("params") or {}).get("name") if method == "tools/call" else None,
                                  "args": (payload.get("params") or {}).get("arguments") if method == "tools/call" else None})
        if method == "initialize":
            self.initialize_count += 1
            return {"jsonrpc": "2.0", "id": request_id, "result": {
                "capabilities": {"tools": {}}, "protocolVersion": "2025-03-26",
                "serverInfo": {"name": "kstars-mcp", "version": "1.0.0"}}}
        if method != "tools/call":
            return {"jsonrpc": "2.0", "id": request_id,
                    "error": {"code": -32601, "message": f"unknown method {method}"}}
        params = payload.get("params") or {}
        tool = params.get("name")
        args = params.get("arguments") or {}
        if tool == "mount_sync" and token != self.full_token:
            return {"jsonrpc": "2.0", "id": request_id,
                    "error": {"code": 1, "message": "the read-only token cannot sync"}}
        if token not in (self.read_token, self.full_token):
            return {"jsonrpc": "2.0", "id": request_id,
                    "error": {"code": -32001, "message": "unauthorized"}}
        result = self._tool(tool, args)
        if result is None:
            return {"jsonrpc": "2.0", "id": request_id,
                    "error": {"code": -32602, "message": f"unknown tool {tool}"}}
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def _tool(self, tool: str, args: dict) -> dict | None:
        if tool == "ekos_status":
            return _text(self.ekos_status)
        if tool == "mount_coords":
            return _text(dict(self.mount))
        if tool == "mount_sync":
            if self.sync_applied:
                with self._lock:
                    self.mount["ra"] = float(args.get("ra"))
                    self.mount["dec"] = float(args.get("dec"))
            return _text({"success": True})
        if tool == "image_last_info":
            return _text(dict(self.image_info))
        if tool == "catalog_search":
            self.catalog["query"] = args.get("query")
            return _text({"results": [{"name": args.get("query"), "type": "galaxy"}]})
        return None


def _text(obj: dict) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(obj)}], "isError": False}
