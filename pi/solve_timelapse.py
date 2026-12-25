"""Solve copies of every frame in a timelapse burst set (one AstroDMx object directory); raw read-only.

Tracking only, no slews: the camera attitude change in the HA/Dec frame between bursts is the platform's own
rotation. theta / sidereal angle = platform speed ratio; the rotation axis = platform polar axis.
Usage: python solve_timelapse.py <raw_object_dir> (--hint-ra H --hint-dec D | --blind)
       [--site-lat X --site-lon Y --site-height Z] [--l-az-mm MM --l-alt-mm MM --feet-adjustable yes|no|unknown]
       [--geometry-update] [--geometry-file PATH]
Output = this script's parent directory (a new one, normally created by dragon-align).
"""
import argparse
import itertools
import json
import math
import os
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, os.environ.get('ADP_ANALYSIS', '/home/astronaut/astrodragonpi-toolkit/current/stars/2026-10-06/analysis'))
import tracking_platesolve as tp

OUT = Path(__file__).resolve().parents[1]

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument('raw', type=Path, help='object directory holding the timelapse burst subdirectories')
ap.add_argument('--hint-ra', type=float, help='approximate RA in hours for the solve hint (with --hint-dec)')
ap.add_argument('--hint-dec', type=float, help='approximate Dec in degrees for the solve hint (with --hint-ra)')
ap.add_argument('--blind', action='store_true', help='blind solve the first frame instead of using hints')
ap.add_argument('--site-lat', type=float, help=f"site latitude degrees (default {tp.SITE_DEFAULTS['lat_deg']})")
ap.add_argument('--site-lon', type=float, help=f"site longitude degrees (default {tp.SITE_DEFAULTS['lon_deg']})")
ap.add_argument('--site-height', type=float, help=f"site height metres (default {tp.SITE_DEFAULTS['height_m']})")
ap.add_argument('--l-az-mm', type=float, help='user-supplied pivot-to-azimuth-foot distance in mm (stored once)')
ap.add_argument('--l-alt-mm', type=float, help='user-supplied south-to-north-feet distance in mm (stored once)')
ap.add_argument('--feet-adjustable', choices=('yes', 'no', 'unknown'), help='are the platform feet adjustable')
ap.add_argument('--geometry-update', action='store_true', help='replace an existing geometry JSON')
ap.add_argument('--geometry-file', type=Path, default=tp.GEOMETRY_PATH,
                help=f'platform geometry JSON (default {tp.GEOMETRY_PATH})')
args = ap.parse_args()

raw = args.raw
if not raw.is_dir():
    ap.error(f'{raw}: not a directory (pass the AstroDMx object directory, not one frame)')
hints_given = args.hint_ra is not None and args.hint_dec is not None
if (args.hint_ra is None) != (args.hint_dec is None):
    ap.error('pass both --hint-ra and --hint-dec')
if args.blind == hints_given:
    ap.error('pass either --hint-ra/--hint-dec or --blind (exactly one of the two)')
site_given = args.site_lat is not None and args.site_lon is not None and args.site_height is not None
if any(v is not None for v in (args.site_lat, args.site_lon, args.site_height)) and not site_given:
    ap.error('supply --site-lat, --site-lon and --site-height together')
geometry_given = args.l_az_mm is not None and args.l_alt_mm is not None and args.feet_adjustable is not None
if any(v is not None for v in (args.l_az_mm, args.l_alt_mm, args.feet_adjustable)) and not geometry_given:
    ap.error('supply L_az, L_alt and feet adjustability together (--l-az-mm/--l-alt-mm/--feet-adjustable)')

bursts = sorted(d for d in raw.iterdir() if d.is_dir() and not d.name.startswith('._'))
with_frames = [d for d in bursts if sorted(x for x in d.glob('*__data.fits') if not x.name.startswith('._'))]
if len(with_frames) < 2:
    print(f'need at least two timelapse bursts in {raw}', file=sys.stderr)
    sys.exit(2)

try:
    if geometry_given:
        feet = {'yes': True, 'no': False, 'unknown': 'unknown'}[args.feet_adjustable]
        source = f'user-supplied via solve_timelapse.py, {tp.iso_utc(time.time())}'
        geometry = tp.store_geometry(args.geometry_file, l_az_mm=args.l_az_mm, l_alt_mm=args.l_alt_mm,
                                     feet_adjustable=feet, source=source, update=args.geometry_update)
    else:
        geometry = tp.geometry_from_file(args.geometry_file)
except ValueError as exc:
    ap.error(str(exc))

site = dict(tp.SITE_DEFAULTS)
if site_given:
    site.update(lat_deg=args.site_lat, lon_deg=args.site_lon, height_m=args.site_height,
                source='solve_timelapse.py --site-* arguments')

if args.blind:
    first_frame = sorted(x for x in with_frames[0].glob('*__data.fits') if not x.name.startswith('._'))[0]
    try:
        blind = tp.solve_frame(tp.frame_metadata(first_frame), OUT / 'blind', blind=True, label='b')
    except Exception as exc:  # recorded, never silently dropped
        print(f'blind solve failed: {exc}', file=sys.stderr)
        sys.exit(1)
    start_hint = (blind['wcs']['crval'][0] / 15.0, blind['wcs']['crval'][1])
    hint_source = f'blind solve of {first_frame.name}'
else:
    start_hint = (args.hint_ra, args.hint_dec)
    hint_source = 'arguments'

res, hint = {}, start_hint
for d in bursts:
    res[d.name] = []
    for p in sorted(x for x in d.glob('*__data.fits') if not x.name.startswith('._')):
        meta = tp.frame_metadata(p)
        try:
            r = tp.solve_frame(meta, OUT / 'solves' / d.name, hint_ra_hours=hint[0], hint_dec_deg=hint[1], label=d.name)
            w = r['wcs']
            cd = np.array(w['cd'], float)
            hint = (w['crval'][0] / 15.0, w['crval'][1])
            res[d.name].append(dict(frame=p.name, time_unix=meta['time_unix'], time_utc=meta['time_utc'], ok=True,
                                    stars=r['detected_stars'], warning=w.get('astap_warning'), wcs=w,
                                    scale=math.sqrt(abs(np.linalg.det(cd))) * 3600,
                                    raw_unchanged=r['raw_directory_verified_unchanged'],
                                    elapsed_s=r['elapsed_s']))  # solve time, for the Pi speed check (V7)
        except Exception as e:  # recorded, never silently dropped
            res[d.name].append(dict(frame=p.name, ok=False, error=str(e)[:500]))
for b, recs in res.items():
    for r in recs:
        if r['ok']:
            print(f"{b} {r['time_utc'][11:19]} stars {r['stars']:>3} RA {r['wcs']['crval'][0]:.4f} "
                  f"Dec {r['wcs']['crval'][1]:.4f} scale {r['scale']:.4f} warn {r['warning']} raw_ok {r['raw_unchanged']}")
        else:
            print(b, r['frame'], 'FAILED', r['error'][:200])

good = {b: [r for r in recs if r['ok'] and not r['warning']] for b, recs in res.items()}
names = [b for b in good if good[b]]
summary = {'bursts': {b: {'frames': len(res[b]), 'solved': len(good[b])} for b in res}, 'pairs': {}}
for b in names:  # within-burst field drift on the sky
    recs = good[b]
    if len(recs) >= 3:
        t = np.array([r['time_unix'] for r in recs]) - recs[0]['time_unix']
        ra = np.array([r['wcs']['crval'][0] for r in recs])
        de = np.array([r['wcs']['crval'][1] for r in recs])
        v = (np.polyfit(t, ra, 1)[0] * 3600 * math.cos(math.radians(de.mean())), np.polyfit(t, de, 1)[0] * 3600)
        summary['bursts'][b]['drift_arcsec_s'] = [round(v[0], 3), round(v[1], 3), round(math.hypot(*v), 3)]
for a, b in itertools.combinations(names, 2):  # every burst pair: cumulative and consecutive intervals
    out = [tp.rotation_and_axis(x['wcs'], x['time_unix'], y['wcs'], y['time_unix'], site)
           for x, y in itertools.product(good[a], good[b])]
    keys = ('theta_deg', 'interval_s', 'pole_error_deg', 'alt_error_deg', 'az_error_sky_deg_west',
            'az_error_angle_deg_west', 'axis_ha_hours', 'axis_dec_deg')
    s = {k: [float(np.median([o[k] for o in out])), float(np.std([o[k] for o in out]))] for k in keys}
    sid = s['interval_s'][0] * tp.SIDEREAL_RATE_ARCSEC_S / 3600
    s.update(sidereal_rotation_deg=sid, speed_ratio=s['theta_deg'][0] / sid,
             axis_uncertainty_1arcmin_deg=tp.axis_uncertainty_deg(s['theta_deg'][0]), n_pairs=len(out))
    summary['pairs'][f'{a}->{b}'] = s
    if geometry is None:
        s['physical_correction'] = None
    elif s['pole_error_deg'][0] > tp.AXIS_FROM_POLE_LIMIT_DEG:
        # Same hard limit platesolve_alignment applies before issuing a correction (axis > 20 deg from
        # the pole = base moved/bumped or a bad solve); the angles above are still reported.
        s['physical_correction'] = None
        s['physical_correction_withheld'] = (
            f"axis {s['pole_error_deg'][0]:.1f} deg from the pole exceeds the toolkit's "
            f"{tp.AXIS_FROM_POLE_LIMIT_DEG:g} deg sanity limit (base moved or bumped, or a bad solve): re-measure")
    else:
        axis = {k: s[k][0] for k in ('alt_error_deg', 'az_error_angle_deg_west', 'az_error_sky_deg_west')}
        s['physical_correction'] = tp.physical_correction(axis, geometry)

summary['inputs'] = {'raw': str(raw), 'hint': [start_hint[0], start_hint[1]], 'hint_source': hint_source,
                     'site': site, 'geometry': geometry['path'] if geometry is not None else None}
print(json.dumps(summary, indent=1))
if geometry is None:
    print('no base geometry stored: run once with --l-az-mm X --l-alt-mm Y --feet-adjustable yes|no|unknown '
          '(angles only this run)')
else:
    for pair_name, s in summary['pairs'].items():
        if s['physical_correction'] is None:
            print(f'correction {pair_name}: withheld: {s["physical_correction_withheld"]}')
            continue
        alt, az = s['physical_correction']['altitude'], s['physical_correction']['azimuth']
        alt_text = alt['direction'] + (' (halved: re-measure)' if alt['half_applied'] else '')
        tilt_deg = abs(alt['error_deg_positive_too_high']) / (2.0 if alt['half_applied'] else 1.0)
        if tilt_deg > 0:  # the same move as an inclinometer reading change on the base
            way = 'DOWN' if alt['error_deg_positive_too_high'] > 0 else 'UP'
            alt_text += f' [inclinometer: tilt the north end {way} {tilt_deg:.2f} deg]'
        az_text = az['direction'] + (' (halved: re-measure)' if az['half_applied'] else '')
        turn_deg = abs(az['angle_error_deg_west']) / (2.0 if az['half_applied'] else 1.0)
        if turn_deg > 0:  # the base-turn angle about the south pivot
            way = 'EAST' if az['angle_error_deg_west'] > 0 else 'WEST'
            az_text += f' [turn: north end {way} {turn_deg:.2f} deg]'
        print(f'correction {pair_name}: altitude: {alt_text}; azimuth: {az_text}; {alt["feet_note"]}')
(OUT / 'solves.json').write_text(json.dumps(res, indent=1, default=str))
(OUT / 'summary.json').write_text(json.dumps(summary, indent=1))
sys.exit(0 if summary['pairs'] else 1)
