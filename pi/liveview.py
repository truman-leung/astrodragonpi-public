#!/usr/bin/env python3
"""liveview -- ADP live-view worker (numpy + pillow), a child process of adp_liveview_api.

Started by the app server (``adp_liveview_api``) under the pinned uv command

    uv run --offline --no-project --python 3.14 --managed-python \
        --with numpy==2.5.3 --with pillow==12.3.0 python liveview.py --spool DIR ...

one at a time, killed when the stream stops. It talks INDI through ``adp_indi`` with BLOBs enabled
for its camera device only, and never connects or moves the mount.

Spool protocol (the glue writes, the worker reads; the worker writes, the glue reads)
-------------------------------------------------------------------------------------
The spool directory is the only channel between the worker and the glue (no pipe):

* in  ``settings.json`` -- atomic JSON written by the glue before the worker starts and again on
  every ``POST /api/liveview/settings``::

      {"generation": 3, "exposure_s": 0.5, "gain": 260, "offset": 10,
       "roi": {"cx": 1928, "cy": 1090, "size": 512} | null,   # null = full-frame overview
       "fps_max": 4.0, "stretch": {"mode": "auto"} | {"mode": "manual", "black": 900, "white": 6000},
       "color": false}                                        # false = grey (night red), true = RGB

  The worker re-reads it before every frame and applies what changed. ``roi`` is in camera pixels,
  centre plus even size; the worker rounds it even and clamps it to the frame. ``color`` switches
  the display to the white-balanced RGB superpixel (below); it is opt-in and the default is grey.
  A camera-facing change (view/ROI, exposure, gain/offset, ``fps_max``, or colour where it flips
  the capture path) stops the stream, applies and restarts it; a render-only change (the stretch
  and the region view's colour) is applied by the render path alone (N1).
* in  ``heartbeat`` -- touched by the glue every ~2 s while the session is alive. When it is older
  than ``--heartbeat-timeout`` (default 15 s; the app server died) the worker restores the camera
  and exits, so a SIGKILLed server cannot leave the camera streaming.
* out ``status.json`` -- atomic JSON: ``{"state": "connecting"|"streaming"|"frame_error"|"stopped"|
  "error", "pid", "camera": {"width", "height", "bayer"}, "roi_mode": "hardware"|"software"|"none",
  "capture": "stream"|"exposure", "stream_note", "depth_bits", "interval_ms", "error", "frames",
  "seq", "settings"}``.
* out ``latest.json`` -- the newest frame's metadata (also the frame's ``meta`` object below), and
  ``frame-%06d.jpg`` -- the JPEG itself, written before ``latest.json`` so a reader that sees the
  metadata sees the file. The newest ``KEEP_FRAMES`` frames are kept; older ones are deleted.

Frame metadata (``latest.json``, mirrored in the HTTP headers and the ``liveview`` SSE event):
``seq``, ``mono_s``, ``at``, ``file``, ``jpeg_bytes``, ``exposure_s``, ``gain``, ``offset``,
``mode`` ("roi"|"overview"), ``roi_mode`` ("hardware"|"software"|"none"), ``roi`` (effective,
camera px), ``image`` ({"width","height","bin"} of the JPEG), ``camera`` ({"width","height","bayer"}),
``peak_adu``, ``saturated``, ``sat_threshold_adu``, ``stars``, ``hfr_px``, ``fwhm_arcsec``,
``star`` (``stars`` counts the sources that clear the noise, and ``hfr_px``/``fwhm_arcsec``/``star``
are null when none does: a capped, starless or hot-pixel frame reports no HFR at all),
``hfr_best_px``, ``hfr_best_seq``, ``stretch``, ``frame_ms`` (this frame's exposure +
readout + processing), ``interval_ms`` (start-to-start time since the previous frame, the
achieved update interval; the first frame reports its own ``frame_ms``), ``capture``
("stream"|"exposure") and ``depth_bits`` (16 for FITS frames; 8 or 16 for stream frames).

Stream mode (docs/design/liveview-stream-2026-11-15.md)
------------------------------------------------------
The camera's own video stream is used when the driver offers ``CCD_VIDEO_STREAM``,
``CCD_STREAM_FRAME`` and ``STREAMING_EXPOSURE``, the exposure is at most 2 s and
``ADP_LIVEVIEW_STREAM`` is not ``0`` (design decision 2); otherwise, and after a fallback, the
session uses single exposures exactly as before. ``capture`` says which path is live and
``stream_note`` says why it is not streaming. Two shapes (decision 1): the **region** view is an
unbinned stream of the ROI (``CCD_BINNING`` 1x1, so the GRBG mosaic survives and
``superpixel``/``superpixel_rgb`` work unchanged) and the **overview** is the full frame binned
2x2 at the camera (1928x1090 on the SV705C), then software binned 4x instead of 8x so the JPEG
(482x272) and the ``overview`` metadata keep today's size and meaning. A camera-binned overview is
treated as grey (decision 7): the 2x2 block is already one value, and the binned mosaic is not
known to be GRBG, so the colour overview keeps using single exposures.  Never an unbinned
full-frame stream (decision 1).

The stream's exposure is ``STREAMING_EXPOSURE``, its rate ``LIMITS_PREVIEW_FPS`` from ``fps_max``
(clamped 1..6, decision 5); the encoder is RAW and the depth default is **8-bit**:
``STREAM_FULL_DEPTH`` is set to ``FULL_DEPTH_8BIT`` until bench B26 step 5 passes at 16-bit
(R3, 2026-11-15 review); ``ADP_LIVEVIEW_STREAM_16BIT=1`` asks for ``FULL_DEPTH_16BIT`` instead and
the first frame decides (2 bytes per pixel, accepted; 1 byte and the 8-bit ceiling applies, frames
scaled by ``STREAM_8BIT_SCALE`` -- 64 -- into 16-bit-equivalent ADU, N2).  Only the newest frame is
ever taken (``max_blobs``,
decision 4).  If no frame arrives within 5 s of ``STREAM_ON``, five frames in a row are malformed,
or the stream stalls for 10 s mid-session, the stream is switched off and the session stays on
single exposures (decision 3).  The depth is never written while the stream runs: the snapshot
restore (below) puts the driver's own depth back once the stream is off.  ``STREAM_OFF`` is a
safety invariant like ``MOTION_*`` Off: every
exit path -- normal stop, error, signal, a camera-facing settings change, fallback -- switches it
off, waits for the driver (bounded), drains the late frame, and restores the snapshot with
``CCD_BINNING`` first (decision 8); a restore that fails exits non-zero so the app raises an error
alert.  A settings change stops and restarts the stream only when it is camera-facing (the
view/ROI, ``exposure_s``, gain/offset, ``fps_max`` when it changes the driver's throttle, and
colour when it flips the capture path); the stretch, the zoom and the region view's colour change
the render only and never touch the camera (N1, 2026-11-16 review).

Pacing: exposures are strictly sequential -- the next exposure is sent only after the previous
BLOB has arrived and been processed -- so ``interval_ms`` is ``max(1/fps_max, exposure + readout +
processing)`` and no exposure is ever queued.  In stream mode the driver's preview limit does the
throttling and the worker paces at ``1/fps_max`` as well.  The default ``fps_max`` is 4; the API
allows up to 6 (167 ms), which needs a short exposure and a hardware ROI, and 0.2 (5 s).  In
exposure mode the full-frame overview ignores ``fps_max`` and stays at one frame per 3 s; in
stream mode the app asks the overview for 2 fps (3 before 2026-11-18: the heat amends decision 1
of the stream design).

Colour view (``"color": true``)
-------------------------------
The display switches to the RGB superpixel of the same 2x2 GRBG block -- R (top-right), mean of the
two G sites, B (bottom-left) -- white-balanced per channel: each channel's background (median) is
scaled to the grey background (clamped to 0.1..10 so a dead channel cannot be multiplied into
noise), then the same auto/manual stretch applies with one black/white pair linked across all
channels. A neutral frame keeps scales of 1.0. HFR and star finding always stay on the grey view
(``superpixel``), and the frame metadata carries ``color`` and, when colour is on, ``white_balance``
(``{background, scale, target}``). Captures are untouched: the colour view is for framing and
daytime focus only.

HFR / FWHM
----------
The grey view is a 2x2 Bayer superpixel (mean of the four GRBG block pixels, one grey pixel per 2x2
camera block). HFR is the half-flux radius of the brightest *unsaturated* star, measured on that
grey view with a sub-pixel centroid: pixels are sorted by their distance to the centroid and the
radius where the cumulative flux reaches half of the window's flux is interpolated.
``hfr_px`` (and the ``X-HFR-Px`` header) is in original camera pixels = superpixel HFR x 2; the
overview is 8x software binned, so there ``hfr_px`` = display HFR x 8. For a Gaussian profile the
FWHM is exactly 2 x HFR, so ``fwhm_arcsec`` = 2 x ``hfr_px`` x 0.5001 (the SV705C's ASTAP-measured
0.5001"/px scale, toolkit CAMERA_DEFAULTS). At this scale FWHM_arcsec is within 0.02 % of HFR in
camera pixels; both are reported so the UI can show either. ``saturated`` means the frame's peak
pixel is at or above ``SAT_THRESHOLD_ADU`` (60000); stars whose camera pixels reach that threshold
are never chosen as the HFR star. "Best so far" is the smallest ``hfr_px`` since the settings
generation last changed (a new ROI is a different star). In the 8x-binned overview the HFR is
indicative only: a tight PSF is undersampled there, so its value sits on the pixel-grid floor
(2-8 camera px) and a focus trend must be read from a ROI frame.

Camera settings are restored
----------------------------
The worker snapshots, before its first change, every property it touches -- ``UPLOAD_MODE``,
``CCD_FRAME_TYPE``, ``CCD_TRANSFER_FORMAT``, ``CCD_COMPRESSION``, ``CCD_CAPTURE_FORMAT``,
``CCD_BINNING``, ``CCD_FRAME``, ``CCD_STREAM_FRAME``, ``STREAMING_EXPOSURE``, ``LIMITS``,
``CCD_STREAM_ENCODER``, ``STREAM_FULL_DEPTH``, gain/offset (``CCD_CONTROLS`` elements or the
``CCD_GAIN``/``CCD_OFFSET`` properties); never ``CCD_EXPOSURE`` (writing it starts an exposure)
and never ``CCD_VIDEO_STREAM`` (it is switched off explicitly instead) -- and writes the snapshot
back on every exit path (SIGINT, SIGTERM, heartbeat loss, frame-failure give-up, normal end) in
``RESTORE_ORDER``, ``CCD_BINNING`` first. ``CCD_BINNING`` itself is never restored to the
snapshot: it always goes back to 1x1 (logging when the snapshot was not 1x1), because ADP never
wants a binned camera outside an overview stream and the driver's saved config can carry a 2x2
surviving a Restart KStars (R5, 2026-11-15 review). It also switches the stream off and drains
the late frame first, aborts a running exposure, and disconnects the camera when it was the one
that connected it. A property that cannot be restored is logged and makes the worker exit
non-zero, so the app raises an error alert rather than leaving the camera binned or streaming.
If the driver offers no ``CCD_FRAME``/``CCD_BINNING``, or ignores the requested ROI (readback
mismatch), the worker falls back to software ROI on full frames (``--software-roi`` forces it);
the fallback is reported in ``roi_mode`` and is the R2 path in docs/specs/09-webapp-design.md.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import signal
import sys
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import adp_indi  # noqa: E402  (the shared stdlib INDI XML client, T7)

SUPERPIXEL = 2                  # grey pixel per 2x2 Bayer block
OVERVIEW_BIN = 8                # overview: 8x software binning = 2x superpixel x 4x block mean
PIXEL_SCALE_ARCSEC = 0.5001     # SV705C effective scale (toolkit CAMERA_DEFAULTS)
FWHM_FROM_HFR = 2.0             # Gaussian: FWHM = 2 x half-flux radius
SAT_THRESHOLD_ADU = 60000       # at/above this a camera pixel is treated as clipped
SATURATION_ADU = 65520          # ... but this is where the SV705C really saturates: the driver
                                # reports the 12-bit levels x16 (4095 x 16; every raw value is a
                                # multiple of 16, measured 2026-11-12), so 65520 is full scale
STATS_STRIDE = 8                # frame_statistics: sample every 8th green pixel per Bayer phase
HFR_BOX = 13                    # superpixel window for the centroid and the HFR
KEEP_FRAMES = 12                # frame-N.jpg files kept in the spool

# Star finding on a real frame (bench 2026-11-09: a capped SV705C noise/hot-pixel frame at gain 260,
# 0.5 s reported `stars: 6, hfr_px 8.474`; a hot pixel is 1-2 camera pixels, a real PSF covers
# several, so the finder must not report either as a star).
STAR_MIN_SNR = 8.0              # a source's peak must clear the sky's robust MAD sigma by this much
STAR_MIN_ABOVE_ADU = 40.0       # ... or this many ADU, whichever is more (a low-noise frame)
STAR_FOOTPRINT_SIGMA = 3.0      # camera pixels above sky + this sigma form the source footprint
STAR_MIN_FOOTPRINT_PX = 4       # ... and a star needs this many connected ones (hot pixels: 1-2)
STAR_MAX_HFR_SP_PX = 3.0        # a wider half-flux radius (display px) is a blob, not a PSF: this is
                                # 6 camera px in the region view and 24 in the binned overview
DEFAULT_QUALITY = 84
AUTO_STRETCH_WHITE_PERCENTILE = 99.9   # a hot/saturated pixel must not set the white point
AUTO_STRETCH_BLACK_SIGMA = 3.0         # black sits this many sigma below the sky median
AUTO_STRETCH_WHITE_SIGMA = 20.0        # ... and white at least this many sigma above black, so a
                                       # uniform dark frame shows a dim noise field, not solid black
AUTO_STRETCH_BLACK_MARGIN_ADU = 8.0    # always keep black strictly below the sky median
AUTO_STRETCH_MIN_SPAN_ADU = 16.0       # never stretch over less than this, so black < white holds
AUTO_STRETCH_BLACK_MAX_ADU = 32767.0   # cap the black point: a near-saturated over-exposed frame
                                       # renders bright/white instead of collapsing to black
DEFAULT_SETTINGS = {"exposure_s": 0.5, "gain": 260, "offset": 10, "roi": None,
                    "fps_max": 4.0, "stretch": {"mode": "auto"}, "color": False}
OVERVIEW_PERIOD_S = 3.0         # exposure-mode overview budget: at most one frame per 3 s (design 4.5)
FRAME_OVERHEAD_S = 0.12         # pacing headroom over the exposure itself
EXPOSURE_LIMITS = (0.001, 30.0)
FPS_LIMITS = (0.2, 6.0)         # 167 ms .. 5 s; exposures are never queued, so the achieved rate
                                # is bounded by exposure + readout + processing (design 4.5,
                                # amended 2026-11-15: the stream raises the ceiling to 6)
IDLE_TIMEOUT_S = 10.0           # camera to be idle before an exposure
READY_TIMEOUT_S = 10.0          # CCD_EXPOSURE back to Ok after the BLOB
FRAME_EXTRA_S = 15.0            # BLOB wait beyond the exposure (adp_indi uses 60 s for captures)
MAX_CONSECUTIVE_FRAME_ERRORS = 5

# --- the camera's video-stream mode (docs/design/liveview-stream-2026-11-15.md) --------------------
STREAM_PROPS = ("CCD_VIDEO_STREAM", "CCD_STREAM_FRAME", "STREAMING_EXPOSURE")
STREAM_FRAME_MIN = 10           # the driver's stream frame WIDTH/HEIGHT min="10" (measured 2026-11-18)
STREAM_FORMAT = ".stream"       # RAW stream BLOBs; MJPEG (.stream_jpg) is never used
STREAM_BYTE_ORDER = "<"         # 16-bit stream frames are little-endian (measured on the SV705C,
                                # 2026-11-15: values are the 12-bit levels x16, low byte first)
STREAM_EXPOSURE_MAX_S = 2.0     # decision 2: a longer exposure uses single exposures
STREAM_FPS_LIMITS = (1.0, 6.0)  # LIMITS_PREVIEW_FPS and the stream pacing (decision 5)
STREAM_FIRST_FRAME_S = 5.0      # decision 3: no frame within this of STREAM_ON -> fall back
STREAM_STALL_S = 10.0           # ... and no frame at all for this long mid-session -> fall back
STREAM_OFF_WAIT_S = 3.0         # bounded wait for the driver to confirm STREAM_OFF (decision 8)
STREAM_DRAIN_S = 0.5            # one late frame can still arrive after STREAM_OFF: drain and drop
STREAM_MAX_BLOBS = 1            # newest frame only: a slow render must never build a backlog (4)
STREAM_8BIT_SCALE = 64          # 8-bit stream value x 64 = 16-bit-equivalent ADU (N2; measured on a
                                # dark flat scene only: HANDOFF c666e41, 8-bit 78 vs 16-bit 5040 --
                                # linearity over the range is unverified, bench B26 checks it)
STREAM_8BIT_CEILING_ADU = 255 * STREAM_8BIT_SCALE   # where an 8-bit frame clips (16 320 ADU = 12-bit
                                # level 1020 of 4095); not the sensor's own saturation (65 520)
STREAM_DEPTH_DEFAULT = "FULL_DEPTH_8BIT"     # R3: 8-bit until bench B26 step 5 passes at 16-bit
STREAM_16BIT_ENV = "ADP_LIVEVIEW_STREAM_16BIT"   # =1 asks for FULL_DEPTH_16BIT instead

# --- the driver's definition burst -----------------------------------------------------------------
# Measured 2026-11-19 on the SV705C (`/tmp/watch_props.py` + `redefine_probe.py`): the driver never
# deletes a property.  When a client connects it sends its def*Vectors in a ~15 ms burst -- the core
# properties first, the stream set (CCD_VIDEO_STREAM/CCD_STREAM_FRAME/STREAMING_EXPOSURE among it)
# last and defined twice -- and a CCD_BINNING write at most makes it re-send def*Vectors ~35 ms
# later.  The 2026-11-18 premise that a binning change deletes them was wrong; what the soak really
# caught was this burst: a worker that read presence right after connecting saw "the driver has no
# CCD_VIDEO_STREAM/CCD_STREAM_FRAME/STREAMING_EXPOSURE" on 9 of 10 fresh overview starts (soak 2:
# 21 of 30).  So: wait for the burst to settle before deciding from presence, and for the measured
# re-send to settle before the step after a CCD_BINNING write.
DEFINITIONS_SETTLE_S = 3.0      # bounded wait...
DEFINITIONS_QUIET_S = 0.3       # ... what "settled" means: no def*Vector for the device this long
BINNING_FOLLOWUP_S = 1.5        # F3 (review 2026-11-18): after a CCD_BINNING write the SV705C
                                # sends a late set CCD_FRAME (its *old* value) 0.55-0.85 s later and
                                # applies writes received meanwhile only after it (watched on the Pi
                                # 2026-11-19); wait for that update, bounded, before the frame writes
FRAME_CONFIRM_S = 1.5           # an ROI readback that disagrees: wait this long for the driver to
                                # apply it, then re-write once, before falling back to software ROI
RESTORE_CONFIRM_S = 1.5         # the restored binning and frames must read back within this


def stream_fps_element(fps):
    """``LIMITS_PREVIEW_FPS`` as the driver gets it: clamped to 1..6 and rounded (decision 5).

    N1 (2026-11-16 review): a ``fps_max`` change only counts as camera-facing when this value
    changes; the frame pacing uses the raw ``fps_max`` on the next frame and needs no restart.
    """
    return int(round(min(max(float(fps), STREAM_FPS_LIMITS[0]), STREAM_FPS_LIMITS[1])))


def stream_fps_limit(fps):
    """``LIMITS_PREVIEW_FPS`` as written: the paced rate plus one, clamped to 1..6 (F4).

    Review 2026-11-18 F4, measured on the Pi 2026-11-19: a driver throttle equal to the rate the
    exposure allows (0.5 s -> 2 fps, the overview default) makes the SV705C drop every other frame
    on jitter -- fps_max 2 delivered a frame every ~950 ms, 3 and 4 every ~480 ms.  The worker
    paces at ``fps_max`` itself, so the driver only needs not to throttle below it."""
    return int(min(stream_fps_element(fps) + 1, STREAM_FPS_LIMITS[1]))


def stream_depth_element():
    """The ``STREAM_FULL_DEPTH`` element to ask for: 8-bit, or 16-bit with
    ``ADP_LIVEVIEW_STREAM_16BIT=1``.

    R3 (2026-11-15 review): the driver wedged during focusing three times, twice at 16-bit; until
    bench B26 step 5 passes at 16-bit the stream asks for 8-bit.  The env override brings 16-bit
    back for that bench step (and for a driver that ignores the 8-bit request the first frame
    still decides: 2 bytes per pixel are accepted as 16-bit).
    """
    if os.environ.get(STREAM_16BIT_ENV, "").strip() == "1":
        return "FULL_DEPTH_16BIT"
    return STREAM_DEPTH_DEFAULT


class Stopped(Exception):
    """The stop flag was set (SIGINT/SIGTERM/heartbeat) while waiting."""


# --- FITS and image maths --------------------------------------------------------------------------

def parse_fits(data):
    """FITS BLOB -> (uint16 pixels (H,W), header cards). Validated with adp_indi.fits_check."""
    info = adp_indi.fits_check(data)            # raises FrameError for an unusable frame
    end = None
    cards = {}
    for offset in range(0, min(len(data), 2880 * 40), 80):
        card = data[offset:offset + 80].decode("ascii", "replace")
        key = card[:8].strip()
        if key == "END":
            end = offset
            break
        if card[8:10] == "= ":
            raw = card[10:].strip()
            cards[key] = raw.split("'")[1].strip() if raw.startswith("'") else raw.split("/")[0].strip()
    if end is None:
        raise ValueError("FITS header has no END card")
    header_bytes = (end // 2880 + 1) * 2880     # the same block rule adp_indi.fits_check uses
    width, height = info["width"], info["height"]
    raw = np.frombuffer(data, dtype=">i2", count=width * height, offset=header_bytes)
    bzero = int(float(cards.get("BZERO") or 32768.0))
    pixels = raw.astype(np.int32) + bzero
    return np.clip(pixels, 0, 65535).astype(np.uint16).reshape(height, width), cards


def stream_supported(client, device):
    """True when the driver offers the three properties the stream mode needs (design decision 2)."""
    return all(client.prop(device, name) is not None for name in STREAM_PROPS)


def decode_stream_frame(data, width, height, *, fmt=STREAM_FORMAT, byteorder=STREAM_BYTE_ORDER):
    """A ``.stream`` BLOB -> (uint16 pixels (H,W), depth_bits); FrameError for anything else.

    The RAW stream frame is the headerless Bayer mosaic: exactly ``WIDTH x HEIGHT`` bytes (8-bit)
    or ``2 x WIDTH x HEIGHT`` (16-bit).  8-bit values are scaled by ``STREAM_8BIT_SCALE`` (64) into
    16-bit-equivalent ADU, so an 8-bit 255 clips at 16 320 ADU (N2, 2026-11-16 review; the old
    x256 scale read a quarter-bright star as saturated).  The factor is measured on a dark flat
    scene only -- 8-bit median 78 against 16-bit 5040 on the Pi, HANDOFF ``c666e41`` -- so the
    linearity over the range is unverified; bench B26 checks it on a star.  The 16-bit byte order
    was measured on the SV705C on 2026-11-15: little-endian (the 12-bit levels x16, low byte
    first).
    """
    width, height = int(width), int(height)
    if fmt != STREAM_FORMAT:
        raise adp_indi.FrameError(f"driver sent format {fmt!r}, expected {STREAM_FORMAT}")
    if width <= 0 or height <= 0:
        raise adp_indi.FrameError(f"stream frame size {width}x{height} is not usable")
    pixels = width * height
    if len(data) == pixels:
        raw = np.frombuffer(data, dtype=np.uint8)
        return (raw.astype(np.uint16) * STREAM_8BIT_SCALE).reshape(height, width), 8
    if len(data) == 2 * pixels:
        raw = np.frombuffer(data, dtype=np.dtype(byteorder + "u2"))
        return raw.astype(np.uint16).reshape(height, width), 16
    raise adp_indi.FrameError(f"stream frame is {len(data)} B; expected {pixels} B (8-bit) or "
                              f"{2 * pixels} B (16-bit) for {width}x{height}")


def superpixel(pixels):
    """2x2 Bayer block mean (the GRBG superpixel): one grey pixel per 2x2 camera block."""
    height, width = pixels.shape
    h2, w2 = height - height % SUPERPIXEL, width - width % SUPERPIXEL
    blocks = pixels[:h2, :w2].astype(np.uint32).reshape(h2 // SUPERPIXEL, SUPERPIXEL,
                                                         w2 // SUPERPIXEL, SUPERPIXEL)
    return blocks.sum(axis=(1, 3), dtype=np.uint32).astype(np.float32) / (SUPERPIXEL * SUPERPIXEL)


def superpixel_rgb(pixels):
    """2x2 GRBG block -> RGB (R, mean G, B), one colour pixel per 2x2 camera block.

    The GRBG block is  G R
                       B G
    so R = top-right, G = mean of top-left and bottom-right, B = bottom-left. The output is
    float32 in ADU; the caller white-balances and stretches it. HFR and star finding never use
    this view: they stay on ``superpixel`` (the grey mean).
    """
    height, width = pixels.shape
    h2, w2 = height - height % SUPERPIXEL, width - width % SUPERPIXEL
    blocks = pixels[:h2, :w2].astype(np.uint32).reshape(h2 // SUPERPIXEL, SUPERPIXEL,
                                                         w2 // SUPERPIXEL, SUPERPIXEL)
    r = blocks[:, 0, :, 1].astype(np.float32)
    g = (blocks[:, 0, :, 0].astype(np.float32) + blocks[:, 1, :, 1].astype(np.float32)) / 2.0
    b = blocks[:, 1, :, 0].astype(np.float32)
    return np.stack([r, g, b], axis=-1)


def frame_statistics(pixels, *, stride=STATS_STRIDE) -> dict:
    """The exposure numbers of a raw camera frame: green sky level + saturation.

    ``{"sky_adu", "sky_pct", "saturated_pct"}``.  ``sky_adu`` is the median of the green Bayer
    pixels (GRBG: the even-even and odd-odd phases, pooled) in 16-bit ADU; ``sky_pct`` is that
    level as a percentage of ``SATURATION_ADU``; ``saturated_pct`` is the percentage of *all*
    pixels at or above ``SATURATION_ADU``.  Both are measured on the raw pixels, before any white
    balance or stretch, so the grey and colour renders of one frame report identical numbers.

    The median runs on a subsample: every ``stride``-th pixel of each green phase (~262k of 8.4M
    pixels of a full 3856x2180 frame).  A full-frame median costs on the order of 100 ms on the
    Pi 4 while the preview render budget is a few hundred ms, and stride 8 keeps the cost a few
    milliseconds; an even stride keeps the Bayer phases aligned.  The saturation fraction is a
    single vectorised comparison over the full frame, which is cheap, so it stays exact.
    """
    pixels = np.asarray(pixels)
    if pixels.ndim != 2 or pixels.size == 0:
        raise ValueError("frame_statistics expects a non-empty 2D camera frame")
    step = max(2, int(stride) - int(stride) % 2)
    green = np.concatenate((pixels[0::step, 0::step].ravel(),
                            pixels[1::step, 1::step].ravel()))
    sky_adu = float(np.median(green)) if green.size else 0.0
    saturated = int(np.count_nonzero(pixels >= SATURATION_ADU))
    return {"sky_adu": round(sky_adu, 1),
            "sky_pct": round(100.0 * sky_adu / SATURATION_ADU, 2),
            "saturated_pct": round(100.0 * saturated / pixels.size, 4)}


def block_bin(grey, factor):
    """Mean over ``factor`` x ``factor`` display blocks (2D grey or 3D RGB)."""
    factor = int(factor)
    if factor <= 1:
        return grey
    height, width = grey.shape[:2]
    channels = grey.shape[2:] if grey.ndim == 3 else ()
    h2, w2 = height - height % factor, width - width % factor
    if h2 <= 0 or w2 <= 0:
        return grey
    return grey[:h2, :w2].reshape(h2 // factor, factor, w2 // factor, factor, *channels).mean(axis=(1, 3))


def white_balance(rgb, target=None):
    """Per-channel background and scale so the sky is neutral grey (the colour view is not green).

    ``rgb`` is a 3-channel float array in ADU. The background of each channel is its median; each
    channel is scaled by ``target / background`` so the three backgrounds meet at ``target`` (the
    median of the grey mean when not given). The scale is clamped to 0.1..10 so a dark or dead
    channel cannot be multiplied into noise. A neutral frame returns scales of 1.0 and is unchanged.
    """
    rgb = np.asarray(rgb, dtype=np.float32)
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError("white_balance expects a 3-channel image")
    channels = rgb.reshape(-1, 3)
    backgrounds = [float(np.median(channels[:, c])) for c in range(3)]
    if target is None:
        target = float(np.median(channels.mean(axis=1)))
    scales = []
    for background in backgrounds:
        if background <= 0:
            scales.append(1.0)
        else:
            scales.append(max(0.1, min(10.0, target / background)))
    out = rgb.copy()
    for index, scale in enumerate(scales):
        out[:, :, index] *= scale
    info = {"background": [round(value, 1) for value in backgrounds],
            "scale": [round(value, 3) for value in scales], "target": round(target, 1)}
    return out, info


def crop_region(pixels, roi):
    """The camera-pixel region of an even, clamped ROI (``normalize_roi`` output)."""
    return pixels[roi["y"]:roi["y"] + roi["height"], roi["x"]:roi["x"] + roi["width"]]


def normalize_roi(roi, width, height):
    """Even, clamped ROI in camera pixels: centre + size -> x/y/width/height (all even)."""
    size = int(roi["size"])
    size -= size % 2
    size = max(SUPERPIXEL * 32, min(size, width - width % 2, height - height % 2))
    x = int(roi["cx"]) - size // 2
    y = int(roi["cy"]) - size // 2
    x = max(0, min(x, width - size))
    y = max(0, min(y, height - size))
    x -= x % 2
    y -= y % 2
    x = min(x, width - size)
    y = min(y, height - size)
    return {"x": x, "y": y, "width": size, "height": size,
            "cx": x + size // 2, "cy": y + size // 2, "size": size}


def local_maxima_mask(grey, radius=2):
    """True where a pixel is the maximum of its (2*radius+1)^2 neighbourhood."""
    k = 2 * radius + 1
    height, width = grey.shape
    mask = np.zeros(grey.shape, dtype=bool)
    if height < k or width < k:
        return mask
    windows = np.lib.stride_tricks.sliding_window_view(grey, (k, k))
    inner = grey[radius:height - radius, radius:width - radius]
    mask[radius:height - radius, radius:width - radius] = inner >= windows.max(axis=(2, 3))
    return mask


def measure_star(grey, x, y, *, box=HFR_BOX, background=None):
    """Centroid + half-flux radius of the star at display pixel (x, y); None when it is all sky."""
    height, width = grey.shape
    half = box // 2
    x0, x1 = max(0, x - half), min(width, x + half + 1)
    y0, y1 = max(0, y - half), min(height, y + half + 1)
    window = grey[y0:y1, x0:x1].astype(np.float64)
    if background is None:
        background = float(np.median(window))
    window = np.clip(window - float(background), 0.0, None)
    total = float(window.sum())
    if total <= 0:
        return None
    ys, xs = np.mgrid[y0:y1, x0:x1]
    cx = float((window * xs).sum() / total)
    cy = float((window * ys).sum() / total)
    radii = np.hypot(xs - cx, ys - cy).ravel()
    flux = window.ravel()
    order = np.argsort(radii, kind="stable")
    radii, flux = radii[order], flux[order]
    cumulative = np.cumsum(flux)
    half_flux = float(cumulative[-1]) / 2.0
    index = int(np.searchsorted(cumulative, half_flux))
    if index <= 0:
        hfr = float(radii[0])
    else:
        low, high = float(cumulative[index - 1]), float(cumulative[index])
        fraction = 0.0 if high <= low else (half_flux - low) / (high - low)
        hfr = float(radii[index - 1] + fraction * (radii[index] - radii[index - 1]))
    return {"hfr_sp_px": hfr, "cx_sp": cx, "cy_sp": cy, "flux": total,
            "peak_grey": float(window.max()), "background": float(background)}


def footprint_size(window, floor, y, x, limit=None):
    """Pixels in the 8-connected region of ``window >= floor`` that contains (y, x).

    ``window`` is a small local camera-pixel array (the mask built from it is cleared as it is
    walked, the array itself is not touched).  A hot pixel is a 1-2 pixel island, a real PSF covers
    several pixels.  With ``limit`` the walk stops once that many pixels are counted, so a bright
    extended object cannot make it walk the whole window.
    """
    mask = window >= floor
    if not mask[y, x]:
        return 0
    mask[y, x] = False
    height, width = mask.shape
    stack = [(y, x)]
    size = 0
    while stack:
        cy, cx = stack.pop()
        size += 1
        if limit is not None and size >= limit:
            break
        for ny in range(max(0, cy - 1), min(height, cy + 2)):
            for nx in range(max(0, cx - 1), min(width, cx + 2)):
                if mask[ny, nx]:
                    mask[ny, nx] = False
                    stack.append((ny, nx))
    return size


def find_brightest_star(pixels, grey, *, bin_factor, box=HFR_BOX, sat_threshold=SAT_THRESHOLD_ADU):
    """(star, count): the brightest star whose camera pixels stay below ``sat_threshold``.

    ``pixels`` is the camera-pixel region that ``grey`` was built from (display pixel (x, y) covers
    ``pixels[y*bin:(y+1)*bin, x*bin:(x+1)*bin]``).  A candidate is a local maximum of the grey frame
    at least ``STAR_MIN_SNR`` robust sigmas (or ``STAR_MIN_ABOVE_ADU``) above the sky, and it becomes
    a star only when its camera pixels cover ``STAR_MIN_FOOTPRINT_PX`` connected pixels above the
    noise (a hot pixel is 1-2 pixels) and its half-flux radius is at most ``STAR_MAX_HFR_SP_PX``
    display pixels.  ``count`` counts the candidates that pass every test: a pure noise or hot-pixel
    frame reports ``(None, 0)``, so the caller shows no HFR/FWHM rather than a made-up one.
    """
    background = float(np.median(grey))
    mad = float(np.median(np.abs(grey - background)))
    sigma = 1.4826 * mad
    floor = background + max(STAR_MIN_SNR * sigma, STAR_MIN_ABOVE_ADU)
    # The camera frame is a block mean of bin_factor^2 camera pixels, so its own noise is that much
    # larger than the grey frame's; the footprint threshold lives in camera ADU.
    camera_floor = background + max(STAR_FOOTPRINT_SIGMA * sigma * bin_factor, STAR_MIN_ABOVE_ADU)
    mask = local_maxima_mask(grey, radius=2)
    ys, xs = np.nonzero(mask & (grey >= floor))
    order = np.argsort(grey[ys, xs])[::-1] if len(ys) else []
    half = box // 2
    ph, pw = pixels.shape
    best = None
    count = 0
    for index in order:
        x, y = int(xs[index]), int(ys[index])
        cy0, cy1 = max(0, (y - half) * bin_factor), min(ph, (y + half + 1) * bin_factor)
        cx0, cx1 = max(0, (x - half) * bin_factor), min(pw, (x + half + 1) * bin_factor)
        if cy1 <= cy0 or cx1 <= cx0:
            continue
        window = pixels[cy0:cy1, cx0:cx1]
        camera_peak = int(window.max())
        if camera_peak >= sat_threshold:
            continue
        # Start the footprint walk on the candidate's own camera block (its brightest pixel).
        by0, by1 = max(0, y * bin_factor - cy0), min(cy1 - cy0, (y + 1) * bin_factor - cy0)
        bx0, bx1 = max(0, x * bin_factor - cx0), min(cx1 - cx0, (x + 1) * bin_factor - cx0)
        block = window[by0:by1, bx0:bx1]        # always inside ``window``: the candidate is in it
        offset = int(np.argmax(block))
        start = (by0 + offset // block.shape[1], bx0 + offset % block.shape[1])
        if footprint_size(window, camera_floor, *start,
                          limit=STAR_MIN_FOOTPRINT_PX) < STAR_MIN_FOOTPRINT_PX:
            continue
        star = measure_star(grey, x, y, box=box, background=background)
        if star is None or star["hfr_sp_px"] > STAR_MAX_HFR_SP_PX:
            continue
        star["camera_peak_adu"] = camera_peak
        count += 1
        if best is None:
            best = star
    return best, count


def auto_stretch(grey):
    """(black, white) in ADU: a robust sky-to-star range for the auto stretch.

    ``black`` sits a few sigma below the sky (median) so the background shows as a dim, visible
    grey and stars stand out; ``white`` is the ``AUTO_STRETCH_WHITE_PERCENTILE``-th percentile, so a
    single hot or saturated pixel cannot set it, but at least ``black + 20 sigma`` so a dark frame
    still shows its noise. The black point is capped below mid-scale so a near-uniform, nearly
    saturated (over-exposed) frame renders bright/white rather than collapsing to black. The result
    is always finite, inside [0, 65535] and satisfies ``black < white`` (span >= 16 ADU).
    """
    flat = np.asarray(grey, dtype=np.float64).ravel()
    if flat.size == 0:
        return 0.0, 65535.0
    background = float(np.median(flat))
    mad = float(np.median(np.abs(flat - background)))
    sigma = 1.4826 * mad
    black = background - max(AUTO_STRETCH_BLACK_SIGMA * sigma, AUTO_STRETCH_BLACK_MARGIN_ADU)
    black = min(max(0.0, black), AUTO_STRETCH_BLACK_MAX_ADU)
    white = float(np.percentile(flat, AUTO_STRETCH_WHITE_PERCENTILE))
    span = max(AUTO_STRETCH_MIN_SPAN_ADU, AUTO_STRETCH_WHITE_SIGMA * sigma)
    white = min(65535.0, max(white, black + span))
    if white <= black:                              # unreachable with the cap + min span, but cheap
        white = min(65535.0, black + AUTO_STRETCH_MIN_SPAN_ADU)
        black = min(black, white - AUTO_STRETCH_MIN_SPAN_ADU)
    return black, white


def stretch_to_uint8(grey, black, white):
    """8-bit view of the grey frame between black and white (ADU); safe for any (black, white)."""
    black = float(black)
    white = float(white)
    if not (white > black):                         # also catches NaN
        white = black + 1.0
    span = white - black
    scaled = (np.asarray(grey, dtype=np.float32) - black) * (255.0 / span)
    return np.clip(scaled, 0.0, 255.0).astype(np.uint8)


def encode_jpeg(image8, quality=DEFAULT_QUALITY):
    buffer = io.BytesIO()
    mode = "L" if np.ndim(image8) == 2 else "RGB"
    Image.fromarray(image8, mode=mode).save(buffer, format="JPEG", quality=int(quality), optimize=False)
    return buffer.getvalue()


def pace_period(exposure_s, fps_max, mode):
    """Seconds between frame starts: never queue exposures, hold fps_max (overview ignores it)."""
    if mode == "overview":
        return max(OVERVIEW_PERIOD_S, float(exposure_s) + FRAME_OVERHEAD_S)
    return max(1.0 / float(fps_max), float(exposure_s) + FRAME_OVERHEAD_S)


def render_frame(pixels, *, mode, roi, roi_mode="hardware", stretch, quality, color=False,
                 sat_threshold=SAT_THRESHOLD_ADU, camera_bin=1):
    """Camera pixels -> (jpeg bytes, metadata parts).

    ``mode`` is "roi" or "overview"; for a ROI frame ``roi_mode`` matters: with a hardware ROI the
    driver already sent the cropped frame (``pixels`` is the ROI), with a software ROI (R2
    fallback) ``pixels`` is the full frame and the ROI is cropped here. ``color`` switches the
    display to the white-balanced RGB superpixel; star finding and HFR always use the grey view.

    ``camera_bin`` is the binning the driver applied: 1 everywhere except the overview stream,
    where the camera bins the full frame 2x2 (design decision 1).  A camera-binned frame already
    holds one value per 2x2 block, so it skips the superpixel step and is software binned 4x
    instead of 8x: the JPEG and the ``overview`` metadata keep today's size and meaning.  It is
    grey only -- the binned mosaic is not known to be GRBG (decision 7) -- so ``color`` is ignored
    and the metadata reports ``color: false``.
    """
    if mode == "roi" and roi is not None and roi_mode == "software":
        region = crop_region(pixels, roi)
    else:
        region = pixels
    if region.size == 0:
        raise ValueError("the frame is smaller than the requested ROI")
    camera_bin = max(1, int(camera_bin))
    if mode == "overview" and camera_bin > 1:
        grey = block_bin(np.asarray(region, dtype=np.float32), OVERVIEW_BIN // camera_bin)
        sat_bin = OVERVIEW_BIN // camera_bin      # display px -> binned camera px
        hfr_bin = OVERVIEW_BIN                    # display px -> original camera px
        color = False
    else:
        grey = superpixel(region)
        if mode == "overview":
            grey = block_bin(grey, OVERVIEW_BIN // SUPERPIXEL)
        sat_bin = hfr_bin = OVERVIEW_BIN if mode == "overview" else SUPERPIXEL
    peak_adu = int(region.max()) if region.size else 0
    if stretch.get("mode") == "manual":
        black = min(max(0.0, float(stretch.get("black", 0.0))), 65535.0)
        white = min(max(0.0, float(stretch.get("white", 65535.0))), 65535.0)
        if white <= black:                          # keep the user's values, but never black >= white
            white = min(65535.0, black + 1.0)
            if white <= black:
                black = white - 1.0
        stretch_used = {"mode": "manual", "black": black, "white": white}
    else:
        black, white = auto_stretch(grey)
        stretch_used = {"mode": "auto", "black": round(black, 1), "white": round(white, 1)}
    star, candidates = find_brightest_star(pixels=region, grey=grey, bin_factor=sat_bin,
                                           sat_threshold=sat_threshold)
    hfr_px = fwhm_arcsec = None
    star_meta = None
    if star is not None:
        hfr_px = round(star["hfr_sp_px"] * hfr_bin, 3)
        fwhm_arcsec = round(FWHM_FROM_HFR * hfr_px * PIXEL_SCALE_ARCSEC, 3)
        star_meta = {"x": round(star["cx_sp"], 2), "y": round(star["cy_sp"], 2),
                     "x_cam": round(star["cx_sp"] * hfr_bin, 1),
                     "y_cam": round(star["cy_sp"] * hfr_bin, 1),
                     "peak_adu": star["camera_peak_adu"], "flux": round(star["flux"], 1)}
    meta = {"image": {"width": int(grey.shape[1]), "height": int(grey.shape[0]),
                      "bin": int(hfr_bin)},
            "peak_adu": peak_adu, "saturated": peak_adu >= sat_threshold,
            "sat_threshold_adu": sat_threshold, "stars": int(candidates),
            "hfr_px": hfr_px, "fwhm_arcsec": fwhm_arcsec, "star": star_meta,
            "stretch": stretch_used, "color": bool(color)}
    if color:
        rgb = superpixel_rgb(region)
        if mode == "overview":
            rgb = block_bin(rgb, OVERVIEW_BIN // SUPERPIXEL)
        rgb, wb = white_balance(rgb)
        if stretch.get("mode") == "auto":
            black, white = auto_stretch(rgb.mean(axis=2))
            meta["stretch"] = {"mode": "auto", "black": round(black, 1), "white": round(white, 1)}
        meta["white_balance"] = wb
        return encode_jpeg(stretch_to_uint8(rgb, black, white), quality), meta
    return encode_jpeg(stretch_to_uint8(grey, black, white), quality), meta


# --- spool -----------------------------------------------------------------------------------------

def write_json_atomic(path, obj):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def read_settings(spool, defaults=None):
    """The glue's settings.json merged over the defaults, clamped to sane ranges."""
    merged = dict(defaults or DEFAULT_SETTINGS)
    data = read_json(Path(spool) / "settings.json", None)
    if isinstance(data, dict):
        for key, value in data.items():
            if key in merged or key == "generation":
                merged[key] = value
    merged.setdefault("generation", 0)
    try:
        merged["exposure_s"] = min(max(float(merged["exposure_s"]), EXPOSURE_LIMITS[0]), EXPOSURE_LIMITS[1])
    except (TypeError, ValueError):
        merged["exposure_s"] = DEFAULT_SETTINGS["exposure_s"]
    try:
        merged["fps_max"] = min(max(float(merged["fps_max"]), FPS_LIMITS[0]), FPS_LIMITS[1])
    except (TypeError, ValueError):
        merged["fps_max"] = DEFAULT_SETTINGS["fps_max"]
    for key in ("gain", "offset"):
        try:
            merged[key] = int(merged[key])
        except (TypeError, ValueError):
            merged[key] = DEFAULT_SETTINGS[key]
    roi = merged.get("roi")
    merged["roi"] = roi if isinstance(roi, dict) and {"cx", "cy", "size"} <= set(roi) else None
    stretch = merged.get("stretch")
    merged["stretch"] = stretch if isinstance(stretch, dict) and stretch.get("mode") in ("auto", "manual") \
        else {"mode": "auto"}
    color = merged.get("color", False)
    if isinstance(color, bool):
        merged["color"] = color
    elif isinstance(color, str):
        merged["color"] = color.strip().lower() in ("1", "true", "yes", "on")
    elif isinstance(color, (int, float)):
        merged["color"] = bool(color)
    else:
        merged["color"] = False
    return merged


def write_frame(spool, seq, jpeg, meta):
    """frame-%06d.jpg first, then latest.json, then prune old frames."""
    spool = Path(spool)
    name = f"frame-{seq:06d}.jpg"
    tmp = spool / (name + ".tmp")
    tmp.write_bytes(jpeg)
    os.replace(tmp, spool / name)
    meta = dict(meta, file=name, jpeg_bytes=len(jpeg))
    write_json_atomic(spool / "latest.json", meta)
    for old in sorted(spool.glob("frame-*.jpg"))[:-KEEP_FRAMES]:
        try:
            old.unlink()
        except OSError:
            pass
    return meta


def stream_reads_off(client, device):
    """True when the driver's last word on CCD_VIDEO_STREAM is off (or it has no such property)."""
    prop = client.prop(device, "CCD_VIDEO_STREAM")
    if prop is None:
        return True
    return prop["values"].get("STREAM_OFF") == "On" and prop["values"].get("STREAM_ON") != "On"


def switch_stream_off(client, device, log):
    """Write STREAM_OFF and wait (bounded) until the driver reads it back; False when it does not.

    Always writes: the caller knows better than the last readback whether the stream may be on.  A
    CCD_VIDEO_STREAM definition composed before STREAM_ON but read after it says off while the
    stream runs, and a stop that trusted it left the camera streaming (2026-12-25).  For the same
    reason an update that still says on is not the answer yet.
    """
    before = client.updates(device, "CCD_VIDEO_STREAM")
    try:
        client.new_vector(device, "CCD_VIDEO_STREAM", "Switch", {"STREAM_ON": "Off", "STREAM_OFF": "On"})
        client.wait_until(lambda: client.updates(device, "CCD_VIDEO_STREAM") > before
                          and client.state(device, "CCD_VIDEO_STREAM") not in ("Busy", "Alert")
                          and stream_reads_off(client, device),
                          STREAM_OFF_WAIT_S, "STREAM_OFF to be applied")
    except (adp_indi.IndiError, OSError) as exc:
        log(f"the driver did not confirm STREAM_OFF ({exc})")
        return False
    return True


# --- camera settings: snapshot, apply, restore -----------------------------------------------------

def wait_for_definitions(client, device, names=(), *, since=None, timeout=None, quiet=None):
    """Wait for the driver's definitions for ``device`` to settle, then report ``names`` presence.

    "Settled" means no ``def*Vector`` for the device has arrived for ``quiet`` seconds, within a
    window that starts at ``since`` (a monotonic timestamp) and is pushed forward by every def
    that arrives while this function pumps.  ``since=None`` starts the window at the client's own
    record of the device's last def, so a burst that was already received (``camera.open()``
    pumps the first properties) costs nothing to re-wait; a client with no def on record is
    settled at once.  Quiet alone is not settled while one of ``names`` is missing: a busy CPU
    can hold the stream set back for longer than the quiet window (2026-12-25), so the wait then
    goes on until ``timeout`` (DEFINITIONS_SETTLE_S).  Returns True when every ``name`` is defined,
    False when one is still missing at the timeout (a driver that genuinely lacks it) -- the
    caller then keeps its own fallback behaviour ("no stream", software ROI, a restore error).

    Measured 2026-11-19: the SV705C never deletes a property (the 2026-11-18 premise that a
    ``CCD_BINNING`` change does so was wrong).  After connect it sends its def*Vectors in a
    ~15 ms burst -- the core properties first, ``CCD_VIDEO_STREAM``/``CCD_STREAM_FRAME``/
    ``STREAMING_EXPOSURE`` last and the stream set defined twice -- so a worker that read
    presence right after connecting saw "the driver has no CCD_VIDEO_STREAM/..." on 9 of 10 fresh
    overview starts; a ``CCD_BINNING`` write makes it re-send the frame/stream defs ~35 ms later,
    which can pass for the *next* write's echo (``set_and_confirm`` counts any update) and be
    read back as the driver's values -- the caller passes the write's timestamp as ``since`` to
    wait that out.
    """
    timeout = DEFINITIONS_SETTLE_S if timeout is None else timeout
    quiet = DEFINITIONS_QUIET_S if quiet is None else quiet
    if since is None:
        window = client.last_definition_at.get(device)
        if window is None:
            return all(client.prop(device, name) is not None for name in names)
    else:
        window = float(since)
    deadline = time.monotonic() + float(timeout)

    def presence():
        return all(client.prop(device, name) is not None for name in names)

    while True:
        now = time.monotonic()
        last = client.last_definition_at.get(device)
        if last is not None and last > window:
            window = last
        if now >= deadline or (now - window >= float(quiet) and presence()):
            return presence()
        try:
            client.pump(min(0.1, max(0.01, deadline - now)))
        except (adp_indi.IndiError, OSError):
            return presence()


class CameraSetup:
    """Snapshot, apply and restore every INDI property the live view changes.

    ``changed`` keeps the pre-session values of the properties this session actually set;
    ``restore()`` writes them back so Ekos's next capture is unaffected (design 4.4). Gain/offset use
    the ``CCD_CONTROLS`` elements when the driver has that
    property, else the ``CCD_GAIN``/``CCD_OFFSET`` numbers (the INDI CCD simulator uses those).
    """

    # Never CCD_EXPOSURE: writing it starts an exposure (a restored 0 s was rejected and left the
    # SV705C stuck Busy, bench B6 2026-11-08). Ekos sends its own exposure with every frame.
    SNAPSHOT = ("UPLOAD_MODE", "CCD_FRAME_TYPE", "CCD_TRANSFER_FORMAT", "CCD_COMPRESSION",
                "CCD_CAPTURE_FORMAT", "CCD_BINNING", "CCD_FRAME", "CCD_CONTROLS", "CCD_GAIN",
                "CCD_OFFSET",
                # stream mode (design decision 8). Never CCD_VIDEO_STREAM: that one is switched
                # off explicitly on every exit path instead of being restored by value.
                "CCD_STREAM_FRAME", "STREAMING_EXPOSURE", "LIMITS", "CCD_STREAM_ENCODER",
                "STREAM_FULL_DEPTH")
    # Restore order (design decision 8): the driver range-checks a frame against the current
    # binning, so CCD_BINNING goes back first, then the frames, then the streaming parameters --
    # restoring the frame while still binned was rejected on the bench and left the camera at 2x2
    # (2026-11-15). The rest follows in its old order.
    RESTORE_ORDER = ("CCD_BINNING", "CCD_FRAME", "CCD_STREAM_FRAME", "STREAMING_EXPOSURE",
                     "LIMITS", "CCD_STREAM_ENCODER", "STREAM_FULL_DEPTH",
                     "UPLOAD_MODE", "CCD_FRAME_TYPE", "CCD_TRANSFER_FORMAT", "CCD_COMPRESSION",
                     "CCD_CAPTURE_FORMAT", "CCD_CONTROLS", "CCD_GAIN", "CCD_OFFSET")

    def __init__(self, client, device, *, log=None):
        self.client = client
        self.device = device
        self.sensor = None        # (width, height) once known: the frames' pre-session default
        self.saved = {}
        self.changed = {}
        self.notes = []
        # messages about the restore (R5): the worker's stderr/journal log; tests can collect them
        self.log = log if log is not None else self.notes.append

    def snapshot(self):
        for name in self.SNAPSHOT:
            prop = self.client.prop(self.device, name)
            if prop is not None:
                self.saved[name] = {"kind": prop["kind"], "values": dict(prop["values"])}
        return self.saved

    def _full_frame(self):
        """The full sensor as frame values; {} while its size is not known."""
        if self.sensor is None:
            return {}
        return {"X": "0", "Y": "0", "WIDTH": str(self.sensor[0]), "HEIGHT": str(self.sensor[1])}

    def _save_late(self, name, prop):
        """Record a property the driver defined after ``snapshot()``, before its first write.

        Without this the restore skipped it silently (2026-12-25: CCD_STREAM_FRAME stayed at the
        region after the stop).  This session has not written it yet, so its values are the
        pre-session ones -- except a frame's, which reads in binned units once this session has
        binned the camera: the full sensor stands in for it.
        """
        if name in self.saved:
            return
        values = dict(prop["values"])
        if name in ("CCD_FRAME", "CCD_STREAM_FRAME"):
            values.update(self._full_frame())
        self.saved[name] = {"kind": prop["kind"], "values": values}
        self.log(f"{name} was defined after the snapshot; it goes back to {values}")

    def _set(self, name, values, *, note_missing=False, always=False):
        """Set a subset of a vector's elements; records the pre-session values on first change.

        A write whose values already read back is skipped, unless ``always`` is set: for a property
        the driver changes without telling its clients."""
        prop = self.client.prop(self.device, name)
        if prop is None:
            if note_missing:
                self.notes.append(f"{name} not offered by the driver; skipped")
            return False
        values = {key: value for key, value in values.items() if key in prop["values"]}
        if not values:
            if note_missing:
                self.notes.append(f"{name} has none of {sorted(values)}; skipped")
            return False
        if not always and all(str(prop["values"][key]) == str(value) for key, value in values.items()):
            return False
        self._save_late(name, prop)
        if name not in self.changed:
            self.changed[name] = {"kind": prop["kind"], "values": dict(self.saved[name]["values"])}
        self.client.set_and_confirm(self.device, name, prop["kind"], values)
        return True

    def _set_switch(self, name, element, *, fallback=None):
        prop = self.client.prop(self.device, name)
        if prop is None:
            return False
        chosen = element if element in prop["values"] else fallback
        if chosen is None or chosen not in prop["values"]:
            self.notes.append(f"{name}: no {element!r} element; left as the driver had it")
            return False
        return self._set(name, adp_indi.switch_values(prop, chosen))

    def apply_upload_and_formats(self):
        self._set_switch("UPLOAD_MODE", "UPLOAD_CLIENT")
        self._set_switch("CCD_FRAME_TYPE", "FRAME_LIGHT")
        self._set_switch("CCD_TRANSFER_FORMAT", "FORMAT_FITS")
        self._set_switch("CCD_COMPRESSION", "CCD_RAW", fallback="INDI_DISABLED")
        prop = self.client.prop(self.device, "CCD_CAPTURE_FORMAT")
        raw16 = [element for element in (prop["values"] if prop else {}) if "RAW16" in element.upper()]
        if raw16:
            self._set("CCD_CAPTURE_FORMAT", adp_indi.switch_values(prop, raw16[0]))
        elif prop is not None:
            self.notes.append("no RAW16 capture format offered; driver default kept")
        return self.notes

    def apply_binning(self, hor=1, ver=1):
        prop = self.client.prop(self.device, "CCD_BINNING")
        if prop is None:
            self.notes.append("CCD_BINNING not offered by the driver; binning left alone")
            return False
        write_at = time.monotonic()
        frame_updates = self.client.updates(self.device, "CCD_FRAME")
        changed = self._set("CCD_BINNING", {"HOR_BIN": int(hor), "VER_BIN": int(ver)})
        if changed:
            self.wait_binning_settle(write_at, frame_updates=frame_updates)
        return changed

    def wait_binning_followup(self, frame_updates):
        """Wait (bounded) for the driver's CCD_FRAME update that follows a CCD_BINNING write (F3).

        Watched on the Pi 2026-11-19: the echo comes at once, then 0.55-0.85 s later the SV705C
        sends set CCD_FRAME with its *pre-write* value (plus CCD_STREAM_FRAME/CCD_BINNING) and
        only then applies writes it received in between -- so a CCD_FRAME write made before that
        update counted it as its echo and read the old full frame back.  ``frame_updates`` is
        CCD_FRAME's update count before the binning write; a re-sent def counts as well (the
        drivers that re-define instead).  Logged, never raised: the readback check still applies.
        """
        if self.client.prop(self.device, "CCD_FRAME") is None:
            return True
        try:
            self.client.wait_until(
                lambda: self.client.updates(self.device, "CCD_FRAME") > frame_updates,
                BINNING_FOLLOWUP_S, "the driver's CCD_FRAME update after CCD_BINNING")
        except adp_indi.IndiError:
            self.log(f"no CCD_FRAME update within {BINNING_FOLLOWUP_S:g} s of the CCD_BINNING "
                     "change; continuing")
            return False
        return True

    def confirm_frame(self, wanted, name="CCD_FRAME", timeout=FRAME_CONFIRM_S):
        """True once the driver reads back ``wanted`` (X, Y, WIDTH, HEIGHT); re-writes it once (F3).

        A driver still busy with an earlier change applies the write late; wait for it, then
        write it again once before the caller falls back."""
        def matches():
            readback = self.frame_readback(name)
            return readback is not None and tuple(
                readback[key] for key in ("X", "Y", "WIDTH", "HEIGHT")) == tuple(wanted)
        for attempt in (1, 2):
            try:
                self.client.wait_until(matches, timeout, f"{name} {wanted}")
                return True
            except adp_indi.IndiError:
                if attempt == 2:
                    return False
                x, y, width, height = wanted
                self.log(f"{name} reads {self.frame_readback(name)} instead of {tuple(wanted)}; "
                         "writing it once more")
                try:
                    self.client.set_and_confirm(self.device, name, "Number",
                                                {"X": int(x), "Y": int(y), "WIDTH": int(width),
                                                 "HEIGHT": int(height)})
                except adp_indi.IndiError:
                    return False
        return False

    def wait_binning_settle(self, since, frame_updates=None):
        """Wait (bounded) for the def*Vectors the driver re-sends after a ``CCD_BINNING`` write.

        Measured 2026-11-19: the SV705C does **not** delete properties with a binning change (the
        2026-11-18 premise was wrong) -- it re-sends the frame/stream def*Vectors ~35 ms after the
        write.  A re-send that arrives after the *next* write counts as that write's echo in
        ``set_and_confirm`` and is read back as the driver's values, so the next step waits the
        re-send out first (``since`` is the instant before the write; any def after it restarts
        the quiet window).  Logged, never raised: the caller's own fallback still applies when the
        driver stays noisy past ``DEFINITIONS_SETTLE_S``.
        """
        if frame_updates is not None:
            self.wait_binning_followup(frame_updates)
        if not wait_for_definitions(self.client, self.device, since=since):
            self.log(f"definitions were still arriving {DEFINITIONS_SETTLE_S:g} s after the "
                     "CCD_BINNING change; continuing")
            return False
        return True

    def apply_frame(self, x, y, width, height, name="CCD_FRAME"):
        # A CCD_FRAME write moves the driver's stream off the last CCD_STREAM_FRAME while that still
        # reads back unchanged (on the Pi 2026-12-25: region -> colour overview -> the same region
        # streamed the full sensor), so the stream frame is written even when it looks right.
        return self._set(name, {"X": int(x), "Y": int(y), "WIDTH": int(width), "HEIGHT": int(height)},
                         always=name == "CCD_STREAM_FRAME")

    def apply_number(self, name, values):
        """Set a subset of any Number vector's elements (the stream properties included)."""
        return self._set(name, {key: value for key, value in values.items()})

    def apply_switch_element(self, name, element, fallback=None):
        """Set one element of a Switch vector (no-op when the driver does not offer it)."""
        return self._set_switch(name, element, fallback=fallback)

    def apply_stream_fps(self, fps):
        """LIMITS_PREVIEW_FPS from the session's fps_max plus one, clamped 1..6 (decision 5, F4)."""
        return self._set("LIMITS", {"LIMITS_PREVIEW_FPS": stream_fps_limit(fps)})

    def number_readback(self, name, elements):
        """{element: int} of a Number vector's current values, or None when unusable."""
        prop = self.client.prop(self.device, name)
        if prop is None:
            return None
        try:
            return {element: int(float(prop["values"][element])) for element in elements}
        except (KeyError, TypeError, ValueError):
            return None

    def binning_readback(self):
        """(HOR_BIN, VER_BIN) as the driver reports them, or None."""
        values = self.number_readback("CCD_BINNING", ("HOR_BIN", "VER_BIN"))
        return None if values is None else (values["HOR_BIN"], values["VER_BIN"])

    def frame_readback(self, name="CCD_FRAME"):
        return self.number_readback(name, ("X", "Y", "WIDTH", "HEIGHT"))

    def frame_limits(self, name="CCD_FRAME"):
        """{element: int} of a frame property's declared def maxima, or None when unusable."""
        prop = self.client.prop(self.device, name)
        limits = (prop or {}).get("limits") or {}
        try:
            return {element: int(float(limits[element]["max"]))
                    for element in ("X", "Y", "WIDTH", "HEIGHT")}
        except (KeyError, TypeError, ValueError):
            return None

    def apply_gain_offset(self, gain, offset):
        controls = self.client.prop(self.device, "CCD_CONTROLS")
        wanted = {"Gain": int(gain), "Offset": int(offset)}
        if controls is not None and any(key in controls["values"] for key in wanted):
            return self._set("CCD_CONTROLS", wanted)
        for name, element, value in (("CCD_GAIN", "GAIN", gain), ("CCD_OFFSET", "OFFSET", offset)):
            self._set(name, {element: int(value)})
        return True

    def restore(self):
        """Write the pre-session values back; returns the properties that could not be restored.

        Properties go back in ``RESTORE_ORDER``: CCD_BINNING first, then CCD_FRAME and
        CCD_STREAM_FRAME (a driver range-checks the frame against the current binning, and a
        rejected restore would leave the camera binned -- design decision 8), then the streaming
        parameters. ``CCD_BINNING`` is the one exception to "restore the snapshot": it always goes
        back to 1x1, whether or not this session changed it, because ADP never wants a binned
        camera outside an overview stream and the driver's saved config can carry a 2x2 through a
        Restart KStars (R5, 2026-11-15 review); a snapshot that was not 1x1 is logged. A failure
        is returned, never swallowed: the worker turns it into an alert.
        """
        errors = []
        written = {}
        for name in self.RESTORE_ORDER:
            record = self.changed.get(name)
            wait_after = None
            if name == "CCD_BINNING":
                saved = self.saved.get(name) or self.client.prop(self.device, name)
                if saved is None:
                    continue                       # the driver never offered CCD_BINNING
                hor = str(saved["values"].get("HOR_BIN", "1"))
                ver = str(saved["values"].get("VER_BIN", "1"))
                if hor != "1" or ver != "1":
                    self.log(f"the camera was binned {hor}x{ver} before the session; "
                             "restoring 1x1 (ADP never wants a binned camera)")
                    if "CCD_STREAM_FRAME" in self.changed:
                        # its snapshot reads in binned units: written back under 1x1 it would
                        # leave a quarter of the sensor
                        self.changed["CCD_STREAM_FRAME"]["values"].update(self._full_frame())
                kind = (record or saved)["kind"]
                record = {"kind": kind, "values": {"HOR_BIN": 1, "VER_BIN": 1}}
                # The driver re-sends the frame/stream def*Vectors ~35 ms after this write
                # (measured 2026-11-19; it never deletes them).  A re-send arriving after the
                # frame writes below would pass for their echo and be read back as "vanished"
                # or the wrong values, so wait the re-send out before the frame/stream steps
                # (the write timestamp is taken here, just before set_and_confirm).
                wait_after = True
            elif record is None:
                continue
            prop = self.client.prop(self.device, name)
            if prop is None:
                errors.append(f"{name} vanished")
                continue
            write_at = time.monotonic()
            frame_updates = self.client.updates(self.device, "CCD_FRAME")
            current = prop.get("values") or {}
            unchanged = all(str(current.get(key)) == str(value)
                            for key, value in record["values"].items())
            try:
                self.client.set_and_confirm(self.device, name, record["kind"], record["values"],
                                            timeout=2.0)
                if name in ("CCD_BINNING", "CCD_FRAME", "CCD_STREAM_FRAME"):
                    written[name] = record["values"]
            except Exception as exc:  # one stubborn property must not stop the rest
                errors.append(f"{name}: {exc}")
            if wait_after:
                # F3: a binning that really changes is followed by the driver's late CCD_FRAME set
                self.wait_binning_settle(write_at,
                                         frame_updates=None if unchanged else frame_updates)
        return errors + self._unconfirmed(written)

    def _unconfirmed(self, written):
        """An error for each restored binning/frame the driver does not read back (bounded).

        ``set_and_confirm`` only warns when the driver stays silent, and any update passes for its
        echo, so a camera left binned or windowed used to count as restored.  One shared wait: the
        SV705C's CCD_STREAM_FRAME readback can lag its write (measured 2026-11-18).
        """
        def wrong():
            out = []
            for name, values in written.items():
                readback = self.number_readback(name, tuple(values))
                if readback != {key: int(float(value)) for key, value in values.items()}:
                    out.append((name, readback))
            return out
        try:
            self.client.wait_until(lambda: not wrong(), RESTORE_CONFIRM_S, "the restored frames")
        except (adp_indi.IndiError, OSError):
            pass                                   # what is still wrong is reported below
        return [f"{name} reads {readback} after the restore" for name, readback in wrong()]


# --- the camera's video stream ---------------------------------------------------------------------

class StreamFallback(Exception):
    """The stream cannot be used: switch it off and keep single exposures (design decision 3).

    ``view`` marks a failure of one view's own geometry -- the binning, or the stream frame the
    driver accepts -- so the worker blocks only that view and tries the stream again on the next
    camera-facing change to another view (one wrong overview geometry must not leave the whole
    session on exposures; soak 2026-11-18).  Anything structural (no frames, five malformed
    frames, a driver without the properties) sticks for the session instead.
    """

    def __init__(self, message, *, view=False):
        super().__init__(message)
        self.view = bool(view)


class StreamSource:
    """The driver's video-stream mode: configure, yield the newest frame, switch off.

    ``shape`` is "roi" (an unbinned stream of the region, binning 1x1, the GRBG mosaic intact) or
    "overview" (the full frame binned 2x2 at the camera, treated as grey -- design decisions 1, 7).
    ``roi`` is the effective, even ROI of ``normalize_roi`` (None for the overview);
    ``width``/``height`` are the sensor's full size.  Every frame is the raw Bayer mosaic; the
    driver sends the newest one only (``max_blobs``) so a slow render cannot build a backlog
    (decision 4).
    """

    def __init__(self, client, device, setup, *, shape, roi, width, height, exposure_s, fps, stop,
                 log):
        self.client = client
        self.device = device
        self.setup = setup
        self.shape = shape
        self.roi = roi
        self.width = int(width)
        self.height = int(height)
        self.exposure_s = float(exposure_s)
        self.fps = min(max(float(fps), STREAM_FPS_LIMITS[0]), STREAM_FPS_LIMITS[1])
        self._stop = stop
        self._log = log
        self.frame_width = 0
        self.frame_height = 0
        self.candidates = []      # (w, h) the driver may send; the first frame picks one
        self.depth_bits = None
        self.frames = 0
        self.malformed = 0
        self.confirmed_off = False
        self.switched_on = False  # STREAM_ON was sent: only a confirmed STREAM_OFF clears it
        self._pending = None

    # -- setup
    def frame_geometry(self):
        """The ``CCD_STREAM_FRAME`` request: the full sensor (overview) or the even ROI, in
        **unbinned sensor units** (measured 2026-11-18).

        ``CCD_STREAM_FRAME``, like ``CCD_FRAME``, is written in unbinned units whatever the
        binning: under 2x2 the driver converts a 0,0,3856,2180 request to its own binned
        1928x1090, and it rounds the binned width down to a multiple of 8 and the height to even
        -- the old request 1928x1090 under 2x2 became a top-left 960x544 stream ("Incompatible
        frame width 964px. Reducing by 4px.").  The size the driver really sends is not assumed
        here: its echo and the first frame's own length decide it (``_frame_size_candidates``,
        ``_decode``).  A driver that refuses the frame falls back to exposures with its own
        message (decision 3), and a later change to another view tries the stream again.
        """
        if self.shape == "overview":
            return 0, 0, self.width, self.height
        roi = dict(self.roi or {})
        width = min(max(STREAM_FRAME_MIN, int(roi["width"])), self.width)
        height = min(max(STREAM_FRAME_MIN, int(roi["height"])), self.height)
        width -= width % 2
        height -= height % 2
        x = min(max(0, int(roi["x"])), max(0, self.width - width))
        y = min(max(0, int(roi["y"])), max(0, self.height - height))
        return x - x % 2, y - y % 2, width, height

    def _frame_size_candidates(self, request, readback):
        """(width, height) sizes the driver may send, the most likely one first.

        The request is in unbinned units; the driver converts it for the current binning and
        rounds (measured: a 1928x1090 request under 2x2 -> 964x545 -> "Reducing" -> 960x544, and
        the overview's full-sensor request -> the binned sensor 1928x1090).  Its readback is a
        candidate too: right, stale (an older value, measured 2026-11-18) or the raw request.
        Only the first frame's own length says which one is real (``_decode``).  The raw request
        is deliberately not a candidate: a driver that ignored the binning and sent unbinned
        full-frame stream frames would cost a core (decision 1) and must fall back instead.
        """
        binning = 2 if self.shape == "overview" else 1

        def converted(width, height):
            width, height = int(width) // binning, int(height) // binning
            return width - width % 8, height - height % 2
        maximum = converted(self.width, self.height)
        candidates = []
        for size in (converted(request[2], request[3]),
                     (int(readback["WIDTH"]), int(readback["HEIGHT"])) if readback else None):
            if size is None:
                continue
            width, height = size
            if STREAM_FRAME_MIN <= width <= maximum[0] and STREAM_FRAME_MIN <= height <= maximum[1] \
                    and size not in candidates:
                candidates.append(size)
        return candidates or [converted(request[2], request[3])]

    def start(self):
        """Apply the stream configuration and wait for the first usable frame (decisions 1-6)."""
        try:
            # Anything buffered here predates this stream (a late frame of the previous cycle):
            # the clear runs *before* the configuration because the binning-window wait inside it
            # pumps, and a later clear would drop the first frames the driver sends for this
            # stream (the measured overview case: its CCD_BINNING write is the wait's trigger).
            # max_blobs comes with it so a driver still streaming through the wait cannot build
            # a backlog while the new frame size is not known yet (decision 4).
            self.client.blobs.clear()
            self.client.max_blobs = STREAM_MAX_BLOBS
            self._apply_config()
            self.switch_on()
            self._pending = self._first_frame()
        except adp_indi.IndiError as exc:
            raise StreamFallback(str(exc)) from None
        return self._pending

    def _apply_config(self):
        # Binning first: the driver range-checks the stream frame against the current binning, and
        # a camera left binned would make every later capture binned too (decision 8).
        if self.shape == "overview":
            try:
                self.setup.apply_binning(2, 2)
            except adp_indi.IndiError as exc:
                raise StreamFallback(f"the driver refused CCD_BINNING 2x2 for the overview: {exc}",
                                     view=True) from None
            if self.setup.binning_readback() != (2, 2):
                raise StreamFallback("the driver did not confirm CCD_BINNING 2x2 for the overview",
                                     view=True)
        else:
            try:
                self.setup.apply_binning(1, 1)
            except adp_indi.IndiError as exc:
                raise StreamFallback(f"the driver refused CCD_BINNING 1x1 for the region stream: "
                                     f"{exc}", view=True) from None
            if self.setup.binning_readback() != (1, 1):
                raise StreamFallback("the driver did not confirm CCD_BINNING 1x1 for the region stream",
                                     view=True)
        # CCD_FRAME is always in unbinned sensor units (measured 2026-11-18): the overview writes
        # the full sensor even under 2x2 and the driver converts it to the binned full frame
        # itself -- writing the binned 1928x1090 under 2x2 was read as an unbinned request and
        # produced a top-left 960x544 stream.  The stream frame's limits follow the *current*
        # CCD_FRAME (a 512 px frame left X valid only up to 511, measured), so the full frame goes
        # back before the stream frame is written.  A driver whose CCD_FRAME itself declares
        # narrower maxima is honoured.
        limits = self.setup.frame_limits() or {}
        self.setup.apply_frame(0, 0, min(self.width, limits.get("WIDTH", self.width)),
                               min(self.height, limits.get("HEIGHT", self.height)))
        x, y, width, height = self.frame_geometry()
        if width < STREAM_FRAME_MIN or height < STREAM_FRAME_MIN:
            raise StreamFallback(f"the driver's stream limits leave no room for a {width}x{height} frame",
                                 view=True)
        try:
            self.setup.apply_frame(x, y, width, height, name="CCD_STREAM_FRAME")
        except adp_indi.IndiError as exc:
            # The measured driver complains about the *raw* unbinned request when it exceeds the
            # binned limits (measured 2026-11-18: "Error: Invalid range for Width (WIDTH). Valid
            # range is from 10 to 1928. Requested value is 3856") yet still streams the full
            # binned frame.  For the overview that is exactly the frame we want -- proceed and let
            # the first frame's size confirm it -- while a refused region window cannot be placed
            # and stays a fallback with the driver's own message.
            if self.shape != "overview":
                raise StreamFallback(f"the driver refused CCD_STREAM_FRAME {width}x{height}+{x}+{y}: "
                                     f"{exc}", view=True) from None
            self._log(f"the driver refused the unbinned CCD_STREAM_FRAME request ({exc}); "
                      "the first frame's size decides")
        # The driver's readback is not the size it sends: it can echo the request converted to
        # binned units, be stale (measured 2026-11-18: 0,0,3856,2180 while the frames were
        # already 512x512) or be rounded.  The candidates are recognised by the first frame's own
        # length instead (``_decode``), so no readback mismatch falls the session back on its own.
        self.candidates = self._frame_size_candidates((x, y, width, height),
                                                      self.setup.frame_readback("CCD_STREAM_FRAME"))
        self.frame_width, self.frame_height = self.candidates[0]
        self.setup.apply_number("STREAMING_EXPOSURE", {"STREAMING_EXPOSURE_VALUE": self.exposure_s})
        self.setup.apply_stream_fps(self.fps)
        encoder = self.client.prop(self.device, "CCD_STREAM_ENCODER")
        if encoder is not None and "RAW" not in encoder["values"]:
            raise StreamFallback("the driver offers no RAW stream encoder")
        self.setup.apply_switch_element("CCD_STREAM_ENCODER", "RAW")
        self.setup.apply_switch_element("STREAM_FULL_DEPTH", stream_depth_element())

    def switch_on(self):
        prop = self.client.prop(self.device, "CCD_VIDEO_STREAM")
        if prop is None:
            raise StreamFallback("the driver has no CCD_VIDEO_STREAM")
        self.switched_on = True
        try:
            self.client.set_and_confirm(self.device, "CCD_VIDEO_STREAM", "Switch",
                                        adp_indi.switch_values(prop, "STREAM_ON"),
                                        timeout=STREAM_OFF_WAIT_S)
        except adp_indi.IndiError as exc:
            raise StreamFallback(f"STREAM_ON was refused ({exc})") from None

    def stop(self):
        """STREAM_OFF, wait for the driver's confirmation (bounded), drain late frames (decision 8).

        Returns True when the driver confirmed the stream is off; a failed switch-off is logged
        and the caller still restores the rest of the camera state.  A source that sent STREAM_ON
        always sends STREAM_OFF, whatever the last readback says (``switch_stream_off``).
        """
        self.client.max_blobs = None
        confirmed = True
        if self.switched_on or not stream_reads_off(self.client, self.device):
            confirmed = switch_stream_off(self.client, self.device, self._log)
        if confirmed:
            self.switched_on = False
        self.drain()
        self.confirmed_off = confirmed
        return confirmed

    def drain(self):
        """One late frame can still arrive after STREAM_OFF (measured): pump briefly and drop it."""
        deadline = time.monotonic() + STREAM_DRAIN_S
        while time.monotonic() < deadline and not self._stop.is_set():
            try:
                self.client.pump(min(0.2, max(0.02, deadline - time.monotonic())))
            except (adp_indi.IndiError, OSError):
                break
        self.client.blobs.clear()

    # -- frames
    def next_frame(self, timeout=None):
        """(pixels, depth_bits) of the newest stream frame, dropping older ones (decision 4).

        None when no frame arrived within ``timeout`` (default STREAM_STALL_S); the caller treats
        that as a stalled stream and falls back (decision 3).  A frame that is not exactly
        ``WIDTH x HEIGHT`` bytes (or not ``.stream``) counts towards the five-malformed rule.
        """
        if timeout is None:
            timeout = STREAM_STALL_S
        if self._pending is not None:
            pending, self._pending = self._pending, None
            return pending
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            if self._stop.is_set():
                raise Stopped()
            blob = self._newest_blob(max(0.0, deadline - time.monotonic()))
            if blob is None:
                if time.monotonic() >= deadline:
                    return None
                continue
            decoded = self._decode(blob)
            if decoded is not None:
                return decoded

    def _first_frame(self):
        """Wait for the first usable frame, bounded by STREAM_FIRST_FRAME_S (decision 3)."""
        deadline = time.monotonic() + STREAM_FIRST_FRAME_S
        while not self._stop.is_set():
            blob = self._newest_blob(max(0.0, deadline - time.monotonic()))
            if blob is None:
                if time.monotonic() >= deadline:
                    raise StreamFallback(f"the stream gave no frame within {STREAM_FIRST_FRAME_S:g} s "
                                         "of STREAM_ON")
                continue
            decoded = self._decode(blob)
            if decoded is not None:
                return decoded
        raise Stopped()

    def _decode(self, blob):
        """One stream BLOB -> (pixels, depth_bits); None when malformed (counted, decision 3).

        The frame size is the driver's own, not ours: a length that matches any of ``candidates``
        is adopted (the first frame decides which is real -- the driver's echo can be stale or
        already converted) and becomes the size every later frame must have.  A frame that
        matches nothing counts towards the five-malformed rule, and the fallback marks this view.
        """
        first_error = None
        for width, height in list(self.candidates) or [(self.frame_width, self.frame_height)]:
            try:
                pixels, depth = decode_stream_frame(blob["data"], width, height,
                                                    fmt=blob.get("format") or "")
            except adp_indi.FrameError as exc:
                first_error = first_error or exc
                continue
            if (width, height) != (self.frame_width, self.frame_height):
                self._log(f"the driver's stream frames are {width}x{height}, not the "
                          f"{self.frame_width}x{self.frame_height} that was requested; using the "
                          "driver's own size")
                self.frame_width, self.frame_height = width, height
                self.candidates = [(width, height)]
            self.malformed = 0
            if self.depth_bits is None:
                self.depth_bits = depth
                self._log(f"the stream sends {depth}-bit frames ({len(blob['data'])} B for "
                          f"{self.frame_width}x{self.frame_height})")
                # R6: never touch STREAM_FULL_DEPTH while the stream runs (the driver wedges on
                # property changes under a running stream); the snapshot restore puts the driver's
                # own value back once the stream is off, and the 8-bit ceiling still applies below.
            self.frames += 1
            return pixels, depth
        self.malformed += 1
        self._log(f"stream frame unusable ({self.malformed}): {first_error}")
        if self.malformed >= MAX_CONSECUTIVE_FRAME_ERRORS:
            raise StreamFallback(f"five malformed stream frames in a row ({first_error})",
                                 view=True) from None
        return None

    def _newest_blob(self, timeout=0.0):
        """The newest BLOB of this device, dropping every older one (decision 4); None on timeout."""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            for index in range(len(self.client.blobs) - 1, -1, -1):
                blob = self.client.blobs[index]
                if blob.get("device") == self.device:
                    del self.client.blobs[:]
                    return blob
            if self.client.blobs:
                del self.client.blobs[:]      # not ours: a stale frame is dropped, never queued
            if self._stop.is_set() or time.monotonic() >= deadline:
                return None
            try:
                self.client.pump(min(0.25, max(0.02, deadline - time.monotonic())))
            except (adp_indi.IndiError, OSError) as exc:
                raise StreamFallback(f"the INDI connection dropped ({exc})") from None


# --- the worker loop -------------------------------------------------------------------------------

def expose_frame(client, device, seconds, *, stop, extra=FRAME_EXTRA_S, clear_busy=None):
    """One exposure with a live-view timeout and stop checks; mirrors adp_indi.Camera.expose_once.

    adp_indi's FRAME_MARGIN_S (60 s) is tuned for capture runs; the live view needs a tighter bound
    so an unplugged camera fails in seconds, and the wait loops must notice the stop flag.

    ``clear_busy`` (the camera's ``clear_stuck_exposure``) is called when the camera was not idle
    within ``IDLE_TIMEOUT_S`` -- a previous frame's readout stalled mid-session (soak 2026-11-18:
    five 10 s idle waits in a row ended the session in exposure mode).  It aborts and settles, or
    raises its own clear error when the camera never idles; the idle wait is then retried once.
    """
    c, d = client, device

    def wait(condition, timeout, what):
        c.wait_until(lambda: stop.is_set() or condition(), timeout, what)
        if stop.is_set():
            raise Stopped()

    def camera_idle():
        wait(lambda: c.state(d, "CCD_EXPOSURE") != "Busy", IDLE_TIMEOUT_S, "the camera to be idle")

    try:
        camera_idle()
    except adp_indi.IndiError:
        if clear_busy is None or stop.is_set():
            raise
        clear_busy()                     # abort + settle, or a clear error when it never idles
        camera_idle()                    # retried once: a second timeout counts as a frame error
    c.blobs.clear()
    before = c.updates(d, "CCD_EXPOSURE")
    c.new_vector(d, "CCD_EXPOSURE", "Number", {"CCD_EXPOSURE_VALUE": f"{seconds:g}"})
    try:
        wait(lambda: any(blob["device"] == d for blob in c.blobs)
             or (c.updates(d, "CCD_EXPOSURE") > before and c.state(d, "CCD_EXPOSURE") == "Alert"),
             float(seconds) + float(extra), "the frame")
    except adp_indi.IndiError as exc:
        raise adp_indi.FrameError(str(exc)) from None
    blob = next((blob for blob in c.blobs if blob["device"] == d), None)
    if blob is None:
        raise adp_indi.FrameError(f"exposure failed: {c.last_message(d) or 'CCD_EXPOSURE Alert'}")
    try:
        wait(lambda: c.updates(d, "CCD_EXPOSURE") > before and c.state(d, "CCD_EXPOSURE") != "Busy",
             READY_TIMEOUT_S, "the camera to finish the frame")
    except adp_indi.IndiError as exc:
        raise adp_indi.FrameError(str(exc)) from None
    if c.state(d, "CCD_EXPOSURE") == "Alert":
        raise adp_indi.FrameError(f"exposure ended in Alert: {c.last_message(d) or 'no message'}")
    if blob["format"].lower() not in (".fits", ".fit", "fits"):
        raise adp_indi.FrameError(f"driver sent format {blob['format']!r}, expected .fits (compression on?)")
    return blob["data"]


class Worker:
    """Connect, apply settings, stream frames into the spool, restore on every exit path."""

    def __init__(self, args):
        self.args = args
        self.spool = Path(args.spool)
        self.stop = threading.Event()
        self.seq = int(args.seq_base) - 1        # --seq-base is the seq of the first frame
        self.frames = 0
        self.errors = 0
        self.settings = read_settings(self.spool)
        self.generation = self.settings.get("generation")
        self.camera = {}
        self.roi_mode = "none"
        self.best = {"hfr_px": None, "seq": None}
        self.capture = "exposure"                # "stream" or "exposure" (design decision 11)
        self.stream_note = None                  # why the session is not streaming, when it is not
        self.stream = None                       # the StreamSource while one is running
        self.stream_off_owed = False             # a STREAM_OFF the driver has not confirmed yet
        self.fallback = False                    # decision 3: a structural failure sticks for the session
        self.fallback_view = None                # ... a view-geometry failure blocks just that view
        self.fallback_geometry = False
        self.depth_bits = None
        self.interval_ms = None
        self.restore_errors = []                 # a failed restore exits non-zero -> error alert
        self._started_at = time.time()
        self._last_start = None

    # spool / status
    def status(self, state, **extra):
        payload = {"state": state, "pid": os.getpid(), "seq": self.seq, "frames": self.frames,
                   "camera": self.camera or None, "roi_mode": self.roi_mode,
                   "capture": self.capture, "stream_note": self.stream_note,
                   "depth_bits": self.depth_bits, "interval_ms": self.interval_ms,
                   "settings": self.settings}
        payload.update(extra)
        write_json_atomic(self.spool / "status.json", payload)
        return payload

    def _log(self, message):
        print(f"liveview: {message}", file=sys.stderr, flush=True)

    # settings
    def _apply_roi(self, setup, width, height, force_software):
        """Set CCD_FRAME/CCD_BINNING for the current ROI; decides hardware vs software.

        Returns (effective roi in camera px or None for the overview, mode "roi"|"overview").
        A driver that lacks or refuses CCD_FRAME/CCD_BINNING falls back to software ROI on full
        frames (design R2), reported in ``roi_mode``.
        """
        roi = self.settings.get("roi")
        if roi is None:
            self.roi_mode = "none"
            # R1: the overview's single exposures need binning 1x1. The overview *stream* bins
            # 2x2 at the camera (and a fallback or a settings change away from it must not leave
            # that binning in place: a binned exposure would come back half size with tap
            # coordinates and HFR off by 2). Binning goes first: the driver range-checks the frame
            # against it.
            try:
                setup.apply_binning(1, 1)
            except adp_indi.IndiError as exc:
                self._log(f"CCD_BINNING 1x1 reset failed ({exc}); continuing")
            try:
                setup.apply_frame(0, 0, width, height)
            except adp_indi.IndiError as exc:
                self._log(f"CCD_FRAME full-frame reset failed ({exc}); continuing")
            return None, "overview"
        effective = normalize_roi(roi, width, height)
        try:
            setup.apply_binning()
        except adp_indi.IndiError as exc:
            self._log(f"CCD_BINNING refused ({exc}); falling back to software ROI")
            force_software = True
        if not force_software:
            try:
                setup.apply_frame(effective["x"], effective["y"], effective["width"], effective["height"])
            except adp_indi.IndiError as exc:
                self._log(f"CCD_FRAME refused ({exc}); falling back to software ROI")
                force_software = True
            wanted = (effective["x"], effective["y"], effective["width"], effective["height"])
            if not force_software and setup.confirm_frame(wanted):
                self.roi_mode = "hardware"
                return effective, "roi"
            readback = setup.frame_readback()
            if not force_software:
                if readback is None:
                    self._log("driver did not confirm CCD_FRAME; falling back to software ROI on full frames")
                else:
                    self._log(f"driver kept CCD_FRAME {readback} instead of {wanted}; "
                              "falling back to software ROI")
        try:
            setup.apply_frame(0, 0, width, height)
        except adp_indi.IndiError as exc:
            self._log(f"CCD_FRAME full-frame reset failed ({exc}); continuing")
        self.roi_mode = "software"
        return effective, "roi"

    # stream mode
    def _stream_plan(self, client, mode, settings=None):
        """(capture, stream_note) for these settings: the decision-2 conditions, exactly.

        ``settings`` defaults to the live session settings; ``_camera_facing`` passes the previous
        settings to compare the old plan against the new one without touching worker state.
        Presence is the decision's own input, so wait for the driver's definitions to settle
        first (measured 2026-11-19: the stream properties are defined last in the driver's
        post-connect burst, and a CCD_BINNING write makes the driver re-send them -- both used to
        read as "the driver has no CCD_VIDEO_STREAM/..."; a settled driver costs nothing, a burst
        in flight is waited out, bounded by DEFINITIONS_SETTLE_S).
        """
        settings = self.settings if settings is None else settings
        wait_for_definitions(client, self.args.device)
        if os.environ.get("ADP_LIVEVIEW_STREAM", "1").strip() == "0":
            return "exposure", "stream mode is off (ADP_LIVEVIEW_STREAM=0)"
        if self.fallback:
            return "exposure", self.stream_note
        if self.fallback_geometry and self._view_key(mode, settings) == self.fallback_view:
            return "exposure", self.stream_note
        if not stream_supported(client, self.args.device):
            return "exposure", ("the driver has no CCD_VIDEO_STREAM/CCD_STREAM_FRAME/"
                                "STREAMING_EXPOSURE")
        if self.args.software_roi:
            return "exposure", "software ROI (--software-roi) uses single exposures"
        exposure = float(settings["exposure_s"])
        if exposure > STREAM_EXPOSURE_MAX_S:
            return "exposure", (f"exposure {exposure:g} s is above the "
                                f"{STREAM_EXPOSURE_MAX_S:g} s stream limit")
        if mode == "roi" and self.roi_mode == "software":
            return "exposure", "the driver does not accept a hardware ROI"
        if mode == "overview":
            if settings.get("color"):
                return "exposure", ("the colour overview uses single exposures until the binned "
                                    "mosaic is known to be GRBG")
            if client.prop(self.args.device, "CCD_BINNING") is None:
                return "exposure", "the driver has no CCD_BINNING for the 2x2 overview"
        return "stream", None

    @staticmethod
    def _view_key(mode, settings):
        """The camera-facing view of a settings dict: the overview, or the ROI's own numbers.

        Two settings that render differently but point the camera at the same thing share a key;
        a geometry fallback blocks only its own key, so the next change to *another* view retries
        the stream once (bounded by the view change).
        """
        roi = settings.get("roi")
        if mode != "roi" or not roi:
            return "overview"
        return ("roi", roi.get("cx"), roi.get("cy"), roi.get("size"))

    def _confirm_stream_off(self, client):
        """STREAM_OFF when an earlier session left the stream on, before any settings write.

        A hard-killed or wedged session can leave ``CCD_VIDEO_STREAM`` On.  Starting on top of it
        would pump unbounded BLOBs into this connection and write binning/frames under a running
        stream -- the state decision 8 exists to prevent.  Bounded and log-only on failure: a
        driver or server that is really gone still ends the session through the normal loop (and
        the app's ``indi_hung`` advice), it is not masked here.
        """
        prop = client.prop(self.args.device, "CCD_VIDEO_STREAM")
        if prop is None:
            return
        values = prop["values"]
        if values.get("STREAM_OFF") == "On" and values.get("STREAM_ON") != "On":
            return
        self._log("CCD_VIDEO_STREAM was left on by an earlier session; switching it off first")
        try:
            client.set_and_confirm(self.args.device, "CCD_VIDEO_STREAM", "Switch",
                                   adp_indi.switch_values(prop, "STREAM_OFF"),
                                   timeout=STREAM_OFF_WAIT_S)
        except adp_indi.IndiError as exc:
            self._log(f"STREAM_OFF was not confirmed ({exc}); continuing")
        deadline = time.monotonic() + STREAM_DRAIN_S     # one late frame can still arrive
        while time.monotonic() < deadline and not self.stop.is_set():
            try:
                client.pump(min(0.2, max(0.02, deadline - time.monotonic())))
            except (adp_indi.IndiError, OSError):
                break
        client.blobs.clear()

    def _start_stream(self, client, setup, roi, mode):
        """Start the stream for the current settings; StreamFallback when it cannot be used."""
        shape = "overview" if mode == "overview" else "roi"
        fps = min(max(float(self.settings["fps_max"]), STREAM_FPS_LIMITS[0]), STREAM_FPS_LIMITS[1])
        source = StreamSource(client, self.args.device, setup, shape=shape, roi=roi,
                              width=int(self.camera["width"]), height=int(self.camera["height"]),
                              exposure_s=self.settings["exposure_s"], fps=fps, stop=self.stop,
                              log=self._log)
        self.stream = source
        source.start()
        self.capture, self.stream_note = "stream", None
        self.fallback = False                    # a retry that streams clears the fallback state
        self.fallback_geometry = False
        self.fallback_view = None
        self.depth_bits = source.depth_bits
        self._log(f"stream on ({shape}, {source.frame_width}x{source.frame_height}, "
                  f"{source.depth_bits}-bit, target {fps:g} fps)")
        return source

    def _stop_stream(self):
        """Switch the running stream off (decision 9: before any settings change is applied).

        A failed switch-off is logged, never fatal (decision 8); ``self.stream`` is cleared either
        way, so the caller never sees a half-stopped source.  ``stream_off_owed`` remembers it, so
        the session's end tries again and reports it.
        """
        if self.stream is None:
            return
        if self.stream_off_owed:                 # an earlier source's: only a write settles it
            self.stream.switched_on = True
        self.stream_off_owed = True
        try:
            self.stream_off_owed = not self.stream.stop()
        except Exception as exc:
            self._log(f"stream stop failed ({exc})")
        finally:
            self.stream = None

    def _stream_fallback(self, client, setup, exc):
        """Decision 3: switch the stream off; a structural failure keeps single exposures for the
        session, a view-geometry failure (``StreamFallback.view``) blocks only that view so the
        next camera-facing change to another view tries the stream once more (one wrong overview
        geometry must not leave the whole session on exposures; soak 2026-11-18)."""
        self._stop_stream()
        self.capture = "exposure"
        self.stream_note = str(exc)
        self._log(f"stream fallback: {exc}")
        try:                                 # put the exposure path's camera state back
            roi, mode = self._apply_roi(setup, int(self.camera["width"]), int(self.camera["height"]),
                                        self.args.software_roi)
        except adp_indi.IndiError as error:
            self._log(f"the ROI could not be re-applied after the fallback ({error}); continuing")
            roi = self.settings.get("roi")
            mode = "roi" if roi else "overview"
        if getattr(exc, "view", False):
            self.fallback_view = self._view_key(mode, self.settings)
            self.fallback_geometry = True
        else:
            self.fallback = True
        self.status("streaming", roi=roi, mode=mode)   # so the app sees capture/stream_note at once
        return roi, mode

    def _camera_facing(self, previous, settings, client, mode) -> bool:
        """True when a settings change must stop and restart the stream (N1, 2026-11-16 review).

        Camera-facing: the view/ROI, ``exposure_s``, gain/offset, ``fps_max`` when it changes the
        driver's ``LIMITS_PREVIEW_FPS``, and colour when it flips the capture path (the colour
        overview uses single exposures, so toggling colour there starts or stops the stream).
        Everything else -- the stretch mode and values, and colour in the region view, which is
        rendered in software -- is applied by the render path alone: every stop/start resets the
        camera on the USB bus and costs one more driver stream cycle, and the driver wedged
        within 1-3 cycles on the bench (2026-11-15).
        """
        if settings.get("roi") != previous.get("roi"):
            return True
        if float(settings["exposure_s"]) != float(previous["exposure_s"]):
            return True
        if (int(settings["gain"]), int(settings["offset"])) != (int(previous["gain"]),
                                                                int(previous["offset"])):
            return True
        if stream_fps_element(settings["fps_max"]) != stream_fps_element(previous["fps_max"]):
            return True
        if bool(settings.get("color")) != bool(previous.get("color")):
            return (self._stream_plan(client, mode, settings)[0]
                    != self._stream_plan(client, mode, previous)[0])
        return False

    # main loop
    def run(self):
        args = self.args
        self.spool.mkdir(parents=True, exist_ok=True)
        self.status("connecting")
        client = server = camera = setup = None
        try:
            client, server = adp_indi.connect_or_start(args.host, args.port, args.driver,
                                                       args.allow_start_indi)
            camera = adp_indi.Camera(client, args.device)
            setup = CameraSetup(client, args.device, log=self._log)
            camera.open()
            # The driver's definitions arrive as a burst after connect -- the stream properties
            # last and defined twice (measured 2026-11-19) -- so wait for it to settle before any
            # presence-based step: _confirm_stream_off reads CCD_VIDEO_STREAM, snapshot() records
            # the stream properties for the restore, and the ROI/plan decisions below read
            # CCD_BINNING/CCD_FRAME/STREAM_PROPS (9 of 10 fresh overview starts used to fall back
            # to single exposures by reading them too early).
            wait_for_definitions(client, args.device, STREAM_PROPS)
            self._confirm_stream_off(client)   # a stream left on by an earlier session (hard kill)
            camera.clear_stuck_exposure()     # a camera left Busy (e.g. by an aborted Ekos frame) never idles
            setup.snapshot()
            info = client.prop(args.device, "CCD_INFO") or {}
            frame = setup.frame_readback() or {}
            try:
                width = int(float(info["values"]["CCD_MAX_X"]))
                height = int(float(info["values"]["CCD_MAX_Y"]))
            except (KeyError, TypeError, ValueError):
                width = int(frame.get("WIDTH") or 0)
                height = int(frame.get("HEIGHT") or 0)
            if width <= 0 or height <= 0:
                raise adp_indi.IndiError(f"{args.device} has no usable CCD_INFO/CCD_FRAME size")
            setup.sensor = (width, height)
            client.enable_blob(args.device, "Also")
            setup.apply_upload_and_formats()
            for note in setup.notes:
                self._log(note)
            self.camera = {"width": width, "height": height, "bayer": "GRBG"}
            roi, mode = self._apply_roi(setup, width, height, args.software_roi)
            setup.apply_gain_offset(self.settings["gain"], self.settings["offset"])
            self.capture, self.stream_note = self._stream_plan(client, mode)
            if self.capture == "stream":
                try:
                    self._start_stream(client, setup, roi, mode)
                except StreamFallback as exc:
                    roi, mode = self._stream_fallback(client, setup, exc)
            else:
                self._log(f"single exposures: {self.stream_note}")
            self.status("streaming", roi=roi, mode=mode)
            self._loop(client, camera, setup, width, height, roi, mode)
            self.status("stopped", reason="stop requested")
            return 0
        except Stopped:
            self._log("stop requested")
            self.status("stopped", reason="stop requested")
            return 0
        except adp_indi.IndiError as exc:
            self._log(f"INDI error: {exc}")
            self.status("error", error=str(exc))
            return 1
        except Exception as exc:  # unexpected: still restore in the finally
            self._log(f"error: {exc!r}")
            self.status("error", error=repr(exc))
            return 1
        finally:
            if client is not None:
                self._shutdown(client, camera, setup)
            if server is not None:
                adp_indi.stop_server(server)

    def _shutdown(self, client, camera, setup):
        """Every exit path: STREAM_OFF first, then abort/settle, then the snapshot restore.

        A failure anywhere lands in ``restore_errors``: the worker exits non-zero so the app
        raises an error alert instead of leaving the camera streaming or binned (decision 8).
        """
        errors = []
        if self.stream is not None:
            self._stop_stream()
        elif self.stream_off_owed or not stream_reads_off(client, self.args.device):
            # No running source, but a fallback's STREAM_OFF was not confirmed, or an earlier
            # session's stream was only defined after the start-up check.
            self.stream_off_owed = not switch_stream_off(client, self.args.device, self._log)
        if self.stream_off_owed:
            errors.append("CCD_VIDEO_STREAM did not confirm STREAM_OFF")
        if camera is not None:
            try:
                aborted = camera.abort()
                # abort mid-exposure: Idle at first, then Busy again ~2 s later (measured); settle
                # re-aborts until it stays quiet. 8 s keeps it inside the app's 10 s cancel grace.
                camera.settle(timeout=8.0, watch=aborted)
            except Exception as exc:
                self._log(f"abort failed: {exc}")
        if setup is not None:
            try:
                errors.extend(setup.restore())
            except Exception as exc:
                errors.append(f"restore failed: {exc}")
            for error in errors:
                self._log(f"restore: {error}")
        if camera is not None:
            try:
                camera.restore()
            except Exception as exc:
                self._log(f"camera restore failed: {exc}")
        try:
            client.close()
        except Exception:
            pass
        self.restore_errors = errors
        if errors:
            self._log("restore failed: " + "; ".join(errors))
        return errors

    def _heartbeat_lost(self):
        timeout = float(self.args.heartbeat_timeout)
        if timeout <= 0:
            return False
        path = self.spool / "heartbeat"
        try:
            age = time.time() - path.stat().st_mtime
        except OSError:
            age = time.time() - self._started_at
        return age > timeout

    def _sleep(self, seconds):
        deadline = time.monotonic() + max(0.0, seconds)
        while not self.stop.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.1, remaining))

    def _loop(self, client, camera, setup, width, height, roi, mode):
        while not self.stop.is_set():
            if self._heartbeat_lost():
                raise Stopped()
            settings = read_settings(self.spool)
            generation = settings.get("generation")
            if generation != self.generation:
                self.generation = generation
                previous = self.settings
                roi_changed = settings.get("roi") != previous.get("roi")
                camera_facing = self._camera_facing(previous, settings, client, mode)
                self.settings = settings
                if camera_facing:
                    # Decision 9: STREAM_OFF first, then the new settings (binning and frames
                    # before the stream frame), then STREAM_ON again. R2: binning and CCD_FRAME
                    # used to be applied under a running 2x2 stream, which the real driver may
                    # wedge on. N1: a render-only change (stretch, colour in the region view)
                    # stops nothing.
                    self._stop_stream()
                    setup.apply_gain_offset(settings["gain"], settings["offset"])
                    if roi_changed:
                        roi, mode = self._apply_roi(setup, width, height, self.args.software_roi)
                        self.best = {"hfr_px": None, "seq": None}
                    roi, mode = self._settings_changed(client, setup, roi, mode, width, height)
                self._log(f"settings generation {generation}"
                          f"{' (camera-facing)' if camera_facing else ' (render only)'}: "
                          f"exposure {settings['exposure_s']} s, gain {settings['gain']}, "
                          f"offset {settings['offset']}, roi {settings['roi']}, "
                          f"fps {settings['fps_max']}, color {settings.get('color', False)}, "
                          f"mode {mode}, capture {self.capture}")
                self.status("streaming", roi=roi, mode=mode)
            if self.capture == "stream":
                self._stream_frame(client, setup, roi, mode)
            else:
                self._exposure_frame(client, camera, setup, roi, mode)

    def _settings_changed(self, client, setup, roi, mode, width, height):
        """Decision 9's second half: apply the new settings (binning first), then stream on.

        The caller has already switched the stream off (``_stop_stream``, decision 9's first half).
        Returns the (roi, mode) the loop should use.  A change that no longer allows the stream
        (a long exposure, the colour overview) keeps single exposures until a later change allows
        it again; a decision-3 fallback is sticky for the whole session.
        """
        capture, note = self._stream_plan(client, mode)
        if capture == "stream":
            try:
                self._start_stream(client, setup, roi, mode)
                return roi, mode
            except StreamFallback as exc:
                return self._stream_fallback(client, setup, exc)
        self.capture, self.stream_note = capture, note
        # The exposure path needs its own camera state back, always: the stream has left
        # CCD_FRAME at the full sensor (the stream frame above) and the overview's 2x2 behind,
        # so a hardware ROI must go back on CCD_FRAME or the frames would come back full size
        # and degrade the view to software ROI.  Binning 1x1 first, then the frame, as always.
        try:
            roi, mode = self._apply_roi(setup, width, height, self.args.software_roi)
        except adp_indi.IndiError as exc:
            self._log(f"the ROI could not be re-applied ({exc}); continuing")
        return roi, mode

    def _exposure_frame(self, client, camera, setup, roi, mode):
        """One single-exposure frame (today's path, unchanged) and its pacing sleep.

        A camera that is not idle (a stalled previous readout) is abort+settled by
        ``clear_stuck_exposure`` and the exposure retried once; a camera that never idles raises
        its clear error, which ends the session at once instead of five 10 s idle waits (soak
        2026-11-18).
        """
        exposure = self.settings["exposure_s"]
        period = pace_period(exposure, self.settings["fps_max"], mode)
        started = time.monotonic()
        try:
            data = expose_frame(client, camera.device, exposure, stop=self.stop,
                                clear_busy=camera.clear_stuck_exposure)
        except Stopped:
            raise
        except adp_indi.StuckCameraError as exc:
            self.status("error", error=str(exc), reason="the camera never went idle")
            raise adp_indi.IndiError(str(exc)) from None
        except (adp_indi.FrameError, adp_indi.IndiError) as exc:
            self.errors += 1
            self._log(f"frame failed ({self.errors}): {exc}")
            if self.errors >= MAX_CONSECUTIVE_FRAME_ERRORS:
                self.status("error", error=str(exc), reason="frames kept failing")
                raise adp_indi.IndiError(str(exc)) from None
            self.status("frame_error", error=str(exc))
            self._sleep(1.0)
            return
        self.errors = 0
        try:
            pixels, _cards = parse_fits(data)
        except (adp_indi.FrameError, ValueError) as exc:
            self.errors += 1
            self._log(f"frame unusable ({self.errors}): {exc}")
            if self.errors >= MAX_CONSECUTIVE_FRAME_ERRORS:
                raise adp_indi.IndiError(str(exc)) from None
            self._sleep(1.0)
            return
        if mode == "roi" and self.roi_mode == "hardware" and roi is not None \
                and pixels.shape != (roi["height"], roi["width"]):
            self._log(f"the driver sent a {pixels.shape[1]}x{pixels.shape[0]} frame for a "
                      f"{roi['width']}x{roi['height']} ROI; using software ROI from here on")
            self.roi_mode = "software"
            self.status("streaming", roi=roi, mode=mode)
        try:
            jpeg, meta = render_frame(pixels, mode=mode, roi=roi, roi_mode=self.roi_mode,
                                      stretch=self.settings["stretch"], quality=self.args.quality,
                                      color=self.settings.get("color", False))
        except ValueError as exc:
            self.errors += 1
            self._log(f"frame unusable ({self.errors}): {exc}")
            if self.errors >= MAX_CONSECUTIVE_FRAME_ERRORS:
                raise adp_indi.IndiError(str(exc)) from None
            self._sleep(1.0)
            return
        self._publish_frame(jpeg, meta, mode=mode, started=started, capture="exposure",
                            depth_bits=16, roi=roi)
        self._sleep(period - (time.monotonic() - started))

    def _stream_frame(self, client, setup, roi, mode):
        """One stream frame: newest only, paced to the session's fps_max, never queued."""
        source = self.stream
        if source is None:
            self._stream_fallback(client, setup, StreamFallback("the stream is not running"))
            return
        fps = min(max(float(self.settings["fps_max"]), STREAM_FPS_LIMITS[0]), STREAM_FPS_LIMITS[1])
        period = 1.0 / fps
        started = time.monotonic()
        try:
            frame = source.next_frame(timeout=max(STREAM_STALL_S, 3.0 * period))
        except StreamFallback as exc:
            self._stream_fallback(client, setup, exc)
            return
        if frame is None:
            self._stream_fallback(client, setup, StreamFallback(
                f"the stream sent no frame for {STREAM_STALL_S:g} s"))
            return
        pixels, depth = frame
        try:
            jpeg, meta = render_frame(
                pixels, mode=mode, roi=roi, roi_mode=self.roi_mode,
                stretch=self.settings["stretch"], quality=self.args.quality,
                color=self.settings.get("color", False),
                sat_threshold=(STREAM_8BIT_CEILING_ADU if depth == 8 else SATURATION_ADU),
                camera_bin=(2 if source.shape == "overview" else 1))
        except ValueError as exc:
            self.errors += 1
            self._log(f"stream frame unusable ({self.errors}): {exc}")
            if self.errors >= MAX_CONSECUTIVE_FRAME_ERRORS:
                self._stream_fallback(client, setup, StreamFallback(str(exc)))
            return
        self.errors = 0
        self._publish_frame(jpeg, meta, mode=mode, started=started, capture="stream",
                            depth_bits=depth, roi=roi)
        self._sleep(period - (time.monotonic() - started))

    def _publish_frame(self, jpeg, meta, *, mode, started, capture, depth_bits, roi):
        """Sequence, best-so-far, timing and the spool write, shared by both capture paths."""
        self.seq += 1
        self.frames += 1
        if meta["hfr_px"] is not None and (self.best["hfr_px"] is None
                                           or meta["hfr_px"] < self.best["hfr_px"]):
            self.best = {"hfr_px": meta["hfr_px"], "seq": self.seq}
        frame_ms = int((time.monotonic() - started) * 1000)
        interval_ms = frame_ms if self._last_start is None else int((started - self._last_start) * 1000)
        self._last_start = started
        self.depth_bits = depth_bits
        self.interval_ms = interval_ms
        meta = dict(meta, seq=self.seq, at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    mono_s=self._mono(), exposure_s=self.settings["exposure_s"],
                    gain=self.settings["gain"], offset=self.settings["offset"], mode=mode,
                    roi_mode=self.roi_mode, roi=roi, camera=self.camera, frame_ms=frame_ms,
                    interval_ms=interval_ms, capture=capture, depth_bits=depth_bits,
                    hfr_best_px=self.best["hfr_px"], hfr_best_seq=self.best["seq"])
        write_frame(self.spool, self.seq, jpeg, meta)
        if self.seq % 20 == 1 or self.frames == 1:
            self._log(f"frame {self.seq} ({mode}/{self.roi_mode}/{capture}): {len(jpeg)} B, "
                      f"peak {meta['peak_adu']} ADU, hfr {meta['hfr_px']}, "
                      f"fwhm {meta['fwhm_arcsec']} arcsec, {meta['frame_ms']} ms "
                      f"({1000.0 / max(1, meta['interval_ms']):.1f} fps)")
        return meta

    @staticmethod
    def _mono():
        try:
            return round(time.clock_gettime(time.CLOCK_BOOTTIME), 3)
        except (AttributeError, OSError, ValueError):
            return None


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="ADP live-view worker (started by adp_liveview_api)")
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=7624)
    parser.add_argument("--device", default="SVBONY CCD SV705C")
    parser.add_argument("--driver", default="indi_svbony_ccd")
    parser.add_argument("--spool", required=True)
    parser.add_argument("--seq-base", type=int, default=1, dest="seq_base",
                        help="sequence number of the first frame (default 1)")
    parser.add_argument("--quality", type=int, default=DEFAULT_QUALITY)
    parser.add_argument("--software-roi", action="store_true", dest="software_roi",
                        help="never use CCD_FRAME/CCD_BINNING; crop the ROI in software (R2 fallback)")
    parser.add_argument("--heartbeat-timeout", type=float, default=15.0, dest="heartbeat_timeout",
                        help="exit and restore when the glue's heartbeat is older than this (0 = off)")
    parser.add_argument("--allow-start-indi", action="store_true", dest="allow_start_indi",
                        help="start a private indiserver when none is listening (tests only)")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    worker = Worker(args)

    def _on_signal(signum, _frame):
        print(f"liveview: signal {signum}: stopping", file=sys.stderr, flush=True)
        worker.stop.set()

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)
    code = worker.run()
    if worker.restore_errors:
        # A camera left streaming or binned is a safety failure: exit non-zero so the app raises
        # its live-view error alert (design decision 8), whatever the stop reason was.
        print("liveview: restore failed: " + "; ".join(worker.restore_errors), file=sys.stderr, flush=True)
        return 1
    return code


if __name__ == "__main__":
    sys.exit(main())
