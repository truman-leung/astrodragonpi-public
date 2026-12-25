#!/usr/bin/env python3
"""Capture the 16 ADP web-app screens and build side-by-side sheets vs the mockups.

All 16 screens (15 approved mockup screens plus Help) are captured from
tests/webapp_ui/mock_server.py with Playwright WebKit at 390x844 CSS px,
deviceScaleFactor 2 (780x1688 px images). Each screen gets a contact sheet with
the approved mockup on the left and the live render on the right, saved under
/tmp/adp-ui-shots/ (never in the repo).

Usage:
    python3 tests/webapp_ui/shots.py [--out /tmp/adp-ui-shots] [--port 0]
        [--playwright-module /tmp/adp-ui-shots/node_modules]

Requirements:
    * Pillow for the contact sheets (`pip install pillow`; the capture itself
      does not need it).
    * Node + Playwright with WebKit for the installed version, e.g.
          mkdir -p /tmp/adp-ui-shots && cd /tmp/adp-ui-shots
          npm install playwright && npx playwright install webkit
      then pass --playwright-module /tmp/adp-ui-shots/node_modules (also read
      from $ADP_PLAYWRIGHT_MODULE).

Outputs:
    <out>/live/<Mockup>.png        captured screen (780x1688)
    <out>/sheets/<Mockup>.png      mockup | live contact sheet
    <out>/manifest.json            per-screen checks, layout metrics, errors
    <out>/summary.json             pixel stats and check summary per screen
    <out>/mock_server.log          mock server log

This is a front-end comparison against the fake API. It is not a hardware or
real-Pi verification.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MOCK_SERVER = Path(__file__).resolve().parent / "mock_server.py"
CAPTURE = Path(__file__).resolve().parent / "shots_capture.mjs"
DEFAULT_OUT = Path("/tmp/adp-ui-shots")
DEFAULT_PLAYWRIGHT = "/tmp/adp-ui-shots/node_modules"
MOCKUPS = REPO / "docs" / "design" / "ui-mockups" / "png"

SHEET_W, SHEET_H = 780, 1688
MARGIN, LABEL_H, FOOTER_H = 20, 52, 84


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for_api(base_url: str, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/api/status", timeout=1) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, OSError) as error:  # server not up yet
            last_error = error
        time.sleep(0.1)
    raise SystemExit(f"mock server did not answer /api/status at {base_url}: {last_error}")


def near_white_count(image) -> int:
    """Count pixels that are near-white (all three channels > 200)."""
    from PIL import ImageChops

    red, green, blue = image.convert("RGB").split()
    threshold = lambda value: 255 if value > 200 else 0  # noqa: E731
    mask = ImageChops.darker(ImageChops.darker(red.point(threshold), green.point(threshold)), blue.point(threshold))
    return int(mask.histogram()[255])


def sheet_font(size: int, bold: bool = False):
    from PIL import ImageFont

    candidates = [
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/SFNS.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ]
    for candidate in candidates:
        if Path(candidate).exists():
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
    return ImageFont.load_default()


def build_sheet(entry: dict, mockup_path: Path, sheet_path: Path, stats: dict) -> None:
    from PIL import Image, ImageChops, ImageDraw, ImageStat

    live = Image.open(entry["shot"]).convert("RGB")
    if live.size != (SHEET_W, SHEET_H):
        raise SystemExit(f"{entry['mockup']}: capture is {live.size}, expected {(SHEET_W, SHEET_H)}")

    panels = []
    labels = []
    mockup = Image.open(mockup_path).convert("RGB") if mockup_path.exists() else None
    if mockup is not None:
        panels = [mockup, live]
        labels = [f"MOCKUP · {entry['mockup']}", f"LIVE · {entry['mockup']} (fake API)"]
    else:
        panels = [None, live]
        labels = [f"NO MOCKUP · {entry['mockup']}", f"LIVE · {entry['mockup']} (fake API)"]

    width = MARGIN + SHEET_W + MARGIN + SHEET_W + MARGIN
    height = MARGIN + LABEL_H + SHEET_H + FOOTER_H + MARGIN
    canvas = Image.new("RGB", (width, height), (9, 9, 9))
    draw = ImageDraw.Draw(canvas)
    ink = (255, 90, 79)
    secondary = (238, 42, 34)
    line = (61, 12, 16)
    label_font = sheet_font(26, bold=True)
    note_font = sheet_font(18)
    small_font = sheet_font(15)

    for index, (panel, label) in enumerate(zip(panels, labels)):
        x = MARGIN + index * (SHEET_W + MARGIN)
        y = MARGIN + LABEL_H
        draw.text((x, MARGIN + 8), label, font=label_font, fill=ink)
        if panel is None:
            draw.rectangle([x, y, x + SHEET_W - 1, y + SHEET_H - 1], outline=line, width=2)
            note = "No mockup exists for this screen.\nHelp was added after the 2026-11-08 mockups."
            box = draw.multiline_textbbox((0, 0), note, font=note_font, spacing=8, align="center")
            draw.multiline_text(
                (x + (SHEET_W - (box[2] - box[0])) / 2, y + (SHEET_H - (box[3] - box[1])) / 2),
                note, font=note_font, fill=secondary, spacing=8, align="center",
            )
        else:
            canvas.paste(panel, (x, y))
            draw.rectangle([x, y, x + SHEET_W - 1, y + SHEET_H - 1], outline=line, width=1)

    footer_y = MARGIN + LABEL_H + SHEET_H + 12
    if stats["mockup_size"] is None:
        pixel_line = f"no mockup to compare   ·   near-white px: live {stats['live_white']:,}"
    else:
        pixel_line = (
            f"pixels differing > 24/255: {stats['differ_pct']:.1f}%   ·   mean abs diff: {stats['mean_diff']:.1f}/255   ·   "
            f"near-white px: mockup {stats['mockup_white']:,}, live {stats['live_white']:,}"
        )
    lines = [
        pixel_line,
        f"checks: {stats['check_summary']}",
        f"captured {stats['captured']} from tests/webapp_ui/mock_server.py (fake API) — not a real-Pi run",
    ]
    for offset, text in enumerate(lines):
        draw.text((MARGIN, footer_y + offset * 24), text, font=small_font if offset else note_font, fill=secondary if offset else ink)
    canvas.save(sheet_path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="output directory (default: /tmp/adp-ui-shots)")
    parser.add_argument("--port", type=int, default=0, help="mock server port (0 = pick a free one)")
    parser.add_argument("--playwright-module", default=os.environ.get("ADP_PLAYWRIGHT_MODULE", DEFAULT_PLAYWRIGHT),
                        help="node_modules directory containing playwright")
    parser.add_argument("--mockups", default=str(MOCKUPS), help="mockup PNG directory")
    parser.add_argument("--no-capture", action="store_true", help="only rebuild sheets from an existing manifest.json")
    args = parser.parse_args()

    try:
        from PIL import Image  # noqa: F401
    except ImportError:
        raise SystemExit("Pillow is required for the contact sheets: python3 -m pip install pillow")

    out = Path(args.out).expanduser()
    live_dir = out / "live"
    sheet_dir = out / "sheets"
    live_dir.mkdir(parents=True, exist_ok=True)
    sheet_dir.mkdir(parents=True, exist_ok=True)
    mockups = Path(args.mockups).expanduser()
    port = args.port or free_port()
    base_url = f"http://127.0.0.1:{port}"
    server = None
    node_rc = 0

    if not args.no_capture:
        if not (Path(args.playwright_module) / "playwright").exists():
            raise SystemExit(
                f"playwright not found in {args.playwright_module}\n"
                "Install it offline with:\n"
                "  mkdir -p /tmp/adp-ui-shots && cd /tmp/adp-ui-shots\n"
                "  npm install playwright && npx playwright install webkit"
            )
        server_log = open(out / "mock_server.log", "w")
        # HTTPServer.server_bind() calls socket.getfqdn() for the bound address;
        # on some macOS/Python builds that reverse lookup hangs for loopback.
        # The mock server never uses server_name, so stub it in the child only.
        launcher = (
            "import runpy, socket, sys\n"
            "socket.getfqdn = lambda name='': name or 'localhost'\n"
            f"sys.argv = [{str(MOCK_SERVER)!r}, '--port', {str(port)!r}]\n"
            f"runpy.run_path({str(MOCK_SERVER)!r}, run_name='__main__')\n"
        )
        server = subprocess.Popen(
            [sys.executable, "-u", "-c", launcher],
            cwd=str(REPO), stdout=server_log, stderr=subprocess.STDOUT,
        )
        try:
            wait_for_api(base_url)
            print(f"mock server: {base_url} (pid {server.pid})")
            node_rc = subprocess.run(
                ["node", str(CAPTURE), "--base-url", base_url, "--out", str(out),
                 "--playwright-module", str(Path(args.playwright_module).expanduser())],
                cwd=str(REPO), timeout=900,
            ).returncode
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
            server_log.close()

    manifest_path = out / "manifest.json"
    if not manifest_path.exists():
        raise SystemExit(f"no manifest at {manifest_path}")
    manifest = json.loads(manifest_path.read_text())
    captured = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")

    from PIL import Image, ImageChops, ImageStat

    summary = []
    for entry in manifest:
        mockup_path = mockups / f"{entry['mockup']}.png"
        live_path = Path(entry["shot"])
        if not live_path.exists():
            print(f"FAIL {entry['mockup']}: no capture")
            summary.append({**entry, "stats": None})
            continue
        if live_path.stat().st_size == 0:
            print(f"FAIL {entry['mockup']}: empty capture")
            summary.append({**entry, "stats": None})
            continue
        live = Image.open(live_path).convert("RGB")
        live_white = near_white_count(live)
        if mockup_path.exists():
            mockup = Image.open(mockup_path).convert("RGB")
            mockup_white = near_white_count(mockup)
            diff = ImageChops.difference(mockup, live)
            histogram = diff.convert("L").histogram()
            total = sum(histogram)
            differ = sum(count for value, count in enumerate(histogram) if value > 24)
            stats = {
                "mockup": str(mockup_path),
                "mockup_size": list(mockup.size),
                "live_size": list(live.size),
                "mean_diff": round(ImageStat.Stat(diff.convert("L")).mean[0], 2),
                "differ_pct": round(100 * differ / total, 2),
                "mockup_white": mockup_white,
                "live_white": live_white,
            }
        else:
            stats = {
                "mockup": None,
                "mockup_size": None,
                "live_size": list(live.size),
                "mean_diff": None,
                "differ_pct": None,
                "mockup_white": None,
                "live_white": live_white,
            }
        passed = sum(1 for c in entry["checks"] if c["ok"])
        failed = [c["name"] for c in entry["checks"] if not c["ok"]]
        stats["checks_passed"] = passed
        stats["checks_total"] = len(entry["checks"])
        stats["checks_failed"] = failed
        stats["check_summary"] = f"{passed}/{len(entry['checks'])} passed" + (f" — failed: {', '.join(failed)}" if failed else "")
        stats["captured"] = captured
        metrics = entry.get("metrics") or {}
        stats["layout"] = {
            "stop_visible": (metrics.get("stop") or {}).get("visible"),
            "stop_rect": (metrics.get("stop") or {}).get("rect"),
            "tabs_rect": (metrics.get("tabs") or {}).get("rect"),
            "active_tab": (metrics.get("tabs") or {}).get("active"),
            "screen_scroll_height": (metrics.get("screenNode") or {}).get("scrollHeight"),
            "screen_client_height": (metrics.get("screenNode") or {}).get("clientHeight"),
            "live_view": metrics.get("liveView"),
            "where": [
                {"disabled": w["disabled"], "w": w["width"], "caption": w["caption"], "reason": w["reason"], "overlaps_stop": w["overlapsStop"]}
                for w in metrics.get("where") or []
            ],
            "small_targets": metrics.get("smallTargets") or [],
            "controls_covered_by_stop": metrics.get("controlsCoveredByStop") or [],
        }
        sheet_path = sheet_dir / f"{entry['mockup']}.png"
        try:
            build_sheet(entry, mockup_path, sheet_path, stats)
        except SystemExit as error:
            print(f"FAIL {entry['mockup']}: {error}")
            stats["sheet"] = None
            summary.append({**entry, "stats": stats})
            continue
        stats["sheet"] = str(sheet_path)
        summary.append({**entry, "stats": stats})
        diff_text = f"{stats['differ_pct']:.1f}%" if stats["differ_pct"] is not None else "no mockup"
        print(
            f"{'PASS' if entry['ok'] else 'FAIL'} {entry['mockup']:<15} "
            f"white live={live_white:<6} diff={diff_text:<8} {stats['check_summary']}"
        )

    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    ok = sum(1 for entry in manifest if entry["ok"])
    print(f"\n{ok}/{len(manifest)} screens passed their checks; sheets in {sheet_dir}")
    return 0 if node_rc == 0 and ok == len(manifest) else 1


if __name__ == "__main__":
    sys.exit(main())
