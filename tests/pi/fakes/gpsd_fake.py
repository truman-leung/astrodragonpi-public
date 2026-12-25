"""A fake gpsd JSON server for the adp_gps tests (stdlib only).

Speaks the slice of the gpsd protocol the app uses: on connect it reads the ``?WATCH`` line and
streams newline-delimited JSON objects -- a VERSION, then TPV + SKY every ``interval`` seconds --
until the client disconnects or ``stop()``.  ``mode`` drives the TPV: mode 3 carries lat/lon and
``altMSL`` (or ``alt`` when ``alt_key="alt"``; ``alt=None`` sends neither), mode 2 lat/lon only,
mode 0/1 neither.  ``satellites_seen``/``satellites_used`` build the SKY's satellites list, uSat
and nSat; ``with_tpv=False``/``with_sky=False`` omit that object.

Knobs for the app tests:
* ``silent=True``     -- accept the connection and send nothing (the "slow gpsd" case)
* ``interval``        -- seconds between object bursts (0.05 default; the first burst is immediate)
* ``connections``     -- how many clients have connected (the fresh-read test)
"""
from __future__ import annotations

import json
import socket
import threading
import time


class FakeGpsd:
    def __init__(self, *, mode: int = 3, lat: float = 46.123456, lon: float = -74.901234,
                 alt: float | None = 250.0, alt_key: str = "altMSL",
                 satellites_seen: int = 5, satellites_used: int = 3,
                 interval: float = 0.05, silent: bool = False,
                 with_tpv: bool = True, with_sky: bool = True):
        self.mode = int(mode)
        self.lat = lat
        self.lon = lon
        self.alt = alt
        self.alt_key = alt_key
        self.satellites_seen = int(satellites_seen)
        self.satellites_used = int(satellites_used)
        self.interval = float(interval)
        self.silent = bool(silent)
        self.with_tpv = bool(with_tpv)
        self.with_sky = bool(with_sky)
        self.connections = 0
        self.watches: list[str] = []
        self._stop = threading.Event()
        self._clients: list[socket.socket] = []
        self._threads: list[threading.Thread] = []
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(8)
        self._listener.settimeout(0.2)
        self.port = self._listener.getsockname()[1]

    # ---- lifecycle
    def start(self) -> "FakeGpsd":
        self._threads.append(threading.Thread(target=self._accept, name="gpsd-fake", daemon=True))
        self._threads[-1].start()
        return self

    def stop(self) -> None:
        self._stop.set()
        try:
            self._listener.close()
        except OSError:
            pass
        for client in list(self._clients):
            try:
                client.close()
            except OSError:
                pass
        for thread in list(self._threads):
            thread.join(timeout=2.0)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc_info):
        self.stop()

    # ---- protocol
    def tpv(self) -> dict:
        out = {"class": "TPV", "device": "/dev/gps0", "mode": self.mode,
               "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        if self.mode >= 2:
            out.update(lat=self.lat, lon=self.lon)
        if self.mode >= 3:
            if self.alt is not None:
                out[self.alt_key] = self.alt
        return out

    def sky(self) -> dict:
        sats = [{"PRN": index + 1, "used": index < self.satellites_used}
                for index in range(self.satellites_seen)]
        return {"class": "SKY", "device": "/dev/gps0", "satellites": sats,
                "uSat": self.satellites_used, "nSat": self.satellites_seen}

    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                client, _addr = self._listener.accept()
            except OSError:
                return
            self.connections += 1
            self._clients.append(client)
            thread = threading.Thread(target=self._serve, args=(client,), name="gpsd-fake-client",
                                      daemon=True)
            self._threads.append(thread)
            thread.start()

    def _serve(self, client: socket.socket) -> None:
        try:
            client.settimeout(0.25)
            try:
                data = client.recv(4096)
                if data:
                    self.watches.append(data.decode("utf-8", "replace").strip())
            except OSError:
                pass
            if self.silent:
                while not self._stop.wait(0.1):
                    pass
                return
            self._send(client, {"class": "VERSION", "release": "3.25", "proto_major": 3,
                                "proto_minor": 14})
            while not self._stop.is_set():
                if self.with_tpv:
                    self._send(client, self.tpv())
                if self.with_sky:
                    self._send(client, self.sky())
                if self._stop.wait(max(0.0, self.interval)):
                    return
        except OSError:
            pass
        finally:
            try:
                client.close()
            except OSError:
                pass

    def _send(self, client: socket.socket, obj: dict) -> None:
        client.sendall(json.dumps(obj).encode("utf-8") + b"\n")
