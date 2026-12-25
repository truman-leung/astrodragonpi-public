#!/usr/bin/env python3
"""Session driver for the 2026-10-09 A-B-A heading experiment (short runs).

Reuses the frozen 2026-10-06 estimator stack (vega_tracking.freeze for the
manifest, vega_measure.measure for native-pixel centroids, vega_stats.analyse
for motion statistics) with 2026-10-09 session provenance supplied through the
``session`` hooks.  No 2026-10-08/06 user confirmation is auto-applied: where
prior-session descriptions are used they are labelled equipment continuity,
conditional and unverified.  Header/log settings come from the actual files.

Experiment runs (directory labels; user-reported platform-compass headings,
NOT calibrated true azimuth and not magnetic-declination corrected):
    A1 = '1 degree N' (physical mark):
        tracking-A-ON/00h11m08s     357 frames   ON
        tracking-A-OFF/00h11m52s     54 frames   OFF (short diagnostic, max gap 1.583 s retained)
        tracking-A-OFF/00h12m10s    357 frames   OFF (primary reference)
    B  = '2 degree N' trial:
        tracking-B-ON/00h14m29s     357 frames   ON
        tracking-B-OFF/00h15m13s    357 frames   OFF
    A2 = returned to the physical mark ('1 degree N'):
        tracking-A2-ON/00h17m21s    357 frames   ON
        tracking-A2-OFF/00h18m04s   357 frames   OFF
User-confirmed: no travel reset across the A-B-A sequence.
Explicitly IGNORED: tracking-on-long/00h03m48s (4554 frames) - manifested for
audit only, never measured or analysed.

All seven short runs: 50 ms, gain 100, 3856x2180 RAW GRBG 1x1, no flip; local
2026-10-09 early morning, DATE-OBS 2026-10-09 UTC (UTC = local + 4 h).

Pairs (ON vs same-state OFF, native pixels, conditional identity basis):
    A1: tracking-A-ON/00h11m08s      <-> tracking-A-OFF/00h12m10s   (primary)
    B : tracking-B-ON/00h14m29s      <-> tracking-B-OFF/00h15m13s
    A2: tracking-A2-ON/00h17m21s     <-> tracking-A2-OFF/00h18m04s
plus the A1 54-frame OFF as a separate short-span diagnostic pair.
A-B-A: B is contrasted with BOTH A states on ON drift (vx, vy, speed) and on
paired reduction, using index-aligned bootstrap draws; the A1-vs-A2 contrast is
the repeatability check (if the two A states differ beyond their uncertainty,
the response is not attributable to heading alone).

Outputs (under --output, default ../2026-10-09/analysis/results):
    manifest.csv, audit.json, environment.json        (freeze)
    centroids.csv, source_diagnostics.json, measure/  (measure; annotations)
    motion.json, bootstrap/, plots/                   (stats)
    pairs.json, results.json, report.md               (this driver, full mode)
    on_priority.json                                  (--stage on snapshot)

Usage:
    MPLBACKEND=Agg uv run --offline --no-project --python 3.14 \
        --with 'numpy==2.5.3' --with 'scipy==1.18.1' --with 'astropy==8.0.1' \
        --with 'matplotlib==3.11.2' \
        python analysis/vega_oct09.py [--root PATH] [--output PATH] \
        [--manifest-only] [--probe] [--stage on|all|b2|b3] [--reuse-manifest]
"""
from __future__ import annotations
import argparse
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path

_HERE = Path(__file__).resolve()
_SESSION_ROOT = _HERE.parents[2] / '2026-10-09'
_DEFAULT_OUTPUT = _SESSION_ROOT / 'analysis' / 'results'

OCT9_LABELS = {
    'tracking-A-ON': ('ON', 'initial'),
    'tracking-A-OFF': ('OFF', 'initial'),
    'tracking-B-ON': ('ON', 'initial'),
    'tracking-B-OFF': ('OFF', 'initial'),
    'tracking-A2-ON': ('ON', 'initial'),
    'tracking-A2-OFF': ('OFF', 'initial'),
    'tracking-B2-ON': ('ON', 'initial'),
    'tracking-B2-OFF': ('OFF', 'initial'),
    'tracking-B3-ON': ('ON', 'initial'),
    'tracking-C-ON': ('ON', 'initial'),
    'tracking-C-OFF': ('OFF', 'initial'),
    'tracking-D-ON': ('ON', 'initial'),
    'tracking-D-OFF': ('OFF', 'initial'),
    'tracking-D-ON-2': ('ON', 'initial'),
    'tracking-on-long': ('ON', 'initial'),
}
EXPECT = (7821, 11)         # includes the ignored long run and the B2/B3 extensions (audit)

STATES = {
    'A1': dict(
        label='A1 (user-reported compass 1 degree N, physical mark)',
        on='tracking-A-ON/00h11m08s', off='tracking-A-OFF/00h12m10s',
        off_diag='tracking-A-OFF/00h11m52s'),
    'B': dict(
        label='B (user-reported compass 2 degree N trial)',
        on='tracking-B-ON/00h14m29s', off='tracking-B-OFF/00h15m13s'),
    'A2': dict(
        label='A2 (returned to the physical mark; user-reported compass 1 degree N)',
        on='tracking-A2-ON/00h17m21s', off='tracking-A2-OFF/00h18m04s'),
    'B2': dict(
        label='B2 (second 2 degree N capture; user repeat of B, captured after the A-B-A)',
        on='tracking-B2-ON/00h24m53s', off='tracking-B2-OFF/00h25m37s'),
    'B3': dict(
        label=('B3 (requested untouched repeat at the same marked B heading; user clarified the '
               'same heading as B, not a new adjustment; the no-touch instruction applies to the '
               'capture; between-run pointing history is unverified; no matched OFF capture '
               'exists)'),
        on='tracking-B3-ON/00h30m01s', off=None),
    'C': dict(
        label=('C (user-reported compass 3 degree N; heading-only move, no speed change; user '
               'notes the compass/phone may have moved unintentionally - the C heading '
               'association is less reliable as possible phone-relative base movement, not a '
               'confirmed platform movement and not a proven C drift cause; the C measured '
               'vectors themselves remain valid)'),
        on='tracking-C-ON/00h36m32s', off='tracking-C-OFF/00h37m21s'),
    'D': dict(
        label=('D (user-reported compass-display 4 degree N; heading-only move, speed unchanged '
               'explicit; phone flushed to the platform side against a flat straight reference for '
               'better phone-base orientation; still an uncalibrated nearest-degree indication)'),
        on='tracking-D-ON/00h44m27s', off='tracking-D-OFF/00h45m15s'),
    'D2': dict(
        label=('D2 (ON-only repeat at the 4 degree N D heading, no matched OFF; same frozen-stack '
               'method)'),
        on='tracking-D-ON-2/00h47m43s', off=None),
}
# Stable measurement-pass filters: never change once cached, so the B2/B3/C/D extensions
# reuse the cached A1/B/A2 measurement and only measure the new runs.
F_ON = tuple(STATES[s]['on'] for s in ('A1', 'B', 'A2'))
F_OFF = tuple(STATES[s]['off'] for s in ('A1', 'B', 'A2')) + ('tracking-A-OFF/00h11m52s',)
F_B2 = (STATES['B2']['on'], STATES['B2']['off'])
F_B3 = (STATES['B3']['on'],)
F_C = (STATES['C']['on'], STATES['C']['off'])
F_D = (STATES['D']['on'], STATES['D']['off'])
F_D2 = (STATES['D2']['on'],)
STAGE_PASSES = {'on': (F_ON,), 'all': (F_ON, F_OFF), 'b2': (F_ON, F_OFF, F_B2),
                'b3': (F_ON, F_OFF, F_B2, F_B3), 'c': (F_ON, F_OFF, F_B2, F_B3, F_C),
                'd': (F_ON, F_OFF, F_B2, F_B3, F_C, F_D),
                'd2': (F_ON, F_OFF, F_B2, F_B3, F_C, F_D, F_D2)}
ON_RUNS = tuple(STATES[s]['on'] for s in STATES)
OFF_RUNS = tuple(STATES[s]['off'] for s in STATES if STATES[s].get('off')) \
    + ('tracking-A-OFF/00h11m52s',)
SHORT_RUNS = ON_RUNS + OFF_RUNS
IGNORED_RUNS = ('tracking-on-long/00h03m48s',)

SESSION_LINE = (
    "2026-10-09 A-B-A heading experiment: A1 tracking-A-ON/00h11m08s (357) + "
    "tracking-A-OFF/00h11m52s (54, short diagnostic) + tracking-A-OFF/00h12m10s (357, primary); "
    "B tracking-B-ON/00h14m29s (357) + tracking-B-OFF/00h15m13s (357); A2 "
    "tracking-A2-ON/00h17m21s (357) + tracking-A2-OFF/00h18m04s (357); B2 "
    "tracking-B2-ON/00h24m53s (357) + tracking-B2-OFF/00h25m37s (357, user repeat of B, measured "
    "in the dedicated B2 extension pass); all 50 ms, gain 100, "
    "3856x2180 RAW GRBG 1x1, no flip; local 2026-10-09 early morning, DATE-OBS 2026-10-09 UTC; "
    "tracking-on-long/00h03m48s explicitly ignored")

CONFIRMATION_SCOPE = (
    "user statements for this session are limited to: A1 heading = platform-compass 1 degree N "
    "(physical mark), B = 2 degree N trial, A2 = returned to the physical mark at 1 degree N, "
    "and no travel reset across the sequence; these are user-reported records (the compass "
    "scale is not calibrated true azimuth and is not magnetic-declination corrected). Target "
    "identity, camera-orientation continuity, native focus and polar alignment are NOT "
    "user-confirmed for this session")

HEADINGS = (
    "user-reported compass-display headings (rounded, uncalibrated nearest-degree indications, "
    "NOT calibrated true azimuth and not magnetic-declination corrected): A1 and A2 = '1 degree N' "
    "(physical mark; A2 is a return to the same mark), B = '2 degree N' trial, B2/B3 = repeats of "
    "the 2 degree N state, C = '3 degree N' (heading-only move, no speed change; possible "
    "unintended phone/compass shift - the 3 degree reference is uncertain), D = '4 degree N' "
    "(heading-only move, speed unchanged; phone flushed to the platform side against a flat "
    "straight reference, so better phone-base orientation but still uncalibrated)")

HEADING_ROUNDING = (
    "the heading adjustments were made only to the nearest whole degree because of the iOS "
    "Compass display limitation: '1 degree N' and '2 degree N' are rounded indications, not "
    "precise physical turns; rounding alone implies about ±0.5 degree ideal quantization, while "
    "actual compass accuracy, hysteresis and magnetic bias are unknown and may be larger. The "
    "A/B physical marks are the reliable anchors; no validated drift-per-degree fit and no "
    "decimal-heading recommendations are made")

CONTROLLER_PROVENANCE = (
    "user-pasted OnStepX configuration: AXIS1_STEPS_PER_DEGREE = 191100.0, marked 'PLACEHOLDER - "
    "star calibration replaces this'; AXIS1 microsteps 8 (goto 2), AXIS1_REVERSE ON, TMC2209 "
    "driver (IRUN 800 mA); AXIS2_STEPS_PER_DEGREE = 41600.0, microsteps 8; MOUNT_TYPE FORK; "
    "TRACK_AUTOSTART ON; TRACK_COMPENSATION_DEFAULT OFF. The config carries the runtime-axis-"
    "settings warning ('if runtime axis settings are enabled changes in the section below will be "
    "ignored (disable in SWS or by wiping NV/EEPROM)'), so the ACTIVE steps-per-degree value is "
    "NOT verified at runtime. At fixed microsteps and commanded angular tracking rate, motor "
    "pulse rate scales with the active steps-per-degree setting; the inferred physical-speed "
    "multiplier remains conditional on repeatable mechanical response. Every analysed capture "
    "through D2 used the original speed. The latest proposed trial was 8% slower (multiplier "
    "0.92; 175812 steps/degree only if the original active value was 191100), superseding the "
    "interim 10%/171990 proposal. After D2 the user reported uploading the new setting, correcting "
    "171990 to 175812, disconnecting/reconnecting the camera, resetting platform travel and "
    "reacquiring Vega. Those changes start a NEW epoch, not a clean speed-only comparison; "
    "no new-epoch capture is included here and the active runtime value remains unverified. "
    "Fresh ON/OFF measurements are required within that epoch. Steps-per-degree also changes "
    "GoTo distance scaling; runtime overrides and tracking autostart after reboot matter.")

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
    "in all seven short runs; cadence is measured from DATE-OBS timestamps, never the exposure")

TIMING_POLICY = (
    "no exclusions are pre-applied except the explicitly ignored long run (never measured); "
    "every header DATE-OBS value of the measured runs is used as-is; the 54-frame A-OFF "
    "diagnostic retains its real internal timing gap; coarse filename/header disagreements are "
    "recorded (strict check disabled) rather than excluded, and no timestamp is reconstructed")

OBSERVING_NOTE = (
    "prior-session eighth-floor-balcony / windy context is applied by equipment continuity "
    "only; it is not re-confirmed for this session")

NO_RESET_NOTE = (
    "explicit no-travel-reset confirmation covers the A1 -> B -> A2 sequence only; the B2, B3, C, "
    "D and D2 captures follow by assumed continuity (no explicit no-reset statement), and their "
    "between-run pointing history is unverified (the B3 field position is ~500 px from the B2 "
    "pair's position and no images exist between the runs). Each per-run rate is unaffected "
    "because every run is fitted on its own field; vector differences between repeats are "
    "measured quantities only and no mechanical cause (slip, heading or wind) is deduced from "
    "them. The physical track reset performed by the user after D2 is an explicit new travel "
    "epoch (with camera reconnection/repointing and a controller-rate change still to be "
    "verified): captures from the new epoch must be analysed as a separate epoch with fresh "
    "ON/OFF references and are not a clean speed-only before/after of the old travel end")


def _audit():
    return {
        'session_provenance': {
            'session': SESSION_LINE,
            'confirmation_scope': CONFIRMATION_SCOPE,
            'headings': HEADINGS,
            'heading_rounding': HEADING_ROUNDING,
            'controller_provenance': CONTROLLER_PROVENANCE,
            'no_travel_reset': NO_RESET_NOTE,
            'target_note': TARGET_NOTE,
            'polar_alignment': POLAR_ALIGNMENT_NOTE,
            'levelling': LEVELLING_NOTE,
            'exposure_authority': EXPOSURE_AUTHORITY,
            'observing': OBSERVING_NOTE,
            'excluded_runs': [dict(run=IGNORED_RUNS[0],
                                   reason='explicitly ignored by the analysis brief (long capture); '
                                          'manifested for audit only, never measured or analysed')],
            'sources': ("read-only: all 7464 FITS headers audited (2196 A-B-A + 714 B2 short-run "
                        "frames; 4554 long-run frames manifested, never measured)"),
        },
        'nominal_scale_basis': (
            "206264.80624709636 * 0.0029 / 1200 = 0.4984732818 arcsec per native pixel; nominal "
            "optics applied by equipment continuity (SV705C, 2.9 um; nominally 1200 mm), NOT "
            "newly confirmed for this session and NOT a plate solution"),
        'timing_policy': TIMING_POLICY,
    }


OCT9_AUDIT = _audit()

# ---------------------------------------------------------------------------
# session provenance passed to vega_measure.measure
# ---------------------------------------------------------------------------
MEASURE_SESSION = {
    'identity_provenance': (
        "assumed continuity (NOT user-confirmed for this session): the ON and OFF runs of each "
        "state pair are assumed to share camera orientation and optics (same equipment, minutes "
        "apart, same gain/offset within a pair); any real orientation, parity or scale change "
        "would invalidate conditional common-pixel-coordinate subtraction"),
    'identity_note': (
        "identity linear part only (translation is not applied to vectors); authorizes "
        "conditional common-pixel-coordinate vector subtraction and physical-speed f under the "
        "stated assumed-continuity premise, but is NOT a measured registration"),
    'field_rationale': (
        "Field overlap is ASSUMED by continuity within each state pair, not user-confirmed and "
        "not measured (coadds/candidate search disabled); the A-B-A states were captured on one "
        "night with no travel reset, but no cross-state vector subtraction is performed here. "
        "Parity and relative orientation remain unverified and residual registration uncertainty "
        "is unquantified."),
    'scale_rationale': (
        "All seven measured runs share one camera/binning/frame geometry (3856x2180, GRBG, 1x1, "
        "50 ms). 0.498473 arcsec/px is nominal optics (2.9 um, nominally 1200 mm) applied by "
        "equipment continuity, not confirmed for this session and not an independent "
        "calibration. Identical pixel scale within a pair supports scalar magnitude ratios. "
        "(coadds disabled: no candidate-based scale check ran)"),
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
            "each state pair uses its own same-state OFF reference; the 54-frame A-OFF is a "
            "separate short-span diagnostic; no OFF reference is reused across the primary pairs"),
        long_segment_note=(
            "no long run is measured in this session (the long capture is explicitly ignored); "
            "long-run segmentation machinery is inactive"),
        repeatability_note=(
            "A1 and A2 are nominally the same heading state (physical mark 1 degree N) on either "
            "side of the B trial; their contrast is the repeatability check and is computed in "
            "the A-B-A block, not assumed"),
        identity_basis_note=(
            "assumed (NOT user-confirmed for this session) unchanged within-pair camera "
            "orientation and optics authorize conditional common-pixel-coordinate vector "
            "subtraction; independent registration remains unverified and its residual "
            "uncertainty is unquantified"),
        nonstationarity_note=(
            "the A-B-A states occupy different sector travel positions (no travel reset, "
            "user-confirmed); differences between states are measured image-plane responses to "
            "the recorded heading change plus unseparated wind/slip/geometry effects"),
    ),
    'context': dict(
        target=TARGET_NOTE,
        camera=(
            "SVBONY SV705C / IMX585, 2.9 um, 3856x2180 RAW GRBG, 1x1 binning, no flip, 50 ms per "
            "frame, gain 100 (headers and logs agree), all seven measured runs; native focus and "
            "camera orientation are NOT newly confirmed for this session"),
        platform=(
            "same homemade motorised VNS equatorial platform by equipment continuity (prior-"
            "session description only; not re-confirmed): OFF capture = motor stopped, ON capture "
            "= motor running; no motor-speed setting is user-confirmed for this session"),
        travel=dict(no_resets=True, off_means_stopped_motor=True, note=NO_RESET_NOTE),
        slipping="not assessed for this session (no slipping observation recorded)",
        motor_setting=("not user-confirmed for this session; no numeric firmware value is "
                       "assumed or recommended"),
        interventions=["A1->B: platform turned left/right to the user-reported compass 2 degree N "
                       "position; B->A2: returned to the physical mark at 1 degree N; no travel "
                       "reset across the sequence (all user-confirmed; user-reported headings, "
                       "not calibrated true azimuth)"],
        observing=OBSERVING_NOTE,
        levelling=LEVELLING_NOTE,
        polar_alignment=POLAR_ALIGNMENT_NOTE,
        exposure_note=("50 ms per frame in all seven measured runs (header EXPTIME; logs agree); "
                       "cadence is the median DATE-OBS frame interval (~84 ms) and is never the "
                       "exposure"),
    ),
    'adu_convention': (
        "true ADU = stored int16 * BSCALE + BZERO (BZERO 32768), do_not_scale_image_data=True "
        "with explicit decoding; saturation mask uses decoded 65520; measured per-frame "
        "background is recorded in the centroids table"),
    'limitations': [
        "Exposure 50 ms at gain 100 in all seven measured runs; per-frame saturation counts and "
        "measured background are recorded; clipped frames use the Moffat wing fit.",
        "Moffat is fitted on 2x2 cell sums (cell units); agreement with cell-based flux centroids "
        "is a method systematic, not formal uncertainty.",
        "Within-pair ON/OFF comparison assumes the camera stayed fixed relative to the OTA and "
        "the optics were unchanged between the two runs (assumed continuity, NOT user-confirmed "
        "for this session); field rotation between runs is not modelled without matched stars.",
        "Residual image scatter is not attributed to wind; within-exposure motion cannot be "
        "bounded at ~12 Hz sampling.",
        "No candidate persistence check ran (coadds/candidate search disabled): a single measured "
        "source is tracked and registration/orientation are not independently verified.",
        "The A1 54-frame OFF diagnostic spans only ~6 s with a real 1.583 s internal gap; its "
        "intervals are consequently weak and it is never the primary reference.",
        "The A-B-A heading response is measured at the two user-reported compass headings only "
        "(1 and 2 degree N); no extrapolation to other angles and no conversion to true azimuth "
        "or polar-axis error.",
        "The long capture tracking-on-long/00h03m48s is explicitly ignored: manifested for audit "
        "but never measured or analysed.",
    ],
}


def _oct09_stats_provenance(stats):
    """Replace 2026-10-06/08 user-confirmation provenance in the stats result."""
    u = stats.get('uncertainty')
    if isinstance(u, dict):
        crb = u.get('cross_run_basis')
        if isinstance(crb, dict):
            crb['note'] = (
                "Units report native-run pixel velocities and bootstrap draws. Within-state "
                "ON/OFF vector subtraction, f and the A-B-A contrasts are computed by the "
                "2026-10-09 session driver under an ASSUMED-CONTINUITY identity basis (same "
                "equipment, minutes apart, same gain/offset within a pair; camera orientation and "
                "optics are NOT user-confirmed for this session). Multi-star registration remains "
                "the preferred independent check; the residual registration uncertainty is not "
                "quantified here.")
            crb['user_confirmed_identity'] = (
                "NOT confirmed for this session: unchanged camera orientation and native-focus "
                "optics are an assumed-continuity premise (no earlier confirmation extends to "
                "this session)")
        mc = u.get('mechanics_context')
        if isinstance(mc, dict) and isinstance(mc.get('provided_by_user'), str):
            mc['provided_by_user'] = (
                "(2026-10-06 user description, applied by equipment continuity to this session; "
                "not re-confirmed) " + mc['provided_by_user'])
        u['session_provenance'] = dict(
            session=SESSION_LINE,
            confirmation_scope=CONFIRMATION_SCOPE,
            headings=HEADINGS,
            no_travel_reset=NO_RESET_NOTE,
            before_after=(
                "this session is a single-night A-B-A heading experiment (A1, B, A2 states; no "
                "initial/post design); the before_after block below refers to the 2026-10-06 "
                "paired design and its availability criteria are not satisfied here"),
            levelling=LEVELLING_NOTE,
            polar_alignment=POLAR_ALIGNMENT_NOTE,
            exposure_authority=EXPOSURE_AUTHORITY,
        )
    ba = stats.get('before_after')
    if isinstance(ba, dict):
        ba['oct09_note'] = (
            "no initial/post multi-run comparison exists for this session; the A-B-A heading "
            "contrasts are computed by the session driver (see aba in results.json)")
        crit = ba.get('criteria')
        if isinstance(crit, dict) and crit.get('available') is False:
            crit['reason'] = (
                "not applicable to the 2026-10-09 session (A-B-A heading experiment, no "
                "initial/post design); see oct09_note")
    return stats


# ---------------------------------------------------------------------------
# frozen-manifest reuse (explicit scope; new captures under the root are not ingested)
# ---------------------------------------------------------------------------
def _load_frozen_manifest(output):
    """Re-read the previously frozen manifest.csv + audit.json runs (typed)."""
    import csv
    rows = []
    with (Path(output) / 'manifest.csv').open() as f:
        for row in csv.DictReader(f):
            r = dict(row)
            if r.get('frame') not in (None, ''):
                try:
                    r['frame'] = int(float(r['frame']))
                except ValueError:
                    pass
            for k in ('time', 'start_time', 'exposure', 'width', 'height', 'bitpix', 'bzero',
                      'bscale', 'gain', 'gain_used', 'bin_x', 'bin_y', 'offset',
                      'utc_minus_local_hours', 'filename_minus_header_coarse_seconds',
                      'size_bytes'):
                if r.get(k) not in (None, ''):
                    try:
                        r[k] = float(r[k])
                    except (TypeError, ValueError):
                        pass
            for k in ('usable_time', 'filename_second_agrees', 'filename_coarse_compatible'):
                if isinstance(r.get(k), str):
                    r[k] = r[k].strip().lower() in ('true', '1', 'yes')
            rows.append(r)
    runs = json.loads((Path(output) / 'audit.json').read_text())['runs']
    return rows, runs


# ---------------------------------------------------------------------------
# explicit capture selection for extension runs (no re-freeze of the whole root)
# ---------------------------------------------------------------------------
def _extend_with_scoped_runs(root, output, scoped_runs):
    """Freeze ONLY the selected run directories through a symlinked scope.

    Sources stay read-only; the symlink scope lives outside the analysed tree
    (the engine's freeze skips log paths containing 'analysis').  Returned rows
    keep their session-root-relative paths and combine with the frozen manifest
    directly.  Scoped freeze artifacts are written under <output>/frozen_scopes/.
    """
    from tempfile import gettempdir
    import shutil
    from vega_tracking import freeze
    extra_rows, extra_runs = [], []
    for run in scoped_runs:
        run_dir = (Path(root) / run).resolve()
        if not run_dir.is_dir():
            raise FileNotFoundError(f'scoped run missing: {run_dir}')
        label = run.split('/')[0]
        scope = Path(gettempdir()) / f'vega_oct09_scope_{_san(run)}'
        if scope.exists():
            shutil.rmtree(scope, ignore_errors=True)
        scope.mkdir(parents=True, exist_ok=True)
        link = scope / run                      # scope/<label>/<capture> -> capture dir
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(run_dir, target_is_directory=True)
        n_frames = len(list(link.glob('*.fits')))
        scope_out = Path(output) / 'frozen_scopes' / _san(run)
        scope_out.mkdir(parents=True, exist_ok=True)
        rows, runs = freeze(scope, scope_out, expect=(n_frames, 1),
                            labels={label: OCT9_LABELS[label]},
                            anomalies={}, gain_overrides={},
                            strict_filename_check=False,
                            audit={'scope_note': (
                                f'explicit capture selection for extension run {run}; '
                                f'sources read-only via symlinked scope {scope}')})
        extra_rows.extend(rows)
        extra_runs.extend(runs)
        print(f'scoped freeze {run}: {len(rows)} frames -> {scope_out}', flush=True)
    return extra_rows, extra_runs


# ---------------------------------------------------------------------------
# audits (mirroring the earlier session driver pattern)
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
# pair performance, A-B-A contrasts and quality summaries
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


def _draw_vectors(draws, tag):
    import numpy as np
    try:
        return np.stack([draws['vx' + tag], draws['vy' + tag]], 1)
    except KeyError:
        return None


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
            "each state pair uses its own same-state OFF reference; no OFF reference is reused "
            "across the primary pairs",
            "image-plane only: no RA/Dec, true-azimuth or polar-axis direction is inferred",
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
            Td, Od = _draw_vectors(d_on, tag), _draw_vectors(d_off, tag)
            if Td is None or Od is None:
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
                      "deterministic RNG stream and replicate index alignment is shared across "
                      "the A-B-A states, so element-wise contrasts are directly comparable"),
                n_on=int(min(d_on['vx'].size, d_on['vy'].size)),
                n_off=int(min(d_off['vx'].size, d_off['vy'].size)))
    else:
        block['ci'] = None
        block['ci_env'] = None
        block['ci_status'] = 'bootstrap draws unavailable'
    return block


def _state_reduction_draws(d_on, d_off, tag):
    import numpy as np
    Td, Od = _draw_vectors(d_on, tag), _draw_vectors(d_off, tag)
    if Td is None or Od is None:
        return None
    n = min(Td.shape[0], Od.shape[0])
    Td, Od = Td[:n], Od[:n]
    nT = np.hypot(Td[:, 0], Td[:, 1])
    nO = np.hypot(Od[:, 0], Od[:, 1])
    return np.where(nO > 0, 100.0 * (1.0 - nT / nO), np.nan)


def _contrast(a_draws, b_draws, a_point, b_point, metric):
    """Point difference a-b plus base CI and envelope across block scales."""
    import numpy as np
    cies = {}
    for tag, name in (('', 'base'), ('_half', 'half'), ('_double', 'double')):
        da, db = a_draws.get(tag), b_draws.get(tag)
        if da is None or db is None:
            continue
        n = min(np.asarray(da).size, np.asarray(db).size)
        diff = np.asarray(da, float)[:n] - np.asarray(db, float)[:n]
        ci = _finite_ci(diff)
        if ci:
            cies[name] = ci
    if not cies:
        return dict(metric=metric, point=float(a_point - b_point), ci=None, ci_env=None)
    env = [min(c[0] for c in cies.values()), max(c[1] for c in cies.values())]
    return dict(metric=metric, point=float(a_point - b_point),
                ci=cies.get('base'), ci_env=env,
                ci_block_scales=cies)


def _aba_block(units, output, include_reduction=True):
    import numpy as np
    out = {
        'design': ('A-B-A heading experiment: A1 = user-reported compass 1 degree N (physical '
                   'mark), B = 2 degree N trial, A2 = return to the physical mark at 1 degree N; '
                   'B2 = second 2 degree N capture (user repeat of B); B3 = requested untouched '
                   'ON-only repeat at the same marked B; C = 3 degree N heading-only move; D = 4 '
                   'degree N heading-only move with the phone flushed to the platform side. '
                   + NO_RESET_NOTE + '. Contrasts use index-aligned bootstrap draws shared across '
                   'states.'),
        'headings_user_reported': HEADINGS,
        'primary_metric': 'ON-run speed (px/s) and paired reduction (%)',
        'states': {}, 'contrasts': {}, 'repeatability': {}, 'response': {}, 'limits': [
            'image-plane response only: no true-azimuth calibration, no magnetic-declination '
            'correction, and no extrapolation beyond the recorded physical settings',
            HEADING_ROUNDING,
            'one night; travel positions carry no explicit reset after A2 (assumed continuity): '
            'wind, slip and geometry are not separated from the heading response; repeat vector '
            'differences are measured only and no mechanical cause is deduced from them',
            'contrasts are differences of recorded runs, not a functional fit of response vs '
            'angle',
        ],
    }
    draws = {}
    for name, cfg in STATES.items():
        u_on, u_off = units.get(cfg['on']), units.get(cfg['off'])
        if u_on and 'vx' in u_on:
            draws[name] = dict(on=_load_draws(output, cfg['on']),
                               off=(_load_draws(output, cfg['off']) if cfg.get('off') else None))
            entry = dict(label=cfg['label'], on=cfg['on'], off=cfg['off'],
                         on_vx=u_on.get('vx'), on_vy=u_on.get('vy'),
                         on_speed=u_on.get('speed'), on_ci_env_speed=u_on.get('ci_env_speed'),
                         on_radial_rms=u_on.get('radial_rms'),
                         on_ci_env_radial_rms=u_on.get('ci_env_radial_rms'))
            if u_off and 'vx' in u_off:
                entry.update(off_vx=u_off.get('vx'), off_vy=u_off.get('vy'),
                             off_speed=u_off.get('speed'),
                             off_ci_env_speed=u_off.get('ci_env_speed'))
            out['states'][name] = entry
    for x, y in (('B', 'A1'), ('B', 'A2'), ('A1', 'A2'),
                 ('B2', 'A1'), ('B2', 'A2'), ('B2', 'B'),
                 ('B3', 'A1'), ('B3', 'A2'), ('B3', 'B'), ('B3', 'B2'),
                 ('C', 'A1'), ('C', 'A2'), ('C', 'B'), ('C', 'B2'), ('C', 'B3'),
                 ('D', 'A1'), ('D', 'A2'), ('D', 'B'), ('D', 'B2'), ('D', 'B3'),
                 ('D', 'C'),
                 ('D2', 'A1'), ('D2', 'A2'), ('D2', 'B'), ('D2', 'B2'), ('D2', 'B3'),
                 ('D2', 'C'), ('D2', 'D')):
        dx, dy = draws.get(x), draws.get(y)
        ux, uy = units.get(STATES[x]['on']), units.get(STATES[y]['on'])
        if not (dx and dy and ux and uy and 'vx' in ux and 'vx' in uy):
            out['contrasts'][f'{x}_minus_{y}'] = dict(status='incomplete')
            continue
        con = dict(
            from_state=x, to_state=y,
            on_vx=_contrast(
                {t: None if dx['on'] is None else np.asarray(dx['on'].get('vx' + t, []), float)
                 for t in ('', '_half', '_double')},
                {t: None if dy['on'] is None else np.asarray(dy['on'].get('vx' + t, []), float)
                 for t in ('', '_half', '_double')},
                ux['vx'], uy['vx'], 'on_vx'),
            on_vy=_contrast(
                {t: None if dx['on'] is None else np.asarray(dx['on'].get('vy' + t, []), float)
                 for t in ('', '_half', '_double')},
                {t: None if dy['on'] is None else np.asarray(dy['on'].get('vy' + t, []), float)
                 for t in ('', '_half', '_double')},
                ux['vy'], uy['vy'], 'on_vy'),
            on_speed=None, reduction=None)
        if dx['on'] is not None and dy['on'] is not None:
            con['on_speed'] = _contrast(
                {t: np.hypot(np.asarray(dx['on']['vx' + t], float),
                             np.asarray(dx['on']['vy' + t], float))
                 for t in ('', '_half', '_double') if ('vx' + t) in dx['on']},
                {t: np.hypot(np.asarray(dy['on']['vx' + t], float),
                             np.asarray(dy['on']['vy' + t], float))
                 for t in ('', '_half', '_double') if ('vx' + t) in dy['on']},
                ux['speed'], uy['speed'], 'on_speed')
        if include_reduction and dx['on'] is not None and dx['off'] is not None \
                and dy['on'] is not None and dy['off'] is not None:
            rx = {t: _state_reduction_draws(dx['on'], dx['off'], t)
                  for t in ('', '_half', '_double')}
            ry = {t: _state_reduction_draws(dy['on'], dy['off'], t)
                  for t in ('', '_half', '_double')}
            rx = {t: v for t, v in rx.items() if v is not None}
            ry = {t: v for t, v in ry.items() if v is not None}
            if rx and ry:
                # point reduction values from the pair blocks
                def _red(state):
                    uo, oo = units.get(STATES[state]['on']), units.get(STATES[state]['off'])
                    if uo and oo and 'vx' in uo and 'vx' in oo:
                        no = math.hypot(oo['vx'], oo['vy'])
                        nt = math.hypot(uo['vx'], uo['vy'])
                        return 100.0 * (1.0 - nt / no) if no > 0 else None
                    return None
                prx, pry = _red(x), _red(y)
                if prx is not None and pry is not None:
                    con['reduction'] = _contrast(rx, ry, prx, pry, 'reduction')
        out['contrasts'][f'{x}_minus_{y}'] = con
    # repeatability of the two A states and the B-vs-both-A response
    def _get(con, metric):
        m = con.get(metric) if isinstance(con, dict) else None
        if isinstance(m, dict) and m.get('ci'):
            return m
        return None
    a_rep = out['contrasts'].get('A1_minus_A2') or {}
    rep_speed = _get(a_rep, 'on_speed')
    rep_red = _get(a_rep, 'reduction')
    consistent = None
    if rep_speed is not None and rep_speed['ci']:
        consistent = bool(rep_speed['ci'][0] <= 0.0 <= rep_speed['ci'][1])
    out['repeatability'] = dict(
        a1_minus_a2_on_speed=rep_speed,
        a1_minus_a2_reduction=rep_red,
        a_states_consistent_within_uncertainty=consistent,
        note=("A1 and A2 are nominally the same heading state; if their contrast excludes zero "
              "beyond uncertainty the state is not repeatable and the B-vs-A response cannot be "
              "attributed to heading alone"),
    )
    resp = {}
    for label in ('B_minus_A1', 'B_minus_A2', 'B2_minus_A1', 'B2_minus_A2', 'B2_minus_B',
                  'B3_minus_A1', 'B3_minus_A2', 'B3_minus_B', 'B3_minus_B2',
                  'C_minus_A1', 'C_minus_A2', 'C_minus_B', 'C_minus_B2', 'C_minus_B3',
                  'D_minus_A1', 'D_minus_A2', 'D_minus_B', 'D_minus_B2', 'D_minus_B3',
                  'D_minus_C',
                  'D2_minus_A1', 'D2_minus_A2', 'D2_minus_B', 'D2_minus_B2', 'D2_minus_B3',
                  'D2_minus_C', 'D2_minus_D'):
        con = out['contrasts'].get(label) or {}
        for metric in ('on_speed', 'reduction'):
            m = _get(con, metric)
            if m:
                resp[f'{label}:{metric}'] = dict(
                    point=m['point'], ci=m.get('ci'), ci_env=m.get('ci_env'),
                    sign_positive=bool(m['point'] > 0),
                    excludes_zero=bool(m['ci'] and (m['ci'][0] > 0 or m['ci'][1] < 0)))
    per_repeat = {}
    for rep in ('B', 'B2', 'B3', 'C', 'D', 'D2'):
        m1, m2 = resp.get(f'{rep}_minus_A1:on_speed'), resp.get(f'{rep}_minus_A2:on_speed')
        if m1 and m2:
            same = bool(m1['sign_positive'] == m2['sign_positive']
                        and m1['excludes_zero'] and m2['excludes_zero'])
            per_repeat[rep] = dict(
                same_direction_beyond_uncertainty=same,
                statement=(f"{rep} differs from BOTH A states in the same direction beyond "
                           f"uncertainty (ON speed)" if same else
                           f"no same-direction {rep}-vs-both-A ON-speed response beyond "
                           f"uncertainty is demonstrated"))
        else:
            per_repeat[rep] = dict(same_direction_beyond_uncertainty=None,
                                   statement=f"{rep} contrasts unavailable (state not measured)")
    repeats = []
    for x, y in (('B', 'B2'), ('B', 'B3'), ('B2', 'B3'), ('D', 'D2')):
        sx, sy = out['states'].get(x), out['states'].get(y)
        if not (sx and sy and sx.get('on_vx') is not None and sy.get('on_vx') is not None):
            continue
        import numpy as _np
        va = _np.array([sx['on_vx'], sx['on_vy']], float)
        vb = _np.array([sy['on_vx'], sy['on_vy']], float)
        na, nb = float(_np.hypot(*va)), float(_np.hypot(*vb))
        ang = (float(_np.degrees(_np.arccos(_np.clip(float(_np.dot(va, vb)) / (na * nb),
                                                     -1.0, 1.0))))
               if na > 0 and nb > 0 else None)
        con = out['contrasts'].get(f'{y}_minus_{x}') or {}
        m = _get(con, 'on_speed')
        entry = dict(first=x, second=y, angle_between_on_vectors_deg=ang,
                     speed_first=sx.get('on_speed'), speed_second=sy.get('on_speed'))
        if m:
            entry.update(speed_delta_point=m['point'], speed_delta_ci=m.get('ci'),
                         speed_delta_ci_env=m.get('ci_env'))
        repeats.append(entry)
    out['same_heading_repeats'] = dict(
        note=('nominally same-heading captures (B, B2 and the ON-only B3 are the rounded 2 degree '
              'N state; D2 repeats the rounded 4 degree N D heading): their pairwise ON-vector '
              'angles and speed deltas test heading repeatability without any drift-per-degree fit'),
        pairs=repeats)
    out['response'] = dict(contrasts=resp, per_repeat=per_repeat,
                           b2_minus_b_on_speed=resp.get('B2_minus_B:on_speed'),
                           statement=per_repeat.get('B', {}).get('statement', 'n/a'))
    return out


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


def _alternative_indicator(rows, run):
    """Indicative alternative-method slopes from engine-recorded columns.

    NOT the frozen primary estimator: when the clipped-core Moffat wing fit is
    not identifiable, vega_measure still records per-frame aperture and green
    sublattice centroids for every frame.  These are reported only as an
    explicit secondary diagnostic, are not used for pair f/reduction, and their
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


def _ensure_annotations(root, output, rows, run_ids, diagnostics):
    """Fallback first/mid/last annotated PNGs when the engine wrote none for a run."""
    import matplotlib
    matplotlib.use('Agg', force=True)
    import matplotlib.pyplot as plt
    import numpy as np
    from vega_measure import MeasureSettings, load_frame, plot_frame, sat_info
    existing = set((diagnostics.get('annotations') or {}).get('images') or [])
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


def _pair_row(b):
    if b.get('status') != 'ok':
        return (f"| {b['group']} | {b['on']} | {b['off']} | - | - | - | - | - | - | - | "
                f"{b.get('status')} |")
    ci = b.get('ci_env') or {}
    return (f"| {b['group']} | {b['on']} | {b['off']} | {_num(b.get('midtime_gap_s'), 1)} | "
            f"({_num(b['P'][0])}, {_num(b['P'][1])}) {_num(b['P_norm_px_per_s'])} "
            f"{_ci(ci.get('nP'))} | {_num(b.get('reduction_pct'), 1)} "
            f"{_ci(ci.get('reduction'), 1)} | "
            f"{_num(b.get('T_parallel_px_per_s'))} | {_num(b.get('T_perpendicular_px_per_s'))} | "
            f"{_num(b.get('f'))} {_ci(ci.get('f'))} | {_num(b.get('R_norm_px_per_s'))} "
            f"{_ci(ci.get('nR'))} | {_num(b.get('remaining_fraction_of_off_drift'), 3)} |")


def _write_report(output, runs, units, pairs, diag_pairs, aba, quality, versions,
                  plot_paths, included, indicative):
    lines = []
    A = lines.append
    states_present = list((aba.get('states') or {}).keys())
    A(f"# 2026-10-09 heading experiment ({', '.join(states_present)}) - measured results")
    A("")
    A(f"Included runs: {', '.join(included)}")
    A(f"Ignored (never measured): {', '.join(IGNORED_RUNS)}")
    A("")
    A(f"Session: {SESSION_LINE}.")
    A(f"Headings: {HEADINGS}.")
    A(f"Heading rounding: {HEADING_ROUNDING}.")
    A(f"Controller: {CONTROLLER_PROVENANCE}.")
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
    A("## OFF-labelled reference runs (motor stopped; the 54-frame A-OFF diagnostic is "
      "disputed-state and excluded from references)")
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
    A("## ON vs same-state OFF (conditional identity basis)")
    A("")
    A("P = T - O (T = ON velocity, O = same-state OFF velocity); reduction = 100*(1-|T|/|O|); "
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
    if diag_pairs:
        A("")
        A("Diagnostic pair (not used as a primary reference):")
        A("")
        for b in diag_pairs:
            if b.get('state_inconsistency_flag'):
                A(f"- {b['group']}: OFF-labelled run {b['off']} measured speed "
                  f"{_num(b.get('measured_speed_px_per_s'))} px/s (ratio to full A1 OFF "
                  f"{_num(b.get('speed_ratio_to_full_A1_OFF'))}); {b['state_inconsistency_flag']}.")
            elif b.get('status') == 'ok':
                ci = b.get('ci_env') or {}
                A(f"- {b['group']}: ON {b['on']} vs OFF {b['off']}; P = "
                  f"({_num(b['P'][0])}, {_num(b['P'][1])}) px/s {_ci(ci.get('nP'))}, reduction "
                  f"{_num(b.get('reduction_pct'), 1)}% {_ci(ci.get('reduction'), 1)}, f "
                  f"{_num(b.get('f'))} {_ci(ci.get('f'))}; {b['note']}")
            else:
                A(f"- {b['group']}: {b.get('status')} ({b.get('reason', 'n/a')}); {b['note']}")
    A("")
    A("## A-B-A heading response (B vs both A states)")
    A("")
    A(f"Design: {aba.get('design', '')}")
    A("")
    A("| contrast | metric | point | 95% CI (base) | 95% env | excludes zero |")
    A("|---|---|---|---|---|---|")
    for cname in ('B_minus_A1', 'B_minus_A2', 'A1_minus_A2',
                  'B2_minus_A1', 'B2_minus_A2', 'B2_minus_B',
                  'B3_minus_A1', 'B3_minus_A2', 'B3_minus_B', 'B3_minus_B2',
                  'C_minus_A1', 'C_minus_A2', 'C_minus_B', 'C_minus_B2', 'C_minus_B3',
                  'D_minus_A1', 'D_minus_A2', 'D_minus_B', 'D_minus_B2', 'D_minus_B3',
                  'D_minus_C',
                  'D2_minus_A1', 'D2_minus_A2', 'D2_minus_B', 'D2_minus_B2', 'D2_minus_B3',
                  'D2_minus_C', 'D2_minus_D'):
        con = aba.get('contrasts', {}).get(cname)
        if not isinstance(con, dict):
            continue
        for metric in ('on_speed', 'on_vx', 'on_vy', 'reduction'):
            m = con.get(metric)
            if not isinstance(m, dict) or m.get('point') is None:
                continue
            ci = m.get('ci')
            A(f"| {cname} | {metric} | {_num(m['point'])} | {_ci(ci)} | {_ci(m.get('ci_env'))} | "
              f"{bool(ci and (ci[0] > 0 or ci[1] < 0))} |")
    A("")
    rep = aba.get('repeatability', {})
    A(f"- A1-vs-A2 repeatability (ON speed): point {_num((rep.get('a1_minus_a2_on_speed') or {}).get('point'))} "
      f"{_ci((rep.get('a1_minus_a2_on_speed') or {}).get('ci'))}; consistent within uncertainty: "
      f"{rep.get('a_states_consistent_within_uncertainty')}.")
    for rep, r in sorted((aba.get('response', {}).get('per_repeat') or {}).items()):
        A(f"- Response ({rep}): {r.get('statement', 'n/a')}.")
    b2b = aba.get('response', {}).get('b2_minus_b_on_speed')
    if isinstance(b2b, dict):
        A(f"- B2 vs B (ON speed): point {_num(b2b.get('point'))} {_ci(b2b.get('ci'))}.")
    shr = aba.get('same_heading_repeats') or {}
    if shr.get('pairs'):
        A("- Same-heading repeats (B family: nominal 2 degree N; D family: nominal 4 degree N): " + "; ".join(
            f"{r['second']}-{r['first']} angle {_num(r.get('angle_between_on_vectors_deg'), 1)} "
            f"deg, speed delta {_num(r.get('speed_delta_point'))} {_ci(r.get('speed_delta_ci'))}"
            for r in shr['pairs']) + ".")
    A("- Limits: " + "; ".join(aba.get('limits', [])) + ".")
    A("")
    A("## Alternative-method indicative checks (frozen primary unavailable)")
    A("")
    if indicative:
        A("These slopes come from the engine-recorded per-frame aperture and raw-green "
          "sublattice centroids and are NOT the frozen primary estimator; no confidence "
          "interval; systematics unquantified; not used for f/reduction.")
        A("")
        A("| run | methods | vx px/s (spread) | vy px/s (spread) | median robust scatter px |")
        A("|---|---|---|---|---|")
        for uid in sorted(indicative):
            ind = indicative[uid]
            A(f"| {uid} | {', '.join(sorted(ind['methods']))} | "
              f"{_num(ind['vx_px_per_s'])} ({_num(ind['method_spread_vx_px_per_s'], 4)}) | "
              f"{_num(ind['vy_px_per_s'])} ({_num(ind['method_spread_vy_px_per_s'], 4)}) | "
              f"{_num(ind['median_robust_scatter_px'])} |")
    else:
        A("none: the frozen primary estimator produced fitted units for every measured run.")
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
    A("First/mid/last annotated imagery per run: see the measure/plots and plots/ PNGs listed "
      "below; clipped-core frames use the Moffat wing fit.")
    A("")
    A("## Coordinate limits and provenance")
    A("")
    A("- Target identity not newly confirmed (FITS OBJECT = 'Not Set'); analysis is target-agnostic.")
    A("- Within-pair ON/OFF vector subtraction is conditional on an assumed-continuity identity "
      "basis; no independent registration was measured; parity/orientation unverified.")
    A("- Contrasts compare recorded configurations, including A-B-A at nominal 1/2 degree N "
      "and the later C/D trials; no true-azimuth calibration or drift-per-degree fit is established.")
    A("- Image-plane only: no RA/Dec, compass, alt-az or polar-axis direction is inferred.")
    A("- Intervals describe the recorded runs, not all wind conditions; within-exposure motion "
      "cannot be bounded at ~12 Hz sampling; residual scatter is not attributed to wind.")
    A("- The long capture is ignored (never measured or analysed).")
    A("")
    A("## Plots")
    A("")
    for p in plot_paths:
        A(f"- [{p}]({p})")
    A("")
    A("## Reproduction")
    A("")
    A("Command: `MPLBACKEND=Agg uv run --offline --no-project --python 3.14 --with "
      "'numpy==2.5.3' --with 'scipy==1.18.1' --with 'astropy==8.0.1' --with "
      "'matplotlib==3.11.2' python analysis/vega_oct09.py --root "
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
    parser.add_argument('--reuse-manifest', action='store_true',
                        help='reuse the frozen manifest.csv/audit.json scope instead of '
                             're-freezing (new captures under the root are not ingested)')
    parser.add_argument('--stage', choices=('on', 'all', 'b2', 'b3', 'c', 'd', 'd2'),
                        default='all',
                        help="'on': measure/analyse the three A-B-A ON runs only and write "
                             "on_priority.json; 'all': A-B-A seven-run analysis; 'b2'/'b3'/'c'/'d'/"
                             "'d2': same plus the B2 / ON-only-B3 / C / D / ON-only-D2 extension "
                             "runs (cached reuse of the earlier passes; extension runs via explicit "
                             "scoped selection)")
    args = parser.parse_args()
    if args.stage in ('b3', 'c', 'd', 'd2') and not args.reuse_manifest:
        print(f'stage {args.stage} implies --reuse-manifest (frozen scope + explicit selection)',
              flush=True)
        args.reuse_manifest = True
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
    if args.reuse_manifest:
        manifest, runs = _load_frozen_manifest(output)
        print(f'2026-10-09 reused frozen manifest: {len(manifest)} frames in {len(runs)} runs; '
              f'new capture directories under the root are NOT ingested', flush=True)
    else:
        manifest, runs = freeze(root, output, expect=EXPECT, labels=OCT9_LABELS,
                                anomalies={}, gain_overrides={},
                                strict_filename_check=False, audit=OCT9_AUDIT)
        audit_path = output / 'audit.json'
        audit_payload = json.loads(audit_path.read_text())
        audit_payload['exposure_audit'] = _exposure_audit(manifest, runs)
        audit_payload['timing_audit'] = _timing_audit(manifest, root)
        dump(audit_path, audit_payload)
        print(f'2026-10-09 manifest: {len(manifest)} frames in {len(runs)} runs '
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
    common = {'do_coadds': False, 'ts_enabled': False, 'do_annotations': True}
    passes = STAGE_PASSES[args.stage]
    scoped_needed = sorted(set(r for p in passes for r in p)
                           - {r['run'] for r in runs} - set(IGNORED_RUNS))
    if scoped_needed:
        extra_rows, extra_runs = _extend_with_scoped_runs(root, output, scoped_needed)
        manifest = list(manifest) + extra_rows
        runs = list(runs) + extra_runs
    rows, diagnostics = [], None
    merged_summaries, merged_warnings = [], []
    for flt in passes:
        rws, diag = measure(root, output, manifest,
                            settings={**common, 'run_filter': tuple(flt)},
                            session=MEASURE_SESSION)
        rows.extend(rws)
        merged_summaries.extend(diag.get('run_summaries') or [])
        merged_warnings.extend(diag.get('warnings') or [])
        diagnostics = diag
    diagnostics = dict(diagnostics or {})
    diagnostics['run_summaries'] = merged_summaries
    diagnostics['warnings'] = merged_warnings
    diagnostics['measurement_passes'] = (
        f"stable measurement-pass filters {[list(p) for p in passes]}; repeated invocations reuse "
        "the per-run caches (the B2 pass reuses the cached A-B-A measurement)")
    bypath = {r['path']: r for r in manifest}
    for row in rows:
        row.update({k: bypath[row['path']][k]
                    for k in ('usable_time', 'stage', 'state', 'exposure')})
    export_csv(output / 'centroids.csv', rows)
    dump(output / 'source_diagnostics.json', diagnostics)
    stats = analyse(rows, output)
    stats = _oct09_stats_provenance(stats)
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
        aba_on = _aba_block(units, output, include_reduction=False)
        priority = dict(
            note=('intermediate ON-only snapshot; superseded by results.json/report.md from the '
                  'full seven-run session run'),
            versions=versions, session=SESSION_LINE, headings=HEADINGS,
            no_travel_reset=NO_RESET_NOTE,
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
            aba_on_speed_and_components=aba_on,
            limits=[
                'ON-run velocities are native-run pixel-space fits; pair reduction and f follow '
                'after the OFF runs are measured',
                'A-B-A ON-speed contrasts use index-aligned bootstrap draws; image-plane only, '
                'no true-azimuth calibration or extrapolation',
            ])
        dump(output / 'on_priority.json', priority)
        print(f'priority ON snapshot -> {output / "on_priority.json"}', flush=True)
        return
    measured = {r for p in passes for r in p}
    included = [r['run'] for r in runs if r['run'] not in IGNORED_RUNS and r['run'] in measured]
    annotations_created, ann_warnings = _ensure_annotations(
        root, output, rows, included, diagnostics)
    indicative = {run: _alternative_indicator(rows, run) for run in included
                  if not (units.get(run) or {}).get('vx')}
    indicative = {k: v for k, v in indicative.items() if v}
    pairs = []
    for name, cfg in STATES.items():
        if not cfg.get('off'):
            continue
        pairs.append(dict(group=name, on=cfg['on'], off=cfg['off'],
                          note=f"{cfg['label']}; primary pair"))
    pairs = [_pair_block(p, units, output) for p in pairs]
    for b in pairs:
        if b.get('status') == 'incomplete':
            if not b.get('reason'):
                b['reason'] = 'missing or unfitted ON/OFF unit'
    diag_pairs = []
    if STATES['A1'].get('off_diag'):
        d = dict(group='A1-diag', on=STATES['A1']['on'], off=STATES['A1']['off_diag'],
                 note=('54-frame short-span OFF diagnostic (~6 s, real 1.583 s internal gap); '
                       'weak intervals; never the primary reference'))
        diag_pairs.append(_pair_block(d, units, output))
    if STATES.get('B3') and STATES.get('B2', {}).get('off'):
        d = dict(group='B3-conditional', on=STATES['B3']['on'], off=STATES['B2']['off'],
                 note=('B3 is an ON-only capture with no matched OFF; the nearest same-heading '
                       'OFF (B2-OFF) is about 4.5 min older than the B3 recording - a temporal '
                       'extrapolation, not a fresh pair; shown as a conditional diagnostic only '
                       'and never fed into verdicts'))
        b3c = _pair_block(d, units, output)
        if isinstance(b3c, dict):
            b3c['conditional_not_fresh'] = True
        diag_pairs.append(b3c)
    if STATES.get('D2') and STATES.get('D', {}).get('off'):
        d = dict(group='D2-conditional', on=STATES['D2']['on'], off=STATES['D']['off'],
                 note=('D2 is an ON-only capture with no matched OFF; the nearest same-heading OFF '
                       '(D-OFF) is older than the D2 recording - a temporal extrapolation, not a '
                       'fresh pair; preserved as a conditional diagnostic only and never fed into '
                       'verdicts'))
        d2c = _pair_block(d, units, output)
        if isinstance(d2c, dict):
            d2c['conditional_not_fresh'] = True
        diag_pairs.append(d2c)
    a1_off_unit = units.get(STATES['A1']['off']) or {}
    for b in diag_pairs:
        if b.get('conditional_not_fresh'):
            b['usable_as_off_reference'] = False
            continue
        diag_unit = units.get(b['off']) or {}
        b['usable_as_off_reference'] = False
        b['state_inconsistency_flag'] = (
            'the 54-frame A-OFF diagnostic captures ON-like drift with the frozen estimator '
            '(see measured_speed_px_per_s versus the full A1 OFF); its OFF directory label is '
            'inconsistent with the measured behaviour; no claim is made about the actual motor '
            'switch state, and the run is never used as an OFF reference or in any reduction'
            if diag_unit.get('speed') is not None and a1_off_unit.get('speed')
            and diag_unit['speed'] < 0.5 * a1_off_unit['speed'] else
            'flagged for review: state consistency with the OFF directory label not established')
        b['measured_speed_px_per_s'] = diag_unit.get('speed')
        if a1_off_unit.get('speed'):
            b['speed_ratio_to_full_A1_OFF'] = (
                diag_unit.get('speed') / a1_off_unit['speed']
                if diag_unit.get('speed') is not None else None)
    aba = _aba_block(units, output, include_reduction=True)
    dump(output / 'pairs.json', dict(primary=pairs, diagnostic=diag_pairs, aba=aba))
    quality = _quality(rows)
    plot_paths = []
    for rel in (stats.get('plot_map') or {}):
        plot_paths.append(rel)
    for rel in ((diagnostics.get('annotations') or {}).get('images') or []):
        plot_paths.append(str(Path('measure') / rel))
    plot_paths.extend(annotations_created)
    plot_paths = sorted(dict.fromkeys(plot_paths))
    results = dict(
        session='2026-10-09', generated_utc=datetime.now(timezone.utc).isoformat(),
        versions=versions, session_line=SESSION_LINE, headings=HEADINGS,
        no_travel_reset=NO_RESET_NOTE,
        coordinate_convention=('zero-based native px, X right, Y down, TOP-DOWN rows, no flip; '
                               'rates in px/s'),
        nominal_arcsec_per_pixel=0.4984732818,
        included_runs=included, ignored_runs=list(IGNORED_RUNS),
        frozen_scope=bool(args.reuse_manifest),
        scope_note=("frozen manifest scope reused from disk; capture directories created after the "
                    "manifest freeze (including any in-progress repeat at the current B heading) "
                    "are deliberately not ingested into this analysis"
                    if args.reuse_manifest else
                    "scope fixed by this run's freeze over the fixed run list"),
        runs=[{k: r.get(k) for k in
               ('run', 'state', 'stage', 'total', 'first_frame', 'last_frame', 'raw_span',
                'accepted_span', 'midtime', 'median_interval', 'max_interval',
                'log_start', 'log_end')} for r in runs if r['run'] in set(included)],
        units={uid: {k: units[uid].get(k) for k in
                     ('id', 'state', 'stage', 'exposure_ms', 'n', 'span', 'midtime',
                      'time_first', 'time_last', 'vx', 'vy', 'speed', 'ci_vx', 'ci_vy',
                      'ci_speed', 'ci_env_vx', 'ci_env_vy', 'ci_env_speed', 'radial_rms',
                      'ci_radial_rms', 'ci_env_radial_rms', 'sigma_x_robust', 'sigma_y_robust',
                      'rms_x', 'rms_y', 'radial_p95', 'max_residual_px', 'estimator',
                      'ci_status', 'status')}
               for uid in units},
        pairs=pairs, diagnostic_pairs=diag_pairs, aba=aba,
        quality=quality, plots=plot_paths,
        alternative_method_indicative=indicative,
        annotation_fallback_created=annotations_created,
        annotation_fallback_warnings=ann_warnings,
        coordinate_limits=[
            'native sensor pixels/s, X right, Y down, TOP-DOWN, no flip',
            'no RA/Dec, true-azimuth or polar-axis direction is inferred',
            'within-pair ON/OFF subtraction is conditional on an assumed within-pair continuity '
            'of camera orientation/optics; no measured registration; parity/orientation '
            'unverified; registration uncertainty unquantified',
            'contrasts compare recorded configurations, not a calibrated response per degree; '
            'no magnetic-declination correction or extrapolation',
            '0.4984732818 arcsec/px is nominal optics by continuity, not a plate solution',
            'f is a physical-speed multiplier under R = O + f*P, not a firmware parameter',
            'intervals describe the recorded runs, not all wind conditions; within-exposure '
            'motion cannot be bounded at ~12 Hz sampling',
        ],
        provenance=dict(confirmation_scope=CONFIRMATION_SCOPE, target=TARGET_NOTE,
                        polar_alignment=POLAR_ALIGNMENT_NOTE, levelling=LEVELLING_NOTE,
                        exposure=EXPOSURE_AUTHORITY, timing=TIMING_POLICY,
                        observing=OBSERVING_NOTE, headings=HEADINGS,
                        heading_rounding=HEADING_ROUNDING,
                        controller_provenance=CONTROLLER_PROVENANCE,
                        no_travel_reset=NO_RESET_NOTE,
                        sources='read-only FITS + logs under ' + str(root)))
    dump(output / 'results.json', results)
    _write_report(output, runs, units, pairs, diag_pairs, aba, quality, versions,
                  plot_paths, included, indicative)
    print(f'2026-10-09 full session: {len(rows)} centroid rows, {len(units)} units, '
          f'{len(pairs)} primary pairs, aba contrasts '
          f'{list(aba.get("contrasts", {}))} -> {output}', flush=True)


if __name__ == '__main__':
    main()
