#!/usr/bin/env python3
"""Reproducible, read-only Vega FITS tracking analysis; outputs only under --output."""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
import numpy as np
from astropy.io import fits

SCALE = 206264.80624709636 * .0029 / 1200

def timestamp(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp()

def dump(path, obj):
    def clean(x):
        if isinstance(x, np.ndarray): return clean(x.tolist())
        if isinstance(x, np.generic): return clean(x.item())
        if isinstance(x, float) and not np.isfinite(x): return None
        if isinstance(x, Path): return str(x)
        if isinstance(x, dict): return {k:clean(v) for k,v in x.items()}
        if isinstance(x, (list,tuple)): return [clean(v) for v in x]
        return x
    path.write_text(json.dumps(clean(obj), indent=2, allow_nan=False))

def export_csv(path, rows):
    keys = list(dict.fromkeys(k for row in rows for k in row))
    with path.open('w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=keys)
        writer.writeheader(); writer.writerows(rows)

DEFAULT_LABELS = {
    'tracking-off': ('OFF', 'initial'),
    'tracking-off-off': ('OFF', 'initial'),
    'tracking-off-on': ('ON', 'initial'),
    'tracking-on': ('ON', 'initial'),
    'tracking-on-polaraligned': ('ON', 'post'),
    'tracking-off-polaraligned': ('OFF', 'post'),
    'tracking-on-long': ('ON', 'post'),
}
DEFAULT_ANOMALIES = {
    ('tracking-off/23h40m03s', 358): 'Ambiguous DATE-OBS: 4.468 s gap, same filename second, conflicting log start',
}
DEFAULT_GAIN_OVERRIDES = {
    'tracking-on-long/23h52m32s': (100, 'User-confirmed 100; final log contradicts with 194'),
}

def _gain_provenance(log_gain, header_gain):
    if log_gain is None:
        return 'Header only (log Gain absent)'
    try:
        agree = abs(float(log_gain) - float(header_gain)) < 1e-9
    except (TypeError, ValueError):
        return 'Header and log disagree (log Gain unparsable)'
    return 'Header and log' if agree else 'Header and log disagree (header used)'

def freeze(root, output, *, expect=(10341, 11), labels=None, anomalies=None,
           gain_overrides=None, strict_filename_check=True, audit=None):
    """Freeze a capture tree into manifest.csv + audit.json.

    ``expect`` is (frames, runs). ``labels`` maps a capture-dir label to
    (state, stage); ``anomalies`` maps (run, frame) to a timing-exclusion
    reason; ``gain_overrides`` maps a run to (gain_used, provenance); when
    ``strict_filename_check`` is false, coarse filename/header disagreements
    are recorded instead of raising; ``audit`` extra keys are merged into
    audit.json. Defaults reproduce the 2026-10-06 session exactly.
    """
    labels = DEFAULT_LABELS if labels is None else labels
    anomalies = DEFAULT_ANOMALIES if anomalies is None else anomalies
    gain_overrides = DEFAULT_GAIN_OVERRIDES if gain_overrides is None else gain_overrides
    manifest, runs = [], []
    # Parse every log before opening any image/header in its capture folder.
    logs = sorted(p for p in root.glob('*/*/*.txt') if 'analysis' not in p.parts)
    for log in logs:
        text = log.read_text(errors='replace')
        fields = dict(re.findall(r'^([^=\n]+?)\s*=\s*(.*?)\s*$', text, re.M))
        fields = {k.strip(): v for k,v in fields.items()}
        run = str(log.parent.relative_to(root))
        label = run.split('/')[0]
        state, stage = labels.get(label, ('OFF', 'initial'))
        rows=[]
        for p in sorted(log.parent.glob('*.fits')):
            h=fits.getheader(p)
            date=str(h['DATE-OBS']); local=str(h['LOCALTIM'])
            token=re.search(r'__(\d+)__',p.name)
            if token is None: token=re.search(r'-(\d+)__',p.name)
            if token is None: raise ValueError(f'Unknown frame token: {p}')
            anomaly_reason=anomalies.get((run,int(token[1])))
            anomaly=anomaly_reason is not None
            start=timestamp(date); exposure=float(h['EXPTIME'])
            filename_time=re.search(r'__(\d\d-\d\d-\d\d)__data',p.name)[1].replace('-',':')
            reason=anomaly_reason or ''
            override=gain_overrides.get(run)
            gain_used,gain_provenance=(int(override[0]),override[1]) if override is not None else (h['GAIN'],_gain_provenance(fields.get('Gain'),h['GAIN']))
            row=dict(path=str(p.relative_to(root)),run=run,state=state,stage=stage,frame=int(token[1]),date_obs=date,localtim=local,time=start+exposure/2,start_time=start,exposure=exposure,usable_time=not anomaly,exclusion_reason=reason,filename_time=filename_time,filename_second_agrees=filename_time==local[11:19],utc_minus_local_hours=(start-timestamp(local))/3600,size_bytes=p.stat().st_size,width=h['NAXIS1'],height=h['NAXIS2'],bitpix=h['BITPIX'],bzero=h.get('BZERO',0),bscale=h.get('BSCALE',1),gain=h['GAIN'],gain_used=gain_used,log_gain=fields.get('Gain'),gain_provenance=gain_provenance,object=h.get('OBJECT'),bin_x=h['XBINNING'],bin_y=h['YBINNING'],bayer=h.get('BAYERPAT'),roworder=h.get('ROWORDER'),wb_r=h.get('WB-R'),wb_g=h.get('WB-G'),wb_b=h.get('WB-B'),saturation_value=65520,header_json=json.dumps(dict(h),default=str))
            clock_seconds=lambda s: sum(int(v)*w for v,w in zip(s.split(':'),(3600,60,1)))
            row['filename_minus_header_coarse_seconds']=(clock_seconds(filename_time)-clock_seconds(local[11:19])+43200)%86400-43200
            row['filename_coarse_compatible']=abs(row['filename_minus_header_coarse_seconds'])<=1
            if strict_filename_check and not row['filename_coarse_compatible'] and not anomaly:
                raise ValueError(f'Additional unresolved filename/header timing conflict: {p}')
            rows.append(row)
        rows.sort(key=lambda r:r['frame'])
        t=np.array([r['time'] for r in rows]); dt=np.diff(t)
        if len(rows)!=int(fields['Frames Captured']): raise ValueError(f'Log count mismatch {run}')
        if np.any(dt<=0): raise ValueError(f'Nonmonotonic/duplicate times {run}')
        if not all(r['utc_minus_local_hours']==4 for r in rows): raise ValueError(f'UTC offset mismatch {run}')
        if not all(b['frame']==a['frame']+1 for a,b in zip(rows,rows[1:])): raise ValueError(f'Counter gap {run}')
        good=[r for r in rows if r['usable_time']]
        log_start=datetime.strptime(fields['Capture Started'],'%Y/%m/%d at %H:%M:%S').isoformat()
        log_end=datetime.strptime(fields['Capture Ended'],'%Y/%m/%d at %H:%M:%S').isoformat()
        run_entry=dict(run=run,state=state,stage=stage,log=str(log.relative_to(root)),log_fields=fields,log_sha256=hashlib.sha256(text.encode()).hexdigest(),total=len(rows),first_frame=rows[0]['frame'],last_frame=rows[-1]['frame'],raw_span=float(t[-1]-t[0]),accepted_span=good[-1]['time']-good[0]['time'],midtime=(good[-1]['time']+good[0]['time'])/2,median_interval=float(np.median(dt)),max_interval=float(dt.max()),gaps_over_1_5_cadence=[dict(before=rows[i]['path'],after=rows[i+1]['path'],seconds=float(d)) for i,d in enumerate(dt) if d>1.5*np.median(dt)],filename_disagreements=[r['path'] for r in rows if not r['filename_second_agrees']],log_start=log_start,log_end=log_end,log_start_delta_seconds=timestamp(good[0]['localtim'])-timestamp(log_start),log_end_delta_seconds=timestamp(good[-1]['localtim'])-timestamp(log_end))
        extras=[dict(name=p.name,size_bytes=p.stat().st_size) for p in sorted(log.parent.iterdir()) if p.is_file() and p.suffix.lower() not in ('.fits','.txt')]
        if extras: run_entry['extra_files']=extras
        runs.append(run_entry)
        manifest.extend(rows)
        print(f'Manifest {run}: {len(rows)} frames, accepted {runs[-1]["accepted_span"]:.3f} s',flush=True)
    if len(manifest)!=expect[0] or len(runs)!=expect[1]: raise ValueError(f'Frozen dataset differs: {len(manifest)} frames/{len(runs)} runs')
    manifest.sort(key=lambda r:(r['time'],r['path']))
    export_csv(output/'manifest.csv',manifest)
    audit_payload=dict(runs=runs,frames=len(manifest),nominal_arcsec_per_pixel=SCALE,timestamp_precision_seconds=.001,timestamp_hardware_accuracy='Unmeasured',source_integrity='Sources opened read-only; header metadata and log hashes recorded, not full image-content checksums')
    if audit: audit_payload.update(audit)
    dump(output/'audit.json',audit_payload)
    return manifest,runs

def main():
    parser=argparse.ArgumentParser(description="Historical October 6 deep-analysis reproduction only. For new captures use tracking_session.py with an explicit session JSON.")
    parser.add_argument('--root',type=Path,default=Path('.'))
    parser.add_argument('--output',type=Path,default=Path('analysis/results'))
    parser.add_argument('--manifest-only',action='store_true')
    parser.add_argument('--measure-only',action='store_true')
    parser.add_argument('--motion-only',action='store_true')
    args=parser.parse_args(); root=args.root.resolve(); output=args.output.resolve()
    if root != Path(__file__).resolve().parents[1]:
        parser.error("This CLI carries October 6 confirmations and exceptions. Use tracking_session.py for another session; dated reproduction drivers supply their own metadata.")
    output.mkdir(parents=True,exist_ok=True); (output/'plots').mkdir(exist_ok=True)
    import scipy, astropy, matplotlib, sys
    versions=dict(python=sys.version,numpy=np.__version__,scipy=scipy.__version__,astropy=astropy.__version__,matplotlib=matplotlib.__version__)
    dump(output/'environment.json',versions)
    manifest,runs=freeze(root,output)
    if args.manifest_only: return
    from vega_measure import measure
    from vega_stats import analyse
    rows,diagnostics=measure(root,output,manifest,settings={
        'do_coadds': False, 'ts_enabled': False, 'do_annotations': True})
    bypath={r['path']:r for r in manifest}
    for row in rows:
        row.update({k:bypath[row['path']][k] for k in ('usable_time','stage','state','exposure')})
    export_csv(output/'centroids.csv',rows)
    dump(output/'source_diagnostics.json',diagnostics)
    if args.measure_only: return
    stats=analyse(rows,output)
    dump(output/'motion.json',stats)
    if args.motion_only: return
    from vega_report import deliver
    deliver(output,manifest,runs,rows,diagnostics,stats,versions)

if __name__=='__main__': main()
