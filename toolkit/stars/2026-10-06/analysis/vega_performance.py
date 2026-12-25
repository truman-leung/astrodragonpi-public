"""Timestamp pairing and conditional physical-speed inference, preserving shared OFF draws."""
from pathlib import Path
import numpy as np

TAGS=('', '_half', '_double')

def quantities(o,t):
    o=np.asarray(o); t=np.asarray(t)
    p=t-o; on=np.linalg.norm(o,axis=-1); tn=np.linalg.norm(t,axis=-1)
    pp=np.sum(p*p,axis=-1)
    with np.errstate(divide='ignore',invalid='ignore'):
        f=-np.sum(o*p,axis=-1)/pp
        r=o+f[...,None]*p
        u=o/on[...,None]; perp=np.stack([-u[...,1],u[...,0]],axis=-1)
        up=p/np.sqrt(pp)[...,None]
        return dict(P=p,reduction=100*(1-tn/on),T_parallel=np.sum(t*u,axis=-1),T_perp=np.sum(t*perp,axis=-1),f=f,R=r,R_norm=np.linalg.norm(r,axis=-1),speed_benefit=tn-np.linalg.norm(r,axis=-1),remaining_fraction=np.linalg.norm(r,axis=-1)/tn,invariant_perpendicular_P=np.sum(t*np.stack([-up[...,1],up[...,0]],axis=-1),axis=-1))

def envelope(samples):
    cis=np.array([np.nanpercentile(a,[2.5,97.5],axis=0) for a in samples])
    return np.stack((np.min(cis[:,0],axis=0),np.max(cis[:,1],axis=0))).tolist()

def load_draws(unit,output):
    path=Path(unit['bootstrap_file'])
    if not path.is_absolute(): path=output/path
    with np.load(path) as a:
        return {tag:np.column_stack((a['vx'+tag],a['vy'+tag])) for tag in TAGS}

def basic_vector(u):
    # Sparse method checks use paired-row deltas, not a sampling-noise offset.
    return np.array([u.get('systematic_adjusted_vx',u['vx']),
                     u.get('systematic_adjusted_vy',u['vy'])])

def plain(q): return {k:np.asarray(v).tolist() for k,v in q.items()}

def pair(units,runs,output,registration):
    metadata={r['run']:r for r in runs}
    off=[u for u in units if metadata[u['run']]['state']=='OFF' and 'vx' in u]
    transforms=registration.get('native_to_common',{})
    confirmed=registration.get('user_confirmed_unchanged_orientation_and_optics',False)
    draws={u['id']:load_draws(u,output) for u in units if 'vx' in u}
    result=[]
    for t in units:
        if metadata[t['run']]['state']!='ON': continue
        mt=metadata[t['run']]
        if 'vx' not in t:
            midpoint=mt['midtime']
            candidates=sorted(off,key=lambda o:(metadata[o['run']]['stage']!=mt['stage'],
                metadata[o['run']]['log_fields']['Exposure']!=mt['log_fields']['Exposure'],
                abs(midpoint-o['midtime']),o['midtime']))
            o=candidates[0]
            result.append(dict(on=t['id'],off=o['id'],midtime_gap_seconds=abs(midpoint-o['midtime']),
                vector_valid=False,scalar_valid=False,independent_registration=False,
                basis='No measurable ON trajectory',conditional='Rate unavailable',
                candidate_order=[c['id'] for c in candidates],
                withheld_reason=t.get('note','Insufficient usable source positions')))
            continue
        candidates=sorted(off,key=lambda o:(metadata[o['run']]['stage']!=mt['stage'],metadata[o['run']]['log_fields']['Exposure']!=mt['log_fields']['Exposure'],abs(t['midtime']-o['midtime']),o['midtime']))
        same=[o for o in candidates if metadata[o['run']]['stage']==mt['stage']]
        candidates=same or candidates
        chosen=None
        for o in candidates:
            at=transforms.get(t['id'],transforms.get(t['run']))
            ao=transforms.get(o['id'],transforms.get(o['run']))
            measured=bool(at and ao and at.get('basis')==ao.get('basis') and min(at.get('matches',0),ao.get('matches',0))>=3 and at.get('parity_tested') and ao.get('parity_tested'))
            if measured or confirmed: chosen=(o,at,ao,measured); break
        if chosen is None: chosen=(candidates[0],None,None,False)
        o,at,ao,measured=chosen
        valid=measured or confirmed
        row=dict(on=t['id'],off=o['id'],midtime_gap_seconds=abs(t['midtime']-o['midtime']),same_stage=metadata[o['run']]['stage']==mt['stage'],same_exposure=metadata[o['run']]['log_fields']['Exposure']==mt['log_fields']['Exposure'],basis=at['basis'] if measured else 'User-confirmed unchanged native camera orientation/optics; conditional identity',vector_valid=valid,independent_registration=measured,scalar_valid=valid,conditional='Unquantified registration systematic and assumption of repeatable platform response' if not measured else '',candidate_order=[c['id'] for c in candidates])
        if 'long' in t['run']: row['conditional']+='; longer OFF extrapolation and post-repointing field overlap'
        if not valid:
            row['withheld_reason']='No measured transform or user-confirmed orientation/scale basis'; result.append(row); continue
        ov=basic_vector(o);tv=basic_vector(t)
        if measured:
            ov=np.asarray(ao['matrix'])@ov;tv=np.asarray(at['matrix'])@tv
            if 'matrix_draws' not in ao or 'matrix_draws' not in at: raise ValueError('Measured registration lacks uncertainty draws')
        central=quantities(ov,tv); boots=[]
        for tag in TAGS:
            od=draws[o['id']][tag];td=draws[t['id']][tag]
            n=min(len(od),len(td));od=od[:n];td=td[:n]
            if measured:
                od=np.einsum('nij,nj->ni',np.asarray(ao['matrix_draws'])[:n],od)
                td=np.einsum('nij,nj->ni',np.asarray(at['matrix_draws'])[:n],td)
            boots.append(quantities(od,td))
        intervals={k:envelope([b[k] for b in boots]) for k in central}
        row.update(O=ov.tolist(),T=tv.tolist(),metrics=plain(central),intervals=intervals,reduction=float(central['reduction']),ci_reduction=intervals['reduction'],speed_ratio=t['speed']/o['speed'],ci_speed_ratio=[1-intervals['reduction'][1]/100,1-intervals['reduction'][0]/100],orthogonality_check=float(np.dot(central['R'],central['P'])))
        p_ci=np.asarray(intervals['P']);o_ci=np.array([o.get('ci_env_vx',o['ci_vx']),o.get('ci_env_vy',o['ci_vy'])]).T
        row['poorly_constrained_P']=bool(np.all((p_ci[0]<=0)&(p_ci[1]>=0)))
        row['poorly_constrained_OFF']=bool(np.all((o_ci[0]<=0)&(o_ci[1]>=0)))
        row['uncertainty_note']='2000 joint X/Y elapsed-time block residual draws per unique run; shared OFF draw reused; envelope of half/base/double block-duration percentile intervals. No fabricated registration error assigned to user confirmation.'
        row['weak_bootstrap']=bool(t.get('bootstrap',{}).get('weak',False) or o.get('bootstrap',{}).get('weak',False))
        method_results=[]
        om=o.get('method_sensitivity',{}).get('methods',{});tm=t.get('method_sensitivity',{}).get('methods',{})
        for name in sorted(set(om)&set(tm)):
            if 'vx' not in om[name] or 'vx' not in tm[name]: continue
            a=basic_vector(om[name]);b=basic_vector(tm[name])
            if measured: a=np.asarray(ao['matrix'])@a;b=np.asarray(at['matrix'])@b
            method_results.append(dict(method=name,**plain(quantities(a,b))))
        row['centroid_method_sensitivity']=method_results
        # A separate OFF is a sensitivity check, not a pooled extra observation.
        alternatives=[]
        for alt in candidates:
            if alt['id']==o['id']: continue
            if metadata[alt['run']]['log_fields']['Exposure']!=mt['log_fields']['Exposure']: continue
            if confirmed:
                q=quantities(basic_vector(alt),basic_vector(t))
                qb=[quantities(draws[alt['id']][tag],draws[t['id']][tag]) for tag in TAGS]
                alternatives.append(dict(off=alt['id'],midtime_gap_seconds=abs(t['midtime']-alt['midtime']),metrics=plain(q),intervals={k:envelope([b[k] for b in qb]) for k in q}))
        row['alternate_OFF_sensitivity']=alternatives
        row['speed_only_zero_residual_compatible']=bool(intervals['invariant_perpendicular_P'][0]<=0<=intervals['invariant_perpendicular_P'][1])
        row['positive_speed_trial_statistically_supported']=bool(intervals['f'][0]>0 and not(intervals['f'][0]<=1<=intervals['f'][1]) and intervals['speed_benefit'][0]>0 and not row['poorly_constrained_P'] and not row['poorly_constrained_OFF'] and not row['weak_bootstrap'])
        result.append(row)
    counts={o:sum(p['off']==o for p in result) for o in {p['off'] for p in result}}
    for p in result: p['off_reference_uses']=counts[p['off']]
    return result

def off_consistency(units,output):
    by={u['id']:u for u in units if 'vx' in u}
    groups=[('initial 10 ms','tracking-off/23h40m03s','tracking-off-off/23h41m04s'),('post 1 ms','tracking-off-polaraligned/23h49m44s','tracking-off-polaraligned/23h50m18s')]
    out=[]
    for label,a,b in groups:
        u,v=by[a],by[b];ad=load_draws(u,output);bd=load_draws(v,output)
        out.append(dict(group=label,first=a,second=b,delta_second_minus_first=(basic_vector(v)-basic_vector(u)).tolist(),ci_delta=envelope([bd[tag]-ad[tag] for tag in TAGS]),midtime_gap_seconds=abs(v['midtime']-u['midtime']),basis='Conditional identity from confirmed unchanged camera orientation/optics'))
    return out
