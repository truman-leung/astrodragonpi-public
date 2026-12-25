---
title: "Plan amendments"
status: historical
summary: "Millimetre corrections added to solve_timelapse.py."
read_when: "Only for history."
---

> Historical design spec from the first ADP session (names may predate the AstroDragonPi rename: astropi -> astrodragonpi, astropi-* -> dragon-*, ASTROPI_* -> ADP_*). The code and README are authoritative.

# Amendments to local://astropi-pi4-setup-plan.md (authoritative where they differ)

## A. User amendment: north-align timelapse also reports mm corrections

`pi/solve_timelapse.py` (additive only; all existing printout and summary.json keys unchanged):
- New optional flags, same names/semantics/validation as `platesolve_alignment.py`:
  `--l-az-mm MM`, `--l-alt-mm MM`, `--feet-adjustable {yes,no,unknown}` (all three together), `--geometry-update`
  (replace stored geometry), plus `--geometry-file PATH` (same as the toolkit; default = toolkit
  `GEOMETRY_PATH` = `/Volumes/DragonSSD/Astrophotography/platform_controller/platform_geometry.json`, which does not exist yet).
- Given the three geometry flags it stores the geometry via `tp.store_geometry` exactly like
  `platesolve_alignment._geometry()` (refuses to replace an existing file without `--geometry-update`; usage errors exit 2), then uses it.
  Otherwise it loads `tp.geometry_from_file`.
- Per burst pair, axis = the pair's median `alt_error_deg`, `az_error_angle_deg_west`, `az_error_sky_deg_west`;
  `summary['pairs'][pair]['physical_correction'] = tp.physical_correction(axis, geometry)` (or `null` with no geometry).
- Prints one line per pair: `correction <pair>: altitude: <toolkit altitude direction text>[ (halved: re-measure)]; azimuth: <toolkit azimuth direction text>[ (halved: re-measure)]; <toolkit feet note>`.
  Toolkit wording examples: "axis is too high by 0.23 deg: LOWER the north end by 4 mm", "axis points 9.03 deg west of the pole: swing the north end of the base EAST by 52 mm about the south pivot (turn the base clockwise as seen from above)".
  The toolkit halves any correction whose angle exceeds 2 deg (`apply_mm` already halved, `half_applied` true) → "halved: re-measure".
- No geometry: prints "no base geometry stored: run once with --l-az-mm X --l-alt-mm Y --feet-adjustable yes|no|unknown (angles only this run)".
- Toolkit definitions (from `tp.store_geometry`):
  - L_az = "horizontal distance from the south pivot to the azimuth reference foot" (mm)
  - L_alt = "north-south distance between the south support and the north feet line" (mm)
  - feet_adjustable: are the platform feet adjustable (yes/no/unknown; "no" → change north support height with shims)
- Toolkit procedure: apply ONE correction, re-measure, iterate; target total error under 0.5 deg; mark the corrected foot positions on the floor with tape.
- `astropi-align-timelapse` passes these flags through unchanged. Geometry is stored once (first run); later runs reuse it.

## B. Implementation deviations (evidence-based)
1. Deploy copies the pi dir with `rsync -a --delete --exclude '._*' /Volumes/DragonSSD/astropi/pi/ astronaut@astroarch.local:astropi-pi/`
   instead of `scp -r` (scp into an existing dir nests `pi/` on re-runs; `._*` are macOS AppleDouble files on exFAT). rsync ships on AstroArch.
2. VNC drop-in keeps AstroArch's stock flags: `ExecStart=<x0vncserver> -AlwaysShared -CompareFB 0 -display :0 -SecurityTypes VncAuth -rfbauth /root/.vnc/passwd`
   (stock unit uses `-SecurityTypes None`; `-AlwaysShared` lets Mac + iPhone connect together). The noVNC page then asks for the same password.
3. AstroArch's image ships AstroDMx as package `astro_dmx` (astroarch_build.sh). Missing-AstroDMx hint: `sudo pacman -S astro_dmx`, else `paru -S astrodmx-capture`.
4. `mac/lib-host.sh` probes with `-o StrictHostKeyChecking=accept-new` so the first hotspot (10.42.0.1) connection does not fail on an unknown host key.
5. `astropi-align-timelapse`: if solve_timelapse.py exits 2 (usage error / fewer than two bursts) before any solve output exists, the wrapper removes the fresh output dir it just created, so the same `--label` can be retried. Existing outputs are still never touched.
6. Provision: on hotspot password change the new password applies after the reboot.
