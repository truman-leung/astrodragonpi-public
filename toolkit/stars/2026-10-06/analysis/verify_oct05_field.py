"""Independent unsaturated background-star check for the October 5 long-exposure pair."""
import argparse
import csv
import json
from pathlib import Path
import numpy as np
from astropy.io import fits
from scipy.ndimage import gaussian_filter, maximum_filter
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt


def image(path):
    with fits.open(path, memmap=False) as hd:
        h = hd[0].header.copy()
        a = hd[0].data.astype(float)
    # Astropy applies signed-storage BZERO/BSCALE before conversion.
    b = a.reshape(a.shape[0]//2, 2, a.shape[1]//2, 2).sum((1, 3))
    clip = (a >= 65520).reshape(a.shape[0]//2, 2, a.shape[1]//2, 2).any((1, 3))
    from datetime import datetime, timezone
    t = datetime.fromisoformat(h['DATE-OBS']).replace(tzinfo=timezone.utc).timestamp()+float(h['EXPTIME'])/2
    return b, clip, t, h


def centroid(b, clip, guess, radius=12, allow_clip=False):
    x, y = guess
    for _ in range(8):
        ix, iy = int(round(x)), int(round(y))
        if min(ix, iy) < radius+8 or ix+radius+8 >= b.shape[1] or iy+radius+8 >= b.shape[0]:
            return None
        z = b[iy-radius-8:iy+radius+9, ix-radius-8:ix+radius+9]
        yy, xx = np.indices(z.shape); xx = xx+ix-radius-8; yy = yy+iy-radius-8
        rr = (xx-x)**2+(yy-y)**2
        sky = z[(rr>(radius+3)**2)&(rr<(radius+8)**2)]
        bg = np.median(sky); noise=max(1.,1.4826*np.median(abs(sky-bg)))
        mask = rr<=radius**2
        clipped=clip[iy-radius-8:iy+radius+9, ix-radius-8:ix+radius+9]
        if not allow_clip and np.any(clipped & mask): return None
        flux=(z-bg)[mask]; total=flux.sum()
        if total<=12*noise*np.sqrt(mask.sum()): return None
        nx=float((xx[mask]*flux).sum()/total); ny=float((yy[mask]*flux).sum()/total)
        if np.hypot(nx-x,ny-y)>5: return None
        change=np.hypot(nx-x,ny-y); x,y=nx,ny
        if change<.005: break
    width=float(np.sum(np.maximum(flux,0)*((xx[mask]-x)**2+(yy[mask]-y)**2))/np.maximum(flux,0).sum())
    if width<1.5: return None
    return np.array([x,y]), float(total), width


def detect(b, clip):
    sm=gaussian_filter(b,1.2)
    bg=np.median(sm); noise=max(1.,1.4826*np.median(abs(sm-bg)))
    iy,ix=np.where((sm==maximum_filter(sm,11))&(sm>bg+12*noise))
    order=np.argsort(sm[iy,ix])[::-1]
    # Bright saturated Vega is only a coarse tracking reference, never the check centroid.
    peak=np.array([ix[order[0]],iy[order[0]]],float)
    v=centroid(b,clip,peak,radius=30,allow_clip=True)
    vega=v[0] if v is not None else peak
    sources=[]
    for j in order:
        guess=np.array([ix[j],iy[j]],float)
        if np.linalg.norm(guess-vega)<100: continue
        c=centroid(b,clip,guess)
        if c is not None and all(np.linalg.norm(c[0]-s[0])>25 for s in sources): sources.append(c)
        if len(sources)>=12: break
    return vega,sources


def fit(t, xy):
    tc=t-t.mean(); a=np.column_stack((np.ones(len(t)),tc)); w=np.ones(len(t))
    for _ in range(40):
        coef=np.linalg.lstsq(a*w[:,None]**.5,xy*w[:,None]**.5,rcond=None)[0]
        residual=xy-a@coef
        scale=np.maximum(.02,1.4826*np.median(abs(residual-np.median(residual,axis=0)),axis=0))
        norm=np.sqrt(np.sum((residual/scale)**2,axis=1))
        nw=np.minimum(1.,1.345/np.maximum(norm,1e-12))
        if np.max(abs(w-nw))<1e-7: break
        w=nw
    return coef[1],float(np.sqrt(np.mean(np.sum(residual**2,axis=1))))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path('/Volumes/DragonSSD/Astrophotography/nebula/2026-10-05'))
    args=parser.parse_args(); root=args.root
    output=root/'analysis/verification'; output.mkdir(parents=True,exist_ok=True)
    runs={state:sorted(p for p in (root/state).glob('*/*.fits') if not p.name.startswith('.')) for state in ('tracking-on','tracking-off')}
    first={state:image(files[0]) for state,files in runs.items()}
    detected={state:detect(value[0],value[1]) for state,value in first.items()}
    va,sa=detected['tracking-on']; vb,sb=detected['tracking-off']
    matches=[]; used=set()
    for ca in sa:
        distances=[np.linalg.norm((ca[0]-va)-(cb[0]-vb)) for cb in sb]
        if not distances: continue
        j=int(np.argmin(distances))
        if distances[j]<5 and j not in used:
            matches.append((ca[0],sb[j][0]));used.add(j)
    if len(matches)<3:
        raise RuntimeError(f'Only {len(matches)} bounded background-star matches; cannot verify 2D registration')
    # Fit full affine map, including determinant sign, as a diagnostic rather than assuming a rotation.
    aa=np.array([m[0] for m in matches])*2+.5; bb=np.array([m[1] for m in matches])*2+.5
    design=np.column_stack((aa,np.ones(len(aa))))
    coef=np.linalg.lstsq(design,bb,rcond=None)[0]
    matrix=coef[:2].T; residual=bb-design@coef
    singular=np.linalg.svd(matrix,compute_uv=False)
    registration=dict(matches=len(matches),on_to_off_matrix=matrix.tolist(),translation=coef[2].tolist(),
                      determinant=float(np.linalg.det(matrix)),singular_scales=singular.tolist(),
                      rotation_deg=float(np.degrees(np.arctan2(matrix[1,0],matrix[0,0]))),
                      rms_native_px=float(np.sqrt(np.mean(np.sum(residual**2,axis=1)))),
                      positions_on=aa.tolist(),positions_off=bb.tolist(),
                      limitation='Bounded same-field affine check; no plate solution or registration covariance model. Small differential field motion is not uniquely identified.')
    measured=[]; summaries=[]
    fig,axes=plt.subplots(2,2,figsize=(14,9))
    cutfig,cutaxes=plt.subplots(2,3,figsize=(13,8))
    for ri,(state,files) in enumerate(runs.items()):
        initial_vega=detected[state][0]; seed=np.array([m[ri] for m in matches]); frame_positions=[]
        for index,path in enumerate(files):
            b,clip,t,h=image(path)
            sm=gaussian_filter(b,1.2); iy,ix=np.unravel_index(np.argmax(sm),sm.shape)
            c=centroid(b,clip,np.array([ix,iy]),radius=30,allow_clip=True)
            v=c[0] if c is not None else np.array([ix,iy],float)
            samples=[0,len(files)//2,len(files)-1]
            if index in samples:
                ax=cutaxes[ri,samples.index(index)]
                x0,x1=max(0,ix-50),min(b.shape[1],ix+51)
                y0,y1=max(0,iy-50),min(b.shape[0],iy+51)
                patch=b[y0:y1,x0:x1]; mask=clip[y0:y1,x0:x1]
                bg=np.median(patch); noise=max(1.,1.4826*np.median(abs(patch-bg)))
                extent=(2*x0-.5,2*x1-.5,2*y1-.5,2*y0-.5)
                ax.imshow(np.arcsinh((patch-bg)/(2*noise)),origin='upper',cmap='gray',vmin=0,vmax=6,extent=extent)
                if mask.any(): ax.contour(mask.astype(float),levels=[.5],colors='red',linewidths=.5,origin='upper',extent=extent)
                ax.set_title(f'{state}, frame {index+1} (clipped red)',fontsize=9)
                ax.set_xlabel('Native X px');ax.set_ylabel('Native Y px')
            offset=v-initial_vega
            for star,guess in enumerate(seed+offset):
                c=centroid(b,clip,guess)
                if c is not None:
                    xy=c[0]*2+.5
                    measured.append(dict(state=state,frame=index+1,path=str(path.relative_to(root)),star=star,time=t,x=xy[0],y=xy[1],flux=c[1],width_cell2=c[2],exposure=float(h['EXPTIME'])))
        sm=first[state][0]; bg=np.median(sm); noise=max(1.,1.4826*np.median(abs(sm-bg)))
        axes[ri,0].imshow(np.arcsinh((sm-bg)/(2*noise)),origin='upper',cmap='gray',vmin=0,vmax=6,extent=(-.5,3855.5,2179.5,-.5))
        axes[ri,0].set_title(state+' matched unsaturated sources')
        for star,point in enumerate(seed*2+.5): axes[ri,0].text(*point,str(star),color='red',fontsize=11)
        for star in range(len(matches)):
            rr=[r for r in measured if r['state']==state and r['star']==star]
            if len(rr)<10: continue
            tt=np.array([r['time'] for r in rr]); xy=np.array([[r['x'],r['y']] for r in rr]); velocity,rms=fit(tt,xy)
            summaries.append(dict(state=state,star=star,n=len(rr),vx=float(velocity[0]),vy=float(velocity[1]),speed=float(np.linalg.norm(velocity)),radial_rms=rms))
            axes[ri,1].plot(tt-tt[0],xy[:,0]-xy[0,0],'.-',ms=2,label=f'{star}: X')
        axes[ri,1].set_xlabel('Elapsed actual seconds');axes[ri,1].set_ylabel('X displacement native px');axes[ri,1].legend(fontsize=7)
    fig.tight_layout();fig.savefig(output/'background_star_check.png',dpi=125)
    cutfig.tight_layout();cutfig.savefig(output/'vega_first_middle_last.png',dpi=125)
    with (output/'background_star_centroids.csv').open('w',newline='') as handle:
        writer=csv.DictWriter(handle,fieldnames=list(measured[0]));writer.writeheader();writer.writerows(measured)
    result=dict(registration=registration,star_fits=summaries,method='Independent signed-flux aperture centroid on unsaturated background stars; robust joint 2D line; not a bootstrap precision claim',fit_time='DATE-OBS + EXPTIME/2')
    (output/'background_star_check.json').write_text(json.dumps(result,indent=2,allow_nan=False))
    print(json.dumps(result,indent=2))


if __name__=='__main__': main()
