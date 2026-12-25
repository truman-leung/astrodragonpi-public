"""Compare completed October 5 and 6 measurements without inferring a levelling intervention."""
import json
from pathlib import Path
from vega_report import f, ci, unit_ci
from vega_tracking import dump


def main():
    repo=Path(__file__).resolve().parents[1]
    paths={
        'October 5, 500 ms':repo.parent.parent/'nebula/2026-10-05/analysis/results/results.json',
        'October 5, 24 ms':repo.parent/'2026-10-05/analysis/results/results.json',
        'October 6':repo/'analysis/results/results.json',
    }
    datasets={label:json.loads(path.read_text()) for label,path in paths.items()}
    selected=[]
    for label,result in datasets.items():
        for u in result['motion']['units']:
            if 'vx' not in u: continue
            if label=='October 6' and u['id'] not in ('tracking-on/23h43m09s','tracking-on/23h45m32s','tracking-on-polaraligned/23h48m15s','tracking-on-polaraligned/23h49m00s'): continue
            p=next((p for p in result['pairs'] if p['on']==u['id'] and 'metrics' in p),None)
            if not p: continue
            selected.append(dict(session=label,id=u['id'],speed=u['speed'],speed_ci=unit_ci(u,'speed'),
                                 radial_rms=u['radial_rms'],radial_rms_ci=unit_ci(u,'radial_rms'),
                                 reduction=p['metrics']['reduction'],reduction_ci=p['intervals']['reduction'],
                                 f=p['metrics']['f'],f_ci=p['intervals']['f'],
                                 speed_only_remainder=p['metrics']['R_norm'],remainder_ci=p['intervals']['R_norm'],
                                 speed_only_benefit=p['metrics']['speed_benefit'],remaining_fraction=p['metrics']['remaining_fraction'],
                                 n=u['n'],span=u['span']))
    target=repo/'analysis/results'
    alignment_path=target/'alignment_trial.json'
    alignment=json.loads(alignment_path.read_text()) if alignment_path.exists() else None
    theory=[]
    if alignment:
        h=alignment['headline']
        bounds=alignment['bootstrap']['stage_mean_model']['k_star']['envelope_95']
        theory=['', '## Theoretical direction and amount of a heading correction', '',
                '**[INFERENCE — not a calibrated adjustment]** Treat the October 6 whole-platform left/right heading turn as a repeatable, isolated, locally linear intervention at unchanged effective elevation and physical drive response. Under that model, the best direction is **opposite the original turn**, not further in the same direction.',
                '', f"From the recorded post-turn heading, the stage-mean model gives **{abs(h['k_star']):.2f} times the original turn in reverse**. One unit completely undoes the original turn; the model optimum goes another **{h['overshoot_units']:.2f} original-turn units beyond the original heading**. This is not {abs(h['k_star']):.2f} degrees and not merely a {100*h['overshoot_units']:.0f}% undo.",
                '', '`P=T−O; D=P_post−P_initial; T(k)=T_post+kD; k*=−dot(T_post,D)/dot(D,D)`. Here k=0 is the recorded post-turn heading and k=−1 is the earlier heading. OFF subtraction removes the measured stage-to-stage OFF change before treating the remaining difference as an intervention response.',
                '', f"Conditional k*: **{ci(h['k_star'],bounds)}**, with model-predicted remaining mean-vector drift **{f(h['r_star_norm'])} px/s**. This bootstrap envelope quantifies sampling uncertainty inside the assumed model, **not** the uncertainty that the physical model or causal attribution is correct.",
                '', f"The ON-only model gives {abs(h['naive_k_star']):.2f} reverse-turn units; individual corrected before/after pairings give roughly 1.13–1.66. The reversal direction agrees across these models, but the amount is sensitive. The numerical optimum extrapolates beyond the measured heading interval; it has not been physically tested.",
                '', '**What cannot be specified:** compass east/west, clockwise/counterclockwise from an unstated viewpoint, an angle in degrees, north/south elevation correction, or a shim height. Degrees require the original signed heading angle or a repeatable signed drift-per-degree calibration. Elevation needs its own signed calibration or a verified axis solution; a support-height change also needs the support lever arm.',
                '', 'Manual telescope recentering and normal moving-deck travel are not the heading calibration step. They change pointing/tracking phase and can change loading/contact; they do not by themselves measure the direction of the platform’s polar axis. One-star motion also leaves an unobserved rotation component along the line of sight, so the full axis is not uniquely recovered.',
                '', '**Do not execute a blind 1.7-unit reversal on the strength of this fit.** It is a theoretical candidate for a marked, reversible test once the response is shown repeatable—not a proven correction. The practical next test below remains unchanged.',
                '', '[Full conditional model, shared-OFF bootstrap and four-pair sensitivity](alignment_trial.md)']
    dump(target/'oct05_oct06_comparison.json',dict(runs=selected,conditional_heading_model=alignment,
         conclusions=dict(levelling_causality='Not identifiable: no controlled between-night levelling intervention',
                          october5_speed_correction='Both conditional f intervals include 1; almost all drift remains at the scalar optimum',
                          heading='October6 post-turn drift worsened in every matched comparison; not a uniquely attributed causal effect',
                          scatter='Observed smaller in October5 ON captures, but exposure/gain and conditions differ',
                          next_test='Fixed-setting, no-touch OFF–ON–OFF with loaded design-datum slopes and sector position recorded'),
         source_results={k:str(v) for k,v in paths.items()}))
    text=['# October 5 versus October 6: tracking conclusions','',
          '**Near-zero level readings on October 5 did not eliminate steady drift. October 5 tracked better than the post-heading-change October 6 recordings, but was not uniformly better than the initial October 6 recordings. The data do not isolate a levelling benefit.**','',
          '## What was actually recorded','',
          '- October 5: 826 frames in four Vega captures. The earlier pair is stored in the misplaced nebula folder: 52 ON + 61 OFF, **500 ms / gain 275**. The later stars pair is 356 ON + 357 OFF, **24 ms / gain 275**. These settings come from every FITS header and agree with the logs; the earlier one-second recollection is superseded by the files.',
          '- October 6: 10,341 frames / 11 captures. Primary heading comparison uses four short **1 ms / gain 100** ON runs. Long-run segments remain separate diagnostics; the 10 ms ON run had no measurable Vega trajectory.',
          '- You attempted polar alignment and believed it correct on **both dates**. On October 5 you also checked east–west and north–south levels near zero. On October 6 you did not check those levels. Unchecked is not evidence of being unlevel. No precise level readings/reference surface, repeated motor setting across dates or matched travel position are established.','',
          '## Steady drift and residual motion','',
          'Intervals are 95% correlation-sensitive bootstrap envelopes for each recording, not a population of nights. Drift and radial residual RMS answer different questions. Pixel-speed comparisons across nights presume unchanged scale; the within-pair percentage is less sensitive to a common pixel-scale change.','',
          '| Capture | ON drift px/s [95%] | Detrended radial RMS px | Drift removed versus paired OFF |',
          '|---|---:|---:|---:|']
    for s in selected:
        text.append(f"| {s['session']} / {s['id'].split('/')[-1]} | {ci(s['speed'],s['speed_ci'])} | {f(s['radial_rms'],2)} | {ci(s['reduction'],s['reduction_ci'],1)}% |")
    text += ['', '**Interpretation:** the lowest short-run drift was October 6 at 23:45:32, before the heading turn, despite levelling not being checked that night. That rules out a simple conclusion that the level-checked October 5 setup was always superior. Both October 5 ON runs drifted less than either post-turn October 6 ON run, but the dates were not a controlled experiment.',
             '', 'October 5 ON residual RMS was about 4–5 pixels, versus about 9–10 pixels in the matched October 6 ON runs. This is an observed image-motion difference, not proof of a levelling or wind effect: integration times, gain, saturation, conditions and platform position differ. Longer integration averages some faster motion; these data do not measure an intra-exposure sharpness limit.',
             '', '## Motor speed is not the main October 5 correction', '',
             'Speed calculations retain the common-coordinate and repeatability conditions. Bounded background-star checks support approximately unchanged orientation/scale within both October 5 ON/OFF pairs, but full registration covariance is not propagated.', '',
             '| October 5 pair | Conditional physical multiplier f [95%] | Best speed-only remainder px/s [95%] | Predicted benefit px/s |',
             '|---|---:|---:|---:|']
    for s in selected:
        if not s['session'].startswith('October 5'): continue
        text.append(f"| {s['session']} | {ci(s['f'],s['f_ci'],4)} | {ci(s['speed_only_remainder'],s['remainder_ci'])} | {f(s['speed_only_benefit'],4)} |")
    text += ['', '**Both multiplier intervals include 1.** The current physical speed is compatible with the local scalar optimum. Approximately 99–100% of the October 5 drift remains at that optimum. A motor-rate change is therefore not demonstrated as a useful primary correction for those runs. Positive optimized-benefit percentiles alone do not establish an effect: optimization constrains that quantity to be nonnegative.',
             '', 'Most of the remaining drift is perpendicular to the inferred platform compensation vector, so changing its magnitude cannot cancel it. This supports investigating effective-axis alignment and mechanical geometry/response rather than attributing everything to wind or motor calibration. It does **not** identify a north/south raise, east/west raise, heading direction, polar-axis angle or shim thickness.',
             '', 'For October 6 after the heading turn, the short-run conditional multipliers were about 1.066 and 1.081; these would remove only about 9–16% of drift. They are not a universal motor calibration: the long-run stable segments gave varying responses, and the October 5 multipliers are near 1.',
             '', '## Independent checks and limits', '',
             '- October 5 24 ms pair: 36 raw frames per run measured independently with a different unsaturated-wing centroid and Theil–Sen slope. ON speed 2.737 px/s and OFF 22.965 px/s agree with the full fits to within 0.24%. Different sampling and estimators mean that difference is not purely a centroid systematic. Four background companions matched in independent split-coadds; a parity-preserving similarity fit had scale 1.00045, relative rotation 0.019° and 0.76 px residual, strongly preferred over reflection.',
             '- October 5 500 ms pair: nine matched unsaturated background stars. Their ON speeds span 2.376–2.418 px/s, independently supporting Vega’s 2.393 px/s. Their aligned displacement curves move together: the measured motion is not just a saturated-core centroid artefact. The bounded affine check has determinant 1.00096 and 0.83 px residual; it is not an absolute sky calibration.',
             '- All October 5 source-frame counts/settings, all four main slopes and both ON/OFF vector calculations were independently recomputed from exports. The conditional f uncertainty was independently reconstructed from the bootstrap arrays.',
             '- Vega is saturated throughout the 24 ms pair and heavily saturated in the 500 ms pair. Moffat boundary/high-residual flags are retained, not hidden. Five earlier ON and nine earlier OFF primary positions are unusable; the latter include Vega approaching/leaving the right edge. Independent wings/background stars are particularly important here.',
             '- The final 500 ms ON filename is six seconds later than its regular header timestamp. Header time is retained without reconstruction; excluding that frame changes the speed from 2.393 to 2.371 px/s, within the reported interval. A file-writing delay is plausible, not independently proven acquisition timing.',
             *theory,
             '', '## Conclusion and one next test', '',
             '**Levelling may be a useful design reference, but the evidence does not show that levelling alone fixes this platform’s residual drift.** The October 5 level-checked, polar-alignment-attempted setup still had substantial non-rate drift. October 6’s heading turn worsened the recorded steady trend, while time-varying response prevents selecting a universal correction.',
             '', '**Next test:** a fixed-setting, no-touch OFF–ON–OFF sequence with the loaded design-datum pitch/roll and sector position recorded. Keep heading, camera, motor setting and baseline tilt fixed. Use non-rocking support and avoid recentering. That separates a reproducible effective-axis error from a changing drive/contact response before any signed heading or elevation experiment. Calmer conditions improve the diagnosis; wind is not assumed to explain the steady drift.',
             '', '## Detailed evidence', '',
             '- [October 5 — 24 ms report](../../../2026-10-05/analysis/results/report.md)',
             '- [October 5 — 500 ms report](../../../../nebula/2026-10-05/analysis/results/report.md)',
             '- [October 6 report](report.md)',
             '- [Theoretical heading model](alignment_trial.md)',
             '- [Machine-readable comparison](oct05_oct06_comparison.json)']
    (target/'oct05_oct06_comparison.md').write_text('\n'.join(text)+'\n')
    print(target/'oct05_oct06_comparison.md')


if __name__=='__main__': main()
