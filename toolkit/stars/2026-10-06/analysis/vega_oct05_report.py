"""October 5 results without importing October 6's session-specific conclusions."""
from pathlib import Path
import json
import numpy as np

from vega_tracking import dump, SCALE
from vega_performance import quantities, plain, envelope, load_draws, TAGS, basic_vector
from vega_report import f, ci, unit_ci


def deliver(output, runs, rows, diagnostics, stats, versions):
    output = Path(output)
    field = 'nebula' if any('23h23m37s' in r['run'] for r in runs) else 'stars'
    exposure_ms = float(rows[0]['exposure']) * 1000
    field_label = f'{exposure_ms:g} ms Vega captures ({field} folder)'
    check_path = output.parent/'verification'/'background_star_check.json'
    independent = json.loads(check_path.read_text()) if check_path.exists() else None
    wing_path = output.parent/'verification'/'verification_results.json'
    wing_check = json.loads(wing_path.read_text()) if wing_path.exists() else None
    matrix = None
    if independent:
        matrix = np.array(independent['registration']['on_to_off_matrix'])
    elif wing_check:
        geom = wing_check['orientation']['similarity_fit']['proper_free_translation']
        angle = np.radians(geom['angle_deg'])
        matrix = geom['scale']*np.array([[np.cos(angle),-np.sin(angle)],[np.sin(angle),np.cos(angle)]])
    meta = {r['run']: r for r in runs}
    fitted = [u for u in stats['units'] if 'vx' in u]
    on = [u for u in fitted if meta[u['run']]['state'] == 'ON']
    off = [u for u in fitted if meta[u['run']]['state'] == 'OFF']
    pairs = []
    for t in on:
        candidates = sorted(off, key=lambda o: (
            meta[o['run']]['log_fields']['Exposure'] != meta[t['run']]['log_fields']['Exposure'],
            abs(o['midtime'] - t['midtime']), o['midtime']))
        if not candidates:
            continue
        o = candidates[0]
        od, td = load_draws(o, output), load_draws(t, output)
        q = quantities(basic_vector(o), basic_vector(t))
        draws = [quantities(od[tag], td[tag]) for tag in TAGS]
        bounds = {k: envelope([b[k] for b in draws]) for k in q}
        methods = []
        om = o.get('method_sensitivity', {}).get('methods', {})
        tm = t.get('method_sensitivity', {}).get('methods', {})
        for name in sorted(set(om) & set(tm)):
            if 'vx' in om[name] and 'vx' in tm[name]:
                methods.append(dict(method=name, **plain(quantities(basic_vector(om[name]), basic_vector(tm[name])))))
        pairs.append(dict(on=t['id'], off=o['id'], midtime_gap_seconds=abs(t['midtime']-o['midtime']),
                          O=basic_vector(o).tolist(), T=basic_vector(t).tolist(),
                          metrics=plain(q), intervals=bounds,
                          centroid_method_sensitivity=methods,
                          coordinate_basis='Hypothetical identity: same camera orientation, optics and field between ON and OFF; not user-confirmed for October 5 or independently established by this pipeline',
                          vector_validated=False,
                          scalar_basis='Native pixel magnitude ratio; physical tracking-effectiveness interpretation assumes the same field and pixel scale',
                          weak_bootstrap=bool(o.get('bootstrap', {}).get('weak') or t.get('bootstrap', {}).get('weak'))))
        if matrix is not None:
            pairs[-1]['registration_point_sensitivity'] = plain(quantities(basic_vector(o), matrix@basic_vector(t)))
            pairs[-1]['bounded_registration_support'] = 'Independent background stars support near-identity linear geometry; point-transform sensitivity only, no propagated registration covariance'
    setup = dict(session='2026-10-05',
                 levelling='User recalls east-west and north-south level readings close to zero degrees; reference surface, precision and exact readings unspecified',
                 october_6_levelling='User did not check either levelling direction on October 6; focused on polar alignment. Unchecked does not mean nonlevel.',
                 target='Vega, explicitly confirmed by the user for both folders; nebula is a misplaced folder name',
                 optics='Same native-focus optics as October 6 assumed, not independently plate-solved',
                 polar_alignment='User attempted polar alignment and believed it correct on both October 5 and October 6; this is not verification of the finished axis',
                 exposure_authority='FITS EXPTIME and settings are authoritative by user instruction; the earlier one-second recollection is superseded',
                 orientation='October 6 unchanged-orientation confirmation is not extended to October 5 or between dates',
                 comparison_limits='No controlled levelling intervention; heading, motor setting, travel position and weather are not established as unchanged between dates')
    prior_path = Path(__file__).with_name('results') / 'results.json'
    comparison = []
    if prior_path.exists():
        prior = json.loads(prior_path.read_text())
        for u in prior['motion']['units']:
            if u['id'] in ('tracking-on/23h43m09s', 'tracking-on/23h45m32s',
                           'tracking-on-polaraligned/23h48m15s', 'tracking-on-polaraligned/23h49m00s') and 'vx' in u:
                p = next((p for p in prior['pairs'] if p['on'] == u['id'] and 'metrics' in p), None)
                comparison.append(dict(session='2026-10-06', id=u['id'], speed=u['speed'],
                                       speed_ci=unit_ci(u, 'speed'), radial_rms=u['radial_rms'],
                                       reduction=p['metrics']['reduction'] if p else None,
                                       exposure_ms=1, gain=100))
    result = dict(session='2026-10-05', field=field, observing_setup=setup, versions=versions, runs=runs,
                  source_diagnostics=diagnostics, motion=stats, pairs=pairs, independent_background_star_check=independent,
                  independent_wing_check=wing_check,
                  october_6_context=comparison, nominal_arcsec_per_pixel=SCALE,
                  angular_scale_basis='Conditional on the same 1200 mm native-focus optics; not a plate solution',
                  recommendation='Do not infer a levelling correction from a between-night comparison. Record the loaded design-datum pitch/roll at the next fixed-setting OFF–ON–OFF test; retain a reproducible baseline before changing one adjustment.')
    if field == 'nebula' and on:
        from vega_stats import _huber_shared, _sigma_eff
        u = on[0]
        selected = [rows[i] for i in u['indices']]
        final_frame = max(r['frame'] for r in rows if r['run'] == u['run'])
        kept = [r for r in selected if r['frame'] != final_frame]
        a = lambda key: np.array([r[key] for r in kept], dtype=float)
        times = a('time')
        fit = _huber_shared(times-(times[0]+times[-1])/2,a('x'),a('y'),_sigma_eff(a('error')))
        result['final_frame_timing_sensitivity'] = dict(
            excluded_frame=final_frame, original_speed=u['speed'],
            speed_without_final_frame=float(np.hypot(fit['ux'],fit['uy'])),
            vx=fit['ux'],vy=fit['uy'],n=len(kept),
            reason='Final ON filename is 6 s later than the regular header timestamp; no reconstructed time. File-writing delay is plausible, not proven acquisition timing.')
    dump(output/'results.json', result)
    dump(output/'user_confirmations.json', setup)
    text = ['# October 5 tracking analysis — '+field_label, '', '## Conclusion', '']
    if pairs:
        p = pairs[0]
        text.append(f"Measured native-pixel drift reduction ON versus OFF: **{ci(p['metrics']['reduction'], p['intervals']['reduction'], 1)}%**. This is a magnitude comparison, not proof of correct polar alignment. Its physical interpretation assumes the same target field and pixel scale between captures.")
    else:
        text.append('A paired rate estimate is unavailable; see the measured/unmeasurable run statuses below.')
    text += ['', 'You recall levelling east–west and north–south close to **0°** for this session, and you also attempted polar alignment and believed it correct. Polar alignment was attempted on **both dates**; on October 6 you **did not check levelling**. Neither recollection establishes the actual polar-axis direction. The level reference surface and reading precision are unknown; the moving deck is not a fixed level datum.',
             '', '**This is not a controlled test of levelling.** Differences between nights can also reflect heading, motor setting, sector position, contact/traction, conditions and measurement settings. October 6 must not be described as known to be unlevel.',
             '', '## Capture and timing audit', '',
             '| Capture | State | Frames | Exposure ms | Header gain | Accepted span s | Median cadence ms |',
             '|---|---|---:|---:|---|---:|---:|']
    for run in runs:
        rr = [x for x in rows if x['run'] == run['run']]
        gains = sorted({x.get('gain') for x in rr if x.get('gain') is not None})
        text.append(f"| {run['run']} | {run['state']} | {run['total']} | {f(float(rr[0]['exposure'])*1000,1)} | {', '.join(map(str,gains)) or run['log_fields']['Gain']} | {f(run['accepted_span'])} | {f(run['median_interval']*1000)} |")
    if 'final_frame_timing_sensitivity' in result:
        sensitivity = result['final_frame_timing_sensitivity']
        text += ['', 'The final 500 ms ON filename is six seconds later than its regular header timestamp. The header is retained without reconstruction; file-writing delay is plausible, not proven acquisition timing. Excluding this frame gives '+f(sensitivity['speed_without_final_frame'])+' px/s versus '+f(sensitivity['original_speed'])+' px/s with it, within the original uncertainty.']
    text += ['', 'Both logs specify SV705C, 3856×2180, RAW GRBG, 1×1 binning, no ROI and no capture flip. Fits use actual DATE-OBS + half exposure; neither exposure time nor frame number is the cadence. Original metadata and any timing exclusions remain in manifest.csv and audit.json. Log settings alone are not evidence of unchanged physical camera orientation.',
             '', 'All four October 5 captures target **Vega** by user confirmation, including the misplaced nebula folder. FITS exposure/settings take precedence over the earlier one-second recollection. ZIP inventories match the loose capture files; first/middle/last CRC checks agree in all four archives, which are not counted as additional takes.',
             '', '## Motion and residual image motion', '',
             'Native coordinates: X right, Y down. Intervals are 95% envelopes over half/base/double elapsed-time bootstrap block durations, 2,000 joint X/Y residual replicates. Real residual motion is retained rather than discarded as a centroid failure.', '',
             '| Run | Usable fitted positions | Fitted span s | X px/s [95%] | Y px/s [95%] | Drift px/s [95%] | Radial RMS px [95%] | Radial P95 px |',
             '|---|---:|---:|---:|---:|---:|---:|---:|']
    for u in stats['units']:
        if 'vx' not in u:
            text.append(f"| {u['id']} | {u.get('n',0)} | — | Unmeasurable | — | — | — | — |")
            continue
        text.append(f"| {u['id']} | {u['n']} | {f(u['span'])} | {ci(u['vx'],unit_ci(u,'vx'))} | {ci(u['vy'],unit_ci(u,'vy'))} | {ci(u['speed'],unit_ci(u,'speed'))} | {ci(u['radial_rms'],unit_ci(u,'radial_rms'))} | {f(u['radial_p95'])} |")
    text += ['', '| Run | Robust sigma X / Y px | Ordinary RMS X / Y px | Paired method speed spread px/s | Conditional nominal drift arcsec/s |',
             '|---|---:|---:|---:|---:|']
    for u in fitted:
        text.append(f"| {u['id']} | {f(u['sigma_x_robust'])} / {f(u['sigma_y_robust'])} | {f(u['rms_x'])} / {f(u['rms_y'])} | {f(u.get('method_sensitivity',{}).get('adjusted_speed_spread_px_per_s'))} | {f(u['speed']*SCALE)} |")
    text += ['', 'Angular units assume the nominal 1200 mm / 2.9 µm scale used for October 6, 0.498473 arcsec/native pixel; this optical continuity is not independently verified for October 5. Residual scatter is not specifically wind vibration. A single ON run at each exposure setting does not establish repeatability.',
             '', '## Source quality and systematic checks', '',
             '| Run | Measurable / total | Saturated frames | Moffat failures | Lost sources |',
             '|---|---:|---:|---:|---:|']
    for s in diagnostics.get('run_summaries', []):
        text.append(f"| {s['run']} | {s['n_usable']} / {s['n_frames']} | {s['n_saturated']} | {s['n_moffat_failed']} | {s['n_lost']} |")
    if wing_check:
        text += ['', '### Independent saturated-wing check', '',
                 'A separate implementation measured 36 evenly spaced raw frames per run using unsaturated-wing flux centroids and Theil–Sen slopes: ON **2.737 px/s**, OFF **22.965 px/s**, within 0.24% of the full measurements. Sampling and estimator differences contribute; this is not a pure method-bias estimate.',
                 '', 'Four background companions recur in both independent half-coadds of both runs. The parity-preserving similarity fit has scale **1.00045**, relative rotation **0.019°**, and **0.76 px** residual RMS; the reflected fit is much worse. This supports the conditional common-coordinate calculation without establishing absolute celestial orientation or a complete registration uncertainty.',
                 '', '[Source checks](../verification/contact_sheet_tracking-on.png) · [Field matching](../verification/orientation_evidence.png)']
    if independent:
        reg = independent['registration']
        text += ['', '### Independent unsaturated background-star check', '',
                 f"Matched **{reg['matches']} background stars** in the first ON/OFF frames; affine registration residual RMS **{f(reg['rms_native_px'])} native px**, determinant **{f(reg['determinant'],6)}**, singular scale factors **{f(reg['singular_scales'][0],6)}, {f(reg['singular_scales'][1],6)}**. This supports the same field, parity and approximately unchanged orientation/scale. Translation is not applied to velocity vectors.",
                 '', 'Independent signed-flux centroids avoid Vega’s saturated core. Per-star slopes are a bounded check, not independent repetitions of the platform experiment or a replacement for correlated uncertainty. No registration covariance has been estimated, so the speed calculation below remains conditional.',
                 '', '| State | Background star | Accepted frames | X px/s | Y px/s | Drift px/s | Radial RMS px |',
                 '|---|---:|---:|---:|---:|---:|---:|']
        for s in independent['star_fits']:
            text.append(f"| {s['state']} | {s['star']} | {s['n']} | {f(s['vx'])} | {f(s['vy'])} | {f(s['speed'])} | {f(s['radial_rms'])} |")
        text += ['', '[Independent source identities and trajectories](../verification/background_star_check.png)']
    text += ['', 'Raw pixels are decoded with signed FITS storage plus BZERO/BSCALE. Primary unsaturated centroids use floating Bayer-cell sums and signed background-subtracted flux. Saturated cores are masked and dilated before robust Moffat-wing fitting. Alternative apertures/green sublattices and bounded Moffat samples are compared on matched rows. These are method checks, not independent stars or a bound on every saturation-related bias.',
             '', '## Conditional speed calculation—not a validated setting', '',
             '**The following assumes identity orientation/scale between the October 5 ON and OFF captures.** That assumption is not promoted to user confirmation. Numbers illustrate what a speed-only change could do if the common-coordinate assumption holds; they are not a firmware recommendation.', '',
             '| ON → OFF | Midpoint gap s | Physical speed multiplier f [95%] | Remaining drift px/s [95%] | Speed-only benefit px/s [95%] | Remaining fraction |',
             '|---|---:|---:|---:|---:|---:|']
    for p in pairs:
        q, b = p['metrics'], p['intervals']
        text.append(f"| {p['on']} → {p['off']} | {f(p['midtime_gap_seconds'])} | {ci(q['f'],b['f'])} | {ci(q['R_norm'],b['R_norm'])} | {ci(q['speed_benefit'],b['speed_benefit'])} | {f(q['remaining_fraction'],3)} |")
        text += ['', f"P = T − O = ({f(q['P'][0])}, {f(q['P'][1])}) px/s; predicted R = ({f(q['R'][0])}, {f(q['R'][1])}) px/s. Parallel/perpendicular-to-O components: {ci(q['T_parallel'],b['T_parallel'])} / {ci(q['T_perp'],b['T_perp'])} px/s. Full vector intervals are exported in results.json.",
                 '', 'The component perpendicular to P cannot be removed by a scalar speed change; it is not the same as the component perpendicular to O. Unknown registration and run-to-run systematics are not folded into the numerical bootstrap interval.']
        if 'registration_point_sensitivity' in p:
            g = p['registration_point_sensitivity']
            text += ['', f"Applying the bounded background-star linear transform as a sensitivity check gives f **{f(g['f'],4)}**, remainder **{f(g['R_norm'])} px/s**. The identity-basis bootstrap interval does not include a fitted registration covariance."]
        text += ['', '| Matched-row method check | Conditional f | Remaining drift px/s |', '|---|---:|---:|']
        for m in p['centroid_method_sensitivity']:
            text.append(f"| {m['method']} | {f(m['f'])} | {f(m['R_norm'])} |")
    text += ['', '## Comparison with October 6', '',
             '| Date / ON run | Exposure ms / gain | Drift px/s | Radial RMS px | ON/OFF drift reduction % |',
             '|---|---|---:|---:|---:|']
    for u in on:
        p = next((p for p in pairs if p['on']==u['id']), None)
        text.append(f"| October 5 / {u['id']} | {exposure_ms:g} / 275 | {f(u['speed'])} | {f(u['radial_rms'])} | {f(p['metrics']['reduction'],1) if p else '—'} |")
    for u in comparison:
        text.append(f"| October 6 / {u['id']} | 1 / 100 | {f(u['speed'])} | {f(u['radial_rms'])} | {f(u['reduction'],1)} |")
    text += ['', 'Compare magnitudes, not X/Y directions across nights: cross-session orientation has not been registered. Physical comparisons in pixels require unchanged scale/field. The within-session ON/OFF ratio is less sensitive to a common scale change. October 5 used 24 or 500 ms at gain 275, versus 1 ms/gain 100 for the matched October 6 runs. These settings change saturation, centroid noise and temporal averaging, so RMS differences are not a clean measurement of mechanical improvement.',
             '', '## Adjustment priorities', '',
             '| Option | Evidence and limitation | Priority / effort |', '|---|---|---|',
             '| Motor speed | Conditional calculation above; only one ON/OFF pair and orientation/repeatability assumptions remain | Reversible low-intervention trial only after those assumptions are checked |',
             '| Heading | No heading-only comparison on October 5; October 6 heading intervention worsened recorded drift but does not identify a correction direction here | Direction unresolved; marked one-variable A–B–A would be needed |',
             '| North–south whole-base tilt | Near-zero reading is recalled, not a measured finished polar-axis elevation | No signed raise/lower instruction from this field |',
             '| East–west level / support stability | Near-zero reading recalled; reference datum and support stability not measured | Record datum slopes and check stable contacts before disturbing alignment |',
             '', '**Single next test:** repeat a fixed-setting, no-touch OFF–ON–OFF capture while recording loaded design-datum pitch/roll and sector position. Preserve heading, camera and baseline tilt. This establishes whether the observed response repeats before attributing it to levelling or choosing a correction.',
             '', '## Reproduction and exports', '', '```sh',
             f'MPLBACKEND=Agg uv run --offline --with numpy==2.5.3 --with scipy==1.18.1 --with astropy==8.0.1 --with matplotlib==3.11.2 python analysis/vega_oct05.py --field {field}', '```',
             '', 'Run from the October 6 repository. Sources are read-only. manifest.csv/audit.json preserve metadata; centroids.csv preserves positions and quality flags; motion.json/bootstrap contain fits and uncertainty; results.json contains pair arithmetic and provenance. Package versions are recorded in environment.json. No intra-exposure sharpness guarantee or numerical firmware change follows from these measurements.',
             '', '## Plots', '']
    for folder in (output/'plots', output/'measure'/'plots'):
        for path in sorted(folder.glob('*.png')):
            if not path.name.startswith('.'):
                text.append(f'- [{path.name}]({path.relative_to(output)})')
    (output/'report.md').write_text('\n'.join(text)+'\n')
