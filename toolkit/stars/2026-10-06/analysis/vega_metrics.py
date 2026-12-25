"""Deterministic measured endpoints; these are not optimisation targets for masking data."""
import json
import math
from pathlib import Path

r=json.loads(Path('analysis/results/results.json').read_text())
u=[u for u in r['motion']['units'] if u['run'].startswith('tracking-on-polaraligned/') and 'vx' in u]
p=[p for p in r['pairs'] if p['on'].startswith('tracking-on-polaraligned/') and p.get('vector_valid')]
assert len(u)==2 and len(p)==2, 'Both post-adjustment short runs are required'
metrics={
    'post_short_drift_px_s':sum(x['speed'] for x in u)/2,
    'post_short_radial_rms_px':sum(x['radial_rms'] for x in u)/2,
    'conditional_speed_optimum_residual_px_s':sum(x['metrics']['R_norm'] for x in p)/2,
    'source_frames':r['source_diagnostics']['row_count'],
    'usable_centroids':r['source_diagnostics']['usable_count'],
}
for name,value in metrics.items():
    assert math.isfinite(value),name
    print(f'METRIC {name}={value:.10g}')
