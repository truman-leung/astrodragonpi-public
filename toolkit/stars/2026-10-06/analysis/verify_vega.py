"""Independent checks of exported Vega measurements; no imports from fit/performance code."""
import csv
import json
from pathlib import Path
import numpy as np


def refit(unit,rows):
    selected=[rows[i] for i in unit['indices']]
    t=np.array([float(r['time']) for r in selected]); t0=(t[0]+t[-1])/2
    assert abs(t0-unit['midtime'])<1e-6
    e=np.maximum(.02,np.array([float(r['error']) for r in selected]))
    cols=[np.ones(len(t)),t-t0]
    for step in (unit.get('step_fit') or {}).get('steps',[]): cols.append((t>=step['time']).astype(float))
    A=np.column_stack(cols); velocities=[]
    for key in ('x','y'):
        z=np.array([float(r[key]) for r in selected]); w=1/e**2; prev=None
        for _ in range(120):
            sw=np.sqrt(w); p=np.linalg.lstsq(A*sw[:,None],z*sw,rcond=None)[0]
            residual=z-A@p
            scale=1.4826*np.median(np.abs(residual-np.median(residual)))
            scale=max(scale,1e-12)
            robust=np.minimum(1,1.345*scale/np.maximum(np.abs(residual),1e-12))
            w=robust/e**2
            if prev is not None and np.max(abs(p-prev))<1e-9: break
            prev=p
        velocities.append(float(p[1]))
    reported=np.array([unit['vx'],unit['vy']]); delta=np.array(velocities)-reported
    assert np.max(abs(delta))<.0005,(unit['id'],velocities,reported.tolist())
    return dict(id=unit['id'],independent_velocity=velocities,exported_velocity=reported.tolist(),delta=delta.tolist())


def verify(output):
    result=json.loads((output/'results.json').read_text())
    rows=list(csv.DictReader((output/'centroids.csv').open()))
    manifest=list(csv.DictReader((output/'manifest.csv').open()))
    assert len(manifest)==10341 and len({r['run'] for r in manifest})==11
    assert len(rows)==10341
    assert sum(r['usable_time']=='False' for r in manifest)==1
    assert all(r['gain_used']=='100' for r in manifest)
    bypath={r['path']:r for r in manifest}
    assert set(bypath)=={r['path'] for r in rows}
    units=result['motion']['units'];byunit={u['id']:u for u in units}
    checks=[]
    for run in ('tracking-on/23h43m09s','tracking-on-polaraligned/23h48m15s'):
        checks.append(refit(byunit[run],rows))
    max_orthogonal=0.;pairs=0
    for pair in result['pairs']:
        if not pair['vector_valid']: continue
        o=np.array(pair['O']);t=np.array(pair['T']);p=t-o
        ff=-np.dot(o,p)/np.dot(p,p);r=o+ff*p
        m=pair['metrics']
        np.testing.assert_allclose(m['P'],p,atol=1e-12)
        np.testing.assert_allclose(m['f'],ff,atol=1e-12)
        np.testing.assert_allclose(m['R'],r,atol=1e-12)
        np.testing.assert_allclose(m['R_norm'],np.linalg.norm(r),atol=1e-12)
        np.testing.assert_allclose(m['reduction'],100*(1-np.linalg.norm(t)/np.linalg.norm(o)),atol=1e-12)
        ohat=o/np.linalg.norm(o)
        np.testing.assert_allclose(m['T_parallel'],np.dot(t,ohat),atol=1e-12)
        np.testing.assert_allclose(m['T_perp'],np.dot(t,[-ohat[1],ohat[0]]),atol=1e-12)
        max_orthogonal=max(max_orthogonal,abs(np.dot(r,p))); assert abs(np.dot(r,p))<1e-10
        tu=byunit[pair['on']];ou=byunit[pair['off']]
        np.testing.assert_allclose(pair['midtime_gap_seconds'],abs(tu['midtime']-ou['midtime']))
        assert pair['candidate_order'][0]==pair['off']
        pairs+=1
    for u in units:
        if 'vx' not in u: continue
        a=np.load(output/u['bootstrap_file'])
        assert a['vx'].shape==(2000,) and np.isfinite(a['vx']).all()
        assert abs(u['midtime']-(u['time_first']+u['time_last'])/2)<1e-6
        assert abs(u['span']-(u['time_last']-u['time_first']))<1e-6
    lm=result['motion']['long_move']
    assert not any(u['id']=='tracking-on-long/23h52m32s' for u in units)
    audit=dict(status='passed',manifest_frames=len(manifest),centroid_rows=len(rows),runs=11,independent_fits=checks,recomputed_pairs=pairs,max_abs_R_dot_P=max_orthogonal,long_move_separated=lm.get('separated'),source_data_untouched='All analysis readers open FITS read-only; no full-file before/after digest comparison',visual_check='Performed separately by image reader; not asserted by this script')
    (output/'verification.json').write_text(json.dumps(audit,indent=2))
    print(json.dumps(audit,indent=2))
    return audit

if __name__=='__main__': verify(Path('analysis/results'))
