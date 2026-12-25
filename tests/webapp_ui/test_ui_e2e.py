#!/usr/bin/env python3
"""Playwright end-to-end checks for the ADP field app against mock_server.py.

Run:
    uv run --with playwright python3 tests/webapp_ui/test_ui_e2e.py

The suite starts tests/webapp_ui/mock_server.py on 127.0.0.1:8099, drives
pi/app/ with the iPhone 13 profile in WebKit and prints one PASS/FAIL line
per assertion plus a final count. It never edits pi/app/*: a failure is
reported as a bug, with a screenshot under /tmp/adp-ui-e2e/.
"""
from __future__ import annotations

import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright, expect, Page

ROOT = Path(__file__).resolve().parents[2]
SERVER_SCRIPT = ROOT / "tests" / "webapp_ui" / "mock_server.py"
PORT = int(os.environ.get("ADP_UI_PORT", "8099"))   # override when another run holds 8099
BASE = f"http://127.0.0.1:{PORT}"
SHOTS = Path("/tmp/adp-ui-e2e")
SHOTS.mkdir(parents=True, exist_ok=True)
WEBKIT = Path.home() / "Library/Caches/ms-playwright/webkit-2388/pw_run.sh"

RESULTS: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": ok, "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + detail) if detail else ''}", flush=True)


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.2)
        return s.connect_ex(("127.0.0.1", port)) != 0


class MockServer:
    proc: subprocess.Popen | None = None

    @classmethod
    def start(cls, hold_open_ms: int | None = None, start_ms: int | None = None) -> None:
        cls.stop()
        if not _port_free(PORT):
            subprocess.run(["pkill", "-f", f"mock_server.py --port {PORT}"], check=False)
            time.sleep(0.3)
        env = dict(os.environ)
        if hold_open_ms is not None:
            env["ADP_MOCK_HOLD_OPEN_MS"] = str(hold_open_ms)
        if start_ms is not None:
            env["ADP_MOCK_START_MS"] = str(start_ms)
        cls.proc = subprocess.Popen(
            [sys.executable, str(SERVER_SCRIPT), "--port", str(PORT), "--scenario", "auto"],
            cwd=str(ROOT), text=True, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, env=env,
        )
        for _ in range(100):
            try:
                urllib.request.urlopen(f"{BASE}/api/status", timeout=0.5).read()
                return
            except Exception:
                time.sleep(0.15)
        raise RuntimeError("mock server did not start")

    @classmethod
    def stop(cls) -> None:
        if cls.proc is None:
            return
        cls.proc.send_signal(signal.SIGTERM)
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.proc = None
        time.sleep(0.2)

    @classmethod
    def status(cls) -> dict:
        return json.loads(urllib.request.urlopen(f"{BASE}/api/status", timeout=2).read())

    @classmethod
    def mount(cls) -> dict:
        return json.loads(urllib.request.urlopen(f"{BASE}/api/mount", timeout=2).read())

    @classmethod
    def get(cls, path: str) -> dict:
        with urllib.request.urlopen(f"{BASE}{path}", timeout=5) as response:
            return json.loads(response.read())

    @classmethod
    def post(cls, path: str, payload: dict) -> tuple[int, dict]:
        request = urllib.request.Request(
            f"{BASE}{path}", data=json.dumps(payload).encode(), method="POST",
            headers={"Content-Type": "application/json", "Origin": BASE})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")


def in_mock_zone(iso: str, offset_s: int) -> datetime:
    """The mock's fake-Pi zone (+11) applied to a server stamp, as the app must display it."""
    return datetime.fromisoformat(iso.replace("Z", "+00:00")) + timedelta(seconds=offset_s)


def mock_stamp(iso: str, offset_s: int) -> str:
    """'Nov 12 22:14:05' — the alert stamp pi/app/app.js renders."""
    moment = in_mock_zone(iso, offset_s)
    return f"{moment:%b} {moment.day} {moment:%H:%M:%S}"


def mock_day(iso: str, offset_s: int) -> str:
    """'Nov 12 2026' — the date under the strip clock (the year is deliberate: an unset clock says
    September, and that has to be visible)."""
    moment = in_mock_zone(iso, offset_s)
    return f"{moment:%b} {moment.day} {moment.year}"


def mock_clock(iso: str, offset_s: int) -> str:
    """'22:14' — the strip clock."""
    moment = in_mock_zone(iso, offset_s)
    return f"{moment:%H:%M}"


def alert_messages(page: Page) -> list[str]:
    """The Monitor screen's alert rows, top to bottom."""
    return [row.locator(".alert-msg").inner_text() for row in page.locator(".alert-row").all()]


def wait_for_alerts(page: Page, count: int, timeout_s: float = 10.0) -> list[str]:
    """Wait for the SSE-delivered alert to land (the stream may be mid-reconnect: 1.2 s retry)."""
    deadline = time.monotonic() + timeout_s
    messages = alert_messages(page)
    while len(messages) < count and time.monotonic() < deadline:
        page.wait_for_timeout(250)
        messages = alert_messages(page)
    return messages


def _hold_recorder(calls: list[dict]):
    """Record every /api/mount/hold POST with a monotonic timestamp."""
    def record(request) -> None:
        if request.method != "POST" or "/api/mount/hold" not in request.url:
            return
        try:
            body = json.loads(request.post_data or "{}")
        except json.JSONDecodeError:
            body = {}
        calls.append({"t": time.monotonic(), "body": body})
    return record


def _hold_state(calls: list[dict], state: str) -> list[dict]:
    return [call for call in calls if call["body"].get("state") == state]


def wait_for_holding(timeout_s: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            if MockServer.mount()["nudge"]["holding"]:
                return True
        except Exception:
            pass
        time.sleep(0.05)
    return False


def release_mouse(page: Page) -> None:
    try:
        page.mouse.up()
    except Exception:
        pass


def ensure_mount_armed(page: Page) -> None:
    """The Mount screen is open: PHD2 stopped (nudges are refused while guiding) and the nudge armed."""
    MockServer.post("/api/phd2/stop", {})
    page.wait_for_timeout(250)
    if page.locator('button[data-action="nudge-disarm"]').count() > 0:
        return                                   # the screen offers Disarm -> already armed
    page.locator('button[data-action="nudge-arm"]').first.click()
    page.wait_for_timeout(300)
    page.locator("#confirm-accept").click()
    page.wait_for_timeout(600)


def check_mock_hold_protocol() -> None:
    """The mock must speak the real /api/mount/hold protocol (see pi/adp_mount.py).

    Runs against the 800 ms slow-open mock started by main(), so the off really does land while
    the first on is pending."""
    MockServer.post("/api/phd2/stop", {})
    status, body = MockServer.post("/api/mount/hold", {"dir": "east", "state": "on", "press_id": "raw-0"})
    check("Mock hold: on while disarmed is 409 not_armed", status == 409 and body["error"]["code"] == "not_armed", f"{status} {body}")
    status, body = MockServer.post("/api/mount/arm", {"armed": True})
    check("Mock hold: arm", status == 200 and body["armed"] is True, f"{status} {body}")
    status, body = MockServer.post("/api/mount/hold", {"dir": "east", "state": "on"})
    check("Mock hold: on without press_id is 400", status == 400, f"{status} {body}")

    pending: dict = {}

    def slow_on() -> None:
        pending["result"] = MockServer.post("/api/mount/hold", {"dir": "east", "state": "on", "press_id": "raw-1"})

    thread = threading.Thread(target=slow_on)
    thread.start()
    time.sleep(0.1)
    status, body = MockServer.post("/api/mount/hold", {"dir": "east", "state": "off", "press_id": "raw-1"})
    check("Mock hold: off cancels the pending press", status == 200 and body["active"] is False, f"{status} {body}")
    thread.join(timeout=6)
    status, body = pending["result"]
    mount = MockServer.mount()
    check("Mock hold: the cancelled press never moved the mount",
          status == 200 and body["active"] is False and mount["motion"] == {"west": "Off", "east": "Off"}
          and mount["nudge"]["armed"] is True, f"{status} {body} {mount['motion']}")
    status, body = MockServer.post("/api/mount/hold", {"dir": "east", "state": "on", "press_id": "raw-1"})
    check("Mock hold: an id that ended is 409 press_ended", status == 409 and body["error"]["code"] == "press_ended", f"{status} {body}")

    status, body = MockServer.post("/api/mount/hold", {"dir": "west", "state": "on", "press_id": "raw-2"})
    check("Mock hold: a new press starts (cap 9 s, heartbeat 1 s)",
          status == 200 and body["active"] is True and body["cap_s"] == 9.0 and body["heartbeat_s"] == 1.0, f"{status} {body}")
    time.sleep(1.9)
    mount = MockServer.mount()
    check("Mock hold: 1.6 s without a heartbeat ends the press",
          mount["motion"]["west"] == "Off" and mount["nudge"]["holding"] is None, f"{mount['motion']} {mount['nudge']}")
    status, body = MockServer.post("/api/mount/hold", {"dir": "west", "state": "on", "press_id": "raw-3"})
    check("Mock hold: a press runs again", status == 200 and body["active"] is True, f"{status} {body}")
    status, body = MockServer.post("/api/stop", {})
    mount = MockServer.mount()
    check("Mock hold: STOP stops the press and clears the arm",
          status == 200 and body["motion"] == {"west": "Off", "east": "Off"}
          and mount["nudge"]["holding"] is None and mount["nudge"]["armed"] is False, f"{status} {body} {mount['nudge']}")
    status, body = MockServer.post("/api/mount/hold", {"dir": "west", "state": "off", "press_id": "raw-3"})
    check("Mock hold: off is accepted while disarmed", status == 200 and body["active"] is False, f"{status} {body}")


def check_mock_mark_protocol() -> None:
    """The mock must de-duplicate watch marks (a repeated mark_id, or a same-kind mark within 2 s)."""
    status, body = MockServer.post("/api/jobs", {"kind": "watch", "params": {"label": "north-2"}})
    job_id = body.get("job_id") or body.get("id")
    if not job_id:
        check("Mock mark: watch job created", False, f"{status} {body}")
        return
    _, first = MockServer.post(f"/api/jobs/{job_id}/input", {"action": "mark_slew", "mark_id": "markid0001"})
    _, repeat = MockServer.post(f"/api/jobs/{job_id}/input", {"action": "mark_slew", "mark_id": "markid0001"})
    _, samekind = MockServer.post(f"/api/jobs/{job_id}/input", {"action": "mark_slew", "mark_id": "markid0002"})
    _, other = MockServer.post(f"/api/jobs/{job_id}/input", {"action": "mark_move", "mark_id": "markid0003"})
    check("Mock mark: repeated id and same-kind within 2 s are duplicate, a new kind is not",
          first.get("duplicate") is False and repeat.get("duplicate") is True
          and samekind.get("duplicate") is True and other.get("duplicate") is False,
          f"first={first} repeat={repeat} samekind={samekind} other={other}")


def goto(page: Page, screen: str = "", scenario: str = "auto") -> None:
    qs = []
    if screen:
        qs.append(f"screen={screen}")
    if scenario != "auto":
        qs.append(f"scenario={scenario}")
    url = f"{BASE}/" + (("?" + "&".join(qs)) if qs else "")
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_timeout(500)


def where_btn(page: Page):
    return page.locator(".where-button").first


def shot(page: Page, name: str) -> str:
    path = SHOTS / f"{name}.png"
    page.screenshot(path=str(path), full_page=True)
    return str(path)


def bbox(locator) -> dict | None:
    try:
        return locator.bounding_box()
    except Exception:
        return None


def intersects(a: dict | None, b: dict | None, pad: int = 0) -> bool:
    if not a or not b:
        return False
    return not (
        a["x"] + a["width"] + pad <= b["x"]
        or b["x"] + b["width"] + pad <= a["x"]
        or a["y"] + a["height"] + pad <= b["y"]
        or b["y"] + b["height"] + pad <= a["y"]
    )


def stop_visible(page: Page) -> bool:
    return page.locator("#stop-button").is_visible()


def check_bbox(page: Page, screen: str) -> None:
    wb = bbox(where_btn(page))
    sb = bbox(page.locator("#stop-button")) if stop_visible(page) else None
    if sb is None:
        check(f"bbox {screen}: STOP not shown, no intersection possible", True)
        return
    if intersects(wb, sb, pad=8):
        path = shot(page, f"bbox-hit-{screen.replace(' ', '-').replace('/', '-')}")
        check(f"bbox {screen}: Where am I? must not intersect STOP", False, f"screenshot {path}")
    else:
        check(f"bbox {screen}: Where am I? clear of STOP", True)


def run_first_paint_check(page: Page) -> None:
    """Item 3: the document is dark before app.js/app.css ever run (no white flash on launch)."""
    page.route("**/app.js", lambda route: route.abort())
    page.route("**/app.css", lambda route: route.abort())
    try:
        page.goto(BASE + "/?screen=focus&scenario=focus", wait_until="domcontentloaded")
        page.wait_for_timeout(300)
        seen = page.evaluate(
            "() => [...document.querySelectorAll('meta[name=theme-color]')].map(m => m.content)")
        colours = page.evaluate(
            "() => [getComputedStyle(document.documentElement).backgroundColor,"
            " getComputedStyle(document.body).backgroundColor]")
        check("First paint: html and body are black before app.js/app.css",
              colours == ["rgb(0, 0, 0)", "rgb(0, 0, 0)"], str(colours))
        black = {"#000", "#000000"}
        check("First paint: theme-color meta is black", any(c.lower() in black for c in seen), str(seen))
        manifest = MockServer.get("/manifest.webmanifest")
        check("First paint: manifest background/theme are black",
              manifest.get("background_color", "").lower() in black
              and manifest.get("theme_color", "").lower() in black, str(manifest))
    except Exception as exc:
        check("First paint: html and body are black before app.js/app.css", False, str(exc)[:180])
    finally:
        page.unroute("**/app.js")
        page.unroute("**/app.css")


def run_live_view_layout_checks(page: Page) -> None:
    """Item 5: the Focus live-view box keeps its 250 px height and clips the frame; the stream note
    follows the current frame's capture (owner's iPhone 13 screenshots, 2026-11-18)."""
    goto(page, "focus", "focus")
    try:
        expect(page.locator(".live-view")).to_have_count(1, timeout=6000)
        expect(page.locator("#frame-image")).to_have_count(1, timeout=8000)
        check("Live view: the box and its frame exist on Focus", True)
    except Exception as exc:
        check("Live view: the box and its frame exist on Focus", False,
              f"{str(exc)[:120]} — {shot(page, 'live-view-missing')}")
        return
    page.wait_for_timeout(300)

    # The stale-note fault: the colour overview's note must not survive a switch to Star 1:1.
    try:
        page.locator('button[data-action="focus-view"][data-view="overview"]').click()
        page.wait_for_timeout(700)
        page.locator('button[data-action="toggle-live-color"]').click()
        page.wait_for_timeout(700)
        note = page.locator("#stream-note")
        text = note.inner_text() if note.count() else ""
        check("Live view: the colour overview shows the single-exposure note",
              "the colour overview uses single exposures" in text, text[:160])
        page.locator('button[data-action="focus-view"][data-view="star"]').click()
        page.wait_for_timeout(900)
        check("Live view: switching to Star 1:1 streaming clears the note",
              page.locator("#stream-note").count() == 0,
              page.locator("#stream-note").inner_text()[:160] if page.locator("#stream-note").count() else "")
    except Exception as exc:
        check("Live view: the colour overview shows the single-exposure note", False, str(exc)[:180])
    page.evaluate("() => { document.querySelector('#screen').scrollTop = 0; }")
    page.wait_for_timeout(200)

    def geometry() -> dict:
        return page.evaluate("""() => {
          const rect = el => { const r = el.getBoundingClientRect();
            return {x: r.x, y: r.y, top: r.top, right: r.right, bottom: r.bottom,
                    width: r.width, height: r.height}; };
          const box = rect(document.querySelector('.live-view'));
          const img = rect(document.querySelector('#frame-image'));
          return {box, img,
                  clip: {x: Math.max(box.x, img.x), right: Math.min(box.right, img.right),
                         top: Math.max(box.top, img.top), bottom: Math.min(box.bottom, img.bottom)},
                  stretch: rect(document.querySelector('.stretch-control')),
                  metrics: rect(document.querySelector('.focus-metrics')),
                  scrollTop: document.querySelector('#screen').scrollTop};
        }""")

    def inside(inner: dict, outer: dict) -> bool:
        return (inner["x"] >= outer["x"] - 1 and inner["right"] <= outer["right"] + 1
                and inner["top"] >= outer["top"] - 1 and inner["bottom"] <= outer["bottom"] + 1)

    def check_box(g: dict, label: str) -> None:
        check(f"Live view ({label}): box height is 250 px",
              abs(g["box"]["height"] - 250) <= 2, f"height={g['box']['height']:.1f}")
        check(f"Live view ({label}): Auto stretch sits inside the box",
              inside(g["stretch"], g["box"]), f"stretch={g['stretch']} box={g['box']}")
        check(f"Live view ({label}): the frame covers the clipped box",
              # the 1 px border insets the image by a pixel on each side
              g["clip"]["right"] - g["clip"]["x"] >= g["box"]["width"] - 3
              and g["clip"]["bottom"] - g["clip"]["top"] >= g["box"]["height"] - 3,
              f"clip={g['clip']} box={g['box']}")
        check(f"Live view ({label}): metrics sit below the box",
              g["metrics"]["top"] >= g["box"]["bottom"] - 1,
              f"metrics.top={g['metrics']['top']:.1f} box.bottom={g['box']['bottom']:.1f}")

    check_box(geometry(), "zoom 1")
    page.locator('button[data-action="focus-zoom"][data-zoom="2"]').click()
    page.wait_for_timeout(400)
    zoomed = geometry()
    check_box(zoomed, "zoom 2")
    check("Live view (zoom 2): the frame is scaled 2x about the box centre",
          abs(zoomed["img"]["width"] / zoomed["box"]["width"] - 2) < 0.05
          and abs((zoomed["img"]["x"] + zoomed["img"]["right"]) / 2
                  - (zoomed["box"]["x"] + zoomed["box"]["right"]) / 2) <= 1,
          f"img={zoomed['img']} box={zoomed['box']}")
    before = geometry()
    page.evaluate("() => { document.querySelector('#screen').scrollTop += 200; }")
    page.wait_for_timeout(300)
    after = geometry()
    scrolled = after["scrollTop"] - before["scrollTop"]
    check("Live view (scrolled): the box and its frame move together with the screen",
          150 <= scrolled <= 260
          and abs((before["box"]["top"] - after["box"]["top"]) - scrolled) <= 2
          and abs((before["img"]["top"] - after["img"]["top"]) - scrolled) <= 2
          and abs(after["box"]["height"] - 250) <= 2,
          f"scrolled={scrolled:.0f} box={before['box']['top']:.0f}->{after['box']['top']:.0f} "
          f"img={before['img']['top']:.0f}->{after['img']['top']:.0f} h={after['box']['height']:.1f}")


def run_live_hfr_best_checks(page: Page) -> None:
    """Item 7 (7adcc3b): the finder reports no star on a starless frame, so the HFR card must say
    "no star yet" once frames arrive; "no frame yet" is only for before the session's first frame."""
    try:
        goto(page, "focus", "default")             # live view off: no frame has arrived yet
        page.wait_for_timeout(900)
        before = screen_text(page)
        goto(page, "focus", "focus")               # frames arrive, but the finder found no star
        page.wait_for_timeout(1500)
        rig(best_hfr_px=None)
        page.wait_for_timeout(900)
        text = screen_text(page)
        check("HFR card: 'no star yet' once frames arrive without a star",
              "no frame yet" in before and "no star yet" in text and "no frame yet" not in text,
              f"before={before[:90]!r} text={text[:130]!r}")
        rig(best_hfr_px=2.3)
        try:
            expect(page.locator("#screen")).to_contain_text("best 2.30 px", timeout=5000)
            best_seen = True
        except Exception:
            best_seen = False
        check("HFR card: the best-so-far HFR comes back with a star",
              best_seen, screen_text(page)[:130])
    except Exception as exc:
        check("HFR card: 'no star yet' once frames arrive without a star", False, str(exc)[:180])


def run_suite(page: Page) -> None:
    # ------------------------------------------------------------------ Slew
    goto(page, "align-slew", "slew")
    page.wait_for_timeout(1200)
    try:
        expect(where_btn(page)).to_be_visible(timeout=6000)
        check("Slew: Where am I? present", True)
    except Exception as exc:
        check("Slew: Where am I? present", False, str(exc)[:180])
        return
    try:
        expect(where_btn(page)).to_be_disabled(timeout=3000)
        check("Slew: disabled while motion held", True)
    except Exception as exc:
        check("Slew: disabled while motion held", False, str(exc)[:180])
    try:
        expect(page.locator("#where-motion-reason")).to_contain_text(
            "Available after the slew: the field is moving", timeout=3000)
        check("Slew: motion reason shown", True)
    except Exception as exc:
        check("Slew: motion reason shown", False, str(exc)[:180])
    try:
        expect(where_btn(page)).to_be_enabled(timeout=18000)
        check("Slew: enabled after motion released", True)
    except Exception as exc:
        check("Slew: enabled after motion released", False, str(exc)[:180])
    check_bbox(page, "Align Slew")
    # The mock refuses nudges while the slew cycle is active, like adp_mount (409 slew_running).
    try:
        status, body = MockServer.post("/api/mount/hold", {"dir": "west", "state": "on", "press_id": "slew-probe"})
        hold_refused = status == 409 and body["error"]["code"] == "slew_running"
        status, body = MockServer.post("/api/mount/arm", {"armed": True})
        arm_refused = status == 409 and body["error"]["code"] == "slew_running"
        check("Mock hold: hold-on and arm are refused while a slew cycle runs",
              hold_refused and arm_refused, f"hold={hold_refused} arm={arm_refused}")
    except Exception as exc:
        check("Mock hold: hold-on and arm are refused while a slew cycle runs", False, str(exc)[:180])

    # ----------------------------------------------------------------- Watch
    goto(page, "align-watch", "watch")
    page.wait_for_timeout(1200)
    try:
        expect(where_btn(page)).to_be_visible(timeout=6000)
        check("Watch: Where am I? present", True)
    except Exception as exc:
        check("Watch: Where am I? present", False, str(exc)[:180])
        return
    try:
        expect(where_btn(page)).to_contain_text("uses burst 6", timeout=3000)
        check("Watch: caption uses burst 6", True)
    except Exception as exc:
        check("Watch: caption uses burst 6", False, str(exc)[:180])
    capture_calls: list[str] = []
    page.on("request", lambda req: capture_calls.append(req.url)
            if "/api/jobs" in req.url and req.method == "POST" else None)
    try:
        expect(where_btn(page)).to_be_enabled(timeout=3000)
        where_btn(page).click()
        page.wait_for_timeout(2600)
        page.wait_for_selector("#screen", timeout=3000)
        if capture_calls:
            check("Watch: reuse does not issue capture job", False, f"requests {capture_calls}")
        else:
            check("Watch: reuse does not issue capture job", True)
    except Exception as exc:
        check("Watch: reuse does not issue capture job", False, str(exc)[:180])
    page.remove_listener("request", lambda *a: None) if False else None
    check_bbox(page, "Align Watch")

    # ------------------------------------------------------------- Timelapse
    goto(page, "align-timelapse", "timelapse")
    page.wait_for_timeout(1400)
    try:
        expect(page.locator("#hint-ra")).to_have_value(re.compile(r"18\.86"), timeout=6000)
        expect(page.locator("#hint-dec")).to_have_value(re.compile(r"33\.1"), timeout=3000)
        check("Timelapse: RA/Dec hint fields filled", True)
    except Exception as exc:
        check("Timelapse: RA/Dec hint fields filled", False, str(exc)[:180])
    try:
        expect(page.locator("#hint-caption")).to_contain_text("filled from Where am I", timeout=3000)
        check("Timelapse: hint caption shown", True)
    except Exception as exc:
        check("Timelapse: hint caption shown", False, str(exc)[:180])
    try:
        page.locator("#hint-ra").fill("19.000")
        page.wait_for_timeout(300)
        expect(page.locator("#hint-caption")).to_have_count(0, timeout=2000)
        check("Timelapse: manual typing hides caption", True)
    except Exception as exc:
        check("Timelapse: manual typing hides caption", False, str(exc)[:180])
    check_bbox(page, "Align Timelapse")

    # ----------------------------------------------------------------- Focus
    goto(page, "focus", "focus")
    page.wait_for_timeout(1200)
    try:
        expect(where_btn(page)).to_be_visible(timeout=6000)
        expect(where_btn(page)).to_be_enabled(timeout=3000)
        check("Focus: Where am I? present and enabled", True)
    except Exception as exc:
        check("Focus: Where am I? present and enabled", False, str(exc)[:180])
    try:
        expect(page.locator(".pill.fill.mono")).to_contain_text("LIVE", timeout=3000)
        check("Focus: live view running", True)
    except Exception as exc:
        check("Focus: live view running", False, str(exc)[:180])
    try:
        where_btn(page).click()
        # The fake solve finishes after 1.2 s, so check the note while it is still in flight.
        expect(page.locator(".inline-note", has_text="live view paused")).to_be_visible(timeout=1500)
        check("Focus: live view pauses during solve", True)
    except Exception as exc:
        check("Focus: live view pauses during solve", False, str(exc)[:180])
    try:
        page.wait_for_timeout(3500)
        expect(page.locator("#screen")).to_contain_text("Where am I solved", timeout=6000)
        check("Focus: resumes after successful solve", True)
    except Exception as exc:
        check("Focus: resumes after successful solve", False, str(exc)[:180])
    # The stream readouts (design 2026-11-15): the achieved rate, the 8-bit tag, the fallback note.
    try:
        expect(page.locator("#live-rate-text")).to_contain_text("fps", timeout=6000)
        expect(page.locator("#live-rate-text")).to_contain_text("one frame every", timeout=3000)
        expect(page.locator(".pill.fill.mono")).to_contain_text("LIVE", timeout=3000)
        check("Focus: achieved rate from interval_ms", True)
    except Exception as exc:
        check("Focus: achieved rate from interval_ms", False, str(exc)[:180])
    try:
        expect(page.locator("#live-depth")).to_be_hidden(timeout=2000)
        rig(depth_bits=8)
        expect(page.locator("#live-depth")).to_be_visible(timeout=6000)
        expect(page.locator("#live-depth")).to_have_text("8-bit")
        check("Focus: 8-bit tag when the stream runs at 8 bits", True)
    except Exception as exc:
        check("Focus: 8-bit tag when the stream runs at 8 bits", False, str(exc)[:180])
    try:
        rig(saturated=True, depth_bits=8)          # N2: an 8-bit frame at its ceiling reads so
        expect(page.locator("#saturation-note")).to_contain_text("8-bit clip · peak 41,200 ADU",
                                                                 timeout=6000)
        rig(saturated=False)
        expect(page.locator("#saturation-note")).to_be_hidden(timeout=6000)
        check("Focus: 8-bit clip label on a saturated 8-bit frame", True)
    except Exception as exc:
        check("Focus: 8-bit clip label on a saturated 8-bit frame", False, str(exc)[:180])
    try:
        rig(capture="exposure", stream_note="five malformed stream frames in a row", depth_bits=16)
        expect(page.locator("#stream-note")).to_contain_text("five malformed stream frames", timeout=6000)
        expect(page.locator("#stream-note")).to_have_count(1)
        check("Focus: stream fallback note shown once", True)
    except Exception as exc:
        check("Focus: stream fallback note shown once", False, str(exc)[:180])
    check_bbox(page, "Focus")

    # forced failure
    goto(page, "focus", "focusfail")
    page.wait_for_timeout(1200)
    try:
        where_btn(page).click()
        page.wait_for_timeout(3500)
        expect(page.locator("#screen")).to_contain_text("Where am I failed", timeout=6000)
        st = MockServer.status()
        lv = st.get("liveview", {})
        if lv.get("running") is True and lv.get("paused") is False:
            check("Focus failure: fake liveview running:true paused:false", True)
        else:
            check("Focus failure: fake liveview running:true paused:false", False, f"state {lv}")
    except Exception as exc:
        check("Focus failure: resumes after forced solve failure", False, str(exc)[:180])
    check_bbox(page, "Focus failure")

    # a session that fell back to single exposures says so, once, after a reload too
    goto(page, "focus", "focusfallback")
    page.wait_for_timeout(1500)
    try:
        expect(page.locator("#stream-note")).to_contain_text("single exposures:", timeout=6000)
        expect(page.locator("#stream-note")).to_contain_text("five malformed stream frames in a row")
        check("Focus fallback: note visible after a reload", True)
    except Exception as exc:
        check("Focus fallback: note visible after a reload", False, str(exc)[:180])
    check_bbox(page, "Focus fallback")

    # ----------------------------------------------------------------- Mount
    goto(page, "mount", "mount")
    page.wait_for_timeout(1200)
    try:
        expect(where_btn(page)).to_be_visible(timeout=6000)
        expect(where_btn(page)).to_be_enabled(timeout=3000)
        check("Mount: Where am I? present and enabled", True)
    except Exception as exc:
        check("Mount: Where am I? present and enabled", False, str(exc)[:180])
    check_bbox(page, "Mount")

    # ----------------------------------------------------------- AlignResult
    goto(page, "align-result", "result")
    page.wait_for_timeout(900)
    try:
        expect(page.locator(".where-button")).to_have_count(0, timeout=3000)
        check("AlignResult: Where am I? absent", True)
    except Exception as exc:
        check("AlignResult: Where am I? absent", False, str(exc)[:180])
    check_bbox(page, "AlignResult")

    # ------------------------------------------------------------------ Tabs
    goto(page, "tonight", "auto")
    page.wait_for_timeout(900)
    try:
        expect(page.locator(".tab")).to_have_count(5, timeout=3000)
        check("Tabs: five top-level tabs", True)
    except Exception as exc:
        check("Tabs: five top-level tabs", False, str(exc)[:180])
    for tab in ["tonight", "align-slew", "focus", "image-running", "monitor"]:
        try:
            page.locator(f'.tab[data-tab="{tab}"]').click()
            page.wait_for_timeout(500)
            expect(page.locator("#screen")).to_be_visible(timeout=2000)
            check(f"Tab {tab}: navigates", True)
        except Exception as exc:
            check(f"Tab {tab}: navigates", False, str(exc)[:180])
    try:
        page.locator('.tab[data-tab="monitor"]').click()
        page.wait_for_timeout(500)
        hub = page.locator(".more-nav")
        expect(hub).to_be_visible(timeout=3000)
        expect(hub.locator("button")).to_have_count(5, timeout=2000)
        check("More hub: five links", True)
    except Exception as exc:
        check("More hub: five links", False, str(exc)[:180])
    for link in ["mount", "guide", "jobs", "end", "help"]:
        try:
            page.locator('.tab[data-tab="monitor"]').click()
            page.wait_for_timeout(400)
            page.locator(f'.more-nav button[data-screen="{link}"]').click()
            page.wait_for_timeout(450)
            expect(page.locator("#screen")).to_be_visible(timeout=2000)
            check(f"More hub -> {link}: navigates", True)
        except Exception as exc:
            check(f"More hub -> {link}: navigates", False, str(exc)[:180])

    # ------------------------------------------------------------- Clock pill
    status = MockServer.status()
    zone = int(status["clock"]["tz"]["offset_s"])
    try:
        goto(page, "tonight", "auto")
        page.wait_for_timeout(900)
        expect(page.locator("#clock-time")).to_have_text(re.compile(r"\d\d:\d\d"), timeout=4000)
        check("Clock pill: shows the Pi's time", True, page.locator("#clock-time").inner_text())
        day = page.locator("#clock-day").inner_text()
        check("Clock pill: date (with year) under the time", day == mock_day(status["at"], zone),
              f"{day!r} != {mock_day(status['at'], zone)!r}")
        check("Clock pill: not flagged while the clock is set",
              "warn" not in (page.locator("#clock-chip").get_attribute("class") or ""))
        chips = [bbox(page.locator(f"#{name}")) for name in
                 ("clock-chip", "cpu-chip", "storage-chip", "travel-chip")]
        check("Clock pill: the four chips stay on one row, inside 390 px",
              all(c and c["y"] == chips[0]["y"] and round(c["x"] + c["width"]) <= 390 for c in chips),
              str([{k: round(v) for k, v in (c or {}).items()} for c in chips]))
        fit = page.evaluate("() => {const e = document.querySelector('#clock-chip .chip-clock');"
                            " return {fits: Math.round(e.clientWidth), needs: Math.round(e.scrollWidth)};}")
        check("Clock pill: date and time are not clipped", fit["needs"] <= fit["fits"] + 1, str(fit))
    except Exception as exc:
        check("Clock pill: shows the Pi's time", False, str(exc)[:180])

    # The strip clock ticks on its own between the 5 s status updates: freeze the fake Pi clock 10 s
    # before a minute rolls over and let the phone's own ticker cross it (no new status for that).
    try:
        front = datetime.now(timezone.utc).replace(second=50, microsecond=0)
        frozen_iso = front.strftime("%Y-%m-%dT%H:%M:%SZ")
        next_iso = (front + timedelta(seconds=11)).strftime("%Y-%m-%dT%H:%M:%SZ")
        MockServer.post("/api/_test/clock", {"at": frozen_iso})
        expect(page.locator("#clock-time")).to_have_text(mock_clock(frozen_iso, zone), timeout=6000)
        expect(page.locator("#clock-time")).to_have_text(mock_clock(next_iso, zone), timeout=20000)
        check("Clock pill: ticks locally between status updates", True,
              f"{mock_clock(frozen_iso, zone)} -> {mock_clock(next_iso, zone)}")
        MockServer.post("/api/_test/clock", {"at": None})
        page.wait_for_timeout(600)
    except Exception as exc:
        check("Clock pill: ticks locally between status updates", False, str(exc)[:180])
        try:
            MockServer.post("/api/_test/clock", {"at": None})
        except Exception:
            pass

    try:
        MockServer.post("/api/_test/clock", {"ok": False})    # the fallback button only shows when not set
        page.wait_for_timeout(1200)
        page.locator('button[data-action="clock"]').first.click()
        page.wait_for_timeout(1400)
        expect(page.locator("#toast")).to_contain_text("Clock set", timeout=3000)
        check("Clock gate: set from phone", True)
    except Exception as exc:
        check("Clock gate: set from phone", False, str(exc)[:180])

    # An unsynced Pi clock is flagged in the pill (red, dashed, warning icon) and the controls lock.
    try:
        MockServer.post("/api/_test/clock", {"ok": False})
        page.wait_for_timeout(1200)
        check("Clock pill: flagged when the Pi clock is not set",
              "warn" in (page.locator("#clock-chip").get_attribute("class") or ""),
              page.locator("#clock-chip").get_attribute("class") or "")
        expect(page.locator("#clock-gate-reason")).to_contain_text("locked until the clock is set", timeout=4000)
        check("Clock gate: controls lock when the clock is not set", True)
        MockServer.post("/api/_test/clock", {"ok": True})
        page.wait_for_timeout(1200)
        check("Clock pill: flag clears when the clock is set",
              "warn" not in (page.locator("#clock-chip").get_attribute("class") or ""))
    except Exception as exc:
        check("Clock pill: flagged when the Pi clock is not set", False, str(exc)[:180])
        try:
            MockServer.post("/api/_test/clock", {"ok": True})
        except Exception:
            pass

    # ------------------------------------------------------------- Preflight
    try:
        page.locator('.tab[data-tab="tonight"]').click()
        page.wait_for_timeout(700)
        expect(page.locator("#screen")).to_contain_text("Preflight", timeout=3000)
        page.locator('button[data-action="preflight"]').first.click()
        page.wait_for_timeout(2800)
        expect(page.locator("#screen")).to_contain_text("WARN", timeout=4000)
        check("Preflight: runs and shows WARN", True)
    except Exception as exc:
        check("Preflight: runs and shows WARN", False, str(exc)[:180])

    # ------------------------------------------ Hold: quick tap, cap, mid-press status tick
    hold_calls: list[dict] = []
    page.on("request", _hold_recorder(hold_calls))

    def goto_mount_armed() -> None:
        goto(page, "mount", "mount")
        page.wait_for_timeout(1100)
        ensure_mount_armed(page)

    def hold_press() -> None:
        hold = page.locator('button[data-action="hold"][data-dir="west"]')
        expect(hold).to_be_enabled(timeout=3000)
        hold.scroll_into_view_if_needed()          # the Mount screen is taller than 390x664
        box = hold.bounding_box()
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.mouse.down()

    # main() starts the mock with an 800 ms fake INDI link open, so a quick tap always releases
    # while the first "on" is still pending: no heartbeat may follow and the arm must survive.
    try:
        goto_mount_armed()
        hold_calls.clear()
        hold_press()
        page.wait_for_timeout(60)
        released_at = time.monotonic()
        page.mouse.up()
        page.wait_for_timeout(2600)
        ons, offs = _hold_state(hold_calls, "on"), _hold_state(hold_calls, "off")
        late = [call for call in ons if call["t"] > released_at + 0.25]
        mount = MockServer.mount()
        ok = (not late and len(ons) <= 1 and len(offs) >= 1 and ons
              and offs[0]["body"].get("press_id") == ons[0]["body"].get("press_id")
              and mount["motion"] == {"west": "Off", "east": "Off"}
              and mount["nudge"]["holding"] is None and mount["nudge"]["armed"] is True)
        check("Hold: quick tap sends no heartbeat after release", ok,
              f"on={len(ons)} late={len(late)} off={len(offs)} nudge={mount['nudge']}")
    except Exception as exc:
        release_mouse(page)
        check("Hold: quick tap sends no heartbeat after release", False, str(exc)[:180])

    # The client's own 9 s cap timer must clear the heartbeat interval (and still send its off).
    try:
        MockServer.stop()
        MockServer.start()                       # fast link open from here on
        goto_mount_armed()
        hold_calls.clear()
        hold_press()
        started_at = time.monotonic()
        page.wait_for_timeout(9400)
        ons, offs = _hold_state(hold_calls, "on"), _hold_state(hold_calls, "off")
        page.wait_for_timeout(2200)
        ons_later = _hold_state(hold_calls, "on")
        mount = MockServer.mount()
        page.mouse.up()
        ok = (len(ons) >= 3 and len(offs) >= 1 and len(ons_later) == len(ons)
              and all(call["t"] - started_at < 9.9 for call in ons_later)
              and mount["motion"] == {"west": "Off", "east": "Off"} and mount["nudge"]["holding"] is None)
        check("Hold: the 9 s cap stops the client timers", ok,
              f"on={len(ons)} off={len(offs)} after={len(ons_later)} nudge={mount['nudge']}")
    except Exception as exc:
        release_mouse(page)
        check("Hold: the 9 s cap stops the client timers", False, str(exc)[:180])

    # A status event mid-press must not replace the Mount DOM (that is what used to eat releases).
    try:
        goto_mount_armed()
        hold_calls.clear()
        hold_press()
        holding = wait_for_holding()
        page.evaluate('''() => { document.querySelector('button[data-action="hold"][data-dir="west"]').dataset.probe = "kept"; }''')
        MockServer.post("/api/mount/arm", {"armed": True})       # publishes a status event
        page.wait_for_timeout(700)
        kept = page.evaluate('''() => document.querySelector('button[data-action="hold"][data-dir="west"]')?.dataset.probe || ""''')
        check("Hold: a status tick does not rebuild the mount screen mid-press", bool(holding) and kept == "kept",
              f"holding={holding} probe={kept!r}")
        page.mouse.up()
        page.wait_for_timeout(900)
        offs = _hold_state(hold_calls, "off")
        mount = MockServer.mount()
        check("Hold: release after a forced mid-press status tick still sends off",
              bool(offs) and mount["motion"] == {"west": "Off", "east": "Off"} and mount["nudge"]["holding"] is None,
              f"off={len(offs)} motion={mount['motion']} nudge={mount['nudge']}")
    except Exception as exc:
        release_mouse(page)
        check("Hold: release after a forced mid-press status tick still sends off", False, str(exc)[:180])

    # STOP (second finger, simulated) clears the hold token and its timers and re-sends off.
    try:
        goto_mount_armed()
        hold_calls.clear()
        hold_press()
        holding = wait_for_holding()
        stopped_at = time.monotonic()
        page.evaluate("() => document.querySelector('#stop-button').click()")
        page.wait_for_timeout(1000)
        offs = _hold_state(hold_calls, "off")
        late = [call for call in _hold_state(hold_calls, "on") if call["t"] > stopped_at + 0.5]
        mount = MockServer.mount()
        toast_text = page.locator("#toast").inner_text()
        page.mouse.up()
        ok = (holding and len(offs) >= 1 and not late
              and mount["motion"] == {"west": "Off", "east": "Off"} and mount["nudge"]["armed"] is False
              and "Motion stopped" in toast_text)
        check("Hold: STOP clears the hold state and timers", ok,
              f"off={len(offs)} late_on={len(late)} armed={mount['nudge']['armed']} toast={toast_text!r}")
    except Exception as exc:
        release_mouse(page)
        check("Hold: STOP clears the hold state and timers", False, str(exc)[:180])

    # ------------------------------------------------------------- Step nudge
    try:
        if page.locator('button[data-action="nudge-arm"]').count() > 0:   # STOP disarmed above
            page.locator('button[data-action="nudge-arm"]').first.click()
            page.wait_for_timeout(300)
            page.locator("#confirm-accept").click()
            page.wait_for_timeout(600)
        page.locator('button[data-action="mount-step"][data-dir="west"][data-arcsec="60"]').click()
        page.wait_for_timeout(1300)
        expect(page.locator("#toast")).to_contain_text("Commanded 60", timeout=3000)
        toast = page.locator("#toast").inner_text()
        line = page.locator("#last-step")
        small = "Commanded 60\u2033 west \u00b7 too small to measure"
        check("Step nudge: a 1' step says it is too small to measure",
              small in toast and line.count() == 1 and line.inner_text() == small,
              f"toast={toast!r} line={line.inner_text() if line.count() else 'missing'!r}")
        check("Step nudge: an unmeasured small step offers no Reconnect mount",
              page.locator('button[data-action="reconnect"]').count() == 0)
        page.locator('button[data-action="mount-step"][data-dir="east"][data-arcsec="300"]').click()
        page.wait_for_timeout(1300)
        toast = page.locator("#toast").inner_text()
        check("Step nudge: a 5' step keeps the measured 'moved' figure",
              "Commanded 300\u2033 east \u00b7 moved" in toast, toast)
    except Exception as exc:
        check("Step nudge: commands 1' west", False, str(exc)[:180])

    # ------------------------- STOP-aborted motion (409 stopped) clears without an error box
    try:
        page.route("**/api/mount/step", lambda route: route.fulfill(status=409, json={"error": {"code": "stopped", "message": "motion stopped"}}))
        page.locator('button[data-action="mount-step"][data-dir="west"][data-arcsec="60"]').click()
        page.wait_for_timeout(900)
        page.unroute("**/api/mount/step")
        text = page.locator("#screen").inner_text().lower()
        quiet = "motion stopped" not in text
        check("Step nudge: a STOP-aborted step (409 stopped) shows no error", quiet,
              "" if quiet else text[:90].replace("\n", " "))
    except Exception as exc:
        try:
            page.unroute("**/api/mount/step")
        except Exception:
            pass
        check("Step nudge: a STOP-aborted step (409 stopped) shows no error", False, str(exc)[:180])
    try:
        goto_mount_armed()
        hold_calls.clear()
        page.route("**/api/mount/hold", lambda route: route.fulfill(status=409, json={"error": {"code": "stopped", "message": "motion stopped"}}))
        hold_press()
        page.wait_for_timeout(350)
        page.mouse.up()
        page.wait_for_timeout(1500)
        page.unroute("**/api/mount/hold")
        ons, offs = _hold_state(hold_calls, "on"), _hold_state(hold_calls, "off")
        text = page.locator("#screen").inner_text().lower()
        page.wait_for_timeout(1200)
        later = _hold_state(hold_calls, "on")
        ok = ("motion stopped" not in text and len(ons) >= 1 and len(offs) >= 1 and len(later) == len(ons))
        check("Hold: a STOP-aborted hold (409 stopped) clears without an error", ok,
              f"on={len(ons)} off={len(offs)} later={len(later)}")
    except Exception as exc:
        release_mouse(page)
        try:
            page.unroute("**/api/mount/hold")
        except Exception:
            pass
        check("Hold: a STOP-aborted hold (409 stopped) clears without an error", False, str(exc)[:180])

    # ---------------------------- arm during a slew cycle: the refusal is shown verbatim
    try:
        goto(page, "mount", "slew")
        page.wait_for_timeout(1200)
        arm = page.locator('button[data-action="nudge-arm"]')
        expect(arm.first).to_be_enabled(timeout=3000)
        arm.first.click()
        page.wait_for_timeout(300)
        page.locator("#confirm-accept").click()
        page.wait_for_timeout(900)
        expect(page.locator(".error-box").first).to_contain_text("a slew cycle is running", timeout=3000)
        check("Mount: a slew_running refusal is shown verbatim", True)
    except Exception as exc:
        check("Mount: a slew_running refusal is shown verbatim", False, str(exc)[:180])

    # --------------------------------------------------- Refused slew-loop job
    goto(page, "jobs", "jobs")
    page.wait_for_timeout(1300)
    try:
        expect(page.locator("#screen")).to_contain_text("refused", timeout=4000)
        check("Jobs: refused job shown", True)
    except Exception as exc:
        check("Jobs: refused job shown", False, str(exc)[:180])
    try:
        expect(page.locator("#screen")).to_contain_text("output directory already exists", timeout=3000)
        check("Jobs: refusal uses the tool's wording", True)
    except Exception as exc:
        check("Jobs: refusal uses the tool's wording", False, str(exc)[:180])

    # -------------------------------------------------- Live view start / stop
    goto(page, "focus", "focus")
    page.wait_for_timeout(1300)
    try:
        page.locator('button[data-action="live-stop"]').click()
        page.wait_for_timeout(1300)
        expect(page.locator('button[data-action="live-stop"]')).to_contain_text("Start live view", timeout=3000)
        check("Live view: stops", True)
        page.locator('button[data-action="live-stop"]').click()
        page.wait_for_timeout(1300)
        expect(page.locator('button[data-action="live-stop"]')).to_contain_text("Stop live view", timeout=3000)
        check("Live view: starts", True)
    except Exception as exc:
        check("Live view start/stop", False, str(exc)[:180])

    # ------------------------------------------- Where am I then Sync Ekos
    goto(page, "whereami", "whereami")
    page.wait_for_timeout(1500)
    try:
        page.locator('button[data-action="sync-ekos"]').click()
        page.wait_for_timeout(500)
        page.locator("#confirm-accept").click()
        page.wait_for_timeout(900)
        expect(page.locator("#toast")).to_contain_text("Ekos sync", timeout=3000)
        check("Where am I -> Sync Ekos", True)
    except Exception as exc:
        check("Where am I -> Sync Ekos", False, str(exc)[:180])

    # --------------------------------------- End of night refused, SSD in use
    goto(page, "end", "end")
    page.wait_for_timeout(1300)
    try:
        expect(page.locator('button[data-action="shutdown"]')).to_be_disabled(timeout=3000)
        expect(page.locator("#screen")).to_contain_text("still using the SSD", timeout=3000)
        check("End of night: refused while SSD in use", True)
    except Exception as exc:
        check("End of night: refused while SSD in use", False, str(exc)[:180])

    # -------------------------------------------------- SSE after server restart
    try:
        goto(page, "tonight", "auto")
        page.wait_for_timeout(800)
        MockServer.stop()
        MockServer.start()
        page.wait_for_timeout(3000)
        urllib.request.urlopen(f"{BASE}/api/status", timeout=2).read()
        page.wait_for_timeout(2000)
        expect(page.locator("#network-banner")).to_be_hidden(timeout=4000)
        # The SSE loop must have reconnected and the status strip must be live (a time, not "--:--").
        expect(page.locator("#clock-time")).to_have_text(re.compile(r"\d\d:\d\d"), timeout=4000)
        check("SSE: reconnects after server restart", True)
    except Exception as exc:
        check("SSE: reconnects after server restart", False, str(exc)[:180])

    # ------------------------------------------------------------ Help offline
    try:
        goto(page, "help", "auto")
        page.wait_for_timeout(1300)
        expect(page.locator(".help-content")).to_contain_text("ADP", timeout=4000)
        # Cut all API traffic and confirm the already-rendered guide stays.
        page.route("**/api/**", lambda route: route.abort())
        page.wait_for_timeout(800)
        expect(page.locator(".help-content")).to_contain_text("ADP", timeout=3000)
        check("Help: offline text renders", True)
        page.unroute("**/api/**")
    except Exception as exc:
        check("Help: offline text renders", False, str(exc)[:180])
        try:
            page.unroute("**/api/**")
        except Exception:
            pass

    # ------------------------------- the core's CSP must not break the app (no inline/eval)
    csp = "default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"
    violations: list[str] = []

    def with_csp(route) -> None:
        response = route.fetch()
        route.fulfill(response=response, headers={**response.headers, "content-security-policy": csp})

    def wants_csp(url: str) -> bool:
        return url.split("?", 1)[0].split("#", 1)[0] in {f"{BASE}/", f"{BASE}/app.js", f"{BASE}/app.css"}

    def note_console(message) -> None:
        text = str(getattr(message, "text", message))
        if "Content Security Policy" in text:
            violations.append(text)

    try:
        page.on("console", note_console)
        page.route(wants_csp, with_csp)
        goto(page, "tonight", "auto")
        page.wait_for_timeout(1600)
        page.locator('.tab[data-tab="monitor"]').click()
        page.wait_for_timeout(500)
        page.locator('.more-nav button[data-screen="mount"]').click()
        page.wait_for_timeout(1000)
        app_clean = page.locator("#screen").is_visible() and page.locator(".hold-btn").count() == 2 and not violations
        # Positive control: the injected header really is enforced (a blocked image is refused).
        page.evaluate('''() => { const img = document.createElement("img"); img.src = "https://example.invalid/csp-probe.png"; document.body.appendChild(img); }''')
        page.wait_for_timeout(900)
        enforced = any("Content Security Policy" in text for text in violations)
        check("CSP: the server policy is enforced and the app renders without violations",
              app_clean and enforced, f"app_clean={app_clean} enforced={enforced} violations={violations[:1]}")
    except Exception as exc:
        check("CSP: the server policy is enforced and the app renders without violations", False, str(exc)[:180])
    finally:
        page.unroute(wants_csp, with_csp)
        page.remove_listener("console", note_console)

    # -------------------------------------------------- Portrait / touch targets
    try:
        page.set_viewport_size({"width": 390, "height": 844})
        goto(page, "tonight", "auto")
        page.wait_for_timeout(900)
        doc = page.evaluate("() => ({w: document.documentElement.scrollWidth, vw: innerWidth})")
        if doc["w"] <= doc["vw"] + 1:
            check("Portrait 390x844: no horizontal scroll", True)
        else:
            path = shot(page, "horizontal-scroll")
            check("Portrait 390x844: no horizontal scroll", False, f"{doc['w']} > {doc['vw']} — {path}")
    except Exception as exc:
        check("Portrait 390x844: no horizontal scroll", False, str(exc)[:180])
    try:
        small: list[str] = []
        for sel in [".tab", "button"]:
            for el in page.locator(sel).all():
                try:
                    box = el.bounding_box()
                    if not box:
                        continue
                    if box["width"] < 44 or box["height"] < 44:
                        txt = (el.inner_text() or el.get_attribute("aria-label") or "").strip()[:28]
                        small.append(f"{txt!r} {box['width']:.0f}x{box['height']:.0f}")
                except Exception:
                    pass
        if not small:
            check("Touch targets >= 44 px", True)
        else:
            path = shot(page, "small-touch-targets")
            check("Touch targets >= 44 px", False, "; ".join(dict.fromkeys(small))[:280] + f" — {path}")
    except Exception as exc:
        check("Touch targets >= 44 px", False, str(exc)[:180])
    run_design_checks(page)


def screen_text(page: Page) -> str:
    return page.locator("#screen").inner_text()


def run_design_checks(page: Page) -> None:
    """Design brief 2026-11-08 items 1, 3-11."""
    page.set_viewport_size({"width": 390, "height": 844})
    # Item 1: every no-data case shows "—" plus a reason, never an example value.
    nodata = [
        ("align-slew", ["— no slew cycle running", "— travel not reset", "— no reading yet"]),
        ("align-watch", ["— no reading yet"]),
        ("align-result", ["— no alignment result yet"]),
        ("align-timelapse", ["— no capture folders yet"]),
        ("mount", ["— not connected", "Mount not connected"]),
        ("monitor", ["— no reading", "— throttle state unknown", "— not mounted"]),
        ("image-running", ["— Ekos not running"]),
        ("image-setup", ["Camera free", "— SSD not mounted", "travel not reset: 71 min from START"]),
        ("whereami", ["— no target set"]),
        ("end", ["stopped", "PHD2 not running"]),
    ]
    for screen, needles in nodata:
        try:
            goto(page, screen, "nodata")
            page.wait_for_timeout(900)
            text = screen_text(page)
            missing = [n for n in needles if n not in text]
            fakes = [v for v in ("north-1", "1.42", "0.82", "78.4", "0x80000", "M57", "20h 53m", "0.84") if v in text]
            check(f"No data {screen}: '—' + reason, no example values", not missing and not fakes, f"missing={missing} fakes={fakes}")
        except Exception as exc:
            check(f"No data {screen}: '—' + reason, no example values", False, str(exc)[:180])

    # Item 7: Start PHD2 replaces the guide buttons while PHD2 is not running.
    try:
        goto(page, "guide", "nophd2")
        page.wait_for_timeout(900)
        start = page.locator('button[data-action="phd2-start"]')
        ok_off = start.count() == 1 and page.locator('button[data-action="phd2-guide"]').count() == 0
        start.click()
        expect(page.locator('button[data-action="phd2-guide"]')).to_have_count(1, timeout=4000)
        check("Guide: Start PHD2 while not running, guide buttons after start", ok_off and page.locator('button[data-action="phd2-start"]').count() == 0)
    except Exception as exc:
        check("Guide: Start PHD2 while not running, guide buttons after start", False, str(exc)[:180])

    # Item 5: preflight not run this session (the checklist's Next badge on its row).
    try:
        goto(page, "tonight", "nopreflight")
        page.wait_for_timeout(900)
        text = screen_text(page)
        row = page.locator('[data-night-step="preflight"]')
        todo = row.locator('.night-state.state-todo').count() == 1 and "Next" in row.locator(".night-state").inner_text()
        check("Tonight: preflight not run shows a Next badge and 'Not run yet · Run preflight'",
              todo and "Not run yet" in text and page.locator('button[data-action="preflight"]', has_text="Run preflight").count() == 1, f"todo={todo}")
    except Exception as exc:
        check("Tonight: preflight not run shows a Next badge", False, str(exc)[:180])

    # Item 4: STOP hidden when nothing can move; shown through every running slew phase.
    try:
        goto(page, "tonight", "default")
        page.wait_for_timeout(900)
        check("STOP hidden when idle", not stop_visible(page))
        goto(page, "align-slew", "slew")
        page.wait_for_timeout(900)
        seen = {}
        for phase in ["frames A", "slewing", "settling", "frames B", "solving"]:
            MockServer.post("/api/_test/slew_phase", {"phase": phase})
            page.wait_for_timeout(700)
            seen[phase] = stop_visible(page)
        MockServer.post("/api/_test/slew_phase", {"phase": "cycle", "state": "waiting_input"})
        page.wait_for_timeout(900)
        check("STOP shown through all slew phases", all(seen.values()), str(seen))
        check("STOP hidden while the slew waits for the next cycle", not stop_visible(page))
    except Exception as exc:
        check("STOP slew phases", False, str(exc)[:180])

    # Item 3: STOP above an open confirm; tapping it closes the dialog as cancelled.
    try:
        goto(page, "image-saved", "slew")
        page.wait_for_timeout(1200)
        MockServer.post("/api/_test/slew_phase", {"phase": "slewing"})
        page.wait_for_timeout(700)
        page.locator('button[data-action="sequence-start"]').click()
        expect(page.locator("#confirm-dialog")).to_be_visible(timeout=3000)
        box = bbox(page.locator("#stop-button"))
        top = page.evaluate("([x, y]) => document.elementFromPoint(x, y)?.closest('#stop-button') != null",
                            [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2]) if box else False
        page.locator("#stop-button").click()
        page.wait_for_timeout(600)
        closed = not page.locator("#confirm-dialog").is_visible()
        capture = MockServer.get("/api/status")["ekos"]["capture"]
        check("STOP is topmost over an open confirm and closes it as cancelled", top and closed and capture.get("frame") == 23,
              f"top={top} closed={closed} capture_frame={capture.get('frame')}")
    except Exception as exc:
        check("STOP over confirm", False, str(exc)[:180])

    # Item 6: a hold ends on pointercancel, window blur and page hidden.
    triggers = {
        "pointercancel": "window.dispatchEvent(new Event('pointercancel'))",
        "blur": "window.dispatchEvent(new Event('blur'))",
        "page hidden": "Object.defineProperty(document, 'hidden', {value: true, configurable: true});"
                       "Object.defineProperty(document, 'visibilityState', {value: 'hidden', configurable: true});"
                       "document.dispatchEvent(new Event('visibilitychange'))",
    }
    for name, script in triggers.items():
        calls: list[dict] = []
        try:
            goto(page, "mount", "mount")
            page.wait_for_timeout(1100)
            ensure_mount_armed(page)
            page.on("request", _hold_recorder(calls))
            btn = page.locator('button[data-action="hold"][data-dir="west"]')
            btn.scroll_into_view_if_needed()
            box = bbox(btn)
            page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            page.mouse.down()
            holding = wait_for_holding()
            page.evaluate(script)
            page.wait_for_timeout(900)
            motion = MockServer.get("/api/mount")["motion"]
            check(f"Hold ends on {name}", holding and len(_hold_state(calls, "off")) >= 1 and motion == {"west": "Off", "east": "Off"},
                  f"holding={holding} off={len(_hold_state(calls, 'off'))} motion={motion}")
        except Exception as exc:
            check(f"Hold ends on {name}", False, str(exc)[:180])
        finally:
            release_mouse(page)

    # Item 9: target sheet sets and clears; the offset line uses the server's direction and cost.
    try:
        goto(page, "whereami", "whereami")
        page.wait_for_timeout(1300)
        text = screen_text(page)
        offset_ok = "0.21° W" in text and "0.14° S" in text and "Target is west" in text and "0.8 min of platform travel" in text and "Nudge east" not in text
        page.locator('button[data-action="target-sheet"]').click()
        expect(page.locator("#sheet-dialog")).to_be_visible(timeout=3000)
        page.locator("#target-name").fill("M31")
        page.locator('button[data-action="target-set-name"]').click()
        page.wait_for_timeout(700)
        set_ok = MockServer.get("/api/status")["whereami"]["target"]["name"] == "M31" and "Target M31" in screen_text(page) and not page.locator("#sheet-dialog").is_visible()
        page.locator('button[data-action="target-sheet"]').click()
        page.locator('button[data-action="target-clear"]').click()
        page.wait_for_timeout(700)
        clear_ok = MockServer.get("/api/status")["whereami"]["target"] is None and "— no target set" in screen_text(page)
        check("Where am I: offset from server, target sheet sets and clears", offset_ok and set_ok and clear_ok, f"offset={offset_ok} set={set_ok} clear={clear_ok}")
    except Exception as exc:
        check("Where am I: target sheet", False, str(exc)[:180])

    # Item 10: saved sequence rows and Copy as quick.
    try:
        goto(page, "image-saved", "default")
        page.wait_for_timeout(1100)
        row = page.locator('[data-action="select-sequence"]').first.inner_text()
        row_ok = "M57 lights" in row and "M57 · 50 × 60 s" in row and "gain" not in row.lower()
        page.locator('button[data-action="copy-quick"]').click()
        page.wait_for_timeout(600)
        vals = page.evaluate("() => Object.fromEntries(new FormData(document.querySelector('#quick-form')))")
        copy_ok = vals == {"target": "M57", "exposure_s": "60", "count": "50", "gain": "260", "offset": "10"}
        check("Saved sequences: name · target · exposure × count; copy pre-fills quick", row_ok and copy_ok, f"row={row!r} vals={vals}")
        page.locator('button[data-action="nav"][data-screen="image-saved"]').click()
        page.wait_for_timeout(600)
        multi = page.locator('[data-action="select-sequence"]').nth(3).inner_text()
        page.locator('[data-action="select-sequence"]').nth(3).click()
        page.wait_for_timeout(300)
        fit = screen_text(page)
        check("Saved sequences: a multi-job file lists every job and sums them",
              "HDR two jobs" in multi and "2 jobs · 150 × 10 s + 20 × 60 s" in multi
              and "about 54 min" in fit, f"row={multi!r} fit={fit[:200]!r}")
    except Exception as exc:
        check("Saved sequences", False, str(exc)[:180])

    # Item 11: the timelapse folder picker lists the server's folders.
    try:
        goto(page, "align-timelapse", "timelapse")
        page.wait_for_timeout(1300)
        picks = page.locator('[data-action="folder"]')
        ok = picks.count() == 2 and page.locator('button[data-action="timelapse-solve"]').is_disabled()
        picks.first.click()
        page.wait_for_timeout(500)
        ok = ok and "Solve north-3" in page.locator('button[data-action="timelapse-solve"]').inner_text()
        check("Timelapse: folder picker from /api/align/folders", ok)
    except Exception as exc:
        check("Timelapse: folder picker", False, str(exc)[:180])

    # Review 2 A/B: the capture object is the folder's name; an empty hint asks for a blind solve.
    posts: list[dict] = []
    def record_jobs(request) -> None:
        if request.method == "POST" and request.url.endswith("/api/jobs"):
            posts.append(json.loads(request.post_data or "{}"))
    try:
        goto(page, "align-timelapse", "timelapse")
        page.wait_for_timeout(1300)
        page.on("request", record_jobs)
        page.locator('[data-action="folder"]').first.click()
        page.wait_for_timeout(400)
        page.locator('button[data-action="start-capture"][data-preset="align"]').click()
        page.wait_for_timeout(700)
        page.locator("#hint-ra").fill("")
        page.locator("#hint-dec").fill("")
        expect(page.locator('button[data-action="timelapse-solve"]')).to_be_enabled(timeout=4000)
        page.locator('button[data-action="timelapse-solve"]').click()
        try:
            expect(page.locator("#confirm-title")).to_have_text("Blind solve", timeout=3000)
        except Exception:
            page.locator('button[data-action="timelapse-solve"]').click()   # a status tick can eat one tap
            expect(page.locator("#confirm-title")).to_have_text("Blind solve", timeout=5000)
        page.locator("#confirm-accept").click()
        page.wait_for_timeout(900)
        capture = next((p for p in posts if p.get("kind") == "capture"), {})
        align = next((p for p in posts if p.get("kind") == "align"), {})
        ok = capture.get("params", {}).get("object") == "north-3" and align.get("params", {}).get("blind") is True \
            and align["params"]["raw_dir"].endswith("/north-3/22h05m10s")
        check("Timelapse: capture object is the folder name; empty hint asks, then solves blind", ok, f"capture={capture.get('params', {}).get('object')} align={align.get('params')}")
    except Exception as exc:
        check("Timelapse: capture object / blind solve", False, str(exc)[:180])
    finally:
        page.remove_listener("request", record_jobs)

    # Item 8: touch targets on the screens the brief names.
    small: list[str] = []
    for screen, scenario in [("focus", "focus"), ("align-slew", "result"), ("tonight", "default"), ("align-result", "result"), ("whereami", "whereami")]:
        try:
            goto(page, screen, scenario)
            page.wait_for_timeout(1000)
            for el in page.locator("#screen button, #screen summary, #screen .list-row").all():
                box = el.bounding_box()
                if not el.is_visible():          # inside a closed <details> (e.g. the folded preflight list): not tappable
                    continue
                if box and (box["width"] < 44 or box["height"] < 44):
                    small.append(f"{screen}:{(el.inner_text() or el.get_attribute('aria-label') or '').strip()[:20]!r} {box['width']:.0f}x{box['height']:.0f}")
        except Exception as exc:
            small.append(f"{screen}: {exc}"[:80])
    check("Touch targets >= 44 px on Focus, Align, Tonight, AlignResult, Where am I", not small, "; ".join(small)[:300])


def _start_recorder(sink: list[str], endpoint: str):
    """Record every POST that reaches `endpoint` (network-level: a disabled tap sends none)."""
    def record(request) -> None:
        if request.method == "POST" and request.url.endswith(endpoint):
            sink.append(request.url)
    return record


def _tap_three(page: Page, action: str) -> None:
    """Three quick taps, re-querying each time: the second/third land on the disabled button."""
    page.evaluate(
        """action => { for (let i = 0; i < 3; i++) {
             const b = document.querySelector(`button[data-action="${action}"]`);
             if (b) b.click();
           } }""",
        action)


def run_start_checks(page: Page) -> None:
    """Start Ekos / Start PHD2 are single-flight in the UI: the tapped button and its twin on the
    other screen disable and read 'Starting …' while the request is in flight (state, not DOM, so a
    re-render keeps it), a repeat tap sends no second POST, and a 503 shows the server's message."""
    MockServer.stop()
    MockServer.start(start_ms=1500)          # a slow start makes the in-flight window observable

    # ------------------------------------------------------------ Start PHD2 (success, Tonight)
    phd_posts: list[str] = []
    recorder = _start_recorder(phd_posts, "/api/phd2/start")
    page.on("request", recorder)
    try:
        goto(page, "tonight", "nophd2")       # PHD2 not running, so the button is shown
        page.wait_for_timeout(700)
        if page.locator('button[data-action="phd2-start"]').count() != 1:
            check("Start PHD2: single POST for three quick taps", False, "button not present")
            return
        _tap_three(page, "phd2-start")
        page.wait_for_timeout(300)            # still inside the 1500 ms flight
        start = page.locator('button[data-action="phd2-start"]')
        text = start.inner_text() if start.count() else ""
        box = bbox(start)
        check("Start PHD2: disabled and labelled while starting",
              start.count() == 1 and start.is_disabled() and "Starting PHD2" in text, f"{text!r}")
        check("Start PHD2: busy button still >= 44 px",
              bool(box) and box["width"] >= 44 and box["height"] >= 44, f"{box}")
        page.evaluate("() => { location.hash = '#guide'; }")   # a fresh render must keep the busy state
        page.wait_for_timeout(300)
        twin = page.locator('button[data-action="phd2-start"]')
        check("Start PHD2: twin button on Guide is busy too",
              twin.count() == 1 and twin.is_disabled() and "Starting PHD2" in twin.inner_text(),
              f"{twin.count()} {twin.inner_text() if twin.count() else ''!r}".strip())
        page.evaluate("() => { location.hash = '#tonight'; }")
        page.wait_for_timeout(1800)           # the request has answered by now
        counts = MockServer.get("/api/_test/start_counts")
        check("Start PHD2: three taps -> exactly one POST",
              len(phd_posts) == 1 and counts.get("phd2") == 1, f"net={len(phd_posts)} mock={counts.get('phd2')}")
    except Exception as exc:
        check("Start PHD2: single POST for three quick taps", False, str(exc)[:180])
    finally:
        page.remove_listener("request", recorder)

    # ------------------------------------------------------- Start PHD2 fails: 503 message shown
    phd_fail: list[str] = []
    recorder = _start_recorder(phd_fail, "/api/phd2/start")
    page.on("request", recorder)
    try:
        goto(page, "tonight", "startfail")    # /api/phd2/start answers 503
        page.wait_for_timeout(700)
        _tap_three(page, "phd2-start")
        page.wait_for_timeout(300)
        busy = page.locator('button[data-action="phd2-start"]')
        check("Start PHD2 (503): disabled and labelled while starting",
              busy.is_disabled() and "Starting PHD2" in busy.inner_text(), f"{busy.inner_text()!r}")
        try:
            expect(page.locator(".error-box strong")).to_contain_text("PHD2 exited during start", timeout=5000)
            shown = True
        except Exception:
            shown = False
        check("Start PHD2 (503): server message shown", shown,
              page.locator(".error-box strong").inner_text() if page.locator(".error-box strong").count() else "")
        page.wait_for_timeout(300)
        button = page.locator('button[data-action="phd2-start"]')
        check("Start PHD2 (503): button re-enabled after the error",
              button.count() == 1 and not button.is_disabled() and "Start PHD2" in button.inner_text(),
              f"{button.inner_text() if button.count() else ''!r}")
        counts = MockServer.get("/api/_test/start_counts")
        check("Start PHD2 (503): one POST only", len(phd_fail) == 1 and counts.get("phd2") == 1,
              f"net={len(phd_fail)} mock={counts.get('phd2')}")
    except Exception as exc:
        check("Start PHD2 (503): server message shown", False, str(exc)[:180])
    finally:
        page.remove_listener("request", recorder)

    # ------------------------------------------------------------ Start Ekos (success, Tonight)
    ekos_posts: list[str] = []
    recorder = _start_recorder(ekos_posts, "/api/ekos/start")
    page.on("request", recorder)
    try:
        goto(page, "tonight", "nodata")       # Ekos not running, so the button is shown
        page.wait_for_timeout(700)
        _tap_three(page, "ekos-start")
        page.wait_for_timeout(300)
        start = page.locator('button[data-action="ekos-start"]')
        check("Start Ekos: disabled and labelled while starting",
              start.count() == 1 and start.is_disabled() and "Starting Ekos" in start.inner_text(),
              f"{start.inner_text() if start.count() else ''!r}")
        page.wait_for_timeout(1800)
        counts = MockServer.get("/api/_test/start_counts")
        check("Start Ekos: three taps -> exactly one POST",
              len(ekos_posts) == 1 and counts.get("ekos") == 1, f"net={len(ekos_posts)} mock={counts.get('ekos')}")
        check("Start Ekos: button gone once Ekos is running",
              page.locator('button[data-action="ekos-start"]').count() == 0)
    except Exception as exc:
        check("Start Ekos: three taps -> exactly one POST", False, str(exc)[:180])
    finally:
        page.remove_listener("request", recorder)

    # ------------------------------------------------------- Start Ekos fails: 503 message shown
    ekos_fail: list[str] = []
    recorder = _start_recorder(ekos_fail, "/api/ekos/start")
    page.on("request", recorder)
    try:
        goto(page, "tonight", "startfail")
        page.wait_for_timeout(700)
        _tap_three(page, "ekos-start")
        page.wait_for_timeout(300)
        busy = page.locator('button[data-action="ekos-start"]')
        check("Start Ekos (503): disabled and labelled while starting",
              busy.is_disabled() and "Starting Ekos" in busy.inner_text(), f"{busy.inner_text()!r}")
        try:
            expect(page.locator(".error-box strong")).to_contain_text("Ekos exited during start", timeout=5000)
            shown = True
        except Exception:
            shown = False
        check("Start Ekos (503): server message shown", shown,
              page.locator(".error-box strong").inner_text() if page.locator(".error-box strong").count() else "")
        page.wait_for_timeout(300)
        button = page.locator('button[data-action="ekos-start"]')
        check("Start Ekos (503): button re-enabled after the error",
              button.count() == 1 and not button.is_disabled() and "Start Ekos" in button.inner_text(),
              f"{button.inner_text() if button.count() else ''!r}")
        counts = MockServer.get("/api/_test/start_counts")
        check("Start Ekos (503): one POST only", len(ekos_fail) == 1 and counts.get("ekos") == 1,
              f"net={len(ekos_fail)} mock={counts.get('ekos')}")
    except Exception as exc:
        check("Start Ekos (503): server message shown", False, str(exc)[:180])
    finally:
        page.remove_listener("request", recorder)

    # ------------------------------------------------------------ Start guiding (rapid taps)
    guide_posts: list[str] = []
    recorder = _start_recorder(guide_posts, "/api/phd2/guide")
    page.on("request", recorder)
    try:
        goto(page, "guide", "default")        # PHD2 running, so the guide buttons are shown
        page.wait_for_timeout(700)
        if page.locator('button[data-action="phd2-guide"]').count() != 1:
            check("Start guiding: disabled and labelled while guiding", False, "button not present")
        else:
            _tap_three(page, "phd2-guide")
            page.wait_for_timeout(300)
            btn = page.locator('button[data-action="phd2-guide"]')
            box = bbox(btn)
            check("Start guiding: disabled and labelled while guiding",
                  btn.is_disabled() and "Guiding" in btn.inner_text(), f"{btn.inner_text()!r}")
            check("Start guiding: busy button still >= 44 px",
                  bool(box) and box["width"] >= 44 and box["height"] >= 44, f"{box}")
            page.wait_for_timeout(1800)
            calls = MockServer.get("/api/_test/calls")
            check("Start guiding: three taps -> exactly one POST",
                  len(guide_posts) == 1 and calls.get("phd2/guide") == 1,
                  f"net={len(guide_posts)} mock={calls.get('phd2/guide')}")
    except Exception as exc:
        check("Start guiding: three taps -> exactly one POST", False, str(exc)[:180])
    finally:
        page.remove_listener("request", recorder)

    # --------------------------------------------------- Live view toggle (rapid taps, stop)
    stop_posts: list[str] = []
    recorder = _start_recorder(stop_posts, "/api/liveview/stop")
    page.on("request", recorder)
    try:
        goto(page, "focus", "focus")          # live view running -> the button reads Stop live view
        page.wait_for_timeout(900)
        _tap_three(page, "live-stop")
        page.wait_for_timeout(300)
        busy = page.locator('button[data-action="live-stop"]')
        check("Live view stop: disabled and labelled while stopping",
              busy.is_disabled() and "Stopping live view" in busy.inner_text(), f"{busy.inner_text()!r}")
        expect(page.locator('button[data-action="live-stop"]')).to_contain_text("Start live view", timeout=5000)
        calls = MockServer.get("/api/_test/calls")
        check("Live view stop: three taps -> exactly one POST",
              len(stop_posts) == 1 and calls.get("liveview/stop") == 1,
              f"net={len(stop_posts)} mock={calls.get('liveview/stop')}")
    except Exception as exc:
        check("Live view stop: three taps -> exactly one POST", False, str(exc)[:180])
    finally:
        page.remove_listener("request", recorder)

    # -------------------------------------------------- Live view toggle (rapid taps, start)
    start_posts: list[str] = []
    recorder = _start_recorder(start_posts, "/api/liveview/start")
    page.on("request", recorder)
    try:
        _tap_three(page, "live-stop")         # now stopped -> this tap starts it again
        page.wait_for_timeout(300)
        busy = page.locator('button[data-action="live-stop"]')
        check("Live view start: disabled and labelled while starting",
              busy.is_disabled() and "Starting live view" in busy.inner_text(), f"{busy.inner_text()!r}")
        expect(page.locator('button[data-action="live-stop"]')).to_contain_text("Stop live view", timeout=5000)
        calls = MockServer.get("/api/_test/calls")
        check("Live view start: three taps -> exactly one POST",
              len(start_posts) == 1 and calls.get("liveview/start") == 1,
              f"net={len(start_posts)} mock={calls.get('liveview/start')}")
    except Exception as exc:
        check("Live view start: three taps -> exactly one POST", False, str(exc)[:180])
    finally:
        page.remove_listener("request", recorder)

    # ------------------------------------------------------------- Watch marks (rapid taps)
    mark_bodies: list[dict] = []

    def record_mark(request) -> None:
        if request.method == "POST" and request.url.endswith("/input"):
            try:
                mark_bodies.append(json.loads(request.post_data or "{}"))
            except json.JSONDecodeError:
                mark_bodies.append({})

    page.on("request", record_mark)
    try:
        goto(page, "align-watch", "watch")    # an active watch job is waiting for input
        page.wait_for_timeout(900)
        mark = page.locator('button[data-action="watch-mark"][data-mark="mark_slew"]')
        if mark.count() != 1:
            check("Watch mark: three taps -> one mark recorded", False, "mark button not present")
        else:
            _tap_three(page, "watch-mark")    # _tap_three picks the first mark button (mark_slew)
            page.wait_for_timeout(300)
            busy = page.locator('button[data-action="watch-mark"][data-mark="mark_slew"]')
            check("Watch mark: disabled and labelled while marking",
                  busy.is_disabled() and "Marking" in busy.inner_text(), f"{busy.inner_text()!r}")
            page.wait_for_timeout(1700)       # request done, inside the 2 s same-mark cooldown
            mark.click()                      # a re-tap of the same mark is ignored
            page.wait_for_timeout(300)
            calls = MockServer.get("/api/_test/calls")
            check("Watch mark: three taps -> one mark recorded (+ cooldown tap ignored)",
                  len(mark_bodies) == 1 and calls.get("jobs/input") == 1
                  and mark_bodies[0].get("action") == "mark_slew"
                  and re.fullmatch(r"[A-Za-z0-9_-]{8,32}", str(mark_bodies[0].get("mark_id") or "")),
                  f"posts={mark_bodies} calls={calls.get('jobs/input')}")
            page.wait_for_timeout(2200)       # cooldown over
            page.locator('button[data-action="watch-mark"][data-mark="mark_move"]').click()
            page.wait_for_timeout(1700)
            calls = MockServer.get("/api/_test/calls")
            check("Watch mark: the other mark still records after the cooldown",
                  len(mark_bodies) == 2 and calls.get("jobs/input") == 2
                  and mark_bodies[1].get("action") == "mark_move",
                  f"posts={len(mark_bodies)} calls={calls.get('jobs/input')}")
    except Exception as exc:
        check("Watch mark: three taps -> one mark recorded", False, str(exc)[:180])
    finally:
        page.remove_listener("request", record_mark)


def run_wave1_checks(page: Page) -> None:
    """Wave 1: travel prompt/auto-stop, reconnect, stale preflight, alerts, previews, colour."""

    # ---------------------------------------------------------------- F6 travel prompt
    try:
        goto(page, "tonight", "travel")
        page.wait_for_timeout(900)
        prompt = page.locator(".sheet-prompt")
        check("Travel: prompt sheet shown", prompt.count() == 1 and "Travel ends in" in prompt.inner_text(),
              prompt.inner_text()[:80] if prompt.count() else "no sheet")
        check("Travel: Keep going + Stop now buttons",
              page.locator('button[data-action="travel-continue"]').count() == 1
              and page.locator('button[data-action="travel-stop-now"]').count() == 1)
        posted: list[str] = []

        def record_continue(request) -> None:
            if request.method == "POST" and "/api/travel/continue" in request.url:
                posted.append(request.url)

        page.on("request", record_continue)
        try:
            page.locator('button[data-action="travel-continue"]').click()
            page.wait_for_timeout(900)
            check("Travel: Keep going POSTs /api/travel/continue", len(posted) == 1, f"net={len(posted)}")
            check("Travel: prompt dismissed after Keep going", page.locator(".sheet-prompt").count() == 0)
        finally:
            page.remove_listener("request", record_continue)
    except Exception as exc:
        check("Travel: prompt sheet shown", False, str(exc)[:180])

    # ---------------------------------------------------------------- F6 auto-stop card
    try:
        goto(page, "tonight", "autostop")
        page.wait_for_timeout(900)
        card = page.locator(".auto-stop")
        check("Travel: auto-stop card shown", card.count() == 1 and "Stopped at end of travel" in card.inner_text(),
              card.inner_text()[:80] if card.count() else "no card")
        page.locator('button[data-action="dismiss-auto-stop"]').click()
        page.wait_for_timeout(300)
        check("Travel: auto-stop card dismissed with OK", page.locator(".auto-stop").count() == 0)
    except Exception as exc:
        check("Travel: auto-stop card shown", False, str(exc)[:180])

    # ---------------------------------------------------------------- F7 reconnect
    try:
        goto(page, "mount", "reconnect")
        page.wait_for_timeout(1200)
        button = page.locator('button[data-action="reconnect"]')
        check("Reconnect: button offered when mount unreachable", button.count() == 1, f"count={button.count()}")
        posted = []

        def record_reconnect(request) -> None:
            if request.method == "POST" and "/api/mount/reconnect" in request.url:
                posted.append(request.url)

        page.on("request", record_reconnect)
        try:
            button.click()
            page.wait_for_timeout(900)
            check("Reconnect: POSTs /api/mount/reconnect", len(posted) == 1, f"net={len(posted)}")
        finally:
            page.remove_listener("request", record_reconnect)
    except Exception as exc:
        check("Reconnect: button offered when mount unreachable", False, str(exc)[:180])

    # ---------------------------------------------------------------- F18 stale preflight
    try:
        goto(page, "tonight", "stale")
        page.wait_for_timeout(900)
        text = page.locator("#screen").inner_text()
        check("Preflight: stale card says not run tonight", "Not run yet tonight" in text, text[:100])
    except Exception as exc:
        check("Preflight: stale card says not run tonight", False, str(exc)[:180])

    # ---------------------------------------------------------------- F19 alerts + unread dot
    try:
        goto(page, "tonight", "alerts")
        page.wait_for_timeout(900)
        tab = page.locator('.tab[data-tab="monitor"]')
        check("Alerts: unread dot on the More tab", "has-alerts" in (tab.get_attribute("class") or ""),
              tab.get_attribute("class") or "")
        goto(page, "monitor", "alerts")     # opening Monitor loads /api/alerts, which marks them read
        page.wait_for_timeout(1200)
        text = page.locator("#screen").inner_text()
        check("Alerts: loaded from /api/alerts", "Pi is hot" in text, text[:120])
        check("Alerts: dot cleared after the list was read",
              "has-alerts" not in (page.locator('.tab[data-tab="monitor"]').get_attribute("class") or ""))
    except Exception as exc:
        check("Alerts: unread dot on the More tab", False, str(exc)[:180])

    # ---------------- F19 alerts: this boot first, then CLOCK_BOOTTIME, stamps, "earlier"
    # The fake Pi is the real alerts.ndjson that exposed the bug: /api/alerts hands it back oldest
    # first, this (fresh) boot's alerts carry a September stamp while earlier boots carry November
    # and stale power-on dates — so the order must come from CLOCK_BOOTTIME (mono_s), never from the
    # stamp, which a mid-night clock sync rewrites.
    try:
        goto(page, "monitor", "alerts")
        page.wait_for_timeout(1200)
        status = MockServer.status()
        zone = int(status["clock"]["tz"]["offset_s"])
        records = {a["id"]: a for a in MockServer.get("/api/alerts")["alerts"]}
        rows = page.locator(".alert-row")
        # this boot, newest first by mono_s (43.2, 28.0, 27.5), then the earlier boots by stamp
        want = [records[i]["message"] for i in (33, 32, 36, 35, 34, 31, 30, 29)]
        got = alert_messages(page)
        check("Alerts: this boot first, then CLOCK_BOOTTIME — never the (wrong) stamp", got == want, str(got))
        check("Alerts: #36 (27.5 s into this boot) is not pushed below #35 (an 82-min-old boot)",
              got.index(records[36]["message"]) < got.index(records[35]["message"]), str(got))
        check("Alerts: 'earlier' on every row, no stamp here is tonight's",
              [row.locator(".alert-flag").count() > 0 for row in rows.all()] == [True] * 8)
        stamps = [row.locator("time").inner_text() for row in rows.all()]
        check("Alerts: local date + time on every row",
              stamps == [mock_stamp(records[i]["at"], zone) for i in (33, 32, 36, 35, 34, 31, 30, 29)],
              str(stamps))
        _, live = MockServer.post("/api/_test/alert", {"kind": "travel", "message": "travel: 5 min left"})
        got = wait_for_alerts(page, 9)
        check("Alerts: a live alert merges to the top", got == ["travel: 5 min left", *want], str(got))
        check("Alerts: the live alert is not marked earlier", rows.first.locator(".alert-flag").count() == 0)
        check("Alerts: the live alert shows its own stamp",
              rows.first.locator("time").inner_text() == mock_stamp(live["alert"]["at"], zone),
              live["alert"]["at"])
        # An alert from an earlier boot (CLOCK_BOOTTIME past this boot's uptime) stays below this
        # boot's alerts even though its stamp is the newest one in the list.
        earlier = (datetime.now(timezone.utc) - timedelta(seconds=600)).strftime("%Y-%m-%dT%H:%M:%SZ")
        _, old = MockServer.post("/api/_test/alert", {"kind": "storage", "mono_s": 20000.0, "at": earlier,
                                                      "message": "storage: SSD only 4 GB free"})
        got = wait_for_alerts(page, 10)
        check("Alerts: a previous-boot alert sorts below this boot's",
              got == ["travel: 5 min left", *want[:3], old["alert"]["message"], *want[3:]],
              f"{got} / older stamp {earlier}")
        check("Alerts: the previous-boot alert is marked earlier",
              rows.nth(got.index(old["alert"]["message"])).locator(".alert-flag").count() > 0, str(got))
    except Exception as exc:
        check("Alerts: this boot first, then CLOCK_BOOTTIME — never the (wrong) stamp", False, str(exc)[:180])

    # ---------------------------------------------------------------- F22 image last run
    try:
        goto(page, "image-running", "image")
        page.wait_for_timeout(900)
        text = page.locator("#screen").inner_text()
        check("Image: last run line shown", "Last run: M57" in text, text[:120])
    except Exception as exc:
        check("Image: last run line shown", False, str(exc)[:180])

    # ------------------------------------------------ F12 preview panel + exposure numbers
    try:
        goto(page, "image-running", "preview")
        page.wait_for_timeout(900)
        panel = page.locator(".preview-panel")
        check("Preview: panel shown", panel.count() == 1, f"count={panel.count()}")
        fetches: list[str] = []
        page.on("request", lambda request: fetches.append(request.url) if "/api/preview/frame?" in request.url else None)
        page.locator('button[data-action="load-previews"]').click()
        page.wait_for_timeout(1200)
        rows = page.locator(".preview-row")
        check("Preview: frame row + JPEG after Refresh",
              rows.count() == 1 and page.locator("img.preview-img").count() == 1,
              f"rows={rows.count()}")
        stats = page.locator(".preview-stats")
        check("Preview: exposure line under the picture",
              stats.count() == 1 and stats.inner_text() == "Sky 21 120 ADU (32 %) · saturated 0.02 %",
              stats.inner_text() if stats.count() else "missing")
        check("Preview: the frame is fetched once and shown from an object URL",
              len(fetches) == 1 and (page.locator("img.preview-img").get_attribute("src") or "").startswith("blob:"),
              f"fetches={len(fetches)}")
        page.wait_for_timeout(5200)                     # a status poll or two: no second fetch
        check("Preview: a re-render does not fetch the same frame again", len(fetches) == 1, f"fetches={len(fetches)}")
        page.locator('button[data-action="toggle-preview-color"]').click()
        page.wait_for_timeout(900)
        check("Preview: colour toggle flips the label to the next action",
              page.locator('button[data-action="toggle-preview-color"]').inner_text() == "Show night red",
              page.locator('button[data-action="toggle-preview-color"]').inner_text())
        check("Preview: the colour render is fetched once and the numbers do not change",
              len(fetches) == 2 and page.locator(".preview-stats").inner_text() == "Sky 21 120 ADU (32 %) · saturated 0.02 %",
              f"fetches={len(fetches)} line={page.locator('.preview-stats').inner_text()!r}")
    except Exception as exc:
        check("Preview: panel shown", False, str(exc)[:180])

    # The two warning styles and the no-numbers case (the server sends the numbers as headers).
    for scenario, expected, warned in (
        ("preview-bright", "Sky 34 730 ADU (53 %) · saturated 0.40 % · sky is bright: use shorter subs", True),
        ("preview-saturated", "Sky 21 120 ADU (32 %) · saturated 1.50 % · frame is overexposed", True),
        ("preview-nostats", "Sky — · saturated —", False),
    ):
        try:
            goto(page, "image-running", scenario)
            page.wait_for_timeout(700)
            page.locator('button[data-action="load-previews"]').click()
            page.wait_for_timeout(1200)
            line = page.locator(".preview-stats")
            text = line.inner_text() if line.count() else ""
            classes = (line.get_attribute("class") or "") if line.count() else ""
            check(f"Preview numbers ({scenario})", text == expected and ("warn" in classes) == warned,
                  f"text={text!r} class={classes!r}")
        except Exception as exc:
            check(f"Preview numbers ({scenario})", False, str(exc)[:180])

    # ---------------------------------------------------------------- F11 colour toggle
    try:
        goto(page, "focus", "focus")
        page.wait_for_timeout(1300)
        toggle = page.locator('button[data-action="toggle-live-color"]')
        check("Focus: the colour toggle names its action (Show colour) like the preview's (U15)",
              toggle.count() == 1 and toggle.inner_text() == "Show colour",
              toggle.inner_text() if toggle.count() else "missing")
        bodies: list[dict] = []

        def record_settings(request) -> None:
            if request.method == "POST" and "/api/liveview/settings" in request.url:
                try:
                    bodies.append(json.loads(request.post_data or "{}"))
                except json.JSONDecodeError:
                    bodies.append({})

        page.on("request", record_settings)
        try:
            toggle.click()
            page.wait_for_timeout(1000)
            check("Focus: colour toggle sends color=true", any(b.get("color") is True for b in bodies), f"bodies={bodies}")
            check("Focus: toggle label flips to Show night red",
                  page.locator('button[data-action="toggle-live-color"]').inner_text() == "Show night red")
            filt = page.evaluate("""() => {
                const night = document.createElement('img'); night.className = 'frame-img';
                const colour = document.createElement('img'); colour.className = 'frame-img colour';
                document.body.append(night, colour);
                const r = [getComputedStyle(night).filter, getComputedStyle(colour).filter];
                night.remove(); colour.remove(); return r;
            }""")
            check("Focus: colour frame is not tinted red (night still is)",
                  filt[1] == "none" and filt[0] != "none", f"night={filt[0]} colour={filt[1]}")
        finally:
            page.remove_listener("request", record_settings)
    except Exception as exc:
        check("Focus: Night red/Colour toggle shown", False, str(exc)[:180])


def rig(**state) -> None:
    """Put the fake rig in a state (POST /api/_test/rig) and let the status event reach the page."""
    MockServer.post("/api/_test/rig", state)


def layout_faults(page: Page, extra: str = "") -> list[str]:
    """The 390x844 rules: no horizontal scroll, 44 px touch targets, nothing new overlapping STOP."""
    faults: list[str] = []
    doc = page.evaluate("() => ({w: document.documentElement.scrollWidth, vw: innerWidth,"
                        " sw: document.querySelector('#screen').scrollWidth, cw: document.querySelector('#screen').clientWidth})")
    if doc["w"] > doc["vw"] + 1 or doc["sw"] > doc["cw"] + 1:
        faults.append(f"horizontal scroll {doc}")
    for el in page.locator("#screen button").all():
        if not el.is_visible():
            continue
        box = el.bounding_box()
        if box and (box["width"] < 44 or box["height"] < 44):
            faults.append(f"small {(el.inner_text() or '').strip()[:20]!r} {box['width']:.0f}x{box['height']:.0f}")
    if extra and stop_visible(page):
        stop = bbox(page.locator("#stop-button"))
        for el in page.locator(extra).all():
            if el.is_visible() and intersects(bbox(el), stop):
                faults.append(f"{extra} overlaps STOP")
    return faults


def run_fault_checks(page: Page) -> None:
    """2026-11-12/13 field faults: unconfirmed STOP, mount not connected, travel fit, reconnect result."""
    MockServer.start()                       # default (fast) fake delays from here on
    page.set_viewport_size({"width": 390, "height": 844})
    stop_detail = "no read-back from LX200 OnStep: INDI is not answering"

    # ---------------------------------------------------------------- 1. STOP not confirmed
    try:
        goto(page, "align-slew", "slew")
        page.wait_for_timeout(1200)
        MockServer.post("/api/_test/slew_phase", {"phase": "slewing"})
        page.wait_for_timeout(700)
        rig(stop_confirmed=False, stop_detail=stop_detail)
        page.locator("#stop-button").click()
        box = page.locator("#stop-failure")
        expect(box).to_be_visible(timeout=3000)
        text = box.inner_text()
        check("STOP not confirmed: persistent error with what to do and the server's detail",
              "STOP not confirmed: the mount did not answer." in text and "switch off the E4 power" in text and stop_detail in text,
              text[:200])
        toast = page.locator("#toast")
        check("STOP not confirmed: no 'Motion stopped' toast", not (toast.is_visible() and "Motion stopped" in toast.inner_text()))
        page.wait_for_timeout(5000)                       # longer than any toast
        check("STOP not confirmed: still shown after 5 s", box.is_visible())
        seen = {}
        for tab in ("tonight", "image-running", "monitor", "align-slew"):
            page.locator(f'.tab[data-tab="{tab}"]').click()
            page.wait_for_timeout(500)
            fail_box, top = bbox(page.locator("#stop-failure")), bbox(page.locator("#screen"))
            seen[tab] = bool(fail_box) and "STOP not confirmed" in page.locator("#stop-failure").inner_text() \
                and fail_box["y"] < top["y"] + 40
        check("STOP not confirmed: shown at the top of every screen", all(seen.values()), str(seen))
        page.locator("#screen").evaluate("node => { node.scrollTop = node.scrollHeight; }")
        page.wait_for_timeout(200)
        fail_box, top = bbox(page.locator("#stop-failure")), bbox(page.locator("#screen"))
        check("STOP not confirmed: stays in view when the screen is scrolled",
              bool(fail_box) and top["y"] - 1 <= fail_box["y"] <= top["y"] + 16, f"box={fail_box} screen={top}")
        faults = layout_faults(page, "#stop-failure")
        check("STOP not confirmed: 390x844 layout (no h-scroll, 44 px targets, clear of STOP)", not faults, "; ".join(faults)[:260])
        page.locator('button[data-action="dismiss-stop-failure"]').click()
        page.wait_for_timeout(300)
        check("STOP not confirmed: Dismiss removes it", page.locator("#stop-failure").count() == 0)
        # The fake releases its slew 13 s after the page load: let that pass, then put it back in
        # motion so STOP is on screen again.
        page.wait_for_timeout(4000)
        MockServer.post("/api/_test/slew_phase", {"phase": "slewing"})
        page.wait_for_timeout(700)
        check("STOP not confirmed: STOP itself is still offered", stop_visible(page))
        page.locator("#stop-button").click()
        expect(page.locator("#stop-failure")).to_be_visible(timeout=3000)
        rig(stop_confirmed=True)
        page.locator("#stop-button").click()
        page.wait_for_timeout(900)
        check("STOP confirmed: clears the error and says Motion stopped",
              page.locator("#stop-failure").count() == 0 and "Motion stopped" in page.locator("#toast").inner_text(),
              f"boxes={page.locator('#stop-failure').count()}")
    except Exception as exc:
        check("STOP not confirmed", False, f"{str(exc)[:160]} — {shot(page, 'stop-not-confirmed')}")

    # ---------------------------------------------------------------- 2. mount not connected
    driver = "mount driver is not connected: tap Reconnect mount"
    indi = "INDI is not answering: tap Restart KStars"
    deaf = "the mount driver is not answering: tap Restart KStars"
    try:
        goto(page, "mount", "default")
        page.wait_for_timeout(900)
        before = screen_text(page)
        rig(mount_reachable=False, mount_detail=driver)
        page.wait_for_timeout(900)
        text = screen_text(page)
        check("Mount down: Mount screen says not connected with the reason, no tracking state or coordinates",
              "Tracking on" in before and "Mount not connected" in text and driver in text
              and "Tracking on" not in text and "Tracking off" not in text and "Tracking stopped" not in text
              and "18.8694" not in text and "33.17" not in text, text[:200])
        check("Mount down (driver): Reconnect mount is the one primary action",
              page.locator('.mount-down button[data-action="reconnect"].btn').count() == 1
              and page.locator('button[data-action="ekos-stop"]').count() == 0)
        for label, reason in (("INDI hung", indi), ("mount driver deaf", deaf)):
            rig(mount_detail=reason)
            page.wait_for_timeout(900)
            detail_box = bbox(page.locator(".mount-down .mount-detail"))
            restart = page.locator('.mount-down button[data-action="ekos-restart"]')
            first = page.locator(".mount-down button").first
            first_button = bbox(first)
            check(f"Mount down ({label}): reason verbatim above Restart KStars as the primary action; Reconnect second; no Stop/Start Ekos",
                  reason in screen_text(page) and restart.count() == 1 and "btn2" not in (restart.get_attribute("class") or "")
                  and first.get_attribute("data-action") == "ekos-restart"
                  and "btn2" in (page.locator('.mount-down button[data-action="reconnect"]').get_attribute("class") or "")
                  and page.locator('.mount-down button[data-action="ekos-stop"]').count() == 0
                  and page.locator('.mount-down button[data-action="ekos-start"]').count() == 0
                  and bool(detail_box) and bool(first_button) and detail_box["y"] + detail_box["height"] <= first_button["y"] + 1,
                  f"detail={detail_box} first={first_button}")
            faults = layout_faults(page, ".mount-down")
            check(f"Mount down ({label}): Mount screen 390x844 layout", not faults, "; ".join(faults)[:260])
        page.locator('.mount-down button[data-action="ekos-restart"]').click()
        page.locator("#confirm-accept").click()
        page.wait_for_timeout(1500)
        text = screen_text(page)
        check("Mount down: back to live values after Restart KStars", "Tracking on" in text and "Mount not connected" not in text, text[:160])
        rig(mount_state_missing=True)
        page.wait_for_timeout(900)
        text = screen_text(page)
        card = page.locator(".mount-state")
        check("Mount state missing: says it is connected but not reporting its state, no 'Tracking on'",
              card.count() == 1 and "not reporting its state yet" in card.inner_text() and "Tracking on" not in text
              and page.locator(".mount-down").count() == 0, text[:160])
        rig(mount_state_missing=False)
    except Exception as exc:
        check("Mount down: Mount screen", False, f"{str(exc)[:160]} — {shot(page, 'mount-down')}")
    try:
        goto(page, "tonight", "default")
        page.wait_for_timeout(900)
        rig(mount_reachable=False, mount_detail=indi)
        page.wait_for_timeout(900)
        text = screen_text(page)
        faults = layout_faults(page)
        restart = page.locator('#screen button[data-action="ekos-restart"]')
        check("Mount down: Tonight says mount not connected with the reason, not 'mount ✓'; one Restart KStars, primary, no Stop Ekos",
              "mount not connected" in text and indi in text and "mount ✓" not in text
              and restart.count() == 1 and "btn2" not in (restart.get_attribute("class") or "")
              and page.locator('#screen button[data-action="ekos-stop"]').count() == 0 and not faults,
              (text[:140] + " | " + "; ".join(faults))[:260])
        for screen, scenario in (("align-slew", "slew"), ("align-watch", "watch"), ("align-timelapse", "timelapse")):
            goto(page, screen, scenario)
            page.wait_for_timeout(900)
            rig(mount_reachable=False, mount_detail=driver)
            page.wait_for_timeout(900)
            card = page.locator(".mount-down")
            faults = layout_faults(page, ".mount-down")
            check(f"Mount down: {screen} shows not connected with the reason",
                  card.count() == 1 and "Mount not connected" in card.inner_text() and driver in card.inner_text() and not faults,
                  "; ".join(faults)[:200])
        goto(page, "image-running", "default")
        page.wait_for_timeout(900)
        quiet = page.locator(".mount-trail").count() == 0
        rig(mount_reachable=False, mount_detail=driver)
        page.wait_for_timeout(900)
        warn = page.locator(".mount-trail")
        faults = layout_faults(page, ".mount-trail")
        check("Mount down while a sequence runs: Image warns that frames will trail",
              quiet and warn.count() == 1 and "Mount not connected: frames will trail" in warn.inner_text() and not faults,
              f"quiet={quiet} count={warn.count()} {'; '.join(faults)[:160]}")
        rig(capture_state="Aborted", phd2_state="Looping")
        page.wait_for_timeout(900)
        looping = page.locator(".mount-trail").count() == 1
        rig(phd2_state="Stopped")
        page.wait_for_timeout(900)
        check("Mount down: the trail warning follows PHD2 looping and goes when nothing is exposing",
              looping and page.locator(".mount-trail").count() == 0, f"looping={looping}")
    except Exception as exc:
        check("Mount down: other screens", False, f"{str(exc)[:160]} — {shot(page, 'mount-down-screens')}")

    # ---------------------------------------------- 3. fits in travel + the preconditions sheet
    bodies: list[dict] = []

    def record_sequence(request) -> None:
        if request.method == "POST" and request.url.endswith("/api/ekos/sequence"):
            bodies.append(json.loads(request.post_data or "{}"))

    page.on("request", record_sequence)
    try:
        goto(page, "image-setup", "default")
        page.wait_for_timeout(900)
        rig(travel_left=44.4)
        page.wait_for_timeout(900)
        page.locator('#quick-form input[name="exposure_s"]').fill("60")
        page.locator('#quick-form input[name="count"]').fill("56")
        page.wait_for_timeout(200)
        total = page.locator("#quick-total").inner_text()
        line = page.locator("#quick-travel-state").inner_text()
        check("Fit: estimate is count x (exposure + 3.2 s), shown with the travel left",
              total == "about 59 min" and "about 59 min · 44 min of travel left" in line, f"total={total!r} line={line!r}")
        shorten = page.locator("#quick-shorten")
        check("Fit: a shorter run that fits is offered", shorten.is_visible() and "Use 42 frames" in shorten.inner_text(), shorten.inner_text())
        page.locator('button[data-action="sequence-start"]').click()
        expect(page.locator("#confirm-dialog")).to_be_visible(timeout=3000)
        asked = page.locator("#confirm-message").inner_text()
        page.locator("#confirm-accept").click()
        sheet = page.locator("#sheet-dialog")
        expect(sheet).to_be_visible(timeout=4000)
        text = page.locator("#sheet-body").inner_text()
        check("Preconditions: 409 preconditions shows the item, the travel numbers and Start anyway / Cancel",
              page.locator('#sheet-body [data-code="exceeds_travel"]').count() == 1
              and "Longer than the travel left" in text and "exceeds_travel" not in text
              and "only 44 min of travel is left" in text
              and "The run needs about 59 min and 44 min of travel is left." in text
              and "44 min of travel left" in asked
              and page.locator('#sheet-body button[data-action="preconditions-anyway"]').inner_text() == "Start anyway"
              and page.locator('#sheet-body button[data-action="preconditions-cancel"]').inner_text() == "Cancel"
              and "power-cycled" not in text and page.locator("#screen .error-box").count() == 0,
              f"asked={asked!r} text={text[:160]!r}")
        faults = layout_faults(page, "#sheet-dialog")
        check("Preconditions: sheet 390x844 layout", not faults, "; ".join(faults)[:260])
        page.locator('#sheet-body button[data-action="preconditions-cancel"]').click()
        page.wait_for_timeout(300)
        check("Preconditions: Cancel drops the sheet and starts nothing",
              not sheet.is_visible() and len(bodies) == 1 and "accept_warnings" not in bodies[0]
              and "#image-setup" in page.url, f"bodies={bodies}")
        page.locator('button[data-action="sequence-start"]').click()
        page.locator("#confirm-accept").click()
        expect(sheet).to_be_visible(timeout=4000)
        page.locator('#sheet-body button[data-action="preconditions-anyway"]').click()
        page.wait_for_timeout(1200)
        last = bodies[-1] if bodies else {}
        notes = page.locator("#sequence-notes")
        check("Preconditions: Start anyway re-sends the same body with the reviewed warn codes and starts",
              len(bodies) == 3 and last.get("accept_warnings") == ["exceeds_travel"]
              and last.get("quick") == bodies[0].get("quick")
              and "#image-running" in page.url and "Sequence started: about 59 min" in page.locator("#toast").inner_text(),
              f"n={len(bodies)} last={last} toast={page.locator('#toast').inner_text()!r}")
        check("Preconditions: info-only items come back as notes on the running sequence",
              notes.count() == 1 and "no polar-alignment result tonight" in notes.inner_text(),
              notes.inner_text()[:120] if notes.count() else "")

        goto(page, "image-setup", "default")
        page.wait_for_timeout(900)
        rig(travel_left=44.4)
        page.wait_for_timeout(900)
        page.locator('#quick-form input[name="exposure_s"]').fill("60")
        page.locator('#quick-form input[name="count"]').fill("56")
        page.locator("#quick-shorten").click()
        page.wait_for_timeout(200)
        count = page.locator('#quick-form input[name="count"]').input_value()
        line = page.locator("#quick-travel-state").inner_text()
        check("Fit: the shorter run fits the travel left",
              count == "42" and "about 44 min · 44 min of travel left" in line and not page.locator("#quick-shorten").is_visible(),
              f"count={count} line={line!r}")
        rig(travel_left=None)
        page.wait_for_timeout(900)
        page.locator('#quick-form input[name="count"]').fill("75")
        page.wait_for_timeout(200)
        line = page.locator("#quick-travel-state").inner_text()
        check("Fit: with the travel not reset the estimate is compared with the full 71 min",
              "about 79 min · travel not reset: 71 min from START" in line and page.locator("#quick-shorten").is_visible(), line)

        goto(page, "image-saved", "default")
        page.wait_for_timeout(900)
        rig(travel_left=44.4)
        page.wait_for_timeout(900)
        lights = screen_text(page)
        page.locator('[data-action="select-sequence"]').nth(2).click()
        page.wait_for_timeout(300)
        darks = screen_text(page)
        bodies.clear()
        page.locator('button[data-action="sequence-start"]').click()
        asked = page.locator("#confirm-message").inner_text()
        page.locator("#confirm-accept").click()
        page.wait_for_timeout(1200)
        faults = layout_faults(page)
        check("Preconditions: saved lights show both numbers; Dark/Flat/Bias skip every check and start",
              "about 53 min · 44 min of travel left" in lights and "Dark frames: not checked against the travel." in darks
              and "travel" not in asked and len(bodies) == 1 and "accept_warnings" not in bodies[0]
              and not sheet.is_visible() and "#image-running" in page.url and not faults,
              f"asked={asked!r} bodies={bodies} url={page.url} {'; '.join(faults)[:120]}")
    except Exception as exc:
        check("Fit in travel / preconditions", False, f"{str(exc)[:160]} — {shot(page, 'fit-in-travel')}")
    finally:
        page.remove_listener("request", record_sequence)

    # ---------------------------------------------------------------- 4. reconnect result
    try:
        detail = ("mount reconnected, but Ekos has not pushed time and site: tap Start Ekos again; "
                  "PHD2 was not reconnected (PHD2 is not running)")
        goto(page, "mount", "reconnect")
        page.wait_for_timeout(1200)
        rig(reconnect_result={"detail": detail, "tracking": "Off", "pulse_ready": False})
        page.locator('button[data-action="reconnect"]').click()
        result = page.locator(".reconnect-result")
        expect(result).to_be_visible(timeout=3000)
        page.wait_for_timeout(5000)                       # it is not a toast: it stays
        start = result.locator('button[data-action="ekos-start"]')
        faults = layout_faults(page, ".reconnect-result")
        check("Reconnect: the server's detail stays on the Mount screen verbatim, Start Ekos is the primary next button",
              result.is_visible() and detail in result.inner_text() and start.count() == 1
              and "btn2" not in (start.get_attribute("class") or "") and page.locator(".mount-down").count() == 0 and not faults,
              (result.inner_text()[:120] + " | " + "; ".join(faults))[:260])
        start.click()
        page.wait_for_timeout(1200)
        check("Reconnect: Start Ekos clears the reconnect note", page.locator(".reconnect-result").count() == 0)
        goto(page, "mount", "reconnect")
        page.wait_for_timeout(1200)
        page.locator('button[data-action="reconnect"]').click()
        result = page.locator(".reconnect-result")
        expect(result).to_be_visible(timeout=3000)
        check("Reconnect: a clean reconnect says so and does not push Start Ekos",
              "mount reconnected" in result.inner_text() and result.locator('button[data-action="ekos-start"]').count() == 0)
        result.locator('button[data-action="dismiss-reconnect-result"]').click()
        page.wait_for_timeout(300)
        check("Reconnect: OK dismisses the note", page.locator(".reconnect-result").count() == 0)
    except Exception as exc:
        check("Reconnect result", False, f"{str(exc)[:160]} — {shot(page, 'reconnect-result')}")

    # ---------------------------------------------------------------- alert kind indi_hung
    try:
        goto(page, "tonight", "default")
        page.wait_for_timeout(900)
        MockServer.post("/api/_test/alert", {"kind": "indi_hung", "level": "error",
                                             "message": "INDI is not answering: tap Restart KStars"})
        banner = page.locator("#alert-banner")
        expect(banner).to_be_visible(timeout=5000)
        check("Alert indi_hung: shown as a banner with its message", "INDI is not answering" in banner.inner_text(), banner.inner_text()[:120])
    except Exception as exc:
        check("Alert indi_hung", False, str(exc)[:180])


def run_restart_checks(page: Page) -> None:
    """Restart KStars: the button, its confirm and busy state, the hints, and the two refusals."""
    bodies = lambda: MockServer.get("/api/_test/restart_bodies")["bodies"]
    MockServer.start(start_ms=1500)          # a slow restart makes the busy window observable
    # ---- 1. the button behind a confirm; busy state locks Start/Stop/Restart; toast on success
    try:
        goto(page, "tonight", "default")
        page.wait_for_timeout(900)
        btn = page.locator('#screen button[data-action="ekos-restart"]')
        check("Restart KStars: button on Tonight (Ekos & PHD2 card)", btn.count() == 1 and btn.inner_text() == "Restart KStars")
        faults = layout_faults(page, "#screen button[data-action=ekos-restart]")
        check("Restart KStars: Tonight 390x844 layout (no hscroll, 44 px, clear of STOP)", not faults, "; ".join(faults)[:260])
        btn.click()
        page.wait_for_timeout(300)
        message = page.locator("#confirm-message").inner_text()
        check("Restart KStars: confirm text says what happens and how long",
              "Restart KStars?" in message and "About one minute" in message and not bodies(), message[:140])
        page.locator("#confirm-accept").click()
        page.wait_for_timeout(250)
        busy = page.locator('button[data-action="ekos-restart"]')
        check("Restart KStars: busy label while it runs", busy.is_disabled() and "Restarting KStars" in busy.inner_text(), busy.inner_text())
        page.wait_for_timeout(1800)
        check("Restart KStars: toast says KStars restarted", "KStars restarted" in page.locator("#toast").inner_text(),
              page.locator("#toast").inner_text())
        sent = bodies()
        check("Restart KStars: one POST with confirm true and no force",
              len(sent) == 1 and sent[0].get("confirm") is True and "force" not in sent[0], str(sent))
        check("Restart KStars: button back to normal after success",
              not page.locator('button[data-action="ekos-restart"]').is_disabled())
    except Exception as exc:
        check("Restart KStars: button/confirm/busy", False, f"{str(exc)[:160]} — {shot(page, 'restart-button')}")
    try:
        goto(page, "tonight", "default")
        page.wait_for_timeout(900)
        page.locator('#screen button[data-action="ekos-restart"]').click()
        page.locator("#confirm-message").wait_for()
        page.locator('#confirm-card button[value="cancel"], .confirm-actions button[value="cancel"]').first.click()
        page.wait_for_timeout(400)
        check("Restart KStars: Cancel in the confirm sends nothing", len(bodies()) == 0, str(bodies()))
    except Exception as exc:
        check("Restart KStars: confirm cancel", False, str(exc)[:180])
    # ---- 1b. Start/Stop/Restart disabled while restarting (Mount screen, INDI-hung reason)
    try:
        goto(page, "mount", "default")
        page.wait_for_timeout(900)
        rig(mount_reachable=False, mount_detail="INDI is not answering: tap Restart KStars")
        page.wait_for_timeout(900)
        faults = layout_faults(page, ".mount-down")
        check("Restart KStars: offered beside the INDI-hung reason on Mount, layout ok",
              page.locator('.mount-down button[data-action="ekos-restart"]').count() == 1 and not faults, "; ".join(faults)[:260])
        page.locator('.mount-down button[data-action="ekos-restart"]').click()
        page.locator("#confirm-accept").click()
        page.wait_for_timeout(250)
        states = page.evaluate("""() => ['ekos-start','ekos-stop','ekos-restart'].map(a =>
            [...document.querySelectorAll('#screen [data-action="'+a+'"]')].map(n => n.disabled))""")
        check("Restart KStars: every Start/Stop/Restart button on the screen disabled while it runs",
              len(states[2]) >= 1 and all(all(x) for x in states), str(states))
        page.wait_for_timeout(1800)
        check("Restart KStars: Mount screen back to live values after the restart",
              "Mount not connected" not in screen_text(page), screen_text(page)[:120])
    except Exception as exc:
        check("Restart KStars: Mount screen", False, f"{str(exc)[:160]} — {shot(page, 'restart-mount')}")
    # ---- 2. hints: Start Ekos error ending 'tap Restart KStars', and alert kinds
    try:
        goto(page, "tonight", "startfail")
        page.wait_for_timeout(700)
        rig(restart_mode="ok")
        hint = "Ekos exited during start (SIGABRT); try again in a moment"
        check("Restart hint: no stray hint without an error", page.locator(".error-box").count() == 0 and page.locator("#restart-hint").count() == 0)
        MockServer.post("/api/_test/rig", {"start_error": "KStars is not answering: tap Restart KStars"})
        page.locator('button[data-action="ekos-start"]').click()
        expect(page.locator(".error-box")).to_be_visible(timeout=5000)
        inbox = page.locator('.error-box button[data-action="ekos-restart"]')
        check("Restart hint: Start Ekos error ending 'tap Restart KStars' offers the button inside the message",
              inbox.count() == 1 and "tap Restart KStars" in page.locator(".error-box strong").inner_text(), hint)
        faults = layout_faults(page, ".error-box")
        check("Restart hint: error box layout", not faults, "; ".join(faults)[:260])
    except Exception as exc:
        check("Restart hint: Start Ekos error", False, f"{str(exc)[:160]} — {shot(page, 'restart-hint-error')}")
    for kind in ("indi_hung", "sequence_no_frame"):
        try:
            goto(page, "tonight", "default")
            page.wait_for_timeout(900)
            check(f"Restart hint ({kind}): none before the alert", page.locator("#restart-hint").count() == 0)
            MockServer.post("/api/_test/alert", {"kind": kind, "level": "error", "message": f"{kind} test message"})
            expect(page.locator("#restart-hint")).to_be_visible(timeout=5000)
            hint_btn = page.locator('#restart-hint button[data-action="ekos-restart"]')
            check(f"Restart hint ({kind}): message with Restart KStars right under it",
                  hint_btn.count() == 1 and f"{kind} test message" in page.locator("#restart-hint").inner_text())
            faults = layout_faults(page, "#restart-hint")
            check(f"Restart hint ({kind}): layout", not faults, "; ".join(faults)[:260])
            hint_btn.click()
            page.locator("#confirm-accept").click()
            page.wait_for_timeout(2300)
            check(f"Restart hint ({kind}): hidden after a successful restart", page.locator("#restart-hint").count() == 0)
        except Exception as exc:
            check(f"Restart hint ({kind})", False, f"{str(exc)[:160]} — {shot(page, 'restart-hint-alert')}")
    # ---- 3. refusals: Restart anyway / Cancel
    for mode, text in (("sequence_running", "sequence is running"), ("phd2_guiding", "PHD2 is guiding")):
        try:
            goto(page, "tonight", "default")
            page.wait_for_timeout(900)
            rig(restart_mode=mode)
            page.locator('#screen button[data-action="ekos-restart"]').click()
            page.locator("#confirm-accept").click()
            expect(page.locator("#restart-refusal")).to_be_visible(timeout=5000)
            card = page.locator("#restart-refusal")
            check(f"Restart refused ({mode}): server message verbatim with Restart anyway and Cancel",
                  text in card.inner_text() and card.locator("button").count() == 2
                  and card.locator('button[data-action="ekos-restart-anyway"]').inner_text() == "Restart anyway"
                  and card.locator('button[data-action="ekos-restart-cancel"]').inner_text() == "Cancel"
                  and page.locator(".error-box").count() == 0, card.inner_text()[:160])
            faults = layout_faults(page, "#restart-refusal")
            check(f"Restart refused ({mode}): layout", not faults, "; ".join(faults)[:260])
            card.locator('button[data-action="ekos-restart-cancel"]').click()
            page.wait_for_timeout(300)
            check(f"Restart refused ({mode}): Cancel closes the card and sends nothing more",
                  page.locator("#restart-refusal").count() == 0 and len(bodies()) == 1, str(bodies()))
            page.locator('#screen button[data-action="ekos-restart"]').click()
            page.locator("#confirm-accept").click()
            expect(page.locator("#restart-refusal")).to_be_visible(timeout=5000)
            page.locator('#restart-refusal button[data-action="ekos-restart-anyway"]').click()
            page.wait_for_timeout(250)
            busy = page.locator('#restart-refusal button[data-action="ekos-restart-anyway"]')
            check(f"Restart refused ({mode}): Restart anyway shows the busy state",
                  busy.count() == 1 and busy.is_disabled() and "Restarting KStars" in busy.inner_text())
            page.wait_for_timeout(1800)
            sent = bodies()
            check(f"Restart refused ({mode}): Restart anyway re-sends with force true",
                  len(sent) == 3 and sent[2].get("force") is True and sent[2].get("confirm") is True, str(sent))
            check(f"Restart refused ({mode}): card gone and toast shown after success",
                  page.locator("#restart-refusal").count() == 0 and "KStars restarted" in page.locator("#toast").inner_text())
        except Exception as exc:
            check(f"Restart refused ({mode})", False, f"{str(exc)[:160]} — {shot(page, 'restart-refused')}")
    # ---- (b) hard refusals: message only, no Restart anyway
    for mode, text in (("motion_busy", "platform is moving"), ("kstars_foreign", "outside the app")):
        try:
            goto(page, "tonight", "default")
            page.wait_for_timeout(900)
            rig(restart_mode=mode)
            before = len(bodies())
            page.locator('#screen button[data-action="ekos-restart"]').click()
            page.locator("#confirm-accept").click()
            expect(page.locator(".error-box")).to_be_visible(timeout=5000)
            check(f"Restart refused ({mode}): server message shown, no Restart anyway, no force sent",
                  text in page.locator(".error-box strong").inner_text()
                  and page.locator('[data-action="ekos-restart-anyway"]').count() == 0
                  and page.locator("#restart-refusal").count() == 0
                  and len(bodies()) == before + 1 and "force" not in bodies()[-1], page.locator(".error-box strong").inner_text())
        except Exception as exc:
            check(f"Restart refused ({mode})", False, f"{str(exc)[:160]} — {shot(page, 'restart-hard')}")
    # ---- travel prompt after the server's auto-stop: sheet, tone and card
    try:
        goto(page, "tonight", "travel")
        page.wait_for_timeout(900)
        try:
            expect(page.locator(".sheet-prompt")).to_have_count(1, timeout=4000)
            sheet_open = True
        except Exception:
            sheet_open = False
        check("Travel: sheet open before the auto-stop", sheet_open, screen_text(page)[:120])
        rig(travel_prompt={"opened_at": "2026-11-12T22:00:00Z", "deadline_at": "2026-11-12T22:03:00Z",
                           "answered": False, "answered_at": None, "auto_stopped": True},
            auto_stopped_at="2026-11-12T22:03:00Z")
        page.wait_for_timeout(900)
        check("Travel: sheet gone once the prompt is auto_stopped (answered still false)",
              page.locator(".sheet-prompt").count() == 0 and page.locator(".auto-stop").count() == 1)
        page.locator('button[data-action="dismiss-auto-stop"]').click()
        page.wait_for_timeout(400)
        check("Travel: auto-stop card dismissed", page.locator(".auto-stop").count() == 0)
        rig(auto_stopped_at="2026-11-12T22:40:00Z")
        page.wait_for_timeout(900)
        check("Travel: a second auto-stop shows the card again", page.locator(".auto-stop").count() == 1)
    except Exception as exc:
        check("Travel: auto-stop sheet/card", False, f"{str(exc)[:160]} — {shot(page, 'travel-autostop')}")
    MockServer.start()                       # default (fast) fake delays again


def run_tracking_lost_checks(page: Page) -> None:
    """The mount stops tracking by itself: fault box, strip chip, Image warning, tracking_lost alert."""
    MockServer.start()
    page.set_viewport_size({"width": 390, "height": 844})
    limit = "Under Pole Limit Exceeded"
    detail = f"the mount reports: {limit} \u2014 tracking is off"
    lost_limit = f"The mount stopped tracking: {limit}. Stars will trail. Rewind the platform, power-cycle the E4, then tap Start Ekos"
    lost_plain = "The mount stopped tracking: Tracking was switched off. Stars will trail. Tap Start Ekos"
    try:
        goto(page, "tonight", "default")
        page.wait_for_timeout(900)
        check("Tracking lost: healthy mount shows no fault box and no MOUNT chip",
              page.locator(".mount-fault").count() == 0 and page.locator("#mount-chip").count() == 0)
        rig(mount_error=limit)
        expect(page.locator("#screen .mount-fault")).to_be_visible(timeout=5000)
        box = page.locator("#screen .mount-fault")
        check("Tracking lost: Tonight shows the mount's sentence verbatim in the error box",
              detail in box.inner_text() and "error-box" in (box.get_attribute("class") or ""), box.inner_text()[:160])
        chip = page.locator("#mount-chip")
        check("Tracking lost: strip MOUNT chip in its error state", chip.count() == 1 and "fail" in (chip.get_attribute("class") or "")
              and chip.inner_text().strip() == "MOUNT")
        chips = page.locator(".status-strip .chip").all()
        tops = {round(c.bounding_box()["y"]) for c in chips}
        strip = bbox(page.locator(".status-strip"))
        check("Tracking lost: five chips on one row inside 390 px",
              len(chips) == 5 and len(tops) == 1 and all(c.bounding_box()["x"] + c.bounding_box()["width"] <= 390 for c in chips) and strip["width"] <= 390,
              str(tops))
        faults = layout_faults(page, ".mount-fault")
        check("Tracking lost: Tonight layout (no hscroll, 44 px, clear of STOP)", not faults, "; ".join(faults)[:260])
        goto(page, "mount", "mount")
        page.wait_for_timeout(600)
        rig(mount_error=limit)
        expect(page.locator("#screen .mount-fault")).to_be_visible(timeout=5000)
        text = screen_text(page)
        check("Tracking lost: Mount screen shows the fault, not a neutral 'Tracking off'",
              detail in text and "Tracking stopped" in text and "Tracking off" not in text, text[:200])
        faults = layout_faults(page, ".mount-fault")
        check("Tracking lost: Mount layout", not faults, "; ".join(faults)[:260])
        for screen in ("align-slew", "align-watch", "align-timelapse"):
            goto(page, screen, "default")
            page.wait_for_timeout(500)
            rig(mount_error=limit)
            page.wait_for_timeout(500)
            check(f"Tracking lost: {screen} shows the fault", page.locator("#screen .mount-fault").count() == 1)
    except Exception as exc:
        check("Tracking lost: fault display", False, f"{str(exc)[:160]} — {shot(page, 'tracking-lost-fault')}")
    # ---- Image screen: the trail warning while a sequence runs
    try:
        rig(mount_error=None)
        goto(page, "image-running", "default")
        page.wait_for_timeout(900)
        check("Tracking lost: no trail warning while the mount tracks", page.locator(".mount-trail").count() == 0)
        rig(mount_error=limit)
        expect(page.locator(".mount-trail")).to_be_visible(timeout=5000)
        trail = page.locator(".mount-trail")
        check("Tracking lost: Image says 'Mount is not tracking: frames will trail' with the detail",
              "Mount is not tracking: frames will trail" in trail.inner_text() and detail in trail.inner_text()
              and "Mount not connected" not in trail.inner_text(), trail.inner_text()[:160])
        faults = layout_faults(page, ".mount-trail")
        check("Tracking lost: Image layout", not faults, "; ".join(faults)[:260])
        rig(mount_error=None, capture_state="Idle", phd2_state="Stopped")
        page.wait_for_timeout(700)
        check("Tracking lost: no trail warning when nothing runs", page.locator(".mount-trail").count() == 0)
        rig(capture_state="Running", phd2_state="Guiding")
    except Exception as exc:
        check("Tracking lost: Image warning", False, f"{str(exc)[:160]} — {shot(page, 'tracking-lost-image')}")
    # ---- the tracking_lost alert: limit case (message only), plain case (Start Ekos)
    try:
        goto(page, "tonight", "default")
        page.wait_for_timeout(900)
        rig(mount_error=limit)
        MockServer.post("/api/_test/alert", {"kind": "tracking_lost", "level": "error", "message": lost_limit})
        expect(page.locator("#alert-banner")).to_be_visible(timeout=5000)
        check("Tracking lost alert: banner shows the message", "power-cycle the E4" in page.locator("#alert-banner").inner_text())
        check("Tracking lost alert: More tab unread dot", page.evaluate("() => !!document.querySelector('.tab.has-alerts, [data-screen=more].has-alerts, .has-alerts')"))
        expect(page.locator("#tracking-lost")).to_be_visible(timeout=5000)
        card = page.locator("#tracking-lost")
        reset = card.locator('button[data-action="reset-position"]')
        check("Tracking lost alert (limit): message on Tonight, Reset mount position offered first, no Start Ekos one-tap",
              lost_limit in card.inner_text() and reset.count() == 1 and reset.inner_text() == "Reset mount position"
              and card.locator('button[data-action="ekos-start"]').count() == 0, card.inner_text()[:160])
        faults = layout_faults(page, "#tracking-lost")
        check("Tracking lost alert (limit): layout", not faults, "; ".join(faults)[:260])
        goto(page, "mount", "default")
        page.wait_for_timeout(600)
        rig(mount_error=limit)
        MockServer.post("/api/_test/alert", {"kind": "tracking_lost", "level": "error", "message": lost_limit})
        page.wait_for_timeout(600)
        check("Tracking lost alert (limit): Mount shows the message with Reset mount position",
              page.locator("#tracking-lost").count() == 1
              and page.locator('#tracking-lost button[data-action="reset-position"]').count() == 1)
        goto(page, "monitor", "default")
        page.wait_for_timeout(600)
        MockServer.post("/api/_test/alert", {"kind": "tracking_lost", "level": "error", "message": lost_limit})
        page.wait_for_timeout(600)
        check("Tracking lost alert: listed on Monitor", lost_limit in screen_text(page), screen_text(page)[:200])
        goto(page, "tonight", "default")
        page.wait_for_timeout(900)
        rig(mount_error="Tracking was switched off")
        MockServer.post("/api/_test/alert", {"kind": "tracking_lost", "level": "error", "message": lost_plain})
        expect(page.locator("#tracking-lost")).to_contain_text("Tap Start Ekos", timeout=5000)
        btn = page.locator('#tracking-lost button[data-action="ekos-start"]')
        check("Tracking lost alert (plain): Start Ekos button under the message",
              btn.count() == 1 and btn.inner_text() == "Start Ekos")
        faults = layout_faults(page, "#tracking-lost")
        check("Tracking lost alert (plain): layout", not faults, "; ".join(faults)[:260])
        goto(page, "mount", "default")
        page.wait_for_timeout(600)
        rig(mount_error="Tracking was switched off")
        MockServer.post("/api/_test/alert", {"kind": "tracking_lost", "level": "error", "message": lost_plain})
        page.wait_for_timeout(600)
        check("Tracking lost alert (plain): Start Ekos also on Mount",
              page.locator('#tracking-lost button[data-action="ekos-start"]').count() == 1)
        page.locator('#tracking-lost button[data-action="ekos-start"]').click()
        page.wait_for_timeout(1500)
        check("Tracking lost alert (plain): Start Ekos clears the fault and the card",
              page.locator("#tracking-lost").count() == 0 and page.locator(".mount-fault").count() == 0
              and page.locator("#mount-chip").count() == 0)
    except Exception as exc:
        check("Tracking lost: alert", False, f"{str(exc)[:160]} — {shot(page, 'tracking-lost-alert')}")


def run_usb_dead_checks(page: Page) -> None:
    """H12: every USB device gone. The reboot card leads, Restart KStars/Reconnect are not offered."""
    MockServer.start()
    page.set_viewport_size({"width": 390, "height": 844})
    usb_detail = "every USB device is gone (the Pi's USB controller stopped): reboot the Pi"
    usb_alert = ("Every USB device has dropped off the Pi: the cameras, the mount and the SSD are gone. "
                 "The Pi's USB controller has stopped and only a reboot brings it back (Restart KStars "
                 "cannot). Tap Shut down (pull the power if the Pi does not switch off), check that the "
                 "USB hub has its own power, then power on and start again.")
    try:
        goto(page, "tonight", "default")
        page.wait_for_timeout(900)
        check("USB dead: no reboot card on a healthy rig", page.locator("#usb-dead").count() == 0)
        rig(usb_dead=True, mount_reachable=False, mount_detail=usb_detail)
        MockServer.post("/api/_test/alert", {"kind": "usb_dead", "level": "error", "message": usb_alert})
        expect(page.locator("#usb-dead")).to_be_visible(timeout=5000)
        card = page.locator("#usb-dead")
        check("USB dead: the card names the cure and quotes the alert",
              "reboot the Pi" in card.inner_text() and "Every USB device has dropped off the Pi" in card.inner_text(),
              card.inner_text()[:160])
        first = page.evaluate("() => document.querySelector('#screen').firstElementChild?.id || ''")
        check("USB dead: the card is the first thing on the screen", first == "usb-dead", first)
        check("USB dead: Shut down the Pi button leads to End of night",
              card.locator('button[data-action="nav"][data-screen="end"]').count() == 1)
        check("USB dead: no Restart KStars anywhere on Tonight, no restart hint",
              page.locator('#screen [data-action="ekos-restart"]').count() == 0 and page.locator("#restart-hint").count() == 0,
              str(page.locator('#screen [data-action="ekos-restart"]').count()))
        check("USB dead: the mount reason says reboot", usb_detail in screen_text(page))
        faults = layout_faults(page, "#usb-dead")
        check("USB dead: Tonight layout (no hscroll, 44 px, clear of STOP)", not faults, "; ".join(faults)[:260])
        # an indi_hung alert after it must not bring the Restart KStars hint back
        MockServer.post("/api/_test/alert", {"kind": "indi_hung", "level": "error",
                                             "message": "INDI is not answering: tap Restart KStars"})
        page.wait_for_timeout(900)
        check("USB dead: a later indi_hung alert shows no Restart KStars hint",
              page.locator("#restart-hint").count() == 0 and page.locator('#screen [data-action="ekos-restart"]').count() == 0)
    except Exception as exc:
        check("USB dead: Tonight", False, f"{str(exc)[:160]} — {shot(page, 'usb-dead-tonight')}")
    try:
        goto(page, "mount", "default")
        page.wait_for_timeout(700)
        rig(usb_dead=True, mount_reachable=False, mount_detail=usb_detail)
        expect(page.locator("#usb-dead")).to_be_visible(timeout=5000)
        down = page.locator(".mount-down")
        check("USB dead: Mount shows the reboot reason with no Restart KStars or Reconnect button",
              down.count() == 1 and usb_detail in down.inner_text()
              and down.locator('[data-action="ekos-restart"]').count() == 0
              and down.locator('[data-action="reconnect"]').count() == 0, down.inner_text()[:160])
        faults = layout_faults(page, "#usb-dead")
        check("USB dead: Mount layout", not faults, "; ".join(faults)[:260])
        page.locator('#usb-dead button[data-screen="end"]').click()
        page.wait_for_timeout(500)
        check("USB dead: the button opens End of night, where the card has no button of its own",
              "Shut down Pi" in screen_text(page) and page.locator('#usb-dead button').count() == 0,
              screen_text(page)[:160])
        rig(usb_dead=False, mount_reachable=True, mount_detail=None)
        page.wait_for_timeout(900)
        check("USB dead: the card goes away when the devices are back", page.locator("#usb-dead").count() == 0)
    except Exception as exc:
        check("USB dead: Mount/End", False, f"{str(exc)[:160]} — {shot(page, 'usb-dead-mount')}")
    try:
        # a Restart KStars tapped anyway (the button reached before the status said dead) is refused
        goto(page, "tonight", "default")
        page.wait_for_timeout(900)
        page.locator('#screen button[data-action="ekos-restart"]').first.click()
        rig(usb_dead=True)
        page.locator("#confirm-accept").click()
        expect(page.locator("#restart-refusal")).to_be_visible(timeout=5000)
        check("USB dead: Restart KStars answered 409 usb_dead shows the reboot reason with Restart anyway",
              "reboot the Pi" in page.locator("#restart-refusal").inner_text()
              and page.locator('#restart-refusal [data-action="ekos-restart-anyway"]').count() == 1,
              page.locator("#restart-refusal").inner_text()[:160])
        rig(usb_dead=False)
        page.locator('#restart-refusal [data-action="ekos-restart-cancel"]').click()
    except Exception as exc:
        check("USB dead: restart refusal", False, f"{str(exc)[:160]} — {shot(page, 'usb-dead-restart')}")
    try:
        # the storage chip while the free-space probe is stuck on a hung disk
        goto(page, "tonight", "default")
        page.wait_for_timeout(900)
        chip = page.locator("#storage-chip")
        check("Storage chip: a normal reading shows GB, not 'disk?'", "disk?" not in chip.inner_text(), chip.inner_text())
        rig(storage_stale=True)
        page.wait_for_timeout(900)
        check("Storage chip: a stale reading (hung disk) says 'disk?' in the warn style",
              chip.inner_text().strip() == "disk?" and "warn" in (chip.get_attribute("class") or ""), chip.inner_text())
        rig(storage_stale=False)
        page.wait_for_timeout(900)
        check("Storage chip: back to GB once the probe answers", "GB" in chip.inner_text(), chip.inner_text())
    except Exception as exc:
        check("Storage chip", False, str(exc)[:180])


def run_gps_site_checks(page: Page) -> None:
    """GPS/night site (frozen contract): the shared Site row on the Align screens and the Tonight line."""
    page.set_viewport_size({"width": 390, "height": 844})

    # ---------------------------------------------------------- default site + a 3D fix to offer
    try:
        goto(page, "align-slew", "slew")
        page.wait_for_timeout(1200)
        row = page.locator(".site-row")
        expect(row).to_be_visible(timeout=4000)
        value = row.locator(".site-value").inner_text()
        gps_btn = page.locator('button[data-action="site-gps"]')
        default_btn = page.locator('button[data-action="site-default"]')
        check("Align Site row: default site, Use current location enabled with a 3D fix, Use default disabled",
              "Balcony (default)" in value and gps_btn.is_enabled() and default_btn.is_disabled()
              and row.locator(".site-note").count() == 0,
              f"value={value!r} gps_enabled={gps_btn.is_enabled()} default_disabled={default_btn.is_disabled()}")
    except Exception as exc:
        check("Align Site row: default site, Use current location enabled with a 3D fix, Use default disabled",
              False, str(exc)[:180])

    # ---------------------------------------------------------- no fix: disabled + the reason
    try:
        rig(gps="no_fix")
        page.wait_for_timeout(1000)
        gps_btn = page.locator('button[data-action="site-gps"]')
        expect(gps_btn).to_be_disabled(timeout=4000)
        note = page.locator(".site-row .site-note").inner_text()
        check("Align Site row: no fix disables Use current location and shows the gpsd reason",
              "No GPS fix yet (3 satellites seen)" in note, f"note={note!r}")
    except Exception as exc:
        check("Align Site row: no fix disables Use current location and shows the gpsd reason", False, str(exc)[:180])

    # ---------------------------------------------------------- 3D fix: tap stores the site
    try:
        rig(gps="3d")
        page.wait_for_timeout(1000)
        gps_btn = page.locator('button[data-action="site-gps"]')
        expect(gps_btn).to_be_enabled(timeout=4000)
        gps_btn.click()
        page.wait_for_timeout(900)
        value = page.locator(".site-row .site-value").inner_text()
        posts = MockServer.get("/api/_test/site_posts").get("posts", [])
        check("Align Site row: Use current location POSTs /api/site {source: gps} and shows the GPS site",
              "GPS 46.12° N, 74.90° W, 250 m" in value and {"source": "gps"} in posts,
              f"value={value!r} posts={posts}")
    except Exception as exc:
        check("Align Site row: Use current location POSTs /api/site {source: gps} and shows the GPS site",
              False, str(exc)[:180])

    # ---------------------------------------------------------- Use default clears it
    try:
        default_btn = page.locator('button[data-action="site-default"]')
        expect(default_btn).to_be_enabled(timeout=4000)
        default_btn.click()
        page.wait_for_timeout(900)
        value = page.locator(".site-row .site-value").inner_text()
        check("Align Site row: Use default clears the GPS site",
              "Balcony (default)" in value, f"value={value!r}")
    except Exception as exc:
        check("Align Site row: Use default clears the GPS site", False, str(exc)[:180])

    # ---------------------------------------------------------- Tonight: one-line GPS status
    try:
        goto(page, "tonight", "auto")
        page.wait_for_timeout(1200)
        line = page.locator(".gps-line").inner_text()
        check("Tonight: one-line GPS status shows the fix type and satellites",
              "3D fix" in line and "7 satellites used" in line, f"line={line!r}")
    except Exception as exc:
        check("Tonight: one-line GPS status shows the fix type and satellites", False, str(exc)[:180])

    # ---------------------------------------------------------- an auto-adopted site (owner request)
    try:
        goto(page, "align-slew", "slew")
        page.wait_for_timeout(800)
        rig(site="auto")
        page.wait_for_timeout(1000)
        value = page.locator(".site-row .site-value").inner_text()
        check("Align Site row: an auto-adopted site says GPS (auto)",
              value.startswith("GPS (auto) 46.12° N, 74.90° W, 250 m"), f"value={value!r}")
    except Exception as exc:
        check("Align Site row: an auto-adopted site says GPS (auto)", False, str(exc)[:180])

    # ---------------------------------------------------------- Tonight says the site follows GPS
    try:
        goto(page, "tonight", "auto")
        page.wait_for_timeout(800)
        rig(site="auto")
        page.wait_for_timeout(1000)
        line = page.locator(".gps-line").inner_text()
        check("Tonight: the GPS line says the site follows GPS automatically",
              "site follows GPS automatically" in line, f"line={line!r}")
    except Exception as exc:
        check("Tonight: the GPS line says the site follows GPS automatically", False, str(exc)[:180])

    # ---------------------------------------------------------- the new row's 390x844 layout
    try:
        goto(page, "align-slew", "slew")
        page.wait_for_timeout(1200)
        expect(page.locator(".site-row")).to_be_visible(timeout=4000)
        faults = layout_faults(page, extra=".site-row")
        check("Align Site row: 390x844 layout (no h-scroll, 44 px targets)", not faults, "; ".join(faults)[:260])
    except Exception as exc:
        check("Align Site row: 390x844 layout (no h-scroll, 44 px targets)", False, str(exc)[:180])


def run_night_checklist_checks(page: Page) -> None:
    """The ordered checklist through a full night, against the `night` scenario (spec Part 3.6)."""
    page.set_viewport_size({"width": 390, "height": 844})
    try:
        goto(page, "tonight", "night")
        page.wait_for_timeout(1200)
        order = [page.locator("[data-night-step]").nth(i).get_attribute("data-night-step")
                 for i in range(page.locator("[data-night-step]").count())]
        check("Night: the checklist lists the Part 1 steps in order",
              order == ["clock", "preflight", "ekos", "site", "focus", "alignment", "travel", "position", "guiding", "ready"],
              str(order))
        ready = page.locator("#night-ready")
        check("Night: the clock is automatic (Done, no Set from phone) and the line says Next: Preflight",
              "Next: Preflight" in ready.inner_text()
              and page.locator('[data-night-step="clock"] .night-state').inner_text() == "Done"
              and page.locator('[data-night-step="clock"] button[data-action="clock"]').count() == 0,
              ready.inner_text())
        faults = layout_faults(page)
        check("Night: Tonight 390x844 layout (no h-scroll, 44 px targets)", not faults, "; ".join(faults)[:260])
        # Usability pass 2026-11-19: one Next, the next row's button filled and the others outlined.
        labels = page.locator("[data-night-step] .night-state").all_inner_texts()
        check("Night (U1): only one row says Next; later open steps say To do",
              labels.count("Next") == 1 and "To do" in labels
              and page.locator('[data-night-step="preflight"] .night-state').inner_text() == "Next", str(labels))
        check("Night (U2): the next row is outlined and its button filled; Platform is at START is outlined",
              "night-next" in (page.locator('[data-night-step="preflight"]').get_attribute("class") or "")
              and "btn2" not in (page.locator('[data-night-step="preflight"] button[data-action="preflight"]').get_attribute("class") or "")
              and "btn2" in (page.locator('[data-night-step="travel"] button[data-action="travel-reset"]').get_attribute("class") or ""))
        check("Night (U6): no Restart KStars before Ekos is started",
              page.locator('[data-night-step="ekos"] button[data-action="ekos-restart"]').count() == 0)
        page.locator("#screen").evaluate("el => { el.scrollTop = el.scrollHeight; }")
        page.locator('#night-ready[data-action="night-next"]').click()
        page.wait_for_timeout(900)
        box = page.locator('[data-night-step="preflight"]').bounding_box()
        check("Night (U4): tapping Next scrolls its row into view",
              box is not None and 47 <= box["y"] <= 844 - 84 - box["height"] / 2, str(box))

        # 2. Preflight.
        page.locator('[data-night-step="preflight"] button[data-action="preflight"]').click()
        expect(page.locator('[data-night-step="preflight"] .night-state')).to_contain_text("Done", timeout=8000)
        check("Night: Run preflight marks step 2 done; the line says Next: Ekos & PHD2",
              "Next: Ekos & PHD2" in page.locator("#night-ready").inner_text(),
              page.locator("#night-ready").inner_text())
        fold = page.locator('[data-night-step="preflight"] details.preflight-fold')
        check("Night (U5): a run without FAIL folds its WARN list",
              fold.count() == 1 and fold.get_attribute("open") is None and "WARN to read" in fold.inner_text())

        # 3. Start Ekos (the mount comes up tracking, the camera connects).
        page.locator('[data-night-step="ekos"] button[data-action="ekos-start"]').click()
        expect(page.locator('[data-night-step="ekos"] .night-state')).to_contain_text("Done", timeout=8000)
        check("Night: Start Ekos marks step 3 done and the line says Next: Focus",
              "Next: Focus" in page.locator("#night-ready").inner_text()
              and "mount ✓ camera ✓" in page.locator('[data-night-step="ekos"]').inner_text(),
              page.locator('[data-night-step="ekos"]').inner_text()[:140])

        # 5 + 9. Focus: the row opens Focus; the first measured frame flips the row.
        page.locator('[data-night-step="focus"] button[data-action="focus-live"]').click()
        expect(page.locator('button[data-action="live-stop"]')).to_contain_text("Stop live view", timeout=6000)
        check("Night: Start live view on the Focus row opens Focus and starts live view (U7)", "#focus" in page.url, page.url)
        page.wait_for_timeout(2500)          # frames arrive; the mock records tonight's best HFR
        page.locator('.tab[data-tab="tonight"]').click()
        expect(page.locator('[data-night-step="focus"] .night-state')).to_contain_text("Done", timeout=9000)
        check("Night: a measured frame marks Focus done with tonight's best", 
              "best 2.30 px" in page.locator('[data-night-step="focus"]').inner_text(),
              page.locator('[data-night-step="focus"]').inner_text()[:120])

        # 6. Polar alignment: the row opens Align; a cycle result flips it.
        page.locator('[data-night-step="alignment"] button[data-action="nav"]').click()
        page.wait_for_timeout(800)
        check("Night: Open Align opens the Align screen", "#align-slew" in page.url, page.url)
        rig(night_alignment={"pole_error_deg": 0.12, "advice": "aligned", "at": "2026-11-18T21:52:00Z"})
        page.locator('.tab[data-tab="tonight"]').click()
        expect(page.locator('[data-night-step="alignment"] .night-state')).to_contain_text("Done", timeout=6000)
        check("Night: an alignment result marks step 6 done",
              "pole error 0.12 deg" in page.locator('[data-night-step="alignment"]').inner_text())

        # 7. Platform at START.
        page.locator('[data-night-step="travel"] button[data-action="travel-reset"]').click()
        page.locator("#confirm-accept").click()
        expect(page.locator('[data-night-step="travel"] .night-state')).to_contain_text("Done", timeout=6000)
        check("Night: Platform is at START marks step 7 done with the minutes and the mount basis",
              "min left" in page.locator('[data-night-step="travel"]').inner_text()
              and "from the mount" in page.locator('[data-night-step="travel"]').inner_text(),
              page.locator('[data-night-step="travel"]').inner_text()[:140])

        # 8. Where am I + Sync Ekos.
        page.locator('[data-night-step="position"] button[data-action="whereami"]').click()
        expect(page.locator('button[data-action="sync-ekos"]')).to_be_visible(timeout=8000)
        page.locator('button[data-action="sync-ekos"]').click()
        page.locator("#confirm-accept").click()
        page.wait_for_timeout(900)
        check("Night (U14): a Sync Ekos started from Tonight returns to Tonight", "#tonight" in page.url, page.url)
        page.locator('.tab[data-tab="tonight"]').click()
        expect(page.locator('[data-night-step="position"] .night-state')).to_contain_text("Done", timeout=8000)
        check("Night: solve + Sync Ekos marks step 8 done",
              "synced since the mount connected" in page.locator('[data-night-step="position"]').inner_text())

        # 10. Guiding: Start PHD2, then Guide (settled).
        page.locator('[data-night-step="guiding"] button[data-action="phd2-start"]').click()
        expect(page.locator('[data-night-step="guiding"] button[data-action="phd2-guide"]')).to_be_visible(timeout=8000)
        page.locator('[data-night-step="guiding"] button[data-action="phd2-guide"]').click()
        expect(page.locator('[data-night-step="guiding"] .night-state')).to_contain_text("Done", timeout=8000)
        check("Night: Start PHD2 then Guide marks step 10 done with the settle line",
              "settled (0.6 px)" in page.locator('[data-night-step="guiding"]').inner_text(),
              page.locator('[data-night-step="guiding"]').inner_text()[:120])

        check("Night: every step done shows Ready to image",
              page.locator("#night-ready").inner_text().strip() == "Ready to image"
              and page.locator('[data-night-step="ready"] .night-state').inner_text() == "Ready",
              page.locator("#night-ready").inner_text())
        page.locator('[data-night-step="ready"] button[data-action="nav"]').click()
        page.wait_for_timeout(700)
        check("Night: Open Image opens the Image screen", "#image-running" in page.url, page.url)
    except Exception as exc:
        check("Night: checklist walk", False, f"{str(exc)[:160]} — {shot(page, 'night-checklist')}")


def run_mount_tracking_checks(page: Page) -> None:
    """Tracking On/Off and Reset mount position (spec 3.6): reasons, confirms, the limit case."""
    page.set_viewport_size({"width": 390, "height": 844})
    limit = "Under Pole Limit Exceeded"
    try:
        goto(page, "mount", "default")
        page.wait_for_timeout(1000)
        rig(phd2_state="Stopped", capture_state="Idle")
        page.wait_for_timeout(1000)
        row = page.locator(".mount-tracking")
        check("Tracking: the Mount screen shows state plus On/Off (Off enabled, On greyed while tracking)",
              row.count() == 1 and "Tracking on" in row.inner_text()
              and row.locator('button[data-action="tracking-off"]').is_enabled()
              and row.locator('button[data-action="tracking-on"]').is_disabled(),
              row.inner_text()[:120])
        row.locator('button[data-action="tracking-off"]').click()
        expect(page.locator("#confirm-dialog")).to_be_visible(timeout=3000)
        text = page.locator("#confirm-message").inner_text()
        check("Tracking: Off asks first (stars will trail)", "stars will trail" in text, text[:120])
        page.locator("#confirm-accept").click()
        page.wait_for_timeout(1500)
        bodies = MockServer.get("/api/_test/mount_bodies")["bodies"]
        check("Tracking: Off POSTs {on:false}, reads back off, and On comes alive",
              bodies and bodies[-1] == {"on": False} and "Tracking off" in row.inner_text()
              and row.locator('button[data-action="tracking-on"]').is_enabled(), f"bodies={bodies}")
        row.locator('button[data-action="tracking-on"]').click()
        page.wait_for_timeout(1500)
        bodies = MockServer.get("/api/_test/mount_bodies")["bodies"]
        check("Tracking: On POSTs {on:true} and reads back on",
              bodies[-1] == {"on": True} and "Tracking on" in row.inner_text(), f"bodies={bodies} row={row.inner_text()[:80]}")

        # The reasons the server refuses Off for: shown on the disabled button before the tap.
        rig(phd2_state="Guiding")
        page.wait_for_timeout(1200)
        check("Tracking: Off is disabled with 'stop guiding first' while PHD2 guides",
              row.locator('button[data-action="tracking-off"]').is_disabled() and "stop guiding first" in row.inner_text(),
              row.inner_text()[:120])
        rig(phd2_state="Stopped", capture_state="Running")
        page.wait_for_timeout(1200)
        check("Tracking: Off is disabled with the sequence reason while a sequence runs",
              row.locator('button[data-action="tracking-off"]').is_disabled() and "stop it first" in row.inner_text(),
              row.inner_text()[:120])
        status_code, body = MockServer.post("/api/mount/tracking", {"on": False})
        check("Tracking: the server refuses Off while a sequence runs (409 sequence_running)",
              status_code == 409 and body["error"]["code"] == "sequence_running", f"{status_code} {body}")

        # On with a mount error passes the error through; Reset mount position clears the count.
        rig(phd2_state="Stopped", capture_state="Idle", mount_error=limit, position_sync=None)
        page.wait_for_timeout(1200)
        row.locator('button[data-action="tracking-on"]').click()
        page.wait_for_timeout(1500)
        toast = page.locator("#toast").inner_text()
        check("Tracking: On with a mount error answers 200 tracking:false and the detail is shown",
              "did not turn tracking on" in toast and limit in toast, toast)
        fault = page.locator(".mount-fault")
        reset = fault.locator('button[data-action="reset-position"]')
        check("Reset mount position: offered prominently under the Under Pole Limit Exceeded fault",
              fault.count() == 1 and reset.count() == 1 and reset.inner_text() == "Reset mount position",
              fault.inner_text()[:140])
        reset.click()
        expect(page.locator("#confirm-dialog")).to_be_visible(timeout=3000)
        text = page.locator("#confirm-message").inner_text()
        check("Reset mount position: the confirm carries the trade-off (approximate until Sync Ekos)",
              "power-cycling the E4" in text and "Sync Ekos" in text and "approximate" in text, text[:180])
        page.locator("#confirm-accept").click()
        page.wait_for_timeout(1800)
        bodies = MockServer.get("/api/_test/mount_bodies")["bodies"]
        check("Reset mount position: POSTs, answers with the meridian detail, clears the fault, tracking on",
              bodies and bodies[-1] == {} and page.locator(".mount-fault").count() == 0
              and "Tracking on" in row.inner_text()
              and "position reset to the meridian" in page.locator("#toast").inner_text(),
              f"bodies={bodies} toast={page.locator('#toast').inner_text()!r}")
        position = MockServer.get("/api/status")["mount"]["position"]
        night_position = MockServer.get("/api/status")["night"]["position"]
        check("Reset mount position: a reset, not a sync — night.position stays unsynced",
              position["synced"] is False and night_position["state"] == "todo"
              and "not synced" in (position["reason"] or ""), f"{position} {night_position}")
    except Exception as exc:
        check("Tracking / reset mount position", False, f"{str(exc)[:160]} — {shot(page, 'mount-tracking')}")


def run_guide_settle_checks(page: Page) -> None:
    """The settle line and Recalibrate (spec 3.4): server sentence, confirm, recalibrate body."""
    page.set_viewport_size({"width": 390, "height": 844})
    try:
        goto(page, "guide", "default")
        page.wait_for_timeout(1000)
        settle = page.locator("#guide-settle")
        check("Guide: the settle line shows the server's sentence", settle.count() == 1 and "settled (0.6 px)" in settle.inner_text(),
              settle.inner_text()[:100])
        rig(settle={"state": "failed", "detail": "settle failed: star lost", "rms_px": None})
        expect(settle).to_contain_text("settle failed: star lost", timeout=6000)
        check("Guide: a failed settle shows PHD2's reason", True)
        page.locator('button[data-action="phd2-recalibrate"]').click()
        expect(page.locator("#confirm-dialog")).to_be_visible(timeout=3000)
        text = page.locator("#confirm-message").inner_text()
        page.locator("#confirm-accept").click()
        page.wait_for_timeout(1500)
        guides = MockServer.get("/api/_test/guide_bodies")["bodies"]
        check("Guide: Recalibrate asks first (moving the Dob / guide camera) and POSTs {recalibrate:true}",
              "moving the Dob" in text and guides and guides[-1] == {"recalibrate": True}, f"guides={guides}")
        check("Guide: after Recalibrate the settle says settling", "settling" in settle.inner_text(), settle.inner_text()[:80])
        rig(settle={"state": "settled", "detail": "settled (0.6 px)", "rms_px": 0.6})
        expect(settle).to_contain_text("settled (0.6 px)", timeout=6000)
        check("Guide: SettleDone reads back as settled (0.6 px)", True)
        goto(page, "tonight", "default")
        page.wait_for_timeout(1000)
        check("Guide: the checklist's Guiding row shows the same settle sentence",
              "settled (0.6 px)" in page.locator('[data-night-step="guiding"]').inner_text(),
              page.locator('[data-night-step="guiding"]').inner_text()[:120])
    except Exception as exc:
        check("Guide: settle / recalibrate", False, f"{str(exc)[:160]} — {shot(page, 'guide-settle')}")


def run_framing_target_checks(page: Page) -> None:
    """The framing-target mismatch line and Use <target> (spec 3.5)."""
    try:
        goto(page, "image-saved", "default")
        page.wait_for_timeout(1000)
        MockServer.post("/api/whereami/target", {"name": "M42"})
        line = page.locator("#framing-target")
        expect(line).to_be_visible(timeout=7000)
        text = line.inner_text()
        check("Framing target: a mismatch says both names and offers Use <target>",
              "Framing target is M42" in text and "the sequence target is M57" in text
              and line.locator('button[data-action="use-target"]').inner_text() == "Use M57", text[:140])
        line.locator('button[data-action="use-target"]').click()
        page.wait_for_timeout(2000)
        check("Framing target: Use M57 posts the name and the row clears",
              page.locator("#framing-target").count() == 0
              and MockServer.get("/api/status")["whereami"]["target"]["name"] == "M57")
    except Exception as exc:
        check("Framing target: mismatch line", False, f"{str(exc)[:160]} — {shot(page, 'framing-target')}")


def run_night_open_checks(page: Page) -> None:
    """Usability pass 2026-11-19: New sequence lists the open Tonight steps before Start (U13), and
    the precondition sheet names items in words with a way back to Tonight (U12)."""
    try:
        goto(page, "image-setup", "night")
        page.wait_for_timeout(1200)
        card = page.locator("#night-open")
        text = card.inner_text() if card.count() else ""
        check("Night open (U13): New sequence lists the steps not done tonight with Open Tonight",
              card.count() == 1 and "Preflight" in text and "Position sync" in text
              and card.locator('button[data-screen="tonight"]').count() == 1, text[:160])
        page.locator('button[data-action="sequence-start"]').click()
        page.locator("#confirm-accept").click()
        sheet = page.locator("#sheet-dialog")
        expect(sheet).to_be_visible(timeout=4000)
        body = page.locator("#sheet-body").inner_text()
        check("Night open (U12): the sheet names items in words, not codes, and offers Fix on Tonight",
              "Position not synced" in body and "position_not_synced" not in body
              and page.locator('#sheet-body button[data-action="preconditions-tonight"]').count() == 1, body[:200])
        page.locator('#sheet-body button[data-action="preconditions-tonight"]').click()
        page.wait_for_timeout(700)
        check("Night open (U12): Fix on Tonight closes the sheet and opens Tonight",
              not sheet.is_visible() and "#tonight" in page.url, page.url)
    except Exception as exc:
        check("Night open: card and sheet", False, f"{str(exc)[:160]} — {shot(page, 'night-open')}")


def run_focus_exposure_checks(page: Page) -> None:
    """Owner request 2026-11-19: exposure/gain/offset on a touch screen — a ladder and presets for the
    exposure, hold-to-repeat for gain/offset, and one settings POST after a run of taps."""
    bodies: list[dict] = []

    def record(request) -> None:
        if request.method == "POST" and "/api/liveview/settings" in request.url:
            bodies.append(json.loads(request.post_data or "{}"))

    page.on("request", record)
    try:
        goto(page, "focus", "focus")
        page.wait_for_timeout(1500)
        expect(page.locator('button[data-action="live-stop"]')).to_contain_text("Stop live view", timeout=6000)
        plus = page.locator('button[data-action="live-setting"][data-key="exposure"][data-dir="1"]')
        plus.click()
        plus.click()
        shown = page.locator("#live-exposure").inner_text()
        check("Focus exposure: + walks the ladder (0.5 -> 0.7 -> 1 s) and shows it at once",
              shown == "1 s" and page.locator('button[data-action="live-exposure"][data-value="1"]').get_attribute("aria-pressed") == "true",
              shown)
        page.wait_for_timeout(1500)
        check("Focus exposure: two taps send one settings POST with the final value",
              len(bodies) == 1 and bodies[0].get("exposure_s") == 1, str(bodies))
        page.locator('button[data-action="live-exposure"][data-value="0.2"]').click()
        page.wait_for_timeout(1500)
        check("Focus exposure: a preset sets it in one tap",
              page.locator("#live-exposure").inner_text() == "0.2 s" and bodies[-1].get("exposure_s") == 0.2, str(bodies[-1:]))
        bodies.clear()
        page.evaluate("""async () => {
            const b = document.querySelector('[data-action="live-setting"][data-key="gain"][data-delta="-10"]');
            b.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, pointerId: 7}));
            await new Promise(r => setTimeout(r, 800));
            document.dispatchEvent(new PointerEvent('pointerup', {bubbles: true, pointerId: 7}));
            b.click();
        }""")
        gain = int(page.locator("#live-gain").inner_text())
        page.wait_for_timeout(600)
        still = int(page.locator("#live-gain").inner_text())
        page.wait_for_timeout(1200)
        note = page.locator("#camera-note").inner_text()
        check("Focus gain: holding - repeats, stops on release, and the click after it adds nothing",
              gain <= 240 and still == gain and len(bodies) == 1 and bodies[0].get("gain") == gain, f"gain={gain} still={still} bodies={bodies}")
        check("Focus gain: below 255 says to use 260 and offers the one-tap reset",
              "use 260" in note and page.locator('button[data-action="live-defaults"]').count() == 1, note[:120])
        page.locator('button[data-action="live-defaults"]').click()
        page.wait_for_timeout(1500)
        check("Focus gain: the reset puts gain 260 / offset 10 back",
              page.locator("#live-gain").inner_text() == "260" and bodies[-1].get("gain") == 260 and bodies[-1].get("offset") == 10, str(bodies[-1:]))
        faults = layout_faults(page)
        check("Focus exposure: 390x844 layout (no h-scroll, 44 px targets)", not faults, "; ".join(faults)[:260])
    except Exception as exc:
        check("Focus exposure controls", False, f"{str(exc)[:160]} — {shot(page, 'focus-exposure')}")
    finally:
        page.remove_listener("request", record)


def run_help_guide_checks(page: Page) -> None:
    """Help: the rewritten start-of-night guide renders offline, with sections 3/7/8/12."""
    try:
        page.route("**/api/**", lambda route: route.abort())   # the guide is served by the Pi, not the API
        goto(page, "help", "auto")
        page.wait_for_timeout(1600)
        content = page.locator(".help-content")
        expect(content).to_contain_text("Start of night, step by step", timeout=5000)
        text = content.inner_text()
        lowered = text.lower()
        check("Help: section 3 is the ordered start-of-night guide and the clock is automatic",
              "no clock battery" not in lowered and "Platform at START" in text
              and "Sync Ekos" in text and "Ready to image" in text, text[:80])
        codes = ["mount_unreachable", "not_tracking", "mount_error", "position_not_synced",
                 "travel_not_reset", "exceeds_travel", "not_guiding", "no_alignment_tonight"]
        check("Help: sections 7/8/12 carry Reset mount position, Recalibrate/settled and every warning code",
              "Reset mount position" in text and "Recalibrate" in text and "settled" in lowered
              and all(code in text for code in codes),
              str([code for code in codes if code not in text]))
        page.unroute("**/api/**")
    except Exception as exc:
        check("Help: start-of-night guide", False, f"{str(exc)[:160]} — {shot(page, 'help-guide')}")
        try:
            page.unroute("**/api/**")
        except Exception:
            pass


def set_hidden(page: Page, hidden: bool) -> None:
    """Hide or show the page the way iOS reports it (document.hidden plus visibilitychange)."""
    page.evaluate("""hidden => {
        Object.defineProperty(document, 'hidden', {value: hidden, configurable: true});
        Object.defineProperty(document, 'visibilityState', {value: hidden ? 'hidden' : 'visible', configurable: true});
        document.dispatchEvent(new Event('visibilitychange'));
    }""", hidden)


def wait_for(page: Page, condition, timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if condition():
            return True
        page.wait_for_timeout(100)
    return bool(condition())


def run_job_event_checks(page: Page) -> None:
    """The real server's flat `job` SSE events (tests/pi/test_sse_contract.py pins their shape).

    /api/status and the /api/jobs list are blocked during each check, so only the event and the
    GET /api/jobs/<id> it causes can change the screen (no 5 s poll helps, and none re-renders)."""
    page.set_viewport_size({"width": 390, "height": 844})
    list_url = re.compile(r"/api/(status|jobs)$")

    def job(**body) -> str:
        return MockServer.post("/api/_test/job", body)[1]["id"]

    def gets() -> int:
        return MockServer.get("/api/_test/calls").get("jobs/get", 0)

    def mark() -> None:                      # survives until the screen is rendered again
        page.evaluate("document.querySelector('#screen').firstElementChild.dataset.mark = '1'")

    def marked() -> bool:
        return page.evaluate("document.querySelector('#screen').firstElementChild.dataset.mark === '1'")

    def open_quiet(screen: str, scenario: str) -> None:
        goto(page, screen, scenario)
        page.wait_for_timeout(1500)
        page.route(list_url, lambda route: route.abort())
        page.wait_for_timeout(400)

    try:
        # Jobs: a job this page never heard of appears, then finishes with its result.
        open_quiet("jobs", "default")
        job_id = job(set={"kind": "capture", "params": {"label": "sse-job"}})
        appeared = wait_for(page, lambda: "sse-job" in screen_text(page))
        page.locator(f'[data-action="select-job"][data-id="{job_id}"]').click()
        job(id=job_id, set={"state": "failed", "exit_code": 1, "result": {"error": "the camera went away"}})
        check("Job events: Jobs shows a new job, then its end and its result",
              appeared and wait_for(page, lambda: "failed: the camera went away" in screen_text(page)),
              f"appeared={appeared} {screen_text(page)[:160]!r}")
        # Late news of a finished job, in an event or in a slow GET answer, must not bring it back.
        slow_id = job(set={"kind": "capture", "params": {"label": "slow-get"}})
        wait_for(page, lambda: "slow-get" in screen_text(page))
        old = json.dumps(MockServer.get(f"/api/jobs/{slow_id}"))          # still "running"
        page.route(f"**/api/jobs/{slow_id}", lambda route: route.fulfill(status=200, content_type="application/json", body=old))
        job(id=slow_id, set={"state": "failed", "exit_code": 1})
        ended = wait_for(page, lambda: "FAILED" in page.locator(f'[data-id="{slow_id}"]').first.inner_text())
        job(id=slow_id, event={"state": "running", "exit_code": None})
        page.wait_for_timeout(900)
        text = page.locator(f'[data-id="{slow_id}"]').first.inner_text()
        check("Job events: a late event or answer never revives a finished job", ended and "FAILED" in text, text)
    except Exception as exc:
        check("Job events: Jobs", False, f"{str(exc)[:160]} — {shot(page, 'job-events-jobs')}")
    finally:
        page.unroute(list_url)

    try:
        # Align: the slew's phases move with waiting_for, and the cycle's result arrives.
        open_quiet("align-slew", "default")
        job_id = job(set={"kind": "slew", "params": {"label": "sse-slew"}, "waiting_for": "slewing", "result": None})
        slewing = wait_for(page, lambda: page.locator(".dot.now").count() == 1 and page.locator("#screen strong", has_text="Slewing").count() == 1)
        job(id=job_id, set={"waiting_for": "solving"})
        solving = wait_for(page, lambda: page.locator("#screen strong", has_text="Solve and advise").count() == 1)
        cycle = {"cycle": 7, "pole_error_deg": 0.61, "advice": "aligned"}
        # Job.set_result: the state stays the same, so the event itself shows no difference.
        job(id=job_id, set={"result": {"cycles": [cycle], "last_cycle": cycle}})
        result = wait_for(page, lambda: "0.61°" in screen_text(page))
        job(id=job_id, set={"state": "waiting_input", "waiting_for": "cycle"})
        waiting = wait_for(page, lambda: "Waiting for you" in screen_text(page))
        check("Job events: Align follows the phases, the cycle result and the wait for the next cycle",
              slewing and solving and result and waiting,
              f"slewing={slewing} solving={solving} result={result} waiting={waiting}")

        # Console lines (one event each): no request and no render.
        page.wait_for_timeout(800)
        before = gets()
        mark()
        for i in range(12):
            job(id=job_id, event={"line": f"line {i}"})
        page.wait_for_timeout(800)
        check("Job events: console lines neither fetch the job nor render the screen",
              gets() == before and marked(), f"fetches={gets() - before} still marked={marked()}")
        # A burst of changes costs a request or two, not one each.
        before = gets()
        for i in range(10):
            job(id=job_id, set={"state": "running", "waiting_for": f"frames {i}"})
        page.wait_for_timeout(1000)
        cost = gets() - before
        check("Job events: a burst of ten changes is coalesced", 1 <= cost <= 5, f"fetches={cost}")

        # An input being edited keeps its text and focus through a job event.
        page.locator('button[data-action="edit-capture"]').click()
        field = page.locator('#capture-form input[name="exposure"]')
        field.fill("2.75")
        job(id=job_id, set={"waiting_for": "settling"})
        page.wait_for_timeout(700)
        check("Job events: an input being edited is not wiped",
              field.input_value() == "2.75" and page.evaluate("document.activeElement.name") == "exposure",
              field.input_value())
    except Exception as exc:
        check("Job events: Align", False, f"{str(exc)[:160]} — {shot(page, 'job-events-align')}")
    finally:
        page.unroute(list_url)

    try:
        # Where am I: a solve started before this page was loaded (or on another phone).
        open_quiet("whereami", "default")
        job_id = job(set={"kind": "whereami"})
        page.wait_for_timeout(400)
        job(id=job_id, set={"state": "succeeded", "exit_code": 0, "result": {"ra_h": 5.5, "dec_deg": 22.0, "solve_s": 2.0}})
        check("Job events: Where am I shows a solve this page did not start",
              wait_for(page, lambda: "05h 30m 00s" in screen_text(page)), screen_text(page)[:160])
    except Exception as exc:
        check("Job events: Where am I", False, f"{str(exc)[:160]} — {shot(page, 'job-events-where')}")
    finally:
        page.unroute(list_url)

    calls: list[dict] = []
    recorder = _hold_recorder(calls)
    try:
        # A hold press survives a job event: the button node must not be replaced under the finger.
        goto(page, "mount", "mount")
        page.wait_for_timeout(1100)
        ensure_mount_armed(page)
        page.on("request", recorder)
        page.locator('button[data-action="hold"][data-dir="west"]').scroll_into_view_if_needed()
        box = bbox(page.locator('button[data-action="hold"][data-dir="west"]'))
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.mouse.down()
        holding = wait_for_holding()
        mark()
        job(set={"kind": "capture"})
        page.wait_for_timeout(600)
        kept = marked() and not _hold_state(calls, "off")
        page.mouse.up()
        page.wait_for_timeout(500)
        check("Job events: a hold press goes on through a job event", holding and kept and len(_hold_state(calls, "off")) >= 1,
              f"holding={holding} kept={kept}")
    except Exception as exc:
        check("Job events: hold press", False, str(exc)[:180])
    finally:
        page.remove_listener("request", recorder)
        release_mouse(page)


def run_guiding_active_checks(page: Page) -> None:
    """Calibrating and LostLock are guiding for every refusal and stop, but not a healthy "Guiding"."""
    page.set_viewport_size({"width": 390, "height": 844})
    for phd2_state in ("Calibrating", "LostLock"):
        try:
            goto(page, "mount", "default")
            page.wait_for_timeout(1000)
            rig(phd2_state=phd2_state, capture_state="Idle")
            page.wait_for_timeout(900)
            row = page.locator(".mount-tracking")
            check(f"{phd2_state}: tracking Off and Reset mount position are disabled with the reason",
                  row.locator('button[data-action="tracking-off"]').is_disabled()
                  and row.locator('button[data-action="reset-position"]').is_disabled()
                  and "stop guiding first" in row.inner_text(), row.inner_text()[:140])
            status_code, body = MockServer.post("/api/mount/tracking", {"on": False})
            check(f"{phd2_state}: the server refuses tracking Off (409 phd2_guiding)",
                  status_code == 409 and body["error"]["code"] == "phd2_guiding", f"{status_code} {body}")

            page.evaluate("location.hash = 'guide'")
            page.wait_for_timeout(500)
            check(f"{phd2_state}: Guide shows guiding as on, with Stop there",
                  "on" in (page.locator('[data-action="phd2-guide"]').get_attribute("class") or "").split()
                  and page.locator('[data-action="phd2-stop"]').is_enabled(), "")

            page.evaluate("location.hash = 'tonight'")
            page.wait_for_timeout(500)
            guiding = page.locator("#night-row-guiding")
            check(f"{phd2_state}: Tonight offers Open Guide and does not call guiding done",
                  "Open Guide" in guiding.inner_text() and "Done" not in guiding.inner_text(), guiding.inner_text()[:140])

            page.evaluate("location.hash = 'end'")
            page.wait_for_timeout(500)
            step = page.locator(".end-step", has_text="Stop guiding")
            text = step.inner_text()
            stop = step.locator('button[data-action="phd2-stop"]')
            offered = stop.count() == 1 and step.locator(".num.done").count() == 0
            if offered:
                stop.click()
                page.wait_for_timeout(700)
            check(f"{phd2_state}: End of night offers Stop, and stopping finishes the step",
                  offered and phd2_state in text and MockServer.status()["phd2"]["state"] == "Stopped"
                  and step.locator(".num.done").count() == 1, text)
        except Exception as exc:
            check(f"{phd2_state} counts as guiding", False, f"{str(exc)[:160]} — {shot(page, 'guiding-' + phd2_state)}")


def run_hidden_live_view_checks(page: Page) -> None:
    """Hiding the page: frames stop at once, the worker only after the grace time."""
    page.set_viewport_size({"width": 390, "height": 844})
    stops: list[str] = []
    record = _start_recorder(stops, "/api/liveview/stop")
    frames: list[str] = []

    def record_frame(request) -> None:
        if "/api/liveview/frame" in request.url:
            frames.append(request.url)

    page.on("request", record)
    page.on("request", record_frame)
    pill = page.locator(".pill.fill.mono")
    try:
        goto(page, "focus", "focus")
        page.wait_for_timeout(1500)
        page.evaluate("window.adpHideGraceMs = 2000")
        set_hidden(page, True)
        page.wait_for_timeout(300)
        polled = len(frames)
        page.wait_for_timeout(700)
        quiet = len(frames) == polled
        set_hidden(page, False)
        resumed = wait_for(page, lambda: len(frames) > polled)
        page.wait_for_timeout(2500)                    # past the grace time of that hide
        check("Hidden briefly: frame polling stops at once and resumes on return", quiet and resumed,
              f"quiet={quiet} resumed={resumed}")
        check("Hidden briefly: live view keeps running, no stop is sent",
              stops == [] and MockServer.status()["liveview"]["running"] is True and "LIVE" in pill.first.inner_text(),
              f"stops={stops}")

        page.evaluate("window.adpHideGraceMs = 700")
        set_hidden(page, True)
        page.wait_for_timeout(2500)
        check("Hidden for long: the worker is stopped, once",
              len(stops) == 1 and MockServer.status()["liveview"]["running"] is False, f"stops={len(stops)}")
        set_hidden(page, False)
        back = wait_for(page, lambda: "Start live view" in screen_text(page))
        page.wait_for_timeout(1500)
        check("Hidden for long: the return shows live view off", back and len(stops) == 1, f"stops={len(stops)}")
    except Exception as exc:
        check("Live view while the page is hidden", False, f"{str(exc)[:160]} — {shot(page, 'hidden-live')}")
    finally:
        page.remove_listener("request", record)
        page.remove_listener("request", record_frame)


def run_rough_area_checks(page: Page) -> None:
    """"Choose a rough area": the user's own target, and the sky of tonight, never fixed summer stars."""
    page.set_viewport_size({"width": 390, "height": 844})

    def open_choices(at: str | None = None, target: dict | None = None) -> list[str]:
        goto(page, "whereami", "default")
        MockServer.post("/api/whereami/target", target or {"clear": True})
        MockServer.post("/api/_test/clock", {"at": at})
        page.wait_for_timeout(1000)
        page.locator('button[data-action="blind-ask"]').click()
        page.locator("#confirm-accept").click()
        page.wait_for_timeout(400)
        return page.locator('[data-action="rough-hint"]').all_inner_texts()

    def posted_hint(label: str) -> dict:
        page.locator('[data-action="rough-hint"]', has_text=label).click()
        wait_for(page, lambda: bool(MockServer.get("/api/_test/where_bodies")["bodies"]))
        bodies = MockServer.get("/api/_test/where_bodies")["bodies"]
        page.wait_for_timeout(1800)                    # let the fake solve end
        return bodies[-1]["hint"] if bodies else {}

    try:
        open_choices(target={"ra_h": 5.588, "dec_deg": -5.39})
        labels = page.locator('[data-action="rough-hint"]').all_inner_texts()
        hint = posted_hint("Tonight’s target")
        check("Rough area: Tonight's target posts the target's own coordinates",
              hint == {"ra_h": 5.588, "dec_deg": -5.39}, f"hint={hint} labels={labels}")

        labels = open_choices()
        button = page.locator('[data-action="rough-hint"]', has_text="Tonight’s target")
        check("Rough area: without a target the button is off and says so",
              button.is_disabled() and "none set" in button.inner_text(), str(labels))

        # The default site, late evening in mid-January and mid-July.
        winter = open_choices("2027-01-16T03:00:00Z")
        page.wait_for_timeout(5500)                    # a status poll must not take the list away
        stays = page.locator('[data-action="rough-hint"]').count() == len(winter)
        zenith = posted_hint("Zenith")
        summer = open_choices("2027-07-16T03:00:00Z")
        w, u = " ".join(winter), " ".join(summer)
        check("Rough area: a winter night offers the winter stars",
              all(name in w for name in ("Capella", "Betelgeuse", "Aldebaran"))
              and not any(name in w for name in ("Vega", "Altair", "Arcturus", "Antares")), str(winter))
        check("Rough area: a summer night offers the summer stars",
              all(name in u for name in ("Vega", "Arcturus", "Deneb"))
              and not any(name in u for name in ("Capella", "Betelgeuse", "Aldebaran", "Sirius")), str(summer))
        check("Rough area: the list stays through a status update", stays, "")
        site = MockServer.status()["site"]             # GMST 10.691 h at 03:00 UT on 2027-01-16
        lst = (10.691 + site["lon"] / 15) % 24
        check("Rough area: Zenith is the local sidereal time and the site latitude",
              abs(zenith.get("ra_h", 0) - lst) < 0.03 and zenith.get("dec_deg") == site["lat"], str(zenith))
        vega = posted_hint("Vega")
        check("Rough area: a star posts its J2000 position",
              abs(vega.get("ra_h", 0) - 18.616) < 0.002 and abs(vega.get("dec_deg", 0) - 38.78) < 0.02, str(vega))
    except Exception as exc:
        check("Rough area", False, f"{str(exc)[:160]} — {shot(page, 'rough-area')}")
    finally:
        MockServer.post("/api/_test/clock", {"at": None})


def main() -> int:
    # 800 ms fake INDI link open: the quick-tap race becomes deterministic (the release always
    # lands while the first "on" is pending); the suite restarts the mock with the default later.
    MockServer.start(hold_open_ms=800)
    try:
        check_mock_hold_protocol()
        check_mock_mark_protocol()
        with sync_playwright() as p:
            device = p.devices["iPhone 13"]
            browser = p.webkit.launch(headless=True, executable_path=str(WEBKIT))
            context = browser.new_context(**device)
            page = context.new_page()
            page.on("pageerror", lambda e: print(f"pageerror {e}", file=sys.stderr))
            try:
                run_first_paint_check(page)
                run_suite(page)
                run_live_view_layout_checks(page)
                run_live_hfr_best_checks(page)
                run_start_checks(page)
                run_wave1_checks(page)
                run_fault_checks(page)
                run_restart_checks(page)
                run_tracking_lost_checks(page)
                run_usb_dead_checks(page)
                run_gps_site_checks(page)
                run_night_checklist_checks(page)
                run_mount_tracking_checks(page)
                run_guide_settle_checks(page)
                run_framing_target_checks(page)
                run_night_open_checks(page)
                run_focus_exposure_checks(page)
                run_help_guide_checks(page)
                run_job_event_checks(page)
                run_guiding_active_checks(page)
                run_hidden_live_view_checks(page)
                run_rough_area_checks(page)
            finally:
                try:
                    context.close()
                finally:
                    browser.close()
    finally:
        MockServer.stop()

    print("\n=== RESULTS ===")
    for r in RESULTS:
        print(f"{'PASS' if r['ok'] else 'FAIL'}  {r['name']}{('  ' + r['detail']) if r['detail'] else ''}")
    failed = [r for r in RESULTS if not r["ok"]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    print(f"screenshots: {SHOTS}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
