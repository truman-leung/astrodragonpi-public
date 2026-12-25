"""Fake INDI bits for the liveview worker tests: property dictionaries and scripted exposures.

``FakeIndiClient`` stands in for ``adp_indi.IndiClient`` in ``liveview.CameraSetup`` tests: it keeps
a property dict, records every vector a setter sends and echoes the values back. ``FakeExposure``
stands in for the client in ``liveview.expose_frame`` tests: it delivers one BLOB (or an Alert, or
nothing) the moment an exposure is sent.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

PI_DIR = Path(__file__).resolve().parents[3] / "pi"
if str(PI_DIR) not in sys.path:
    sys.path.insert(0, str(PI_DIR))

import adp_indi  # noqa: E402


def prop(kind, values, state="Ok", updates=1):
    return {"kind": kind, "state": state, "values": {key: str(value) for key, value in values.items()},
            "updates": updates}


class FakeIndiClient:
    """Minimal adp_indi.IndiClient stand-in for CameraSetup (and the stream source).

    It models the measured SV705C geometry (2026-11-18) when ``range_check=True``: ``CCD_FRAME``
    is in **unbinned sensor units** whatever the binning, ``CCD_STREAM_FRAME`` is written in the
    same unbinned units but reads back the *binned, rounded* size the driver will stream (width
    down to a multiple of 8, height to even: a 1928x1090 request under 2x2 becomes 960x544), and
    its limits follow the current ``CCD_FRAME`` divided by the binning -- X=1672 is refused with a
    512 px CCD_FRAME under 1x1 ("Invalid range for Left (X). Valid range is from 0 to 511").
    ``blobs``/``max_blobs``/``pump`` make it usable for ``StreamSource`` too: ``feed_blob``
    queues a stream frame the way the client would after a setBLOBVector, and
    ``stale_stream_frame_readback=True`` lags the CCD_STREAM_FRAME readback by one ``pump`` (the
    measured driver showed the old values while the frames were already the new size).
    """

    def __init__(self, properties=None, *, range_check=False, stale_stream_frame_readback=False):
        self.props = {(device, name): dict(spec, values=dict(spec["values"]))
                      for (device, name), spec in (properties or {}).items()}
        self.sets = []
        self.blob_modes = []
        self.last_definition_at = {}   # this fake's defs are "already received"; a CCD_BINNING
                                       # write records one (the SV705C re-sends its def*Vectors
                                       # ~35 ms after a binning change, measured 2026-11-19)
        self.fail_names = set()
        self.range_check = bool(range_check)
        self.stale_stream_frame_readback = bool(stale_stream_frame_readback)
        self.blobs = []
        self.scripted = []
        self.max_blobs = None
        self.closed = False
        self._stream_frame_pending = None
        # the stream-frame request in unbinned units, like CCD_FRAME; the property reads back (and
        # streams) the binned, rounded size
        stream = self.prop("SV705C", "CCD_STREAM_FRAME")
        frame = self.prop("SV705C", "CCD_FRAME")
        self._stream_frame_request = (dict(stream["values"]) if stream is not None
                                      else dict(frame["values"]) if frame else None)
        self._redefine_stream_limits()

    # reads
    def prop(self, device, name):
        return self.props.get((device, name))

    def state(self, device, name):
        spec = self.prop(device, name)
        return spec["state"] if spec else None

    def updates(self, device, name):
        spec = self.prop(device, name)
        return spec["updates"] if spec else 0

    def last_message(self, device):
        return ""

    # writes
    def new_vector(self, device, name, kind, values):
        spec = self.props.setdefault((device, name), prop(kind, {}, state="Ok", updates=0))
        if name == "CCD_STREAM_FRAME":
            self._stream_frame_request = {key: str(value) for key, value in values.items()}
            binned = self._binned_stream_frame(self._stream_frame_request)
            if self.stale_stream_frame_readback:
                self._stream_frame_pending = binned      # the readback lags one pump
            else:
                spec["values"].update(binned)
            spec["updates"] += 1
            return
        spec["values"].update({key: str(value) for key, value in values.items()})
        spec["updates"] += 1
        if name in ("CCD_BINNING", "CCD_FRAME"):
            self._redefine_stream_limits()
        if name == "CCD_BINNING":
            # the measured re-send of the frame/stream def*Vectors after a binning change; the
            # fake records it at the write itself (the real driver's is ~35 ms later)
            self.last_definition_at[device] = time.monotonic()
        if name == "CCD_BINNING" and self._stream_frame_request is not None:
            # the driver re-converts the stored request for the new binning (measured: the
            # stored 0,0,3856,2180 read back 1928x1090 under 2x2)
            spec2 = self.prop("SV705C", "CCD_STREAM_FRAME")
            if spec2 is not None:
                spec2["values"].update(self._binned_stream_frame(self._stream_frame_request))

    def _binning(self):
        spec = self.prop("SV705C", "CCD_BINNING")
        try:
            return (max(1, int(float(spec["values"].get("HOR_BIN", 1)))),
                    max(1, int(float(spec["values"].get("VER_BIN", 1)))))
        except (TypeError, ValueError):
            return 1, 1

    def _binned_stream_frame(self, values):
        """A CCD_STREAM_FRAME request (unbinned) -> the values the driver streams and reads back.

        Measured 2026-11-18: the request is divided by the binning and the width rounded down to
        a multiple of 8, the height to even (1928x1090 under 2x2 -> 964x545 -> 960x544); X/Y are
        divided the same way (0 stays 0).
        """
        hor, ver = self._binning()
        try:
            x = int(float(values.get("X", 0)))
            y = int(float(values.get("Y", 0)))
            width = int(float(values.get("WIDTH", 0)))
            height = int(float(values.get("HEIGHT", 0)))
        except (TypeError, ValueError):
            return {key: str(value) for key, value in values.items()}
        width, height = width // hor, height // ver
        return {"X": str(x // hor), "Y": str(y // ver),
                "WIDTH": str(width - width % 8), "HEIGHT": str(height - height % 2)}

    def _redefine_stream_limits(self):
        """The SV705C re-defines the stream frame's limits when CCD_FRAME or the binning changes.

        X/Y follow the current CCD_FRAME (unbinned) divided by the binning with the driver's
        rounding -- a 512 px CCD_FRAME under 1x1 gives X max 511, measured 2026-11-18 -- while
        WIDTH/HEIGHT are the sensor divided by the binning (2x2 caps a 3856 px sensor at 1928),
        so a narrower CCD_FRAME does not shrink the largest stream frame the driver accepts.
        """
        stream = self.prop("SV705C", "CCD_STREAM_FRAME")
        frame = self.prop("SV705C", "CCD_FRAME")
        info = self.prop("SV705C", "CCD_INFO")
        if stream is None or frame is None:
            return
        hor, ver = self._binning()
        try:
            width = int(float(frame["values"].get("WIDTH", 0))) // hor
            height = int(float(frame["values"].get("HEIGHT", 0))) // ver
            max_w = int(float(info["values"].get("CCD_MAX_X", width))) // hor if info else width
            max_h = int(float(info["values"].get("CCD_MAX_Y", height))) // ver if info else height
        except (TypeError, ValueError):
            return
        window_w, window_h = max(1, width - width % 8), max(1, height - height % 2)
        max_w, max_h = max(1, max_w - max_w % 8), max(1, max_h - max_h % 2)
        stream["limits"] = {"X": {"min": "0", "max": str(window_w - 1)},
                            "Y": {"min": "0", "max": str(window_h - 1)},
                            "WIDTH": {"min": "10", "max": str(max_w)},
                            "HEIGHT": {"min": "10", "max": str(max_h)}}

    def _refused(self, name, values):
        """The driver's range check, on the binned values it would compare (see the class doc)."""
        if not self.range_check or name not in ("CCD_FRAME", "CCD_STREAM_FRAME"):
            return None
        if name == "CCD_FRAME":
            info = self.prop("SV705C", "CCD_INFO")
            max_x = int(float(info["values"]["CCD_MAX_X"])) if info else 0
            width = int(float(values.get("WIDTH", 0)))
            if max_x and width > max_x:            # CCD_FRAME is unbinned: it cannot pass the sensor
                return f"Invalid range for Width ({width} > {max_x})"
            return None
        stream = self.prop("SV705C", "CCD_STREAM_FRAME")
        limits = (stream or {}).get("limits") or {}
        binned = self._binned_stream_frame(values)
        for element, label in (("X", "Left (X)"), ("Y", "Top (Y)"),
                               ("WIDTH", "Width"), ("HEIGHT", "Height")):
            spec = limits.get(element) or {}
            try:
                low, high = int(float(spec["min"])), int(float(spec["max"]))
                value = int(float(binned[element]))
                requested = int(float(values.get(element, 0)))
            except (KeyError, TypeError, ValueError):
                continue
            if low <= value <= high:
                continue
            return (f"Invalid range for {label}. Valid range is from {low} to {high}. "
                    f"Requested value is {requested}")
        return None

    def set_and_confirm(self, device, name, kind, values, timeout=5.0):
        if name in self.fail_names:
            raise adp_indi.IndiError(f"{name} refused")
        refusal = self._refused(name, values)
        if refusal:
            raise adp_indi.IndiError(f"{name}: {refusal}")
        self.sets.append((name, {key: str(value) for key, value in values.items()}))
        self.new_vector(device, name, kind, values)

    def number_readback(self, name, elements, device="SV705C"):
        spec = self.prop(device, name)
        if spec is None:
            return None
        try:
            return {element: int(float(spec["values"][element])) for element in elements}
        except (KeyError, TypeError, ValueError):
            return None

    def enable_blob(self, device, mode, name=None):
        self.blob_modes.append((device, mode, name))

    def feed_blob(self, data, *, fmt=".stream", device="SV705C"):
        """Queue a BLOB like the client's parser would; honours ``max_blobs``."""
        self.feed_blob_item({"device": device, "name": "CCD1", "element": "CCD1", "format": fmt,
                             "data": data})

    def script_blob(self, data, *, fmt=".stream", device="SV705C"):
        """A frame the driver sends while the client waits: it arrives on the next pump."""
        self.scripted.append({"device": device, "name": "CCD1", "element": "CCD1", "format": fmt,
                              "data": data})

    def pump(self, timeout):
        if self._stream_frame_pending is not None:           # the lagging readback catches up
            spec = self.props.setdefault(("SV705C", "CCD_STREAM_FRAME"),
                                         prop("Number", {}, state="Ok", updates=0))
            spec["values"].update(self._stream_frame_pending)
            spec["updates"] += 1
            self._stream_frame_pending = None
        while self.scripted:
            self.feed_blob_item(self.scripted.pop(0))

    def feed_blob_item(self, item):
        self.blobs.append(item)
        if self.max_blobs is not None and len(self.blobs) > self.max_blobs:
            del self.blobs[:len(self.blobs) - self.max_blobs]

    def close(self):
        self.closed = True

    def wait_until(self, condition, timeout, what):
        if not condition():
            raise adp_indi.IndiError(f"timed out: {what}")

    def sent(self, name):
        return [values for sent_name, values in self.sets if sent_name == name]


class FakeExposure:
    """Scripted adp_indi client for one expose_frame() call.

    ``busy=True`` makes CCD_EXPOSURE read Busy until ``clear_busy()`` is called (a stalled previous
    readout; the caller's clear_busy callback does that).
    """

    def __init__(self, *, data=b"FITS-DATA", fmt=".fits", alert=False, silent=False,
                 device="dev", busy=False):
        self.data = data
        self.fmt = fmt
        self.alert = alert
        self.silent = silent
        self.device = device
        self.busy = bool(busy)
        self.blobs = []
        self.messages = []
        self.sent = []
        self._updates = {(device, "CCD_EXPOSURE"): 1}
        self._state = "Ok"

    def state(self, device, name):
        if name == "CCD_EXPOSURE" and self.busy:
            return "Busy"
        return self._state

    def clear_busy(self):
        """The camera came back idle (the abort/settle ``clear_stuck_exposure`` performs)."""
        self.busy = False

    def updates(self, device, name):
        return self._updates.get((device, name), 0)

    def new_vector(self, device, name, kind, values):
        self.sent.append((name, dict(values)))
        if name != "CCD_EXPOSURE":
            return
        self._updates[(device, name)] = self._updates.get((device, name), 0) + 1
        if self.alert:
            self._state = "Alert"
            return
        self._state = "Ok"
        if not self.silent:
            self.blobs.append({"device": device, "name": "CCD1", "element": "CCD1",
                               "format": self.fmt, "data": self.data})

    def wait_until(self, condition, timeout, what):
        if not condition():
            raise adp_indi.IndiError(f"timed out after {timeout:g} s waiting for {what}")

    def last_message(self, device):
        return ""
