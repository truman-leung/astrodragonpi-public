#!/usr/bin/env python3
"""Semi-automated polar alignment: watch a capture folder, solve each burst, print the base move.

Field use (AstroDMx in timelapse: a few 1 s FITS frames per burst, platform tracking):

    PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-project \
      --with numpy==2.5.3 --with astropy==8.0.1 \
      python polar_watch.py --watch "/Volumes/DragonSSD/Astrophotography/2026-10-25/align-north" \
      --output /new/output/dir

Keys in this terminal, typed between two bursts:
  s + Enter   you slewed the platform with Ekos (quick reading: the pair counts as a slew pair)
  Enter       you moved the base (bursts before and after the move are never paired)
With --marks-file FILE (the web app writes it) the same marks arrive as lines `slew`/`move`, each
optionally followed by an ISO UTC time; stdin keeps working alongside it.
Ctrl-C stops and writes the summary. Re-analyse a finished folder with --once (add
--move-at / --slew-at UTC ISO times for what you did between bursts).

Safety: raw frames are only read; every ASTAP run uses a copy inside the new output directory
(tracking_platesolve.solve_frame verifies the raw file and folder are unchanged). The output
directory must be new and outside the watched folder. Nothing is sent to the controller.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from pathlib import Path

import tracking_platesolve as tp
import tracking_polarwatch as pw


def _safe_label(burst_id):
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", burst_id)


def make_solver(output, *, astap_bin=None, database_dir=tp.ASTAP_DATABASE_DIR, timeout_s=tp.ASTAP_TIMEOUT_S):
    def solver_for(burst_id):
        destination = output / "solves" / _safe_label(burst_id)

        def solve(meta, hint):
            return tp.solve_frame(meta, destination, hint_ra_hours=hint[0] if hint else None,
                                  hint_dec_deg=hint[1] if hint else None, blind=hint is None,
                                  label=_safe_label(burst_id), astap_bin=astap_bin,
                                  database_dir=database_dir, timeout_s=timeout_s)
        return solve
    return solver_for


def _summary_markdown(result, solved, config):
    lines = ["# Polar watch", "", f"- Watched: `{config['watch']}`", f"- Updated: {tp.iso_utc(time.time())}",
             f"- Geometry: {config['geometry_text']}", f"- Move threshold: {config['move_threshold_deg']} deg", "",
             "## Latest", "", "```", pw.format_line(result), "```", "", "## Bursts", "",
             "|Burst|Good frames|Failed|Median time (UTC)|", "|---|---|---|---|"]
    for b in solved:
        lines.append(f"|{b['id']}|{len(b['good'])}|{len(b['failed'])}|{tp.iso_utc(b['time_unix'])}|")
    lines += ["", f"Segments (no base move inside): {result['segments']}", ""]
    for brk in result["breaks"]:
        lines.append(f"- break after {brk['after']}: {brk['reason']}")
    ut1 = (result.get("reading") or {}).get("ut1")
    if ut1:
        lines += ["", f"UT1: {ut1['basis']}, {ut1['prediction_age_days']:.0f} d past the last measured IERS day "
                      f"({ut1['iers_last_measured_utc'][:10]}, astropy-iers-data {ut1['iers_data_version']})."]
    lines += ["", "Readings use the longest baseline in the newest segment; angles measured, mm computed from the "
              "stored base geometry; uncertainty = max(frame-pair scatter, 1'/theta)."]
    return "\n".join(lines) + "\n"


class MarksFileTailer:
    """Tail a marks file: lines `slew`/`move` (optionally with an ISO UTC time) act like the keys.

    The web app writes one line per tap (`slew` = I slewed with Ekos, `move` = I moved the base);
    stdin keeps working alongside. Only complete lines are consumed, from a remembered byte offset,
    so a mark is never repeated or half-read; a missing file is tolerated (the app may create it
    after the watch starts) and a rotated/truncated file restarts from the top. A line without a
    time marks the moment it is read.
    """

    POLL_S = 0.5

    def __init__(self, path, move_marks, slew_marks, out=print):
        self.path = Path(path)
        self.move_marks = move_marks
        self.slew_marks = slew_marks
        self.out = out
        self.offset = 0
        self.pending = b""

    def _read_new_lines(self):
        try:
            with self.path.open("rb") as handle:
                if handle.seek(0, 2) < self.offset:      # rotated or truncated: start from the top
                    self.offset, self.pending = 0, b""
                handle.seek(self.offset)
                chunk = handle.read()
                self.offset = handle.tell()
        except OSError:
            return []
        self.pending += chunk
        complete, _, self.pending = self.pending.rpartition(b"\n")
        return [line for line in complete.split(b"\n") if line.strip()]

    def poll_once(self, now=None):
        """Apply every complete new line; returns how many marks were added (tests step this)."""
        now = time.time() if now is None else now
        added = 0
        for raw in self._read_new_lines():
            text = raw.decode("utf-8", "replace").strip()
            parts = text.split()
            if len(parts) > 2:
                self.out(f"  marks file: ignoring {text!r}: expected `slew`/`move` and an optional ISO time")
                continue
            word = parts[0].lower()
            stamp = now
            if len(parts) == 2:
                try:
                    stamp = tp.parse_iso_utc(parts[1], "marks file time")
                except ValueError as exc:
                    self.out(f"  marks file: ignoring {text!r}: {exc}")
                    continue
            if word in ("s", "slew"):
                self.slew_marks.append(stamp)
                self.out(f"  slew marked at {tp.iso_utc(stamp)[11:19]} UTC (marks file)")
                added += 1
            elif word in ("m", "move"):
                self.move_marks.append(stamp)
                self.out(f"  base move marked at {tp.iso_utc(stamp)[11:19]} UTC (marks file)")
                added += 1
            else:
                self.out(f"  marks file: ignoring unknown line {text!r}")
        return added

    def run(self):
        while True:
            self.poll_once()
            time.sleep(self.POLL_S)


def process(watch, output, *, solver_for, site, geometry, move_marks, move_threshold_deg, max_frames, hint,
            config, solved, slew_marks=(), now=None, out=print):
    """One pass: solve newly ready bursts, update readings. Returns the number of new bursts."""
    done = {b["id"] for b in solved}
    new = [b for b in pw.discover_bursts(watch, now if now is not None else time.time()) if b["id"] not in done]
    for burst in new:
        result_burst, hint = pw.solve_burst(burst, solver_for(burst["id"]), max_frames=max_frames, hint=hint)
        solved.append(result_burst)
        for failure in result_burst["failed"]:
            out(f"  {burst['id']}: {failure['frame']} not used: {failure['reason'][:160]}")
        result = pw.latest_reading(solved, site=site, move_marks_unix=move_marks, slew_marks_unix=slew_marks,
                                   geometry=geometry, move_threshold_deg=move_threshold_deg)
        out(f"[{tp.iso_utc(result_burst['time_unix'])[11:19]} UTC] burst {burst['id']}: "
            f"{len(result_burst['good'])} solved\n  " + pw.format_line(result).replace("\n", "\n  "))
        record = {"burst": result_burst["id"], "good": len(result_burst["good"]), "failed": result_burst["failed"],
                  **{k: result[k] for k in ("reading", "advice", "segments", "breaks")},
                  "move_marks_utc": [tp.iso_utc(m) for m in move_marks],
                  "slew_marks_utc": [tp.iso_utc(m) for m in slew_marks]}
        with (output / "readings.ndjson").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, default=str) + "\n")
        (output / "latest.json").write_text(json.dumps(record, indent=1, default=str), encoding="utf-8")
        (output / "summary.md").write_text(_summary_markdown(result, solved, config), encoding="utf-8")
    config["hint"] = hint
    return len(new)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--watch", required=True, type=Path, help="capture folder AstroDMx writes the bursts into")
    parser.add_argument("--output", required=True, type=Path, help="new output directory (never overwritten)")
    parser.add_argument("--once", action="store_true", help="process the bursts already present and exit")
    parser.add_argument("--poll-s", type=float, default=5.0, help="seconds between folder checks (live mode)")
    parser.add_argument("--max-frames", type=int, default=pw.MAX_FRAMES_PER_BURST, help="frames solved per burst")
    parser.add_argument("--hint-ra", type=float, help="approximate RA hours of the field (else the first frame solves blind)")
    parser.add_argument("--hint-dec", type=float, help="approximate Dec degrees of the field")
    parser.add_argument("--move-threshold-deg", type=float, default=pw.MOVE_THRESHOLD_DEG,
                        help="no base move is advised below this pole error (default 2.0)")
    parser.add_argument("--move-at", action="append", default=[],
                        help="UTC ISO time of a base move (repeatable; --once re-analysis)")
    parser.add_argument("--slew-at", action="append", default=[],
                        help="UTC ISO time of an Ekos slew between bursts (repeatable; --once re-analysis)")
    parser.add_argument("--marks-file", type=Path, default=None,
                        help="tail this file for `slew`/`move` marks (each optionally followed by an ISO "
                             "UTC time) as if typed at stdin; the web app writes it, stdin keeps working "
                             "(--once reads the file once instead of tailing it)")
    parser.add_argument("--geometry-file", type=Path, default=tp.GEOMETRY_PATH,
                        help=f"platform geometry JSON (default {tp.GEOMETRY_PATH})")
    parser.add_argument("--site-lat", type=float)
    parser.add_argument("--site-lon", type=float)
    parser.add_argument("--astap-bin", default=None)
    parser.add_argument("--astap-db", default=tp.ASTAP_DATABASE_DIR)
    parser.add_argument("--solve-timeout", type=float, default=tp.ASTAP_TIMEOUT_S)
    args = parser.parse_args(argv)

    watch = args.watch.resolve()
    output = args.output.resolve()
    if not watch.is_dir():
        print(f"refused: watch folder not found: {watch}", file=sys.stderr)
        return 2
    if output.exists() or args.output.is_symlink():
        print(f"refused: output already exists; use a new directory (no overwrite): {output}", file=sys.stderr)
        return 2
    if output == watch or watch in output.parents:
        print(f"refused: output must be outside the capture folder: {output}", file=sys.stderr)
        return 2
    if (args.hint_ra is None) != (args.hint_dec is None):
        print("refused: give --hint-ra and --hint-dec together", file=sys.stderr)
        return 2
    marks_file = args.marks_file.resolve() if args.marks_file is not None else None
    if marks_file is not None and marks_file.is_dir():
        print(f"refused: --marks-file {marks_file} is a directory", file=sys.stderr)
        return 2
    try:
        move_marks = [tp.parse_iso_utc(text, "--move-at") for text in args.move_at]
        slew_marks = [tp.parse_iso_utc(text, "--slew-at") for text in args.slew_at]
        geometry = tp.geometry_from_file(args.geometry_file)
    except ValueError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    site = dict(tp.SITE_DEFAULTS)
    if args.site_lat is not None:
        site.update(lat_deg=args.site_lat, source="command line")
    if args.site_lon is not None:
        site.update(lon_deg=args.site_lon, source="command line")

    output.mkdir(parents=True)
    hint = (args.hint_ra, args.hint_dec) if args.hint_ra is not None else None
    geometry_text = ("none stored: angles only" if geometry is None else
                     f"L_az {geometry['l_az_mm']:g} mm, L_alt {geometry['l_alt_mm']:g} mm ({geometry['path']})")
    config = {"watch": str(watch), "output": str(output), "site": site, "geometry_text": geometry_text,
              "move_threshold_deg": args.move_threshold_deg, "max_frames": args.max_frames,
              "marks_file": str(marks_file) if marks_file is not None else None,
              "started_utc": tp.iso_utc(time.time()), "mode": "once" if args.once else "live", "hint": hint}
    (output / "run.json").write_text(json.dumps(config, indent=1, default=str), encoding="utf-8")
    solver_for = make_solver(output, astap_bin=args.astap_bin, database_dir=args.astap_db,
                             timeout_s=args.solve_timeout)
    solved = []
    tailer = MarksFileTailer(marks_file, move_marks, slew_marks) if marks_file is not None else None
    common = dict(solver_for=solver_for, site=site, geometry=geometry, move_marks=move_marks,
                  slew_marks=slew_marks, move_threshold_deg=args.move_threshold_deg, max_frames=args.max_frames,
                  config=config, solved=solved)

    if args.once:
        if tailer is not None:
            tailer.poll_once()
        process(watch, output, hint=hint, now=time.time() + 3600.0, **common)
        if not solved:
            print("no complete bursts found")
        return 0

    def listen():
        for line in sys.stdin:
            key = line.strip().lower()
            if key in ("s", "slew"):
                slew_marks.append(time.time())
                print(f"  slew marked at {tp.iso_utc(slew_marks[-1])[11:19]} UTC: the next pair is a slew pair")
            elif key in ("", "m", "move"):
                move_marks.append(time.time())
                print(f"  base move marked at {tp.iso_utc(move_marks[-1])[11:19]} UTC: next readings start fresh")
            else:
                print("  keys: s + Enter = I slewed with Ekos; Enter = I moved the base")

    threading.Thread(target=listen, daemon=True).start()
    if tailer is not None:
        threading.Thread(target=tailer.run, daemon=True).start()
    marks_note = (f"\n  marks file {marks_file}: `slew`/`move` lines (optional ISO time) do the same"
                  if tailer is not None else "")
    print(f"watching {watch}\n  geometry: {geometry_text}\n"
          "  s + Enter after an Ekos slew; Enter after a base move; Ctrl-C to stop" + marks_note)
    try:
        while True:
            process(watch, output, hint=config["hint"], **common)
            time.sleep(args.poll_s)
    except KeyboardInterrupt:
        print("\nstopped; summary in", output / "summary.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
