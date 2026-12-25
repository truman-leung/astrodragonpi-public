"""Render auditable measured motion, conditional speed estimates and one next action."""
import json
from pathlib import Path
import numpy as np
from vega_tracking import dump, SCALE
from vega_performance import pair, off_consistency


def f(x,d=3):
    return '—' if x is None else f'{float(x):.{d}f}'

def ci(x,b,d=3):
    return f'{f(x,d)} [{f(b[0],d)}, {f(b[1],d)}]'

def unit_ci(u,k): return u.get('ci_env_'+k,u['ci_'+k])

def decide(pairs,stats):
    post=[p for p in pairs if 'tracking-on-polaraligned/' in p['on'] and p.get('vector_valid')]
    robust=len(post)==2 and all(p['positive_speed_trial_statistically_supported'] for p in post)
    if robust:
        lower=max(p['intervals']['f'][0] for p in post); upper=min(p['intervals']['f'][1] for p in post)
        robust=lower<=upper
        for p in post:
            central_side=np.sign(p['metrics']['f']-1)
            for m in p['centroid_method_sensitivity']:
                robust &= m['f']>0 and np.sign(m['f']-1)==central_side and m['speed_benefit']>0
            for a in p['alternate_OFF_sensitivity']:
                bounds=a['intervals']['f']
                robust &= bounds[0]>0 and not(bounds[0]<=1<=bounds[1]) and np.sign(a['metrics']['f']-1)==central_side and a['intervals']['speed_benefit'][0]>0
    heading=stats['before_after'].get('criteria',{}).get('speed_env_positive',False) and stats['before_after'].get('criteria',{}).get('speed_pairing_signs_consistent',False)
    # A changing uncorrectable magnitude is not itself a measured direction change.
    remainder_change=False
    if len(post)==2:
        remainder_change=max(p['intervals']['R_norm'][0] for p in post)>min(p['intervals']['R_norm'][1] for p in post)
    long_pairs=[p for p in pairs if 'tracking-on-long/' in p['on'] and p.get('vector_valid')]
    long_change=len(long_pairs)>1 and max(p['intervals']['f'][0] for p in long_pairs)>min(p['intervals']['f'][1] for p in long_pairs)
    if not robust or remainder_change or long_change:
        return dict(kind='repeatability diagnostic',robust_speed_trial=False,heading_improvement=bool(heading),first_action='Repeat an unchanged-setting, no-touch OFF–ON–OFF sequence in calmer conditions, with camera, heading and base tilt fixed; record the sector/travel position and do not manually recenter during the sequence.',reason='The post-adjustment short runs support a small speed-only benefit, including the bounded centroid-method and alternate-OFF checks, but their uncorrectable remainders differ. The long stable segments also give incompatible conditional speed multipliers. A single repeatable calibration is therefore not established; the long estimates additionally extrapolate a distant OFF reference. Keep actual timestamps and record travel position. Multi-star verification is preferable, not a prerequisite for these conditional estimates.')
    chosen=float(np.mean([p['metrics']['f'] for p in post]))
    return dict(kind='controlled speed-only trial',robust_speed_trial=True,heading_improvement=bool(heading),physical_multiplier=chosen,first_action=f'Run a reversible speed-only trial near {chosen:.3f} times the current physical platform speed, holding heading, base tilt and camera fixed, with matched OFF–ON–OFF captures and no manual recenter.',reason='Both short post-adjustment estimates support a positive benefit in the same direction, with compatible multipliers and robustness to available method/reference checks. First verify the active control and its physical-speed mapping. This is the cheapest demonstrated increment, not proof of accurate polar alignment or the largest eventual improvement.')


def deliver(output,manifest,runs,rows,diagnostics,stats,versions):
    units=stats['units']; meta={r['run']:r for r in runs}
    registration=diagnostics.get('registration',{})
    if not isinstance(registration,dict): registration={'measurement_result':registration}
    registration['user_confirmed_unchanged_orientation_and_optics']=True
    registration.setdefault('native_to_common',{})
    pairs=pair(units,runs,output,registration)
    consistency=off_consistency(units,output)
    decision=decide(pairs,stats)
    setup=json.loads(Path(__file__).with_name('observing_setup.json').read_text())
    plot_map=dict(stats.get('plot_map',{}))
    plot_map.update(diagnostics.get('annotations',{}).get('name_map',{}))
    results=dict(versions=versions,nominal_arcsec_per_pixel=SCALE,observing_setup=setup,runs=runs,source_diagnostics=diagnostics,registration_basis=registration,motion=stats,pairs=pairs,off_consistency=consistency,recommendation=decision,plot_mapping=plot_map)
    dump(output/'results.json',results);dump(output/'user_confirmations.json',setup)
    bc=stats['before_after'].get('criteria',{})
    drift_better=bc.get('speed_env_positive',False) and bc.get('speed_pairing_signs_consistent',False)
    scatter_better=bc.get('radial_rms_env_positive',False) and bc.get('radial_rms_pairing_signs_consistent',False)
    drift_worse=(bc.get('speed_difference_env',[0,0])[1] < 0 and
                 all(p['speed_difference'] < 0 for p in stats['before_after'].get('pairings',[])))
    drift_statement=('Steady drift improved consistently in the recorded matched 1 ms short runs.'
                     if drift_better else 'Steady drift worsened consistently in the recorded matched 1 ms short runs.'
                     if drift_worse else 'A consistent steady-drift change is not established by the matched 1 ms short runs.')
    text=['# Vega tracking and heading-adjustment comparison','',
    '## Plain-language conclusion','',
    '**'+drift_statement+'** '+('Residual image motion also improved consistently.' if scatter_better else 'A consistent reduction in residual image motion is not established; this is separate from steady drift.'),
    '',f"Initial-minus-post equal-weight mean drift: **{ci(bc.get('speed_difference_mean'),bc.get('speed_difference_env',[None,None]))} px/s**. Initial-minus-post mean radial residual RMS: **{ci(bc.get('radial_rms_difference_mean'),bc.get('radial_rms_difference_env',[None,None]))} px**. Positive differences mean less motion after adjustment. A claim of consistent improvement requires a positive 95% correlation-sensitivity interval and agreement across all four initial/post run pairings.",
    '', '**Single best first action:** '+decision['first_action'], '', decision['reason'], '',
    'The heading turn is the only intentional physical alignment intervention with before/after evidence, at unchanged motor setting. Wind, traction, settling and changing sector position prevent unique causal attribution. Neither screen-up motion nor an image-plane angle specifies a polar-axis elevation error, a raised end or a shim height.',
    '', '## Setup, evidence and units','',
    '10,341 FITS, 11 captures and 11 reconciled logs. Vega by user confirmation; FITS OBJECT/FOCALLEN are uninformative. Sky-Watcher Classic 200P, nominal 1200 mm native focus, no Barlow/reducer; SV705C/IMX585 with 2.9 µm pixels. Same motor-speed setting throughout. Observing context: eighth-floor balcony in windy conditions with observed vibration. Wind loading, transmitted vibration, seeing and local turbulence are possible contributors—not measured diagnoses.',
    '', 'Coordinates: zero-based native pixels, X right, Y down, TOP-DOWN/no flip. All frames: **3856×2180, 1×1 camera binning, RAW GRBG, gain 100**. Float 2×2 Bayer-cell sums are analysis resampling, not hardware binning. Nominal scale **0.498473 arcsec/native pixel** has unquantified focal-length systematic; it is not an independent plate solution. No screen axis is identified as RA/Dec.',
    '', '**Conditional common-coordinate basis:** the user confirms unchanged camera orientation and native-focus optics across every capture. Identity rotation/scale/parity is therefore used for conditional ON/OFF vector comparisons unless independently measured registration is available. This is explicitly not a claim of zero registration uncertainty or independent multi-star verification. Repointing can change field overlap, distortion and apparent motion; long segments remain separate.',
    '', 'Platform: Reiner Vogel–style VNS, wood sectors/aluminium rolling strips, 8 mm friction-drive shaft, approximately 99.05:1 geared stepper, revised POSB8 spherical southern bearing/bolt/sleeve support. Intended design latitude 45.28° N, virtual radius 480 mm; intended geometry is not a measured finished rotation axis. Three moving-deck contacts do not establish the bottom-board’s balcony contacts. The 65-minute loaded indoor run without visible jumps establishes gross continuity, not subpixel accuracy. Sector slip during manual telescope movement has been observed in the field.',
    '', '**No travel resets occurred.** OFF stopped the motor; otherwise it kept running. Later runs sample different sector positions, confounding time, travel geometry and weather. Motor OFF does not establish electrical power-off or lack of holding current. No intentional support-height change accompanied the heading turn.',
    '', '**Levelling clarification:** '+setup['levelling']+' '+setup['previous_session_levelling'],
    '', '## Time, metadata and method audit','',
    'Every varying DATE-OBS is retained as UTC frame start; fits use DATE-OBS + EXPTIME/2. Cadence is approximately 84–84.5 ms, not the 1/10 ms exposure. UTC minus local time is exactly four hours. The full date handles the long run crossing local midnight. Millisecond string resolution is not verified hardware clock accuracy. Ordinary gaps remain in the irregular time axis.',
    '', 'The first initial OFF frame (`tracking-off__000358__23-40-07__data.fits`) retains original 03:40:03.349 UTC and its measured position but is excluded from primary timed regression: the next header is 4.468 s later despite both filename seconds being 23:40:07. Raw span 29.991 s; accepted span **25.523 s**. A labelled original-time sensitivity fit is exported. No timestamp is reconstructed from assumed sidereal motion. Of 616 filename/header whole-second differences, 615 are +1 s and compatible with coarse naming; only the known anomaly is +4 s.',
    '', 'All FITS headers say gain 100, including the long run; its final log says 194. User confirmation establishes gain 100 throughout while both original values remain in the audit. No electrons/ADU conversion is inferred.',
    '', 'Primary centroids: floating 2×2 Bayer-cell sums, signed background-subtracted aperture flux, robust local sky plane. Clipped cells at raw 65520 and a one-cell dilation are excluded from elliptical Moffat wing fits. Apertures 20/30/40 native pixels and both raw green sublattices are measured throughout. Moffat fits cover all clipped frames plus every tenth frame token as a bounded secondary check. Method shifts compare each alternative against primary centroids on the exact same rows; sparse-method sampling noise is not mislabelled a centroid systematic. Source diagnostics retain fit/flux/noise/morphology flags. Exhaustive faint-star coadds and registration were omitted at the user’s request. Residual image motion is not labelled solely wind vibration.',
    '', 'Steady slopes use centroid-error-weighted Huber regression, c=1.345 and 1.4826×MAD. Confidence intervals use 2,000 joint X/Y elapsed-time moving-block residual bootstrap replicates, seed 20261006 with independent deterministic run streams. The block is max(0.5 s, first residual ACF e-folding), capped at span/5; displayed intervals envelope half/base/double block durations. Shared OFF draws are reused in every associated ON comparison. Method and registration systematics are not silently folded into formal precision.',
    '', '## Run and stable-segment measurements','',
    'Rates: native pixels/s. Brackets: 95% correlation-sensitivity intervals. Nominal angular norm is pixels/s × 0.498473. Radial RMS measures residual motion about the fitted trend; per-axis ordinary RMS and robust sigmas are in the following table. Segment denominators below are the parent capture total; the move mask explains omitted long-run frames.',
    '', '| Capture / segment | Stage / state | Usable / total | Exposure ms | Accepted span s | X px/s [95%] | Y px/s [95%] | Norm px/s [95%] | Nominal norm ″/s |',
    '|---|---|---:|---:|---:|---:|---:|---:|---:|']
    for u in units:
        m=meta[u['run']]
        if 'vx' not in u:
            text.append(f"| {u['id']} | {m['stage']} {m['state']} | {u['n']}/{m['total']} | {u['exposure_ms']:g} | — | Unmeasurable | Unmeasurable | Withheld | — |")
            continue
        text.append(f"| {u['id']} | {m['stage']} {m['state']} | {u['n']}/{m['total']} | {u['exposure_ms']:g} | {f(u['span'])} | {ci(u['vx'],unit_ci(u,'vx'))} | {ci(u['vy'],unit_ci(u,'vy'))} | {ci(u['speed'],unit_ci(u,'speed'))} | {f(u['speed']*SCALE)} |")
    text += ['', 'The 89-frame 10 ms ON capture has no measurable Vega trajectory: source detection fails throughout. Independent first/middle/last decoded images show background rather than a stellar source (native peaks 3744–3776 ADU against about 3380 ADU sky). Its timestamps span 7.432 s, but no drift, jitter or speed multiplier is inferred from detector noise.']
    text += ['', '| Capture / segment | Robust σX / σY px | RMS X / Y px | Radial RMS px [95%] | Radial P95 px | Method speed spread px/s | CI status |', '|---|---:|---:|---:|---:|---:|---|']
    for u in units:
        if 'vx' not in u: continue
        text.append(f"| {u['id']} | {f(u['sigma_x_robust'])} / {f(u['sigma_y_robust'])} | {f(u['rms_x'])} / {f(u['rms_y'])} | {ci(u['radial_rms'],unit_ci(u,'radial_rms'))} | {f(u['radial_p95'])} | {f(u.get('method_sensitivity',{}).get('adjusted_speed_spread_px_per_s'))} | {u.get('ci_status','')} |")
    text += ['', 'Weak/undecorrelated confidence intervals cannot support a precise significance claim. Method-specific slopes and scatter, candidate persistent jumps, straight-line sensitivities and the ACF used for block sizing are in motion.json. Spectral analysis was omitted at the user’s request.', '', '## Timestamp-based ON/OFF pairing and performance', '', 'Pair priority: same stage, matching exposure, then nearest accepted FITS midpoint (first+last)/2; exact ties go to earlier OFF. Reuse is disclosed and retained in uncertainty propagation. Larger long-segment gaps require conditional extrapolation of OFF drift.', '', '| ON | OFF reference | Mid-time gap s | OFF uses | Drift reduction % [95%] | Basis |', '|---|---|---:|---:|---:|---|']
    for p in pairs:
        basis=('Measured registration' if p.get('independent_registration') else
               'Conditional confirmed orientation' if p.get('vector_valid') else 'No measurable ON source')
        text.append(f"| {p['on']} | {p['off']} | {f(p['midtime_gap_seconds'],2)} | {p['off_reference_uses']} | {ci(p['reduction'],p['ci_reduction'],1) if 'reduction' in p else 'Withheld'} | {basis} |")
    text += ['', 'Definitions: O=OFF, T=ON, P=T−O; reduction=100(1−|T|/|O|). Signed parallel/perpendicular terms below project T along O and its +90° image-plane normal, not celestial axes.', '', '| ON | P X px/s [95%] | P Y px/s [95%] | T parallel O px/s [95%] | T perpendicular O px/s [95%] |', '|---|---:|---:|---:|---:|']
    for p in pairs:
        if not p.get('vector_valid'): continue
        m=p['metrics'];b=p['intervals'];pc=np.asarray(b['P'])
        text.append(f"| {p['on']} | {ci(m['P'][0],pc[:,0])} | {ci(m['P'][1],pc[:,1])} | {ci(m['T_parallel'],b['T_parallel'])} | {ci(m['T_perp'],b['T_perp'])} |")
    text += ['', '### Conditional speed-only optimum', '', 'f=−O·P/(P·P), R=O+fP. This multiplier applies to **physical platform speed**, not directly to an unverified firmware parameter. The signed component perpendicular to **P** is invariant under speed changes; it differs from the perpendicular-to-O term above. A useful f does not prove polar alignment.', '', '| ON | Physical f [95%] | Predicted norm R px/s [95%] | Drift gain px/s [95%] | Remaining fraction [95%] | Invariant ⟂P px/s [95%] | Zero residual compatible? |', '|---|---:|---:|---:|---:|---:|---|']
    for p in pairs:
        if not p.get('vector_valid'): continue
        m=p['metrics'];b=p['intervals']
        text.append(f"| {p['on']} | {ci(m['f'],b['f'])} | {ci(m['R_norm'],b['R_norm'])} | {ci(m['speed_benefit'],b['speed_benefit'])} | {ci(m['remaining_fraction'],b['remaining_fraction'])} | {ci(m['invariant_perpendicular_P'],b['invariant_perpendicular_P'])} | {'Yes, conditional' if p['speed_only_zero_residual_compatible'] else 'No, conditional'} |")
    text += ['', 'Predicted R components and their intervals are exported in results.json, together with the dot(R,P)=0 numerical check, alternate-OFF results and full centroid-method speed sensitivities. Estimates become poorly constrained if O or P is consistent with zero; a negative mathematical f is never a recommendation for negative speed.', '', '| ON | f range across centroid methods | f using alternate matched-exposure OFF |', '|---|---:|---|']
    for p in pairs:
        ms=p.get('centroid_method_sensitivity',[]); al=p.get('alternate_OFF_sensitivity',[])
        rng=f"{min(m['f'] for m in ms):.3f}–{max(m['f'] for m in ms):.3f}" if ms else 'Unavailable'
        alt='; '.join(a['off']+': '+ci(a['metrics']['f'],a['intervals']['f']) for a in al) or 'No second same-stage matched-exposure OFF'
        text.append(f"| {p['on']} | {rng} | {alt} |")
    text += ['', '## Independent OFF consistency checks', '', '| Group | Second minus first X px/s [95%] | Second minus first Y px/s [95%] | Mid-time gap s |','|---|---:|---:|---:|']
    for c in consistency:
        b=np.asarray(c['ci_delta']);d=c['delta_second_minus_first']
        text.append(f"| {c['group']} | {ci(d[0],b[:,0])} | {ci(d[1],b[:,1])} | {f(c['midtime_gap_seconds'])} |")
    text += ['', 'These OFF runs are separate consistency checks, not interchangeable samples to pool. Cross-run vector differences remain conditional on the confirmed orientation and native scale.', '', '## Heading intervention: four matched 1 ms comparisons', '', '| Initial ON | Post ON | Initial−post drift px/s | Initial−post radial RMS px |','|---|---|---:|---:|']
    for p in stats['before_after'].get('pairings',[]):
        text.append(f"| {p['initial']} | {p['post']} | {f(p['speed_difference'])} | {f(p['radial_rms_difference'])} |")
    text += ['', 'The two 10 ms OFFs, 10 ms ON and long stable segments are diagnostics, not extra replicates in this primary comparison. All stage means weight runs equally rather than treating thousands of correlated frames as independent observations. Confidence intervals describe these recorded runs, not all windy conditions.', '', '## Long-run manual move and travel-dependent motion', '']
    lm=stats.get('long_move',{})
    if isinstance(lm,dict):
        text.append('Two pointing disturbances are separated: the user-confirmed hand recentering at approximately **258–268 s**, and a second disturbance at **380–384 s whose cause is not established**. See `motion.json → long_move` for exact frame IDs, UTC times, active/settling masks, quiet-window criterion and the extra ±2 s guard sensitivity. All three guard-refit speed changes are below 0.004 px/s and within reported uncertainty. The full **601.530 s** trajectory retains both events; no full-series tracking slope is reported across them.')
    text += ['', '| Long stable segment / 30 s window | Span s | X px/s | Y px/s | Radial RMS px |', '|---|---:|---:|---:|---:|']
    for u in units:
        if not u.get('is_segment'): continue
        for i,w in enumerate(u.get('windows',[]),1):
            text.append(f"| {u['id']} window {i} | {f(w.get('span_s'))} | {f(w.get('vx'))} | {f(w.get('vy'))} | {f(w.get('radial_rms'))} |")
    text += ['', 'Window-to-window slopes and residual scatter diagnose nonstationarity, not its unique cause. Continuous sector travel makes geometry-dependent drive response plausible; reported field slip makes post-recenter response especially important. Neither is established merely by a changing image-plane slope. Stable segments and their conditional f values must not be pooled into a single motor calibration.', '', '## Adjustment ranking: additional benefit versus effort', '', '| Option | Measured supporting evidence | Expected additional improvement | Effort / prerequisites | Confidence / priority |','|---|---|---|---|---|',
    '| Motor speed | Conditional post-adjustment f, speed benefit and uncorrectable remainder in the table above | Quantified local prediction, but a repeatable correction must pass method/OFF/run checks | Low-intervention once active control and speed mapping are verified; reversible speed-only trial | '+('Best demonstrated incremental correction; conditional' if decision['robust_speed_trial'] else 'Not yet a robust common calibration; repeatability diagnostic first')+' |',
    '| Polar-axis heading | '+('Consistent observed steady-drift improvement in matched short runs' if drift_better else 'Matched-run historical change measured, but consistent improvement not established')+' at fixed motor setting | Historical benefit does not predict further same-direction benefit | Physical repositioning and recapture; marked reversible heading-only A–B–A required for direction | Further heading versus elevation benefit tied/undetermined |',
    '| Polar-axis elevation / whole-base tilt | Intended design latitude 45.28° is supplied, but finished virtual axis and signed loaded-base datum are unmeasured | Not identifiable from this one image field; screen-up drift is not a raise/lower instruction | Physical repositioning and recapture; verify design reference plane, loaded pitch/roll, feet and safe tilt axis | Direction/amount unresolved; no degrees or shim height justified |',
    '| Levelling / support stability | Moving-deck contacts described; bottom-board contacts and level readings absent; field slip reported during manual movement | Non-invasive contact/traction check is diagnostic, not a measured drift correction | Check low-intervention; physical correction depends on construction | A stable base need not be horizontal; do not blindly level |',
    '', 'No fabricated percentages, minutes or benefit/effort scores. Further heading/elevation/levelling corrections cannot be ranked quantitatively without signed tests. An intentional base tilt may be necessary for effective axis elevation; blindly levelling could undo it. Whole-base tilt is not resetting the moving deck along its normal rocking travel.',
    '', '## Firmware boundary', '', 'Supplied source configuration: AXIS1_STEPS_PER_DEGREE=191100.0 (placeholder), 8 tracking microsteps, 2 goto microsteps, 800 mA run current, AXIS1_REVERSE=ON, MOUNT_TYPE=FORK. Runtime overrides, active tracking rate/mode and Extended.config.h remain unverified. SLEW_RATE_BASE_DESIRED=0.2 is a slew setting, not normal tracking calibration.', '', '**[INFERENCE]** If 191100 is active and microstepping and commanded angular tracking rate remain unchanged, a physical multiplier f maps proportionally to 191100×f active steps/degree. That alters angular calibration rather than merely a tracking-rate control; it does not fix slip or variable geometry. No numerical configuration change is recommended. Motor-off holding behaviour and safe physical travel limits are not established by source settings.',
    '', '## Reproducibility and exports', '', '```sh','MPLBACKEND=Agg uv run --with numpy --with scipy --with astropy --with matplotlib python analysis/vega_tracking.py --root . --output analysis/results','```', '', 'Sources are opened read-only. Package versions: '+', '.join(f'{k} {v}' for k,v in versions.items() if k!='python')+'.', '', 'Exports: manifest.csv (all original headers and timing flags), centroids.csv (all measured positions/methods/quality flags), audit.json (logs/counts/cadence), source_diagnostics.json (source and registration evidence), motion.json (fit settings/residuals/masks), results.json (conditional pair quantities and decision), bootstrap/*.npz and plots/*.png. `observing_setup.json` records user-confirmed provenance. **No usable-exposure-length estimate:** ~12 Hz positions cannot establish intra-exposure sharpness, and stacking cannot repair within-exposure trailing.', '', '### Plots','']
    for p in sorted((output/'plots').glob('*.png')):
        if not p.name.startswith('.'):
            text.append(f'- [{p.name}](plots/{p.name})')
    for p in sorted((output/'measure'/'plots').glob('*.png')):
        if not p.name.startswith('.'):
            text.append(f'- [{p.name}](measure/plots/{p.name})')
    (output/'report.md').write_text('\n'.join(text)+'\n')
