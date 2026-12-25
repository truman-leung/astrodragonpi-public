#!/usr/bin/env python3
"""Mark a true north-south (or east-west) floor line from a building-edge bearing.

Give it two (or more) ``lat,lon`` pairs copied from Google Maps satellite view
along a long straight building edge that is parallel to the balcony wall, the
balcony side of the wall, and the baseline D.  It reports the edge bearing, its
uncertainty, the perpendicular offset ``s = D*tan(alpha)``, plain-language
marking steps and an ASCII sketch, then reminds you to tape the foot positions
and to refine the heading with plate-solve alignment.

Typical use (site: balcony on the WEST side of the wall):

    PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-project --with numpy==2.5.3 \
      python north_line.py \
      "45.39410276815561,-75.71519727195536" "45.39416182904141,-75.71518486061980" \
      "45.39409114961384,-75.71519934051130" "45.39423396069984,-75.71516969120970" \
      --balcony-side W --confirm-parallel \
      --baseline-mm 1000 --baseline-mm 2000 \
      --output /path/to/new-output-dir

Add ``--record-wall-bearing`` to also merge the measured wall bearing into
``../../platform_controller/platform_geometry.json`` (existing keys preserved;
base-geometry fields are never touched).

Nothing is ever overwritten: ``--output`` must be a new or empty directory, and
``--record-wall-bearing`` refuses to refresh an existing value without
``--wall-bearing-update``.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from tracking_northline import (
    BASELINE_MM_DEFAULT,
    CLICK_ERROR_M_DEFAULT,
    CARDINAL_4,
    GEOMETRY_PATH_DEFAULT,
    OFFSET_ERROR_MM_DEFAULT,
    NorthLineError,
    build_results,
    parse_point,
    record_wall_bearing,
    write_outputs,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("points", nargs="*", metavar="lat,lon",
                        help="two or more 'lat,lon' decimal-degree points, in pairs along the building edge "
                             "(longest straight run; same level)")
    parser.add_argument("--balcony-side", choices=sorted(CARDINAL_4),
                        help="which side of the wall the balcony is on (N/E/S/W); required for the offset")
    parser.add_argument("--confirm-parallel", action="store_true",
                        help="confirm the balcony wall/railing is parallel to the building edge "
                             "(recorded as a user assertion; warned if absent)")
    parser.add_argument("--parallel-assertion", help="free-text wording of the parallel statement to record")
    parser.add_argument("--coordinate-source", default=None,
                        help="where the coordinates came from (default: Google Maps satellite-view right-click)")
    parser.add_argument("--click-error-m", type=float, default=CLICK_ERROR_M_DEFAULT,
                        help=f"click placement error e in metres (default {CLICK_ERROR_M_DEFAULT})")
    parser.add_argument("--baseline-mm", type=float, action="append", default=None,
                        help=f"baseline D along the wall in mm, repeatable (default {BASELINE_MM_DEFAULT:g})")
    parser.add_argument("--offset-error-mm", type=float, default=OFFSET_ERROR_MM_DEFAULT,
                        help=f"measuring error delta in the offset in mm (default {OFFSET_ERROR_MM_DEFAULT:g})")
    parser.add_argument("--output", required=True, type=Path, help="new (or empty) output directory")
    parser.add_argument("--record-wall-bearing", action="store_true",
                        help="merge the measured wall bearing into the platform geometry JSON")
    parser.add_argument("--wall-bearing-update", action="store_true",
                        help="refresh an existing wall_bearing entry in the geometry JSON")
    parser.add_argument("--geometry-file", type=Path, default=GEOMETRY_PATH_DEFAULT,
                        help=f"platform geometry JSON (default {GEOMETRY_PATH_DEFAULT})")
    parser.add_argument("--assumption", action="append", default=[],
                        help="extra assumption text to record (repeatable)")
    args = parser.parse_args(argv)

    try:
        if len(args.points) % 2:
            raise NorthLineError(
                f"coordinate points must come in pairs; got {len(args.points)} (an odd number). "
                "Supply both ends of the edge, e.g. 'lat,lon lat,lon'.")
        if len(args.points) < 2:
            raise NorthLineError("need at least one coordinate pair (two 'lat,lon' points)")
        if args.balcony_side is None:
            raise NorthLineError(
                "balcony side not supplied: I need to know which side of the wall the balcony is on "
                "(N, E, S or W) so the offset is marked on the floor rather than inside the wall. "
                "Re-run with --balcony-side {N|E|S|W}.")
        if args.click_error_m <= 0:
            raise NorthLineError("click error e must be positive")
        if args.offset_error_mm < 0:
            raise NorthLineError("offset measuring error must be non-negative")
        baselines = args.baseline_mm if args.baseline_mm else [BASELINE_MM_DEFAULT]
        if any(d <= 0 for d in baselines):
            raise NorthLineError("baseline D must be positive")

        points = [parse_point(tok) for tok in args.points]
        results = build_results(
            points=points, balcony_side=args.balcony_side, parallel_confirmed=args.confirm_parallel,
            click_error_m=args.click_error_m, baselines_mm=baselines, offset_error_mm=args.offset_error_mm,
            parallel_assertion=args.parallel_assertion, coordinate_source=args.coordinate_source,
            extra_assumptions=args.assumption)

        outputs = write_outputs(args.output, results)

        if args.record_wall_bearing:
            combined = results["computed"]["bearing"]
            updated = record_wall_bearing(
                args.geometry_file, bearing_deg=combined["bearing_deg_east_of_north"],
                uncertainty_deg=combined["combined_uncertainty_worst_case_deg"],
                pair_count=combined["pair_count"],
                source=(results["assumptions"]["coordinate_source"] + "; "
                        + combined["weighting"] + f"; {combined['pair_count']} pair(s)"),
                update=args.wall_bearing_update)
            outputs["geometry_json"] = str(args.geometry_file)
            print(f"recorded wall_bearing {updated['fields']['wall_bearing']['value']} deg in {args.geometry_file}")
    except NorthLineError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    combined = results["computed"]["bearing"]
    print(f"\nbearing: {combined['bearing_deg_east_of_north']:.2f} deg east of north "
          f"(pairs: {', '.join(f'{b:.3f}' for b in combined['pair_bearings_deg'])}; "
          f"spread {combined['spread_deg']:.3f} deg; uncertainty "
          f"{combined['combined_uncertainty_worst_case_deg']:.2f} deg worst case / "
          f"{combined['combined_uncertainty_single_click_deg']:.2f} deg e/L)")
    for key, plan in results["computed"]["direction"].items():
        print(f"{key}: s = {plan['offset_mm']:.1f} mm (alpha {plan['alpha_deg']:.3f} deg), "
              f"A->B toward the {plan['a_to_b_end']} end, offset toward {plan['offset_compass_8']}, "
              f"A->C points true {plan['true_direction']}")
    if results["computed"]["direction"]:
        first = next(iter(results["computed"]["direction"].values()))
        print("\n" + first["sketch"] + "\n")
    for w in results["warnings"]:
        print(f"warning: {w}", file=sys.stderr)
    print(f"results: {outputs['results_json']}")
    print(f"report:  {outputs['report_md']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
