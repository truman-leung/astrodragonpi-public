"""A fake INDI CCD driver with the SV705C's video-stream properties (stdlib only, no hardware).

``StreamIndiServer`` is a socket INDI server the live-view worker talks to like the real driver:
``CCD_VIDEO_STREAM`` / ``CCD_STREAM_FRAME`` / ``STREAMING_EXPOSURE`` / ``STREAM_FULL_DEPTH`` /
``LIMITS`` / ``CCD_STREAM_ENCODER``, a ``CCD1`` BLOB property that carries headerless ``.stream``
frames (one or two bytes per pixel, little-endian) and the SV705C's geometry, as measured on the
Pi 2026-11-18: ``CCD_FRAME`` is in **unbinned sensor units** whatever the binning; a
``CCD_STREAM_FRAME`` request is converted to the current binning and rounded (width down to a
multiple of 8, height to even), with the driver's own "Incompatible frame width 964px. Reducing
by 4px." messages, and the property reads back (streams) the converted values; the stream frame
limits follow the **current** ``CCD_FRAME`` divided by the binning with the same rounding (a
512 px CCD_FRAME under 1x1 leaves X valid only to 511, so a centred 512 px window at X=1672 is
refused with "Error: Invalid range for Left (X). Valid range is from 0 to 511. Requested value is
1672"; a full 3856 px frame under 2x2 caps WIDTH at 1928).  A refused write is answered with an
Alert and the driver's message, and the values stay put.  A ``CCD_FRAME`` write makes the stream
follow that frame until the next ``CCD_STREAM_FRAME`` write, while the ``CCD_STREAM_FRAME`` readback
keeps its old value (from the Pi 2026-12-25: after a region, a colour overview and the region again,
CCD_STREAM_FRAME still read 512x512 and the stream sent the full 3856x2180; the mechanism is inferred
from that one sequence).

The driver's *definitions* follow the traffic measured on the Pi 2026-11-19: a client's
``getProperties`` gets the core properties at once, then the stream set -- ``CCD_VIDEO_STREAM``,
``CCD_STREAM_FRAME``, ``STREAMING_EXPOSURE``/``STREAM_FULL_DEPTH``/``LIMITS``/
``CCD_STREAM_ENCODER`` -- ``definitions_delay_s`` later and once more after the same delay (the
real driver's whole burst is ~15 ms; the delay is scaled up so a worker that decides from presence
right after connecting sees the stream properties missing -- it fell back on 9 of 10 fresh
overview starts).  The driver never deletes a property: a ``CCD_BINNING`` write at most makes it
re-send the frame/stream def*Vectors ``binning_redefine_s`` later (2026-11-18's "delete" model was
wrong on hardware; the 2026-11-19 watcher saw no ``delProperty`` at any time).

Knobs (all optional):

* ``with_stream=False``      -- no CCD_VIDEO_STREAM/CCD_STREAM_FRAME/STREAMING_EXPOSURE at all
* ``with_binning=False``     -- no CCD_BINNING (the overview cannot be binned)
* ``with_limits=False``      -- no LIMITS (no LIMITS_PREVIEW_FPS to set)
* ``with_depth=False``       -- no STREAM_FULL_DEPTH (the frame length alone decides the depth)
* ``depth_16bit_default=True`` -- the depth property starts at FULL_DEPTH_16BIT (like a driver
                                  whose saved config carries 16-bit)
* ``with_encoder=False``     -- no CCD_STREAM_ENCODER
* ``stream_16bit=True``      -- 16-bit frames when FULL_DEPTH_16BIT is On (8-bit otherwise)
* ``stream_fps=20``          -- stream frames per second while the stream is on
* ``stream_malformed=0``     -- this many malformed frames at the start of every stream
* ``stream_silent=False``    -- never send a frame (the "no frame within 5 s" case)
* ``stream_wrong_size=False``-- send full-sensor frames whatever CCD_STREAM_FRAME says
* ``stream_late_frame=True`` -- one more frame after STREAM_OFF (the measured late frame)
* ``stale_stream_frame_readback=False`` -- echo the *old* CCD_STREAM_FRAME values on a write and
                                  the new ones ``stale_readback_s`` later (measured 2026-11-18:
                                  the readback showed 0,0,3856,2180 while the frames were 512x512)
* ``stream_frame_size=(512, 512)`` -- the frame size the X/Y limits are derived from, whatever the
                                  current CCD_FRAME says (a driver whose window limits never widen
                                  again; WIDTH/HEIGHT still follow CCD_FRAME)
* ``stream_on_at_connect=True`` -- the stream is already On when a client connects (a session
                                  killed mid-stream left it that way)
* ``camera_busy_for_s=12.0`` -- CCD_EXPOSURE is Busy when a client connects and clears by itself
                                  after that many seconds (a previous session's exposure still
                                  finishing; aborts are ignored while it runs, as the driver does)
* ``camera_stuck=True``      -- CCD_EXPOSURE is Busy and stays: the first abort reads Idle and
                                  relapses to Busy ~2 s later, a second abort holds (measured
                                  2026-11-08)
* ``abort_refused=True``     -- CCD_ABORT_EXPOSURE does nothing (a camera Busy for good)
* ``exposure_s=0.01``        -- how long a CCD_EXPOSURE takes before its FITS BLOB
* ``refuse_binning_after``   -- refuse CCD_BINNING writes after this many (a failed restore)
* ``definitions_delay_s=0.15`` -- the getProperties answer is split into the core group and the
                                  stream set, sent twice, with this delay between the groups
                                  (measured 2026-11-19: a ~15 ms burst, stream properties last and
                                  defined twice; kept configurable so the delay can be stretched
                                  past the worker's decision)
* ``stream_defs_on_write="CCD_FRAME"`` -- hold the stream set back until the client writes that
                                  property, then send it (twice) just before the write is handled:
                                  a definition later than any wait, ordered by the client's own
                                  traffic instead of the clock (a model of a late burst, not a
                                  measured driver behaviour)
* ``stale_stream_off_def=True`` -- right after STREAM_ON's echo comes a CCD_VIDEO_STREAM definition
                                  composed before it, still saying STREAM_OFF (what this fake's
                                  second stream set does under load, 2026-12-25; not measured on
                                  the SV705C)
* ``ignore_stream_off=True`` -- STREAM_OFF is swallowed: no echo, and the stream stays on
* ``binning_redefine_s=0.1`` -- every applied CCD_BINNING write makes the driver re-send the
                                  CCD_FRAME/CCD_STREAM_FRAME/CCD_VIDEO_STREAM/STREAMING_EXPOSURE
                                  def*Vectors this many seconds later (measured 2026-11-19: ~35 ms
                                  after the write; the driver never deletes them).
* ``stuck_at_exposure=1``    -- that CCD_EXPOSURE request returns its FITS BLOB but the driver
                                  never echoes Ok, so CCD_EXPOSURE stays Busy (a stalled readout
                                  mid-session, soak 2026-11-18); an abort clears it, unless
                                  ``abort_refused``

``set_and_confirm``-style clients see the same echo the driver sends: the values plus state Ok (or
Alert for a refused range check).  ``stream_starts``/``stream_stops``/``frames_sent`` and the
``props`` dict let a test check what the driver was left with.  ``exposures`` records every FITS
frame this driver produced: ``{"width", "height", "binning"}`` -- the size follows ``CCD_FRAME``
divided by the *current* ``CCD_BINNING``, as the real driver does (R8).
"""
from __future__ import annotations

import base64
import socket
import threading
import time
import xml.etree.ElementTree as ET

DEVICE = "SVBONY CCD SV705C"
SENSOR_MIN = 10                 # the driver's stream frame minimum (WIDTH/HEIGHT min="10")
STREAM_PROPS = ("CCD_VIDEO_STREAM", "CCD_STREAM_FRAME", "STREAMING_EXPOSURE")
BINNING_RESEND_PROPS = ("CCD_FRAME", "CCD_STREAM_FRAME", "CCD_VIDEO_STREAM", "STREAMING_EXPOSURE")
# The def*Vectors of the driver's second group: its stream set, defined *last* (and twice) in the
# post-connect burst (measured 2026-11-19; the order within the group is the measured one).
STREAM_DEFINITION_PROPS = ("CCD_VIDEO_STREAM", "STREAMING_EXPOSURE", "CCD_STREAM_FRAME",
                           "STREAM_FULL_DEPTH", "CCD_STREAM_ENCODER", "LIMITS")


def _fits(width: int, height: int, exposure_s: float) -> bytes:
    """A minimal valid FITS frame (BITPIX 16, BZERO 32768) of a flat pattern."""
    cards = ["SIMPLE  =                    T", "BITPIX  =                   16",
             "NAXIS   =                    2", f"NAXIS1  = {width:20d}", f"NAXIS2  = {height:20d}",
             "BZERO   =                32768", "BSCALE  =                    1",
             f"EXPTIME = {float(exposure_s):20.6f}", "DATE-OBS= '2026-11-15T20:00:00'",
             "END"]
    header = "".join(card.ljust(80) for card in cards).encode("ascii")
    header += b" " * (-len(header) % 2880)
    payload = bytearray(width * height * 2)
    for index in range(width * height):
        value = ((index * 7 + 1000) % 4000 + 32768) & 0xFFFF
        payload[2 * index] = value >> 8                  # FITS is big-endian
        payload[2 * index + 1] = value & 0xFF
    return header + bytes(payload)


def _stream_frame(width: int, height: int, depth_bits: int) -> bytes:
    """A deterministic Bayer-ish pattern in the driver's stream format (LE 16-bit)."""
    out = bytearray(width * height * (2 if depth_bits == 16 else 1))
    step = 2 if depth_bits == 16 else 1
    for y in range(height):
        row = y * width
        for x in range(width):
            value = 40 + ((x * 3 + y * 5) % 60) * 4          # a 16-multiple, like the driver's ADU
            if depth_bits == 16:
                index = (row + x) * step
                out[index] = value & 0xFF
                out[index + 1] = (value >> 8) & 0xFF
            else:
                out[row + x] = min(255, value // 16)
    return bytes(out)


class StreamIndiServer:
    """The fake driver; ``start()``/``stop()`` (or a ``with`` block) run the socket server."""

    def __init__(self, *, device: str = DEVICE, width: int = 256, height: int = 192,
                 bin_max: int = 4, with_stream: bool = True, with_binning: bool = True,
                 with_limits: bool = True, with_depth: bool = True, with_encoder: bool = True,
                 depth_16bit_default: bool = False,
                 stream_16bit: bool = True, stream_fps: float = 20.0, stream_malformed: int = 0,
                 stream_silent: bool = False, stream_wrong_size: bool = False,
                 stream_late_frame: bool = True, stream_frame_size: tuple[int, int] | None = None,
                 stale_stream_frame_readback: bool = False, stale_readback_s: float = 0.5,
                 stream_on_at_connect: bool = False,
                 camera_busy_for_s: float = 0.0, camera_stuck: bool = False,
                 abort_refused: bool = False,
                 exposure_s: float = 0.01, refuse_binning_after: int | None = None,
                 definitions_delay_s: float = 0.15,
                 binning_redefine_s: float = 0.1, stuck_at_exposure: int | None = None,
                 binning_followup_s: float = 0.0, stream_defs_on_write: str | None = None,
                 stale_stream_off_def: bool = False, ignore_stream_off: bool = False):
        self.device = device
        self.width = int(width)
        self.height = int(height)
        self.bin_max = int(bin_max)
        self.with_stream = bool(with_stream)
        self.with_binning = bool(with_binning)
        self.with_limits = bool(with_limits)
        self.with_depth = bool(with_depth)
        self.with_encoder = bool(with_encoder)
        self.depth_16bit_default = bool(depth_16bit_default)
        self.stream_16bit = bool(stream_16bit)
        self.stream_fps = float(stream_fps)
        self.stream_malformed = int(stream_malformed)
        self.stream_silent = bool(stream_silent)
        self.stream_wrong_size = bool(stream_wrong_size)
        self.stream_late_frame = bool(stream_late_frame)
        self.stream_frame_size = tuple(stream_frame_size) if stream_frame_size else None
        self.stale_stream_frame_readback = bool(stale_stream_frame_readback)
        self.stale_readback_s = float(stale_readback_s)
        self.stream_on_at_connect = bool(stream_on_at_connect)
        self.camera_busy_for_s = float(camera_busy_for_s)
        self.camera_stuck = bool(camera_stuck)
        self.abort_refused = bool(abort_refused)
        self.exposure_s = float(exposure_s)
        self.refuse_binning_after = refuse_binning_after
        self.definitions_delay_s = float(definitions_delay_s)
        self.binning_redefine_s = float(binning_redefine_s)
        # Review 2026-11-18 F3 (watched on the Pi 2026-11-19): a CCD_BINNING write is echoed at
        # once, then the SV705C is busy applying it and sends set CCD_FRAME (its *current*,
        # pre-write value), set CCD_STREAM_FRAME and set CCD_BINNING 0.55-0.85 s later; a write
        # that arrives inside that window is applied only after those sets. binning_followup_s > 0
        # models it: writes in the window are queued, the follow-up sets go out, then the queue.
        self.binning_followup_s = float(binning_followup_s)
        self._busy_until = 0.0
        self._deferred: list = []
        self.stream_defs_on_write = stream_defs_on_write
        self.stale_stream_off_def = bool(stale_stream_off_def)
        self.ignore_stream_off = bool(ignore_stream_off)
        self._held_definitions: list[tuple[socket.socket, str]] = []
        self._streamed_frame: dict | None = None      # a CCD_FRAME written after CCD_STREAM_FRAME
        self.stuck_at_exposure = int(stuck_at_exposure) if stuck_at_exposure else None
        self.binning_writes = 0
        self.exposure_requests = 0
        self.props: dict[str, dict[str, str]] = {}
        self.stream_on = False
        self.stream_starts = 0
        self.stream_stops = 0
        self.frames_sent = 0
        self.exposures: list[dict] = []
        self.refusals: list[str] = []
        self.commands: list[tuple[str, dict]] = []
        self.busy = self.camera_stuck or self.camera_busy_for_s > 0   # CCD_EXPOSURE at connect
        self.aborts = 0
        self._lock = threading.RLock()
        self._clients: list[socket.socket] = []
        self._blob_clients: set[int] = set()
        self._send_locks: dict[int, threading.Lock] = {}
        self._stop = threading.Event()
        self._stream_stop: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(8)
        self._listener.settimeout(0.2)
        self.port = self._listener.getsockname()[1]
        self._reset_props()

    # ---- state
    def _reset_props(self) -> None:
        self.props = {
            "CONNECTION": {"CONNECT": "On", "DISCONNECT": "Off"},
            "CCD_INFO": {"CCD_MAX_X": str(self.width), "CCD_MAX_Y": str(self.height),
                         "CCD_PIXEL_SIZE": "2.9"},
            "CCD_FRAME": {"X": "0", "Y": "0", "WIDTH": str(self.width), "HEIGHT": str(self.height)},
            "CCD_EXPOSURE": {"CCD_EXPOSURE_VALUE": "0"},
            "UPLOAD_MODE": {"UPLOAD_CLIENT": "Off", "UPLOAD_LOCAL": "On", "UPLOAD_BOTH": "Off"},
            "CCD_FRAME_TYPE": {"FRAME_LIGHT": "On", "FRAME_DARK": "Off"},
            "CCD_TRANSFER_FORMAT": {"FORMAT_FITS": "On", "FORMAT_NATIVE": "Off"},
            "CCD_COMPRESSION": {"CCD_RAW": "On", "CCD_FITS": "Off"},
            "CCD_CAPTURE_FORMAT": {"RAW16": "On", "RGB24": "Off"},
            "CCD_CONTROLS": {"Gain": "100", "Offset": "5"},
        }
        self.props["CCD_ABORT_EXPOSURE"] = {"ABORT": "Off"}
        self.stream_on = bool(self.stream_on_at_connect)
        # The stream-frame request is stored in unbinned units, like CCD_FRAME (measured
        # 2026-11-18); the property itself reads back the binned, rounded size.
        self._stream_frame_request = dict(self.props["CCD_FRAME"])
        if self.with_binning:
            self.props["CCD_BINNING"] = {"HOR_BIN": "1", "VER_BIN": "1"}
        if self.with_stream:
            if self.stream_on_at_connect:
                self.props["CCD_VIDEO_STREAM"] = {"STREAM_ON": "On", "STREAM_OFF": "Off"}
            else:
                self.props["CCD_VIDEO_STREAM"] = {"STREAM_ON": "Off", "STREAM_OFF": "On"}
            self.props["CCD_STREAM_FRAME"] = self._binned_stream_frame(self._stream_frame_request)
            self.props["STREAMING_EXPOSURE"] = {"STREAMING_EXPOSURE_VALUE": "0.1",
                                                "STREAMING_DIVISOR_VALUE": "1"}
        if self.with_depth:
            if self.depth_16bit_default:
                self.props["STREAM_FULL_DEPTH"] = {"FULL_DEPTH_8BIT": "Off", "FULL_DEPTH_16BIT": "On"}
            else:
                self.props["STREAM_FULL_DEPTH"] = {"FULL_DEPTH_8BIT": "On", "FULL_DEPTH_16BIT": "Off"}
        if self.with_limits:
            self.props["LIMITS"] = {"LIMITS_BUFFER_MAX": "512", "LIMITS_PREVIEW_FPS": "10"}
        if self.with_encoder:
            self.props["CCD_STREAM_ENCODER"] = {"RAW": "On", "MJPEG": "Off"}
        self.props["STREAM_DELAY"] = {"STREAM_DELAY_MS": "0"}

    def values(self, name: str) -> dict:
        with self._lock:
            return dict(self.props.get(name) or {})

    def binning(self) -> tuple[int, int]:
        values = self.values("CCD_BINNING")
        try:
            return int(values.get("HOR_BIN", 1)), int(values.get("VER_BIN", 1))
        except (TypeError, ValueError):
            return 1, 1

    @staticmethod
    def _round_binned(width: int, height: int) -> tuple[int, int]:
        """The driver's rounding of a binned stream size: width down to a multiple of 8 (964 ->
        960), height down to even (545 -> 544); measured once, 2026-11-18."""
        return max(1, width - width % 8), max(1, height - height % 2)

    def _binned_size(self, width, height) -> tuple[int, int]:
        """An unbinned size -> the binned, rounded one the driver streams for it."""
        hor, ver = self.binning()
        try:
            width, height = int(float(width)), int(float(height))
        except (TypeError, ValueError):
            width, height = self.width, self.height
        return self._round_binned(max(1, width // hor), max(1, height // ver))

    def _binned_stream_frame(self, request: dict) -> dict:
        """A CCD_STREAM_FRAME request (unbinned) -> the values the driver streams and reads back.

        Measured 2026-11-18: the request is divided by the binning and the width rounded down to
        a multiple of 8, the height to even (1928x1090 under 2x2 -> 964x545 -> 960x544); X/Y are
        divided the same way (0 stays 0).
        """
        hor, ver = self.binning()
        try:
            x = int(float(request.get("X", 0)))
            y = int(float(request.get("Y", 0)))
        except (TypeError, ValueError):
            x = y = 0
        width, height = self._binned_size(request.get("WIDTH", self.width),
                                          request.get("HEIGHT", self.height))
        return {"X": str(x // hor), "Y": str(y // ver), "WIDTH": str(width), "HEIGHT": str(height)}

    def _send_binning_reduction_messages(self, client) -> None:
        """The driver's own "Incompatible frame width 964px. Reducing by 4px." messages.

        Measured 2026-11-18: they come from the stored ``CCD_STREAM_FRAME`` request converted for
        the binning that was just applied (1928x1090 under 2x2 -> 964x545 -> 960x544).
        """
        if not self.with_stream or self._stream_frame_request is None:
            return
        hor, ver = self.binning()
        try:
            width = int(float(self._stream_frame_request.get("WIDTH", self.width))) // hor
            height = int(float(self._stream_frame_request.get("HEIGHT", self.height))) // ver
        except (TypeError, ValueError):
            return
        binned_w, binned_h = max(1, width), max(1, height)
        frame_w, frame_h = self._round_binned(binned_w, binned_h)
        if frame_w != binned_w:
            self._send_message(client, f"Incompatible frame width {binned_w}px. "
                                       f"Reducing by {binned_w - frame_w}px.")
        if frame_h != binned_h:
            self._send_message(client, f"Incompatible frame height {binned_h}px. "
                                       f"Reducing by {binned_h - frame_h}px.")

    def _resend_binning_definitions(self) -> None:
        """The def*Vectors the SV705C re-sends after a CCD_BINNING change (measured 2026-11-19).

        There is no ``delProperty`` at any time -- the properties never go away -- but the
        frame/stream properties are defined again ~35 ms after the write, which a client can
        mistake for the echo of its *next* write (``set_and_confirm`` counts any update).
        """
        if self._stop.is_set():
            return
        for name in BINNING_RESEND_PROPS:
            if name in self.props:
                self._broadcast_all(self._definitions(name))

    def stream_frame_bounds(self) -> dict[str, tuple[int, int]]:
        """CCD_STREAM_FRAME's (min, max) per element for the current CCD_FRAME and binning.

        X/Y follow the **current CCD_FRAME** divided by the binning, with the driver's rounding
        (measured 2026-11-18: with a 512 px frame, X was valid only from 0 to 511 = WIDTH - 1),
        while WIDTH/HEIGHT are the **sensor** divided by the binning (measured: 2x2 caps a
        3856 px sensor at 1928; a narrower CCD_FRAME does not shrink the largest stream frame the
        driver accepts, so a stream frame restored after a narrower frame still fits).
        ``stream_frame_size`` overrides the frame X/Y follow (a driver whose window limits never
        widen again).
        """
        if self.stream_frame_size:
            frame_w, frame_h = self.stream_frame_size
        else:
            frame = self.values("CCD_FRAME")
            try:
                frame_w = int(float(frame.get("WIDTH", self.width)))
                frame_h = int(float(frame.get("HEIGHT", self.height)))
            except (TypeError, ValueError):
                frame_w, frame_h = self.width, self.height
        window_w, window_h = self._binned_size(frame_w, frame_h)
        max_w, max_h = self._binned_size(self.width, self.height)
        return {"X": (0, max(0, window_w - 1)), "Y": (0, max(0, window_h - 1)),
                "WIDTH": (SENSOR_MIN, max_w), "HEIGHT": (SENSOR_MIN, max_h)}

    # ---- lifecycle
    def start(self) -> "StreamIndiServer":
        self._thread = threading.Thread(target=self._accept, name="stream-fake-indi", daemon=True)
        self._thread.start()
        if self.camera_busy_for_s > 0:               # the previous session's exposure, winding down
            timer = threading.Timer(self.camera_busy_for_s, self._end_winding)
            timer.daemon = True
            timer.start()
        if self.stream_on_at_connect:                # a session killed mid-stream left it On
            self._start_stream()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._stop_stream()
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

    # ---- implementation
    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                client, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._lock:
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
                self._blob_clients.discard(client.fileno())
            try:
                client.close()
            except OSError:
                pass

    def _handle(self, client: socket.socket, element) -> None:
        tag = element.tag
        if tag == "getProperties":
            device, name = element.get("device"), element.get("name")
            if device in (None, self.device):
                self._send_definitions(client, name)
            return
        if tag == "enableBLOB":
            mode = (element.text or "").strip()
            with self._lock:
                if mode in ("Also", "Only"):
                    self._blob_clients.add(client.fileno())
                else:
                    self._blob_clients.discard(client.fileno())
            return
        if tag not in ("newSwitchVector", "newNumberVector", "newTextVector"):
            return
        kind = tag[3:-6]
        name = element.get("name")
        values = {child.get("name"): (child.text or "").strip() for child in element}
        if name == self.stream_defs_on_write:
            with self._lock:
                held, self._held_definitions = self._held_definitions, []
            for holder, definitions in held:
                self._send(holder, definitions + definitions)
        with self._lock:
            self.commands.append((name, dict(values)))
            if time.monotonic() < self._busy_until:
                self._deferred.append((client, kind, name, dict(values)))   # applied after the
                return                                                       # binning follow-up
        self._dispatch(client, kind, name, values)

    def _dispatch(self, client, kind, name, values) -> None:
        if name == "CCD_VIDEO_STREAM":
            self._switch_stream(client, kind, values)
            return
        if name == "CCD_BINNING":
            self._set_binning(client, kind, values)
            return
        if name == "CCD_STREAM_FRAME":
            self._set_stream_frame(client, kind, values)
            return
        if name == "CCD_EXPOSURE":
            self._expose(client, kind, values)
            return
        if name == "CCD_ABORT_EXPOSURE":
            self._abort_exposure(client, kind, values)
            return
        state = "Ok"
        with self._lock:
            prop = self.props.setdefault(name, {})
            prop.update(values)
            if name == "CCD_FRAME":
                self._streamed_frame = dict(prop)
        self._echo(client, kind, name, values, state)

    def _switch_stream(self, client, kind, values) -> None:
        if self.ignore_stream_off and values.get("STREAM_ON") != "On":
            return
        before = self._definitions("CCD_VIDEO_STREAM")
        with self._lock:
            was_on = self.stream_on
            if values.get("STREAM_ON") == "On":
                self.props["CCD_VIDEO_STREAM"] = {"STREAM_ON": "On", "STREAM_OFF": "Off"}
                self.stream_on = True
                self.stream_starts += 1
                start = True
            else:
                self.props["CCD_VIDEO_STREAM"] = {"STREAM_ON": "Off", "STREAM_OFF": "On"}
                self.stream_on = False
                if was_on:
                    self.stream_stops += 1
                start = False
        self._echo(client, kind, "CCD_VIDEO_STREAM",
                   self.values("CCD_VIDEO_STREAM"), "Ok")
        if start:
            if self.stale_stream_off_def:
                self._send(client, before)
            self._start_stream()
        else:
            self._stop_stream()
            if self.stream_late_frame and not self.stream_silent:
                self._send_frame()          # the measured late frame after STREAM_OFF

    def _set_binning(self, client, kind, values) -> None:
        try:
            hor = int(float(values.get("HOR_BIN", 1)))
            ver = int(float(values.get("VER_BIN", 1)))
        except (TypeError, ValueError):
            self._echo(client, kind, "CCD_BINNING", values, "Alert")
            return
        with self._lock:
            self.binning_writes += 1
            refuse = (self.refuse_binning_after is not None
                      and self.binning_writes > self.refuse_binning_after)
        if refuse or not 1 <= hor <= self.bin_max or not 1 <= ver <= self.bin_max:
            self.refusals.append("CCD_BINNING range")
            self._send_message(client, f"Invalid range for Binning ({hor}x{ver})")
            self._echo(client, kind, "CCD_BINNING", self.values("CCD_BINNING"), "Alert")
            return
        with self._lock:
            self.props["CCD_BINNING"] = {"HOR_BIN": str(hor), "VER_BIN": str(ver)}
            if self._stream_frame_request is not None and "CCD_STREAM_FRAME" in self.props:
                # The stored request is in unbinned units; the property reads back -- and streams
                # -- the conversion for the new binning (measured 2026-11-18: a stored 0,0,3856,2180
                # reads 1928x1090 under 2x2).
                self.props["CCD_STREAM_FRAME"] = self._binned_stream_frame(self._stream_frame_request)
        self._send_binning_reduction_messages(client)   # the driver's own "Reducing" messages
        self._echo(client, kind, "CCD_BINNING", self.values("CCD_BINNING"), "Ok")
        if self.binning_followup_s > 0:
            with self._lock:
                self._busy_until = time.monotonic() + self.binning_followup_s
            timer = threading.Timer(self.binning_followup_s, self._binning_followup)
            timer.daemon = True
            timer.start()
        if self.binning_redefine_s > 0:
            timer = threading.Timer(self.binning_redefine_s, self._resend_binning_definitions)
            timer.daemon = True
            timer.start()                               # ... and re-sends def*Vectors later

    def _binning_followup(self) -> None:
        """The SV705C's late sets after a binning change, then the writes it queued (F3)."""
        if self._stop.is_set():
            return
        for name in ("CCD_FRAME", "CCD_STREAM_FRAME", "CCD_BINNING"):
            if name in self.props:
                children = "".join(f'<oneNumber name="{key}">{value}</oneNumber>'
                                   for key, value in self.values(name).items())
                self._broadcast_all(f'<setNumberVector device="{self.device}" name="{name}" '
                                    f'state="Ok">{children}</setNumberVector>')
        with self._lock:
            self._busy_until = 0.0
            queued, self._deferred = self._deferred, []
        for client, kind, name, values in queued:
            self._dispatch(client, kind, name, values)

    def _set_stream_frame(self, client, kind, values) -> None:
        try:
            width = int(float(values.get("WIDTH", 0)))
            height = int(float(values.get("HEIGHT", 0)))
            x = int(float(values.get("X", 0)))
            y = int(float(values.get("Y", 0)))
        except (TypeError, ValueError):
            self._echo(client, kind, "CCD_STREAM_FRAME", values, "Alert")
            return
        # The request is in unbinned units (measured 2026-11-18): the driver converts it for the
        # current binning and rounds the width down to a multiple of 8, the height to even,
        # saying so in the driver's own words ("Incompatible frame width 964px. Reducing by 4px.").
        request = {"X": str(x), "Y": str(y), "WIDTH": str(width), "HEIGHT": str(height)}
        hor, ver = self.binning()
        binned_w, binned_h = max(1, width // hor), max(1, height // ver)
        frame_w, frame_h = self._round_binned(binned_w, binned_h)
        if frame_w != binned_w:
            self._send_message(client, f"Incompatible frame width {binned_w}px. "
                                       f"Reducing by {binned_w - frame_w}px.")
        if frame_h != binned_h:
            self._send_message(client, f"Incompatible frame height {binned_h}px. "
                                       f"Reducing by {binned_h - frame_h}px.")
        effective = {"X": str(x // hor), "Y": str(y // ver),
                     "WIDTH": str(frame_w), "HEIGHT": str(frame_h)}
        bounds = self.stream_frame_bounds()
        for element, label in (("X", "Left (X)"), ("Y", "Top (Y)"),
                               ("WIDTH", "Width"), ("HEIGHT", "Height")):
            low, high = bounds[element]
            value = int(effective[element])
            if low <= value <= high:
                continue
            # the SV705C's own words, e.g. "Error: Invalid range for Left (X). Valid range is
            # from 0 to 511. Requested value is 1672"; the values stay put, the state goes Alert
            requested = int(float(values.get(element, 0)))
            self.refusals.append("CCD_STREAM_FRAME min" if value < low
                                 else "CCD_STREAM_FRAME range")
            self._send_message(client, f"Error: Invalid range for {label}. Valid range is from "
                                       f"{low} to {high}. Requested value is {requested}")
            self._echo(client, kind, "CCD_STREAM_FRAME", self.values("CCD_STREAM_FRAME"), "Alert")
            return
        previous = self.values("CCD_STREAM_FRAME")
        with self._lock:
            self._stream_frame_request = request
            self._streamed_frame = None
            self.props["CCD_STREAM_FRAME"] = effective
        if self.stale_stream_frame_readback:
            # measured 2026-11-18: the echo still showed 0,0,3856,2180 while the frames were
            # already 512x512; the real values arrive a moment later
            self._echo(client, kind, "CCD_STREAM_FRAME", previous, "Ok")
            timer = threading.Timer(self.stale_readback_s, self._echo_stream_frame)
            timer.daemon = True
            timer.start()
        else:
            self._echo(client, kind, "CCD_STREAM_FRAME", effective, "Ok")

    def _echo_stream_frame(self) -> None:
        values = self.values("CCD_STREAM_FRAME")
        children = "".join(f'<oneNumber name="{key}">{value}</oneNumber>'
                           for key, value in values.items())
        self._broadcast_all(f'<setNumberVector device="{self.device}" name="CCD_STREAM_FRAME" '
                            f'state="Ok">{children}</setNumberVector>')

    def _expose(self, client, kind, values) -> None:
        try:
            seconds = float(values.get("CCD_EXPOSURE_VALUE", 0))
        except (TypeError, ValueError):
            seconds = 0.0
        with self._lock:
            self.exposure_requests += 1
            stuck = (self.stuck_at_exposure is not None
                     and self.exposure_requests == self.stuck_at_exposure)
        self._echo(client, kind, "CCD_EXPOSURE", values, "Busy")

        def finish():
            time.sleep(max(0.0, seconds) + self.exposure_s)
            frame = self.values("CCD_FRAME")
            hor, ver = self.binning()          # R8: the real driver returns WIDTH/BINNING pixels
            try:
                width = int(float(frame.get("WIDTH", self.width))) // hor
                height = int(float(frame.get("HEIGHT", self.height))) // ver
            except (TypeError, ValueError):
                width, height = self.width // hor, self.height // ver
            width, height = max(SENSOR_MIN, width), max(SENSOR_MIN, height)
            with self._lock:
                self.exposures.append({"width": width, "height": height, "binning": (hor, ver)})
            payload = _fits(width, height, seconds)
            self._broadcast_blob(payload, ".fits", width, height)
            if stuck:
                # a stalled readout (soak 2026-11-18): the frame comes back but CCD_EXPOSURE
                # never returns to Ok; an abort clears it, unless abort_refused
                with self._lock:
                    self.busy = True
                return
            self._echo(client, kind, "CCD_EXPOSURE", values, "Ok")

        threading.Thread(target=finish, daemon=True).start()

    # ---- a camera left busy by an earlier session (measured 2026-11-08 / 2026-11-18) ----
    def _broadcast_exposure_state(self, state: str) -> None:
        values = self.values("CCD_EXPOSURE")
        children = "".join(f'<oneNumber name="{key}">{value}</oneNumber>'
                           for key, value in values.items())
        self._broadcast_all(f'<setNumberVector device="{self.device}" name="CCD_EXPOSURE" '
                            f'state="{state}">{children}</setNumberVector>')

    def _end_winding(self) -> None:
        """The previous session's interrupted exposure finished: CCD_EXPOSURE is Ok again."""
        with self._lock:
            if not self.busy:
                return
            self.busy = False
        self._broadcast_exposure_state("Ok")

    def _relapse_busy(self) -> None:
        """The SV705C's abort relapse: Idle at first, then Busy again ~2 s later, for good --
        unless a second abort arrived in the meantime (measured 2026-11-08)."""
        with self._lock:
            if not self.camera_stuck or self.aborts >= 2:
                return
            self.busy = True
        self._broadcast_exposure_state("Busy")

    def _abort_exposure(self, client, kind, values) -> None:
        with self._lock:
            busy = self.busy
            self.aborts += 1
            aborts = self.aborts
        self._echo(client, kind, "CCD_ABORT_EXPOSURE", {"ABORT": "On"}, "Ok")
        if not busy or self.abort_refused or self.camera_busy_for_s > 0:
            # nothing running, the driver ignores the abort, or it arrives while the interrupted
            # readout is still finishing (the driver silently ignores that one)
            return
        with self._lock:
            self.busy = False
            relapse = aborts == 1 and self.camera_stuck
        self._broadcast_exposure_state("Ok")             # Idle at first ...
        if relapse:
            timer = threading.Timer(2.0, self._relapse_busy)
            timer.daemon = True
            timer.start()

    def _start_stream(self) -> None:
        with self._lock:
            if self._stream_stop is not None:
                return
            self._stream_stop = stop = threading.Event()
        threading.Thread(target=self._stream_loop, args=(stop,), daemon=True).start()

    def _stop_stream(self) -> None:
        with self._lock:
            stop, self._stream_stop = self._stream_stop, None
        if stop is not None:
            stop.set()

    def _stream_loop(self, stop: threading.Event) -> None:
        interval = 1.0 / max(1.0, self.stream_fps)
        index = 0
        while not stop.wait(interval) and not self._stop.is_set():
            index += 1
            if self.stream_silent:
                continue
            self._send_frame(malformed=index <= self.stream_malformed)

    def _send_frame(self, *, malformed: bool = False) -> None:
        with self._lock:
            frame = dict(self.props.get("CCD_STREAM_FRAME") or {})
            if self._streamed_frame is not None:
                frame = self._binned_stream_frame(self._streamed_frame)
            depth = self.props.get("STREAM_FULL_DEPTH") or {}
            bit16 = self.stream_16bit and depth.get("FULL_DEPTH_16BIT") == "On"
            device = self.device
        try:
            width = int(float(frame.get("WIDTH", self.width)))
            height = int(float(frame.get("HEIGHT", self.height)))
        except (TypeError, ValueError):
            width, height = self.width, self.height
        if self.stream_wrong_size:
            width, height = self.width, self.height
        data = _stream_frame(width, height, 16 if bit16 else 8)
        if malformed:
            data = data[:-3] if len(data) > 3 else data + b"x"
        payload = base64.b64encode(data).decode("ascii")
        xml = (f'<setBLOBVector device="{device}" name="CCD1" state="Ok">'
               f'<oneBLOB name="CCD1" size="{len(data)}" format=".stream">{payload}</oneBLOB>'
               f'</setBLOBVector>')
        with self._lock:
            self.frames_sent += 1
        self._broadcast(xml)

    def _send_definitions(self, client: socket.socket, name: str | None = None) -> None:
        """The def*Vectors a client gets on getProperties -- as the measured burst.

        Measured 2026-11-19: the SV705C sends the core properties at once, then its stream set
        (``STREAM_DEFINITION_PROPS``) ``definitions_delay_s`` later and once more after the same
        delay.  A single-property request is answered whole, as the real driver does.
        """
        if name is not None:
            self._send(client, self._definitions(name))
            return
        core, stream = self._definition_groups()
        self._send(client, "".join(core))
        if self.stream_defs_on_write:
            with self._lock:
                self._held_definitions.append((client, "".join(stream)))
            return
        groups = [stream, stream]                    # the SV705C defines the stream set twice
        delay = max(0.0, self.definitions_delay_s)
        timer = threading.Timer(delay, self._send_definition_groups, args=(client, groups, delay))
        timer.daemon = True
        timer.start()

    def _send_definition_groups(self, client: socket.socket, groups: list[list[str]],
                                delay: float) -> None:
        """One group of the burst per tick, ``delay`` apart (see ``_send_definitions``)."""
        if not groups or self._stop.is_set():
            return
        self._send(client, "".join(groups.pop(0)))
        if groups:
            timer = threading.Timer(delay, self._send_definition_groups, args=(client, groups, delay))
            timer.daemon = True
            timer.start()

    def _definition_groups(self) -> tuple[list[str], list[str]]:
        """The burst split into (core, stream) def*Vector strings, the stream set last."""
        with self._lock:
            definitions = self._property_definitions()
        stream = [definitions.pop(name) for name in STREAM_DEFINITION_PROPS if name in definitions]
        return list(definitions.values()), stream

    def _definitions(self, name: str | None = None) -> str:
        parts = []
        for prop, values in self._property_definitions().items():
            if name is not None and prop != name:
                continue
            parts.append(values)
        if name is not None and not parts:
            return ""
        return "".join(parts)

    def _property_definitions(self) -> dict:
        with self._lock:
            props = {key: dict(value) for key, value in self.props.items()}
        stream_bounds = self.stream_frame_bounds()
        out = {}
        switches = {"CONNECTION", "UPLOAD_MODE", "CCD_FRAME_TYPE", "CCD_TRANSFER_FORMAT",
                    "CCD_COMPRESSION", "CCD_CAPTURE_FORMAT", "CCD_VIDEO_STREAM",
                    "STREAM_FULL_DEPTH", "CCD_STREAM_ENCODER", "CCD_ABORT_EXPOSURE"}
        numbers = {"CCD_INFO", "CCD_FRAME", "CCD_BINNING", "CCD_EXPOSURE", "CCD_CONTROLS",
                   "CCD_STREAM_FRAME", "STREAMING_EXPOSURE", "LIMITS", "STREAM_DELAY"}
        for prop, values in props.items():
            if prop == "CCD1":
                continue
            state = "Busy" if (prop == "CCD_EXPOSURE" and self.busy) else "Ok"
            children = "".join(f'<defSwitch name="{key}">{value}</defSwitch>'
                               for key, value in values.items())
            if prop in switches:
                out[prop] = (f'<defSwitchVector device="{self.device}" name="{prop}" state="{state}" '
                             f'rule="OneOfMany">{children}</defSwitchVector>')
                continue
            if prop in numbers:
                limits = {"min": "0", "max": "65535", "step": "1"}
                children = ""
                for key, value in values.items():
                    if prop == "CCD_STREAM_FRAME":
                        bounds = stream_bounds[key]
                        limits = {"min": str(bounds[0]), "max": str(bounds[1]), "step": "0"}
                    elif prop == "CCD_FRAME":
                        bounds = {"X": (0, self.width - 1), "Y": (0, self.height - 1),
                                  "WIDTH": (1, self.width), "HEIGHT": (1, self.height)}[key]
                        limits = {"min": str(bounds[0]), "max": str(bounds[1]), "step": "0"}
                    elif prop == "CCD_BINNING":
                        limits = {"min": "1", "max": str(self.bin_max), "step": "1"}
                    children += (f'<defNumber name="{key}" format="%.f" min="{limits["min"]}" '
                                 f'max="{limits["max"]}" step="{limits["step"]}">{value}</defNumber>')
                out[prop] = (f'<defNumberVector device="{self.device}" name="{prop}" state="{state}">'
                             f'{children}</defNumberVector>')
        out["CCD1"] = (f'<defBLOBVector device="{self.device}" name="CCD1" state="Ok">'
                       f'<defBLOB name="CCD1"/></defBLOBVector>')
        return out

    def _echo(self, client, kind: str, name: str, values: dict, state: str) -> None:
        child_tag = {"Switch": "oneSwitch", "Number": "oneNumber", "Text": "oneText"}[kind]
        children = "".join(f'<{child_tag} name="{key}">{value}</{child_tag}>'
                           for key, value in values.items())
        self._send(client, f'<set{kind}Vector device="{self.device}" name="{name}" '
                           f'state="{state}">{children}</set{kind}Vector>')

    def _send_message(self, client, text: str) -> None:
        self._send(client, f'<message device="{self.device}" message="{text}"/>')

    def _broadcast_blob(self, payload: bytes, fmt: str, width: int, height: int) -> None:
        data = base64.b64encode(payload).decode("ascii")
        xml = (f'<setBLOBVector device="{self.device}" name="CCD1" state="Ok">'
               f'<oneBLOB name="CCD1" size="{len(payload)}" format="{fmt}">{data}</oneBLOB>'
               f'</setBLOBVector>')
        self._broadcast(xml)

    def _broadcast(self, xml: str) -> None:
        with self._lock:
            clients = list(self._clients)
            wanted = set(self._blob_clients)
        for client in clients:
            try:
                if client.fileno() in wanted:
                    self._send(client, xml)
            except OSError:
                pass

    def _broadcast_all(self, xml: str) -> None:
        """To every connected client: property states change whether or not it wants BLOBs."""
        with self._lock:
            clients = list(self._clients)
        for client in clients:
            self._send(client, xml)

    def _send(self, client: socket.socket, xml: str) -> None:
        with self._lock:
            lock = self._send_locks.setdefault(client.fileno(), threading.Lock())
        with lock:
            try:
                client.sendall(xml.encode("utf-8"))
            except OSError:
                pass
