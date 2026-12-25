#!/usr/bin/env python3
"""2026-10-09 speed-trial epoch driver (compact, explicit scope).

Fresh same-epoch ON/OFF pair captured after the physical track reset, the
camera USB reconnection / Vega reacquisition (user-confirmed target) and the
controller-rate upload (intended 175812 steps/degree = 8% below the nominal
191100; an initial 171990 upload was corrected; the active NV/runtime value is
UNVERIFIED).  This is a NEW travel epoch: cross-epoch comparison is SCALAR
rate only and no causal speed-benefit isolation is claimed.

Reuses the frozen estimator stack (vega_measure.measure, vega_stats.analyse)
plus read-only helpers from vega_oct09 (scoped explicit capture selection,
pair block, annotation fallback, formatting).  vega_oct09 itself is not
modified; only its in-memory label map is extended with the two new labels.

Explicit scope, nothing else ingested (no long capture, no other captures):
    tracking-D-speed-ON/01h01m48s    358 frames
    tracking-D-speed-OFF/01h02m32s   358 frames
Actual settings audited from headers/logs: 50 ms, gain 100, offset 54,
3856x2180 RAW GRBG 1x1, no flip; DATE-OBS 2026-10-09T05:0x UTC.

Outputs under ../2026-10-09/analysis/speed_trial/:
    frozen_scopes/, environment.json, audit.json, centroids.csv,
    source_diagnostics.json, motion.json, pair.json, results.json, report.md,
    bootstrap/, plots/, measure/

Usage:
    MPLBACKEND=Agg uv run --offline --no-project --python 3.14 \
        --with 'numpy==2.5.3' --with 'scipy==1.18.1' --with 'astropy==8.0.1' \
        --with 'matplotlib==3.11.2' \
        python analysis/vega_speed_trial.py [--stage on|pair]
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
from pathlib import Path

_HERE = Path(__file__).resolve()
_ROOT = _HERE.parents[2] / '2026-10-09'
_OUTPUT = _ROOT / 'analysis' / 'speed_trial'

RUN_ON = 'tracking-D-speed-ON/01h01m48s'
RUN_OFF = 'tracking-D-speed-OFF/01h02m32s'
RUN_ON2 = 'tracking-D-speed-ON2/01h05m34s'   # explicit second ON (conditional, older OFF)
F_ON = (RUN_ON,)
F_OFF = (RUN_OFF,)
F_ON2 = (RUN_ON2,)

# Scalar references from the frozen A1..D2 endpoint (not recomputed here; used
# for scalar-only cross-epoch context, never for old pixel-vector comparison).
OLD_ENDPOINT = dict(D_on_speed_px_per_s=2.448804683076955,
                    D2_on_speed_px_per_s=1.9702945719699692)

EPOCH_PROVENANCE = (
    "new travel epoch: physical track reset by the user, camera USB reconnection and Vega "
    "reacquisition (user-confirmed target); the camera was not necessarily mechanically removed "
    "and its optical orientation is unverified (neither asserted changed nor unchanged). The user "
    "now confirms the post-reset heading is still NORTH 4 degrees with the phone flush against the "
    "LOWER STATIONARY BASE (user-declared; the physical mark itself was not separately restated; "
    "no true-azimuth calibration). Then a controller-rate change: the ACTIVE Axis1 "
    "steps/degree value is now USER-CONFIRMED at 175812 (8% below the prior epoch's 191100 per "
    "the user's config source; an initial 171990 upload was corrected; the platform is confirmed "
    "correctly seated with support contacts checked and no rocking). Settings audited from the "
    "actual headers/logs: 50 ms, gain "
    "100, offset 54, 3856x2180 RAW GRBG 1x1, no flip, DATE-OBS 2026-10-09T05:01:48 / 05:02:32 / "
    "05:05:34 UTC. The reset (travel/contact/tilt), the reconnection/reacquisition and the rate "
    "upload all changed together, so cross-epoch comparison is scalar-rate only and no causal "
    "speed-benefit isolation is claimed")

CONFIRMATION_SCOPE = (
    "user-confirmed for this epoch: Vega is the current target; the post-reset heading is NORTH 4 "
    "degrees at the lower stationary base (user-declared, phone flush, no true-azimuth "
    "calibration); the ACTIVE Axis1 steps/degree is user-confirmed at 175812; the platform is "
    "confirmed correctly seated (support contacts checked, no rocking). No true-azimuth "
    "calibration, polar-alignment verification or firmware mapping is claimed")

TRIAL_LIMITS = [
    "single fresh ON/OFF pair in the new epoch; the conditional identity basis applies within the "
    "pair only",
    "cross-epoch comparison is restricted to scalar speeds; old pixel vectors/angles are not "
    "compared",
    "no causal speed-benefit claim: the physical reset, camera reconnection/reacquisition and the "
    "rate upload changed together; the remaining ~6 px/s residual is a significant non-rate error "
    "under the linear scalar-speed model",
    "the physical reset could have changed contact/travel response, but this is unproven and no "
    "cause is assigned",
    "the ACTIVE controller value is user-confirmed (175812) for this epoch, but no firmware "
    "conclusion or further percentage adjustment follows from this single pair",
    "image-plane only: no RA/Dec, true-azimuth or polar-axis direction is inferred",
]

VERSION_COMMAND = ("MPLBACKEND=Agg uv run --offline --no-project --python 3.14 "
                   "--with 'numpy==2.5.3' --with 'scipy==1.18.1' --with 'astropy==8.0.1' "
                   "--with 'matplotlib==3.11.2' python analysis/vega_speed_trial.py")


def _trial_stats_provenance(stats):
    """Replace embedded 2026-10-06 wording with this epoch's provenance."""
    import vega_oct09 as d9
    u = stats.get('uncertainty')
    if isinstance(u, dict):
        crb = u.get('cross_run_basis')
        if isinstance(crb, dict):
            crb['note'] = (
                "Units report native-run pixel velocities and bootstrap draws for the speed-trial "
                "epoch. Within-pair ON/OFF vector subtraction and f are computed by this driver "
                "under an assumed within-pair continuity basis (same equipment, minutes apart). "
                "Cross-epoch comparison is scalar only. Multi-star registration remains the "
                "preferred independent check; residual registration uncertainty is unquantified.")
            crb['user_confirmed_identity'] = (
                "NOT confirmed for this epoch: unchanged camera orientation/optics is an "
                "assumed-continuity premise within the single pair")
        mc = u.get('mechanics_context')
        if isinstance(mc, dict) and isinstance(mc.get('provided_by_user'), str):
            mc['provided_by_user'] = (
                "(2026-10-06 user description, applied by equipment continuity; not re-confirmed) "
                + mc['provided_by_user'])
        u['session_provenance'] = dict(
            epoch=EPOCH_PROVENANCE,
            confirmation_scope=CONFIRMATION_SCOPE,
            reset="the physical track reset before this epoch is explicit (new travel epoch)",
            before_after=("no initial/post design in this epoch; the pair is a fresh same-epoch "
                          "ON/OFF measurement"))
    ba = stats.get('before_after')
    if isinstance(ba, dict):
        ba['trial_note'] = ("not applicable to the speed-trial epoch; see pair.json for the fresh "
                            "pair and scalar cross-epoch context")
        crit = ba.get('criteria')
        if isinstance(crit, dict) and crit.get('available') is False:
            crit['reason'] = "not applicable to the 2026-10-09 speed-trial epoch"
    return stats


def _pair_report_line(b, units):
    if b.get('status') != 'ok':
        return f"- pair status: {b.get('status')} ({b.get('reason', 'n/a')})"
    ci = b.get('ci_env') or {}
    return (f"- P = ({b['P'][0]:+.3f}, {b['P'][1]:+.3f}) px/s {d9ci(ci.get('nP'))}; "
            f"reduction {b['reduction_pct']:.2f}% {d9ci(ci.get('reduction'))}; "
            f"f = {b['f']:.4f} {d9ci(ci.get('f'))}; predicted norm(R) = "
            f"{b['R_norm_px_per_s']:.3f} px/s {d9ci(ci.get('nR'))}; "
            f"q = {b.get('speed_invariant_signed_residual_q_px_per_s'):+.3f} px/s "
            f"{d9ci(b.get('q_ci_env'))} (zero-compatible: "
            f"{b.get('scalar_speed_correction_compatible_with_zero_residual')})")


def d9ci(ci, nd=3):
    """Local CI formatter importable without pulling the oct09 report module."""
    if not ci or len(ci) != 2 or ci[0] is None or ci[1] is None:
        return 'n/a'
    return f"[{float(ci[0]):.{nd}f}, {float(ci[1]):.{nd}f}]"


def _write_report(output, units, block, quality, versions, plot_paths, old_scalars,
                  on2_block=None):
    lines = []
    A = lines.append
    A("# 2026-10-09 speed-trial epoch - measured results (fresh ON/OFF pair)")
    A("")
    A("Scope: " + ", ".join(u for u in (RUN_ON, RUN_OFF, RUN_ON2) if u in units)
      + "; nothing else ingested.")
    A("")
    A(f"Epoch provenance: {EPOCH_PROVENANCE}.")
    A("")
    A("Native display coordinates: zero-based pixels, X right, Y down, TOP-DOWN rows, no flip; "
      "rates in px/s. Nominal scale 0.4984732818 arcsec/px (nominal optics, not a plate solution).")
    A("")
    A("## Units")
    A("")
    A("| run | state | exp ms | n | span s | vx px/s | vy px/s | speed px/s (95% env CI) | "
      "radial RMS px | estimator |")
    A("|---|---|---|---|---|---|---|---|---|---|")
    for uid in [u for u in (RUN_ON, RUN_OFF, RUN_ON2) if u in units]:
        u = units.get(uid)
        if u is None or 'vx' not in u:
            A(f"| {uid} | - | - | - | - | - | - | no fitted unit | - | - |")
            continue
        A(f"| {uid} | {u.get('state')} | {u.get('exposure_ms'):.0f} | {u.get('n')} | "
          f"{u.get('span'):.2f} | {u.get('vx'):.3f} | {u.get('vy'):.3f} | "
          f"{u.get('speed'):.3f} {d9ci(u.get('ci_env_speed'))} | "
          f"{u.get('radial_rms'):.3f} {d9ci(u.get('ci_env_radial_rms'))} | "
          f"{u.get('estimator')} |")
    A("")
    A("## Fresh pair (conditional identity basis within the epoch)")
    A("")
    A(_pair_report_line(block, units))
    A("")
    if on2_block is not None:
        A("## Second ON (conditional, older same-epoch OFF reference)")
        A("")
        A(_pair_report_line(on2_block, units))
        A("- conditional-not-fresh: this ON has no matched OFF; the older same-epoch OFF is a "
          "reference only and never feeds verdicts.")
        A("")
    A("## Cross-epoch context (scalar only, not causal)")
    A("")
    new_speed = (units.get(RUN_ON) or {}).get('speed')
    A(f"- New-epoch ON speed: {new_speed:.3f} px/s" if new_speed else "- New-epoch ON speed: n/a")
    A(f"- Frozen-endpoint scalars for context: D ON {old_scalars['D_on_speed_px_per_s']:.3f} px/s, "
      f"D2 ON {old_scalars['D2_on_speed_px_per_s']:.3f} px/s "
      f"(recomputed nowhere here; reported scalars from the frozen endpoint).")
    if new_speed:
        A(f"- Scalar ratios: new/D = {new_speed / old_scalars['D_on_speed_px_per_s']:.3f}, "
          f"new/D2 = {new_speed / old_scalars['D2_on_speed_px_per_s']:.3f}. The epoch changed "
          f"reset/travel position, camera connection/reacquisition and rate together: no causal "
          f"speed-benefit attribution.")
    A("")
    A("## Quality / morphology")
    A("")
    A("| run | usable/total | clipped frames | max clipped px | source_lost | edge |")
    A("|---|---|---|---|---|---|")
    for run in sorted(quality):
        q = quality[run]
        A(f"| {run} | {q['usable']}/{q['total']} | {q['clipped_frames']} | {q['max_saturation']} | "
          f"{q['lost_source']} | {q['edge']} |")
    A("")
    A("## Limits")
    A("")
    for lim in TRIAL_LIMITS:
        A(f"- {lim}")
    A("")
    A("## Plots")
    A("")
    for p in plot_paths:
        A(f"- {p}")
    A("")
    A("## Reproduction")
    A("")
    A(f"Command: `{VERSION_COMMAND} [--stage on|pair]`")
    A("")
    A("Versions: " + ", ".join(f"{k}={v}" for k, v in versions.items()))
    A("")
    (Path(output) / 'report.md').write_text("\n".join(lines) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=None)
    parser.add_argument('--output', type=Path, default=None)
    parser.add_argument('--stage', choices=('on', 'pair', 'full'), default='pair',
                        help="'on': ON only; 'pair': ON+OFF fresh pair; 'full': pair plus the "
                             "explicit second ON (conditional, older same-epoch OFF reference)")
    args = parser.parse_args()
    root = (args.root or _ROOT).resolve()
    output = (args.output or _OUTPUT).resolve()
    output.mkdir(parents=True, exist_ok=True)
    (output / 'plots').mkdir(exist_ok=True)
    import sys
    import numpy as np
    import scipy
    import astropy
    import matplotlib
    import vega_oct09 as d9
    from vega_tracking import dump, export_csv
    from vega_measure import measure
    from vega_stats import analyse
    versions = dict(python=sys.version.split()[0], numpy=np.__version__,
                    scipy=scipy.__version__, astropy=astropy.__version__,
                    matplotlib=matplotlib.__version__)
    dump(output / 'environment.json', versions)
    # Read-only reuse: register the two new labels in the imported module's map.
    d9.OCT9_LABELS['tracking-D-speed-ON'] = ('ON', 'initial')
    d9.OCT9_LABELS['tracking-D-speed-OFF'] = ('OFF', 'initial')
    d9.OCT9_LABELS['tracking-D-speed-ON2'] = ('ON', 'initial')
    scoped = [RUN_ON, RUN_OFF] + ([RUN_ON2] if args.stage == 'full' else [])
    manifest, runs = d9._extend_with_scoped_runs(root, output, scoped)
    dump(output / 'audit.json', {
        'scope': 'explicit speed-trial epoch runs only; nothing else ingested',
        'epoch_provenance': EPOCH_PROVENANCE,
        'runs': runs, 'frames': len(manifest),
        'sources': 'read-only FITS + logs under ' + str(root)})
    print(f'speed-trial scope: {len(manifest)} frames in {len(runs)} runs', flush=True)
    common = {'do_coadds': False, 'ts_enabled': False, 'do_annotations': True}
    passes = {'on': [F_ON], 'pair': [F_ON, F_OFF], 'full': [F_ON, F_OFF, F_ON2]}[args.stage]
    session = {'context': dict(
        target='Vega (user-confirmed for this epoch)',
        camera=('SVBONY SV705C / IMX585, 2.9 um, 3856x2180 RAW GRBG, 1x1; 50 ms / gain 100 / '
                'offset 54 audited from the actual headers and logs'),
        platform='new travel epoch after the physical track reset; conditional identity basis '
                 'within the single pair only',
        interventions=['physical track reset, camera USB reconnection/reacquisition and controller '
                       'rate upload (intended 175812; active value unverified)'],
        exposure_note='50 ms per frame audited from the actual headers (logs agree)'),
        'limitations': TRIAL_LIMITS}
    rows, diagnostics = [], None
    merged_summaries, merged_warnings = [], []
    for flt in passes:
        rws, diag = measure(root, output, manifest,
                            settings={**common, 'run_filter': tuple(flt)}, session=session)
        rows.extend(rws)
        merged_summaries.extend(diag.get('run_summaries') or [])
        merged_warnings.extend(diag.get('warnings') or [])
        diagnostics = diag
    diagnostics = dict(diagnostics or {})
    diagnostics['run_summaries'] = merged_summaries
    diagnostics['warnings'] = merged_warnings
    bypath = {r['path']: r for r in manifest}
    for row in rows:
        row.update({k: bypath[row['path']][k]
                    for k in ('usable_time', 'stage', 'state', 'exposure')})
    export_csv(output / 'centroids.csv', rows)
    dump(output / 'source_diagnostics.json', diagnostics)
    stats = analyse(rows, output)
    stats = _trial_stats_provenance(stats)
    dump(output / 'motion.json', stats)
    units = {u['id']: u for u in stats.get('units', [])}
    for uid in sorted(units):
        u = units[uid]
        if 'vx' in u:
            print(f"unit {uid}: vx={u['vx']:.4f} vy={u['vy']:.4f} speed={u['speed']:.4f} "
                  f"ci_env_speed={u.get('ci_env_speed')} radial_rms={u.get('radial_rms'):.4f} "
                  f"n={u['n']} span={u['span']:.2f} ci_status={u.get('ci_status')}", flush=True)
        else:
            print(f"unit {uid}: status={u.get('status')} (no fitted velocity)", flush=True)
    if args.stage == 'on':
        u = units.get(RUN_ON) or {}
        early = {'note': 'early ON-only snapshot; superseded by results.json/report.md',
                 'epoch_provenance': EPOCH_PROVENANCE,
                 'unit': {k: u.get(k) for k in
                          ('id', 'state', 'exposure_ms', 'n', 'span', 'vx', 'vy', 'speed',
                           'ci_vx', 'ci_vy', 'ci_speed', 'ci_env_vx', 'ci_env_vy',
                           'ci_env_speed', 'radial_rms', 'ci_radial_rms',
                           'ci_env_radial_rms', 'estimator', 'ci_status', 'bootstrap')},
                 'limits': TRIAL_LIMITS}
        dump(output / 'on_early.json', early)
        print(f'early ON snapshot -> {output / "on_early.json"}', flush=True)
        return
    block = d9._pair_block(dict(group='D-speed', on=RUN_ON, off=RUN_OFF,
                                note=('fresh same-epoch pair after the reset/reconnection/rate '
                                      'upload')), units, output)
    block['epoch_provenance'] = EPOCH_PROVENANCE
    block['limits'] = list(block.get('limits') or []) + [
        lim for lim in TRIAL_LIMITS if lim not in (block.get('limits') or [])]
    new_speed = (units.get(RUN_ON) or {}).get('speed')
    block['cross_epoch_scalar'] = dict(
        note=('scalar-rate comparison only; the epoch also changed travel position, pointing '
              'history and camera connection - not a causal speed-benefit test'),
        old_frozen_endpoint_scalars=OLD_ENDPOINT,
        new_on_speed_px_per_s=new_speed,
        ratio_to_old_D=(new_speed / OLD_ENDPOINT['D_on_speed_px_per_s']) if new_speed else None,
        ratio_to_old_D2=(new_speed / OLD_ENDPOINT['D2_on_speed_px_per_s']) if new_speed else None)
    on2_block = None
    if 'vx' in (units.get(RUN_ON2) or {}):
        on2_block = d9._pair_block(dict(
            group='D-speed-ON2-conditional', on=RUN_ON2, off=RUN_OFF,
            note=('explicit second ON after the rate upload; no fresh matched OFF for it, so the '
                  'older same-epoch speed-OFF is used as a CONDITIONAL reference only '
                  '(not-fresh), never fed into verdicts')), units, output)
        if isinstance(on2_block, dict):
            on2_block['conditional_not_fresh'] = True
            on2_block['epoch_provenance'] = EPOCH_PROVENANCE
    dump(output / 'pair.json', dict(primary=block, on2_conditional=on2_block))
    included = [r for r in (RUN_ON, RUN_OFF, RUN_ON2) if r in units]
    created, ann_warnings = d9._ensure_annotations(root, output, rows, included,
                                                   diagnostics)
    quality = d9._quality(rows)
    plot_paths = []
    for rel in (stats.get('plot_map') or {}):
        plot_paths.append(rel)
    for rel in ((diagnostics.get('annotations') or {}).get('images') or []):
        plot_paths.append(str(Path('measure') / rel))
    plot_paths.extend(created)
    plot_paths = sorted(dict.fromkeys(plot_paths))
    results = dict(
        session='2026-10-09 speed-trial epoch', generated_utc=datetime.now(timezone.utc).isoformat(),
        versions=versions, scope=included, epoch_provenance=EPOCH_PROVENANCE,
        confirmation_scope=CONFIRMATION_SCOPE,
        coordinate_convention='zero-based native px, X right, Y down, TOP-DOWN, no flip; px/s',
        nominal_arcsec_per_pixel=0.4984732818,
        units={uid: {k: units[uid].get(k) for k in
                     ('id', 'state', 'exposure_ms', 'n', 'span', 'midtime', 'vx', 'vy', 'speed',
                      'ci_vx', 'ci_vy', 'ci_speed', 'ci_env_vx', 'ci_env_vy', 'ci_env_speed',
                      'radial_rms', 'ci_radial_rms', 'ci_env_radial_rms', 'rms_x', 'rms_y',
                      'radial_p95', 'estimator', 'ci_status')} for uid in units},
        pair=block, on2_conditional=on2_block, quality=quality, plots=plot_paths,
        annotation_fallback_created=created, annotation_fallback_warnings=ann_warnings,
        limits=TRIAL_LIMITS + [block['cross_epoch_scalar']['note']])
    dump(output / 'results.json', results)
    _write_report(output, units, block, quality, versions, plot_paths, OLD_ENDPOINT,
                  on2_block=on2_block)
    print(f'speed-trial pair complete: {len(rows)} rows, pair status {block.get("status")} '
          f'-> {output}', flush=True)


if __name__ == '__main__':
    main()
