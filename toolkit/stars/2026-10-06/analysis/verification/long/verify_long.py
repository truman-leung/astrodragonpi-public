"""Final audit for the long-run independent check.

Confirms frame numbering, DATE-OBS monotonicity/cadence, robustness of the event
brackets to the threshold rule, and prints the exact bracket times used in the
report. Read-only; reads own outputs only.
"""
import sys, os, glob, json
sys.dont_write_bytecode = True
import numpy as np
from datetime import datetime, timedelta

CWD = os.getcwd()
LONGDIR = os.path.join(CWD, 'tracking-on-long', '23h52m32s')
OUT = os.path.join(CWD, 'analysis', 'verification', 'long')
T0 = datetime.fromisoformat('2026-10-07T03:52:32.086')


def utc(t):
    return (T0 + timedelta(seconds=t))


def both(t):
    u = utc(t)
    return '%.1f s | %s UTC | %s local' % (t, u.strftime('%H:%M:%S.%f')[:-3],
                                           (u - timedelta(hours=4)).strftime('%H:%M:%S.%f')[:-3])


def main():
    files = sorted(glob.glob(os.path.join(LONGDIR, '*.fits')))
    toks = [int(p.split('__')[1]) for p in files]
    print('files=%d  first=%d last=%d  contiguous=%s' %
          (len(files), toks[0], toks[-1], toks == list(range(1, len(files) + 1))))

    sparse = json.load(open(os.path.join(OUT, 'sparse_raw.json')))
    fine = json.load(open(os.path.join(OUT, 'fine_scan.json')))
    for rows in (sparse, fine):
        ts = np.array([(datetime.fromisoformat(r['date_obs']) - T0).total_seconds() for r in rows])
        d = np.diff(ts)
        print('  n=%d  monotonic=%s  dt min=%.4f med=%.4f max=%.4f s' %
              (len(rows), bool(np.all(d > 0)), d.min(), np.median(d), d.max()))
        assert np.all(d > 0)
    # sparse cadence should be ~50 frames * 1/11.86 fps
    ts = np.array([(datetime.fromisoformat(r['date_obs']) - T0).total_seconds() for r in sparse])
    print('  sparse stride target %.3f s; residual spread %.4f s' %
          (50 * 1 / 11.8609, float(np.std(np.diff(ts)))))
    # token/order consistency
    assert [r['token'] for r in sparse] == sorted(r['token'] for r in sparse)

    # ---- event brackets with three different rules
    fs = sorted([r for r in fine], key=lambda r: r['idx'])
    for r in fs:
        r['t'] = (datetime.fromisoformat(r['date_obs']) - T0).total_seconds()
    fs = [r for r in fs if r.get('ok')]
    by_idx = {r['idx']: r for r in fs}
    seq = [(r['idx'], r['token'], r['t'], r['x_native'], r['y_native']) for r in fs]
    wins = [(3041, 3213), (4491, 4563)]
    print('\nevent bracketing robustness (per-frame |d| thresholds, native px):')
    for (a, b) in wins:
        sub = [s for s in seq if a <= s[0] <= b]
        steps = [(sub[i][2], np.hypot(sub[i][3] - sub[i - 1][3], sub[i][4] - sub[i - 1][4]),
                  sub[i][1]) for i in range(1, len(sub)) if sub[i][0] == sub[i - 1][0] + 1]
        mags = np.array([s[1] for s in steps])
        for thr in (15.0, 20.0, 30.0):
            big = [s for s in steps if s[1] > thr]
            print('  window %d-%d thr=%4.0f: first big t=%s tok=%d ; last big t=%.3f tok=%d ; '
                  'n=%d max=%.1f' % (a, b, thr, big[0][0] if big else None,
                                     big[0][2] if big else -1, big[-1][0] if big else -1,
                                     big[-1][2] if big else -1, len(big),
                                     float(mags.max())))
    fails = sorted([r['token'] for r in fine if not r.get('ok')])
    print('\nout-of-frame frames (no source above threshold): %s' % fails)
    for grp in ([f for f in fails if f < 4000], [f for f in fails if f > 4000]):
        if grp:
            rt = [r for r in fine if r['token'] in grp]
            print('  tokens %d-%d: %s -> %s' % (grp[0], grp[-1],
                  both(min(r['t'] for r in rt)), both(max(r['t'] for r in rt))))

    # ---- headline numbers
    chk = json.load(open(os.path.join(OUT, 'long_check.json')))
    print('\nplateaus:')
    for k, v in chk['plateaus'].items():
        print('  %-14s tok %d-%d  (%.1f, %.1f)  sx=%.1f sy=%.1f' %
              (k, v['tokens'][0], v['tokens'][1], v['x'], v['y'], v['sx'], v['sy']))
    print('  net recenter ep.1 (%s) -> (%s): dv=(%.1f,%.1f) |d|=%.1f px = %.0f arcsec' %
          (both(chk['displacements']['net_recenter_1']['from_t']).split('|')[1].strip(),
           both(chk['displacements']['net_recenter_1']['to_t']).split('|')[1].strip(),
           *chk['displacements']['net_recenter_1']['dv'], chk['displacements']['net_recenter_1']['norm'],
           chk['displacements']['net_recenter_1']['arcsec']))
    print('  episode 2 net       : dv=(%.1f,%.1f) |d|=%.1f px = %.0f arcsec' %
          (*chk['displacements']['event_2_jump']['dv'], chk['displacements']['event_2_jump']['norm'],
           chk['displacements']['event_2_jump']['arcsec']))
    print('\ndisturbed-interval bracket:')
    print('  ep.1: last quiet frame before = token %d, %s' %
          (3060, both(by_idx[3059]['t'])))
    print('  ep.1: first settled frame      = token %d, %s' %
          (3180, both(by_idx[3179]['t'])))
    print('  ep.2: last quiet frame before  = token %d, %s' %
          (4501, both(by_idx[4500]['t'])))
    print('  ep.2: first settled frame      = token %d, %s' %
          (4535, both(by_idx[4534]['t'])))
    print('\nfrac of 7092 frames not measured in the fine windows: n/a; '
          'fine frames read = %d, sparse = %d, total = %d of %d (%.1f%%)' %
          (len(fine), len(sparse), len(fine) + len(sparse), len(files),
           100.0 * (len(fine) + len(sparse)) / len(files)))
    print('source trees untouched (no writes outside %s)' % OUT)


if __name__ == '__main__':
    main()
