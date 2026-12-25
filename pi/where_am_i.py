"""Where am I? — one frame, one plate solve, the pointing written to a new validation directory.

The Pi tool behind `dragon-whereami` (spec 09 T10). Without a FITS argument it takes one 1 s frame
through `dragon-capture whereami --frames 1 --bursts 1 --json` (that capture is kept like any other;
`ADP_CAPTURE_CMD` replaces the command in tests). With a FITS frame it solves that file instead
(original names only: AstroDMx by default, Ekos with `--name-check ekos`). The solve is the toolkit's
own `tp.solve_frame` — copy-only, the raw file and its directory listing verified unchanged, `--radius-deg`
and `--name-check` are T11's keyword arguments — so no solver code lives here.

Output (the wrapper prepares the directory and copies this script into `$OUT/scripts/`):
  `whereami.json`  the result: spec 09 section 5.11 fields, `status`/`reason`/`prerequisites`/
                   `limitations` and the toolkit's `measured`/`computed`/`assumptions` labels
  `solves/`        the byte-identical solve copy plus ASTAP's `.wcs`/`.ini`
`ADP_OUTPUT` overrides the output directory (the wrapper passes it; test-only standalone).

Exit codes: 0 solved, 1 runtime failure (capture or solve), 2 usage/refusal, 130 interrupted.
"""
import argparse
import inspect
import json
import math
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

ANALYSIS = os.environ.get('ADP_ANALYSIS', '/home/astronaut/astrodragonpi-toolkit/current/stars/2026-10-06/analysis')
sys.path.insert(0, ANALYSIS)
import tracking_platesolve as tp

CAPTURE_TIMEOUT_S = 120.0
CAPTURE_OBJECT = 'whereami'


class CaptureError(Exception):
    """The fresh capture produced no usable frame (dragon-capture failed or reported no burst)."""


def parse_args(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('fits', nargs='?', type=Path,
                    help='an original FITS frame; omit to capture one now through dragon-capture')
    ap.add_argument('--hint-ra', type=float, help='approximate RA in hours for the solve hint (with --hint-dec)')
    ap.add_argument('--hint-dec', type=float, help='approximate Dec in degrees for the solve hint (with --hint-ra)')
    ap.add_argument('--radius-deg', type=float, default=tp.ASTAP_RADIUS_HINT_DEG,
                    help=f'ASTAP hint-search radius in degrees (default {tp.ASTAP_RADIUS_HINT_DEG:g})')
    ap.add_argument('--blind', action='store_true', help='blind solve (no hint; minutes on the Pi)')
    ap.add_argument('--json', action='store_true', help='print the result JSON as the last stdout line')
    ap.add_argument('--name-check', choices=tp.NAME_CHECKS, default='astrodmx',
                    help="frame-name rule: 'astrodmx' (...__NNNNNN__HH-MM-SS__data.fits) or 'ekos' "
                         "(Light_001.fits, an Ekos capture; still refuses r_* and ._*)")
    args = ap.parse_args(argv)
    hints_given = args.hint_ra is not None and args.hint_dec is not None
    if (args.hint_ra is None) != (args.hint_dec is None):
        ap.error('pass both --hint-ra and --hint-dec')
    if args.blind == hints_given:
        ap.error('pass either --hint-ra/--hint-dec or --blind (exactly one of the two)')
    if args.fits is None and args.name_check != 'astrodmx':
        ap.error('--name-check applies to a given FITS frame; a fresh capture always has an AstroDMx name')
    if args.radius_deg != tp.ASTAP_RADIUS_HINT_DEG and not hints_given:
        ap.error('--radius-deg applies to a hinted solve; pass --hint-ra and --hint-dec')
    if not args.radius_deg > 0:
        ap.error('--radius-deg must be > 0')
    return args


def resolve_output_dir():
    """The wrapper's output directory: ADP_OUTPUT when set, else where this script was copied."""
    out = Path(os.environ.get('ADP_OUTPUT') or Path(__file__).resolve().parents[1])
    if not out.is_dir():
        print(f'{out}: output directory not found (run through the dragon-whereami wrapper, or set ADP_OUTPUT)',
              file=sys.stderr)
        sys.exit(2)
    return out


def refuse_existing(out):
    for name in ('whereami.json', 'solves'):
        if (out / name).exists():
            print(f'refused: {out / name} exists: use a new --label', file=sys.stderr)
            sys.exit(2)


def capture_frame():
    """One fresh frame through dragon-capture; returns its path, or raises CaptureError."""
    command = shlex.split(os.environ.get('ADP_CAPTURE_CMD', 'dragon-capture'))
    command += [CAPTURE_OBJECT, '--frames', '1', '--bursts', '1', '--json']
    print(f'capturing one {CAPTURE_OBJECT} frame: {" ".join(command)}')
    try:
        proc = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              errors='replace', timeout=CAPTURE_TIMEOUT_S)
    except OSError as exc:
        raise CaptureError(f'could not run {command[0]}: {exc}') from exc
    except subprocess.TimeoutExpired as exc:
        raise CaptureError(f'{command[0]} timed out after {CAPTURE_TIMEOUT_S:g} s') from exc
    for line in proc.stderr.strip().splitlines():
        print(f'capture: {line}', file=sys.stderr)
    burst = None
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line.startswith('{'):
            if line:
                print(f'capture: {line}')
            continue
        try:
            record = json.loads(line)
        except ValueError:
            print(f'capture: {line}')
            continue
        if isinstance(record, dict) and record.get('frames'):
            burst = record
    if proc.returncode != 0 or burst is None:
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-3:]
        raise CaptureError(f'capture failed (exit {proc.returncode}): {" | ".join(tail) or "no burst record"}')
    frame = Path(burst['path']) / burst['frames'][0]['name']
    if not frame.is_file():
        raise CaptureError(f'capture reported {frame}, which does not exist')
    return frame


def field_rotation_deg(wcs):
    """Position angle of the image +x axis, degrees east of north, from the CD matrix."""
    cd = wcs['cd']
    return math.degrees(math.atan2(cd[0][0], cd[1][0]))


def field_scale_arcsec_px(wcs):
    cd = wcs['cd']
    return math.sqrt(abs(cd[0][0] * cd[1][1] - cd[0][1] * cd[1][0])) * 3600.0


def result_payload(*, meta, frame_source, hint_source, attempts, solved, error, computed, record):
    """The whereami.json payload: spec 09 section 5.11 fields + toolkit status/label blocks."""
    measured = {
        'frame': meta['name'],
        'frame_path': meta['path'],
        'frame_source': frame_source,
        'time_utc': meta['time_utc'],
        'exposure_s': meta['exposure_s'],
        'size_bytes': meta['size_bytes'],
        'detected_stars': record['detected_stars'] if solved else None,
        'sha256': record['raw_signature_before']['sha256'] if solved else None,
        'raw_directory_verified_unchanged': bool(record['raw_directory_verified_unchanged']) if solved else None,
    }
    prerequisites = [
        f'ASTAP solver (astap_cli) with the D80 database at {tp.ASTAP_DATABASE_DIR}',
        'a frame with SIMPLE/BITPIX=16/NAXIS1/NAXIS2/EXPTIME/DATE-OBS keywords',
    ]
    if frame_source == 'capture':
        prerequisites.append('dragon-capture working and the SV705C free (no Ekos sequence, no AstroDMx)')
    limitations = [
        'the solve describes the pointing until the Dob is moved by hand on the platform; '
        'platform tracking, slews and nudges are followed through the mount (spec 09 section 3.7)',
        'one frame only: no polar-axis or rate measurement (use dragon-align / dragon-watch)',
    ]
    if hint_source == 'blind':
        limitations.append('a blind solve takes minutes on the Pi (about 3 min measured hot)')
    assumptions = [
        'a hinted solve finds the field only within --radius-deg of the hint (ASTAP -r)' if hint_source != 'blind'
        else 'a blind solve searches the whole sky',
        'the frame is an original capture, unchanged: the solved copy is sha256-identical to the raw file',
        'rotation_deg and scale_arcsec_px are computed from the ASTAP WCS (CD matrix)',
    ]
    flat = {'ra_h': None, 'dec_deg': None, 'rotation_deg': None, 'scale_arcsec_px': None, 'solve_s': None}
    flat.update(computed)
    payload = {
        'tool': 'dragon-whereami',
        'status': 'ok' if solved else 'fail',
        'reason': None if solved else error[:500],
        'prerequisites': prerequisites,
        'limitations': limitations,
        'assumptions': assumptions,
        'measured': measured,
        'computed': computed,
        'hint_source': hint_source,
        'attempts': attempts,
        'frame': meta['name'],
        'frame_path': meta['path'],
        'frame_source': frame_source,
        'solved_at': tp.iso_utc(time.time()) if solved else None,
        'nearest': [],
        'target_offset': None,
    }
    payload.update(flat)
    return payload


def main(argv=None):
    # The provision-installed tool can briefly run against a toolkit that predates T11 (before the
    # next mac/dragon-sync.sh); say so instead of an AttributeError traceback.
    if 'name_check' not in inspect.signature(tp.solve_frame).parameters:
        print('error: the Pi toolkit is older than this tool (no T11 solve_frame keywords): '
              'run mac/dragon-sync.sh on the Mac', file=sys.stderr)
        return 1
    args = parse_args(sys.argv[1:] if argv is None else argv)
    out = resolve_output_dir()
    refuse_existing(out)

    frame_source = 'argument'
    try:
        if args.fits is not None:
            frame_path = Path(args.fits)
            if not frame_path.is_file():
                print(f'refused: {frame_path}: not a file (pass a FITS frame, or no argument to capture one)',
                      file=sys.stderr)
                return 2
            try:
                meta = tp.frame_metadata(frame_path, name_check=args.name_check)
            except ValueError as exc:
                print(f'refused: {exc}', file=sys.stderr)
                return 2
        else:
            frame_source = 'capture'
            frame_path = capture_frame()
            try:
                meta = tp.frame_metadata(frame_path, name_check=args.name_check)
            except ValueError as exc:
                raise CaptureError(f'captured frame rejected: {exc}') from exc
    except CaptureError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 1

    print(f'frame: {meta["name"]} ({frame_source}, exposure {meta["exposure_s"]:g} s, {meta["time_utc"]})')
    hint_source = 'blind' if args.blind else 'arguments'
    started = time.monotonic()
    solved = False
    record = None
    error = ''
    try:
        record = tp.solve_frame(meta, out / 'solves', hint_ra_hours=args.hint_ra, hint_dec_deg=args.hint_dec,
                                blind=args.blind, label='w', search_radius_deg=args.radius_deg,
                                name_check=args.name_check)
        solved = True
    except (tp.AstapSolveError, ValueError) as exc:
        error = str(exc)
    wall_s = time.monotonic() - started

    computed = {}
    if solved:
        wcs = record['wcs']
        computed = {
            'ra_h': wcs['crval'][0] / 15.0,
            'dec_deg': wcs['crval'][1],
            'rotation_deg': field_rotation_deg(wcs),
            'scale_arcsec_px': field_scale_arcsec_px(wcs),
            'solve_s': record['elapsed_s'],
        }
        print(f'solved: RA {computed["ra_h"]:.5f} h, Dec {computed["dec_deg"]:+.4f} deg, '
              f'rotation {computed["rotation_deg"]:+.2f} deg, scale {computed["scale_arcsec_px"]:.4f} arcsec/px, '
              f'{computed["solve_s"]:.1f} s ({hint_source}, {record["detected_stars"]} stars)')
    else:
        print(f'solve failed ({hint_source}): {error}', file=sys.stderr)

    attempts = [{
        'source': hint_source,
        'radius_deg': tp.ASTAP_RADIUS_BLIND_DEG if args.blind else float(args.radius_deg),
        'solved': solved,
        'solve_s': round(record['elapsed_s'], 3) if solved else round(wall_s, 3),
    }]
    payload = result_payload(meta=meta, frame_source=frame_source, hint_source=hint_source, attempts=attempts,
                             solved=solved, error=error, computed=computed, record=record)
    (out / 'whereami.json').write_text(json.dumps(payload, indent=1) + '\n')
    print(f'whereami: {out / "whereami.json"}')
    if args.json:
        print(json.dumps(payload))
    return 0 if solved else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print('interrupted', file=sys.stderr)
        sys.exit(130)
