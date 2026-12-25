"""A fake INDI mount server for the adp_mount tests (holds, pulses, closed-loop presses, refusals).

Speaks enough of the XML protocol for adp_mount and the core's IndiMonitor: serves the LX200 OnStep
properties (CONNECTION, EQUATORIAL_EOD_COORD, TELESCOPE_TRACK_STATE, "OnStep Status" with its
Tracking/Error texts, TELESCOPE_MOTION_WE, TELESCOPE_SLEW_RATE, TIME_UTC, GEOGRAPHIC_COORD,
TELESCOPE_TIMED_GUIDE_WE, GUIDE_RATE), moves RA
while MOTION_WEST/EAST is On, applies TELESCOPE_TIMED_GUIDE_WE pulses at the guide rate with the
driver's own W-first element dispatch (a half-written pulse command can misfire; see
``_apply_pulse``), records
every command with a monotonic timestamp, and can refuse motion/pulse commands with state Alert.

The switch vectors libindi declares ``OneOfMany`` (``TELESCOPE_TRACK_STATE``, ``ON_COORD_SET`` and
``CONNECTION``) are enforced the way the driver enforces them: libindi counts the switches *in the
message*, so a write that names no switch On is answered Alert with the driver's own text
("invalid state switch for property Tracking (TELESCOPE_TRACK_STATE). No switch is on."; measured on
the E4, soak 2 2026-11-18) and the vector stays where it was.  A tracking Off that writes only
``TRACK_ON=Off`` therefore fails here exactly as it failed on the mount.

It also models the F7 reconnect: ``CONNECTION`` Disconnect deletes every other property of the
device (as INDI's DefaultDevice does when the port closes) and Connect republishes the whole
``def*`` table, so a test can watch the app's monitor lose and regain the mount.  ``connect_refused``
answers Alert to the Connect, ``connect_silent`` never answers it, and ``reset_time_on_connect``
clears TIME_UTC/GEOGRAPHIC_COORD on Connect (the E4 that came up with the port reads 2000-01-02, so
``pulse_ready`` goes false again).  ``start_disconnected`` starts where the 2026-11-12 bench found
the driver after the E4 lost power: CONNECTION reads Disconnect in state **Alert** (an earlier
connect failed) and it is the only property; a refused Connect answers with that same vector
(``CONNECT`` Off, state Alert) and the message in ``connect_message``, as libindi does.
"""
from __future__ import annotations

import socket
import threading
import time
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

MOUNT = "LX200 OnStep"
MOTION = "TELESCOPE_MOTION_WE"
TIMED_GUIDE = "TELESCOPE_TIMED_GUIDE_WE"
ABORT = "TELESCOPE_ABORT_MOTION"
CONNECTION = "CONNECTION"
TRACK = "TELESCOPE_TRACK_STATE"
STATUS = "OnStep Status"
RA_PROP = "EQUATORIAL_EOD_COORD"
TIME_LST = "TIME_LST"
SYNC_LIMITS_TEXT = ("[ERROR] OnStep slew/syncError: Outside limits: Max/Min Dec, Under Pole Limit, "
                    "Meridian Limit, Sync attempted to wrong pier side")
ON_COORD_SET = "ON_COORD_SET"
SIDEREAL_ARCSEC_S = 15.041
RA_ARCSEC_PER_HOUR = 15.0 * 3600.0

PUSHED_UTC = "2026-11-08T02:30:55"
PUSHED_SITE = {"LAT": "45.42", "LONG": "-75.72", "ELEV": "75.0"}
LIMIT_ERROR = "Under Pole Limit Exceeded"

# The OneOfMany switch vectors of the LX200 OnStep driver, with the labels libindi prints in its
# refusals ("Tracking" is measured: the E4 answered exactly that text on 2026-11-18).
ONE_OF_MANY = {CONNECTION: "Connection", TRACK: "Tracking", ON_COORD_SET: "On Coord Set"}


def one_of_many_refusal(name: str, values: dict) -> str | None:
    """The driver's refusal text for a switch write that breaks the OneOfMany rule, else None.

    libindi checks the switches *in the message* (not the driver's merged state): TRACK_ON=Off alone
    names no switch On, so the E4 refused it with "invalid state switch for property Tracking
    (TELESCOPE_TRACK_STATE). No switch is on." and left TRACK_ON On (soak 2, 2026-11-18) -- Off has
    to send the whole vector.  TRACK_ON=On alone was accepted for the same reason.
    """
    label = ONE_OF_MANY.get(name)
    if label is None:
        return None
    on = [key for key, value in values.items() if value == "On"]
    if len(on) > 1:
        return f"Property {label} ({name}) requested to set more than one switch on"
    if not on:
        return f"invalid state switch for property {label} ({name}). No switch is on."
    return None


class FakeMountServer:
    def __init__(self, *, press_rate_arcsec_s: float = 120.0, motion_alert: bool = False,
                 pulse_alert: bool = False, guide_rate_we: float = 0.5,
                 getprops_delay_s: float = 0.0, switch_delay_s: float = 0.0,
                 abort_motion: bool = False, trip_after_arcsec: float | None = None,
                 trip_error: str = LIMIT_ERROR, connect_refused: bool = False,
                 connect_silent: bool = False, reset_time_on_connect: bool = False,
                 start_disconnected: bool = False, tracking_alert: bool = False,
                 time_lst: float | None = 12.0, pole_limit: bool = False,
                 coord_set_alert: bool = False, sync_clears_error: bool = True,
                 late_defs_s: float = 0.0, sync_refused: bool = False,
                 pole_flip: bool = False, pole_flip_delay_s: float = 1.0,
                 power_on_ra: float | None = None, power_on_ra_delay_s: float = 0.5,
                 connect_message: str = "Failed to connect to port (/dev/onstep). "
                                        "Error: Port failure Error: No such file or directory."):
        self.press_rate_arcsec_s = float(press_rate_arcsec_s)
        self.motion_alert = motion_alert
        self.pulse_alert = pulse_alert
        self.guide_rate_we = float(guide_rate_we)
        # response delays: exercise tests that race a stop against a slow link open (B2/B3/B4)
        self.getprops_delay_s = float(getprops_delay_s)
        self.switch_delay_s = float(switch_delay_s)
        self.abort_motion = bool(abort_motion)
        # F7: the driver's CONNECTION vector (Disconnect deletes the rest of the table, Connect
        # republishes it) and the three ways a reconnect can fail or come back half-ready
        self.connect_refused = bool(connect_refused)
        self.connect_silent = bool(connect_silent)
        self.reset_time_on_connect = bool(reset_time_on_connect)
        # B7: the E4 trips "Under Pole Limit Exceeded" when a press carries it past the limit; the
        # drive then refuses further west motion, tracking drops, and the RA readback drifts (both
        # modeled in _tick).
        self.trip_after_arcsec = None if trip_after_arcsec is None else float(trip_after_arcsec)
        self.trip_error = str(trip_error)
        # Tracking On/Off and Reset mount position (owner request 2026-11-18):
        #   tracking_alert  -- refuse a TELESCOPE_TRACK_STATE write with state Alert
        #   pole_limit      -- start in the fault state: error set, tracking Off; TRACK_ON=On is
        #                      refused (Alert) until an ON_COORD_SET SYNC write clears the error
        #   time_lst        -- TIME_LST.LST in hours (None: the driver publishes no TIME_LST)
        #   sync_clears_error -- the 2026-11-09 bench event: a sync cleared the pole-limit error
        self.tracking_alert = bool(tracking_alert)
        self.time_lst = None if time_lst is None else float(time_lst) % 24.0
        self.coord_set_alert = bool(coord_set_alert)
        self.sync_clears_error = bool(sync_clears_error)
        # Review 2026-11-18 F2: the E4's indi_lx200_OnStep defines its 83 properties in order --
        # ON_COORD_SET #14, EQUATORIAL_EOD_COORD #15, TELESCOPE_TRACK_STATE #18,
        # TELESCOPE_MOTION_WE #22, GEOGRAPHIC_COORD #28, OnStep Status #55 (measured 2026-11-19)
        # -- so a client that stops reading at the motion vector has no site or status yet.
        # late_defs_s > 0 answers getProperties in two parts: the late part (site, status,
        # TIME_LST) follows after this delay, from a timer so the client's writes still flow.
        self.late_defs_s = float(late_defs_s)
        # The E4's refusal of a sync, as it answered 5/5 on 2026-11-19 (pier side West, a reset to
        # RA = LST): the specific reason in a message first, then the generic one on the vector
        self.sync_refused = bool(sync_refused)
        # B29 (the E4, 2026-11-19, 5/5): after every accepted sync at Dec 90 the driver echoes the
        # synced RA, then the readback settles 12 h away and stays there, with no error.  The delay
        # is one driver poll; 0 models a flip so fast that no client ever reads the echo.
        self.pole_flip = bool(pole_flip)
        self.pole_flip_delay_s = float(pole_flip_delay_s)
        # An E4 that lost power comes back at another RA.  Assumed, not measured: the Connect
        # first republishes the driver's old value and the controller's own follows at a poll.
        self.power_on_ra = None if power_on_ra is None else float(power_on_ra) % 24.0
        self.power_on_ra_delay_s = float(power_on_ra_delay_s)
        self.abort = {"ABORT": "Off"}
        self.ra = 11.606
        self.dec = 90.0
        self.tracking = "On"
        self.error_text = "None"
        self.coord_set = {"TRACK": "On", "SLEW": "Off", "SYNC": "Off"}
        self._sync_pending = False
        self.syncs: list[dict] = []
        if pole_limit:
            self.error_text = str(trip_error)
            self.tracking = "Off"
        self.motion = {"MOTION_WEST": "Off", "MOTION_EAST": "Off"}
        self.slew_element = 5
        self.time_utc = PUSHED_UTC
        self.site = dict(PUSHED_SITE)
        self.guide_we = {"TIMED_GUIDE_W": "0", "TIMED_GUIDE_E": "0"}
        self.connection = {"CONNECT": "On", "DISCONNECT": "Off"}
        self.connect_count = 0
        self.connection_state = "Ok"
        self.connect_message = str(connect_message)
        if start_disconnected:
            self.connection = {"CONNECT": "Off", "DISCONNECT": "On"}
            self.connection_state = "Alert"
        self.disconnect_count = 0
        self.commands: list[dict] = []
        self.pulses: list[dict] = []
        self.blob_modes: list[tuple] = []
        self.connections = 0
        self._press_from: float | None = None
        # "seen" counters: how many requests were RECEIVED (before any delay); race tests wait on
        # them to be sure a slow open/echo is in flight before sending a stop
        self.getprops_seen = 0
        self.motion_seen = 0
        self.pulse_seen = 0
        self._lock = threading.RLock()
        self._clients: list[socket.socket] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._ticker: threading.Thread | None = None
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(16)
        self._listener.settimeout(0.2)
        self.port = self._listener.getsockname()[1]

    # lifecycle
    def start(self) -> "FakeMountServer":
        self._thread = threading.Thread(target=self._accept, name="fake-mount", daemon=True)
        self._thread.start()
        self._ticker = threading.Thread(target=self._tick, name="fake-mount-tick", daemon=True)
        self._ticker.start()
        return self

    def stop(self) -> None:
        self._stop.set()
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
        for thread in (self._thread, self._ticker):
            if thread is not None:
                thread.join(timeout=2.0)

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

    def pulse_commands(self) -> list[dict]:
        with self._lock:
            return [dict(command) for command in self.commands if command["name"] == TIMED_GUIDE]

    def connection_commands(self) -> list[dict]:
        """CONNECTION vectors received, in order (F7: Disconnect then Connect)."""
        with self._lock:
            return [dict(command) for command in self.commands if command["name"] == CONNECTION]

    def last_connection(self) -> dict:
        with self._lock:
            return dict(self.connection)

    def abort_commands(self) -> list[dict]:
        with self._lock:
            return [dict(command) for command in self.commands if command["name"] == ABORT]

    def off_after(self, moment: float) -> list[dict]:
        """MOTION_WEST/EAST=Off commands received after ``moment`` (monotonic)."""
        with self._lock:
            return [dict(command) for command in self.commands
                    if command["name"] == MOTION and command["t"] > moment
                    and command["values"].get("MOTION_WEST", "Off") == "Off"
                    and command["values"].get("MOTION_EAST", "Off") == "Off"]

    def tracking_commands(self) -> list[dict]:
        """TELESCOPE_TRACK_STATE vectors received, in order (tracking On/Off route)."""
        with self._lock:
            return [dict(command) for command in self.commands if command["name"] == TRACK]

    def coord_set_commands(self) -> list[dict]:
        """ON_COORD_SET vectors received, in order (Reset mount position arms SYNC this way)."""
        with self._lock:
            return [dict(command) for command in self.commands if command["name"] == ON_COORD_SET]

    def ra_h(self) -> float:
        with self._lock:
            return self.ra

    # test actions
    def set_motion(self, west: str, east: str) -> None:
        with self._lock:
            self.motion = {"MOTION_WEST": west, "MOTION_EAST": east}
        self._broadcast(self._motion_vector("set"))

    def set_ra(self, ra: float) -> None:
        with self._lock:
            self.ra = ra % 24.0
        self._broadcast(self._ra_vector("set"))

    def _set_ra_later(self, ra: float, delay_s: float) -> None:
        """The readback jumps to ``ra`` at a later driver poll (at once for a delay of 0)."""
        if delay_s <= 0:
            with self._lock:
                self.ra = ra % 24.0
            return
        timer = threading.Timer(delay_s, self.set_ra, (ra,))
        timer.daemon = True
        timer.start()

    def set_pulse_ready(self, ready: bool) -> None:
        """Simulate Ekos not having pushed time/site yet (the E4 reads 2000-01-02)."""
        if ready:
            self.time_utc, self.site = PUSHED_UTC, dict(PUSHED_SITE)
        else:
            self.time_utc, self.site = "0", {"LAT": "0", "LONG": "0", "ELEV": "0"}
        self._broadcast(self._time_vector("set"))
        self._broadcast(self._site_vector("set"))

    def set_guide_rate(self, fraction: float) -> None:
        with self._lock:
            self.guide_rate_we = float(fraction)

    def set_lst(self, value) -> None:
        """Change ``TIME_LST`` (None: the driver drops the property, the travel time fallback)."""
        with self._lock:
            self.time_lst = None if value is None else float(value) % 24.0
        if self.time_lst is None:
            self._broadcast(f'<delProperty device="{escape(MOUNT)}" name="{escape(TIME_LST)}"/>')
        else:
            self._broadcast(self._time_lst_vector("set"))

    def set_error(self, text: str | None) -> None:
        """Simulate ``OnStep Status.Error`` (e.g. the under-pole limit) without touching motion."""
        with self._lock:
            self.error_text = "None" if text is None else str(text)
        self._broadcast(self._status_vector("set"))

    def set_tracking(self, state: str) -> None:
        with self._lock:
            self.tracking = str(state)
        self._broadcast(self._track_vector("set"))
        self._broadcast(self._status_vector("set"))     # OnStep Status.Tracking follows TRACK_ON

    def fault(self, text: str = LIMIT_ERROR) -> None:
        """The 2026-11-13 fault: the controller stops tracking by itself with its own error
        (``OnStep Status`` Error=<text>, Tracking=Idle; ``TRACK_ON`` Off) and nothing else moves."""
        with self._lock:
            self.error_text = str(text)
            self.tracking = "Off"
        self._broadcast(self._status_vector("set"))
        self._broadcast(self._track_vector("set"))

    def set_connected(self, connected: bool) -> None:
        """The driver loses (or regains) its controller on its own, not through a client's
        CONNECTION request: Disconnect deletes the table, Connect republishes it."""
        with self._lock:
            self.connection = ({"CONNECT": "On", "DISCONNECT": "Off"} if connected
                               else {"CONNECT": "Off", "DISCONNECT": "On"})
            self.connection_state = "Ok" if connected else "Idle"
        self._broadcast(self._connection_vector("set"))
        if connected:
            self._broadcast(self._definitions())
        else:
            self._broadcast_deleted()

    def drop_clients(self, keep: int = 0) -> int:
        """Close every client socket after the first ``keep`` connections; returns the count.

        The app's IndiMonitor owns the first connection, so ``keep=1`` drops only a press/step
        link mid-motion while the monitor readback stays alive (the stale-RA regression)."""
        with self._lock:
            victims = list(self._clients[keep:])
        for client in victims:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                client.close()
            except OSError:
                pass
        return len(victims)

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
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _serve(self, client: socket.socket) -> None:
        parser = ET.XMLPullParser(events=("start", "end"))
        parser.feed(b"<indistream>")
        root = None
        depth = 0
        client.settimeout(0.2)
        try:
            while not self._stop.is_set():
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

    def _pause(self, seconds: float) -> None:
        """A per-connection response delay for race tests; wakes early when the server stops."""
        if seconds > 0:
            self._stop.wait(seconds)

    def _handle(self, client: socket.socket, element) -> None:
        tag = element.tag
        if tag == "getProperties":
            with self._lock:
                self.getprops_seen += 1
            self._pause(self.getprops_delay_s)
            if self.late_defs_s > 0 and self.connection["CONNECT"] == "On":
                early, late = self._definitions(split=True)
                self._send(client, early)
                timer = threading.Timer(self.late_defs_s, self._send, (client, late))
                timer.daemon = True
                timer.start()
                return
            self._send(client, self._definitions())
            return
        if tag == "enableBLOB":
            with self._lock:
                self.blob_modes.append((element.get("device"), (element.text or "").strip()))
            return
        if tag not in ("newSwitchVector", "newNumberVector", "newTextVector"):
            return
        kind = tag[3:-6]
        device, name = element.get("device"), element.get("name")
        values = {child.get("name"): (child.text or "").strip() for child in element}
        with self._lock:
            if name == MOTION:
                self.motion_seen += 1
            elif name == TIMED_GUIDE:
                self.pulse_seen += 1
        self._pause(self.switch_delay_s)
        alert = False
        silent = False
        message = None
        with self._lock:
            self.commands.append({"t": time.monotonic(), "device": device, "name": name,
                                  "values": values})
            if name == CONNECTION:
                message = one_of_many_refusal(name, values)
                if message:
                    alert = True
                elif values.get("CONNECT") == "On" and self.connect_silent:
                    silent = True            # the driver never answers: the caller must time out
                elif values.get("CONNECT") == "On" and self.connect_refused:
                    alert = True
                    self.connection_state = "Alert"
                elif values.get("DISCONNECT") == "On":
                    self.connection = {"CONNECT": "Off", "DISCONNECT": "On"}
                    self.connection_state = "Idle"
                    self.disconnect_count += 1
                elif values.get("CONNECT") == "On":
                    self.connection = {"CONNECT": "On", "DISCONNECT": "Off"}
                    self.connection_state = "Ok"
                    self.connect_count += 1
                    if self.power_on_ra is not None:
                        self._set_ra_later(self.power_on_ra, self.power_on_ra_delay_s)
                    if self.reset_time_on_connect:
                        # the controller came up with the port: its clock/site are gone again
                        self.time_utc = "0"
                        self.site = {"LAT": "0", "LONG": "0", "ELEV": "0"}
                else:
                    alert = True             # neither element set: refuse like a real driver
            elif name == MOTION:
                if self.motion_alert:
                    alert = True
                else:
                    for key in ("MOTION_WEST", "MOTION_EAST"):
                        if key in values:
                            self.motion[key] = values[key]
                    if any(value == "On" for value in values.values()):
                        self._press_from = self.ra
                    elif (self.motion["MOTION_WEST"] == "Off"
                          and self.motion["MOTION_EAST"] == "Off"):
                        self._press_from = None
            elif name == TIMED_GUIDE:
                if self.pulse_alert:
                    alert = True
                else:
                    self._apply_pulse(values)
            elif name == TRACK:
                message = one_of_many_refusal(name, values)
                if message:
                    alert = True
                elif self.tracking_alert:
                    alert = True
                elif values.get("TRACK_ON") == "On" and self.error_text not in (None, "None"):
                    # the controller refuses to (re)start tracking while its own error is set
                    # (OnStep: "Under Pole Limit Exceeded" after power-on / long tracking): the
                    # driver answers Alert and TRACK_ON stays off
                    alert = True
                else:
                    requested = values.get("TRACK_ON")
                    if requested in ("On", "Off"):
                        self.tracking = requested
                    elif values.get("TRACK_OFF") == "On":
                        self.tracking = "Off"
            elif name == ON_COORD_SET:
                message = one_of_many_refusal(name, values)
                if message:
                    alert = True
                elif self.coord_set_alert:
                    alert = True
                else:
                    self.coord_set.update({key: value for key, value in values.items()
                                           if key in self.coord_set})
                    if values.get("SYNC") == "On":
                        self._sync_pending = True
            elif name == RA_PROP:
                if self._sync_pending and self.sync_refused:
                    self._sync_pending = False
                    alert = True
                    message = "[ERROR] Synchronization failed."
                    self._broadcast(f'<message device="{escape(MOUNT)}" message="{SYNC_LIMITS_TEXT}"/>')
                elif self._sync_pending:
                    # ON_COORD_SET.SYNC was just armed: this coordinate write *is* the sync
                    self._sync_pending = False
                    self.ra = self._num(values.get("RA", self.ra)) % 24.0
                    self.dec = self._num(values.get("DEC", self.dec))
                    if self.sync_clears_error:
                        # the 2026-11-09 bench event: a sync cleared "Under Pole Limit Exceeded"
                        self.error_text = "None"
                    self.syncs.append({"ra_h": self.ra, "dec_deg": self.dec,
                                       "t": time.monotonic()})
                    if self.pole_flip and abs(self.dec) >= 89.9:
                        self._set_ra_later(self.ra + 12.0, self.pole_flip_delay_s)
            elif name == ABORT:
                self.abort.update({key: value for key, value in values.items()
                                   if key in self.abort})
        if silent:
            return                       # no response at all: the app's Connect must time out
        if name == CONNECTION and alert and values.get("CONNECT") == "On":
            # a refused Connect: the driver's own vector (still Disconnect) in Alert + its message
            self._broadcast(self._connection_vector("set", message=self.connect_message))
            return
        if name == MOTION and not alert:
            self._broadcast(self._motion_vector("set"))
        if name == TIMED_GUIDE and not alert:
            self._broadcast(self._guide_vector("set"))
        if name == TRACK and not alert:
            self._broadcast(self._track_vector("set"))
            self._broadcast(self._status_vector("set"))   # OnStep Status.Tracking follows TRACK_ON
        if name == ON_COORD_SET and not alert:
            self._broadcast(self._coord_set_vector("set"))
        if name == RA_PROP and not alert:
            self._broadcast(self._ra_vector("set"))
            self._broadcast(self._status_vector("set"))
        if name == ABORT:
            self._broadcast(self._abort_vector("set"))
        if name == CONNECTION and not alert:
            self._broadcast(self._connection_vector("set"))
            if values.get("DISCONNECT") == "On":
                self._broadcast_deleted()
            elif values.get("CONNECT") == "On":
                self._broadcast(self._definitions())     # the driver republishes its table
        # The reply carries what the DRIVER did, not what the client asked (libindi re-reads its
        # own property after processing): a refused/ignored coordinate write must not read back as
        # applied in the client's cache -- the Reset mount position read-back depends on this.
        with self._lock:
            if alert and name == TRACK:
                on = self.tracking == "On"       # a refused write leaves the vector where it was
                values = {"TRACK_ON": "On" if on else "Off", "TRACK_OFF": "Off" if on else "On"}
            elif alert and name == ON_COORD_SET:
                values = dict(self.coord_set)
            elif alert and name == CONNECTION:
                values = dict(self.connection)
            elif alert and name == RA_PROP:
                values = {"RA": f"{self.ra:.8f}", "DEC": f"{self.dec:.6f}"}   # unchanged
            elif not alert and name == RA_PROP:
                values = {"RA": f"{self.ra:.8f}", "DEC": f"{self.dec:.6f}"}
            elif not alert and name == ON_COORD_SET:
                values = dict(self.coord_set)
        child_tag = {"Switch": "oneSwitch", "Number": "oneNumber", "Text": "oneText"}[kind]
        children = "".join(
            f'<{child_tag} name="{escape(str(key))}">{escape(str(value))}</{child_tag}>'
            for key, value in values.items())
        note = f" message={quoteattr(message)}" if message else ""
        state = "Alert" if alert else "Ok"
        self._send(client, f'<set{kind}Vector device="{escape(device or "")}" '
                           f'name="{escape(name or "")}" state="{state}"{note}>'
                           f"{children}</set{kind}Vector>")

    def _apply_pulse(self, values: dict) -> None:
        """The driver's ``GuiderInterface`` dispatch, as libindi implements it (H7).

        A client update changes the named elements only; the driver then runs the **West** element
        whenever it is non-zero and the East element only otherwise (``processNumber`` in
        indiguiderinterface.cpp).  The element of a running pulse stays non-zero for its whole
        duration -- the real driver zeroes both when the pulse timer fires -- and the fake leaves
        the last written values in place, so a client that writes one element at a time can always
        trip a stale West.  ``adp_mount`` writes both elements, so its east pulse can never be
        executed as a west one; a regression to a single-element write makes the misfire visible
        in the recorded pulses.
        """
        self.guide_we.update({key: value for key, value in values.items() if key in self.guide_we})
        west, east = self._num(self.guide_we["TIMED_GUIDE_W"]), self._num(self.guide_we["TIMED_GUIDE_E"])
        if west != 0:
            element, ms = "TIMED_GUIDE_W", west
            self.guide_we["TIMED_GUIDE_E"] = "0"          # the driver clears the other element
        elif east != 0:
            element, ms = "TIMED_GUIDE_E", east
        else:
            return
        sign = -1.0 if element.endswith("W") else 1.0
        arcsec = sign * self.guide_rate_we * SIDEREAL_ARCSEC_S * ms / 1000.0
        self.ra = (self.ra + arcsec / RA_ARCSEC_PER_HOUR) % 24.0
        self.pulses.append({"t": time.monotonic(), "element": element, "ms": ms,
                            "arcsec": arcsec})

    @staticmethod
    def _num(value) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0

    def _tick(self) -> None:
        last = time.monotonic()
        while not self._stop.wait(0.05):
            now = time.monotonic()
            dt, last = now - last, now
            tripped = False
            with self._lock:
                sign = (1.0 if self.motion["MOTION_EAST"] == "On" else 0.0) \
                    - (1.0 if self.motion["MOTION_WEST"] == "On" else 0.0)
                if self.error_text not in (None, "None") and sign < 0:
                    sign = 0.0        # at the under-pole limit the drive refuses more west motion
                # with tracking off the RA readback drifts at sidereal rate (real mount, B7)
                drift = 0.0 if self.tracking == "On" else SIDEREAL_ARCSEC_S
                if not sign and not drift:
                    continue
                self.ra = (self.ra + (sign * self.press_rate_arcsec_s + drift)
                           * dt / RA_ARCSEC_PER_HOUR) % 24.0
                if self.trip_after_arcsec is not None and self._press_from is not None \
                        and sign:
                    moved = (self.ra - self._press_from + 12.0) % 24.0 - 12.0
                    if abs(moved) * RA_ARCSEC_PER_HOUR >= self.trip_after_arcsec:
                        self.error_text = self.trip_error
                        self.tracking = "Off"
                        self.motion = {"MOTION_WEST": "Off", "MOTION_EAST": "Off"}
                        self._press_from = None
                        tripped = True
            if tripped:
                self._broadcast(self._motion_vector("set"))
                self._broadcast(self._track_vector("set"))
                self._broadcast(self._status_vector("set"))
            self._broadcast(self._ra_vector("set"))

    # property XML
    def _definitions(self, split: bool = False):
        """The getProperties answer; ``split=True`` returns (early, late) in the E4's order (F2)."""
        with self._lock:
            element = self.slew_element
            connected = self.connection["CONNECT"] == "On"
        if not connected:
            return self._connection_vector("def")   # without its port the driver keeps this alone
        rates = "".join(f'<defSwitch name="{index}">{"On" if index == element else "Off"}</defSwitch>'
                        for index in range(0, 10))
        if split:
            early = (
                f'{self._connection_vector("def")}'
                f'{self._coord_set_vector("def")}'
                f'{self._ra_vector("def")}'
                f'{self._track_vector("def")}'
                f'{self._motion_vector("def")}'
                f'<defSwitchVector device="{MOUNT}" name="TELESCOPE_SLEW_RATE" state="Ok">{rates}'
                f'</defSwitchVector>'
                f'{self._time_vector("def")}'
                f'{self._guide_vector("def")}'
                f'<defNumberVector device="{MOUNT}" name="GUIDE_RATE" state="Ok">'
                f'<defNumber name="GUIDE_RATE_WE">{self.guide_rate_we}</defNumber>'
                f'<defNumber name="GUIDE_RATE_NS">{self.guide_rate_we}</defNumber></defNumberVector>'
                f'{self._abort_vector("def") if self.abort_motion else ""}'
            )
            late = (f'{self._site_vector("def")}'
                    f'{self._status_vector("def")}'
                    f'{self._time_lst_vector("def")}')
            return early, late
        return (
            f'{self._connection_vector("def")}'
            f'{self._ra_vector("def")}'
            f'{self._track_vector("def")}'
            f'{self._coord_set_vector("def")}'
            f'{self._status_vector("def")}'
            f'{self._motion_vector("def")}'
            f'<defSwitchVector device="{MOUNT}" name="TELESCOPE_SLEW_RATE" state="Ok">{rates}'
            f'</defSwitchVector>'
            f'{self._time_vector("def")}'
            f'{self._time_lst_vector("def")}'
            f'{self._site_vector("def")}'
            f'{self._guide_vector("def")}'
            f'<defNumberVector device="{MOUNT}" name="GUIDE_RATE" state="Ok">'
            f'<defNumber name="GUIDE_RATE_WE">{self.guide_rate_we}</defNumber>'
            f'<defNumber name="GUIDE_RATE_NS">{self.guide_rate_we}</defNumber></defNumberVector>'
            f'{self._abort_vector("def") if self.abort_motion else ""}'
        )

    def _connection_vector(self, prefix: str, message: str | None = None) -> str:
        with self._lock:
            connection = dict(self.connection)
            state = self.connection_state
        tag = "defSwitch" if prefix == "def" else "oneSwitch"
        rule = ' rule="OneOfMany"' if prefix == "def" else ""
        note = f' message="{escape(message, {chr(34): "&quot;"})}"' if message else ""
        return (f'<{prefix}SwitchVector device="{MOUNT}" name="{CONNECTION}" state="{state}"'
                f'{rule}{note}>'
                f'<{tag} name="CONNECT">{connection["CONNECT"]}</{tag}>'
                f'<{tag} name="DISCONNECT">{connection["DISCONNECT"]}</{tag}>'
                f'</{prefix}SwitchVector>')

    def _property_names(self) -> tuple:
        """Every property this device serves apart from CONNECTION (which survives a Disconnect)."""
        names = [RA_PROP, TRACK, ON_COORD_SET, STATUS, MOTION, "TELESCOPE_SLEW_RATE", "TIME_UTC",
                 "GEOGRAPHIC_COORD", TIMED_GUIDE, "GUIDE_RATE"]
        if self.time_lst is not None:
            names.append(TIME_LST)
        if self.abort_motion:
            names.append(ABORT)
        return tuple(names)

    def _broadcast_deleted(self) -> None:
        """A real driver deletes the rest of its table when the port closes (INDI DefaultDevice)."""
        for name in self._property_names():
            self._broadcast(f'<delProperty device="{escape(MOUNT)}" name="{escape(name)}"/>')

    def _ra_vector(self, prefix: str) -> str:
        with self._lock:
            ra, dec = self.ra, self.dec
        return (f'<{prefix}NumberVector device="{MOUNT}" name="{RA_PROP}" state="Ok">'
                f'<oneNumber name="RA">{ra:.8f}</oneNumber>'
                f'<oneNumber name="DEC">{dec:.6f}</oneNumber></{prefix}NumberVector>')

    def _motion_vector(self, prefix: str) -> str:
        with self._lock:
            motion = dict(self.motion)
        return (f'<{prefix}SwitchVector device="{MOUNT}" name="{MOTION}" state="Ok">'
                f'<oneSwitch name="MOTION_WEST">{motion["MOTION_WEST"]}</oneSwitch>'
                f'<oneSwitch name="MOTION_EAST">{motion["MOTION_EAST"]}</oneSwitch>'
                f'</{prefix}SwitchVector>')

    def _track_vector(self, prefix: str) -> str:
        with self._lock:
            on = self.tracking == "On"
        tag = "defSwitch" if prefix == "def" else "oneSwitch"
        rule = ' rule="OneOfMany"' if prefix == "def" else ""
        return (f'<{prefix}SwitchVector device="{MOUNT}" name="{TRACK}" state="Ok"{rule}>'
                f'<{tag} name="TRACK_ON">{"On" if on else "Off"}</{tag}>'
                f'<{tag} name="TRACK_OFF">{"Off" if on else "On"}</{tag}>'
                f'</{prefix}SwitchVector>')

    def _status_vector(self, prefix: str) -> str:
        with self._lock:
            text = self.error_text
            tracking = "Tracking" if self.tracking == "On" else "Idle"
        tag = "defText" if prefix == "def" else "oneText"
        return (f'<{prefix}TextVector device="{MOUNT}" name="{STATUS}" state="Ok">'
                f'<{tag} name="Tracking">{tracking}</{tag}>'
                f'<{tag} name="Error">{escape(text)}</{tag}>'
                f'</{prefix}TextVector>')

    def _time_vector(self, prefix: str) -> str:
        with self._lock:
            utc = self.time_utc
        return (f'<{prefix}TextVector device="{MOUNT}" name="TIME_UTC" state="Ok">'
                f'<oneText name="UTC">{escape(utc)}</oneText>'
                f'<oneText name="OFFSET">-5.00</oneText></{prefix}TextVector>')

    def _time_lst_vector(self, prefix: str) -> str:
        with self._lock:
            lst = self.time_lst
        if lst is None:
            return ""
        tag = "defNumber" if prefix == "def" else "oneNumber"
        return (f'<{prefix}NumberVector device="{MOUNT}" name="{TIME_LST}" state="Ok">'
                f'<{tag} name="LST">{lst:.6f}</{tag}>'
                f'<{tag} name="OFFSET">-5.00</{tag}></{prefix}NumberVector>')

    def _coord_set_vector(self, prefix: str) -> str:
        with self._lock:
            coord_set = dict(self.coord_set)
        tag = "defSwitch" if prefix == "def" else "oneSwitch"
        rule = ' rule="OneOfMany"' if prefix == "def" else ""
        elements = "".join(f'<{tag} name="{escape(key)}">{escape(value)}</{tag}>'
                           for key, value in coord_set.items())
        return (f'<{prefix}SwitchVector device="{MOUNT}" name="{ON_COORD_SET}" state="Ok"{rule}>'
                f'{elements}</{prefix}SwitchVector>')

    def _site_vector(self, prefix: str) -> str:
        with self._lock:
            site = dict(self.site)
        return (f'<{prefix}NumberVector device="{MOUNT}" name="GEOGRAPHIC_COORD" state="Ok">'
                f'<oneNumber name="LAT">{site["LAT"]}</oneNumber>'
                f'<oneNumber name="LONG">{site["LONG"]}</oneNumber>'
                f'<oneNumber name="ELEV">{site["ELEV"]}</oneNumber></{prefix}NumberVector>')

    def _guide_vector(self, prefix: str) -> str:
        with self._lock:
            guide = dict(self.guide_we)
        return (f'<{prefix}NumberVector device="{MOUNT}" name="{TIMED_GUIDE}" state="Ok">'
                f'<oneNumber name="TIMED_GUIDE_W">{guide["TIMED_GUIDE_W"]}</oneNumber>'
                f'<oneNumber name="TIMED_GUIDE_E">{guide["TIMED_GUIDE_E"]}</oneNumber>'
                f'</{prefix}NumberVector>')

    def _abort_vector(self, prefix: str) -> str:
        with self._lock:
            abort = dict(self.abort)
        return (f'<{prefix}SwitchVector device="{MOUNT}" name="{ABORT}" state="Ok">'
                f'<oneSwitch name="ABORT">{abort["ABORT"]}</oneSwitch>'
                f'</{prefix}SwitchVector>')

    def _broadcast(self, xml: str) -> None:
        with self._lock:
            clients = list(self._clients)
        for client in clients:
            self._send(client, xml)

    @staticmethod
    def _send(client: socket.socket, xml: str) -> None:
        try:
            client.sendall(xml.encode("utf-8"))
        except OSError:
            pass
