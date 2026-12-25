"""Phase A: sparse Vega trajectory over the long ON run, using actual DATE-OBS.

Independent verification scan (analysis/verification/long). Reads every ~50th FITS
from tracking-on-long/23h52m32s, detects Vega as a broad source on 2x2 GRBG cell sums
(median-subtracted, 7x7 cell uniform filter), then a coarse signed flux-weighted
centroid in a 12-cell aperture with an annulus background. No main-analysis module
imports. Read-only on sources.
"""
import sys, os, glob, json
sys.dont_write_bytecode = True
import numpy as np
from scipy.ndimage import uniform_filter

CWD = os.getcwd()
LONGDIR = os.path.join(CWD, 'tracking-on-long', '23h52m32s')
OUTDIR = os.path.join(CWD, 'analysis', 'verification', 'long')
N1, N2, HDR = 3856, 2180, 5760
STRIDE = 50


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
    return img.reshape(N2 // 2, 2, N1 // 2, 2).sum(axis=(1, 3))


def coarse_centroid(c, cx, cy, r_ap=12.0, r_in=14.0, r_out=22.0):
    """Signed flux-weighted centroid (cells) in a local window around (cx, cy)."""
    x0, x1 = int(cx - r_out - 2), int(cx + r_out + 3)
    y0, y1 = int(cy - r_out - 2), int(cy + r_out + 3)
    x0, y0 = max(x0, 0), max(y0, 0)
    sub = c[y0:y1, x0:x1]
    yy, xx = np.mgrid[y0:y1, x0:x1]
    rr = np.hypot(xx - cx, yy - cy)
    ann = (rr >= r_in) & (rr <= r_out)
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
    flux = tot
    ex = skystd * float(np.sqrt(((xs - xc) ** 2).sum())) / tot
    ey = skystd * float(np.sqrt(((ys - yc) ** 2).sum())) / tot
    return dict(cx=xc, cy=yc, flux=flux, bg=bg, skystd=skystd, ex=ex, ey=ey,
                r_ap=r_ap)


def detect_and_measure(path):
    img = load(path)
    c = cell_sums(img)
    med = float(np.median(c))
    g = uniform_filter(c - med, size=7)
    iy, ix = np.unravel_index(np.argmax(g), g.shape)
    contrast = float(g[iy, ix])
    res = coarse_centroid(c, float(ix), float(iy))
    if res is None:
        return None
    res.update(peak_cell=(int(ix), int(iy)), contrast=contrast, cellmed=med,
               px_max=float(img.max()), n_clip=int((img >= 65520).sum()))
    res['x_native'] = 2.0 * res['cx'] + 0.5
    res['y_native'] = 2.0 * res['cy'] + 0.5
    res['seconds_native'] = res['ex'] * 2.0
    res['pix_max_code'] = res['px_max']
    return res


def main():
    files = sorted(glob.glob(os.path.join(LONGDIR, '*.fits')))
    idxs = list(range(0, len(files), STRIDE))
    if idxs[-1] != len(files) - 1:
        idxs.append(len(files) - 1)
    rows = []
    for n, i in enumerate(idxs):
        p = files[i]
        hdr = read_header(p)
        r = detect_and_measure(p)
        d = dict(idx=i, token=int(p.split('__')[1]), date_obs=hdr.get('DATE-OBS'),
                 exptime=float(hdr.get('EXPTIME', 0)))
        if r:
            d.update({k: r[k] for k in ('cx', 'cy', 'x_native', 'y_native', 'flux',
                                        'bg', 'skystd', 'ex', 'ey', 'contrast',
                                        'cellmed', 'pix_max_code', 'n_clip',
                                        'peak_cell')})
        rows.append(d)
        if n % 20 == 0:
            print('scan', n, '/', len(idxs), d.get('date_obs'), d.get('x_native'),
                  d.get('y_native'), d.get('contrast'), flush=True)
    with open(os.path.join(OUTDIR, 'sparse_raw.json'), 'w') as fh:
        json.dump(rows, fh, indent=1)
    print('wrote sparse_raw.json with', len(rows), 'rows')


if __name__ == '__main__':
    main()
