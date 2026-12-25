"""Phase B: fine-cadence (every frame) Vega scan in the candidate move windows.

Same detection/centroid as phase A, but with a local search window around the
previous good position and explicit reliability/edge flags. Read-only on sources.
"""
import sys, os, glob, json
sys.dont_write_bytecode = True
import numpy as np
from scipy.ndimage import uniform_filter

CWD = os.getcwd()
LONGDIR = os.path.join(CWD, 'tracking-on-long', '23h52m32s')
OUTDIR = os.path.join(CWD, 'analysis', 'verification', 'long')
N1, N2, HDR = 3856, 2180, 5760
NCX, NCY = N1 // 2, N2 // 2


def read_header(path):
    with open(path, 'rb') as fh:
        b = fh.read(HDR)
    hdr = {}
    for off in range(0, len(b), 80):
        card = b[off:off + 80]
        if len(card) < 8 or card[:8].strip() == b'END' or b'=' not in card:
            continue
        k = card[:8].decode('ascii', 'replace').strip()
        v = card[10:].decode('ascii', 'replace').split('/')[0].strip()
        hdr[k] = v.strip("'").strip()
    return hdr


def load(path):
    u = np.fromfile(path, dtype='>u2', count=N1 * N2, offset=HDR)
    return np.bitwise_xor(u, np.uint16(0x8000)).astype(np.float32)


def cell_sums(img):
    return img.reshape(NCY, 2, NCX, 2).sum(axis=(1, 3))


def coarse_centroid(c, cx, cy, r_ap=12.0, r_in=14.0, r_out=22.0):
    x0, x1 = int(cx - r_out - 2), int(cx + r_out + 3)
    y0, y1 = int(cy - r_out - 2), int(cy + r_out + 3)
    clipped = (x0 < 0) or (y0 < 0) or (x1 > NCX) or (y1 > NCY)
    x0, y0 = max(x0, 0), max(y0, 0)
    x1, y1 = min(x1, NCX), min(y1, NCY)
    sub = c[y0:y1, x0:x1]
    yy, xx = np.mgrid[y0:y1, x0:x1]
    rr = np.hypot(xx - cx, yy - cy)
    ann = (rr >= r_in) & (rr <= r_out)
    if ann.sum() < 80:
        return None
    bg = float(np.median(sub[ann]))
    skystd = float(1.4826 * np.median(np.abs(sub[ann] - bg)))
    m = rr <= r_ap
    w = sub[m] - bg
    tot = float(w.sum())
    if tot <= 0:
        return None
    xs, ys = xx[m].astype(np.float64), yy[m].astype(np.float64)
    xc = float((w * xs).sum() / tot)
    yc = float((w * ys).sum() / tot)
    ex = skystd * float(np.sqrt(((xs - xc) ** 2).sum())) / tot
    ey = skystd * float(np.sqrt(((ys - yc) ** 2).sum())) / tot
    return dict(cx=xc, cy=yc, flux=tot, bg=bg, skystd=skystd, ex=ex, ey=ey,
                edge_clipped=bool(clipped), n_ann=int(ann.sum()), n_ap=int(m.sum()))


def measure(path, prev=None, win=80):
    img = load(path)
    c = cell_sums(img)
    med = float(np.median(c))
    g = uniform_filter(c - med, size=7)
    mode = 'global'
    if prev is not None:
        px, py = int(round(prev[0])), int(round(prev[1]))
        x0, x1 = max(px - win, 0), min(px + win + 1, NCX)
        y0, y1 = max(py - win, 0), min(py + win + 1, NCY)
        sub = g[y0:y1, x0:x1]
        iy, ix = np.unravel_index(np.argmax(sub), sub.shape)
        contrast = float(sub[iy, ix])
        if contrast >= 300.0:
            ix, iy = ix + x0, iy + y0
            mode = 'local'
        else:
            iy, ix = np.unravel_index(np.argmax(g), g.shape)
            contrast = float(g[iy, ix])
            mode = 'global_fallback'
    else:
        iy, ix = np.unravel_index(np.argmax(g), g.shape)
        contrast = float(g[iy, ix])
    res = coarse_centroid(c, float(ix), float(iy))
    if res is None:
        return dict(ok=False, peak_cell=(int(ix), int(iy)), contrast=contrast, mode=mode)
    res.update(ok=contrast >= 300.0, peak_cell=(int(ix), int(iy)), contrast=contrast,
               mode=mode, cellmed=med, px_max_code=float(img.max()),
               n_clip=int((img >= 65520).sum()), n_bright=int((img >= 32768).sum()))
    res['x_native'] = 2.0 * res['cx'] + 0.5
    res['y_native'] = 2.0 * res['cy'] + 0.5
    res['peak_native'] = (2.0 * res['peak_cell'][0] + 1.0, 2.0 * res['peak_cell'][1] + 1.0)
    return res


def scan_range(i0, i1, prev):
    files = sorted(glob.glob(os.path.join(LONGDIR, '*.fits')))
    out = []
    for i in range(i0, i1 + 1):
        p = files[i]
        hdr = read_header(p)
        r = measure(p, prev=prev)
        d = dict(idx=i, token=int(p.split('__')[1]), date_obs=hdr.get('DATE-OBS'))
        d.update(r)
        out.append(d)
        if r.get('ok'):
            prev = (r['cx'], r['cy'])
    return out


if __name__ == '__main__':
    ranges = [(3040, 3112), (3140, 3212), (4490, 4562)]
    if len(sys.argv) > 1:
        ranges = [tuple(int(x) for x in s.split('-')) for s in sys.argv[1].split(',')]
    outpath = os.path.join(OUTDIR, 'fine_scan.json')
    merged = {}
    if os.path.exists(outpath):
        for r in json.load(open(outpath)):
            merged[r['idx']] = r
    for (i0, i1) in ranges:
        # seed prev from a frame ~60 indices before the window using a global detect
        files = sorted(glob.glob(os.path.join(LONGDIR, '*.fits')))
        seed = measure(files[max(i0 - 60, 0)])
        prev = (seed['cx'], seed['cy']) if seed.get('ok') else None
        rows = scan_range(i0, i1, prev)
        for r in rows:
            merged[r['idx']] = r
        ok = [r for r in rows if r.get('ok')]
        print('range', i0, i1, 'ok', len(ok), '/', len(rows),
              'first', (ok[0]['x_native'], ok[0]['y_native']) if ok else None,
              'last', (ok[-1]['x_native'], ok[-1]['y_native']) if ok else None, flush=True)
    with open(outpath, 'w') as fh:
        json.dump([merged[k] for k in sorted(merged)], fh, indent=1)
    print('wrote fine_scan.json', len(merged))
