"""Phase C: robust segment fits, event bracketing, per-frame jitter stats and
annotated verification PNGs for the long ON run.

Inputs (own outputs only): sparse_raw.json, fine_scan.json.
Writes: long_check.json, long-trajectory-sparse.png, long-move-cutouts.png,
long-frame-context.png.  Read-only on the FITS sources.
"""
import sys, os, glob, json, math
sys.dont_write_bytecode = True
import numpy as np
from datetime import datetime, timezone, timedelta
from PIL import Image, ImageDraw, ImageFont

CWD = os.getcwd()
LONGDIR = os.path.join(CWD, 'tracking-on-long', '23h52m32s')
OUT = os.path.join(CWD, 'analysis', 'verification', 'long')
N1, N2, HDR = 3856, 2180, 5760
SCALE = 206264.80624709636 * 0.0029 / 1200.0   # arcsec per native pixel (nominal)
T0 = datetime.fromisoformat('2026-10-07T03:52:32.086')   # first frame DATE-OBS (UTC)
FONT = '/System/Library/Fonts/Supplemental/Arial.ttf'
FONTB = '/System/Library/Fonts/Supplemental/Arial Bold.ttf'


def font(sz, bold=False):
    return ImageFont.truetype(FONTB if bold else FONT, sz)


# ---------------------------------------------------------------- data loading
def rel_t(date_obs):
    return (datetime.fromisoformat(date_obs) - T0).total_seconds()


def load_data():
    files = sorted(glob.glob(os.path.join(LONGDIR, '*.fits')))
    sparse = json.load(open(os.path.join(OUT, 'sparse_raw.json')))
    fine = json.load(open(os.path.join(OUT, 'fine_scan.json')))
    for r in sparse + fine:
        r['t'] = rel_t(r['date_obs'])
    sparse = [r for r in sparse if r.get('x_native')]
    return files, sparse, fine


# ------------------------------------------------------------------ statistics
def huber_line(t, y, c=1.345, iters=40):
    t = np.asarray(t, float); y = np.asarray(y, float)
    A = np.column_stack([t - t.mean(), np.ones_like(t)])
    w = np.ones_like(t)
    for _ in range(iters):
        W = np.sqrt(w)[:, None]
        beta, *_ = np.linalg.lstsq(A * W, y * np.sqrt(w), rcond=None)
        r = y - A @ beta
        s = 1.4826 * np.median(np.abs(r - np.median(r)))
        if s <= 0:
            break
        w = np.minimum(1.0, (c * s / np.maximum(np.abs(r), 1e-9)))
    r = y - A @ beta
    s = 1.4826 * np.median(np.abs(r - np.median(r)))
    denom = np.sum((t - t.mean()) ** 2)
    se = s / math.sqrt(denom) if denom > 0 else float('nan')
    return dict(slope=float(beta[0]), intercept=float(beta[1] - beta[0] * t.mean()),
                sigma_rob=float(s), rms=float(np.sqrt(np.mean(r ** 2))),
                se_slope=float(se), t0=float(t.mean()), res=r, t=t, y=y)


def resid_stats(res):
    res = np.asarray(res, float)
    return dict(rms=float(np.sqrt(np.mean(res ** 2))),
                sigma_rob=float(1.4826 * np.median(np.abs(res - np.median(res)))),
                p95_abs=float(np.percentile(np.abs(res), 95)),
                max_abs=float(np.max(np.abs(res))))


def segment_report(rows, name):
    t = np.array([r['t'] for r in rows]); x = np.array([r['x_native'] for r in rows])
    y = np.array([r['y_native'] for r in rows])
    fx = huber_line(t, x); fy = huber_line(t, y)
    rad = np.hypot(fx['res'], fy['res'])
    return dict(name=name, tokens=[rows[0]['token'], rows[-1]['token']],
                t=[float(t[0]), float(t[-1])], n=len(rows),
                x0=float(x[0]), y0=float(y[0]), x1=float(x[-1]), y1=float(y[-1]),
                vx=fx['slope'], vy=fy['slope'],
                v_norm=float(np.hypot(fx['slope'], fy['slope'])),
                v_angle_deg=float(math.degrees(math.atan2(fy['slope'], fx['slope']))),
                se_vx=fx['se_slope'], se_vy=fy['se_slope'],
                res_x=resid_stats(fx['res']), res_y=resid_stats(fy['res']),
                res_rad=resid_stats(rad),
                rad_p95=float(np.percentile(rad, 95)),
                coef=dict(x=(fx['slope'], fx['intercept']), y=(fy['slope'], fy['intercept'])))


# ------------------------------------------------------------------ image tools
def load_frame(path):
    u = np.fromfile(path, dtype='>u2', count=N1 * N2, offset=HDR)
    return np.bitwise_xor(u, np.uint16(0x8000)).astype(np.float32).reshape(N2, N1)


def gray8(a):
    d = a - np.median(a)
    m = max(float(d.max()), -float(d.min()), 1.0)
    s = np.arcsinh(d / 50.0) / np.arcsinh(m / 50.0)
    return np.clip(128 + 127 * s, 0, 255).astype(np.uint8)


def cutout_panel(img, cx, cy, half=80, up=3, label='', sub='', ok=True):
    x0, y0 = int(round(cx - half)), int(round(cy - half))
    x0 = max(0, min(x0, N1 - 2 * half)); y0 = max(0, min(y0, N2 - 2 * half))
    sub_a = img[y0:y0 + 2 * half, x0:x0 + 2 * half]
    g = gray8(sub_a)
    im = Image.fromarray(g, 'L').convert('RGB').resize((2 * half * up, 2 * half * up), Image.NEAREST)
    d = ImageDraw.Draw(im)
    px = (cx - x0) * up; py = (cy - y0) * up
    col = (255, 40, 40) if ok else (255, 200, 0)
    if 0 <= px < im.width and 0 <= py < im.height:
        d.line([px - 22, py, px - 6, py], fill=col, width=2)
        d.line([px + 6, py, px + 22, py], fill=col, width=2)
        d.line([px, py - 22, px, py - 6], fill=col, width=2)
        d.line([px, py + 6, px, py + 22], fill=col, width=2)
        d.ellipse([px - 24, py - 24, px + 24, py + 24], outline=col, width=1)
    else:
        d.text((8, 8), 'predicted centre outside panel', fill=col, font=font(16))
    # border and captions
    d.rectangle([0, 0, im.width - 1, im.height - 1], outline=(60, 60, 60), width=2)
    d.rectangle([0, 0, im.width - 1, 26], fill=(0, 0, 0))
    d.text((5, 4), label, fill=(255, 255, 255), font=font(17, True))
    d.rectangle([0, im.height - 40, im.width - 1, im.height - 1], fill=(0, 0, 0))
    d.text((5, im.height - 38), sub, fill=(210, 255, 210) if ok else (255, 210, 120), font=font(15))
    return im


# ------------------------------------------------------------------------ main
def main():
    files, sparse, fine = load_data()
    print('sparse', len(sparse), 'fine', len(fine))
    res = {'t0_utc': T0.isoformat(timespec='milliseconds'),
           't0_local': '2026-10-06T23:52:32.086',
           'scale_arcsec_per_native_px': SCALE,
           'n_sparse': len(sparse), 'n_fine': len(fine)}

    # ---- segments defined on sparse samples, event windows excluded (see events below)
    def sel_s(a, b):
        return [r for r in sparse if a <= r['token'] <= b]
    segs = [segment_report(sel_s(1, 3050), 'pre-event-1'),
            segment_report(sel_s(3214, 4490), 'between-events'),
            segment_report(sel_s(4560, 7092), 'post-event-2')]
    res['segments'] = segs
    for s in segs:
        print('SEG %-22s tok %5d-%5d n=%3d  vx=%+.3f vy=%+.3f |v|=%.3f px/s  '
              'sx=%.2f sy=%.2f rad95=%.2f' %
              (s['name'], s['tokens'][0], s['tokens'][1], s['n'], s['vx'], s['vy'],
               s['v_norm'], s['res_x']['sigma_rob'], s['res_y']['sigma_rob'], s['rad_p95']))

    # ---- per-frame fine scan: events, out-of-frame gaps, stable-window jitter
    fine_sorted = sorted(fine, key=lambda r: r['idx'])
    groups = []
    for r in fine_sorted:
        if groups and r['idx'] == groups[-1][-1]['idx'] + 1:
            groups[-1].append(r)
        else:
            groups.append([r])
    events = []
    jitter = []
    for gp in groups:
        ok = [r for r in gp if r.get('ok')]
        steps = [(gp[i]['t'], np.hypot(gp[i]['x_native'] - gp[i - 1]['x_native'],
                                       gp[i]['y_native'] - gp[i - 1]['y_native']),
                  gp[i]['token']) for i in range(1, len(gp))
                 if gp[i].get('ok') and gp[i - 1].get('ok')]
        if not steps:
            continue
        mags = np.array([s[1] for s in steps])
        scale = 1.4826 * np.median(np.abs(mags - np.median(mags)))
        big = [s for s in steps if s[1] > max(20.0, 10 * scale)]
        fail = [r['token'] for r in gp if not r.get('ok')]
        g = dict(tokens=[gp[0]['token'], gp[-1]['token']],
                 t=[gp[0]['t'], gp[-1]['t']],
                 step_median_robscale=float(scale),
                 max_step=float(mags.max()), n_big=len(big),
                 n_fail=len(fail), fail_tokens=fail[:12],
                 big_steps=[dict(t=float(s[0]), mag=float(s[1]), token=s[2]) for s in big[:12]])
        events.append(g)
        # stable (quiet) window jitter: frames whose step magnitude < 3*something
        if len(big) <= 2 and len(ok) > 30:
            t = np.array([r['t'] for r in ok]); x = np.array([r['x_native'] for r in ok])
            y = np.array([r['y_native'] for r in ok])
            fx = huber_line(t, x); fy = huber_line(t, y)
            jitter.append(dict(tokens=[ok[0]['token'], ok[-1]['token']],
                               t=[float(t[0]), float(t[-1])], n=len(ok),
                               drift_vx=fx['slope'], drift_vy=fy['slope'],
                               sigma_x=fx['sigma_rob'], sigma_y=fy['sigma_rob'],
                               rad95=float(np.percentile(np.hypot(fx['res'], fy['res']), 95)),
                               x_med=float(np.median(x)), y_med=float(np.median(y))))
    res['fine_groups'] = events
    res['stable_window_jitter'] = jitter
    for j in jitter:
        print('JITTER tok %5d-%5d n=%2d med=(%7.1f,%7.1f) sx=%.2f sy=%.2f rad95=%.2f' %
              (j['tokens'][0], j['tokens'][1], j['n'], j['x_med'], j['y_med'],
               j['sigma_x'], j['sigma_y'], j['rad95']))

    # ---- pre / post pointing plateaus and net displacement
    def plateau(a, b):
        rs = [r for r in fine_sorted if a <= r['token'] <= b and r.get('ok')]
        x = np.array([r['x_native'] for r in rs]); y = np.array([r['y_native'] for r in rs])
        return dict(tokens=[rs[0]['token'], rs[-1]['token']], t=[rs[0]['t'], rs[-1]['t']],
                    n=len(rs), x=float(np.median(x)), y=float(np.median(y)),
                    sx=float(1.4826 * np.median(np.abs(x - np.median(x)))),
                    sy=float(1.4826 * np.median(np.abs(y - np.median(y)))))

    pre = plateau(3041, 3055)
    mid = plateau(3185, 3213)
    post = plateau(4534, 4562)
    dv1 = np.array([mid['x'] - pre['x'], mid['y'] - pre['y']])
    dv2 = np.array([post['x'] - mid['x'], post['y'] - mid['y']])
    res['plateaus'] = dict(pre_move=pre, after_event_1=mid, after_event_2=post)
    res['displacements'] = dict(
        net_recenter_1=dict(dv=dv1.tolist(), norm=float(np.hypot(*dv1)),
                            arcsec=float(np.hypot(*dv1) * SCALE),
                            from_t=pre['t'][1], to_t=mid['t'][0]),
        event_2_jump=dict(dv=dv2.tolist(), norm=float(np.hypot(*dv2)),
                          arcsec=float(np.hypot(*dv2) * SCALE),
                          from_t=mid['t'][1], to_t=post['t'][0]))
    print('pre  plateau', pre)
    print('mid  plateau', mid)
    print('post plateau', post)
    print('net recenter dv = (%.1f, %.1f) |d|=%.1f px = %.1f arcsec' %
          (dv1[0], dv1[1], np.hypot(*dv1), np.hypot(*dv1) * SCALE))
    print('event2 dv      = (%.1f, %.1f) |d|=%.1f px = %.1f arcsec' %
          (dv2[0], dv2[1], np.hypot(*dv2), np.hypot(*dv2) * SCALE))

    # ---- out-of-frame intervals (from fail tokens)
    fails = [r for r in fine_sorted if not r.get('ok')]
    res['out_of_frame'] = [dict(token=r['token'], t=r['t'], utc=r['date_obs'],
                                local=(datetime.fromisoformat(r['date_obs']) + timedelta(hours=-4)).isoformat()) for r in fails]
    if fails:
        print('out-of-frame frames:', [r['token'] for r in fails])

    # ---- source morphology on representative frames (broad source, not a hot pixel)
    def cell_sums(img):
        return img.reshape(N2 // 2, 2, N1 // 2, 2).sum(axis=(1, 3))

    morph = []
    for tok in [3051, 3091, 3106, 3185, 3616, 4491, 4492, 4517, 4534, 4601, 6952, 7001, 7092]:
        r = next((q for q in fine_sorted if q['token'] == tok), None)
        if r is None:
            continue
        img = load_frame(files[tok - 1])
        n_clip = int((img >= 65520).sum())
        n_bright = int((img >= 32768).sum())
        c = cell_sums(img)
        cx, cy = r['cx'], r['cy']
        w = 20
        x0 = max(0, int(cx - w)); x1 = min(c.shape[1], int(cx + w + 1))
        y0 = max(0, int(cy - w)); y1 = min(c.shape[0], int(cy + w + 1))
        sub = c[y0:y1, x0:x1]
        yy, xx = np.mgrid[y0:y1, x0:x1]
        rr = np.hypot(xx - cx, yy - cy)
        ann = (rr >= 14) & (rr <= 19)
        if ann.sum() < 40:
            continue
        bg = float(np.median(sub[ann]))
        d_ = sub - bg
        m = rr <= 6
        tot = float(d_[m].sum())
        mx = float((d_[m] * xx[m]).sum() / tot)
        my = float((d_[m] * yy[m]).sum() / tot)
        rms = float(np.sqrt(((d_[m] * ((xx[m] - mx) ** 2 + (yy[m] - my) ** 2)).sum()) / tot))
        morph.append(dict(token=tok, t=r['t'], bg_cell=bg, peak_cell_over_bg=float(d_[m].max()),
                          flux_cell=tot, fine_cx=mx, fine_cy=my, n_clip=n_clip, n_bright=n_bright,
                          offset_from_coarse_native=float(np.hypot(2 * (mx - cx), 2 * (my - cy))),
                          rms_radius_native=2 * rms, fwhm_equiv_native=2 * 2.355 * rms))
    res['source_morphology'] = morph
    for m in morph:
        print('MORPH tok %5d t=%7.2f peak_cell_bg=%8.0f flux=%9.0f rms_rad=%5.1f px '
              'fwhm_eq=%5.1f px  |fine-coarse|=%.2f px  n_clip=%2d n_bright=%2d' %
              (m['token'], m['t'], m['peak_cell_over_bg'], m['flux_cell'],
               m['rms_radius_native'], m['fwhm_equiv_native'], m['offset_from_coarse_native'],
               m['n_clip'], m['n_bright']))
    cl = [m['offset_from_coarse_native'] for m in morph if m['n_clip'] > 0]
    un = [m['offset_from_coarse_native'] for m in morph if m['n_clip'] == 0]
    res['method_offset_summary'] = dict(
        clipped_native_px=[sorted(cl), float(np.median(cl)) if cl else None],
        unclipped_native_px=[sorted(un), float(np.median(un)) if un else None])
    print('coarse-vs-aperture centroid offset: clipped frames median %.2f px (%d frames), '
          'unclipped median %.2f px (%d frames)' %
          (np.median(cl) if cl else -1, len(cl), np.median(un) if un else -1, len(un)))

    # ---- half-segment slope comparison (curvature / non-linearity check)
    def half(name, rows):
        h = len(rows) // 2
        a = segment_report(rows[:h], name + '-firsthalf')
        b = segment_report(rows[h:], name + '-secondhalf')
        return dict(name=name, first=a, second=b,
                    dv=[b['vx'] - a['vx'], b['vy'] - a['vy']])
    splits = [half('pre-event-1', sel_s(1, 3050)),
              half('between-events', sel_s(3214, 4490)),
              half('post-event-2', sel_s(4560, 7092))]
    res['half_segments'] = splits
    for s in splits:
        print('HALF %-14s v1=(%+.3f,%+.3f) v2=(%+.3f,%+.3f) dv=(%+.3f,%+.3f) px/s' %
              (s['name'], s['first']['vx'], s['first']['vy'], s['second']['vx'],
               s['second']['vy'], s['dv'][0], s['dv'][1]))

    # ---- formal centroid uncertainty level (coarse method)
    ex = np.array([r['ex'] for r in fine_sorted if r.get('ok')])
    ey = np.array([r['ey'] for r in fine_sorted if r.get('ok')])
    res['formal_centroid_error'] = dict(ex_median=float(np.median(ex)),
                                        ey_median=float(np.median(ey)),
                                        ex_p95=float(np.percentile(ex, 95)),
                                        ey_p95=float(np.percentile(ey, 95)),
                                        note='cells *2 = native px')
    print('formal centroid err (native px): ex_med=%.3f ey_med=%.3f ex95=%.3f ey95=%.3f' %
          (2 * res['formal_centroid_error']['ex_median'], 2 * res['formal_centroid_error']['ey_median'],
           2 * res['formal_centroid_error']['ex_p95'], 2 * res['formal_centroid_error']['ey_p95']))

    json.dump(res, open(os.path.join(OUT, 'long_check.json'), 'w'), indent=1)
    print('wrote long_check.json')


if __name__ == '__main__':
    main()
