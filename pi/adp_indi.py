#!/usr/bin/env python3
"""Minimal stdlib INDI XML client shared by the ADP tools (T7: moved out of burst_capture.py).

IndiClient is one TCP connection to an INDI server speaking the XML protocol: it keeps the latest
state of every property it sees (values, and the min/max/step the def vectors declare), sends
Switch/Number/Text updates and can ask the server for BLOBs (enable_blob). ``max_blobs`` bounds the
BLOB list to the newest few (off by default; the live-view stream sets it so a slow reader can
never build a backlog). Camera drives one INDI CCD at a time (connect, configure, expose, abort,
restore); fits_check reads the header facts the toolkit needs out of the frame bytes;
connect_or_start starts a private indiserver when no server is listening on localhost.

Nothing here imports the toolkit, numpy or astropy, so every INDI consumer shares this one client:
burst_capture.py (dragon-capture), the app server (adp_app.py) and the live-view worker (liveview.py).
"""
from __future__ import annotations

import base64
import select
import socket
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

CONNECT_TIMEOUT_S = 20.0
PROPERTY_TIMEOUT_S = 10.0
SET_TIMEOUT_S = 5.0
IDLE_TIMEOUT_S = 30.0
FRAME_MARGIN_S = 60.0              # exposure + this for the BLOB to arrive
READY_TIMEOUT_S = 15.0             # CCD_EXPOSURE back to Ok after the BLOB
ABORT_WAIT_S = 5.0                 # CCD_EXPOSURE out of Busy after CCD_ABORT_EXPOSURE
SETTLE_S = 10.0                    # extra abort attempts on exit for a camera stuck Busy
SETTLE_QUIET_S = 4.0               # settle: CCD_EXPOSURE must stay out of Busy this long (no relapse)
INDISERVER_START_S = 10.0          # connect_or_start: wait for a started indiserver


class IndiError(RuntimeError):
    """The INDI server or the camera driver did not do what was asked."""


class IndiWriteTimeout(IndiError, TimeoutError):
    """The server stopped reading: a command could not be written in time. Part of it may be on the
    wire, so the connection is unusable; also a TimeoutError for callers that catch OSError."""


class FrameError(RuntimeError):
    """One frame failed (timeout, driver alert or an unusable FITS); the run may continue."""


class StuckCameraError(IndiError):
    """The camera never went idle: CCD_EXPOSURE stayed Busy through the abort/settle loop."""


# --- minimal INDI client (stdlib only) ------------------------------------------------------------

class IndiClient:
    """One XML connection to an INDI server; keeps the latest state of every property it sees."""

    def __init__(self, host, port, timeout=5.0, max_blobs=None):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        # Kept after the connect: it bounds sendall() (in total) when the server stops reading. A
        # caller may hold a lock around send(), and STOP waits for that lock. pump() only reads
        # after select(), so its own timeout is unchanged.
        self.sock.settimeout(timeout)
        self.broken: str | None = None   # why this connection must not be used again
        self.parser = ET.XMLPullParser(events=("start", "end"))
        self.parser.feed(b"<indistream>")
        self.root = None
        self.depth = 0
        self.props = {}       # (device, name) -> {"kind", "state", "values", "limits", "updates"}
        self.last_definition_at = {}   # device -> monotonic time of its last def*Vector; the
                              # live-view worker waits for a driver's definition burst to settle
                              # before it decides from presence (measured 2026-11-19: the SV705C
                              # defines its stream properties after the core set -- and re-sends
                              # them -- so presence read straight after connect says "no stream
                              # properties"; see liveview.wait_for_definitions)
        self.blobs = []       # received BLOB payloads, oldest first
        self.max_blobs = max_blobs   # None = unbounded; an int keeps only that many newest BLOBs
                                     # (stream mode: a slow reader must never build a backlog)
        self.messages = []    # (device, text), newest last

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def send(self, xml):
        """Write one message, bounded by the connect timeout.

        A timeout may leave half a message on the wire: the client is then broken for good, every
        later send() raises at once and so does pump(), so the owner drops the connection."""
        if self.broken:
            raise IndiWriteTimeout(self.broken)
        try:
            self.sock.sendall(xml.encode("utf-8"))
        except TimeoutError:
            self.broken = "the INDI server stopped reading: a command could not be sent in time"
            raise IndiWriteTimeout(self.broken) from None

    def check_usable(self):
        """Raise when an earlier send() left the stream unusable."""
        if self.broken:
            raise IndiError(self.broken)

    def pump(self, timeout):
        self.check_usable()
        readable, _, _ = select.select([self.sock], [], [], max(0.0, timeout))
        if not readable:
            return
        data = self.sock.recv(1 << 20)
        if not data:
            raise IndiError("the INDI server closed the connection")
        self.parser.feed(data)
        for event, elem in self.parser.read_events():
            if event == "start":
                if self.root is None:
                    self.root = elem
                self.depth += 1
                continue
            self.depth -= 1
            if self.depth == 1:          # a complete top-level INDI message
                self._handle(elem)
                self.root.remove(elem)

    def _handle(self, elem):
        tag, device, name = elem.tag, elem.get("device"), elem.get("name")
        text = elem.get("message")
        if text:
            self.messages.append((device, text))
            del self.messages[:-50]
        if tag == "delProperty":
            if name:
                self.props.pop((device, name), None)
            else:
                for key in [k for k in self.props if k[0] == device]:
                    del self.props[key]
            return
        if not (tag.endswith("Vector") and tag[:3] in ("def", "set")):
            return
        if tag.startswith("def"):
            self.last_definition_at[device] = time.monotonic()
        kind = tag[3:-6]
        prop = self.props.setdefault((device, name), {"kind": kind, "state": None, "values": {},
                                                     "limits": {}, "updates": 0})
        if elem.get("state"):
            prop["state"] = elem.get("state")
        for child in elem:
            element = child.get("name")
            if kind == "BLOB":
                payload = "".join((child.text or "").split())
                if tag.startswith("set") and payload:
                    self.blobs.append({"device": device, "name": name, "element": element,
                                       "format": child.get("format") or "",
                                       "data": base64.b64decode(payload)})
                    if self.max_blobs is not None and len(self.blobs) > self.max_blobs:
                        del self.blobs[:len(self.blobs) - self.max_blobs]
            else:
                prop["values"][element] = (child.text or "").strip()
                if kind == "Number" and tag.startswith("def"):
                    bounds = {key: child.get(key) for key in ("min", "max", "step")
                              if child.get(key) is not None}
                    if bounds:
                        prop["limits"][element] = bounds
        prop["updates"] += 1

    def wait_until(self, condition, timeout, what):
        deadline = time.monotonic() + timeout
        while not condition():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise IndiError(f"timed out after {timeout:g} s waiting for {what}")
            self.pump(min(remaining, 0.5))

    def prop(self, device, name):
        return self.props.get((device, name))

    def state(self, device, name):
        prop = self.prop(device, name)
        return prop["state"] if prop else None

    def updates(self, device, name):
        prop = self.prop(device, name)
        return prop["updates"] if prop else 0

    def last_message(self, device):
        for dev, text in reversed(self.messages):
            if dev in (device, None):
                return text
        return ""

    def new_vector(self, device, name, kind, values):
        tag = {"Switch": "oneSwitch", "Number": "oneNumber", "Text": "oneText"}[kind]
        body = "".join(f"<{tag} name={quoteattr(str(k))}>{escape(str(v))}</{tag}>" for k, v in values.items())
        self.send(f"<new{kind}Vector device={quoteattr(device)} name={quoteattr(name)}>{body}</new{kind}Vector>")

    def set_and_confirm(self, device, name, kind, values, timeout=SET_TIMEOUT_S):
        """Send a new*Vector and wait for the driver's echo; Alert raises, silence only warns."""
        before = self.updates(device, name)
        self.new_vector(device, name, kind, values)
        try:
            self.wait_until(lambda: self.updates(device, name) > before and self.state(device, name) != "Busy",
                            timeout, f"{name} to be applied")
        except IndiError:
            print(f"warning: {device} did not confirm {name}; continuing", file=sys.stderr)
            return
        if self.state(device, name) == "Alert":
            raise IndiError(f"{device} rejected {name}: {self.last_message(device) or 'state Alert'}")

    def enable_blob(self, device, mode, name=None):
        """Ask the server which BLOB properties to send: mode Never, Also or Only.

        Without name the mode covers every BLOB of the device (the monitor uses Never, a capture or
        live-view connection uses Also); with name it targets that one BLOB property.
        """
        attr = "" if name is None else f" name={quoteattr(str(name))}"
        self.send(f"<enableBLOB device={quoteattr(str(device))}{attr}>{mode}</enableBLOB>")


# --- camera ---------------------------------------------------------------------------------------

def switch_values(prop, chosen):
    return {element: ("On" if element == chosen else "Off") for element in prop["values"]}


class Camera:
    """The INDI CCD: connection, capture settings and one exposure at a time."""

    def __init__(self, client, device):
        self.client = client
        self.device = device
        self.connected_by_us = False
        self.saved_upload_mode = None

    def open(self):
        c, d = self.client, self.device
        c.send(f"<getProperties version='1.7' device={quoteattr(d)}/>")
        try:
            c.wait_until(lambda: c.prop(d, "CONNECTION") is not None, PROPERTY_TIMEOUT_S, f"device {d!r}")
        except IndiError:
            devices = sorted({k[0] for k in c.props if k[0]})
            raise IndiError(f"no INDI device {d!r} on the server (seen: {', '.join(devices) or 'none'}); "
                            "is its driver loaded?") from None
        if c.prop(d, "CONNECTION")["values"].get("CONNECT") != "On":
            c.new_vector(d, "CONNECTION", "Switch", {"CONNECT": "On", "DISCONNECT": "Off"})
            try:
                c.wait_until(lambda: c.prop(d, "CONNECTION")["values"].get("CONNECT") == "On"
                             and c.state(d, "CONNECTION") == "Ok", CONNECT_TIMEOUT_S, f"{d} to connect")
            except IndiError:
                raise IndiError(f"{d} did not connect ({c.last_message(d) or 'no message'}): "
                                "is the camera open in AstroDMx or unplugged?") from None
            self.connected_by_us = True
        for name in ("CCD_EXPOSURE", "CCD1", "UPLOAD_MODE"):
            c.wait_until(lambda n=name: c.prop(d, n) is not None, PROPERTY_TIMEOUT_S, f"{d} property {name}")

    def configure(self, gain, offset):
        c, d = self.client, self.device
        c.enable_blob(d, "Also")
        upload = c.prop(d, "UPLOAD_MODE")
        self.saved_upload_mode = dict(upload["values"])
        c.set_and_confirm(d, "UPLOAD_MODE", "Switch", switch_values(upload, "UPLOAD_CLIENT"))
        notes = []
        for name, chosen in (("CCD_TRANSFER_FORMAT", "FORMAT_FITS"), ("CCD_COMPRESSION", "CCD_RAW"),
                             ("CCD_FRAME_TYPE", "FRAME_LIGHT")):
            prop = c.prop(d, name)
            if prop and chosen in prop["values"]:
                c.set_and_confirm(d, name, "Switch", switch_values(prop, chosen))
        fmt = c.prop(d, "CCD_CAPTURE_FORMAT")
        raw16 = [e for e in (fmt["values"] if fmt else {}) if "RAW16" in e.upper()]
        if raw16:
            c.set_and_confirm(d, "CCD_CAPTURE_FORMAT", "Switch", switch_values(fmt, raw16[0]))
        else:
            notes.append("no RAW16 capture format offered; driver default kept")
        if c.prop(d, "CCD_BINNING"):
            c.set_and_confirm(d, "CCD_BINNING", "Number", {"HOR_BIN": 1, "VER_BIN": 1})
        info = c.prop(d, "CCD_INFO")
        if info and c.prop(d, "CCD_FRAME"):
            width, height = info["values"].get("CCD_MAX_X"), info["values"].get("CCD_MAX_Y")
            if width and height:
                c.set_and_confirm(d, "CCD_FRAME", "Number",
                                  {"X": 0, "Y": 0, "WIDTH": int(float(width)), "HEIGHT": int(float(height))})
        controls = c.prop(d, "CCD_CONTROLS")
        wanted = {"Gain": gain, "Offset": offset}
        present = {k: v for k, v in wanted.items() if controls and k in controls["values"]}
        if present:
            c.set_and_confirm(d, "CCD_CONTROLS", "Number", present)
        for missing in sorted(set(wanted) - set(present)):
            notes.append(f"camera has no {missing} control; not set")
        self.clear_stuck_exposure()
        return notes

    def clear_stuck_exposure(self):
        """Recover a camera left Busy by a Ctrl-C mid-exposure: abort it, or say how to fix it.

        The SV705C silently ignores an abort that arrives while it is still finishing the
        interrupted readout, and an abort mid-exposure reads Idle at first and then flips back to
        Busy on its own ~2-3 s later, for good (both measured 2026-11-08; a second abort then
        holds).  One abort followed by a wait for Idle therefore hands back a camera that is Busy
        again seconds later -- the live-view soak of 2026-11-18 lost a whole session to five 10 s
        "waiting for the camera to be idle" timeouts that way.  ``settle``'s loop (keep aborting,
        return only after a quiet window) is what actually clears it, still bounded.
        """
        c, d = self.client, self.device
        if c.state(d, "CCD_EXPOSURE") != "Busy":
            return
        print(f"note: {d} CCD_EXPOSURE is Busy (an earlier run was interrupted mid-exposure); aborting it",
              file=sys.stderr)
        self.settle(timeout=IDLE_TIMEOUT_S, watch=True)
        if c.state(d, "CCD_EXPOSURE") == "Busy":
            raise StuckCameraError(f"{d} CCD_EXPOSURE is still Busy after CCD_ABORT_EXPOSURE: "
                                   f"Disconnect and Connect {d!r} in the INDI Control Panel, then re-run")

    def expose(self, seconds):
        """One exposure; returns the FITS bytes, retrying once after aborting a stalled frame.

        An exposure interrupted mid-readout (Ctrl-C, or an abort) can leave the SV705C driver's
        readout stalled, so the next frame never arrives (measured 2026-11-08). CCD_ABORT_EXPOSURE
        clears that state, so an attempt that ends with the camera still Busy is retried once.
        """
        try:
            return self.expose_once(seconds)
        except FrameError as exc:
            if not self.abort():
                raise
            print(f"note: {self.device} frame failed ({exc}); after the abort, retrying it once",
                  file=sys.stderr)
            return self.expose_once(seconds)

    def expose_once(self, seconds):
        """One exposure attempt, unretried; returns the FITS bytes once the camera is ready again."""
        c, d = self.client, self.device
        c.wait_until(lambda: c.state(d, "CCD_EXPOSURE") != "Busy", IDLE_TIMEOUT_S, "the camera to be idle")
        c.blobs.clear()
        before = c.updates(d, "CCD_EXPOSURE")
        c.new_vector(d, "CCD_EXPOSURE", "Number", {"CCD_EXPOSURE_VALUE": f"{seconds:g}"})
        try:
            c.wait_until(lambda: any(b["device"] == d for b in c.blobs)
                         or (c.updates(d, "CCD_EXPOSURE") > before and c.state(d, "CCD_EXPOSURE") == "Alert"),
                         seconds + FRAME_MARGIN_S, "the frame")
        except IndiError as exc:
            raise FrameError(str(exc)) from None
        blob = next((b for b in c.blobs if b["device"] == d), None)
        if blob is None:
            raise FrameError(f"exposure failed: {c.last_message(d) or 'CCD_EXPOSURE Alert'}")
        # The driver drops a new exposure that arrives while it is still finishing the previous one
        # (measured 2026-11-08), so wait for its CCD_EXPOSURE update back to Ok before returning.
        try:
            c.wait_until(lambda: c.updates(d, "CCD_EXPOSURE") > before and c.state(d, "CCD_EXPOSURE") != "Busy",
                         READY_TIMEOUT_S, "the camera to finish the frame")
        except IndiError as exc:
            raise FrameError(str(exc)) from None
        if c.state(d, "CCD_EXPOSURE") == "Alert":
            raise FrameError(f"exposure ended in Alert: {c.last_message(d) or 'no message'}")
        if blob["format"].lower() not in (".fits", ".fit", "fits"):
            raise FrameError(f"driver sent format {blob['format']!r}, expected .fits (compression on?)")
        return blob["data"]

    def abort(self):
        """Abort a running exposure; pump so the server sees it before the socket closes (bounded).

        Returns True when CCD_ABORT_EXPOSURE was sent, i.e. the camera was Busy."""
        c, d = self.client, self.device
        sent = False
        if c.state(d, "CCD_EXPOSURE") == "Busy" and c.prop(d, "CCD_ABORT_EXPOSURE"):
            sent = True
            try:
                c.new_vector(d, "CCD_ABORT_EXPOSURE", "Switch", {"ABORT": "On"})
                c.wait_until(lambda: c.state(d, "CCD_EXPOSURE") != "Busy", ABORT_WAIT_S,
                             "the camera to abort the exposure")
            except IndiError:
                pass
        try:
            c.pump(0.5)
        except (IndiError, OSError):
            pass
        return sent

    def settle(self, timeout=SETTLE_S, quiet=SETTLE_QUIET_S, watch=True):
        """On exit, keep aborting a camera left Busy so the next run finds it idle.

        The SV705C silently ignores an abort that arrives while it is still finishing the interrupted
        readout, and an abort mid-exposure reads Idle at first and then flips back to Busy on its own
        ~2-3 s later, for good (both measured 2026-11-08; a second abort then holds). So settle only
        returns after CCD_EXPOSURE has stayed out of Busy for ``quiet`` seconds; bounded by ``timeout``.
        ``watch=False`` (no abort was sent, so no relapse is possible) returns at once when not Busy."""
        c, d = self.client, self.device
        if not watch and c.state(d, "CCD_EXPOSURE") != "Busy":
            return
        deadline = time.monotonic() + timeout
        quiet_since = None
        while time.monotonic() < deadline:
            if c.state(d, "CCD_EXPOSURE") == "Busy":
                quiet_since = None
                self.abort()
            else:
                now = time.monotonic()
                quiet_since = now if quiet_since is None else quiet_since
                if now - quiet_since >= quiet:
                    return
            try:
                c.pump(0.25)                  # read the driver's state updates while we wait
            except (IndiError, OSError):
                time.sleep(0.25)

    def restore(self):
        c, d = self.client, self.device
        if self.saved_upload_mode:
            c.new_vector(d, "UPLOAD_MODE", "Switch", self.saved_upload_mode)
        if self.connected_by_us:
            c.new_vector(d, "CONNECTION", "Switch", {"CONNECT": "Off", "DISCONNECT": "On"})
        try:
            c.pump(0.5)
        except (IndiError, OSError):
            pass


# --- FITS checks ---

def fits_check(data):
    """The header facts the toolkit needs, from the bytes; raises FrameError for an unusable frame."""
    cards = {}
    header_bytes = None
    for offset in range(0, min(len(data), 2880 * 40), 80):
        card = data[offset:offset + 80].decode("ascii", "replace")
        key = card[:8].strip()
        if key == "END":
            header_bytes = (offset // 2880 + 1) * 2880
            break
        if card[8:10] == "= ":
            raw = card[10:].strip()
            cards[key] = raw.split("'")[1].strip() if raw.startswith("'") else raw.split("/")[0].strip()
    if header_bytes is None:
        raise FrameError("FITS header has no END card")
    for key in ("SIMPLE", "BITPIX", "NAXIS", "NAXIS1", "NAXIS2", "EXPTIME", "DATE-OBS"):
        if key not in cards:
            raise FrameError(f"FITS header lacks {key}")
    if cards["SIMPLE"] != "T" or cards["NAXIS"] != "2" or cards["BITPIX"] != "16":
        raise FrameError(f"unsupported FITS: SIMPLE={cards['SIMPLE']} NAXIS={cards['NAXIS']} BITPIX={cards['BITPIX']}")
    payload = int(cards["NAXIS1"]) * int(cards["NAXIS2"]) * 2
    padded = header_bytes + payload + (-payload % 2880)
    if len(data) not in (padded, header_bytes + payload):
        raise FrameError(f"FITS size {len(data)} B does not match its header (expected {padded} B)")
    return {"date_obs": cards["DATE-OBS"], "exposure_s": float(cards["EXPTIME"]),
            "width": int(cards["NAXIS1"]), "height": int(cards["NAXIS2"]), "bytes": len(data)}


# --- INDI server for headless runs ------------------------------------------------------------------

def connect_or_start(host, port, driver, allow_start):
    """Connect to the INDI server; with none listening on localhost, start one for this run."""
    try:
        return IndiClient(host, port), None
    except (ConnectionRefusedError, OSError) as exc:
        if not allow_start or host not in ("localhost", "127.0.0.1"):
            raise IndiError(f"no INDI server at {host}:{port} ({exc}); start Ekos or drop --no-start-indi") from None
    print(f"no INDI server on {host}:{port}: starting indiserver {driver} for this run", file=sys.stderr)
    # Every indiserver shares the default local socket (/tmp/indiserver), so a second one dies with
    # "bind: Address already in use"; give ours its own path (-u) so it can coexist with Ekos's.
    server = subprocess.Popen(["indiserver", "-p", str(port), "-u", f"/tmp/indiserver-adp-{port}", driver],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, start_new_session=True)
    deadline = time.monotonic() + INDISERVER_START_S
    while True:
        try:
            return IndiClient(host, port), server
        except OSError:
            if server.poll() is not None or time.monotonic() > deadline:
                stop_server(server)
                raise IndiError(f"indiserver {driver} did not start on port {port}") from None
            time.sleep(0.3)


def stop_server(server):
    if server is None or server.poll() is not None:
        return
    server.terminate()
    try:
        server.wait(timeout=5)
    except subprocess.TimeoutExpired:
        server.kill()
