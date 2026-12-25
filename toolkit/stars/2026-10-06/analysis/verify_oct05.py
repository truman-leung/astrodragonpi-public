"""Check October 5 actual exports independently of measurement/performance implementations."""
import csv
import json
from pathlib import Path
import numpy as np
from verify_vega import refit


def verify(output, expected_frames, exposure):
    result=json.loads((output/'results.json').read_text())
    rows=list(csv.DictReader((output/'centroids.csv').open()))
    manifest=list(csv.DictReader((output/'manifest.csv').open()))
    assert len(rows)==len(manifest)==expected_frames
    assert len({r['run'] for r in manifest})==2
    assert {r['path'] for r in rows}=={r['path'] for r in manifest}
    assert all(float(r['exposure'])==exposure and float(r['gain_used'])==275 for r in manifest)
    for run in result['runs']:
        t=[float(r['time']) for r in manifest if r['run']==run['run']]
        assert len(t)==int(run['log_fields']['Frames Captured']) and np.all(np.diff(t)>0)
    units={u['id']:u for u in result['motion']['units'] if 'vx' in u}
    fits=[refit(u,rows) for u in units.values()]
    for p in result['pairs']:
        o=np.array(p['O']);t=np.array(p['T']);delta=t-o
        f=-np.dot(o,delta)/np.dot(delta,delta); rem=o+f*delta
        q=p['metrics'];hat=o/np.linalg.norm(o)
        np.testing.assert_allclose(q['P'],delta,atol=1e-12)
        np.testing.assert_allclose(q['f'],f,atol=1e-12)
        np.testing.assert_allclose(q['R'],rem,atol=1e-12)
        np.testing.assert_allclose(q['R_norm'],np.linalg.norm(rem),atol=1e-12)
        np.testing.assert_allclose(q['T_parallel'],t@hat,atol=1e-12)
        np.testing.assert_allclose(q['T_perp'],t@np.array([-hat[1],hat[0]]),atol=1e-12)
        np.testing.assert_allclose(q['reduction'],100*(1-np.linalg.norm(t)/np.linalg.norm(o)),atol=1e-12)
        assert abs(rem@delta)<1e-10
        np.testing.assert_allclose(p['midtime_gap_seconds'],abs(units[p['on']]['midtime']-units[p['off']]['midtime']))
        oc=np.load(output/units[p['off']]['bootstrap_file']);tc=np.load(output/units[p['on']]['bootstrap_file'])
        intervals=[]
        for tag in ('','_half','_double'):
            a=np.column_stack((oc['vx'+tag],oc['vy'+tag]));b=np.column_stack((tc['vx'+tag],tc['vy'+tag]))
            assert a.shape==b.shape==(2000,2) and np.isfinite(a).all() and np.isfinite(b).all()
            v=b-a; ff=-np.sum(a*v,axis=1)/np.sum(v*v,axis=1)
            intervals.append(np.percentile(ff,[2.5,97.5]))
        np.testing.assert_allclose(p['intervals']['f'],[min(x[0] for x in intervals),max(x[1] for x in intervals)],atol=1e-12)
    audit=dict(status='passed',frames=expected_frames,exposure_seconds=exposure,gain=275,independent_fits=fits,
               pair_arithmetic_and_f_interval='independently recomputed',source_modification='Read-only readers; no full-file before/after digest claim')
    (output/'verification.json').write_text(json.dumps(audit,indent=2))
    print(json.dumps(audit,indent=2))


if __name__=='__main__':
    base=Path(__file__).resolve().parents[2]
    verify(base/'2026-10-05/analysis/results',713,.024)
    verify(base.parent/'nebula/2026-10-05/analysis/results',113,.5)
