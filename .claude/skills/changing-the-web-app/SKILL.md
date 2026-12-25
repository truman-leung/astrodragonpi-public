---
name: changing-the-web-app
description: Use when editing pi/adp_*.py, pi/liveview.py or pi/app/, adding an API endpoint or status field, or debugging live view, the travel timer, alerts, mount control or Start/Restart KStars in AstroDragonPi.
---

# Changing the web app

## Find the module

| Area | File |
|---|---|
| Server, jobs, travel, alerts, `status` | `pi/adp_app.py` |
| Mount arm/hold/step, tracking, reset | `pi/adp_mount.py` |
| KStars, Ekos, PHD2, sequences | `pi/adp_ekos.py` |
| Live-view API and its camera worker | `pi/adp_liveview_api.py`, `pi/liveview.py` |
| Site and GPS | `pi/adp_gps.py` |
| Alignment, Where am I, frame preview | `pi/adp_align.py`, `pi/adp_whereami.py`, `pi/adp_preview.py` |
| Phone UI | `pi/app/` |

In `docs/agents/webapp.md`, read "Shared helpers" and that module's `##` section only. The contract is
`docs/specs/09-webapp-design.md`: search it for the endpoint.

## Rules that break the rig

- **Status providers never touch the disk or network on the request path.** Use `BackgroundProbe`; a hung
  SSD must not stall `/api/status`. A slow scan gets its own probe: in the storage probe it would make
  `ssd_state()` say `stale`, which refuses sequences and alignment.
- **Live view leaves the camera clean on every exit:** stream off, late frame drained, binning 1×1.
- **`CCD_FRAME` and `CCD_STREAM_FRAME` are in unbinned units,** whatever the binning.
- **Turning tracking off is refused** while guiding or imaging.
- **The server is stdlib-only.** numpy and pillow belong in worker children.
- **Commands reach root only through** `dragon-settime` and `dragon-shutdown`. Add no sudoers lines.

## A new status field or endpoint also goes into

- `tests/webapp_ui/mock_server.py` (`test_sse_contract.py` compares its shapes) and the exact key sets in
  `tests/pi/test_adp_app_http.py`;
- a new probe thread: the thread names that `test_adp_align.py` and `test_adp_preview.py` allow;
- the `pi/adp_app.py` docstring, `docs/specs/09-webapp-design.md` §5.3, `docs/agents/webapp.md` and
  `README.md` §8.

Ekos frames are in `ekos/<target>/<Type>/` with no date folder; only AstroDMx and `dragon-capture` use
`<YYYY-MM-DD>/`.

## Finish

- `docs/webapp-guide.md` and `pi/app/help.md` must stay byte-identical.
- Extend the fakes in `tests/pi/fakes/` with what the real driver was measured to do, not what the code
  hopes for.
- Then use `running-adp-tests`.
