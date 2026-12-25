# New tool: two-frame plate-solve alignment check

Add a tool to your workflow that measures my equatorial platform's polar-axis error (and, optionally, its tracking rate) from TWO plate-solved frames. You guide me through choosing the frames, I solve them in ASTAP and paste the results, and you compute and explain the correction. Follow the existing rules in this repo (raw data is read-only, keep measured facts separate from inferences, never change controller settings yourself).

## Context (data I have supplied, not verified by you)

- Platform: Reiner Vogel-type with vertical north sectors, a south pivot and a single driven RA axis (OnStepX on a FYSETC E4). It can only travel about ±12° in total, so there is no 90° rotation.
- Site (balcony): latitude 45.394° N, longitude 75.715° W. The platform was built for latitude 45.27889°. No view of Polaris from the balcony.
- Camera: SVBONY SV705C, 3856×2180, 2.9 µm pixels, RAW16 Bayer, captured with AstroDMx on macOS. Nominal scale 0.4985″/px. ASTAP has measured 0.5001″/px (effective focal length ≈ 1196 mm). Field ≈ 0.53° × 0.30°.
- Solver: ASTAP on macOS with the D80 database. CLI path: `/Applications/ASTAP.app/Contents/MacOS/astap`.

## Two modes

1. **Slew pair (preferred, for polar alignment).** Frame A, then a quick platform slew of 8–15° (OnStepX goto or a manual slew), wait about 5 s to settle, then frame B. Nothing else may move between them: telescope, Dobsonian bearings, camera or base. Because the interval is short, Earth rotation is corrected exactly and other motions (Dob creep, wind) are negligible.
2. **Tracking pair (diagnostic).** Two frames from one continuous tracking run, ideally ≥10 min apart, with no re-centring between them. This gives the tracking rate and a rough axis estimate. It is much more sensitive to non-platform motion: a few arcminutes of stray motion over a 3–4° rotation can shift the axis estimate by degrees. Label it as rough.

## Step 1: Help me choose the frames

- Use **original captures only** (in AstroDMx they are named like `name__000400__HH-MM-SS__data.fits`). Never use `r_*` files (Siril-registered: shifted and rotated) or converted copies.
- Prefer exposures of ≥1 s, or whatever gives **at least 30 detectable stars**. Solving can work with about 10–15 stars, but it is slow and fragile. 50 ms Vega frames do not solve. Avoid frames with large saturated areas or clouds.
- Read `DATE-OBS` (UTC, exposure start) and `EXPTIME` from each FITS header. The frame time is `DATE-OBS + EXPTIME/2`.
- **Tracking mode:** verify there was no re-centring or jump between the two frames. Cross-correlate frames sampled about every 30 s after removing the fixed-pattern noise (subtract the per-pixel median of the samples first, otherwise hot pixels lock the correlation at zero shift). The shift should be smooth with no steps. If there is a step, choose frames on the same side of it.
- **Slew mode:** check the FITS timestamps are about 30–120 s apart and confirm with me that nothing was touched except the slew.

## Step 2: Ask me to plate-solve both frames

Give me the exact command for each frame (it writes a `.wcs` file next to the image without changing the FITS):

```
/Applications/ASTAP.app/Contents/MacOS/astap -f "<full path>.fits" -ra <hint RA hours> -spd <hint Dec + 90> -fov 0.30 -r 30 -z 2 -wcs
```

If I don't know the target, use `-r 180` (blind search; takes 1–2 min). Accept either form of input:

**A. Preferred:** read the `.wcs` file (or header lines I paste): `CRVAL1`, `CRVAL2`, `CRPIX1`, `CRPIX2`, `CD1_1`, `CD1_2`, `CD2_1`, `CD2_2`. Use these directly as a standard FITS TAN WCS.

**B. Fallback:** the two ASTAP GUI log lines, for example:
```
Solution["] x:=0.498638x+ -0.037888y+ -918.758360,  y:=-0.038139x+ -0.498595y+ 616.002307
Solution found: 18: 53  42.91	+33° 10  04.2	 Solved in 115.3 sec. ...
```
Parse the centre RA/Dec and the coefficients `x := a·x + b·y + c`, `y := d·x + e·y + f` (arcseconds). For this camera and AstroDMx pipeline, the verified mapping to a FITS WCS is:
- CRVAL = the "Solution found" RA/Dec (the image centre), CRPIX = (W/2 + 0.5, H/2 + 0.5)
- **CD (deg/px) = [[−a, −b], [d, e]] / 3600**. The first row is negated: ASTAP's log x′ points west.

This sign was confirmed on 2026-09-17 data: the WCS-predicted star shift between two frames, (−773, +1812) px, matched the image cross-correlation, (−760, +1818) px. With the signs as logged, the prediction was (+1002, +1696), which is wrong. On first use with any new camera, software or orientation, repeat this check and stop if the prediction doesn't match.

Never let me use ASTAP "File → Save" on raw files; it overwrites the original.

## Step 3: Compute

1. For each frame, build its WCS, map the image centre and two offset pixels (+500 px in x, +500 px in y) to ICRS, then transform them to an Earth-fixed **HADec** frame (astropy `HADec`, obstime = frame time, site location, **no refraction**). This applies precession and nutation; do not compare J2000 coordinates with the current pole.
2. Build a right-handed orthonormal attitude matrix A = [e_x, e_y, c]: c = centre unit vector, e_x = the x-offset direction orthogonalised against c, e_y = c × e_x.
3. Platform rotation R = A_B · A_Aᵀ. Rotation angle θ = arccos((tr R − 1)/2). Axis = normalised (R₃₂−R₂₃, R₁₃−R₃₁, R₂₁−R₁₂); flip its sign if it points to negative declination.
4. Express the axis in HADec: hour angle H and declination δ_ax. Total pole error ε = 90° − δ_ax.
   - Altitude error = ε·cos H (positive means the axis is **too high**)
   - Azimuth error on the sky = ε·sin H (positive means the axis points **west** of the pole); azimuth angle error = that ÷ cos(latitude).
5. **Tracking mode only:** rate ratio = θ / (Δt × 15.0411″/s). Above 1 means the platform is running fast. Suggest a steps/degree change only as a conditional note (new = current active value ÷ ratio), and only if the active value is confirmed.
6. **Uncertainty:** with about 1′ of attitude noise, axis error ≈ 1′ ÷ θ (rad). For example, 10° gives about 6′ and 3.8° about 15′. Report it. Warn if θ < 5° (slew mode) or if any extra motion is suspected.
7. **Sanity checks:** both solved scales within 0.5% of each other and of 0.5001″/px; θ is plausible (slew mode: matches the commanded slew within about 10%); the axis is within about 20° of the pole. Stop and explain if any check fails.

Reference implementation (verified against the 2026-09-17 test case below):

```python
import numpy as np, astropy.units as u
from astropy.wcs import WCS
from astropy.time import Time
from astropy.coordinates import SkyCoord, EarthLocation, HADec, CartesianRepresentation

LOC = EarthLocation(lat=45.394*u.deg, lon=-75.715*u.deg, height=100*u.m)
W, H = 3856, 2180

def attitude(crval, cd_deg, t_utc, crpix=(W/2+0.5, H/2+0.5)):
    w = WCS(naxis=2); w.wcs.ctype = ['RA---TAN', 'DEC--TAN']
    w.wcs.crval = crval; w.wcs.crpix = crpix; w.wcs.cd = np.array(cd_deg)
    px = np.array([crpix, (crpix[0]+500, crpix[1]), (crpix[0], crpix[1]+500)])
    s = w.all_pix2world(px, 1)
    sc = SkyCoord(s[:, 0]*u.deg, s[:, 1]*u.deg, frame='icrs')
    v = sc.transform_to(HADec(obstime=Time(t_utc, scale='utc'), location=LOC)).cartesian.xyz.value.T
    c = v[0]; ex = v[1]-c; ex -= c*np.dot(ex, c); ex /= np.linalg.norm(ex)
    return np.array([ex, np.cross(c, ex), c]).T

def axis_error(A1, A2, t_mid):
    R = A2 @ A1.T
    theta = np.degrees(np.arccos(np.clip((np.trace(R)-1)/2, -1, 1)))
    ax = np.array([R[2,1]-R[1,2], R[0,2]-R[2,0], R[1,0]-R[0,1]]); ax /= np.linalg.norm(ax)
    frame = HADec(obstime=Time(t_mid), location=LOC)
    sc = SkyCoord(CartesianRepresentation(*ax), frame=frame)
    if sc.dec.deg < 0:
        sc = SkyCoord(CartesianRepresentation(*(-ax)), frame=frame)
    Hr = np.radians(sc.ha.to(u.hourangle).value*15); eps = 90 - sc.dec.deg
    lat = np.radians(LOC.lat.deg)
    return dict(theta_deg=theta, axis_ha_h=sc.ha.to(u.hourangle).value, axis_dec=sc.dec.deg,
                pole_err_deg=eps, alt_err_deg=eps*np.cos(Hr),
                az_err_sky_deg_west=eps*np.sin(Hr), az_err_angle_deg_west=eps*np.sin(Hr)/np.cos(lat))
```

## Step 4: Turn it into a physical correction

- On first use, ask me for the base geometry and store it: the horizontal distance from the pivot (or the base's rotation point) to the foot I would push for azimuth (L_az), and the north–south distance between the south support and the north feet line (L_alt). Ask whether the feet are adjustable.
- Azimuth: move the reference foot by L_az × tan(az angle error), with the direction stated in plain words ("turn the base anticlockwise as seen from above", i.e. move the north end east, for an axis pointing west).
- Altitude: change the north end height by L_alt × tan(alt error) ("lower the north end by X mm" if the axis is too high).
- Recommend applying **one correction**, re-measuring with a new slew pair, and iterating. For corrections over 2°, apply about half and re-measure. Target: total error under 0.5°; it's fine to stop there (I image with 0.5–2 s subs).
- Mark the final foot positions on the floor (tape) so the next session starts aligned.

## Output each time

A short table with: frame names and UTC times, θ, rate ratio (tracking mode), axis HA/Dec, total error, altitude and azimuth errors with uncertainty, the physical correction in mm with directions, and a list of the checks that passed or failed. Save the inputs and results as JSON next to the session's analysis folder. Keep "measured", "computed" and "assumption" clearly labelled.

## Regression test (must reproduce)

2026-09-17, tracking pair, M57, `nebula/2026-09-17/ring/00h49m37s/`:
- Frame A `ring__000400__00-56-17__data.fits`, t = 2026-09-17T04:56:17.216 UTC; log: centre 18:53:42.91 +33°10′04.2″, a=0.498638 b=−0.037888 d=−0.038139 e=−0.498595
- Frame B `ring__001300__01-11-20__data.fits`, t = 2026-09-17T05:11:19.553 UTC; log: centre 18:53:07.45 +33°24′42.8″, a=0.498922 b=−0.032647 d=−0.032697 e=−0.498691
- Expected: θ ≈ 4.30° (sidereal for the interval = 3.77°, so rate ratio ≈ 1.14), axis HA ≈ +3.18 h, Dec ≈ 82.31°, total error ≈ 7.7°, altitude error ≈ +5.2° (too high), azimuth ≈ 8.1° west. Predicted star shift (−773, +1812) px against the measured (−760, +1818) px. This is a tracking pair, so treat these as rough (±1–2°). It is historical; the base has been moved since.
