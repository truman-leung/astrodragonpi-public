#!/usr/bin/env python3
"""Session driver for the 2026-10-08 capture session (four short 50 ms runs).

Reuses the frozen 2026-10-06 estimator stack (vega_tracking.freeze for the
manifest, vega_measure.measure for native-pixel centroids, vega_stats.analyse
for motion statistics) with 2026-10-08 session provenance supplied through the
``session`` hooks.  No 2026-10-06 user confirmation (target, orientation,
focus, motor setting) is auto-applied: where prior-session descriptions are
used they are labelled equipment continuity, conditional and unverified.
Header/log settings come from the actual files, never hardcoded.

Runs (directories are capture labels; the ON/OFF state is the directory/log
label, not independently re-confirmed for this session):
    tracking-on/23h56m21s            357 frames, gain 150, offset 40
    tracking-off/23h57m03s           358 frames, gain 150, offset 40
    tracking-on-no-mask/23h58m28s    357 frames, gain 100, offset 54
    tracking-off-no-mask/23h59m14s   358 frames, gain 100, offset 54
All 50 ms, 3856x2180 RAW GRBG 1x1, no flip; local 2026-10-08 evening,
DATE-OBS 2026-10-09 UTC (UTC = local + 4 h, asserted per file by freeze).

ON/OFF pairing is within the matching gain/label group only:
    tracking-on/23h56m21s          <-> tracking-off/23h57m03s
    tracking-on-no-mask/23h58m28s  <-> tracking-off-no-mask/23h59m14s
The two pairs are separate configurations (gain/offset and mask label differ)
and are never pooled or compared with each other.

Outputs (under --output, default ../2026-10-08/analysis/results):
    manifest.csv, audit.json, environment.json        (freeze)
    centroids.csv, source_diagnostics.json, measure/  (measure; annotations)
    motion.json, bootstrap/, plots/                   (stats)
    pairs.json, results.json, report.md               (this driver, full mode)
    on_priority.json                                  (--priority-on snapshot)

Usage:
    MPLBACKEND=Agg uv run --offline --no-project --python 3.14 \
        --with 'numpy==2.5.3' --with 'scipy==1.18.1' --with 'astropy==8.0.1' \
        --with 'matplotlib==3.11.2' \
        python analysis/vega_oct08.py [--root PATH] [--output PATH] \
        [--manifest-only] [--probe] [--priority-on]
"""
from __future__ import annotations
import argparse
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path

_HERE = Path(__file__).resolve()
_SESSION_ROOT = _HERE.parents[2] / '2026-10-08'
_DEFAULT_OUTPUT = _SESSION_ROOT / 'analysis' / 'results'

OCT8_LABELS = {
    'tracking-on': ('ON', 'initial'),
    'tracking-off': ('OFF', 'initial'),
    'tracking-on-no-mask': ('ON', 'initial'),
    'tracking-off-no-mask': ('OFF', 'initial'),
}
EXPECT = (1430, 4)

PAIR_GROUPS = [
    dict(group='mask-gain150', on='tracking-on/23h56m21s', off='tracking-off/23h57m03s',
         note=("first pair: gain 150 / offset 40 (headers and logs agree); the capture "
               "directories carry no 'no-mask' suffix; any mask state is a directory label, "
               "not a confirmed optical configuration")),
    dict(group='no-mask-gain100', on='tracking-on-no-mask/23h58m28s',
         off='tracking-off-no-mask/23h59m14s',
         note=("second pair: gain 100 / offset 54 (headers and logs agree); 'no-mask' is a "
               "directory label; the mask type and its mechanical/optical effect are unknown")),
]
ON_RUNS = tuple(p['on'] for p in PAIR_GROUPS)

SESSION_LINE = (
    "2026-10-08 session: tracking-on/23h56m21s (357 frames) + tracking-off/23h57m03s (358) "
    "[gain 150] and tracking-on-no-mask/23h58m28s (357) + tracking-off-no-mask/23h59m14s (358) "
    "[gain 100]; 50 ms per frame, 3856x2180 RAW GRBG 1x1, no flip; local 2026-10-08 evening, "
    "DATE-OBS 2026-10-09 UTC")

CONFIRMATION_SCOPE = (
    "no 2026-10-08 session confirmations: target identity, camera-orientation continuity, "
    "native focus, motor-speed setting, mask state, levelling and polar alignment are NOT "
    "user-confirmed for this session; prior-session descriptions are used only as equipment "
    "continuity, conditional and unverified")

COMPASS = (
    "user reports the platform compass read '1 degree N' for ALL FOUR captures (shared baseline "
    "heading, user-reported); this is not a calibrated true azimuth and is not "
    "magnetic-declination corrected")

TARGET_NOTE = (
    "target identity is NOT newly confirmed for this session: every FITS OBJECT = 'Not Set' and "
    "the log Object Name is just the run label; the tracked on-sensor source (engine row label "
    "'vega') is whatever was on sensor; identity is not required for pixel-space tracking rates")

POLAR_ALIGNMENT_NOTE = (
    "no polar-alignment status is confirmed for this session; image-plane drift is not converted "
    "into a polar-axis error")

LEVELLING_NOTE = (
    "levelling was NOT checked/confirmed for this session; no level reading exists")

EXPOSURE_AUTHORITY = (
    "exposure authority is the FITS header EXPTIME (capture logs corroborate): 50 ms per frame "
    "in all four runs; cadence is measured from DATE-OBS timestamps, never the exposure")

TIMING_POLICY = (
    "no exclusions are pre-applied; every header DATE-OBS value is used as-is; coarse "
    "filename/header disagreements are recorded (strict check disabled) rather than excluded, "
    "and no timestamp is reconstructed from a filename or an assumed rate; any leading >2 s "
    "timestamp gap is flagged by the stats fallback, not repaired")

OBSERVING_NOTE = (
    "prior-session eighth-floor-balcony / windy context is applied by equipment continuity "
    "only; it is not re-confirmed for this session")

UP_DOWN_NOTE = (
    "user note 'raising the telescope moves the star down' is a screen-direction observation, "
    "not a sky/RA-Dec calibration, and is not used for any directional conversion")


def _audit():
    return {
        'session_provenance': {
            'session': SESSION_LINE,
            'confirmation_scope': CONFIRMATION_SCOPE,
            'target_note': TARGET_NOTE,
            'compass_heading': COMPASS,
            'polar_alignment': POLAR_ALIGNMENT_NOTE,
            'levelling': LEVELLING_NOTE,
            'exposure_authority': EXPOSURE_AUTHORITY,
            'observing': OBSERVING_NOTE,
            'up_down_note': UP_DOWN_NOTE,
            'sources': ("read-only: all 1430 FITS headers audited after the logs; no archive or "
                        "sidecar files are part of the frozen manifest (extra files, if any, are "
                        "listed per run in audit.json extra_files)"),
        },
        'nominal_scale_basis': (
            "206264.80624709636 * 0.0029 / 1200 = 0.4984732818 arcsec per native pixel; nominal "
            "optics applied by equipment continuity (SV705C, 2.9 um; nominally 1200 mm), NOT "
            "newly confirmed for this session and NOT a plate solution"),
        'timing_policy': TIMING_POLICY,
    }


OCT8_AUDIT = _audit()

# ---------------------------------------------------------------------------
# session provenance passed to vega_measure.measure
# ---------------------------------------------------------------------------
MEASURE_SESSION = {
    'identity_provenance': (
        "assumed continuity (NOT user-confirmed for this session): the ON and OFF runs of each "
        "within-group pair are assumed to share camera orientation and optics (same equipment, "
        "minutes apart, same gain/offset within a pair); any real orientation, parity or scale "
        "change would invalidate conditional common-pixel-coordinate subtraction"),
    'identity_note': (
        "identity linear part only (translation is not applied to vectors); authorizes "
        "conditional common-pixel-coordinate vector subtraction and physical-speed f under the "
        "stated assumed-continuity premise, but is NOT a measured registration"),
    'field_rationale': (
        "Field overlap is ASSUMED by continuity within each pair, not user-confirmed and not "
        "measured (coadds/candidate search disabled). The two pairs are separate configurations "
        "(different gain/offset and mask label) and are not compared with each other. Parity and "
        "relative orientation remain unverified and residual registration uncertainty is "
        "unquantified."),
    'scale_rationale': (
        "All four runs share one camera/binning/frame geometry (3856x2180, GRBG, 1x1, 50 ms). "
        "0.498473 arcsec/px is nominal optics (2.9 um, nominally 1200 mm) applied by equipment "
        "continuity, not confirmed for this session and not an independent calibration. "
        "Identical pixel scale within a pair supports scalar magnitude ratios. (coadds disabled: "
        "no candidate-based scale check ran)"),
    'registration_limitations': [
        "Coadds/candidate search disabled: measured registration not attempted; the conditional "
        "identity basis rests on an assumed-continuity premise (NOT a user confirmation for this "
        "session) and its residual uncertainty is unquantified.",
        "one tracked source per run: parity and relative orientation between the paired runs "
        "remain unverified.",
    ],
    'registration_plot_prefix': (
        "conditional identity basis rests on an assumed-continuity premise (not user-confirmed "
        "for this session)"),
    'robustness': dict(
        method_fields=(
            "rows carry x/y (primary, flux-weighted on float 2x2 Bayer cell sums), x20/y20, "
            "x40/y40, xmoffat/ymoffat and both raw-green sublattice centroids for every frame; "
            "run summaries carry per-method offsets, scatter and indicative OLS slopes"),
        method_note=(
            "slopes here are indicative OLS on correlated ~12 Hz samples; the stats module owns "
            "authoritative Huber fits and bootstrap intervals"),
        reference_note=(
            "each pair uses its own same-group OFF reference; no OFF reference is reused across "
            "pairs, so shared-reference covariance does not apply in this session"),
        long_segment_note=(
            "no long run exists in this session; long-run segmentation machinery is inactive"),
        repeatability_note=(
            "two within-group ON/OFF pairs exist but are separate configurations (gain/offset "
            "and mask label differ); they are not pooled and no run-to-run repeatability claim "
            "across configurations is made; statistical intervals describe the recorded runs"),
        identity_basis_note=(
            "assumed (NOT user-confirmed for this session) unchanged within-pair camera "
            "orientation and optics authorize conditional common-pixel-coordinate vector "
            "subtraction; independent registration remains unverified and its residual "
            "uncertainty is unquantified"),
        nonstationarity_note=(
            "the two pairs occupy different sector travel positions on the same night; "
            "differences between them are measured image-plane nonstationarity, not an "
            "identified cause (slip, wind, geometry or alignment)"),
    ),
    'context': dict(
        target=TARGET_NOTE,
        camera=(
            "SVBONY SV705C / IMX585, 2.9 um, 3856x2180 RAW GRBG, 1x1 binning, no flip, 50 ms per "
            "frame (headers and logs agree), gain 150 / offset 40 (first pair) and gain 100 / "
            "offset 54 (second pair, labelled no-mask); native focus and camera orientation are "
            "NOT newly confirmed for this session"),
        platform=(
            "prior-session equipment description applied by continuity only (not re-confirmed): "
            "the OFF/ON labels follow the capture directory and log Object Name; the prior-session "
            "convention (OFF capture = motor stopped, ON capture = motor running) is applied by "
            "equipment continuity; no motor-speed setting is user-confirmed for this session"),
        travel=dict(no_resets=True, off_means_stopped_motor=True,
                    note=("no travel reset is logged; each run occupies its own sector travel "
                          "position; within each pair the ON run was captured first and the OFF "
                          "reference follows it")),
        slipping="not assessed for this session (no slipping observation recorded)",
        motor_setting=("not user-confirmed for this session; no numeric firmware value is "
                       "assumed or recommended"),
        interventions=["none reported between the within-pair runs; the two pairs are separate "
                       "configurations captured sequentially on the same night (gain/offset and "
                       "mask label differ; user reports the same compass heading '1 degree N' "
                       "for all four captures)"],
        observing=OBSERVING_NOTE,
        levelling=LEVELLING_NOTE,
        polar_alignment=POLAR_ALIGNMENT_NOTE,
        exposure_note=("50 ms per frame in all four runs (header EXPTIME; logs agree); cadence is "
                       "the median DATE-OBS frame interval (~84 ms) and is never the exposure"),
    ),
    'adu_convention': (
        "true ADU = stored int16 * BSCALE + BZERO (BZERO 32768), do_not_scale_image_data=True "
        "with explicit decoding; saturation mask uses decoded 65520; measured per-frame "
        "background is recorded in the centroids table"),
    'limitations': [
        "Exposure 50 ms at gain 150 (first pair) / gain 100 (second pair); per-frame saturation "
        "counts and measured background are recorded; clipped frames use the Moffat wing fit.",
        "Moffat is fitted on 2x2 cell sums (cell units); agreement with cell-based flux centroids "
        "is a method systematic, not formal uncertainty.",
        "Within-pair ON/OFF comparison assumes the camera stayed fixed relative to the OTA and "
        "the optics were unchanged between the two runs (assumed continuity, NOT user-confirmed "
        "for this session); field rotation between runs is not modelled without matched stars.",
        "Residual image scatter is not attributed to wind; within-exposure motion cannot be "
        "bounded at ~12 Hz sampling.",
        "No candidate persistence check ran (coadds/candidate search disabled): a single measured "
        "source is tracked and registration/orientation are not independently verified.",
        "Target identity is not newly confirmed for this session (FITS OBJECT = 'Not Set'); the "
        "tracked source is whatever was on sensor, and identity is not required for pixel-space "
        "tracking rates.",
        "The user-reported compass heading '1 degree N' (all four captures) is a shared baseline "
        "record, not a calibrated true azimuth and not magnetic-declination corrected.",
        UP_DOWN_NOTE,
    ],
}


def _oct08_stats_provenance(stats):
    """Replace 2026-10-06 user-confirmation provenance in the stats result."""
    u = stats.get('uncertainty')
    if isinstance(u, dict):
        crb = u.get('cross_run_basis')
        if isinstance(crb, dict):
            crb['note'] = (
                "Units report native-run pixel velocities and bootstrap draws. Within-group "
                "ON/OFF vector subtraction and f are computed by the 2026-10-08 session driver "
                "under an ASSUMED-CONTINUITY identity basis (same equipment, minutes apart, "
                "same gain/offset within a pair; camera orientation and optics are NOT "
                "user-confirmed for this session). Multi-star registration remains the preferred "
                "independent check; the residual registration uncertainty is not quantified here.")
            crb['user_confirmed_identity'] = (
                "NOT confirmed for this session: unchanged camera orientation and native-focus "
                "optics are an assumed-continuity premise (the 2026-10-06 confirmation does not "
                "extend to this session)")
        mc = u.get('mechanics_context')
        if isinstance(mc, dict) and isinstance(mc.get('provided_by_user'), str):
            mc['provided_by_user'] = (
                "(2026-10-06 user description, applied by equipment continuity to this session; "
                "not re-confirmed) " + mc['provided_by_user'])
        u['session_provenance'] = dict(
            session=SESSION_LINE,
            confirmation_scope=CONFIRMATION_SCOPE,
            compass_heading=COMPASS,
            before_after=(
                "two gain/label groups of within-group ON/OFF pairs from one baseline night; no "
                "multi-run initial/post comparison is possible or reported for this session; the "
                "before_after block below refers to the 2026-10-06 paired design and its "
                "availability criteria are not satisfied here"),
            levelling=LEVELLING_NOTE,
            polar_alignment=POLAR_ALIGNMENT_NOTE,
            exposure_authority=EXPOSURE_AUTHORITY,
        )
    ba = stats.get('before_after')
    if isinstance(ba, dict):
        ba['oct08_note'] = (
            "no initial/post multi-run comparison exists for this session: all four runs are one "
            "baseline night and the two pairs are separate configurations (gain/offset and mask "
            "label differ) that are never pooled")
        crit = ba.get('criteria')
        if isinstance(crit, dict) and crit.get('available') is False:
            crit['reason'] = (
                "not applicable to the 2026-10-08 session (no initial/post multi-run design); "
                "see oct08_note")
    return stats


# ---------------------------------------------------------------------------
# audits (mirroring the 2026-10-05 session driver pattern)
# ---------------------------------------------------------------------------
def _exposure_audit(manifest, runs):
    audit = {'authority': 'FITS header EXPTIME (capture logs corroborate)',
             'note': ("per-run measured EXPTIME counts from every FITS header; the log Exposure "
                      "value is shown for comparison; cadence is the median DATE-OBS interval and "
                      "is never the exposure"),
             'runs': {}}
    for r in runs:
        counts = {}
        for row in manifest:
            if row['run'] == r['run']:
                key = f"{float(row['exposure']):.6f}"
                counts[key] = counts.get(key, 0) + 1
        log_exp = r['log_fields'].get('Exposure')
        try:
            log_s = float(str(log_exp).split()[0]) / 1000.0
        except (TypeError, ValueError):
            log_s = None
        vals = sorted(float(k) for k in counts)
        audit['runs'][r['run']] = dict(
            header_exptime_counts=counts, header_exptimes_s=vals, log_exposure=log_exp,
            header_log_agree=(log_s is not None and len(vals) == 1
                              and abs(vals[0] - log_s) < 1e-9),
            median_frame_interval_s=r['median_interval'])
    return audit


def _timing_audit(manifest, root):
    conflicts = {}
    for row in manifest:
        if abs(float(row['filename_minus_header_coarse_seconds'])) <= 1:
            continue
        entry = dict(
            path=row['path'], date_obs=row['date_obs'], filename_time=row['filename_time'],
            coarse_delta_seconds=float(row['filename_minus_header_coarse_seconds']),
            file_mtime_utc=None,
            action='none: header DATE-OBS retained, no timestamp reconstructed, no exclusion')
        try:
            mtime = (root / row['path']).stat().st_mtime
            entry['file_mtime_utc'] = datetime.fromtimestamp(mtime, timezone.utc).isoformat()
        except OSError:
            pass
        conflicts.setdefault(row['run'], []).append(entry)
    return {'note': ("only filename/header coarse disagreements above 1 s are listed; sub-second "
                     "filename rounding (<=1 s) is common and recorded per row in manifest.csv. No "
                     "frame is excluded for timing and no timestamp is reconstructed."),
            'coarse_conflicts': conflicts}


# ---------------------------------------------------------------------------
# pair performance and quality summaries
# ---------------------------------------------------------------------------
def _san(x):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(x)).strip("_") or "unit"


def _finite_ci(a, lo=2.5, hi=97.5, min_n=20):
    import numpy as np
    a = np.asarray(a, float)
    a = a[np.isfinite(a)]
    if a.size < min_n:
        return None
    return [float(np.percentile(a, lo)), float(np.percentile(a, hi))]


def _load_draws(output, unit_id):
    import numpy as np
    p = Path(output) / 'bootstrap' / (_san(unit_id) + '.npz')
    if not p.exists():
        return None
    with np.load(p) as z:
        return {k: np.asarray(z[k]) for k in z.files}


def _pair_block(pair, units, output):
    import numpy as np
    on_id, off_id = pair['on'], pair['off']
    u_on, u_off = units.get(on_id), units.get(off_id)
    block = {
        'group': pair['group'], 'on': on_id, 'off': off_id, 'note': pair['note'],
        'basis': ("conditional identity (native-run pixel coordinates; within-pair assumed "
                  "continuity of camera orientation/optics)"),
        'registration_measured': False, 'parity_verified': False, 'reference_reused': False,
        'limits': [
            "vector subtraction/f are conditional on an assumed within-pair continuity of "
            "camera orientation and optics (NOT user-confirmed for this session); no measured "
            "multi-star registration; residual registration uncertainty unquantified",
            "single tracked source per run; field rotation between the paired runs is not modelled",
            "the OFF reference is the same-group OFF run captured after the ON run; no OFF "
            "reference is reused across pairs",
            "the two gain/label groups are separate configurations; no cross-pair comparison",
            "image-plane only: no RA/Dec or polar-axis direction is inferred",
            "f is a multiplier of physical platform speed under R = O + f*P (linear speed "
            "model); it is not a firmware parameter, and a negative f is the mathematical "
            "optimum only",
        ],
    }
    if not (u_on and u_off and 'vx' in u_on and 'vx' in u_off):
        block['status'] = 'incomplete'
        block['reason'] = 'missing or unfitted ON/OFF unit'
        return block
    T = np.array([u_on['vx'], u_on['vy']], float)
    O = np.array([u_off['vx'], u_off['vy']], float)
    nT = float(np.hypot(*T))
    nO = float(np.hypot(*O))
    P = T - O
    nP = float(np.hypot(*P))
    eO = O / nO if nO > 0 else np.zeros(2)
    t_par = float(np.dot(T, eO))
    t_perp = float(np.dot(T, np.array([-eO[1], eO[0]])))
    den = float(np.dot(P, P))
    f = float(-np.dot(O, P) / den) if den > 0 else None
    R = O + f * P if f is not None else None
    nR = float(np.hypot(*R)) if R is not None else None
    reduction = 100.0 * (1.0 - nT / nO) if nO > 0 else None
    block.update(
        status='ok',
        midtime_gap_s=(float(u_off['midtime'] - u_on['midtime'])
                       if u_on.get('midtime') and u_off.get('midtime') else None),
        on_speed_px_per_s=nT, off_speed_px_per_s=nO,
        P=[float(P[0]), float(P[1])], P_norm_px_per_s=nP,
        reduction_pct=reduction,
        T_parallel_px_per_s=t_par, T_perpendicular_px_per_s=t_perp,
        f=f, f_note=('negative mathematical optimum; not a speed recommendation'
                     if (f is not None and f < 0) else
                     'multiplies the current physical platform speed'),
        R=[float(R[0]), float(R[1])] if R is not None else None,
        R_norm_px_per_s=nR,
        norm_T_minus_norm_R_px_per_s=(nT - nR) if nR is not None else None,
        remaining_fraction_of_off_drift=(nR / nO) if (nR is not None and nO > 0) else None,
        speed_invariant_signed_residual_q_px_per_s=(
            float(O[1] * P[0] - O[0] * P[1]) / nP if nP > 0 else None),
        q_note=("signed speed-invariant residual q = dot(O, J(P))/norm(P) with J(P)=(-P_y, P_x): "
                "changing the scalar platform speed moves R along P and leaves q unchanged; the "
                "practical zero-compatibility test is whether the 95% envelope of q spans 0 "
                "(norm(R) is retained only as a descriptive prediction)"),
        ci_vx_on=u_on.get('ci_env_vx'), ci_vy_on=u_on.get('ci_env_vy'),
        ci_vx_off=u_off.get('ci_env_vx'), ci_vy_off=u_off.get('ci_env_vy'),
    )
    d_on, d_off = _load_draws(output, on_id), _load_draws(output, off_id)
    if d_on is not None and d_off is not None:
        cies = {}
        for tag in ('', '_half', '_double'):
            try:
                Td = np.stack([d_on['vx' + tag], d_on['vy' + tag]], 1)
                Od = np.stack([d_off['vx' + tag], d_off['vy' + tag]], 1)
            except KeyError:
                continue
            good = np.isfinite(Td).all(1) & np.isfinite(Od).all(1)
            Td, Od = Td[good], Od[good]
            if Td.shape[0] < 20:
                continue
            Pd = Td - Od
            nTd = np.hypot(Td[:, 0], Td[:, 1])
            nOd = np.hypot(Od[:, 0], Od[:, 1])
            red_d = np.where(nOd > 0, 100.0 * (1.0 - nTd / nOd), np.nan)
            den_d = np.sum(Pd * Pd, axis=1)
            fd = np.where(den_d > 0, -np.sum(Od * Pd, axis=1) / den_d, np.nan)
            Rd = Od + fd[:, None] * Pd
            nRd = np.hypot(Rd[:, 0], Rd[:, 1])
            nPd = np.hypot(Pd[:, 0], Pd[:, 1])
            qd = np.where(nPd > 0, (Od[:, 1] * Pd[:, 0] - Od[:, 0] * Pd[:, 1]) / nPd, np.nan)
            cies[tag or 'base'] = dict(
                n=float(good.sum()),
                nP=_finite_ci(np.hypot(Pd[:, 0], Pd[:, 1])),
                reduction=_finite_ci(red_d), f=_finite_ci(fd),
                nR=_finite_ci(nRd), nT_minus_nR=_finite_ci(nTd - nRd),
                q=_finite_ci(qd))
        if cies:
            base = cies.get('base', {})
            env = {}
            for k in ('nP', 'reduction', 'f', 'nR', 'nT_minus_nR', 'q'):
                los = [c[k][0] for c in cies.values() if c.get(k)]
                his = [c[k][1] for c in cies.values() if c.get(k)]
                env[k] = [min(los), max(his)] if los else None
            block['ci'] = base
            block['ci_env'] = env
            block['ci_block_scales'] = {t: {k: c.get(k) for k in
                                            ('nP', 'reduction', 'f', 'nR', 'nT_minus_nR', 'q')}
                                        for t, c in cies.items()}
            block['q_ci'] = base.get('q')
            block['q_ci_env'] = env.get('q')
            q_env = env.get('q')
            block['scalar_speed_correction_compatible_with_zero_residual'] = bool(
                q_env and q_env[0] is not None and q_env[0] <= 0.0 <= q_env[1])
            block['draws'] = dict(
                note=("ON and OFF are separate recordings; each unit's draws use its own "
                      "deterministic RNG stream, and no OFF reference is shared across pairs, so "
                      "no shared-reference covariance applies"),
                n_on=int(min(d_on['vx'].size, d_on['vy'].size)),
                n_off=int(min(d_off['vx'].size, d_off['vy'].size)))
    else:
        block['ci'] = None
        block['ci_env'] = None
        block['ci_status'] = 'bootstrap draws unavailable'
    return block


def _alternative_indicator(rows, run):
    """Indicative alternative-method slopes from engine-recorded columns.

    NOT the frozen primary estimator: when the clipped-core Moffat wing fit is
    not identifiable, vega_measure still records per-frame aperture and green
    sublattice centroids for every frame.  These are clipped-core centroids of
    whatever PSF was on sensor (for a compound multi-lobed mask pattern they
    are clipped-core pattern centroids); they are reported only as an explicit
    secondary diagnostic, are not used for pair f/reduction, and their
    systematics are unquantified.  Simple reproducible OLS on elapsed time.
    """
    import numpy as np
    sel = sorted([r for r in rows if r.get('run') == run], key=lambda r: r.get('frame') or 0)

    def col(key):
        vals = []
        for r in sel:
            v = r.get(key)
            try:
                vals.append(float(v))
            except (TypeError, ValueError):
                vals.append(np.nan)
        return np.array(vals, float)

    t_all = col('time')
    methods = {}
    for cx, cy in (('x20', 'y20'), ('x40', 'y40'),
                   ('xgreen1', 'ygreen1'), ('xgreen2', 'ygreen2')):
        xs, ys = col(cx), col(cy)
        m = np.isfinite(t_all) & np.isfinite(xs) & np.isfinite(ys)
        if int(m.sum()) < 30:
            continue
        t, x, y = t_all[m], xs[m], ys[m]
        tc = t - t.mean()
        vx = float(np.sum(tc * (x - x.mean())) / np.sum(tc * tc))
        vy = float(np.sum(tc * (y - y.mean())) / np.sum(tc * tc))
        rx = x - (x.mean() + vx * tc)
        ry = y - (y.mean() + vy * tc)
        sx = float(1.4826 * np.median(np.abs(rx - np.median(rx))))
        sy = float(1.4826 * np.median(np.abs(ry - np.median(ry))))
        methods[cx] = dict(method=cx, n=int(m.sum()), vx=vx, vy=vy,
                           speed=float(math.hypot(vx, vy)),
                           scatter_x_px=sx, scatter_y_px=sy)
    if not methods:
        return None
    vxs = [d['vx'] for d in methods.values()]
    vys = [d['vy'] for d in methods.values()]
    scat = [d['scatter_x_px'] for d in methods.values()] + \
           [d['scatter_y_px'] for d in methods.values()]
    vx_m = float(np.median(vxs))
    vy_m = float(np.median(vys))
    return dict(
        n_frames=int(len(sel)), methods=methods,
        vx_px_per_s=vx_m, vy_px_per_s=vy_m,
        speed_px_per_s=float(math.hypot(vx_m, vy_m)),
        method_spread_vx_px_per_s=float(max(vxs) - min(vxs)),
        method_spread_vy_px_per_s=float(max(vys) - min(vys)),
        median_robust_scatter_px=float(np.median(scat)),
        note=("indicative secondary diagnostic only: engine-recorded clipped-core aperture/green "
              "centroid slopes, NOT the frozen primary estimator (Moffat wing fit not "
              "identifiable on this run); no confidence interval; systematics unquantified; "
              "not used for pair f/reduction"),
    )


def _quality(rows):
    per = {}
    for r in rows:
        run = r.get('run')
        q = per.setdefault(run, dict(total=0, usable=0, flags={}, clipped_frames=0,
                                     max_saturation=0, lost_source=0, edge=0))
        q['total'] += 1
        if r.get('usable'):
            q['usable'] += 1
        fl = str(r.get('flags') or '')
        for tok in fl.split(';'):
            if tok:
                q['flags'][tok] = q['flags'].get(tok, 0) + 1
        sat = r.get('saturation')
        if isinstance(sat, (int, float)) and math.isfinite(float(sat)) and float(sat) > 0:
            q['clipped_frames'] += 1
            q['max_saturation'] = max(q['max_saturation'], int(sat))
        if 'source_lost' in fl:
            q['lost_source'] += 1
        if 'edge_aperture' in fl or 'annulus_clipped' in fl:
            q['edge'] += 1
    return per


def _ensure_annotations(root, output, rows, run_ids, diagnostics):
    """Fallback first/mid/last annotated PNGs when the engine wrote none for a run."""
    import matplotlib
    matplotlib.use('Agg', force=True)
    import matplotlib.pyplot as plt
    import numpy as np
    from vega_measure import MeasureSettings, load_frame, plot_frame, sat_info
    existing = set((diagnostics.get('annotations') or {}).get('images') or [])
    measure_dir = Path(output) / 'measure'
    plots_dir = Path(output) / 'plots'
    plots_dir.mkdir(parents=True, exist_ok=True)
    s = MeasureSettings()
    created, warnings = [], []
    for run in run_ids:
        run_tags = {run.replace('/', '__'), _san(run)}
        if any(any(t in f for t in run_tags) for f in existing):
            continue
        grp = sorted([r for r in rows if r.get('run') == run], key=lambda r: r.get('frame') or 0)
        usable = [r for r in grp if r.get('usable') and np.isfinite(float(r.get('x') or np.nan))
                  and np.isfinite(float(r.get('y') or np.nan))]
        picks = usable or [r for r in grp if np.isfinite(float(r.get('x') or np.nan))]
        if not picks:
            warnings.append(f'no measurable row for annotation fallback: {run}')
            continue
        sel = [picks[0], picks[len(picks) // 2], picks[-1]]
        seen = set()
        for row in sel:
            fr = row.get('frame')
            if fr in seen:
                continue
            seen.add(fr)
            try:
                arr, meta = load_frame(root / row['path'])
                _n, sat, _sc = sat_info(arr, meta['sat_value'])
            except Exception as ex:
                warnings.append(f'annotation fallback read failed {row.get("path")}: '
                                f'{type(ex).__name__}')
                continue
            png = plots_dir / (_san(f'{run}__frame-{fr}') + '__annotated.png')
            if plot_frame(plt, arr, sat, row, run, png, [], s):
                created.append(str(png.relative_to(output)))
            else:
                warnings.append(f'annotation fallback plot failed: {png.name}')
    return created, warnings


# ---------------------------------------------------------------------------
# reporting
# ---------------------------------------------------------------------------
def _num(x, nd=3):
    try:
        return f"{float(x):.{nd}f}"
    except (TypeError, ValueError):
        return 'n/a'


def _ci(ci, nd=3):
    if not ci or len(ci) != 2 or ci[0] is None or ci[1] is None:
        return 'n/a'
    return f"[{float(ci[0]):.{nd}f}, {float(ci[1]):.{nd}f}]"


def _unit_row(u):
    return (f"| {u['id']} | {u.get('state')} | {_num(u.get('exposure_ms'), 0)} | "
            f"{u.get('n')} | {_num(u.get('span'), 1)} | {_num(u.get('vx'))} | {_num(u.get('vy'))} | "
            f"{_num(u.get('speed'))} {_ci(u.get('ci_env_speed'))} | "
            f"{_num(u.get('radial_rms'))} {_ci(u.get('ci_env_radial_rms'))} | "
            f"{u.get('estimator')} | {u.get('ci_status')} |")


def _pair_row(b):
    if b.get('status') != 'ok':
        return (f"| {b['group']} | {b['on']} | {b['off']} | - | - | - | - | - | - | - | "
                f"{b.get('status')} |")
    ci = b.get('ci_env') or {}
    return (f"| {b['group']} | {b['on']} | {b['off']} | {_num(b.get('midtime_gap_s'), 1)} | "
            f"({_num(b['P'][0])}, {_num(b['P'][1])}) {_num(b['P_norm_px_per_s'])} "
            f"{_ci(ci.get('nP'))} | {_num(b.get('reduction_pct'), 1)} {_ci(ci.get('reduction'), 1)} | "
            f"{_num(b.get('T_parallel_px_per_s'))} | {_num(b.get('T_perpendicular_px_per_s'))} | "
            f"{_num(b.get('f'))} {_ci(ci.get('f'))} | {_num(b.get('R_norm_px_per_s'))} "
            f"{_ci(ci.get('nR'))} | {_num(b.get('remaining_fraction_of_off_drift'), 3)} |")


def _run_table_row(uid, units, indicative):
    u = units.get(uid)
    if u is not None and 'vx' in u:
        return _unit_row(u)
    ind = indicative.get(uid)
    if ind:
        return (f"| {uid} | - | - | {ind['n_frames']} | - | "
                f"{_num(ind['vx_px_per_s'])} | {_num(ind['vy_px_per_s'])} | "
                f"{_num(ind['speed_px_per_s'])} (indicative, no CI) | - | primary unavailable; "
                f"indicative alternative-method slope | n/a |")
    return f"| {uid} | - | - | - | - | - | - | - | - | no fitted unit | - |"


def _write_report(output, runs, units, pairs, quality, versions, plot_paths, included,
                  indicative):
    lines = []
    A = lines.append
    A("# 2026-10-08 tracking session - measured results")
    A("")
    A(f"Included runs: {', '.join(included)}")
    A("")
    A(f"Session: {SESSION_LINE}.")
    A(f"Compass: {COMPASS}.")
    A("")
    A("Native display coordinates: zero-based pixels, X right, Y down, TOP-DOWN rows, no flip; "
      "all rates are pixels/s. Nominal angular scale 0.4984732818 arcsec/px is nominal optics "
      "applied by equipment continuity, not a plate solution.")
    A("")
    A("## Motor ON runs (current drift)")
    A("")
    A("| run | state | exp ms | n | span s | vx px/s | vy px/s | speed px/s (95% env CI) | "
      "radial RMS px (95% env CI) | estimator | ci status |")
    A("|---|---|---|---|---|---|---|---|---|---|---|")
    for uid in included:
        u = units.get(uid)
        state = (u or {}).get('state') or ('ON' if uid in ON_RUNS else 'OFF')
        if state != 'ON':
            continue
        A(_run_table_row(uid, units, indicative))
    A("")
    A("## OFF reference runs (motor stopped)")
    A("")
    A("| run | state | exp ms | n | span s | vx px/s | vy px/s | speed px/s (95% env CI) | "
      "radial RMS px (95% env CI) | estimator | ci status |")
    A("|---|---|---|---|---|---|---|---|---|---|---|")
    for uid in included:
        u = units.get(uid)
        state = (u or {}).get('state') or ('ON' if uid in ON_RUNS else 'OFF')
        if state == 'ON':
            continue
        A(_run_table_row(uid, units, indicative))
    A("")
    A("## ON vs same-group OFF (conditional identity basis)")
    A("")
    A("P = T - O (T = ON velocity, O = same-group OFF velocity); reduction = 100*(1-|T|/|O|); "
      "T_parallel/T_perpendicular are signed projections of T on O; f minimizes |O + f*P| "
      "(physical-speed multiplier); R = O + f*P is the predicted residual at that speed.")
    A("")
    A("| pair | ON | OFF | OFF-ON mid gap s | P px/s (95% env) | reduction % (95% env) | "
      "T_parallel px/s | T_perpendicular px/s | f (95% env) | predicted norm(R) px/s (95% env) | "
      "remaining norm(R)/norm(O) |")
    A("|---|---|---|---|---|---|---|---|---|---|---|")
    for b in pairs:
        A(_pair_row(b))
    A("")
    for b in pairs:
        A(f"- {b['group']}: {b['note']}.")
        if b.get('status') != 'ok':
            A(f"  - status: {b.get('status')} ({b.get('reason', 'n/a')})")
            ai = b.get('alternative_method_indicative')
            if ai:
                A(f"  - indicative alternative-method line (NOT the frozen primary; no CI): "
                  f"T=({_num(ai['T']['vx_px_per_s'])}, {_num(ai['T']['vy_px_per_s'])}) px/s, "
                  f"O=({_num(ai['O']['vx_px_per_s'])}, {_num(ai['O']['vy_px_per_s'])}) px/s, "
                  f"indicative reduction {_num(ai['reduction_pct'], 1)}%")
            continue
        A(f"  - T = ({_num(units[b['on']]['vx'])}, {_num(units[b['on']]['vy'])}) px/s, "
          f"O = ({_num(units[b['off']]['vx'])}, {_num(units[b['off']]['vy'])}) px/s; "
          f"|T|-|R| = {_num(b.get('norm_T_minus_norm_R_px_per_s'))} px/s")
        A(f"  - f note: {b.get('f_note')}; speed-invariant signed residual q = "
          f"{_num(b.get('speed_invariant_signed_residual_q_px_per_s'))} px/s "
          f"(95% env {_ci(b.get('q_ci_env'))}); zero-compatible within uncertainty: "
          f"{b.get('scalar_speed_correction_compatible_with_zero_residual')}")
        A(f"  - limits: {'; '.join(b['limits'])}")
    A("")
    A("## Alternative-method indicative checks (frozen primary unavailable)")
    A("")
    A("These slopes come from the engine-recorded per-frame aperture (x20/x40) and raw-green "
      "sublattice centroids and are NOT the frozen primary estimator; no confidence interval; "
      "systematics unquantified; not used for f/reduction.")
    A("")
    A("| run | methods | vx px/s (spread) | vy px/s (spread) | median robust scatter px |")
    A("|---|---|---|---|---|")
    for uid in sorted(indicative):
        ind = indicative[uid]
        A(f"| {uid} | {', '.join(sorted(ind['methods']))} | "
          f"{_num(ind['vx_px_per_s'])} ({_num(ind['method_spread_vx_px_per_s'], 4)}) | "
          f"{_num(ind['vy_px_per_s'])} ({_num(ind['method_spread_vy_px_per_s'], 4)}) | "
          f"{_num(ind['median_robust_scatter_px'])} |")
    A("")
    A("Morphology note: the gain-150 pair shows a compound multi-lobed mask pattern (several "
      "saturated replica images along a diagonal plus faint streaks) in the first/mid/last "
      "annotated PNGs; the single elliptical Moffat wing fit is not identifiable there. The "
      "gain-100 pair shows a single clean clipped core.")
    A("")
    A("## Quality / morphology (measured frames)")
    A("")
    A("| run | usable/total | clipped frames | max clipped px | source_lost | edge | flags |")
    A("|---|---|---|---|---|---|---|")
    for run in sorted(quality):
        q = quality[run]
        flagstr = ', '.join(f"{k}={v}" for k, v in sorted(q['flags'].items())) or 'none'
        A(f"| {run} | {q['usable']}/{q['total']} | {q['clipped_frames']} | {q['max_saturation']} | "
          f"{q['lost_source']} | {q['edge']} | {flagstr} |")
    A("")
    A("## Coordinate limits and provenance")
    A("")
    A("- Target identity not newly confirmed (FITS OBJECT = 'Not Set'); analysis is target-agnostic.")
    A("- Within-pair ON/OFF vector subtraction is conditional on an assumed-continuity identity "
      "basis; no independent registration was measured; parity/orientation unverified.")
    A("- The two pairs are separate configurations (gain/offset and mask label differ) and are "
      "never pooled or compared with each other.")
    A("- Image-plane only: no RA/Dec, compass, alt-az or polar-axis direction is inferred; the "
      "user's 'up moves star down' note is a screen-direction observation, not a sky calibration.")
    A("- Intervals describe the recorded runs, not all wind conditions; within-exposure motion "
      "cannot be bounded at ~12 Hz sampling; residual scatter is not attributed to wind.")
    A("")
    A("## Plots")
    A("")
    for p in plot_paths:
        A(f"- {p}")
    A("")
    A("## Reproduction")
    A("")
    A("Command: `MPLBACKEND=Agg uv run --offline --no-project --python 3.14 --with "
      "'numpy==2.5.3' --with 'scipy==1.18.1' --with 'astropy==8.0.1' --with "
      "'matplotlib==3.11.2' python analysis/vega_oct08.py --root "
      f"{_SESSION_ROOT} --output {output}`")
    A("")
    A("Versions: " + ", ".join(f"{k}={v}" for k, v in versions.items()))
    A("")
    (Path(output) / 'report.md').write_text("\n".join(lines) + "\n")


def _probe(root, manifest):
    import numpy as np
    from vega_measure import MeasureSettings, cell_image, detect_full, load_frame, sat_info
    s = MeasureSettings()
    by_run = {}
    for row in manifest:
        by_run.setdefault(row['run'], []).append(row)
    out = []
    for run in sorted(by_run):
        rows = sorted(by_run[run], key=lambda r: r['frame'])
        picks = [rows[0], rows[len(rows) // 2], rows[-1]]
        for row in picks:
            entry = dict(run=run, frame=row['frame'], path=row['path'])
            try:
                arr, meta = load_frame(root / row['path'])
                n_sat, _m, _c = sat_info(arr, meta['sat_value'])
                cells = cell_image(arr)
                sub = cells[::3, ::3]
                bg = float(np.median(sub))
                noise = float(1.4826 * np.median(np.abs(sub - bg)))
                coarse = detect_full(cells, noise, s)
                entry.update(
                    background_adu=float(np.median(arr)), cell_background=bg,
                    cell_noise_mad=noise, saturation_pixels=int(n_sat),
                    shape=[int(arr.shape[1]), int(arr.shape[0])])
                if coarse is None:
                    entry['coarse_source'] = None
                    entry['coarse_note'] = 'no broad source passed detect_full'
                else:
                    entry['coarse_source'] = dict(
                        x_native=2.0 * coarse['x_cell'] + 0.5,
                        y_native=2.0 * coarse['y_cell'] + 0.5,
                        snr6=float(coarse['snr6']), broadness=float(coarse['broadness']))
            except Exception as ex:
                entry['error'] = f'{type(ex).__name__}: {ex}'
            out.append(entry)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=None)
    parser.add_argument('--output', type=Path, default=None)
    parser.add_argument('--manifest-only', action='store_true')
    parser.add_argument('--probe', action='store_true',
                        help='read first/mid/last frames per run and report morphology only')
    parser.add_argument('--priority-on', action='store_true',
                        help='measure only the two ON runs and write on_priority.json, then stop')
    args = parser.parse_args()
    root = (args.root or _SESSION_ROOT).resolve()
    output = (args.output or _DEFAULT_OUTPUT).resolve()
    output.mkdir(parents=True, exist_ok=True)
    (output / 'plots').mkdir(exist_ok=True)
    import sys
    import numpy as np
    import scipy
    import astropy
    import matplotlib
    from vega_tracking import dump, export_csv, freeze
    versions = dict(python=sys.version.split()[0], numpy=np.__version__,
                    scipy=scipy.__version__, astropy=astropy.__version__,
                    matplotlib=matplotlib.__version__)
    dump(output / 'environment.json', versions)
    manifest, runs = freeze(root, output, expect=EXPECT, labels=OCT8_LABELS,
                            anomalies={}, gain_overrides={},
                            strict_filename_check=False, audit=OCT8_AUDIT)
    audit_path = output / 'audit.json'
    audit_payload = json.loads(audit_path.read_text())
    audit_payload['exposure_audit'] = _exposure_audit(manifest, runs)
    audit_payload['timing_audit'] = _timing_audit(manifest, root)
    dump(audit_path, audit_payload)
    print(f'2026-10-08 manifest: {len(manifest)} frames in {len(runs)} runs '
          f'({root} -> {output})', flush=True)
    if args.manifest_only:
        return
    if args.probe:
        probe = _probe(root, manifest)
        dump(output / 'probe.json', probe)
        for e in probe:
            print(json.dumps(e), flush=True)
        return
    from vega_measure import measure
    from vega_stats import analyse
    run_filter = tuple(ON_RUNS) if args.priority_on else None
    settings = {'do_coadds': False, 'ts_enabled': False, 'do_annotations': True}
    if run_filter:
        settings['run_filter'] = run_filter
    rows, diagnostics = measure(root, output, manifest, settings=settings,
                                session=MEASURE_SESSION)
    bypath = {r['path']: r for r in manifest}
    for row in rows:
        row.update({k: bypath[row['path']][k]
                    for k in ('usable_time', 'stage', 'state', 'exposure')})
    export_csv(output / 'centroids.csv', rows)
    dump(output / 'source_diagnostics.json', diagnostics)
    stats = analyse(rows, output)
    stats = _oct08_stats_provenance(stats)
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
    if args.priority_on:
        priority = dict(
            note=('intermediate ON-only snapshot; superseded by results.json/report.md from the '
                  'full four-run session run'),
            versions=versions, session=SESSION_LINE, compass_heading=COMPASS,
            coordinate_convention=('zero-based native px, X right, Y down, TOP-DOWN, no flip; '
                                   'pixels/s'),
            runs={uid: {k: units[uid].get(k) for k in
                        ('id', 'state', 'stage', 'exposure_ms', 'n', 'span', 'midtime',
                         'time_first', 'time_last', 'vx', 'vy', 'speed', 'ci_vx', 'ci_vy',
                         'ci_speed', 'ci_env_vx', 'ci_env_vy', 'ci_env_speed', 'radial_rms',
                         'ci_radial_rms', 'ci_env_radial_rms', 'sigma_x_robust',
                         'sigma_y_robust', 'rms_x', 'rms_y', 'radial_p95', 'estimator',
                         'ci_status', 'bootstrap', 'method_sensitivity')}
                  for uid in units},
            limits=[
                'ON-run velocities are native-run pixel-space fits; no cross-run subtraction or '
                'registration has been performed yet',
                'conditional on assumed continuity for any later within-pair subtraction; not a '
                'measured registration',
            ])
        dump(output / 'on_priority.json', priority)
        print(f'priority ON snapshot -> {output / "on_priority.json"}', flush=True)
        return
    included = [r['run'] for r in runs]
    annotations_created, ann_warnings = _ensure_annotations(
        root, output, rows, included, diagnostics)
    indicative = {run: _alternative_indicator(rows, run) for run in included
                  if not (units.get(run) or {}).get('vx')}
    indicative = {k: v for k, v in indicative.items() if v}
    pairs = [_pair_block(p, units, output) for p in PAIR_GROUPS]
    for b in pairs:
        if b.get('status') == 'incomplete':
            on_i, off_i = indicative.get(b['on']), indicative.get(b['off'])
            if on_i and off_i:
                b['status'] = 'primary_unavailable'
                b['reason'] = ('frozen primary estimator unavailable for both runs (Moffat wing '
                               'fit not identifiable on a compound mask PSF); P/reduction/f '
                               'withheld on the primary basis; see alternative_method_indicative')
                b['alternative_method_indicative'] = dict(
                    T=on_i, O=off_i,
                    reduction_pct=(100.0 * (1.0 - on_i['speed_px_per_s'] / off_i['speed_px_per_s'])
                                   if off_i['speed_px_per_s'] > 0 else None),
                    note=('indicative only, not the frozen primary; no CI; systematics '
                          'unquantified; not used for f'))
    dump(output / 'pairs.json', pairs)
    quality = _quality(rows)
    plot_paths = []
    for rel in (stats.get('plot_map') or {}):
        plot_paths.append(rel)
    for rel in ((diagnostics.get('annotations') or {}).get('images') or []):
        plot_paths.append(str(Path('measure') / rel))
    plot_paths.extend(annotations_created)
    plot_paths = sorted(dict.fromkeys(plot_paths))
    results = dict(
        session='2026-10-08', generated_utc=datetime.now(timezone.utc).isoformat(),
        versions=versions, session_line=SESSION_LINE, compass_heading=COMPASS,
        coordinate_convention=('zero-based native px, X right, Y down, TOP-DOWN rows, no flip; '
                               'rates in px/s'),
        nominal_arcsec_per_pixel=0.4984732818,
        included_runs=included,
        runs=[{k: r.get(k) for k in
               ('run', 'state', 'stage', 'total', 'first_frame', 'last_frame', 'raw_span',
                'accepted_span', 'midtime', 'median_interval', 'max_interval',
                'log_start', 'log_end')} for r in runs],
        units={uid: {k: units[uid].get(k) for k in
                     ('id', 'state', 'stage', 'exposure_ms', 'n', 'span', 'midtime',
                      'time_first', 'time_last', 'vx', 'vy', 'speed', 'ci_vx', 'ci_vy',
                      'ci_speed', 'ci_env_vx', 'ci_env_vy', 'ci_env_speed', 'radial_rms',
                      'ci_radial_rms', 'ci_env_radial_rms', 'sigma_x_robust', 'sigma_y_robust',
                      'rms_x', 'rms_y', 'radial_p95', 'max_residual_px', 'estimator',
                      'ci_status', 'status')}
               for uid in units},
        pairs=pairs, quality=quality, plots=plot_paths,
        alternative_method_indicative=indicative,
        annotation_fallback_created=annotations_created,
        annotation_fallback_warnings=ann_warnings,
        coordinate_limits=[
            'native sensor pixels/s, X right, Y down, TOP-DOWN, no flip',
            'no RA/Dec or polar-axis direction is inferred; the user screen-direction note is '
            'not a sky calibration',
            'within-pair ON/OFF subtraction is conditional on an assumed within-pair continuity '
            'of camera orientation/optics; no measured registration; parity/orientation '
            'unverified; registration uncertainty unquantified',
            'the two gain/label pairs are separate configurations and are never pooled',
            '0.4984732818 arcsec/px is nominal optics by continuity, not a plate solution',
            'f is a physical-speed multiplier under R = O + f*P, not a firmware parameter',
            'intervals describe the recorded runs, not all wind conditions; within-exposure '
            'motion cannot be bounded at ~12 Hz sampling',
        ],
        provenance=dict(confirmation_scope=CONFIRMATION_SCOPE, target=TARGET_NOTE,
                        polar_alignment=POLAR_ALIGNMENT_NOTE, levelling=LEVELLING_NOTE,
                        exposure=EXPOSURE_AUTHORITY, timing=TIMING_POLICY,
                        observing=OBSERVING_NOTE, up_down=UP_DOWN_NOTE,
                        sources='read-only FITS + logs under ' + str(root)))
    dump(output / 'results.json', results)
    _write_report(output, runs, units, pairs, quality, versions, plot_paths, included,
                  indicative)
    print(f'2026-10-08 full session: {len(rows)} centroid rows, {len(units)} units, '
          f'{len(pairs)} pairs -> {output}', flush=True)


if __name__ == '__main__':
    main()
