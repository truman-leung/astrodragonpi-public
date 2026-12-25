"""A fake INDI server speaking enough of the XML protocol for the app server tests.

It serves the LX200 OnStep properties the monitor reads
(CONNECTION, EQUATORIAL_EOD_COORD, TELESCOPE_TRACK_STATE, TELESCOPE_MOTION_WE,
TELESCOPE_SLEW_RATE, TIME_UTC, GEOGRAPHIC_COORD), records every vector a client sends, and echoes
setSwitchVector/setNumberVector/setTextVector with state Ok so the client's readback is real.

``echo_motion=False`` makes the motion commands land on the mount but never be confirmed (the
stale-readback case); ``getprops_delay_s`` delays the definitions reply on a new connection (a slow
link, for the shutdown-during-a-press tests).

``set_connected(False)`` models the driver losing its controller (the E4 without power): CONNECTION
goes to Disconnect, every other property is deleted (``delProperty``) and a later getProperties
answers with CONNECTION alone. ``hang()`` models the indiserver busy loop seen on 2026-11-12: every
connection stays open, new ones are accepted, and nothing is ever answered again until ``resume()``.
``with_connection=False`` serves a device that has no CONNECTION vector at all (a bare simulator).

``getProperties`` is answered like indiserver: all served devices without ``device``, only that
device (and only ``name`` when given) with it, and nothing at all for a device it does not serve.
``with_camera=True`` adds a camera device (``CAMERA``: CONNECTION + CCD_TEMPERATURE);
``with_mount=False`` leaves the mount out (a camera-only Ekos profile).

``deafen()`` models the 2026-11-13 Pi state (the mount's USB port re-enumerated under its driver):
existing connections keep receiving an unrelated broadcast every ``trickle_s`` (a camera
temperature, a mount ``message`` and a non-CONNECTION mount vector) while no ``getProperties`` and
no command is answered; ``deafen(mount_only=True)`` keeps the server and the camera answering and
only the mount deaf. ``undeafen()`` ends both. ``camera_silent`` makes the camera alone ignore
``getProperties`` (a busy driver) and ``stream_blobs()`` broadcasts camera BLOB vectors (an
exposure stream) to every connection.

``stall()`` models a server that stops *reading*: the open connections (with ``new_too=True`` later
ones as well) stay up, nothing is received from them any more, so a client's socket buffer fills
until ``sendall`` blocks. ``unstall()`` reads on. ``fill_send_buffer(sock)`` brings a client's own
socket to that point.
"""
from __future__ import annotations

import socket
import threading
import time
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

MOUNT = "LX200 OnStep"
CAMERA = "SVBONY CCD SV705C"
MOTION = "TELESCOPE_MOTION_WE"


def fill_send_buffer(sock: socket.socket) -> None:
    """Write blanks (legal between INDI messages) until the stalled peer's buffers are full."""
    before = sock.gettimeout()
    sock.settimeout(0.5)              # longer than one recv of the fake: the stall is in effect
    try:
        while True:
            sock.sendall(b" " * 65536)
    except TimeoutError:
        pass
    finally:
        sock.settimeout(before)


class FakeIndiServer:
    def __init__(self, *, motion_alert: bool = False, echo_motion: bool = True,
                 getprops_delay_s: float = 0.0, with_connection: bool = True,
                 with_mount: bool = True, with_camera: bool = False):
        self.with_connection = bool(with_connection)
        self.with_mount = bool(with_mount)
        self.with_camera = bool(with_camera)
        self.deaf: str | None = None            # None, "all" or "mount" (see deafen())
        self.camera_silent = False              # the camera ignores getProperties (busy)
        self._trickle_stop: threading.Event | None = None
        self._blob_stop: threading.Event | None = None
        self.connected = True                   # the driver's CONNECTION.CONNECT
        self._stalled: set = set()              # connections that are not read any more
        self._stall_new = False
        self.hung = False                       # True: accept and read, never answer
        self.getprops: list[dict] = []          # every getProperties received (device, name)
        self.motion_alert = motion_alert
        self.echo_motion = echo_motion          # False: the driver never confirms a MOTION change
        self.getprops_delay_s = float(getprops_delay_s)   # a slow link (definitions delayed)
        self.ra = 11.606
        self.dec = 90.0
        self.tracking = "On"
        # GEOGRAPHIC_COORD values, initially the balcony the real driver has saved; a setNumberVector
        # updates them, so a later readback sees what was written (the adp_gps site push).
        self.geo = {"LAT": "45.4", "LONG": "-75.7"}
        # Review 2026-11-18 F5: the E4 reads LONG signed (-75.72, as KStars pushes it, measured
        # 2026-11-19) whatever form it was given; signed_longitude=True echoes a 0-360 write signed
        self.signed_longitude = False
        self.motion = {"MOTION_WEST": "Off", "MOTION_EAST": "Off"}
        self.commands: list[dict] = []
        self.blob_modes: list[tuple] = []
        self.connections = 0
        self._lock = threading.RLock()
        self._clients: list[socket.socket] = []
        self._send_locks: dict[int, threading.Lock] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(16)
        self._listener.settimeout(0.2)
        self.port = self._listener.getsockname()[1]

    # lifecycle
    def start(self) -> "FakeIndiServer":
        self._thread = threading.Thread(target=self._accept, name="fake-indi", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self.undeafen()
        self.stop_blobs()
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
    def motion_commands(self) -> list[dict]:
        with self._lock:
            return [dict(command) for command in self.commands if command["name"] == MOTION]

    def last_motion(self) -> dict:
        with self._lock:
            return dict(self.motion)

    def command_names(self) -> list[str]:
        with self._lock:
            return [command["name"] for command in self.commands]

    # test actions
    def set_connected(self, connected: bool) -> None:
        """The driver gains or loses its controller, as a real INDI driver reports it."""
        with self._lock:
            self.connected = bool(connected)
        if connected:
            self._broadcast(self._definitions())
            return
        self._broadcast(self._connection_vector("set"))
        for name in ("EQUATORIAL_EOD_COORD", "TELESCOPE_TRACK_STATE", MOTION,
                     "TELESCOPE_SLEW_RATE", "TIME_UTC", "GEOGRAPHIC_COORD"):
            self._broadcast(f'<delProperty device="{MOUNT}" name="{name}"/>')

    def hang(self) -> None:
        with self._lock:
            self.hung = True

    def resume(self) -> None:
        with self._lock:
            self.hung = False

    def stall(self, *, new_too: bool = False) -> None:
        with self._lock:
            self._stalled = set(self._clients)
            self._stall_new = bool(new_too)

    def unstall(self) -> None:
        with self._lock:
            self._stalled.clear()
            self._stall_new = False

    def deafen(self, *, mount_only: bool = False, trickle_s: float = 0.1) -> None:
        """Stop answering (everything, or the mount alone) while a trickle keeps flowing."""
        with self._lock:
            self.deaf = "mount" if mount_only else "all"
            if self._trickle_stop is not None:
                return
            self._trickle_stop = stop = threading.Event()
        threading.Thread(target=self._trickle, args=(stop, float(trickle_s)), daemon=True).start()

    def undeafen(self) -> None:
        with self._lock:
            self.deaf = None
            stop, self._trickle_stop = self._trickle_stop, None
        if stop is not None:
            stop.set()

    def stream_blobs(self, interval_s: float = 0.1, size: int = 32768) -> None:
        with self._lock:
            if self._blob_stop is not None:
                return
            self._blob_stop = stop = threading.Event()
        threading.Thread(target=self._blobs, args=(stop, float(interval_s), int(size)),
                         daemon=True).start()

    def stop_blobs(self) -> None:
        with self._lock:
            stop, self._blob_stop = self._blob_stop, None
        if stop is not None:
            stop.set()

    def _trickle(self, stop: threading.Event, interval: float) -> None:
        count = 0
        while not stop.wait(interval) and not self._stop.is_set():
            count += 1
            self._broadcast(
                f'<setNumberVector device="{CAMERA}" name="CCD_TEMPERATURE" state="Ok">'
                f'<oneNumber name="CCD_TEMPERATURE_VALUE">{20 + count % 3}</oneNumber>'
                f'</setNumberVector>'
                f'<message device="{MOUNT}" timestamp="2026-11-13T19:04:00" '
                f'message="[ERROR] Failed to read from /dev/ttyUSB0 ({count})"/>'
                f'<setNumberVector device="{MOUNT}" name="TELESCOPE_INFO" state="Alert">'
                f'<oneNumber name="TELESCOPE_APERTURE">200</oneNumber></setNumberVector>',
                force=True)

    def _blobs(self, stop: threading.Event, interval: float, size: int) -> None:
        payload = "A" * (4 * ((size + 2) // 3))     # valid base64 for `size` zero bytes
        while not stop.wait(interval) and not self._stop.is_set():
            self._broadcast(f'<setBLOBVector device="{CAMERA}" name="CCD1" state="Ok">'
                            f'<oneBLOB name="CCD1" size="{size}" format=".fits">{payload}</oneBLOB>'
                            f'</setBLOBVector>')

    def set_motion(self, west: str, east: str) -> None:
        with self._lock:
            self.motion = {"MOTION_WEST": west, "MOTION_EAST": east}
        self._broadcast(self._motion_vector("set"))

    # implementation
    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                client, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._lock:
                self.connections += 1
                self._clients.append(client)
                if self._stall_new:
                    self._stalled.add(client)
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _serve(self, client: socket.socket) -> None:
        parser = ET.XMLPullParser(events=("start", "end"))
        parser.feed(b"<indistream>")
        root = None
        depth = 0
        client.settimeout(0.2)
        try:
            while not self._stop.is_set():
                if client in self._stalled:
                    time.sleep(0.02)
                    continue
                try:
                    data = client.recv(65536)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not data:
                    break
                parser.feed(data)
                for event, element in parser.read_events():
                    if event == "start":
                        if root is None:
                            root = element
                        depth += 1
                        continue
                    depth -= 1
                    if depth == 1 and root is not None:
                        self._handle(client, element)
                        root.remove(element)
        except (OSError, ET.ParseError):
            pass
        finally:
            with self._lock:
                if client in self._clients:
                    self._clients.remove(client)
            try:
                client.close()
            except OSError:
                pass

    def _handle(self, client: socket.socket, element) -> None:
        tag = element.tag
        with self._lock:
            if self.hung or self.deaf == "all":
                return                # the busy loop: bytes are read, nothing is ever answered
            deaf_mount = self.deaf == "mount"
        if tag == "getProperties":
            device, name = element.get("device"), element.get("name")
            with self._lock:
                self.getprops.append({"device": device, "name": name})
            if self.getprops_delay_s > 0:
                time.sleep(self.getprops_delay_s)
            parts = []
            if device in (None, MOUNT) and self.with_mount and not deaf_mount:
                parts.append(self._definitions(name))
            if device in (None, CAMERA) and self.with_camera and not self.camera_silent:
                parts.append(self._camera_definitions(name))
            if parts:
                self._send(client, "".join(parts))
            return
        if tag == "enableBLOB":
            with self._lock:
                self.blob_modes.append((element.get("device"), (element.text or "").strip()))
            return
        if tag in ("newSwitchVector", "newNumberVector", "newTextVector"):
            kind = tag[3:-6]
            device, name = element.get("device"), element.get("name")
            values = {child.get("name"): (child.text or "").strip() for child in element}
            with self._lock:
                self.commands.append({"device": device, "name": name, "values": values})
                if device == MOUNT and deaf_mount:
                    return        # the deaf mount driver: no echo
                if not self.connected:
                    return        # the property does not exist on a disconnected driver: no echo
                if name == MOTION:
                    for key in ("MOTION_WEST", "MOTION_EAST"):
                        if key in values:
                            self.motion[key] = values[key]
                if name == "GEOGRAPHIC_COORD":
                    for key in ("LAT", "LONG", "ELEV"):
                        if key in values:
                            self.geo[key] = values[key]
                    if self.signed_longitude and "LONG" in values:
                        lon = float(values["LONG"])
                        self.geo["LONG"] = f"{lon - 360.0 if lon > 180.0 else lon:g}"
            state = "Alert" if (name == MOTION and self.motion_alert) else "Ok"
            if name == MOTION and not self.echo_motion and state == "Ok":
                return            # the mount moved but the driver sent no confirmation
            child_tag = {"Switch": "oneSwitch", "Number": "oneNumber", "Text": "oneText"}[kind]
            if name == "GEOGRAPHIC_COORD":
                with self._lock:
                    values = dict(self.geo)         # the driver echoes what it stored (F5)
            children = "".join(
                f'<{child_tag} name="{escape(str(key))}">{escape(str(value))}</{child_tag}>'
                for key, value in values.items())
            text = (f'<set{kind}Vector device="{escape(device or "")}" '
                    f'name="{escape(name or "")}" state="{state}">{children}</set{kind}Vector>')
            self._send(client, text)
            if name == "GEOGRAPHIC_COORD":
                # A real indiserver broadcasts a property change: every client (the app's monitor
                # included) sees the new site, so status.site.mount_match follows the app's write.
                self._broadcast(text)

    def _connection_vector(self, prefix: str) -> str:
        with self._lock:
            connected = self.connected
        tag = "defSwitch" if prefix == "def" else "oneSwitch"
        return (f'<{prefix}SwitchVector device="{MOUNT}" name="CONNECTION" '
                f'state="{"Ok" if connected else "Alert"}">'
                f'<{tag} name="CONNECT">{"On" if connected else "Off"}</{tag}>'
                f'<{tag} name="DISCONNECT">{"Off" if connected else "On"}</{tag}>'
                f'</{prefix}SwitchVector>')

    def _camera_definitions(self, name: str | None = None) -> str:
        connection = (f'<defSwitchVector device="{CAMERA}" name="CONNECTION" state="Ok">'
                      f'<defSwitch name="CONNECT">On</defSwitch>'
                      f'<defSwitch name="DISCONNECT">Off</defSwitch></defSwitchVector>')
        if name == "CONNECTION":
            return connection
        if name is not None:
            return ""
        return (connection
                + f'<defNumberVector device="{CAMERA}" name="CCD_TEMPERATURE" state="Ok">'
                  f'<defNumber name="CCD_TEMPERATURE_VALUE">20</defNumber></defNumberVector>')

    def _definitions(self, name: str | None = None) -> str:
        if name == "CONNECTION":
            # the monitor's ping: that one vector (none for a device without CONNECTION)
            return self._connection_vector("def") if self.with_connection else ""
        with self._lock:
            motion = dict(self.motion)
            tracking = self.tracking
            ra, dec = self.ra, self.dec
            connected = self.connected
        connection = self._connection_vector("def") if self.with_connection else ""
        if not connected:
            return connection         # a driver without its port keeps CONNECTION alone
        rates = "".join(f'<defSwitch name="{index}">{"On" if index == 5 else "Off"}</defSwitch>'
                        for index in range(1, 10))
        return (
            f'{connection}'
            f'<defNumberVector device="{MOUNT}" name="EQUATORIAL_EOD_COORD" state="Ok">'
            f'<defNumber name="RA">{ra:.6f}</defNumber>'
            f'<defNumber name="DEC">{dec:.6f}</defNumber></defNumberVector>'
            f'<defSwitchVector device="{MOUNT}" name="TELESCOPE_TRACK_STATE" state="Ok">'
            f'<defSwitch name="TRACK_ON">{"On" if tracking == "On" else "Off"}</defSwitch>'
            f'<defSwitch name="TRACK_OFF">{"Off" if tracking == "On" else "On"}</defSwitch></defSwitchVector>'
            f'<defSwitchVector device="{MOUNT}" name="{MOTION}" state="Ok">'
            f'<defSwitch name="MOTION_WEST">{motion["MOTION_WEST"]}</defSwitch>'
            f'<defSwitch name="MOTION_EAST">{motion["MOTION_EAST"]}</defSwitch></defSwitchVector>'
            f'<defSwitchVector device="{MOUNT}" name="TELESCOPE_SLEW_RATE" state="Ok">{rates}'
            f'</defSwitchVector>'
            f'<defNumberVector device="{MOUNT}" name="TIME_UTC" state="Ok">'
            f'<defNumber name="UTC">0</defNumber><defNumber name="OFFSET">0</defNumber></defNumberVector>'
            f'<defNumberVector device="{MOUNT}" name="GEOGRAPHIC_COORD" state="Ok">'
            f'<defNumber name="LAT">{self.geo["LAT"]}</defNumber>'
            f'<defNumber name="LONG">{self.geo["LONG"]}</defNumber>'
            f'</defNumberVector>'
        )

    def _motion_vector(self, prefix: str) -> str:
        with self._lock:
            motion = dict(self.motion)
        return (f'<{prefix}SwitchVector device="{MOUNT}" name="{MOTION}" state="Ok">'
                f'<oneSwitch name="MOTION_WEST">{motion["MOTION_WEST"]}</oneSwitch>'
                f'<oneSwitch name="MOTION_EAST">{motion["MOTION_EAST"]}</oneSwitch>'
                f'</{prefix}SwitchVector>')

    def _broadcast(self, xml: str, *, force: bool = False) -> None:
        with self._lock:
            if (self.hung or self.deaf == "all") and not force:
                return
            clients = list(self._clients)
        for client in clients:
            self._send(client, xml)

    def _send(self, client: socket.socket, xml: str) -> None:
        # one writer at a time per socket: a reply must never land inside a broadcast BLOB
        with self._lock:
            lock = self._send_locks.setdefault(client.fileno(), threading.Lock())
        with lock:
            try:
                client.sendall(xml.encode("utf-8"))
            except OSError:
                pass
