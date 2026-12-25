#!/usr/bin/env python3
"""Guided two-frame / three-frame plate-solve alignment check (CLI over tracking_platesolve).

Typical use (slew pair, let this tool run ASTAP on copies):

    PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-project \
      --with numpy==2.5.3 --with astropy==8.0.1 \
      python platesolve_alignment.py --mode slew \
      --frame-a "<A original>.fits" --frame-b "<B original>.fits" \
      --commanded-slew 10 --confirm-within-marks \
      --hint-ra 18.895253 --hint-dec 33.167833 \
      --solve --output /path/to/new-output-dir

Three-frame triplet (add the mid-slew frame C; in slew mode --commanded-slew is the
FULL A->C span, and the travel check covers that span):

    ... --mode slew \
      --frame-a "<A>.fits" --frame-b "<mid>.fits" --frame-c "<C>.fits" \
      --commanded-slew 7 --confirm-within-marks \
      --hint-ra 18.895253 --hint-dec 33.167833 \
      --solve --output /path/to/new-output-dir

Tracking pair from the ASTAP GUI log lines I paste (no pixels needed):

    ... --mode tracking --frame-a ... --frame-b ... \
      --log-a "<log text or file, frame A>" --log-b "<log text or file, frame B>" \
      --time-a 2026-09-17T04:56:17.216 --time-b 2026-09-17T05:11:19.553 \
      --output /path/to/new-output-dir

Plan only (print the exact copy+solve commands; never solve the raw path):

    ... --mode tracking --frame-a ... --frame-b ... --plan --output ...

Safety: raw captures are only ever read; every ASTAP run uses a byte-identical
copy inside the new output directory, and the raw file's size/mtime/sha256 and
its directory listing are verified unchanged around each solve. This tool never
commands the controller and never edits the controller or ASTAP configuration.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

from tracking_platesolve import (
    ASTAP_BIN,
    ASTAP_DATABASE_DIR,
    ASTAP_TIMEOUT_S,
    CAMERA_DEFAULTS,
    GEOMETRY_PATH,
    MARKED_TRAVEL_DEG_DEFAULT,
    MARKED_TRAVEL_SOURCE_DEFAULT,
    SIDEREAL_RATE_ARCSEC_S,
    SITE_DEFAULTS,
    AstapSolveError,
    frame_metadata,
    geometry_from_file,
    iso_utc,
    jump_check,
    parse_astap_log,
    parse_iso_utc,
    parse_wcs_keywords,
    render_markdown,
    render_three_frame_markdown,
    run_alignment,
    run_three_frame_alignment,
    solve_frame,
    solve_plan,
    store_geometry,
    travel_check,
    write_outputs,
    write_plan,
    wcs_from_keywords,
)


def _read_spec(spec, *, split_separators=False):
    """A CLI spec is a file path when it exists, otherwise literal pasted text."""
    path = Path(spec)
    if path.is_file():
        return path.read_text(encoding="utf-8", errors="replace"), str(path)
    text = spec
    if split_separators:
        text = text.replace(";", "\n").replace(",", "\n")
    return text, "pasted text"


def _frame_wcs_from_spec(spec, *, width, height, label, kind):
    text, source = _read_spec(spec, split_separators=(kind == "wcs"))
    if kind == "wcs":
        return wcs_from_keywords(parse_wcs_keywords(text), where=f"{label} WCS ({source})")
    return parse_astap_log(text, width=width, height=height, where=f"{label} ASTAP log ({source})")


def _time_from_wcs(wcs, label):
    if wcs.get("date_obs") and wcs.get("exposure_s") is not None:
        return parse_iso_utc(wcs["date_obs"], f"{label} DATE-OBS") + float(wcs["exposure_s"]) / 2.0
    return None


def _hint_pair(args, frame_wcs, other_wcs):
    hours = args.hint_ra
    dec = args.hint_dec
    if hours is not None and dec is not None:
        return hours, dec
    for candidate in (frame_wcs, other_wcs):
        if candidate:
            return candidate["crval"][0] / 15.0, candidate["crval"][1]
    return None


def _resolve_frame(args, label, *, output_dir, solve_this, blind, hints, warnings):
    key = label.lower()
    path = getattr(args, f"frame_{key}")
    metadata = frame_metadata(path) if path else None
    wcs_spec = getattr(args, f"wcs_{key}")
    log_spec = getattr(args, f"log_{key}")
    width = args.width or (metadata["width"] if metadata else CAMERA_DEFAULTS["width"])
    height = args.height or (metadata["height"] if metadata else CAMERA_DEFAULTS["height"])

    frame = {"label": label}
    solve_record = None
    frame_wcs = None
    wcs_source = None
    if wcs_spec:
        frame_wcs = _frame_wcs_from_spec(wcs_spec, width=width, height=height, label=label, kind="wcs")
        wcs_source = f"user-supplied WCS ({frame_wcs['source']})"
    elif log_spec:
        frame_wcs = _frame_wcs_from_spec(log_spec, width=width, height=height, label=label, kind="log")
        wcs_source = f"ASTAP GUI log lines ({frame_wcs['source']})"
    if solve_this:
        if metadata is None:
            raise ValueError(f"--solve needs an original frame for {label} (--frame-{key})")
        hint_ra, hint_dec = hints
        if hint_ra is None and not blind:
            raise ValueError(f"no RA/Dec hint available for solving {label}; pass --hint-ra/--hint-dec, supply "
                             "the other frame's solution/WCS, or use --blind")
        record = solve_frame({"name": metadata["name"], "path": metadata["path"]},
                             output_dir / "astap", hint_ra_hours=hint_ra, hint_dec_deg=hint_dec,
                             blind=bool(blind), label=key, astap_bin=args.astap_bin,
                             database_dir=args.astap_db, timeout_s=args.solve_timeout)
        solve_record = record
        frame_wcs = record["wcs"] if frame_wcs is None else frame_wcs
        wcs_source = wcs_source or f"ASTAP solve of a byte-identical copy ({record['wcs_path']})"

    if frame_wcs is None:
        raise ValueError(f"{label}: no WCS available; pass --wcs-{key} or --log-{key}, or --solve")

    if metadata is not None:
        frame.update(metadata)
        frame["path"] = metadata["path"]
        if frame_wcs.get("width") and (frame_wcs["width"], frame_wcs["height"]) != (metadata["width"], metadata["height"]):
            raise ValueError(f"{label}: WCS size {frame_wcs['width']}x{frame_wcs['height']} differs from the capture "
                             f"{metadata['width']}x{metadata['height']}")
        wcs_time = _time_from_wcs(frame_wcs, label)
        if wcs_time is not None and abs(wcs_time - metadata["time_unix"]) > 0.5:
            raise ValueError(f"{label}: WCS DATE-OBS/EXPTIME time {iso_utc(wcs_time)} does not match the capture "
                             f"{metadata['time_utc']}; probably the wrong .wcs for this frame")
    else:
        time_spec = getattr(args, f"time_{key}")
        frame["name"] = f"{key} (no pixels)"
        frame["path"] = None
        frame["width"], frame["height"] = width, height
        frame["exposure_s"] = frame_wcs.get("exposure_s")
        if time_spec:
            frame["time_unix"] = parse_iso_utc(time_spec, f"--time-{key}")
        else:
            frame["time_unix"] = _time_from_wcs(frame_wcs, label)
        if frame["time_unix"] is None:
            raise ValueError(f"{label}: no frame time; pass --time-{key} as UTC (DATE-OBS + EXPTIME/2, e.g. "
                             "'2026-09-17T04:56:17.216')")
        frame["time_utc"] = iso_utc(frame["time_unix"])
        warnings.append(f"{label}: WCS accepted without pixel data; the WCS sign check cannot be re-measured")

    frame["wcs"] = frame_wcs
    frame["wcs_source"] = wcs_source
    frame["solve"] = solve_record
    return frame


def _marked_travel(args):
    if args.marked_travel_deg is not None:
        return args.marked_travel_deg, f"user-supplied --marked-travel-deg on the command line"
    if args.observing_setup:
        try:
            data = json.loads(Path(args.observing_setup).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"{args.observing_setup}: unreadable observing_setup JSON: {exc}") from exc
        text = data.get("platform", {}).get("installed_sector_design", {}).get("operating_travel_limit")
        match = re.search(r"about\s+([\d.]+)\s*min", str(text or ""))
        if not match:
            raise ValueError(f"{args.observing_setup}: cannot read a travel duration in minutes from "
                             f"operating_travel_limit={text!r}")
        minutes = float(match.group(1))
        return (minutes * SIDEREAL_RATE_ARCSEC_S / 60.0,
                f"derived from {args.observing_setup}: operating_travel_limit={text!r} "
                f"({minutes:g} min of sidereal rotation)")
    return MARKED_TRAVEL_DEG_DEFAULT, MARKED_TRAVEL_SOURCE_DEFAULT


def _geometry(args):
    provided = [args.l_az_mm is not None, args.l_alt_mm is not None, args.feet_adjustable is not None]
    if any(provided) and not all(provided):
        raise ValueError("supply L_az, L_alt and feet adjustability together (--l-az-mm/--l-alt-mm/--feet-adjustable)")
    path = Path(args.geometry_file) if args.geometry_file else GEOMETRY_PATH
    if all(provided):
        feet = {"yes": True, "no": False, "unknown": "unknown"}[args.feet_adjustable]
        source = f"user-supplied via platesolve_alignment CLI, {iso_utc(time.time())}"
        return store_geometry(path, l_az_mm=args.l_az_mm, l_alt_mm=args.l_alt_mm, feet_adjustable=feet,
                              source=source, update=args.geometry_update)
    geometry = geometry_from_file(path)
    if geometry is None and not Path(path).exists():
        return None
    return geometry


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=("slew", "tracking"), required=True,
                        help="slew pair (preferred, polar alignment) or tracking pair (rate diagnostic)")
    parser.add_argument("--output", required=True, type=Path,
                        help="New output directory; existing output is never overwritten")
    parser.add_argument("--frame-a", type=Path, help="Frame A original AstroDMx capture (never an r_* file)")
    parser.add_argument("--frame-b", type=Path, help="Frame B original AstroDMx capture (never an r_* file)")
    parser.add_argument("--frame-c", type=Path, help="Optional third original capture for three-frame mode (mid-slew)")
    parser.add_argument("--wcs-a", help="Frame A .wcs/.ini file or pasted CRVAL1=...,CD1_1=... text")
    parser.add_argument("--wcs-b", help="Frame B .wcs/.ini file or pasted keyword text")
    parser.add_argument("--wcs-c", help="Frame C .wcs/.ini file or pasted keyword text (three-frame mode)")
    parser.add_argument("--log-a", help="Frame A ASTAP GUI log (file path or pasted two lines)")
    parser.add_argument("--log-b", help="Frame B ASTAP GUI log (file path or pasted two lines)")
    parser.add_argument("--log-c", help="Frame C ASTAP GUI log (file path or pasted two lines)")
    parser.add_argument("--time-a", help="Frame A UTC time (DATE-OBS + EXPTIME/2) when no FITS header is available")
    parser.add_argument("--time-b", help="Frame B UTC time when no FITS header is available")
    parser.add_argument("--time-c", help="Frame C UTC time when no FITS header is available")
    parser.add_argument("--width", type=int, help=f"image width for log-line CRPIX (default {CAMERA_DEFAULTS['width']})")
    parser.add_argument("--height", type=int, help=f"image height for log-line CRPIX (default {CAMERA_DEFAULTS['height']})")
    parser.add_argument("--solve", nargs="?", const="all", choices=("all", "a", "b", "c", "both"), default=None,
                        help="run ASTAP on a COPY of the selected original frames (default: all supplied; "
                             "'both' keeps the original A+B behaviour)")
    parser.add_argument("--blind", action="store_true", help="blind solve (-r 180) instead of RA/Dec hints")
    parser.add_argument("--hint-ra", type=float, help="approximate RA in hours for the solve hint")
    parser.add_argument("--hint-dec", type=float, help="approximate Dec in degrees for the solve hint")
    parser.add_argument("--plan", action="store_true",
                        help="write/print the exact copy+solve commands and stop; never solves by itself")
    parser.add_argument("--astap-bin", default=None,
                        help="ASTAP executable; default probes astap_cli (PATH, repo root, /usr/local/bin) and "
                             f"uses it only if it launches, else the GUI bundle {ASTAP_BIN}")
    parser.add_argument("--astap-db", default=ASTAP_DATABASE_DIR, help=f"star database directory (default {ASTAP_DATABASE_DIR})")
    parser.add_argument("--solve-timeout", type=float, default=ASTAP_TIMEOUT_S, help="ASTAP timeout seconds")
    parser.add_argument("--site-lat", type=float, help=f"site latitude degrees (default {SITE_DEFAULTS['lat_deg']})")
    parser.add_argument("--site-lon", type=float, help=f"site longitude degrees (default {SITE_DEFAULTS['lon_deg']})")
    parser.add_argument("--site-height", type=float, help=f"site height metres (default {SITE_DEFAULTS['height_m']})")
    parser.add_argument("--commanded-slew", type=float,
                        help="commanded platform slew in degrees (slew mode, required; three-frame mode: the "
                             "FULL A->C span)")
    parser.add_argument("--confirm-within-marks", action="store_true",
                        help="confirm with the user that the slew stays inside the physically marked interval (slew mode)")
    parser.add_argument("--marked-travel-deg", type=float, help="available marked travel in degrees (default 17.8)")
    parser.add_argument("--observing-setup", type=Path,
                        help="observing_setup.json to read the marked travel from, instead of --marked-travel-deg")
    parser.add_argument("--active-steps-per-degree", type=float,
                        help="confirmed ACTIVE steps/degree for the conditional rate suggestion")
    parser.add_argument("--active-source", help="confirmed source of the active value, e.g. 'Config.h' or 'NV (EEPROM)'")
    parser.add_argument("--geometry-file", type=Path, help=f"platform geometry JSON (default {GEOMETRY_PATH})")
    parser.add_argument("--l-az-mm", type=float, help="user-supplied pivot-to-azimuth-foot distance in mm (stored once)")
    parser.add_argument("--l-alt-mm", type=float, help="user-supplied north-south support distance in mm (stored once)")
    parser.add_argument("--feet-adjustable", choices=("yes", "no", "unknown"), help="are the platform feet adjustable")
    parser.add_argument("--geometry-update", action="store_true", help="replace an existing geometry JSON")
    parser.add_argument("--sign-attested", help="attestation text when no pixels are available for the WCS sign check")
    parser.add_argument("--sign-tolerance-px", type=float, help="override the sign-check tolerance in native px")
    parser.add_argument("--jump-check", choices=("auto", "skip"), default="auto",
                        help="tracking-mode jump check via ~30 s FPN-subtracted cross-correlation (default auto)")
    parser.add_argument("--jump-step-s", type=float, default=30.0, help="jump-check sampling cadence seconds")
    parser.add_argument("--jump-threshold-px", type=float, default=6.0, help="jump-check step threshold in native px")
    args = parser.parse_args(argv)

    warnings = []
    output = args.output.resolve()
    if output.exists() or args.output.is_symlink():
        print(f"refused: output already exists; use a new directory (no overwrite): {output}", file=sys.stderr)
        return 2

    try:
        site = dict(SITE_DEFAULTS)
        overrides = []
        if args.site_lat is not None:
            site["lat_deg"] = args.site_lat
            overrides.append(f"lat_deg={args.site_lat!r}")
        if args.site_lon is not None:
            site["lon_deg"] = args.site_lon
            overrides.append(f"lon_deg={args.site_lon!r}")
        if args.site_height is not None:
            site["height_m"] = args.site_height
            overrides.append(f"height_m={args.site_height!r}")
        if overrides:
            site["source"] = (f"user-supplied on the command line: {', '.join(overrides)}; "
                              f"the default site source was: {SITE_DEFAULTS['source']}")

        if args.plan:
            if not (args.frame_a and args.frame_b):
                raise ValueError("--plan needs both original frames (--frame-a/--frame-b)")
            plan_frames = [frame_metadata(args.frame_a), frame_metadata(args.frame_b)]
            if args.frame_c is not None:
                plan_frames.append(frame_metadata(args.frame_c))
            plan = solve_plan(output_dir=output, frames=plan_frames,
                              hints={"a": (args.hint_ra, args.hint_dec), "b": (args.hint_ra, args.hint_dec),
                                     "c": (args.hint_ra, args.hint_dec)},
                              blind=args.blind, astap_bin=args.astap_bin, database_dir=args.astap_db)
            write_plan(output, plan)
            for entry in plan["entries"]:
                print(f"cp \"{entry['source']}\" \"{entry['copy_path']}\"")
                print(entry["command_text"])
            print(plan["next_step"])
            return 0

        travel = None
        marked_deg, marked_source = _marked_travel(args)
        if args.mode == "slew":
            if args.commanded_slew is None:
                raise ValueError("slew mode requires the commanded platform slew: --commanded-slew DEG")
            travel = travel_check(args.commanded_slew, marked_travel_deg=marked_deg,
                                  marked_travel_source=marked_source,
                                  confirmed_within_marks=True if args.confirm_within_marks else None)
            if travel["status"] == "refused":
                print("refused: " + "; ".join(travel["advice"]), file=sys.stderr)
                return 2

        solve_enabled = args.solve is not None
        solve_a = solve_enabled and args.solve in ("all", "both", "a")
        solve_b = solve_enabled and args.solve in ("all", "both", "b")
        solve_c = solve_enabled and args.solve in ("all", "c")
        three_frame = args.frame_c is not None or args.wcs_c is not None or args.log_c is not None
        frame_a = _resolve_frame(args, "A", output_dir=output, solve_this=solve_a, blind=args.blind,
                                 hints=(args.hint_ra, args.hint_dec), warnings=warnings)
        hints_b = _hint_pair(args, None, frame_a["wcs"])
        frame_b = _resolve_frame(args, "B", output_dir=output, solve_this=solve_b, blind=args.blind,
                                 hints=hints_b, warnings=warnings)
        frame_c = None
        if three_frame:
            hints_c = _hint_pair(args, None, frame_b["wcs"])
            frame_c = _resolve_frame(args, "C", output_dir=output, solve_this=solve_c, blind=args.blind,
                                     hints=hints_c, warnings=warnings)

        jump = None
        endpoint = frame_c if (three_frame and frame_c is not None and frame_c.get("path")) else frame_b
        if args.mode == "tracking" and args.jump_check == "auto" and frame_a.get("path") and endpoint.get("path"):
            if Path(frame_a["path"]).parent == Path(endpoint["path"]).parent:
                try:
                    jump = jump_check(frame_a, endpoint, step_s=args.jump_step_s,
                                      threshold_px=args.jump_threshold_px)
                except (ValueError, OSError) as exc:
                    warnings.append(f"jump check not run: {exc}")
                    jump = None
            else:
                warnings.append("jump check not run: frames come from different capture folders")
        elif args.mode == "tracking":
            warnings.append("jump check skipped (--jump-check skip or no pixels available)")

        geometry = _geometry(args)
        shared = dict(site=site, commanded_slew_deg=args.commanded_slew,
                      marked_travel_deg=marked_deg, marked_travel_source=marked_source,
                      slew_within_marks_confirmed=True if args.confirm_within_marks else None,
                      active_steps_per_degree=args.active_steps_per_degree, active_source=args.active_source,
                      geometry=geometry, sign_attested=args.sign_attested,
                      sign_tolerance_px=args.sign_tolerance_px, jump=jump,
                      extra_assumptions=[{"label": "warnings", "detail": "; ".join(warnings) or "none",
                                          "source": "platesolve_alignment CLI"}] if warnings else ())
        if three_frame:
            results = run_three_frame_alignment(mode=args.mode, frame_a=frame_a, frame_b=frame_b,
                                                frame_c=frame_c, **shared)
        else:
            results = run_alignment(mode=args.mode, frame_a=frame_a, frame_b=frame_b, **shared)
        results["warnings"] = warnings
        results["output_dir"] = str(output)
        outputs = write_outputs(output, results)
        print(render_three_frame_markdown(results) if three_frame else render_markdown(results), end="")
        print(f"\nresults: {outputs['results_json']}")
        print(f"report:  {outputs['report_md']}")
        return 0 if results["status"] == "ok" else 1
    except (ValueError, AstapSolveError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except ImportError as exc:
        print(f"error: astropy is required for the attitude computation ({exc}); run with "
              "--with astropy==8.0.1", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
