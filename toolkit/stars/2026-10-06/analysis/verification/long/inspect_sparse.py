import sys, os, json
sys.dont_write_bytecode = True
import numpy as np
from datetime import datetime

OUTDIR = os.path.join(os.getcwd(), 'analysis', 'verification', 'long')
rows = json.load(open(os.path.join(OUTDIR, 'sparse_raw.json')))
t0 = datetime.fromisoformat(rows[0]['date_obs'])
T, X, Y, C = [], [], [], []
for r in rows:
    t = (datetime.fromisoformat(r['date_obs']) - t0).total_seconds()
    T.append(t); X.append(r['x_native']); Y.append(r['y_native']); C.append(r['contrast'])
T, X, Y, C = map(np.array, (T, X, Y, C))
print('n=%d span=%.3f s  dt median=%.4f s' % (len(T), T[-1] - T[0], np.median(np.diff(T))))
dx = np.diff(X); dy = np.diff(Y); dt = np.diff(T)
sp = np.hypot(dx, dy)
print('interval displacement: median=%.2f  p90=%.2f  max=%.2f' % (np.median(sp), np.percentile(sp, 90), sp.max()))
print('idx  token   t(s)     X        Y       dX      dY     |d|/dt     contrast')
for i, r in enumerate(rows):
    if i == 0:
        print('%4d %6d %8.3f %8.2f %8.2f %7s %7s %10s %10.0f' % (i, r['token'], T[i], X[i], Y[i], '-', '-', '-', C[i]))
    else:
        print('%4d %6d %8.3f %8.2f %8.2f %7.2f %7.2f %10.3f %10.0f' %
              (i, r['token'], T[i], X[i], Y[i], dx[i - 1], dy[i - 1], sp[i - 1] / dt[i - 1], C[i]))
