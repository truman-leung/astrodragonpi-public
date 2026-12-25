"""Phase D: annotated verification PNGs for the long ON run.

Reads own outputs (sparse_raw.json, fine_scan.json) + the source FITS frames
listed in them; writes
  long-trajectory-sparse.png   whole-run sparse trajectory, fits, event bands, field map
  long-move-cutouts.png        native 1:1 cutouts before/during/after the two episodes
  long-frame-context.png       full-frame downsamples with measured/predicted markers
Sources are opened read-only.
"""
import sys, os, glob, json, math
sys.dont_write_bytecode = True
import numpy as np
from datetime import datetime, timedelta
from PIL import Image, ImageDraw, ImageFont

CWD = os.getcwd()
LONGDIR = os.path.join(CWD, 'tracking-on-long', '23h52m32s')
OUT = os.path.join(CWD, 'analysis', 'verification', 'long')
N1, N2, HDR = 3856, 2180, 5760
SCALE = 206264.80624709636 * 0.0029 / 1200.0
T0 = datetime.fromisoformat('2026-10-07T03:52:32.086')
FONT = '/System/Library/Fonts/Supplemental/Arial.ttf'
FONTB = '/System/Library/Fonts/Supplemental/Arial Bold.ttf'
WHITE = (255, 255, 255)
RED = (200, 30, 30)
ORANGE = (230, 140, 20)
BLUE = (30, 90, 200)
GREEN = (20, 130, 60)
GREY = (140, 140, 140)


def font(sz, bold=False):
    return ImageFont.truetype(FONTB if bold else FONT, sz)


def rel_t(date_obs):
    return (datetime.fromisoformat(date_obs) - T0).total_seconds()


def utc_str(t):
    return (T0 + timedelta(seconds=t)).strftime('%H:%M:%S.%f')[:-3]


def loc_str(t):
    return (T0 + timedelta(seconds=t) - timedelta(hours=4)).strftime('%H:%M:%S.%f')[:-3]


def load_frame(tok):
    p = os.path.join(LONGDIR, 'tracking-on-long__%06d__' % tok)
    hits = glob.glob(p + '*.fits')
    u = np.fromfile(hits[0], dtype='>u2', count=N1 * N2, offset=HDR)
    return np.bitwise_xor(u, np.uint16(0x8000)).astype(np.float32).reshape(N2, N1)


def gray8(a):
    d = a - np.median(a)
    m = max(float(d.max()), -float(d.min()), 1.0)
    s = np.arcsinh(d / 50.0) / np.arcsinh(m / 50.0)
    return np.clip(128 + 127 * s, 0, 255).astype(np.uint8)


def cutout_panel(img, cx, cy, half=80, up=3, label='', sub='', ok=True):
    x0, y0 = int(round(cx - half)), int(round(cy - half))
    x0 = max(0, min(x0, N1 - 2 * half)); y0 = max(0, min(y0, N2 - 2 * half))
    g = gray8(img[y0:y0 + 2 * half, x0:x0 + 2 * half])
    imc = Image.fromarray(g, 'L').convert('RGB').resize((2 * half * up, 2 * half * up), Image.NEAREST)
    dd = ImageDraw.Draw(imc)
    px, py = (cx - x0) * up, (cy - y0) * up
    col = (255, 30, 30) if ok else (235, 175, 0)
    if 0 <= px < imc.width and 0 <= py < imc.height:
        dd.line([px - 22, py, px - 6, py], fill=col, width=2)
        dd.line([px + 6, py, px + 22, py], fill=col, width=2)
        dd.line([px, py - 22, px, py - 6], fill=col, width=2)
        dd.line([px, py + 6, px, py + 22], fill=col, width=2)
        dd.ellipse([px - 24, py - 24, px + 24, py + 24], outline=col, width=1)
    else:
        dd.text((10, 34), 'bracketed centre lies outside this panel', fill=col, font=font(15))
    dd.rectangle([0, 0, imc.width - 1, imc.height - 1], outline=(60, 60, 60), width=2)
    dd.rectangle([0, 0, imc.width - 1, 26], fill=(0, 0, 0))
    dd.text((5, 4), label, fill=(255, 255, 255), font=font(16, True))
    dd.rectangle([0, imc.height - 40, imc.width - 1, imc.height - 1], fill=(0, 0, 0))
    dd.text((5, imc.height - 38), sub, fill=(210, 255, 210) if ok else (255, 215, 130), font=font(14))
    return imc


# ------------------------------------------------------------------ panel A/B
def time_panel(d, rect, rows, key, other, color, title, segs, bands, oof):
    x0, y0, x1, y1 = rect
    vals = [r[other] for r in rows]
    lo, hi = min(vals), max(vals)
    pad = 0.08 * (hi - lo)
    lo -= pad; hi += pad
    tmax = 601.5

    def px(t):
        return x0 + (x1 - x0) * t / tmax

    def py(v):
        return y1 - (y1 - y0) * (v - lo) / (hi - lo)

    # event bands (disturbed intervals) and out-of-field intervals
    for (a, b) in bands:
        d.rectangle([px(a), y0, px(b), y1], fill=(250, 225, 225))
    for (a, b) in oof:
        d.rectangle([px(a), y0, px(b), y1], fill=(255, 165, 165))
    # grid + ticks
    for tv in range(0, int(tmax) + 1, 60):
        d.line([px(tv), y0, px(tv), y1], fill=(230, 230, 230))
        d.line([px(tv), y1, px(tv), y1 + 6], fill=(0, 0, 0))
        d.text((px(tv) - 12, y1 + 8), str(tv), fill=(0, 0, 0), font=font(15))
    span = hi - lo
    step = 25 if span < 200 else (50 if span < 600 else 200)
    v = math.ceil(lo / step) * step
    while v < hi:
        d.line([x0, py(v), x1, py(v)], fill=(235, 235, 235))
        d.line([x0 - 6, py(v), x0, py(v)], fill=(0, 0, 0))
        d.text((4, py(v) - 8), '%d' % round(v), fill=(0, 0, 0), font=font(15))
        v += step
    d.rectangle([x0, y0, x1, y1], outline=(0, 0, 0))
    # fits
    cols = {'pre-event-1': RED, 'between-events': GREEN, 'post-event-2': BLUE}
    for s in segs:
        c = cols[s['name']]
        tt = np.array([s['t'][0], s['t'][1]])
        vv = s['coef'][key][1] + s['coef'][key][0] * tt
        d.line([px(tt[0]), py(vv[0]), px(tt[1]), py(vv[1])], fill=c, width=3)
    for r in rows:
        x, y = px(r['t']), py(r[other])
        d.rectangle([x - 2, y - 2, x + 2, y + 2], fill=(0, 0, 0))
    # markers for the measured plateaus
    d.text((x0 + 8, y0 + 6), title, fill=(0, 0, 0), font=font(19, True))


# ------------------------------------------------------------------------ main
def main():
    files = sorted(glob.glob(os.path.join(LONGDIR, '*.fits')))
    sparse = [r for r in json.load(open(os.path.join(OUT, 'sparse_raw.json'))) if r.get('x_native')]
    fine = json.load(open(os.path.join(OUT, 'fine_scan.json')))
    chk = json.load(open(os.path.join(OUT, 'long_check.json')))
    for r in sparse:
        r['t'] = rel_t(r['date_obs'])
    for r in fine:
        r['t'] = rel_t(r['date_obs'])
    fine_sorted = sorted(fine, key=lambda r: r['idx'])
    by_tok = {r['token']: r for r in fine_sorted}
    segs = chk['segments']
    pre = chk['plateaus']['pre_move']; mid = chk['plateaus']['after_event_1']
    post = chk['plateaus']['after_event_2']

    # ---- event brackets computed from the fine-cadence data (thr = 20 native px/step)
    def bracket(a, b, thr=20.0):
        sub = [r for r in fine_sorted if a <= r['idx'] <= b and r.get('ok')]
        steps = [(math.hypot(sub[i]['x_native'] - sub[i - 1]['x_native'],
                             sub[i]['y_native'] - sub[i - 1]['y_native']), sub[i])
                 for i in range(1, len(sub)) if sub[i]['idx'] == sub[i - 1]['idx'] + 1]
        big = [s for s in steps if s[0] > thr]
        return big[0][1], big[-1][1], max(big, key=lambda s: s[0])

    ev1 = bracket(3041, 3213)
    ev2 = bracket(4491, 4563)
    settle1 = next(r for r in fine_sorted if r['idx'] > ev1[1]['idx'] and r.get('ok'))
    settle2 = next(r for r in fine_sorted if r['idx'] > ev2[1]['idx'] and r.get('ok'))
    bands = [(ev1[0]['t'], settle1['t']), (ev2[0]['t'], settle2['t'])]
    oof = []
    for grp in ([r for r in fine_sorted if not r.get('ok') and r['idx'] < 4000],
                [r for r in fine_sorted if not r.get('ok') and r['idx'] > 4000]):
        if grp:
            oof.append((min(r['t'] for r in grp), max(r['t'] for r in grp)))
    ev_info = dict(
        ep1_tok=(ev1[0]['token'], ev1[1]['token']),
        ep1=(ev1[0]['t'], settle1['t']), ep1_step=ev1[2][0], ep1_step_tok=ev1[2][1]['token'],
        ep2_tok=(ev2[0]['token'], ev2[1]['token']),
        ep2=(ev2[0]['t'], settle2['t']), ep2_step=ev2[2][0], ep2_step_tok=ev2[2][1]['token'],
        oof_tokens=[(min(r['token'] for r in g), max(r['token'] for r in g))
                    for g in ([r for r in fine_sorted if not r.get('ok') and r['idx'] < 4000],
                              [r for r in fine_sorted if not r.get('ok') and r['idx'] > 4000]) if g],
        oof=oof)
    res_ev = ev_info

    # =========================================================== trajectory PNG
    W, H = 1720, 1580
    im = Image.new('RGB', (W, H), WHITE)
    d = ImageDraw.Draw(im)
    d.text((30, 14), 'Long ON run (tracking-on-long/23h52m32s): Vega position from every ~50th frame '
                     '(n=%d), actual DATE-OBS times' % len(sparse), fill=(0, 0, 0), font=font(24, True))
    d.text((30, 44), 'Independent coarse verification scan: 2x2 GRBG cell sums, median-subtracted 7x7 cell '
                     'peak, 12-cell signed flux centroid. Native pixels, X right, Y down. '
                     'Nominal scale %.4f arcsec/native px.' % SCALE, fill=(30, 30, 30), font=font(16))
    time_panel(d, (140, 100, 1700, 420), sparse, 'x', 'x_native', RED,
               'X (native px, right) vs elapsed time', segs, bands, oof)
    time_panel(d, (140, 476, 1700, 796), sparse, 'y', 'y_native', BLUE,
               'Y (native px, down) vs elapsed time', segs, bands, oof)
    d.text((140, 838), 'elapsed seconds since 2026-10-07T03:52:32.086 UTC', fill=(0, 0, 0), font=font(17, True))
    d.text((145, 452), 'red band = large pointing/motion episode (ep.1: window with the user-confirmed manual recenter; '
                       'ep.2: cause unconfirmed)  -  darker inner band = Vega outside the field of view',
           fill=(120, 40, 40), font=font(14))

    # --- field map panel (full frame, equal scale)
    mx0, my0 = 60, 890
    s = 700.0 / N1
    mx1, my1 = mx0 + N1 * s, my0 + N2 * s
    d.rectangle([mx0, my0, mx1, my1], outline=(0, 0, 0), width=2)
    d.text((mx0, my0 - 22), 'Full detector map (3856x2180 native), equal scale: path of Vega',
           fill=(0, 0, 0), font=font(16, True))
    d.text((mx0 + 4, my0 + 4), 'Y=0 top edge', fill=(120, 0, 0), font=font(14))
    d.text((mx0 + 4, my1 - 20), 'Y=2180 bottom edge', fill=(120, 0, 0), font=font(14))
    pts = [(mx0 + r['x_native'] * s, my0 + r['y_native'] * s) for r in sparse]
    # split the drawn path at the disturbed intervals so a jump is not drawn as tracked motion
    run = []
    for r in sparse:
        if 3051 < r['token'] < 3214 or 4501 < r['token'] < 4560:
            if len(run) > 1:
                d.line(run, fill=(150, 150, 150), width=1)
            run = []
            continue
        run.append((mx0 + r['x_native'] * s, my0 + r['y_native'] * s))
    if len(run) > 1:
        d.line(run, fill=(150, 150, 150), width=1)
    # jump arrows between the measured plateaus
    for pp, qq in ((pre, mid), (mid, post)):
        a = (mx0 + pp['x'] * s, my0 + pp['y'] * s)
        b = (mx0 + qq['x'] * s, my0 + qq['y'] * s)
        d.line([a[0], a[1], b[0], b[1]], fill=(230, 90, 90), width=2)
    for r in sparse:
        pt = (mx0 + r['x_native'] * s, my0 + r['y_native'] * s)
        d.rectangle([pt[0] - 1.5, pt[1] - 1.5, pt[0] + 1.5, pt[1] + 1.5], fill=(0, 0, 0))
    for pp, col, lab, dy_ in [(pre, RED, 'pre  ', -8), (mid, BLUE, 'after ep.1  ', 6),
                              (post, GREEN, 'after ep.2', 20)]:
        pt = (mx0 + pp['x'] * s, my0 + pp['y'] * s)
        d.ellipse([pt[0] - 8, pt[1] - 8, pt[0] + 8, pt[1] + 8], outline=col, width=3)
        d.text((pt[0] + 11, pt[1] + dy_ - 6), lab, fill=col, font=font(13, True))
    d.text((mx0, my1 + 10), 'red lines on the map = net pointing change of each episode', fill=(190, 60, 60), font=font(13))
    d.text((mx0, my1 + 28), 'The path occupies only the upper-left part of the detector:', fill=(0, 0, 0), font=font(14))
    d.text((mx0, my1 + 46), 'Vega sat 15-40 px below the top edge before episode 1.', fill=(0, 0, 0), font=font(14))

    # --- tall inset strip (equal scale zoom)
    zx0, zy0 = 800, 890
    zh = 600
    zs = zh / 1450.0
    zw = int(440 * zs)
    d.rectangle([zx0, zy0, zx0 + zw, zy0 + zh], outline=(0, 0, 0))
    d.text((zx0 - 10, zy0 - 22), 'zoom x=780-1220, y=0-1450 (equal scale)', fill=(0, 0, 0), font=font(16, True))

    def zx(v):
        return zx0 + (v - 780) * zs

    def zy(v):
        return zy0 + v * zs

    for v in range(0, 1500, 250):
        d.line([zx0, zy(v), zx0 + zw, zy(v)], fill=(235, 235, 235))
        d.text((zx0 + zw + 4, zy(v) - 7), 'y=%d' % v, fill=(0, 0, 0), font=font(13))
    for v in range(800, 1300, 100):
        d.line([zx(v), zy0, zx(v), zy0 + zh], fill=(240, 240, 240))
        d.text((zx(v) - 14, zy0 + zh - 17), str(v), fill=(90, 90, 90), font=font(12))
    cols = {'pre-event-1': RED, 'between-events': GREEN, 'post-event-2': BLUE}
    for srec in segs:
        c = cols[srec['name']]
        tt = np.array([srec['t'][0], srec['t'][1]])
        xx = srec['coef']['x'][1] + srec['coef']['x'][0] * tt
        yy = srec['coef']['y'][1] + srec['coef']['y'][0] * tt
        d.line([zx(xx[0]), zy(yy[0]), zx(xx[1]), zy(yy[1])], fill=c, width=3)
    for r in sparse:
        if 780 <= r['x_native'] <= 1220 and 0 <= r['y_native'] <= 1450:
            pt = (zx(r['x_native']), zy(r['y_native']))
            d.rectangle([pt[0] - 2, pt[1] - 2, pt[0] + 2, pt[1] + 2], fill=(0, 0, 0))
    ev = [r for r in fine_sorted if 3041 <= r['token'] <= 3213 or 4491 <= r['token'] <= 4563]
    n_ev_in, n_ev_out = 0, 0
    for r in ev:
        if not r.get('ok'):
            continue
        if 780 <= r['x_native'] <= 1220 and 0 <= r['y_native'] <= 1450:
            d.point([zx(r['x_native']), zy(r['y_native'])], fill=(150, 0, 150))
            n_ev_in += 1
        else:
            n_ev_out += 1
    for tok, lab, dx_, dy_ in [(3051, '3051', 4, -6), (3091, '3091', -34, 2), (3106, '3106', 4, 0),
                               (3185, '3185', 4, -6), (4502, '4502', 4, -6), (4517, '4517', 4, -6),
                               (4534, '4534', 4, -6)]:
        r = by_tok.get(tok)
        if r and r.get('ok') and 780 <= r['x_native'] <= 1220 and 0 <= r['y_native'] <= 1450:
            d.text((zx(r['x_native']) + dx_, zy(r['y_native']) + dy_), lab,
                   fill=(110, 0, 110), font=font(13, True))
    d.text((mx0, my1 + 66), 'zoom strip right: every frame of the two disturbed intervals that lies inside', fill=(110, 0, 110), font=font(13))
    d.text((mx0, my1 + 82), 'x=780-1220, y=0-1450 (%d frames); %d runaway-sweep frames fall outside it.' % (n_ev_in, n_ev_out), fill=(110, 0, 110), font=font(13))

    # --- text block
    tx = 1054
    d.text((tx, 878), 'Measured events', fill=(0, 0, 0), font=font(20, True))
    lines = [
        ('episode 1 (manual-recenter window)', 'tokens %d-%d, %.1f-%.1f s elapsed' % (*ev_info['ep1_tok'], *ev_info['ep1'])),
        ('', '%s - %s UTC  (%s - %s local)' % (utc_str(ev_info['ep1'][0]), utc_str(ev_info['ep1'][1]),
                                               loc_str(ev_info['ep1'][0]), loc_str(ev_info['ep1'][1]))),
        ('Vega outside FOV', 'tokens %d-%d, %s - %s UTC (%.2f s)' %
         (ev_info['oof_tokens'][0][0], ev_info['oof_tokens'][0][1], utc_str(oof[0][0]), utc_str(oof[0][1]),
          oof[0][1] - oof[0][0])),
        ('largest single step', '%.1f px in one frame interval (token %d)' %
         (ev_info['ep1_step'], ev_info['ep1_step_tok'])),
        ('episode 2 (cause unconfirmed)', 'tokens %d-%d, %.1f-%.1f s elapsed' % (*ev_info['ep2_tok'], *ev_info['ep2'])),
        ('', '%s - %s UTC  (%s - %s local)' % (utc_str(ev_info['ep2'][0]), utc_str(ev_info['ep2'][1]),
                                               loc_str(ev_info['ep2'][0]), loc_str(ev_info['ep2'][1]))),
        ('Vega outside FOV', 'tokens %d-%d, %s - %s UTC (%.2f s)' %
         (ev_info['oof_tokens'][1][0], ev_info['oof_tokens'][1][1], utc_str(oof[1][0]), utc_str(oof[1][1]),
          oof[1][1] - oof[1][0])),
        ('', ''),
        ('pre-episode pointing', '(%.0f, %.0f) px, t=%.1f s' % (pre['x'], pre['y'], pre['t'][1])),
        ('settled after ep.1', '(%.0f, %.0f) px, t=%.1f s' % (mid['x'], mid['y'], mid['t'][0])),
        ('settled after ep.2', '(%.0f, %.0f) px, t=%.1f s' % (post['x'], post['y'], post['t'][0])),
        ('net recenter ep.1', '(%.0f, %+.0f) px, |d|=%.0f px = %.0f arcsec*' %
         (chk['displacements']['net_recenter_1']['dv'][0],
          chk['displacements']['net_recenter_1']['dv'][1],
          chk['displacements']['net_recenter_1']['norm'],
          chk['displacements']['net_recenter_1']['arcsec'])),
        ('net change ep.2', '(%.0f, %+.0f) px, |d|=%.0f px = %.0f arcsec*' %
         (chk['displacements']['event_2_jump']['dv'][0],
          chk['displacements']['event_2_jump']['dv'][1],
          chk['displacements']['event_2_jump']['norm'],
          chk['displacements']['event_2_jump']['arcsec'])),
        ('', ''),
        ('steady drift, Huber fit, px/s', ''),
    ]
    for s in segs:
        lines.append(('%s' % s['name'], 'tok %d-%d  v=(%+.2f,%+.2f), |v|=%.2f, '
                      'resid sx=%.1f sy=%.1f px' % (s['tokens'][0], s['tokens'][1], s['vx'],
                                                    s['vy'], s['v_norm'], s['res_x']['sigma_rob'],
                                                    s['res_y']['sigma_rob'])))
    lines += [('', ''), ('* angular values use the nominal 1200 mm / 2.9 um scale', ''),
              ('  (uncalibrated focal length, not an independent plate solution)', '')]
    yy = 908
    for a, b in lines:
        if a:
            d.text((tx, yy), a, fill=(0, 0, 0), font=font(15, True))
            yy += 20
        if b:
            d.text((tx + 4, yy), b, fill=(40, 40, 40), font=font(14))
            yy += 26
    im.save(os.path.join(OUT, 'long-trajectory-sparse.png'))
    print('wrote long-trajectory-sparse.png')

    # ===================================================== cutout before/during/after
    half, up = 80, 3
    rows_tok = [[3041, 3051, 3061, 3078],
                [3089, 3090, 3091, 3094],
                [3097, 3104, 3116, 3120],
                [3130, 3155, 3176, 3185],
                [4501, 4502, 4508, 4517],
                [4534, 4601, 7001, 7092]]
    cells_w = 2 * half * up
    cw, ch = cells_w, cells_w + 44
    W2 = 4 * cw + 40
    H2 = len(rows_tok) * ch + 96
    im2 = Image.new('RGB', (W2, H2), WHITE)
    d2 = ImageDraw.Draw(im2)
    d2.text((20, 12), 'Vega cutouts (native 1:1, 160x160 px, upscaled x3, asinh stretch): '
                      'before / during / after the two long-run episodes', fill=(0, 0, 0), font=font(22, True))
    d2.text((20, 40), 'Red crosshair = measured 12-cell signed-flux centroid (coarse method). '
                      'Yellow = frame searched, source NOT detected (peak contrast < 300; source outside FOV). '
                      'Episodes: 1 = window containing the user-confirmed manual recenter; 2 = large motion, cause unconfirmed. '
                      'Panels are centred on the measured or bracket-interpolated position, so the '
                      'blob is expected near the centre.', fill=(60, 60, 60), font=font(14))
    for ri, toks in enumerate(rows_tok):
        for ci, tok in enumerate(toks):
            r = by_tok.get(tok)
            img = load_frame(tok)
            tlab = (T0 + timedelta(seconds=r['t'])).strftime('%H:%M:%S.%f')[:-4] if r else '?'
            if r and r.get('ok'):
                cx, cy, ok = r['x_native'], r['y_native'], True
                lab = 'tok %d   %s UTC' % (tok, tlab)
                sub = 'measured (%.0f, %.0f) native, cell contrast %.0f' % (cx, cy, r['contrast'])
            else:
                # bracket interpolation between surrounding detected frames
                cand_prev = [q for q in fine_sorted if q.get('ok') and q['idx'] < tok - 1]
                cand_next = [q for q in fine_sorted if q.get('ok') and q['idx'] > tok + 1]
                prev = max(cand_prev, key=lambda q: q['idx'], default=None)
                nxt = min(cand_next, key=lambda q: q['idx'], default=None)
                if prev and nxt:
                    w = (tok - prev['token']) / max(nxt['token'] - prev['token'], 1)
                    cx = prev['x_native'] + w * (nxt['x_native'] - prev['x_native'])
                    cy = prev['y_native'] + w * (nxt['y_native'] - prev['y_native'])
                else:
                    cx, cy = N1 / 2, N2 / 2
                ok = False
                lab = 'tok %d   %s UTC  NOT DETECTED' % (tok, tlab)
                sub = ('peak contrast %.0f < 300: no source anywhere in frame (Vega outside FOV); '
                       'bracket-linear (%.0f,%.0f)' % (r['contrast'] if r else -1, cx, cy))
            panel = cutout_panel(img, cx, cy, half, up, label=lab, sub=sub, ok=ok)
            im2.paste(panel, (20 + ci * cw, 70 + ri * ch))
    im2.save(os.path.join(OUT, 'long-move-cutouts.png'))
    print('wrote long-move-cutouts.png')

    # ===================================================== full-frame context
    ctx = [3041, 3091, 3094, 3116, 3185, 4508, 4517, 4534, 7001]
    ds = 8
    fw, fh = N1 // ds, (N2 // ds) * ds // ds
    fh = (N2 // ds)
    sc = 1.35
    pw, ph = int(fw * sc), int(fh * sc) + 40
    cols_n = 3
    rows_n = math.ceil(len(ctx) / cols_n)
    im3 = Image.new('RGB', (cols_n * (pw + 14) + 20, rows_n * (ph + 12) + 78), WHITE)
    d3 = ImageDraw.Draw(im3)
    d3.text((20, 12), 'Full-frame context (8x8 block mean, asinh stretch): Vega position over the whole '
                      '3856x2180 detector before / during / after the episodes', fill=(0, 0, 0), font=font(22, True))
    d3.text((20, 42), 'Red circle+crosshair = measured Vega centroid. Yellow circled X = frame where no source '
                      'above the detection threshold exists anywhere in the field.', fill=(60, 60, 60), font=font(15))
    for i, tok in enumerate(ctx):
        r = by_tok.get(tok)
        img = load_frame(tok)
        small = img[:fh * ds, :fw * ds].reshape(fh, ds, fw, ds).mean(axis=(1, 3))
        g = gray8(small)
        pim = Image.fromarray(g, 'L').convert('RGB').resize((pw, int(fh * sc)), Image.BILINEAR)
        dd = ImageDraw.Draw(pim)
        if r and r.get('ok'):
            px, py = r['x_native'] / ds * sc, r['y_native'] / ds * sc
            dd.ellipse([px - 22, py - 22, px + 22, py + 22], outline=RED, width=3)
            dd.line([px - 34, py, px - 8, py], fill=RED, width=2)
            dd.line([px + 8, py, px + 34, py], fill=RED, width=2)
            dd.line([px, py - 34, px, py - 8], fill=RED, width=2)
            dd.line([px, py + 8, px, py + 34], fill=RED, width=2)
            cap = 'tok %d  %s UTC  measured (%.0f, %.0f) native  contrast %.0f' % (
                tok, (T0 + timedelta(seconds=r['t'])).strftime('%H:%M:%S'), r['x_native'], r['y_native'],
                r['contrast'])
            capcol = (0, 0, 0)
        else:
            cx = pw / 2; cy = int(fh * sc / 2)
            dd.line([cx - 26, cy - 26, cx + 26, cy + 26], fill=(230, 170, 0), width=4)
            dd.line([cx - 26, cy + 26, cx + 26, cy - 26], fill=(230, 170, 0), width=4)
            cap = 'tok %d  %s UTC  NO SOURCE DETECTED anywhere (peak contrast %.0f): Vega outside FOV' % (
                tok, (T0 + timedelta(seconds=r['t'])).strftime('%H:%M:%S'), r['contrast'])
            capcol = (150, 90, 0)
        dd.rectangle([0, 0, pw - 1, int(fh * sc) - 1], outline=(0, 0, 0))
        col, row = i % cols_n, i // cols_n
        ox, oy = 20 + col * (pw + 14), 70 + row * (ph + 12)
        im3.paste(pim, (ox, oy))
        d3.text((ox, oy + int(fh * sc) + 4), cap, fill=capcol, font=font(14))
    im3.save(os.path.join(OUT, 'long-frame-context.png'))
    print('wrote long-frame-context.png')


if __name__ == '__main__':
    main()
