#!/usr/bin/env python3
"""Fake preview worker for the adp_preview tests (stdlib only; no numpy/pillow).

Speaks the same CLI as ``pi/adp_preview_worker.py``: reads ``--path``, writes a small stand-in
JPEG to ``--out`` and prints the metadata JSON on stdout. The server's test-only
``ADP_PREVIEW_CMD`` override runs this script in place of the pinned uv command.

Env knobs (all optional):
  PREVIEW_FAKE_ERROR=<message>   print the error JSON on stderr and exit 1
  PREVIEW_FAKE_JPEG_SIZE=<n>     bytes of the fake JPEG body (default 64)
  PREVIEW_FAKE_NO_OUT=1          exit 0 without writing the output file
  PREVIEW_FAKE_DELAY_S=<s>       sleep this long before answering (a slow render)
  PREVIEW_FAKE_LOG=<file>        append one JSON line per run: {"path", "color", "start", "end"}
                                 (time.time() stamps, to check that renders never overlap)
  PREVIEW_FAKE_NO_STATS=1        omit the sky/saturation numbers (an older worker)
  PREVIEW_FAKE_SKY_ADU=<n>       green sky median in ADU (default 21120)
  PREVIEW_FAKE_SKY_PCT=<n>       the same as a percentage of full scale (default 32.23)
  PREVIEW_FAKE_SATURATED_PCT=<n> saturated pixel percentage (default 0.02)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

JPEG_MAGIC = b"\xff\xd8\xff\xd9"


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="fake preview worker (tests)")
    parser.add_argument("--path", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--color", type=int, default=0)
    parser.add_argument("--quality", type=int, default=84)
    parser.add_argument("--max-bytes", type=int, default=200_000, dest="max_bytes")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    error = os.environ.get("PREVIEW_FAKE_ERROR")
    if error:
        print(json.dumps({"error": error}), file=sys.stderr)
        return 1
    start = time.monotonic()
    wall_start = time.time()
    path = Path(args.path)
    delay = float(os.environ.get("PREVIEW_FAKE_DELAY_S") or 0)
    if delay > 0:
        time.sleep(delay)
    jpeg = JPEG_MAGIC[:-2] + b"P" * int(os.environ.get("PREVIEW_FAKE_JPEG_SIZE") or 64) + JPEG_MAGIC[-2:]
    if not os.environ.get("PREVIEW_FAKE_NO_OUT"):
        Path(args.out).write_bytes(jpeg)
    meta = {
        "name": path.name,
        "path": str(path),
        "size": path.stat().st_size,
        "jpeg_bytes": len(jpeg),
        "quality": args.quality,
        "render_ms": round((time.monotonic() - start) * 1000, 1),
        "color": bool(args.color),
        "object": "bright-core",
        "exposure": "2.0",
        "gain": "260",
        "date_obs": "2026-11-11T02:00:00",
        "frame_type": "Light",
        "cards": {},
    }
    if not os.environ.get("PREVIEW_FAKE_NO_STATS"):
        meta.update({
            "sky_adu": float(os.environ.get("PREVIEW_FAKE_SKY_ADU") or 21120),
            "sky_pct": float(os.environ.get("PREVIEW_FAKE_SKY_PCT") or 32.23),
            "saturated_pct": float(os.environ.get("PREVIEW_FAKE_SATURATED_PCT") or 0.02),
        })
    log = os.environ.get("PREVIEW_FAKE_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"path": str(path), "color": int(args.color),
                                     "start": wall_start, "end": time.time()}) + "\n")
    print(json.dumps(meta))
    return 0


if __name__ == "__main__":
    sys.exit(main())
