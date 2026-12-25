"""Fake PHD2 JSON-RPC + event server for the adp_ekos tests.

Speaks the measured PHD2 2.6 wire protocol: newline-delimited JSON on one TCP connection, requests
``{"jsonrpc":"2.0","id":N,"method":...,"params":{...}}``, events as top-level objects with an
``Event`` key (``Version``/``AppState`` catch-up on connect). Scripted: tests set ``app_state``,
``connected``, ``star_ok``, ``guide_ok``, ``guide_state``, ``guide_delay_s``, ``guide_steps`` and push events.
"""
from __future__ import annotations

import json
import socket
import threading
import time

PROFILES = [{"id": 1, "name": "asi120mm", "selected": True}, {"id": 2, "name": "Simulators"}]


class FakePhd2Server:
    def __init__(self, *, app_state: str = "Stopped", connected: bool = False,
                 profiles=None, pixel_scale=None, star_ok: bool = True, guide_ok: bool = True):
        self.app_state = app_state
        self.connected = connected
        self.profiles = list(PROFILES if profiles is None else profiles)
        self.pixel_scale = pixel_scale
        self.star_ok = star_ok
        self.star_position = {"X": 320.0, "Y": 240.0}
        self.guide_ok = guide_ok
        self.guide_state = "Guiding"             # the state guide leads to ("Calibrating" first)
        self.stopping_states: list[str] = []     # get_app_state answers after stop_capture, in order
        self.guide_delay_s = 0.0                 # hold the guide response, to keep a call in flight
        self.connect_error: str | None = None    # set_connected(True) fails with this message
        self.profile_id = 1
        self.requests: list[dict] = []
        self.guide_steps: list[dict] = []
        self._lock = threading.Lock()
        self._clients: list[socket.socket] = []
        self._listener: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # lifecycle
    def start(self) -> "FakePhd2Server":
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(8)
        self.port = self._listener.getsockname()[1]
        self._thread = threading.Thread(target=self._accept, name="fake-phd2", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._listener is not None:
            try:
                self._listener.close()
            except OSError:
                pass
        with self._lock:
            clients = list(self._clients)
            self._clients.clear()
        for client in clients:
            try:
                client.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc_info):
        self.stop()

    # inspection
    def methods(self) -> list[str]:
        with self._lock:
            return [request["method"] for request in self.requests]

    def call(self, method: str) -> list[dict]:
        with self._lock:
            return [dict(request) for request in self.requests if request["method"] == method]

    # scripting
    def set_app_state(self, state: str) -> None:
        with self._lock:
            self.app_state = state
        self.push_event("AppState", State=state)

    def push_event(self, event: str, **fields) -> None:
        message = {"Event": event, "Timestamp": time.time(), "Host": "fake", "Inst": 1}
        message.update(fields)
        self._broadcast(message)

    def push_guide_step(self, ra: float, dec: float, *, snr: float = 12.0, frame: int | None = None) -> None:
        with self._lock:
            self.guide_steps.append({"ra": ra, "dec": dec})
            frame = len(self.guide_steps) if frame is None else frame
        self.push_event("GuideStep", Frame=frame, Time=time.time(), dx=ra, dy=dec,
                        RADistanceRaw=ra, DECDistanceRaw=dec, RADistanceGuide=ra,
                        DECDistanceGuide=dec, StarMass=1000, SNR=snr, HFD=2.0, AvgDist=1.0)

    # server internals
    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            with self._lock:
                self._clients.append(client)
            threading.Thread(target=self._serve, args=(client,), name="fake-phd2-client",
                             daemon=True).start()

    def _serve(self, client: socket.socket) -> None:
        buffer = b""
        try:
            # catch-up events, as PHD2 sends them on connect
            self._send(client, {"Event": "Version", "Timestamp": time.time(), "Host": "fake", "Inst": 1,
                                "PHDVersion": "2.6.14", "PHDSubver": "", "OverlapSupport": True,
                                "MsgVersion": 2})
            self._send(client, {"Event": "AppState", "Timestamp": time.time(), "Host": "fake", "Inst": 1,
                                "State": self.app_state})
            while not self._stop.is_set():
                data = client.recv(65536)
                if not data:
                    return
                buffer += data
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    line = line.strip()
                    if line:
                        self._request(client, line)
        except OSError:
            pass
        finally:
            with self._lock:
                if client in self._clients:
                    self._clients.remove(client)
            try:
                client.close()
            except OSError:
                pass

    def _request(self, client: socket.socket, line: bytes) -> None:
        try:
            request = json.loads(line.decode("utf-8"))
        except ValueError:
            return
        method = request.get("method")
        params = request.get("params") or {}
        with self._lock:
            self.requests.append({"method": method, "params": params, "id": request.get("id")})
        if method == "get_app_state":
            with self._lock:
                stopping = bool(self.stopping_states) and any(
                    entry["method"] == "stop_capture" for entry in self.requests)
                state = self.stopping_states.pop(0) if stopping else self.app_state
            self._result(client, request, state)
        elif method == "get_connected":
            self._result(client, request, self.connected)
        elif method == "set_connected":
            wanted = bool(params.get("connected"))
            if not wanted and self.app_state in ("Looping", "Guiding", "Calibrating", "LostLock"):
                # PHD2 2.6.14, bench 2026-11-12
                self._error(client, request, 1, "cannot disconnect equipment while capture active")
                return
            if wanted and self.connect_error:
                self._error(client, request, 1, self.connect_error)
                return
            with self._lock:
                self.connected = wanted
            self._result(client, request, 0)
        elif method == "get_profiles":
            self._result(client, request, self.profiles)
        elif method == "set_profile":
            wanted = params.get("id")
            names = {profile["id"]: profile["name"] for profile in self.profiles}
            if wanted in names:
                with self._lock:
                    self.profile_id = wanted
                self._result(client, request, 0)
            else:
                self._error(client, request, 1, f"unknown profile {wanted}")
        elif method == "loop":
            self.set_app_state("Looping")
            self._result(client, request, 0)
        elif method == "stop_capture":
            self.set_app_state("Stopped")
            self.push_event("GuidingStopped")
            self._result(client, request, 0)
        elif method == "find_star":
            if self.star_ok:
                self._result(client, request, self.star_position)
            else:
                self._error(client, request, 1, "could not find star")
        elif method == "guide":
            settle = params.get("settle") or {}
            if not isinstance(settle, dict) or "pixels" not in settle:
                self._error(client, request, -32602, "expected settle object param")
                return
            if self.guide_delay_s:
                time.sleep(self.guide_delay_s)
            if self.guide_ok:
                self.set_app_state(self.guide_state)
                self._result(client, request, 0)
            else:
                self._error(client, request, 1, "guiding failed")
        elif method == "get_pixel_scale":
            self._result(client, request, self.pixel_scale)
        elif method == "set_lock_position":
            self._result(client, request, 0)
        else:
            self._error(client, request, -32601, f"unknown method {method}")

    def _result(self, client: socket.socket, request: dict, result) -> None:
        self._send(client, {"jsonrpc": "2.0", "id": request.get("id"), "result": result})

    def _error(self, client: socket.socket, request: dict, code: int, message: str) -> None:
        self._send(client, {"jsonrpc": "2.0", "id": request.get("id"),
                            "error": {"code": code, "message": message}})

    def _broadcast(self, message: dict) -> None:
        with self._lock:
            clients = list(self._clients)
        for client in clients:
            self._send(client, message)

    @staticmethod
    def _send(client: socket.socket, message: dict) -> None:
        try:
            client.sendall((json.dumps(message) + "\r\n").encode("utf-8"))
        except OSError:
            pass
