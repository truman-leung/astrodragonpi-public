#!/usr/bin/env python3
"""Fake live-view worker for the adp_liveview_api tests (stdlib only; no numpy/pillow).

Speaks the same spool protocol as ``pi/liveview.py`` so the glue can be tested without INDI or a
camera: it reads ``settings.json``, writes ``status.json`` and then one ``frame-NNNNNN.jpg`` +
``latest.json`` every ``LIVEVIEW_FAKE_INTERVAL`` seconds. The glue's test-only ``ADP_LIVEVIEW_CMD``
prefix runs this script with the same CLI arguments the real worker would get.

Env knobs (all optional):
  LIVEVIEW_FAKE_ERROR=<message>   write a status.json error and exit 1
  LIVEVIEW_FAKE_NO_FRAMES=1       report streaming but never write a frame
  LIVEVIEW_FAKE_INTERVAL=0.2      seconds between frames
  LIVEVIEW_FAKE_FRAMES=0          frames to write (0 = until signalled)
  LIVEVIEW_FAKE_HFR=3.5           hfr_px of every frame; "none" = no star found
  LIVEVIEW_FAKE_START_DELAY=0     seconds before status.json "streaming"
  LIVEVIEW_FAKE_CAPTURE=stream    "capture" in the status and every frame ("exposure" too)
  LIVEVIEW_FAKE_STREAM_NOTE=…     "stream_note" in the status (a fallback reason)
  LIVEVIEW_FAKE_DEPTH=16          "depth_bits" in the status and every frame (8 = the 8-bit tag)
  LIVEVIEW_FAKE_INTERVAL_MS=500   "interval_ms" in the status and every frame
  LIVEVIEW_FAKE_EXIT=0            exit code after the signal (1 = a failed restore -> the alert)
  LIVEVIEW_FAKE_IGNORE_SIGNALS=1  ignore SIGINT/SIGTERM so the app's escalation SIGKILLs it
On SIGINT/SIGTERM it writes ``status.json`` stopped, touches ``<spool>/fake-restored`` and exits 0.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import time
from pathlib import Path


def write_json(path, obj):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def main(argv=None):
    parser = argparse.ArgumentParser(description="fake live-view worker (tests)")
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--device")
    parser.add_argument("--driver")
    parser.add_argument("--spool", required=True)
    parser.add_argument("--seq-base", type=int, default=1, dest="seq_base")
    parser.add_argument("--quality", type=int)
    parser.add_argument("--software-roi", action="store_true")
    parser.add_argument("--heartbeat-timeout", type=float)
    parser.add_argument("--allow-start-indi", action="store_true")
    args, _unknown = parser.parse_known_args(argv)

    spool = Path(args.spool)
    spool.mkdir(parents=True, exist_ok=True)
    stop = {"flag": False}

    def _signal(signum, _frame):
        stop["flag"] = True

    if os.environ.get("LIVEVIEW_FAKE_IGNORE_SIGNALS") == "1":
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    else:
        signal.signal(signal.SIGINT, _signal)
        signal.signal(signal.SIGTERM, _signal)

    write_json(spool / "status.json", {"state": "connecting", "pid": os.getpid()})
    delay = float(os.environ.get("LIVEVIEW_FAKE_START_DELAY", "0"))
    if delay > 0:
        time.sleep(delay)
    error = os.environ.get("LIVEVIEW_FAKE_ERROR")
    if error:
        write_json(spool / "status.json", {"state": "error", "error": error})
        return 1

    settings = {}
    try:
        settings = json.loads((spool / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    capture = os.environ.get("LIVEVIEW_FAKE_CAPTURE", "stream")
    note = os.environ.get("LIVEVIEW_FAKE_STREAM_NOTE") or None
    depth = int(os.environ.get("LIVEVIEW_FAKE_DEPTH", "16"))
    interval_ms = int(os.environ.get("LIVEVIEW_FAKE_INTERVAL_MS", "500"))
    write_json(spool / "status.json",
               {"state": "streaming", "pid": os.getpid(), "settings": settings,
                "camera": {"width": 1280, "height": 1024, "bayer": "GRBG"},
                "roi_mode": "hardware" if settings.get("roi") else "none",
                "capture": capture, "stream_note": note, "depth_bits": depth,
                "interval_ms": interval_ms})

    interval = float(os.environ.get("LIVEVIEW_FAKE_INTERVAL", "0.2"))
    limit = int(os.environ.get("LIVEVIEW_FAKE_FRAMES", "0"))
    no_frames = os.environ.get("LIVEVIEW_FAKE_NO_FRAMES") == "1"
    hfr_env = os.environ.get("LIVEVIEW_FAKE_HFR", "3.5")
    hfr = None if hfr_env == "none" else float(hfr_env)
    seq, count = int(args.seq_base), 0
    while not stop["flag"]:
        if not no_frames:
            name = f"frame-{seq:06d}.jpg"
            (spool / name).write_bytes(b"FAKE-JPEG-" * 40)
            write_json(spool / "latest.json",
                       {"seq": seq, "file": name, "jpeg_bytes": 400,
                        "exposure_s": settings.get("exposure_s", 0.5),
                        "gain": settings.get("gain", 260), "offset": settings.get("offset", 10),
                        "mode": "roi" if settings.get("roi") else "overview",
                        "roi_mode": "hardware" if settings.get("roi") else "none",
                        "roi": settings.get("roi"), "camera": {"width": 1280, "height": 1024,
                                                               "bayer": "GRBG"},
                        "image": {"width": 256, "height": 256, "bin": 2},
                        "peak_adu": 12345, "saturated": False, "sat_threshold_adu": 60000,
                        "stars": 4, "hfr_px": hfr,
                        "fwhm_arcsec": None if hfr is None else round(2 * hfr * 0.5001, 3),
                        "star": None, "hfr_best_px": hfr, "hfr_best_seq": seq,
                        "stretch": {"mode": "auto", "black": 100.0, "white": 5000.0},
                        "frame_ms": 120, "interval_ms": interval_ms, "mono_s": round(time.monotonic(), 3),
                        "capture": capture, "depth_bits": depth,
                        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
            seq += 1
            count += 1
            if limit and count >= limit:
                break
        time.sleep(min(interval, 0.2))
    write_json(spool / "status.json", {"state": "stopped", "frames": count, "capture": capture,
                                       "stream_note": note})
    (spool / "fake-restored").write_text("ok", encoding="utf-8")
    exit_code = int(os.environ.get("LIVEVIEW_FAKE_EXIT", "0"))
    if exit_code:
        print(f"liveview: restore: CCD_BINNING refused (fake exit {exit_code})", file=sys.stderr)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
