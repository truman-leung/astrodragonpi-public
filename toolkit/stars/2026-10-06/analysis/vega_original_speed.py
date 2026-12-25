#!/usr/bin/env python3
"""2026-10-09 original-speed (191100 restored) trial driver (compact, explicit scope).

User states the controller rate was restored to 191100 steps/degree (trial
statement, not read from firmware); microstep 8 and the D 4-degree heading were
held.  No additional reset or camera move was reported or confirmed for this
sequence (neither asserted changed nor unchanged).  ~17 min elapsed from the
175812 ON2 to this ON1, so continued travel/time confound any speed-causality
attribution.

Explicit scope (nothing else ingested; the ongoing 'on-5min' fragment and all
other captures are ignored):
    tracking-D-origspd-ON/01h22m24s    358 frames
    tracking-D-origspd-off/01h23m09s   350 frames (shared OFF reference)
    tracking-D-origspd-on2/01h24m24s   357 frames
Audited from actual headers/logs: 50 ms, gain 100, offset 54, 3856x2180 RAW
GRBG 1x1, no flip; DATE-OBS 2026-10-09T05:22:24 / 05:23:09 / 05:24:24 UTC.

Both ONs are paired against the SAME new OFF (shared reference); contrasts
between pair-derived quantities use index-aligned draws with the same OFF
draws, preserving shared-reference covariance.  ON2's context (large unrecorded
OFF->ON2 displacement, consistent with a recenter but unconfirmed) keeps it
conditional.  Cross-context comparison is scalar only.

Reuses the frozen engine and read-only helpers from vega_oct09
(scoped explicit selection, pair block, annotations, quality) and the CI
formatter from vega_speed_trial; neither module is modified.

Outputs under ../2026-10-09/analysis/original_speed/.

Usage:
    MPLBACKEND=Agg uv run --offline --no-project --python 3.14 \
        --with 'numpy==2.5.3' --with 'scipy==1.18.1' --with 'astropy==8.0.1' \
        --with 'matplotlib==3.11.2' \
        python analysis/vega_original_speed.py [--stage on|pair|full]
"""
from __future__ import annotations
import argparse
import math
from datetime import datetime, timezone
from pathlib import Path


def _num2(x, nd=3):
    try:
        return f"{float(x):.{nd}f}"
    except (TypeError, ValueError):
        return 'n/a'

_HERE = Path(__file__).resolve()
_ROOT = _HERE.parents[2] / '2026-10-09'
_OUTPUT = _ROOT / 'analysis' / 'original_speed'

RUN_ON = 'tracking-D-origspd-ON/01h22m24s'
RUN_OFF = 'tracking-D-origspd-off/01h23m09s'
RUN_ON2 = 'tracking-D-origspd-on2/01h24m24s'
RUN_LONG = 'tracking-D-origspd-on-5min/01h25m29s'
RUN_OFF30 = 'tracking-D-origspd-off-30s/01h31m01s'
LONG_OUTPUT = _ROOT / 'analysis' / 'original_speed_long'
F_ON = (RUN_ON,)
F_OFF = (RUN_OFF,)
F_ON2 = (RUN_ON2,)
F_LONG = (RUN_LONG, RUN_OFF30)

# Scalar references from earlier contexts (reported scalars only; no vectors).
PRIOR_175812_POSTRESET = dict(ON1=5.9812, ON2=6.4519, OFF=23.3639, f_first=1.09134,
                              R_first=5.6724)
PRE_RESET_ENDPOINT = dict(D=2.4488, D2=1.9703)

EPOCH_PROVENANCE = (
    "restored-speed trial: the user states the controller rate was restored to 191100 steps/degree "
    "(trial statement, NOT read from firmware); microstep 8 and the D 4-degree heading were held. "
    "No additional physical reset or camera move was reported or confirmed for this sequence "
    "(orientation continuity is neither asserted changed nor unchanged). ~17 min elapsed between "
    "the 175812 ON2 and this ON1, so continued travel/time confound any causal speed attribution. "
    "The large unrecorded OFF -> ON2 displacement is consistent with a recenter but is unconfirmed, "
    "so ON2 is modelled conditionally against the shared OFF. Settings audited from the actual "
    "headers/logs: 50 ms, gain 100, offset 54, 3856x2180 RAW GRBG 1x1, no flip; DATE-OBS "
    "2026-10-09T05:22:24 / 05:23:09 / 05:24:24 UTC")

CONFIRMATION_SCOPE = (
    "user trial statement only: rate restored to 191100 (not read from firmware); no additional "
    "reset or camera move confirmed; the source is a compact spiky class-consistent PSF (not an "
    "independent multi-star identity registration); no true-azimuth, polar-alignment or firmware "
    "mapping is claimed")

TRIAL_LIMITS = [
    "both ONs share one OFF reference (shared-reference covariance preserved in the contrasts via "
    "index-aligned draws)",
    "ON2 remains conditional: its context (large unrecorded displacement, possibly a recenter) is "
    "unconfirmed; no no-touch or identical-orientation assumption is made",
    "restored 191100 is a user trial statement, not a firmware reading; ~17 min of continued "
    "travel/time elapsed from the 175812 ON2",
    "cross-context comparison is scalar only; old pixel vectors are not compared",
    "image-plane only: no RA/Dec, true-azimuth or polar-axis direction is inferred",
]

VERSION_COMMAND = ("MPLBACKEND=Agg uv run --offline --no-project --python 3.14 "
                   "--with 'numpy==2.5.3' --with 'scipy==1.18.1' --with 'astropy==8.0.1' "
                   "--with 'matplotlib==3.11.2' python analysis/vega_original_speed.py")


def _trial_stats_provenance(stats):
    import vega_oct09 as d9
    u = stats.get('uncertainty')
    if isinstance(u, dict):
        crb = u.get('cross_run_basis')
        if isinstance(crb, dict):
            crb['note'] = (
                "Units report native-run pixel velocities and bootstrap draws for the "
                "restored-speed trial. Both ONs are subtracted against the SAME OFF reference; "
                "pair-derived contrasts use index-aligned draws with the same OFF draws, so "
                "shared-reference covariance is retained. Cross-context comparison is scalar "
                "only. Registration remains unmeasured; residual registration uncertainty is "
                "unquantified.")
            crb['user_confirmed_identity'] = (
                "NOT confirmed: within-pair continuity is an assumed premise; ON2's context is "
                "unconfirmed")
        mc = u.get('mechanics_context')
        if isinstance(mc, dict) and isinstance(mc.get('provided_by_user'), str):
            mc['provided_by_user'] = (
                "(2026-10-06 user description, applied by equipment continuity; not re-confirmed) "
                + mc['provided_by_user'])
        u['session_provenance'] = dict(epoch=EPOCH_PROVENANCE,
                                       confirmation_scope=CONFIRMATION_SCOPE,
                                       shared_off=("both ONs use the same OFF reference "
                                                   "(tracking-D-origspd-off/01h23m09s)"))
    ba = stats.get('before_after')
    if isinstance(ba, dict):
        ba['trial_note'] = ("not applicable to the restored-speed trial; see pair.json / "
                            "restoration_contrast.json")
        crit = ba.get('criteria')
        if isinstance(crit, dict) and crit.get('available') is False:
            crit['reason'] = "not applicable to the 2026-10-09 restored-speed trial"
    return stats


def _shared_off_contrast(output, units):
    """ON1-vs-ON2 contrasts with shared-OFF covariance preserved.

    Point and bootstrap contrasts of pair-derived quantities (q, reduction, f)
    use the SAME OFF draws for both ONs; ON-unit speed/vector deltas are
    independent-sample draws (no OFF involved).
    """
    import numpy as np
    import vega_oct09 as d9
    d_on = d9._load_draws(output, RUN_ON)
    d_on2 = d9._load_draws(output, RUN_ON2)
    d_off = d9._load_draws(output, RUN_OFF)
    u_on, u_on2 = units.get(RUN_ON) or {}, units.get(RUN_ON2) or {}
    if not (d_on and d_on2 and d_off and 'vx' in u_on and 'vx' in u_on2):
        return {'status': 'incomplete', 'reason': 'missing units or draws'}

    def speed_draws(d, tag):
        return np.hypot(np.asarray(d['vx' + tag], float), np.asarray(d['vy' + tag], float))

    def q_draws(d_t, d_o, tag):
        T = d9._draw_vectors(d_t, tag)
        O = d9._draw_vectors(d_o, tag)
        if T is None or O is None:
            return None
        n = min(T.shape[0], O.shape[0])
        T, O = T[:n], O[:n]
        P = T - O
        nP = np.hypot(P[:, 0], P[:, 1])
        return np.where(nP > 0, (O[:, 1] * P[:, 0] - O[:, 0] * P[:, 1]) / nP, np.nan)

    def red_draws(d_t, d_o, tag):
        T = d9._draw_vectors(d_t, tag)
        O = d9._draw_vectors(d_o, tag)
        if T is None or O is None:
            return None
        n = min(T.shape[0], O.shape[0])
        T, O = T[:n], O[:n]
        nT = np.hypot(T[:, 0], T[:, 1])
        nO = np.hypot(O[:, 0], O[:, 1])
        return np.where(nO > 0, 100.0 * (1.0 - nT / nO), np.nan)

    def f_draws(d_t, d_o, tag):
        T = d9._draw_vectors(d_t, tag)
        O = d9._draw_vectors(d_o, tag)
        if T is None or O is None:
            return None
        n = min(T.shape[0], O.shape[0])
        T, O = T[:n], O[:n]
        P = T - O
        den = np.sum(P * P, axis=1)
        return np.where(den > 0, -np.sum(O * P, axis=1) / den, np.nan)

    metrics = {}
    for tag, name in (('', 'base'), ('_half', 'half'), ('_double', 'double')):
        so1, so2 = speed_draws(d_on, tag), speed_draws(d_on2, tag)
        q1, q2 = q_draws(d_on, d_off, tag), q_draws(d_on2, d_off, tag)
        r1, r2 = red_draws(d_on, d_off, tag), red_draws(d_on2, d_off, tag)
        f1, f2 = f_draws(d_on, d_off, tag), f_draws(d_on2, d_off, tag)
        n = min(so1.size, so2.size)
        entry = dict(n=int(n),
                     on_speed_delta=d9._finite_ci(so1[:n] - so2[:n]),
                     q_delta=d9._finite_ci(q1[:n] - q2[:n]) if (q1 is not None and q2 is not None)
                     else None,
                     reduction_delta=d9._finite_ci(r1[:n] - r2[:n])
                     if (r1 is not None and r2 is not None) else None,
                     f_delta=d9._finite_ci(f1[:n] - f2[:n])
                     if (f1 is not None and f2 is not None) else None)
        metrics[name] = entry
    env = {}
    for key in ('on_speed_delta', 'q_delta', 'reduction_delta', 'f_delta'):
        los = [m[key][0] for m in metrics.values() if m.get(key)]
        his = [m[key][1] for m in metrics.values() if m.get(key)]
        env[key] = [min(los), max(his)] if los else None
    sp1 = u_on.get('speed')
    sp2 = u_on2.get('speed')
    return dict(
        status='ok',
        note=("ON1-minus-ON2 contrasts; q/reduction/f deltas use the SAME OFF draws for both ONs "
              "(shared-reference covariance preserved); ON speed delta is an independent-sample "
              "difference of the two ON units"),
        point=dict(on_speed_delta=(sp1 - sp2) if (sp1 and sp2) else None),
        ci=metrics.get('base'), ci_env=env, ci_block_scales=metrics)


def _write_report(output, units, pair1, pair2, contrast, quality, versions, plot_paths):
    import vega_speed_trial as st
    lines = []
    A = lines.append
    A("# 2026-10-09 restored-speed (191100) trial - measured results")
    A("")
    A("Scope: " + ", ".join(u for u in (RUN_ON, RUN_OFF, RUN_ON2) if u in units)
      + "; nothing else ingested (the ongoing on-5min fragment is ignored).")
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
        u = units.get(uid) or {}
        if 'vx' not in u:
            A(f"| {uid} | - | - | - | - | - | - | no fitted unit | - | - |")
            continue
        A(f"| {uid} | {u.get('state')} | {u.get('exposure_ms'):.0f} | {u.get('n')} | "
          f"{u.get('span'):.2f} | {u.get('vx'):.3f} | {u.get('vy'):.3f} | "
          f"{u.get('speed'):.3f} {st.d9ci(u.get('ci_env_speed'))} | "
          f"{u.get('radial_rms'):.3f} {st.d9ci(u.get('ci_env_radial_rms'))} | "
          f"{u.get('estimator')} |")
    A("")
    A("## Pairs against the shared OFF reference")
    A("")
    A("Both ONs are subtracted against the SAME OFF (tracking-D-origspd-off/01h23m09s).")
    A("")
    A(f"- ON vs OFF: {st._pair_report_line(pair1, units)}")
    A(f"- ON2 vs OFF (conditional, shared reference): "
      f"{st._pair_report_line(pair2, units) if pair2 is not None else 'not measured in this stage'}")
    A("")
    A("## ON1-minus-ON2 contrast (shared-OFF covariance preserved for pair-derived quantities)")
    A("")
    c = contrast
    if c.get('status') == 'ok':
        pt = c['point'].get('on_speed_delta')
        ci = c.get('ci_env') or {}
        A(f"- ON speed delta: {pt:+.3f} px/s {st.d9ci(ci.get('on_speed_delta'))}")
        A(f"- q delta: {st.d9ci(ci.get('q_delta'))} (same OFF draws)")
        A(f"- reduction delta: {st.d9ci(ci.get('reduction_delta'))} (same OFF draws)")
        A(f"- f delta: {st.d9ci(ci.get('f_delta'))} (same OFF draws)")
    else:
        A(f"- {c.get('status')}: {c.get('reason')}")
    A("")
    A("## Cross-context scalars (only; no old vectors)")
    A("")
    A(f"- 175812 post-reset (prior epoch): ON1 {PRIOR_175812_POSTRESET['ON1']:.3f}, "
      f"ON2 {PRIOR_175812_POSTRESET['ON2']:.3f}, OFF {PRIOR_175812_POSTRESET['OFF']:.3f} px/s, "
      f"first-pair f {PRIOR_175812_POSTRESET['f_first']:.4f}, residual "
      f"{PRIOR_175812_POSTRESET['R_first']:.3f} px/s.")
    A(f"- Pre-reset frozen endpoint: D {PRE_RESET_ENDPOINT['D']:.3f}, "
      f"D2 {PRE_RESET_ENDPOINT['D2']:.3f} px/s.")
    A("- Cross-epoch/context comparisons are scalar only: the sequences also differ in travel "
      "position, elapsed time and (unconfirmed) pointing history.")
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
    A("Source class: compact spiky PSF, similar widths across the runs; not an independent "
      "multi-star identity registration. The OFF run loses its last few frames to near-edge "
      "aperture (consistent with the source nearing the frame top).")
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
    A(f"Command: `{VERSION_COMMAND} [--stage on|pair|full]`")
    A("")
    A("Versions: " + ", ".join(f"{k}={v}" for k, v in versions.items()))
    A("")
    (Path(output) / 'report.md').write_text("\n".join(lines) + "\n")


LONG_LIMITS = [
    "single long ON run plus one fresh 30 s OFF reference; no other captures ingested",
    "the engine keeps its inherited conservative long-run policy: a global constant fit is "
    "withheld, but here there is NO user-confirmed manual move and the withholding is a policy "
    "outcome, not evidence that unknown pointing episodes exist",
    "bounded 30 s window estimates are conditional diagnostics on usable frames; transients remain "
    "observable and are not excised or cause-classified",
    "no global constant-verdict is issued; image-plane only (no RA/Dec, true-azimuth or polar-axis "
    "direction)",
    "the rate remains the user-stated restored 191100 (not read from firmware)",
]


def _window_bootstrap(t, x, y, n_boot=500, block_s=2.0, seed=20261009):
    """Conditional moving-block residual bootstrap for one window's OLS slope."""
    import numpy as np
    t = np.asarray(t, float)
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    tc = t - t.mean()
    den = float(np.sum(tc * tc))
    if den <= 0 or t.size < 8:
        return None

    def ols(vv):
        return float(np.sum(tc * (vv - vv.mean())) / den)

    vx0, vy0 = ols(x), ols(y)
    rx = x - (x.mean() + vx0 * tc)
    ry = y - (y.mean() + vy0 * tc)
    span = float(t[-1] - t[0])
    rng = np.random.default_rng(int(seed))
    n = t.size
    out_sp = []
    for _ in range(n_boot):
        picks = []
        total = 0
        while total < n:
            s = t[0] + rng.random() * max(span - block_s, 1e-9)
            sel = np.where((t >= s) & (t < s + block_s))[0]
            if sel.size:
                picks.append(sel)
                total += sel.size
        idx = np.concatenate(picks)[:n]
        vxb = ols(x.mean() + vx0 * tc + rx[idx])
        vyb = ols(y.mean() + vy0 * tc + ry[idx])
        out_sp.append(float(math.hypot(vxb, vyb)))
    return dict(n_boot=int(n_boot), block_s=float(block_s), seed=int(seed),
                speed_ci=[float(np.percentile(out_sp, 2.5)),
                          float(np.percentile(out_sp, 97.5))],
                approx_sigma_speed=float(np.std(out_sp)))


def _bounded_windows(rows, run_id, win_s=30.0, min_n=5):
    """Bounded 30 s diagnostic windows on accepted primary positions.

    Used when the engine withholds long-run fits (conservative discontinuity
    policy): a per-window simple slope + robust scatter is a bounded diagnostic,
    not a global fit and not a substitute for the withheld aggregate verdict.
    """
    import numpy as np
    sel = []
    for r in rows:
        if r.get('run') != run_id or not r.get('usable'):
            continue
        try:
            tt, xx, yy = float(r.get('time')), float(r.get('x')), float(r.get('y'))
        except (TypeError, ValueError):
            continue
        if np.isfinite(tt) and np.isfinite(xx) and np.isfinite(yy):
            sel.append((tt, xx, yy))
    sel.sort()
    if len(sel) < min_n:
        return []
    t = np.array([s[0] for s in sel])
    x = np.array([s[1] for s in sel])
    y = np.array([s[2] for s in sel])
    out = []
    start = t[0]
    end = t[-1]
    idx = 0
    while start < end:
        m = (t >= start) & (t < start + win_s)
        n = int(m.sum())
        entry = dict(t0=float(start), t1=float(min(start + win_s, end)), n=n)
        if n >= min_n:
            tc = t[m] - t[m].mean()
            den = float(np.sum(tc * tc))
            vx = float(np.sum(tc * (x[m] - x[m].mean())) / den) if den > 0 else None
            vy = float(np.sum(tc * (y[m] - y[m].mean())) / den) if den > 0 else None
            rx = x[m] - (x[m].mean() + (vx or 0.0) * tc)
            ry = y[m] - (y[m].mean() + (vy or 0.0) * tc)
            entry.update(
                vx=vx, vy=vy,
                speed=(float(math.hypot(vx, vy)) if vx is not None else None),
                scatter_x=float(1.4826 * np.median(np.abs(rx - np.median(rx)))),
                scatter_y=float(1.4826 * np.median(np.abs(ry - np.median(ry)))),
                net_dx=float(x[m][-1] - x[m][0]), net_dy=float(y[m][-1] - y[m][0]))
            if n >= 30:
                entry['conditional_speed_bootstrap'] = _window_bootstrap(t[m], x[m], y[m])
        out.append(entry)
        start += win_s
    t_first = out[0]['t0'] if out else 0.0
    for w in out:
        w['start_elapsed_s'] = float(w['t0'] - t_first)
        w['duration_s'] = float(w['t1'] - w['t0'])
    return out


SHARED_REF_LINE = ("both ON pairs share ONE OFF reference (tracking-D-origspd-off/01h23m09s); "
                   "shared-reference covariance is preserved in pair-derived contrasts via "
                   "index-aligned draws with the same OFF draws")


def _apply_shared_reference(b, off_id):
    """Override the inherited single-reference metadata for the shared-OFF design."""
    if not isinstance(b, dict):
        return b
    b['reference_reused'] = True
    b['shared_reference'] = True
    b['shared_reference_off'] = off_id
    lims = [lim for lim in (b.get('limits') or [])
            if 'each state pair uses its own same-state OFF reference' not in lim
            and 'no OFF reference is reused' not in lim]
    lims.insert(0, SHARED_REF_LINE)
    b['limits'] = lims
    return b


def _off_direction_check(units, output):
    """Bounded within-sequence consistency check of the two OFF references."""
    import json
    import math
    p = Path(output) / 'motion.json'
    if not p.exists():
        return None
    try:
        m = json.loads(p.read_text())
    except Exception:
        return None
    u = next((x for x in m.get('units', []) if x.get('id') == RUN_OFF), None)
    u2 = units.get(RUN_OFF30) or {}
    if not (u and 'vx' in u and 'vx' in u2):
        return None
    a, b = (u['vx'], u['vy']), (u2['vx'], u2['vy'])
    na, nb = math.hypot(*a), math.hypot(*b)
    if na <= 0 or nb <= 0:
        return None
    cosang = max(-1.0, min(1.0, (a[0] * b[0] + a[1] * b[1]) / (na * nb)))
    return dict(early_off=RUN_OFF, late_off=RUN_OFF30,
                early_vector=list(a), late_vector=list(b),
                speed_early=na, speed_late=nb,
                angle_between_deg=math.degrees(math.acos(cosang)),
                note=("bounded within-sequence consistency check only; a direction difference "
                      "between the two OFF references is a measured nonstationarity, not a "
                      "diagnosed cause"))


def _write_long_report(output, units, seg_pairs, off_check, quality, versions, plot_paths,
                       long_move, windows_30s=None):
    import vega_speed_trial as st
    lines = []
    A = lines.append
    A("# 2026-10-09 restored-speed long ON (5 min) + fresh 30 s OFF - measured results")
    A("")
    A(f"Scope: {RUN_LONG} (long ON) and {RUN_OFF30} (fresh 30 s OFF); nothing else ingested.")
    A("")
    A("Long-run policy: discontinuity-first - the engine's move/segment detection ran before any "
      "fit; no single global fit is forced when moves or nonstationarity are present; 30 s windows "
      "are reported inside each stable segment.")
    A("")
    A("| unit | n | span s | vx px/s | vy px/s | speed px/s | radial RMS px | status |")
    A("|---|---|---|---|---|---|---|---|")
    for uid in sorted(units):
        u = units[uid]
        if 'vx' not in u:
            A(f"| {uid} | {u.get('n')} | {u.get('span')} | - | - | {u.get('status')} | - | - |")
            continue
        A(f"| {uid} | {u.get('n')} | {u.get('span'):.2f} | {u.get('vx'):.3f} | {u.get('vy'):.3f} | "
          f"{u.get('speed'):.3f} {st.d9ci(u.get('ci_env_speed'))} | {u.get('radial_rms'):.3f} | "
          f"{u.get('status')} |")
    A("")
    A("## Segment vs fresh OFF (temporally conditional, shared reference)")
    A("")
    if seg_pairs:
        for b in seg_pairs:
            A(f"- {b.get('group')}: {st._pair_report_line(b, units)}")
    else:
        A("- no segment pairs (no stable segments resolved)")
    A("")
    lm = long_move or {}
    A("## Move / segmentation audit")
    A("")
    A(f"- status: {lm.get('status')}; separated: {lm.get('separated')}; episodes: "
      f"{lm.get('episode_count')}; withheld_reason: {lm.get('withheld_reason')}")
    A("- No user-confirmed manual move exists for this long run: the withheld global fit is the "
      "engine's inherited conservative policy outcome (from earlier sessions with known manual "
      "moves), not evidence that unknown pointing episodes exist.")
    for ep in (lm.get('episodes') or [])[:8]:
        A(f"  - episode {ep.get('index')}: t0={ep.get('t0')}, t1={ep.get('t1')}, "
          f"classification={ep.get('classification')}")
    A("")
    A("## 30 s windows per segment")
    A("")
    A("| segment | window | t0 | span s | n | speed px/s | status |")
    A("|---|---|---|---|---|---|---|")
    have_seg_windows = False
    for uid in sorted(units):
        u = units[uid]
        for i, w in enumerate(u.get('windows') or []):
            have_seg_windows = True
            A(f"| {uid} | {i + 1} | {w.get('t0')} | {w.get('span')} | {w.get('n')} | "
              f"{w.get('speed')} | {w.get('status')} |")
    if not have_seg_windows:
        A("| (none - no stable segments resolved) | | | | | | |")
    A("")
    A("## Bounded 30 s diagnostic windows (no global fit)")
    A("")
    A("The engine withheld long-run fits (conservative discontinuity policy: "
      f"{lm.get('status')}); these windows are a bounded diagnostic on the accepted primary "
      "positions, not a substitute for the withheld aggregate verdict.")
    A("")
    A("| window | start s (elapsed) | dur s | n | vx px/s | vy px/s | speed px/s (95% cond CI) | "
      "scatter x px | scatter y px | net d px |")
    A("|---|---|---|---|---|---|---|---|---|---|")
    for i, w in enumerate(windows_30s or []):
        bs = w.get('conditional_speed_bootstrap') or {}
        sci = bs.get('speed_ci')
        A(f"| {i + 1} | {_num2(w.get('start_elapsed_s'), 1)} | {_num2(w.get('duration_s'), 1)} | "
          f"{w.get('n')} | {_num2(w.get('vx'))} | {_num2(w.get('vy'))} | {_num2(w.get('speed'))} "
          f"{('[' + _num2(sci[0]) + ', ' + _num2(sci[1]) + ']') if sci else ''} | "
          f"{_num2(w.get('scatter_x'))} | {_num2(w.get('scatter_y'))} | "
          f"{_num2(math.hypot(w['net_dx'], w['net_dy']) if 'net_dx' in w and 'net_dy' in w else None)} |")
    A("")
    A("Conditional window intervals: moving-block residual bootstrap (block 2 s, 500 draws, "
      "seed 20261009) on each window's OLS residuals - descriptive conditional estimates only.")
    A("")
    A("## OFF reference consistency (bounded)")
    A("")
    if off_check:
        A(f"- early OFF {off_check['early_off']} speed {off_check['speed_early']:.3f} px/s vs "
          f"late OFF {off_check['late_off']} speed {off_check['speed_late']:.3f} px/s; angle "
          f"{off_check['angle_between_deg']:.2f} deg. {off_check['note']}")
    else:
        A("- check unavailable (early OFF unit not found in the 3-short output)")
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
    for lim in LONG_LIMITS:
        A(f"- {lim}")
    A("")
    A("## Plots")
    A("")
    for p in plot_paths:
        A(f"- [{Path(p).name}]({p})")
    A("")
    A("## Reproduction")
    A("")
    A(f"Command: `{VERSION_COMMAND} --stage long`")
    A("")
    A("Versions: " + ", ".join(f"{k}={v}" for k, v in versions.items()))
    A("")
    (Path(output) / 'report.md').write_text("\n".join(lines) + "\n")


def _run_long_stage(root, output, versions, d9, measure, analyse, dump, export_csv):
    scoped = [RUN_LONG, RUN_OFF30]
    d9.OCT9_LABELS['tracking-D-origspd-on-5min'] = ('ON', 'initial')
    d9.OCT9_LABELS['tracking-D-origspd-off-30s'] = ('OFF', 'initial')
    manifest, runs = d9._extend_with_scoped_runs(root, output, scoped)
    dump(output / 'audit.json', {
        'scope': 'explicit long-ON + fresh-30s-OFF runs only; nothing else ingested',
        'epoch_provenance': EPOCH_PROVENANCE, 'runs': runs, 'frames': len(manifest),
        'sources': 'read-only FITS + logs under ' + str(root)})
    print(f'long scope: {len(manifest)} frames in {len(runs)} runs', flush=True)
    common = {'do_coadds': False, 'ts_enabled': False, 'do_annotations': True}
    session = {'context': dict(
        target='Vega (per user trial statement for this sequence)',
        camera=('SVBONY SV705C / IMX585, 2.9 um, 3856x2180 RAW GRBG, 1x1; 50 ms / gain 100 / '
                'offset 54 audited from the actual headers and logs'),
        platform=('restored-speed trial long ON; no user manual-move confirmation for the long '
                  'run; fresh 30 s OFF reference'),
        interventions=['rate restored to 191100 (user statement); no additional reset/camera move '
                       'confirmed'],
        exposure_note='50 ms per frame audited from the actual headers (logs agree)'),
        'limitations': TRIAL_LIMITS}
    rows, diagnostics = [], None
    merged_summaries, merged_warnings = [], []
    for flt in [F_LONG]:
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
                  f"ci_env_speed={u.get('ci_env_speed')} n={u['n']} span={u['span']:.2f} "
                  f"status={u.get('status')}", flush=True)
        else:
            print(f"unit {uid}: status={u.get('status')}", flush=True)
    seg_pairs = []
    for uid in sorted(units):
        if '#segment-' not in uid or 'vx' not in units[uid]:
            continue
        b = d9._pair_block(dict(group=f'long-vs-off30:{uid.split("#")[-1]}', on=uid,
                                off=RUN_OFF30,
                                note=('stable long segment vs the fresh 30 s OFF; temporally '
                                      'conditional, shared reference')), units, output)
        if isinstance(b, dict):
            b['temporal_conditional'] = True
            _apply_shared_reference(b, RUN_OFF30)
            seg_pairs.append(b)
    off_check = _off_direction_check(units, _OUTPUT)   # early OFF lives in the 3-short output
    windows_30s = _bounded_windows(rows, RUN_LONG)
    dump(output / 'windows_30s.json', windows_30s)
    dump(output / 'segment_pairs.json', seg_pairs)
    dump(output / 'off_consistency.json', off_check)
    created, ann_warnings = d9._ensure_annotations(root, output, rows, [RUN_LONG, RUN_OFF30],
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
        session='2026-10-09 restored-speed long ON + fresh 30 s OFF',
        generated_utc=datetime.now(timezone.utc).isoformat(),
        versions=versions, scope=[RUN_LONG, RUN_OFF30], epoch_provenance=EPOCH_PROVENANCE,
        confirmation_scope=CONFIRMATION_SCOPE,
        coordinate_convention='zero-based native px, X right, Y down, TOP-DOWN, no flip; px/s',
        nominal_arcsec_per_pixel=0.4984732818,
        units={uid: {k: units[uid].get(k) for k in
                     ('id', 'state', 'exposure_ms', 'n', 'span', 'midtime', 'vx', 'vy', 'speed',
                      'ci_vx', 'ci_vy', 'ci_speed', 'ci_env_vx', 'ci_env_vy', 'ci_env_speed',
                      'radial_rms', 'ci_radial_rms', 'ci_env_radial_rms', 'rms_x', 'rms_y',
                      'radial_p95', 'estimator', 'ci_status', 'status', 'windows',
                      'nonstationarity', 'is_segment', 'segment')} for uid in units},
        long_move={k: stats.get('long_move', {}).get(k) for k in
                   ('run', 'detected', 'separated', 'status', 'episode_count', 'mask_spans',
                    'segments', 'withheld_reason')},
        segment_pairs=seg_pairs, off_consistency=off_check, windows_30s=windows_30s,
        window_note=("bounded 30 s window slopes/scatter on accepted primary positions; used "
                     "because the engine withheld long-run fits (conservative discontinuity "
                     "policy); this is a diagnostic, not a global fit"),
        quality=quality, plots=plot_paths,
        annotation_fallback_created=created, annotation_fallback_warnings=ann_warnings,
        limits=LONG_LIMITS)
    dump(output / 'results.json', results)
    _write_long_report(output, units, seg_pairs, off_check, quality, versions, plot_paths,
                       stats.get('long_move'), windows_30s)
    print(f'long stage complete: {len(rows)} rows, {len(units)} units, '
          f'{len(seg_pairs)} segment pairs -> {output}', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=None)
    parser.add_argument('--output', type=Path, default=None)
    parser.add_argument('--stage', choices=('on', 'pair', 'full', 'long'), default='full',
                        help="'on': ON only; 'pair': ON+OFF; 'full': all three short runs "
                             "(default); 'long': the 5-min ON + fresh 30 s OFF (separate output)")
    args = parser.parse_args()
    root = (args.root or _ROOT).resolve()
    output = (args.output or (LONG_OUTPUT if args.stage == 'long' else _OUTPUT)).resolve()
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
    if args.stage == 'long':
        _run_long_stage(root, output, versions, d9, measure, analyse, dump, export_csv)
        return
    d9.OCT9_LABELS['tracking-D-origspd-ON'] = ('ON', 'initial')
    d9.OCT9_LABELS['tracking-D-origspd-off'] = ('OFF', 'initial')
    d9.OCT9_LABELS['tracking-D-origspd-on2'] = ('ON', 'initial')
    scoped = [RUN_ON, RUN_OFF] + ([RUN_ON2] if args.stage == 'full' else [])
    manifest, runs = d9._extend_with_scoped_runs(root, output, scoped)
    dump(output / 'audit.json', {
        'scope': 'explicit restored-speed trial runs only; nothing else ingested',
        'epoch_provenance': EPOCH_PROVENANCE, 'runs': runs, 'frames': len(manifest),
        'sources': 'read-only FITS + logs under ' + str(root)})
    print(f'original-speed scope: {len(manifest)} frames in {len(runs)} runs', flush=True)
    common = {'do_coadds': False, 'ts_enabled': False, 'do_annotations': True}
    passes = {'on': [F_ON], 'pair': [F_ON, F_OFF], 'full': [F_ON, F_OFF, F_ON2]}[args.stage]
    session = {'context': dict(
        target='Vega (per user trial statement for this sequence)',
        camera=('SVBONY SV705C / IMX585, 2.9 um, 3856x2180 RAW GRBG, 1x1; 50 ms / gain 100 / '
                'offset 54 audited from the actual headers and logs'),
        platform=('restored-speed trial; rate restored to 191100 per user trial statement (not '
                  'read from firmware); both ONs share one OFF reference'),
        interventions=['rate restored to 191100 (user statement); no additional reset/camera move '
                       'confirmed'],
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
        dump(output / 'on_early.json', {
            'note': 'early ON-only snapshot; superseded by results.json/report.md',
            'epoch_provenance': EPOCH_PROVENANCE,
            'unit': {k: u.get(k) for k in
                     ('id', 'state', 'exposure_ms', 'n', 'span', 'vx', 'vy', 'speed', 'ci_vx',
                      'ci_vy', 'ci_speed', 'ci_env_vx', 'ci_env_vy', 'ci_env_speed',
                      'radial_rms', 'ci_radial_rms', 'ci_env_radial_rms', 'estimator',
                      'ci_status', 'bootstrap')},
            'limits': TRIAL_LIMITS})
        print(f'early ON snapshot -> {output / "on_early.json"}', flush=True)
        return
    pair1 = d9._pair_block(dict(group='origspd-ON-vs-shared-OFF', on=RUN_ON, off=RUN_OFF,
                                note='primary ON against the shared new OFF'), units, output)
    pair2 = None
    if 'vx' in (units.get(RUN_ON2) or {}):
        pair2 = d9._pair_block(dict(group='origspd-ON2-vs-shared-OFF', on=RUN_ON2, off=RUN_OFF,
                                    note=('second ON against the SAME OFF; conditional - ON2 '
                                          'context unconfirmed')), units, output)
        if isinstance(pair2, dict):
            pair2['conditional_not_fresh'] = False
            pair2['shared_reference'] = True
            pair2['shared_reference_with'] = pair1.get('group')
    for b in (pair1, pair2):
        if isinstance(b, dict):
            b['epoch_provenance'] = EPOCH_PROVENANCE
            _apply_shared_reference(b, RUN_OFF)
    contrast = _shared_off_contrast(output, units)
    dump(output / 'pair.json', dict(primary=pair1, on2_shared=pair2))
    dump(output / 'restoration_contrast.json', contrast)
    included = [r for r in (RUN_ON, RUN_OFF, RUN_ON2) if r in units]
    created, ann_warnings = d9._ensure_annotations(root, output, rows, included, diagnostics)
    quality = d9._quality(rows)
    plot_paths = []
    for rel in (stats.get('plot_map') or {}):
        plot_paths.append(rel)
    for rel in ((diagnostics.get('annotations') or {}).get('images') or []):
        plot_paths.append(str(Path('measure') / rel))
    plot_paths.extend(created)
    plot_paths = sorted(dict.fromkeys(plot_paths))
    results = dict(
        session='2026-10-09 restored-speed (191100) trial',
        generated_utc=datetime.now(timezone.utc).isoformat(),
        versions=versions, scope=included, epoch_provenance=EPOCH_PROVENANCE,
        confirmation_scope=CONFIRMATION_SCOPE,
        coordinate_convention='zero-based native px, X right, Y down, TOP-DOWN, no flip; px/s',
        nominal_arcsec_per_pixel=0.4984732818,
        units={uid: {k: units[uid].get(k) for k in
                     ('id', 'state', 'exposure_ms', 'n', 'span', 'midtime', 'vx', 'vy', 'speed',
                      'ci_vx', 'ci_vy', 'ci_speed', 'ci_env_vx', 'ci_env_vy', 'ci_env_speed',
                      'radial_rms', 'ci_radial_rms', 'ci_env_radial_rms', 'rms_x', 'rms_y',
                      'radial_p95', 'estimator', 'ci_status')} for uid in units},
        pairs=dict(primary=pair1, on2_shared=pair2), restoration_contrast=contrast,
        quality=quality, plots=plot_paths,
        annotation_fallback_created=created, annotation_fallback_warnings=ann_warnings,
        cross_context_scalars=dict(prior_175812_postreset=PRIOR_175812_POSTRESET,
                                   pre_reset_endpoint=PRE_RESET_ENDPOINT,
                                   note='scalar-only cross-context comparison'),
        limits=TRIAL_LIMITS)
    dump(output / 'results.json', results)
    _write_report(output, units, pair1, pair2, contrast, quality, versions, plot_paths)
    print(f'original-speed trial complete: {len(rows)} rows, pair1 {pair1.get("status")}, '
          f'contrast {contrast.get("status")} -> {output}', flush=True)


if __name__ == '__main__':
    main()
