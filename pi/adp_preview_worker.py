#!/usr/bin/env python3
"""adp_preview_worker -- render one FITS frame to a JPEG preview for the sequence-frame preview.

Started by adp_preview under the pinned uv command (numpy + pillow). It reads the FITS file
read-only, reuses liveview's parse_fits, frame_statistics, superpixel/superpixel_rgb, white_balance,
auto_stretch and encode_jpeg, writes a JPEG to --out and prints the metadata as JSON on stdout. It
is nice'd and never writes to the raw file. The preview is the whole frame in liveview's "overview"
mode (8x software binning), so a 3856x2180 frame renders to 482x272 and stays cheap.

The metadata also carries the frame's exposure numbers, measured on the raw pixels before any
stretch (so the grey and colour previews of one frame agree): ``sky_adu`` (green median),
``sky_pct`` (the same as a percentage of the SV705C's 65520 full scale) and ``saturated_pct``
(fraction of all pixels at/above 65520).  adp_preview turns them into the ``X-Frame-Sky-*`` /
``X-Frame-Saturated-Pct`` headers.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import liveview  # noqa: E402


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="ADP sequence-frame preview worker")
    parser.add_argument("--path", required=True, help="the FITS file to preview (read-only)")
    parser.add_argument("--out", required=True, help="where to write the JPEG")
    parser.add_argument("--color", type=int, default=0,
                        help="1 = white-balanced RGB superpixel, 0 = grey (default)")
    parser.add_argument("--quality", type=int, default=liveview.DEFAULT_QUALITY)
    parser.add_argument("--max-bytes", type=int, default=200_000, dest="max_bytes",
                        help="JPEG size cap; lower the quality until it fits")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    try:
        os.nice(10)
    except OSError:
        pass
    start = time.monotonic()
    try:
        with open(args.path, "rb") as handle:
            data = handle.read()
        pixels, cards = liveview.parse_fits(data)
        statistics = liveview.frame_statistics(pixels)     # raw pixels: grey and colour agree
        quality = max(40, min(int(args.quality), 95))
        jpeg, meta = liveview.render_frame(pixels, mode="overview", roi=None,
                                           stretch={"mode": "auto"}, quality=quality,
                                           color=bool(args.color))
        while len(jpeg) > args.max_bytes and quality > 40:
            quality = max(40, quality - 15)
            jpeg, meta = liveview.render_frame(pixels, mode="overview", roi=None,
                                               stretch={"mode": "auto"}, quality=quality,
                                               color=bool(args.color))
        Path(args.out).write_bytes(jpeg)
        meta.update(statistics)
        meta.update({
            "name": Path(args.path).name,
            "path": args.path,
            "size": len(data),
            "jpeg_bytes": len(jpeg),
            "quality": quality,
            "render_ms": round((time.monotonic() - start) * 1000, 1),
            "object": cards.get("OBJECT"),
            "exposure": cards.get("EXPTIME"),
            "gain": cards.get("GAIN"),
            "date_obs": cards.get("DATE-OBS"),
            "frame_type": cards.get("IMAGETYP") or cards.get("FRAME"),
            "cards": cards,
        })
        print(json.dumps(meta, default=str))
    except Exception as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
