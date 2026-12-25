---
title: "Semi-automated polar watch"
status: current
summary: "polar_watch.py: segments, slew marks, uncertainty, withheld readings and the advice wording."
read_when: "Running or changing polar_watch.py or tracking_polarwatch.py."
---

# Semi-automated polar watch

Paths and commands are relative to `toolkit/stars/2026-10-06/`.

## Semi-Automated Polar Watch

`analysis/polar_watch.py` (CLI) with `analysis/tracking_polarwatch.py` (library) watches a capture folder while AstroDMx runs a timelapse of short bursts (e.g. 3 × 1 s FITS every 3–5 min, platform tracking), solves up to 3 frames per burst on copies (`tracking_platesolve.solve_frame`; first frame blind unless `--hint-ra/--hint-dec`), and after each burst prints the platform-axis error and one base move. Raw frames are only read; the output directory must be new and outside the watched folder.

```sh
PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-project --with numpy==2.5.3 --with astropy==8.0.1 \
  python analysis/polar_watch.py --watch "<capture folder>" --output /new/dir   # live; s+Enter = slewed, Enter = base moved
... python analysis/polar_watch.py --once --watch "<finished folder>" --output /new/dir [--move-at ISO_UTC] [--slew-at ISO_UTC]
```

- **Segments:** bursts are never paired across a base move. A segment ends at a user mark (Enter in live mode, `--move-at` in `--once`) or when a consecutive pair rotates outside 0.8–1.2× sidereal (moved or bumped). Readings use the longest baseline in the newest segment.
- **Slew marks (quick alignment):** the user presses the Ekos slew buttons (3 presses at 20× ≈ 3.3°) between two bursts and types `s` + Enter (`--slew-at` in `--once`). That pair skips the rate check and must instead rotate 0.5–12° about an axis within 20° of the pole (a lift-and-place turns the base about the zenith and fails). One slew pair gives ≈0.3° axis uncertainty in about a minute. The tool itself never slews: the controller does not know the deck position, so only the user, watching the 130 mm marks, moves the platform. A base more than 20° off the pole needs a coarse fix (Polaris sight, north line) before slew pairs are accepted.
- **Uncertainty:** max(frame-pair scatter, 1′/θ). A reading is `withheld` (re-measure) if σ > max(1°, 0.35 × error), the pair's rate is outside 0.9–1.1× (stall, jump, early-travel creep; not applied to slew pairs), or — with 3+ bursts in the segment — any consecutive pair's axis differs from the longest-baseline axis by more than max(3σ combined, 0.35 × error) (platform settling or nudged; caught `2026-10-18/vega-track-adjusted_5`, pairs 8.2° → 1.4°).
- **History check (2026-10-25):** `../../validation/2026-10-25_polar_watch_history/` re-ran every earlier burst folder; readings match the manual analyses (e.g. 5.0°, 2.9°, 10.3°, 3.4°, 0.45°, 9.0° → 86 mm east). Unmarked fast rotations on 2026-10-18 (tilt fixes) fail the slew check (axes 29–70° from the pole), i.e. they were base moves. Limitation: at the old 232000 setting (1.37×) every tracking pair reads as "moved".
- **Advice (user preference 2026-10-24/25):** `aligned` ≤ 0.5°, `no_move` below `--move-threshold-deg` (default 2°), otherwise one **full** heading + tilt move. Heading leads with mm at the north end (L_az·tan; west error → north end east) plus the turn in degrees for reference; tilt leads with **degrees** for the user's inclinometer (axis too high → lower the north end; same angle as the axis altitude error) plus mm for reference. A component under 2σ is left alone. Without `platform_geometry.json`: angles only.
- Outputs: `run.json`, `readings.ndjson` (one record per burst), `latest.json`, `summary.md`, `solves/<burst>/` copies. Smoke run on the 2026-10-24/25 bursts: `../../validation/2026-10-25_polar_watch_smoke/`.
