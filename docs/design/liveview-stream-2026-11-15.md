---
title: "Live-view video stream"
status: current
summary: "Design, bench measurements and acceptance for the camera stream mode."
read_when: "Changing capture, streaming or restore behaviour in pi/liveview.py."
---

# Live view on the camera's video stream: design and coding-agent prompt

Status: **design, not built** (2026-11-15, review agent; full-frame overview stream added the same day). Part 1 is the design and the bench
evidence behind it. Part 2 is the prompt to give the coding agent. Part 3 is the bench acceptance
the orchestrator runs afterwards.

## Part 1 — Design

### 1.1 Why

Focusing is the one place where ADP feels slow. Today the live view takes single exposures through
`CCD_EXPOSURE`, and each one costs about 1.2 s on top of the exposure time, whatever the region
size. The driver's video stream mode has no such cost.

Measured on the Pi, SV705C, gain 260, sensor covered (2026-11-15):

| Mode | Region | Exposure | Frame interval seen by our client |
|---|---|---|---|
| Today, single exposures | full frame, 8x overview | 0.5 s | 3.0 s (by design) |
| Today, single exposures | 512 px | 0.5 s | 1.64 s |
| Today, single exposures | 512 px | 0.1 s | 1.34 s |
| Today, single exposures | 1024 px | 0.2 s | 1.63 s |
| Stream | 512 px | 0.5 s | 0.48 s (2.1 fps) |
| Stream | 512 px | 0.1 s | 0.18 s (5.5–5.7 fps) |
| Stream | 1024 px | 0.1 s | 0.15 s (6.6 fps) |
| Stream | 512 px | 0.02 s | 0.12 s (8.0 fps) |

The driver reports 10.5 fps internally at 0.1 s (`FPS.AVG_FPS`); a client receives about half of
that. Either way the focusing view becomes 4 to 8 times faster at the exposures used for focusing.

### 1.2 What the stream looks like (measured)

- **Switch:** `CCD_VIDEO_STREAM` (`STREAM_ON` / `STREAM_OFF`).
- **Region:** `CCD_STREAM_FRAME` (`X`, `Y`, `WIDTH`, `HEIGHT`). It is separate from `CCD_FRAME`,
  which stayed at 3856 × 2180 throughout.
- **Exposure:** `STREAMING_EXPOSURE` (`STREAMING_EXPOSURE_VALUE` seconds, `STREAMING_DIVISOR_VALUE`).
- **Frames:** BLOB property `CCD1`, element `CCD1`, format **`.stream`**: a headerless raw buffer,
  **1 byte per pixel** (`WIDTH × HEIGHT` bytes), the Bayer mosaic. With `CCD_STREAM_ENCODER`
  `MJPEG` the format is `.stream_jpg` (about 43 KB at 512 px); we do not use it, because the HFR
  needs raw pixels.
- **Depth:** `STREAM_FULL_DEPTH` has `FULL_DEPTH_8BIT` (On) and `FULL_DEPTH_16BIT` (Off). The 16-bit
  setting was **not tested** (the probe did not switch it). The ADC is 12-bit.
- **Throttle:** `LIMITS.LIMITS_PREVIEW_FPS` (10 by default). Set to 4 it cut the client rate to
  3.5 fps and KStars's cost from 38 % to 12 % of a core.
- **Start-up:** first frame 0.7–1.1 s after `STREAM_ON`. After `STREAM_OFF` one late frame can
  still arrive.
- **Afterwards:** `CCD_FRAME`, `CCD_BINNING`, `CCD_CAPTURE_FORMAT`, `CCD_TRANSFER_FORMAT`,
  `UPLOAD_MODE` and `CCD_FRAME_TYPE` were unchanged, and a normal 0.1 s exposure returned a
  full-frame 16.8 MB FITS. Only `STREAM_DELAY` (read-only timing) changed.
- **USB:** the kernel logs one `usb 2-2.2: reset SuperSpeed USB device` per stream start. No
  `error -71`, no controller fault, in about twelve starts.

### 1.3 Costs (measured, % of one core unless stated)

| Stream | Driver | KStars | VNC (one viewer connected) | Busy, of 4 cores | Temp |
|---|---|---|---|---|---|
| 512 px, 0.1 s | 31 | 22–38 | 51 | 30 % | 70–71 °C |
| 1024 px, 0.1 s | 34 | 38–42 | 47 | 35 % | 70–74 °C |
| full frame, 0.1 s | 55 | 98 | 25 | 51 % | 72–80 °C |

Full frame, measured with our own client (frames our client received, % of one core, same day):

| Full-frame mode | Client fps | KStars | Driver | Our client (decode only) | Peak temp |
|---|---|---|---|---|---|
| Today's overview (single exposures, 8x software bin) | 0.33 | 72 | — | — | 73 °C |
| Stream 3856 × 2180, preview limit 1 | 0.95 | 44 | 43 | 27 | 72 °C |
| Stream 3856 × 2180, preview limit 2 | 1.75 | 71 | 48 | 47 | 75 °C |
| Stream 3856 × 2180, preview limit 4 | 3.4 | 111 | 63 | 94 | 81 °C |
| **Stream binned 2 × 2 (1928 × 1090), limit 4** | **3.5** | **41** | **43** | **26** | **75 °C** |
| Stream binned 2 × 2, limit 8 | 5.3 | 56 | 41 | 31 | 78 °C |

An unbinned full frame is 8.4 MB per stream frame (11 MB as base64 through the INDI server, to
KStars and to us); just unpacking it costs our client 94 % of a core at 4 fps. Binned 2 × 2 it is
2.1 MB, faster than today's overview by ten times and cheaper for KStars. With `CCD_BINNING` 2 × 2
the driver limits `CCD_STREAM_FRAME` `WIDTH` to 10–1928 (it rejected 3856 with "Invalid range for
Width"), so binning must be set before the stream frame and restored before it too. Whether the
binned frame keeps the GRBG mosaic was **not determined** (the sensor was covered; mean 92 against
47 unbinned suggests the driver sums the 2 × 2 block, which would mix colours).

KStars is connected to the same INDI server and receives every stream frame. We cannot switch that
off from our side; the preview-fps limit is the lever. No KStars stream window was seen, but the
window check itself was not reliable, so treat that as unverified.

### 1.4 Decisions

1. **Stream both views, in two shapes.**
   - **Region (focus) view:** an unbinned stream of the region (`CCD_BINNING` 1 × 1), default
     4 fps.
   - **Overview:** a full-frame stream **binned 2 × 2 at the camera** (1928 × 1090), default
     2 fps. The worker then bins 4 × in software instead of 8 ×, so the overview JPEG keeps today's
     size (482 × 272) and tap coordinates keep mapping to camera pixels exactly as today.
     **Amended 2026-11-18 (measured on the Pi):** `CCD_FRAME` and `CCD_STREAM_FRAME` are written
     in **unbinned sensor units** whatever the binning — the overview sets `CCD_FRAME`
     0,0,3856,2180 and asks `CCD_STREAM_FRAME` for 0,0,3856,2180 under 2 × 2, and the driver
     converts both to its own 1928 × 1090 (the 1928 × 1090 `CCD_FRAME` this document originally
     asked for was read as an unbinned window and streamed only the top-left 960 × 544). The size
     the driver really sends is taken from its echo or the first frame, never from `width // 2`
     (the driver rounds the binned width down to a multiple of 8 and the height to even: 964 →
     960, 545 → 544).
   - **Never** an unbinned full-frame stream: 94 % of a core just to unpack it at 4 fps, 81 °C.
2. **Use the stream when all of these hold:** the driver offers `CCD_VIDEO_STREAM`,
   `CCD_STREAM_FRAME` and `STREAMING_EXPOSURE`; the exposure is at most 2 s;
   `ADP_LIVEVIEW_STREAM` is not `0`; for the overview, the driver also accepts `CCD_BINNING`
   2 × 2 (readback confirms it) and the first frame has the binned size. Otherwise that view uses
   today's single exposures, unchanged. The colour overview (`color: true`) streams only if the
   binned frame is shown to keep the GRBG mosaic (decision 7); until then it uses single exposures.
   **Amended 2026-11-18:** the first frame's own length decides that size (the driver's echo and
   its conversion of the request are the candidates; the readback can lag — it showed 0,0,3856,2180
   while the frames were already 512x512), and a geometry failure of one view — the binning, or the
   stream frame the driver refuses — falls back for **that view only**: the next camera-facing
   change to another view tries the stream again, so one wrong overview geometry cannot leave the
   session on single exposures.
   **Amended 2026-11-19 (measured on the Pi; the earlier "deletes on a binning change"
   diagnosis was wrong):** the SV705C **never deletes** a property — a read-only watcher recorded
   no `delProperty` across app Start/Stop/Start, and `CCD_BINNING` writes (2 × 2 and 1 × 1) at
   most make the driver re-send its `def*Vectors` ~35 ms later.  What actually caused the
   fallbacks to single exposures on 9 of 10 fresh overview sessions (soak 2: 21 of 30) and the
   lost hardware ROI on the overview → region switch is the **definition burst**: when a client
   connects the driver sends its definitions over ~15 ms with the stream set
   (`CCD_VIDEO_STREAM`/`CCD_STREAM_FRAME`/`STREAMING_EXPOSURE`, and `STREAM_FULL_DEPTH`/
   `LIMITS`/`CCD_STREAM_ENCODER`) last and defined twice, and the worker read presence while the
   burst was still arriving, so it saw "the driver has no
   CCD_VIDEO_STREAM/CCD_STREAM_FRAME/STREAMING_EXPOSURE".  The worker now waits (bounded at 3 s)
   for the definitions to have been quiet for 0.3 s before it decides from presence — at session
   start (before the snapshot, the leftover-stream check and the capture plan) and inside the
   capture plan itself — and, after a `CCD_BINNING` change (stream setup, the exposure overview
   and the restore), before the next property write, so the measured def re-send cannot be
   mistaken for that write's echo.  A driver that genuinely lacks the stream properties still
   falls back with the same note, one quiet window after its last definition.
3. **Fall back, never fail.** If the stream gives no frame within 5 s of `STREAM_ON`, or five
   frames in a row are malformed, switch the stream off, note the reason in the status, and carry
   on with single exposures for the rest of the session.
   **Amended 2026-11-18 (soak 2):** in the exposure path a mid-session idle timeout (a stalled
   readout left `CCD_EXPOSURE` Busy) is no longer just counted: the worker aborts + settles the
   camera like the session start does (`clear_stuck_exposure`) and retries the idle wait once
   before the timeout counts as a frame error. A camera that never idles — its aborts ignored —
   ends the session at once with `clear_stuck_exposure`'s own "… still Busy after
   CCD_ABORT_EXPOSURE …" error instead of five consecutive 10 s idle timeouts.
4. **Never queue frames.** Each loop takes only the newest stream BLOB and drops older ones, so a
   slow render can never build a backlog or grow memory. `IndiClient.blobs` must be bounded in
   stream mode.
5. **Throttle at the driver.** Set `LIMITS_PREVIEW_FPS` from `fps_max` (clamped 1–6, stream default
   4), so KStars and the INDI server carry no more than we show. Restore it afterwards.
6. **Depth.** Try `FULL_DEPTH_16BIT` first and accept it only if the first frame has
   `2 × WIDTH × HEIGHT` bytes; otherwise use 8-bit. Report `depth_bits` in the frame metadata.
   8-bit frames are scaled into the 16-bit pipeline; saturation is then the 8-bit ceiling.
   **Amended 2026-11-16 (N2):** the scale is **64**, not 256 — the build agent measured the
   driver's 8-bit value as its 16-bit level / 64 (median 78 against 5040, a dark flat scene only,
   so the linearity over the range is unverified and bench B26 checks it on a star). With 256 a
   star at about a quarter of the sensor range read as saturated and the peak readout sat 4× above
   an exposure frame's scale; with 64 the clip point is 255 × 64 = 16 320 ADU, which the app labels
   "8-bit clip". The HFR is unaffected by the scale; the peak-ADU readout is coarser and must say so.
7. **Keep the Bayer phase.** The stream region's `X` and `Y` must be even and `WIDTH`/`HEIGHT`
   even, so the mosaic stays GRBG and `superpixel()` / `superpixel_rgb()` work unchanged. For the
   **binned** overview the mosaic is unknown: treat it as grey (no superpixel step, the 2 × 2 block
   is already one value) unless a bench test on a lit, coloured scene shows the GRBG pattern
   survives; record the result in the report.
8. **Stream Off is a safety invariant**, like `MOTION_*` Off. Every exit path of the worker
   (normal stop, error, signal, settings change, fallback) sends `STREAM_OFF`, waits for the driver
   to confirm, drains late frames, and restores, **in this order**: `CCD_BINNING` first, then
   `CCD_FRAME` and `CCD_STREAM_FRAME`, then `STREAMING_EXPOSURE`, `LIMITS`, `CCD_STREAM_ENCODER` and
   `STREAM_FULL_DEPTH`, all to their snapshot values. The order matters: the driver range-checks the
   frame width against the current binning, so restoring the frame while still binned is rejected
   (this happened on the bench on 2026-11-15 and left the camera at 2 × 2). A camera left
   streaming would make the next Ekos exposure fail; a camera left **binned** would make the next
   sequence capture binned frames without any error. Binning is therefore part of the same
   invariant as stream Off, and a failed restore must raise an error alert (the worker's existing
   restore-failure path), never pass silently.
   **Amended 2026-11-19 (measured on the Pi):** the `CCD_BINNING` write at the head of the
   restore makes the driver **re-send** its frame/stream `def*Vectors` ~35 ms later (it deletes
   nothing: decision 2's 2026-11-19 amendment), so the restore waits that re-send out before it
   writes `CCD_FRAME`/`CCD_STREAM_FRAME`/`STREAMING_EXPOSURE` back — the soak's overview cycles
   ended `restored: false` with the frames reported "vanished" because a re-send arriving after
   those writes passed for their echo and was read back as the driver's values.
9. **Settings changes** (region, exposure, fps, overview ↔ region): stream off, apply (binning
   first when it changes), stream on. About one second.
10. **Locks and auto-stop are unchanged.** The live view already holds the `camera` lock, so a
    sequence cannot start while it streams, and the existing idle auto-stop still applies.
11. **API stays compatible.** No new required fields. Additions: `capture` (`"stream"` or
    `"exposure"`) and `stream_note` in the session summary and `status.liveview`; `depth_bits` in
    the frame metadata; `interval_ms` reports the real interval. `fps_max` upper limit rises from
    4 to 6, and in stream mode it also applies to the overview (default 2 since 2026-11-18, was 3:
   the overview stream at 3 fps averaged 77.6 °C against 73.0 °C for the region stream). The overview's
    `overview` block (`bin`, `width`, `height`) keeps its meaning: `bin` stays 8 (2 × camera, 4 ×
    software), so the front end needs no change to map taps.

### 1.5 Risks

- **USB.** Each stream start resets the camera on the bus. The controller crash of 2026-11-15
  (H12) happened with an unpowered hub; the stream is a new source of resets. The bench acceptance
  includes repeated start/stop cycles with the kernel log checked.
- **A sequence after a stream.** Proven once by hand (one exposure after an unbinned stream, one
  after the binned stream). The acceptance repeats it through Ekos.
- **Binning left behind.** The worst failure of the overview stream: sequences would quietly
  capture 1928 × 1090 frames. Restore order (decision 8), a test for every exit path, an error
  alert on a failed restore, and bench checks 2–4 cover it. `burst_capture.py` and Ekos sequences
  set their own binning per job [INFERENCE for Ekos: its sequence files carry a binning value],
  which limits the damage, but it must not be relied on.
- **KStars.** It will render or at least receive the stream. Its cost at 4 fps was 12 % of a core.
  If a stream window does pop up over VNC, that is cosmetic but should be recorded.
- **Other cameras / the simulator.** The code must not assume the SV705C: detect the properties,
  and fall back when they are absent.

## Part 2 — Prompt for the coding agent

Copy everything below the line into the coding agent's session started in
`~/Documents/astrodragonpi`.

---

You are adding a **stream capture mode to the ADP live view**. Read first, in this order:
`AGENTS.md` (binding), `docs/design/liveview-stream-2026-11-15.md` Part 1 (the design and the
measurements; follow its decisions 1–11 exactly, and if you must deviate, say why in your report),
then `pi/liveview.py`, `pi/adp_liveview_api.py`, `pi/adp_indi.py`, the live-view parts of
`pi/app/app.js`, and the tests `tests/pi/test_liveview.py`, `tests/pi/test_liveview_api.py`,
`tests/pi/liveview_sim_check.py` and `tests/pi/fakes/`.

### Build

1. **`pi/adp_indi.py`**
   - Give `IndiClient` a way to bound the BLOB list (for example `max_blobs`, keeping the newest),
     off by default so `burst_capture.py` is unchanged.
   - Keep the module stdlib-only.

2. **`pi/liveview.py`** (numpy + pillow only)
   - `stream_supported(client, device)`: true when `CCD_VIDEO_STREAM`, `CCD_STREAM_FRAME` and
     `STREAMING_EXPOSURE` exist.
   - `decode_stream_frame(data, width, height)`: returns `(pixels_uint16, depth_bits)`. Accept
     exactly `width*height` bytes (8-bit, scale by 256) or `2*width*height` bytes (16-bit; find the
     byte order by test on the Pi and document it); raise `FrameError` for any other length or for
     a format other than `.stream`.
   - A stream source with two shapes (decision 1): **region** (`CCD_BINNING` 1 × 1, region set
     with even `X`/`Y`/`WIDTH`/`HEIGHT` clamped to the sensor, default 4 fps) and **overview**
     (`CCD_BINNING` 2 × 2 set and confirmed **before** `CCD_STREAM_FRAME` 0, 0, 1928, 1090 — read
     the binned limits from the property rather than hard-coding them — default 3 fps). Both set
     `STREAMING_EXPOSURE`, encoder RAW, `LIMITS_PREVIEW_FPS` (from `fps_max`, clamped 1–6), try
     `FULL_DEPTH_16BIT`, switch the stream on, and yield **only the newest** frame per loop.
   - Overview rendering from the binned stream: software bin 4 × (not 8 ×) so the JPEG and the
     `overview` metadata keep today's size and meaning; grey only unless decision 7's test shows the
     mosaic survives binning. The colour overview keeps using single exposures until then.
   - Mode choice per design decision 2, and the fallback of decision 3 (`STREAM_FIRST_FRAME_S = 5`,
     five malformed frames in a row). After a fallback the session stays on single exposures.
   - Add `CCD_STREAM_FRAME`, `STREAMING_EXPOSURE`, `LIMITS`, `CCD_STREAM_ENCODER`,
     `STREAM_FULL_DEPTH` to what `CameraSetup` snapshots and restores (`CCD_BINNING` and
     `CCD_FRAME` are already in it). **Restore in the order of decision 8: `CCD_BINNING` first.**
     Today `restore()` follows the `SNAPSHOT` tuple order; make the order explicit and tested.
     **Never** snapshot/restore `CCD_VIDEO_STREAM` by value: switch it off explicitly.
   - **Stream Off on every exit path** (decision 8): `finally`, the signal handlers, the settings
     change path and the fallback. Wait for `STREAM_OFF` to be confirmed (bounded, a few seconds),
     drain late frames, then restore. If the driver does not confirm, log it and still restore.
   - The render pipeline (`render_frame`, HFR, stretch, colour) must be reused, not copied. The
     single-exposure overview stays exactly as today and remains the fallback.
   - Frame metadata gains `depth_bits` and `capture`; `interval_ms` is the measured interval.
     With 8-bit frames the saturation test uses the 8-bit ceiling.
   - `ADP_LIVEVIEW_STREAM=0` disables the stream mode entirely.

3. **`pi/adp_liveview_api.py`**
   - `fps_max` upper limit 6. Session summary and `status.liveview` carry `capture` and
     `stream_note` (why a session is not streaming: no region, exposure above 2 s, driver lacks the
     properties, fallback reason, disabled by env).
   - Nothing else in the API changes; unknown fields stay ignored.

4. **`pi/app/app.js`, `pi/app/help.md`, `docs/webapp-guide.md`** (the last two must stay
   byte-identical)
   - Show the achieved rate in the focus view (for example "5 fps" from `interval_ms`), and a small
     "8-bit" tag when `depth_bits` is 8. If `stream_note` says the session fell back, show it once,
     unobtrusively. No new buttons. Night-vision colours only.

5. **Tests** (stdlib `unittest`, no hardware)
   - Extend the fake INDI server in `tests/pi/fakes/` (and `liveview_sim_check.py` if it is the
     right place) to emulate the stream: the three properties, `.stream` BLOBs of the right length
     at a configurable rate (binned size when `CCD_BINNING` is 2 × 2), one late frame after
     `STREAM_OFF`, an option to send nothing, an option to send malformed frames, an option to lack
     the properties, and **the driver's range check** (reject a `CCD_STREAM_FRAME` wider than the
     sensor ÷ binning, as the SV705C does).
   - Cover: decode (8-bit, 16-bit, wrong length, wrong format); mode choice; newest-frame-only
     under a slow render (the BLOB list stays bounded); fallback on no frame and on malformed
     frames; **stream Off and full restore on normal stop, on error, on SIGTERM and on a settings
     change**, for both shapes; **binning back to 1 × 1 after an overview stream on every exit
     path, restored before the frame** (a test that fails if the order is reversed); an error alert
     when binning cannot be restored; overview ↔ region switches; the binned overview's JPEG size
     and `overview` metadata equal to today's; `ADP_LIVEVIEW_STREAM=0` gives today's behaviour for
     both views; the API fields; `fps_max` limits.
   - Update `tests/webapp_ui/mock_server.py` and `test_ui_e2e.py` for the new readouts.

6. **Docs:** `README.md` (§8 and troubleshooting), `docs/specs/09-webapp-design.md` (live-view
   section; correct the "250 ms interval" claim, which single exposures cannot reach),
   `BENCH_SESSION.md` (new check, next free B number, from Part 3 of the design file),
   `AGENTS.md` (Important Files entry, the env override), `docs/ARCHITECTURE.md`,
   `docs/SOLUTION.md`. Label everything not exercised on the Pi as unverified.
   Append one entry to the `HANDOFF.md` bench log saying what was built and what is unverified.

### Constraints

- Server stays stdlib-only; the worker stays numpy + pillow at the pinned versions; no new
  dependencies, no sudo, no new sudoers lines.
- Do not change `burst_capture.py`'s CLI, output or exit codes, the overview's JPEG size, tap
  coordinates and `overview` metadata, the camera lock rules or the auto-stop.
- Do not assume the SV705C: detect properties, fall back when absent.
- You may deploy to the Pi with rsync and run from a scratch copy with the `ADP_*` overrides. You
  may not install (`provision.sh` is the owner's), reboot, or use sudo. If you test on the Pi,
  **always leave the camera with `CCD_VIDEO_STREAM` Off, `CCD_BINNING` 1 × 1, and `CCD_FRAME` and
  `CCD_STREAM_FRAME` at the full frame** (restore binning first), confirm with one 0.1 s exposure
  that a full 16.8 MB frame comes back, and check the kernel log for `error -71` / `HC died`.
- Commit when finished and the suites are green, then `git push`.

### Verify before reporting

```sh
for f in pi/provision.sh pi/dragon-* mac/*.sh; do bash -n "$f"; done
python3 -m py_compile pi/*.py && rm -rf pi/__pycache__
node --check pi/app/app.js && cmp pi/app/help.md docs/webapp-guide.md
PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-project --python 3.14 --managed-python \
  --with numpy==2.5.3 --with pillow==12.3.0 python -m unittest discover -s tests/pi -t . \
  > /tmp/adp-stream-suite.log 2>&1; grep -E "^Ran |^OK|^FAILED|^FAIL:|^ERROR:" /tmp/adp-stream-suite.log
uv run --with playwright python3 tests/webapp_ui/test_ui_e2e.py
```

The server suite takes about ten minutes and prints its `OK` line before buffered test output, so
grep the log; do not tail it.

### Report

Files changed; any deviation from the design and why; the 16-bit result (does
`FULL_DEPTH_16BIT` give 2 bytes per pixel, and in which byte order) and whether the binned frame
keeps the GRBG mosaic, if you tested on the Pi; the literal `Ran … OK` lines and the UI check
count; what is unverified on hardware.

---

## Part 3 — Bench acceptance (orchestrator, on the Pi, after the build)

Run from a scratch copy first, then again after the owner's `provision.sh`.

1. **Rate:** region 512 px, 0.1 s: at least 3 frames a second for 60 s, `capture: "stream"`.
   Region 512 px, 0.5 s: about 2 a second. Overview 0.1 s: at least 2.5 frames a second, JPEG
   482 × 272, a tap still selects the right region.
2. **Stop:** after Stop, from both views, `CCD_VIDEO_STREAM` is Off, `CCD_BINNING` is 1 × 1,
   `CCD_FRAME` and `CCD_STREAM_FRAME` are the full frame, `LIMITS` and `STREAM_FULL_DEPTH` are back
   to their earlier values, `camera_free` is true.
3. **Kill:** `kill -TERM` the worker mid-stream, once in each view: same end state as (2).
4. **Sequence afterwards:** a 5 s × 3 quick sequence right after an overview stream session gives
   three full-frame 16.8 MB frames (not 1928 × 1090).
5. **Cycles:** twenty start/stop cycles, alternating views: no `error -71`, no `HC died`, `dragon-preflight --only usb`
   PASS.
6. **Fallback:** with `ADP_LIVEVIEW_STREAM=0` the session reports `capture: "exposure"` and behaves
   as today.
7. **Cost:** sampler figures for the 512 px stream at the default 4 fps: KStars at or below about
   15 % of a core; overview stream at 3 fps: KStars at or below about 45 %, below today's 72 %;
   temperature below 76 °C with the heatsink situation as it is.
8. **Real star (first night):** the HFR readout responds to the focuser, and 8-bit depth does not
   stop the HFR from finding a minimum.
