import sys, os, json
sys.dont_write_bytecode = True
import numpy as np
from datetime import datetime

OUTDIR = os.path.join(os.getcwd(), 'analysis', 'verification', 'long')
rows = json.load(open(os.path.join(OUTDIR, 'fine_scan.json')))
t0 = datetime.fromisoformat('2026-10-07T03:52:32.086')
runs = {}
for r in rows:
    runs.setdefault(r['idx'] // 1000, []).append(r)
prev = None
for r in rows:
    t = (datetime.fromisoformat(r['date_obs']) - t0).total_seconds()
    if not r.get('ok'):
        print('%6d %8.3f  FAIL mode=%s contrast=%8.1f peak=%s' % (r['token'], t, r.get('mode'), r.get('contrast', -1), r.get('peak_cell')))
        prev = None
        continue
    d = ''
    if prev is not None and prev['idx'] == r['idx'] - 1:
        d = ' d=(%7.2f,%7.2f) |d|=%7.2f' % (r['x_native'] - prev['x_native'], r['y_native'] - prev['y_native'],
                                            np.hypot(r['x_native'] - prev['x_native'], r['y_native'] - prev['y_native']))
    print('%6d %8.3f X=%8.2f Y=%8.2f c=%7.0f%s%s%s' % (
        r['token'], t, r['x_native'], r['y_native'], r['contrast'], d,
        ' EDGE' if r['edge_clipped'] else '', ' ' + r['mode'] if r['mode'] != 'local' else ''))
    prev = r
