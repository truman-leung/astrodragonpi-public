#!/usr/bin/env python3
"""Session driver for the 2026-10-05 capture sessions (stars and nebula).

Reuses the frozen 2026-10-06 estimator stack (vega_tracking.freeze for the
manifest, vega_measure.measure for native-pixel centroids, vega_stats.analyse
for motion statistics) with 2026-10-05 session provenance supplied through the
``session`` hooks.  The 2026-10-06 user confirmations (target, camera
orientation, native focus, motor setting) are NOT auto-applied: they are
described as assumed continuity, conditional and unverified.  Header/log
settings are taken from the actual files, never hardcoded.  Sources are
read-only; every output is written under --output.

Fields (--field, default stars):
    stars  : ../2026-10-05 (713 frames in 2 runs)         -> its analysis/results
    nebula : ../../nebula/2026-10-05 (113 frames in 2 runs) -> its analysis/results

Outputs (under --output):
    manifest.csv, audit.json, environment.json   (freeze stage)
    centroids.csv, source_diagnostics.json       (measure stage)
    motion.json                                  (stats stage)
    measure/, plots/, bootstrap/                 (estimator artifacts)

The report stage is owned by ``vega_oct05_report.deliver(output, runs, rows,
diagnostics, stats, versions)`` (same call for every field; the renderer infers
the field from the run ids) and is skipped by --manifest-only/--motion-only.

Usage:
    MPLBACKEND=Agg uv run --offline --no-project --python 3.14 \
        --with 'numpy==2.5.3' --with 'scipy==1.18.1' --with 'astropy==8.0.1' \
        --with 'matplotlib==3.11.2' \
        python analysis/vega_oct05.py [--field stars|nebula] [--root PATH] \
        [--output PATH] [--manifest-only] [--motion-only]
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
from pathlib import Path

_HERE = Path(__file__).resolve()
_STARS_ROOT = _HERE.parents[2] / '2026-10-05'
_NEBULA_ROOT = _HERE.parents[2].parent / 'nebula' / '2026-10-05'

FIELD_CONFIG = {
    'stars': dict(root=_STARS_ROOT, output=_STARS_ROOT / 'analysis' / 'results',
                  expect=(713, 2)),
    'nebula': dict(root=_NEBULA_ROOT, output=_NEBULA_ROOT / 'analysis' / 'results',
                   expect=(113, 2)),
}

# ---------------------------------------------------------------------------
# session policy passed to vega_tracking.freeze (shared by both fields)
# ---------------------------------------------------------------------------
SESSION_LABELS = {
    'tracking-on': ('ON', 'initial'),
    'tracking-off': ('OFF', 'initial'),
}

CONFIRMATION_SCOPE = (
    "2026-10-06 user confirmations (target identity, unchanged camera "
    "orientation, native focus, motor-speed setting) are NOT auto-applied to "
    "this session; where used, they are labelled assumed continuity, "
    "conditional and unverified")
LEVELLING = (
    "user recalls both levelling directions (east-west and north-south) "
    "checked close to 0 deg during the 2026-10-05 night; the reference surface "
    "and reading precision are unknown; this is a setup recollection, not a "
    "polar-alignment measurement")
OCT6_LEVELLING = (
    "levelling was NOT checked on 2026-10-06 (the user focused on polar "
    "alignment); an unmeasured 2026-10-06 level is neither level nor unlevel "
    "and no between-night change is attributed to levelling")
TIMING_POLICY = (
    "no 2026-10-06 first-frame anomaly or any other exclusion is auto-applied; "
    "all header DATE-OBS values are used as-is and coarse filename/header "
    "disagreements would be recorded (strict check disabled) rather than "
    "excluded")
POLAR_ALIGNMENT_NOTE = (
    "user states the platform polar alignment was attempted and believed "
    "correct on BOTH 2026-10-05 and 2026-10-06; this is an attempt/belief "
    "record only: it is NOT verification of the actual polar-axis orientation "
    "and is not used to convert image-plane drift into a polar-axis error; it "
    "does not justify describing this session as merely levelled versus the "
    "2026-10-06 session as polar aligned")
EXPOSURE_AUTHORITY = (
    "exposure authority is the FITS header EXPTIME (capture logs corroborate "
    "it): 24 ms per frame for the stars session and 500 ms for the "
    "nebula-labelled session; the user's earlier ~1 s per-frame recollection "
    "is superseded (the user states the files are the source of truth) - it is "
    "neither a conflict nor the cadence basis; cadence is measured from "
    "DATE-OBS timestamps")
EXPOSURE_NOTE_STARS = (
    "measured exposure 24 ms per frame (header EXPTIME; logs agree; median "
    "DATE-OBS frame interval ~84 ms); the user's earlier ~1 s recollection is "
    "superseded by the header values (files are the source of truth) and is "
    "not the cadence basis")
EXPOSURE_NOTE_NEBULA = (
    "measured exposure 500 ms per frame (header EXPTIME; logs agree; median "
    "DATE-OBS frame interval ~500 ms); the user's earlier ~1 s recollection is "
    "superseded by the header values (files are the source of truth) and is "
    "not the cadence basis")


def _audit(session_line, sources_line, target_note):
    return {
        'session_provenance': {
            'session': session_line,
            'confirmation_scope': CONFIRMATION_SCOPE,
            'target_note': target_note,
            'polar_alignment': POLAR_ALIGNMENT_NOTE,
            'exposure_authority': EXPOSURE_AUTHORITY,
            'levelling': LEVELLING,
            'oct6_levelling': OCT6_LEVELLING,
            'sources': sources_line,
        },
        'nominal_scale_basis': (
            "206264.80624709636 * 0.0029 / 1200 = 0.4984732818 arcsec per "
            "native pixel; nominal optics only, conditional on assumed "
            "continuity of the camera (SV705C, 2.9 um) and nominally 1200 mm "
            "native-focus optics; NOT a plate solution"),
        'timing_policy': TIMING_POLICY,
    }


STARS_AUDIT = _audit(
    ("2026-10-05 stars: one ON run (tracking-on/23h34m48s, 356 frames) and "
     "one OFF run (tracking-off/23h35m45s, 357 frames); both 24 ms exposure, "
     "gain 275 (headers and logs agree), 3856x2180 RAW GRBG 1x1, no capture "
     "flip"),
    ("read-only: all 713 FITS headers audited after the logs; the take2 zip "
     "archives (and macOS ._ companions) in the two capture directories are "
     "archives only, are not part of the frozen manifest and are listed per "
     "run in audit.json extra_files"),
    ("target confirmed by the user to be Vega in all 2026-10-05 runs (FITS "
     "OBJECT = 'Not Set' and log Object Name = tracking-on / tracking-off are "
     "uninformative); camera optics and orientation for this session are NOT "
     "newly confirmed (assumed continuity only)"),
)

NEBULA_AUDIT = _audit(
    ("2026-10-05 nebula: one ON run (tracking-on/23h23m37s, 52 frames) and "
     "one OFF run (tracking-off/23h24m44s, 61 frames); both 500 ms exposure, "
     "gain 275, offset 54 (headers and logs agree), 3856x2180 RAW GRBG 1x1, "
     "no capture flip"),
    ("read-only: all 113 FITS headers audited after the logs; trackon.zip / "
     "trackoff.zip (and macOS ._ companions) are archives only, are not part "
     "of the frozen manifest and are listed per run in audit.json "
     "extra_files"),
    ("target confirmed by the user to be Vega in all 2026-10-05 runs; the "
     "'nebula' folder label is a misplaced label from a forgotten object "
     "relabel and establishes no nebular object (no nebular object is "
     "asserted); parent visually observed multiple background stars in these "
     "500 ms frames; camera optics and orientation for this session are NOT "
     "newly confirmed (assumed continuity only)"),
)

# ---------------------------------------------------------------------------
# session provenance passed to vega_measure.measure (per field)
# ---------------------------------------------------------------------------
def _identity_block(field):
    """Shared assumed-continuity provenance for a single ON/OFF pair."""
    return dict(
        identity_provenance=(
            "assumed continuity (NOT user-confirmed for this session): the same "
            "camera, mounting and optics are assumed fixed between the ON and "
            f"OFF runs of this single 2026-10-05 {field} session; any real "
            "orientation, parity or scale change would invalidate conditional "
            "common-pixel-coordinate subtraction"),
        identity_note=(
            "identity linear part only (translation is not applied to vectors); "
            "authorizes conditional common-pixel-coordinate vector subtraction "
            "and physical-speed f under the stated assumed-continuity premise, "
            "but is NOT a measured registration"),
        field_rationale=(
            "Field overlap is ASSUMED by continuity, not user-confirmed and not "
            "measured: one short ON/OFF pair on the same equipment within one "
            "session; coadds/candidate search disabled. Conditional "
            "common-pixel comparison only; parity and relative orientation "
            "remain unverified and residual registration uncertainty is "
            "unquantified."),
        scale_rationale=(
            "The two runs share one camera/binning/frame geometry (3856x2180, "
            "GRBG, 1x1). 0.498473 arcsec/px is nominal optics (1200 mm nominal, "
            "2.9 um) conditional on assumed continuity (focus/optics not "
            "confirmed for this session); not an independent calibration. "
            "Identical pixel scale supports scalar magnitude ratios. (coadds "
            "disabled: no candidate-based scale check ran)"),
        registration_limitations=[
            "Coadds/candidate search disabled: measured registration not "
            "attempted; the conditional identity basis rests on an "
            "assumed-continuity premise (NOT a user confirmation) and its "
            "residual uncertainty is unquantified."],
        registration_plot_prefix=(
            "conditional identity basis rests on an assumed-continuity premise "
            "(not user-confirmed for this session)"),
        robustness=dict(
            method_fields=(
                "rows carry x/y (primary, flux-weighted on float 2x2 Bayer "
                "cell sums), x20/y20, x40/y40, xmoffat/ymoffat and both "
                "raw-green sublattice centroids for every frame; run summaries "
                "carry per-method offsets, scatter and indicative OLS slopes"),
            method_note=(
                "slopes here are indicative OLS on correlated ~12 Hz samples; "
                "the stats module owns authoritative Huber fits and bootstrap "
                "intervals"),
            reference_note=(
                "the single OFF run is the reference for the single ON run; "
                "vector subtraction is conditional on the assumed-unchanged "
                "camera orientation/scale (identity basis, not a measured "
                "transform); no reference is reused for more than one "
                "comparison"),
            long_segment_note=(
                "no long run or manual-move episode exists in this session; "
                "long-run segmentation machinery is inactive"),
            repeatability_note=(
                "no same-stage run repeats exist in this session; run-to-run "
                "repeatability is not estimable from 2026-10-05 alone and the "
                "statistical intervals describe this single recorded pair"),
            identity_basis_note=(
                "assumed (NOT user-confirmed for this session) unchanged "
                "camera orientation and native-focus optics authorize "
                "conditional common-pixel-coordinate vector subtraction; "
                "independent registration remains unverified and its residual "
                "uncertainty is unquantified"),
            nonstationarity_note=(
                "travel-position sensitivity cannot be probed within this "
                "session (one capture of each state and no coadds); no "
                "sector-position comparison is available here"),
        ),
    )


def _limitations(field, exposure_gain, extra):
    return [
        f"Exposure {exposure_gain} (headers and logs agree): per-frame "
        "saturation counts and measured background are recorded; clipped "
        "frames use the Moffat wing fit.",
        "Moffat is fitted on 2x2 cell sums (scale radii in cell units); "
        "agreement with the cell-based flux centroids is ~1 native px in "
        "sampled frames and is reported as a method systematic, not as formal "
        "uncertainty.",
        "ON/OFF comparison assumes the camera stayed fixed relative to the OTA "
        "and the optics were unchanged between the two runs (assumed "
        "continuity, NOT user-confirmed for this session); field rotation "
        "between runs is not modelled without matched stars.",
        "Residual image scatter is not attributed to wind; within-exposure "
        "motion cannot be bounded at ~12 Hz sampling.",
        "No candidate persistence check ran (coadds/candidate search disabled "
        "in this session): a single measured source is tracked and "
        "registration/orientation are not independently verified.",
        extra,
    ]


STARS_MEASURE_SESSION = {
    **_identity_block('stars'),
    'context': dict(
        target=("On-sensor tracking source confirmed by the user to be Vega in "
                "all 2026-10-05 runs; FITS OBJECT = 'Not Set' and log Object "
                "Name = tracking-on / tracking-off are uninformative; optics/"
                "orientation are not newly confirmed for this session"),
        camera=("SVBONY SV705C / IMX585, 2.9 um, 3856x2180 RAW GRBG, 1x1 "
                "binning, no flip, 24 ms, gain 275 (headers and logs agree); "
                "native focus and a fixed camera orientation relative to the "
                "OTA are ASSUMED by continuity, not user-confirmed for this "
                "session"),
        platform=("Same homemade motorised VNS equatorial platform as the "
                  "2026-10-06 session (assumed continuity; the 2026-10-06 "
                  "design description is intended, not measured): OFF capture "
                  "= motor stopped, ON capture = motor running; no motor-speed "
                  "setting is user-confirmed for this session"),
        travel=dict(no_resets=True, off_means_stopped_motor=True,
                    note=("one short ON/OFF pair ~57 s apart in capture start; "
                          "both runs occupy nearby sector travel positions; no "
                          "reset is logged")),
        slipping="not assessed for this session (no slipping observation "
                 "recorded)",
        motor_setting=("not user-confirmed for this session; the 2026-10-06 "
                       "single motor-speed setting is not automatically "
                       "applied and no numeric firmware recommendation is "
                       "made"),
        interventions=["none reported in the 2026-10-05 stars logs (no manual "
                       "recentering and no adjustment between the ON and OFF "
                       "runs; the OFF run stopped the motor)"],
        observing=("wind/balcony context is 2026-10-06 provenance; not "
                   "re-confirmed for this session"),
        levelling=LEVELLING,
        polar_alignment=POLAR_ALIGNMENT_NOTE,
        exposure_note=EXPOSURE_NOTE_STARS,
    ),
    'adu_convention': (
        "true ADU = stored int16 * BSCALE + BZERO (BZERO 32768), "
        "do_not_scale_image_data=True with explicit decoding; saturation mask "
        "uses decoded 65520; measured per-frame background is recorded in the "
        "centroids table (the ~3376 value quoted for 2026-10-06 does not apply "
        "to this 24 ms / gain 275 session)"),
    'limitations': _limitations(
        'stars', "24 ms at gain 275",
        "saturation_full_frame is a full-frame count in these single-pass "
        "short runs."),
}

NEBULA_MEASURE_SESSION = {
    **_identity_block('nebula'),
    'context': dict(
        target=("On-sensor tracking source confirmed by the user to be Vega in "
                "all 2026-10-05 runs, including the session in the 'nebula' "
                "folder (a misplaced folder label from a forgotten object "
                "relabel; no nebular object is asserted; parent visually "
                "observed multiple background stars in these 500 ms frames); "
                "optics/orientation are not newly confirmed for this session"),
        camera=("SVBONY SV705C / IMX585, 2.9 um, 3856x2180 RAW GRBG, 1x1 "
                "binning, no flip, 500 ms, gain 275, offset 54 (headers and "
                "logs agree); native focus and a fixed camera orientation "
                "relative to the OTA are ASSUMED by continuity, not "
                "user-confirmed for this session"),
        platform=("Same homemade motorised VNS equatorial platform as the "
                  "2026-10-06 session (assumed continuity; the 2026-10-06 "
                  "design description is intended, not measured): OFF capture "
                  "= motor stopped, ON capture = motor running; no motor-speed "
                  "setting is user-confirmed for this session"),
        travel=dict(no_resets=True, off_means_stopped_motor=True,
                    note=("one short ON/OFF pair ~67 s apart in capture start; "
                          "both runs occupy nearby sector travel positions; no "
                          "reset is logged")),
        slipping="not assessed for this session (no slipping observation "
                 "recorded)",
        motor_setting=("not user-confirmed for this session; the 2026-10-06 "
                       "single motor-speed setting is not automatically "
                       "applied and no numeric firmware recommendation is "
                       "made"),
        interventions=["none reported in the 2026-10-05 nebula logs (no manual "
                       "recentering and no adjustment between the ON and OFF "
                       "runs; the OFF run stopped the motor)"],
        observing=("wind/balcony context is 2026-10-06 provenance; not "
                   "re-confirmed for this session"),
        levelling=LEVELLING,
        polar_alignment=POLAR_ALIGNMENT_NOTE,
        exposure_note=EXPOSURE_NOTE_NEBULA,
    ),
    'adu_convention': (
        "true ADU = stored int16 * BSCALE + BZERO (BZERO 32768), "
        "do_not_scale_image_data=True with explicit decoding; saturation mask "
        "uses decoded 65520; measured per-frame background is recorded in the "
        "centroids table (this 500 ms / gain 275 session has a higher "
        "background than the 24 ms stars session; the ~3376 value quoted for "
        "2026-10-06 does not apply here)"),
    'limitations': _limitations(
        'nebula', "500 ms at gain 275",
        "The tracked source core is clipped in sampled frames (~1.0-1.2k "
        "saturated pixels at the source) and near the end of the OFF run the "
        "source approaches/exits the right frame edge; edge-truncation and "
        "lost-source flags are the quality record, and saturation_full_frame "
        "is a full-frame count in these single-pass short runs."),
}

FIELD_SESSION = {
    'stars': dict(audit=STARS_AUDIT, measure=STARS_MEASURE_SESSION),
    'nebula': dict(audit=NEBULA_AUDIT, measure=NEBULA_MEASURE_SESSION),
}


def _oct05_stats_provenance(stats, field, session_line):
    """Replace 2026-10-06 user-confirmation provenance in the stats result.

    vega_stats embeds the 2026-10-06 user confirmation in its uncertainty
    settings; for these single-ON 2026-10-05 sessions that wording must not
    appear to confirm anything, and no before/after comparison exists.
    """
    u = stats.get('uncertainty')
    if isinstance(u, dict):
        crb = u.get('cross_run_basis')
        if isinstance(crb, dict):
            crb['note'] = (
                "Units report native-run pixel velocities and bootstrap draws. "
                "Cross-run vector subtraction/f are computed by the pair stage "
                "under an ASSUMED-CONTINUITY identity basis (same equipment; "
                f"camera orientation and optics are NOT user-confirmed for the "
                f"2026-10-05 {field} session). Multi-star registration remains "
                "the preferred independent check; the residual registration "
                "uncertainty is not quantified here.")
            crb['user_confirmed_identity'] = (
                "NOT confirmed for this session: unchanged camera orientation "
                "and native-focus optics are an assumed-continuity premise "
                "(the 2026-10-06 confirmation does not extend to this session)")
        mc = u.get('mechanics_context')
        if isinstance(mc, dict) and isinstance(mc.get('provided_by_user'), str):
            mc['provided_by_user'] = (
                "(2026-10-06 user description, applied by equipment continuity "
                "to this session) " + mc['provided_by_user'])
        u['session_provenance'] = dict(
            session=session_line,
            confirmation_scope=CONFIRMATION_SCOPE,
            before_after=("single ON run: no multi-run initial/post comparison "
                          "is possible or reported for this session; the "
                          "before_after block below refers to the 2026-10-06 "
                          "paired design and its availability criteria are not "
                          "satisfied here"),
            levelling=LEVELLING,
            polar_alignment=POLAR_ALIGNMENT_NOTE,
            exposure_authority=EXPOSURE_AUTHORITY,
        )
    ba = stats.get('before_after')
    if isinstance(ba, dict):
        ba['oct05_note'] = ("single ON run: the initial/post multi-run "
                            "comparison cannot be formed; no before/after "
                            "conclusion is reported for this session")
    return stats


def _session_line(field, runs):
    parts = [f"{r['run']} ({r['total']} frames)" for r in runs]
    log = runs[0]['log_fields'] if runs else {}
    expo = str(log.get('Exposure', 'exposure not logged')).replace('Milliseconds', 'ms')
    gain = log.get('Gain', 'gain not logged')
    return (f"2026-10-05 {field}: " + " + ".join(parts)
            + f"; {expo}, gain {gain}, 3856x2180 GRBG 1x1, no flip")


def _exposure_audit(manifest, runs):
    """Per-run EXPTIME audit from every FITS header, log value and cadence."""
    audit = {'authority': 'FITS header EXPTIME (capture logs corroborate)',
             'superseded_user_recollection': EXPOSURE_AUTHORITY,
             'note': ("per-run measured EXPTIME counts from every FITS header; the log "
                      "Exposure value is shown for comparison; cadence is the median "
                      "DATE-OBS interval and is never the exposure or the recollection"),
             'runs': {}}
    for r in runs:
        counts = {}
        for row in manifest:
            if row['run'] == r['run']:
                key = f"{float(row['exposure']):.6f}"
                counts[key] = counts.get(key, 0) + 1
        log_exp = r['log_fields'].get('Exposure')
        log_s = None
        try:
            log_s = float(str(log_exp).split()[0]) / 1000.0
        except (TypeError, ValueError):
            log_s = None
        vals = sorted(float(k) for k in counts)
        audit['runs'][r['run']] = dict(
            header_exptime_counts=counts,
            header_exptimes_s=vals,
            log_exposure=log_exp,
            header_log_agree=(log_s is not None and len(vals) == 1
                              and abs(vals[0] - log_s) < 1e-9),
            median_frame_interval_s=r['median_interval'])
    return audit


def _timing_audit(manifest, root):
    """Coarse filename/header timing conflicts (>1 s), evaluated not excluded."""
    conflicts = {}
    for row in manifest:
        if abs(float(row['filename_minus_header_coarse_seconds'])) <= 1:
            continue
        entry = dict(
            path=row['path'], date_obs=row['date_obs'],
            filename_time=row['filename_time'],
            coarse_delta_seconds=float(row['filename_minus_header_coarse_seconds']),
            file_mtime_utc=None,
            action='none: header DATE-OBS retained, no timestamp reconstructed, no exclusion')
        try:
            mtime = (root / row['path']).stat().st_mtime
            entry['file_mtime_utc'] = datetime.fromtimestamp(
                mtime, timezone.utc).isoformat()
        except OSError:
            pass
        conflicts.setdefault(row['run'], []).append(entry)
    return {'note': ("only filename/header coarse disagreements above 1 s are listed; "
                     "sub-second filename rounding (<=1 s) is common and recorded "
                     "per row in manifest.csv. No frame is excluded for timing and no "
                     "timestamp is reconstructed from a filename or an assumed rate."),
            'coarse_conflicts': conflicts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--field', choices=('stars', 'nebula'), default='stars')
    parser.add_argument('--root', type=Path, default=None)
    parser.add_argument('--output', type=Path, default=None)
    parser.add_argument('--manifest-only', action='store_true')
    parser.add_argument('--motion-only', action='store_true')
    args = parser.parse_args()
    field = args.field
    cfg = FIELD_CONFIG[field]
    root = (args.root or cfg['root']).resolve()
    output = (args.output or cfg['output']).resolve()
    output.mkdir(parents=True, exist_ok=True); (output / 'plots').mkdir(exist_ok=True)
    import sys
    import json
    import numpy as np
    import scipy, astropy, matplotlib
    from vega_tracking import dump, export_csv, freeze
    versions = dict(python=sys.version, numpy=np.__version__, scipy=scipy.__version__,
                    astropy=astropy.__version__, matplotlib=matplotlib.__version__)
    dump(output / 'environment.json', versions)
    manifest, runs = freeze(root, output, expect=cfg['expect'], labels=SESSION_LABELS,
                            anomalies={}, gain_overrides={},
                            strict_filename_check=False,
                            audit=FIELD_SESSION[field]['audit'])
    audit_path = output / 'audit.json'
    audit_payload = json.loads(audit_path.read_text())
    audit_payload['exposure_audit'] = _exposure_audit(manifest, runs)
    audit_payload['timing_audit'] = _timing_audit(manifest, root)
    dump(audit_path, audit_payload)
    print(f'2026-10-05 {field} manifest: {len(manifest)} frames in {len(runs)} runs '
          f'({root} -> {output})', flush=True)
    if args.manifest_only:
        return
    from vega_measure import measure
    from vega_stats import analyse
    rows, diagnostics = measure(root, output, manifest, settings={
        'do_coadds': False, 'ts_enabled': False, 'do_annotations': True},
        session=FIELD_SESSION[field]['measure'])
    bypath = {r['path']: r for r in manifest}
    for row in rows:
        row.update({k: bypath[row['path']][k]
                    for k in ('usable_time', 'stage', 'state', 'exposure')})
    export_csv(output / 'centroids.csv', rows)
    dump(output / 'source_diagnostics.json', diagnostics)
    stats = analyse(rows, output)
    stats = _oct05_stats_provenance(stats, field, _session_line(field, runs))
    dump(output / 'motion.json', stats)
    print(f'2026-10-05 {field} motion: {len(stats.get("units", []))} units, '
          f'{len(rows)} centroid rows -> {output}', flush=True)
    if args.motion_only:
        return
    from vega_oct05_report import deliver
    deliver(output, runs, rows, diagnostics, stats, versions)


if __name__ == '__main__':
    main()
