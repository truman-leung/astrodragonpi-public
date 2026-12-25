from pathlib import Path
import numpy as np
from astropy.io import fits
from scipy.ndimage import gaussian_filter
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
files=sorted(Path('tracking-off-on/23h41m53s').glob('*.fits'))
fig,axes=plt.subplots(2,3,figsize=(14,7))
for col,p in enumerate((files[0],files[len(files)//2],files[-1])):
    a=fits.getdata(p).astype(float); cells=a.reshape(1090,2,1928,2).sum(axis=(1,3));sm=gaussian_filter(cells,2)
    y,x=np.unravel_index(sm.argmax(),sm.shape);bg=np.median(cells);noise=1.4826*np.median(abs(cells-bg))
    axes[0,col].imshow(a,origin='upper',vmin=bg/4-100,vmax=bg/4+300,cmap='gray');axes[0,col].set_title(p.name,fontsize=8)
    axes[1,col].imshow(sm-bg,origin='upper',vmin=-20,vmax=100,cmap='gray');axes[1,col].plot(x,y,'rx');axes[1,col].set_title(f'smoothed cell peak {sm[y,x]-bg:.1f}; at {2*x+.5},{2*y+.5}')
    print(p.name,'native max',a.max(),'median',bg/4,'cell noise',noise,'smoothed peak',sm[y,x]-bg,'position',2*x+.5,2*y+.5)
fig.tight_layout();fig.savefig('analysis/verification/10ms-on-source-check.png',dpi=130)
