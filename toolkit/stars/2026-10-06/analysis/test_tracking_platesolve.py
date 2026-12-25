"""Regressions for the two-frame plate-solve alignment tool.

Pure-numpy tests always run; the astropy-dependent regressions (the 2026-09-17
M57 reproduction and the synthetic attitude round trip) skip cleanly when
astropy is not installed. Synthetic FITS captures live in temporary
directories; no real capture is written. ``EkosFixtureSolveTests`` additionally
needs the north-align self-test fixture and a real ASTAP solver (both on the Pi;
``ADP_FIXTURE`` overrides the fixture path) and skips cleanly without them.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

import platesolve_alignment as cli
import tracking_platesolve as tp

try:  # astropy is an optional dependency of the test process
    import astropy  # noqa: F401
    HAVE_ASTROPY = True
except ImportError:  # pragma: no cover - environment only
    HAVE_ASTROPY = False

SITE = dict(tp.SITE_DEFAULTS)
W, H = 3856, 2180

LOG_A = ('Solution["] x:=0.498638x+ -0.037888y+ -918.758360,  y:=-0.038139x+ -0.498595y+ 616.002307\n'
         'Solution found: 18: 53  42.91\t+33\u00b0 10  04.2\t Solved in 115.3 sec.')
LOG_B = ('Solution["] x:=0.498922x+ -0.032647y+ -903.807323,  y:=-0.032697x+ -0.498691y+ -192.976691\n'
         'Solution found: 18: 53  07.45\t+33\u00b0 24  42.8\t Solved in 45.1 sec.')
TIME_A = "2026-09-17T04:56:17.216"
TIME_B = "2026-09-17T05:11:19.553"


def write_synthetic_fits(path, pixels, *, date_obs, exposure=1.0):
    height, width = pixels.shape
    cards = [f"{'SIMPLE':<8}= {'T':>20}",
             f"{'BITPIX':<8}= {16:>20}",
             f"{'NAXIS':<8}= {2:>20}",
             f"{'NAXIS1':<8}= {width:>20}",
             f"{'NAXIS2':<8}= {height:>20}",
             f"{'EXPTIME':<8}= {exposure:>20}",
             f"{'DATE-OBS':<8}= '{date_obs}'",
             f"{'END':<8}"]
    header = "".join(card.ljust(80) for card in cards)
    header += " " * (-len(header) % 2880)
    data = np.asarray(pixels, dtype=">i2").tobytes()
    data += b"\x00" * (-len(data) % 2880)
    Path(path).write_bytes(header.encode("ascii") + data)


def star_field(rng, height, width, *, nstars=60):
    field = 1000.0 + rng.normal(0.0, 5.0, (height, width))
    for y, x, amp in zip(rng.integers(6, height - 6, nstars), rng.integers(6, width - 6, nstars),
                         rng.uniform(800.0, 6000.0, nstars)):
        yy, xx = np.mgrid[y - 4:y + 5, x - 4:x + 5]
        field[yy, xx] += amp * np.exp(-((yy - y) ** 2 + (xx - x) ** 2) / (2 * 1.5 ** 2))
    field[3, 5] = 31000.0     # fixed hot pixels: the FPN the median subtraction must remove
    field[11, 20] = 30500.0
    return np.clip(field, 0, 32000).astype(np.int16)


def wcs_from_attitude(attitude, t_unix, site=SITE, scale_arcsec=0.5001):
    """WCS for a constructed HADec attitude, exact enough for a round trip.

    Gnomonic projection preserves the direction from the tangent point, so a CD
    built from the attitude's column directions reproduces them when the tool
    reconstructs the attitude at the same epoch. The columns are converted to
    ICRS first: the FITS CD refers to the ICRS chart's east/north basis, which
    is not the HADec chart's own east/north (the frames' poles differ by
    precession, a 0.15-degree difference at this epoch).
    """
    ns = tp._astropy()
    frame = ns["HADec"](obstime=ns["Time"](t_unix, format="unix", scale="utc"), location=tp._site_location(site))

    def to_icrs(vector):
        return ns["SkyCoord"](ns["CartesianRepresentation"](*vector), frame=frame) \
            .transform_to("icrs").cartesian.xyz.value

    centre_icrs = to_icrs(attitude[:, 2])
    ex_icrs = to_icrs(attitude[:, 0])
    ey_icrs = to_icrs(attitude[:, 1])
    sky_centre = ns["SkyCoord"](ns["CartesianRepresentation"](*centre_icrs), frame="icrs")
    eps = 1e-5 * ns["u"].rad

    def direction(ra, dec):
        return ns["SkyCoord"](ra, dec, frame="icrs").cartesian.xyz.value

    east = direction(sky_centre.ra + eps, sky_centre.dec) - direction(sky_centre.ra - eps, sky_centre.dec)
    east /= np.linalg.norm(east)
    north = direction(sky_centre.ra, sky_centre.dec + eps) - direction(sky_centre.ra, sky_centre.dec - eps)
    north /= np.linalg.norm(north)
    k = scale_arcsec / 3600.0
    cd = [[k * float(np.dot(ex_icrs, east)), k * float(np.dot(ey_icrs, east))],
          [k * float(np.dot(ex_icrs, north)), k * float(np.dot(ey_icrs, north))]]
    return {"crval": [float(sky_centre.ra.deg), float(sky_centre.dec.deg)],
            "crpix": [W / 2 + 0.5, H / 2 + 0.5], "cd": cd, "scale_arcsec_px": scale_arcsec,
            "date_obs": None, "exposure_s": None, "width": W, "height": H, "source": "synthetic attitude"}


def synthetic_attitudes(*, ha_hours, dec_deg, t_unix, centre_icrs=(280.0, 33.0)):
    """Camera attitude and platform axis for an axis at a known HADec direction."""
    ns = tp._astropy()
    frame = ns["HADec"](obstime=ns["Time"](t_unix, format="unix", scale="utc"), location=tp._site_location(SITE))
    axis = ns["SkyCoord"](ha=ha_hours * 15.0 * ns["u"].deg, dec=dec_deg * ns["u"].deg, frame=frame) \
        .cartesian.xyz.value
    centre = ns["SkyCoord"](centre_icrs[0] * ns["u"].deg, centre_icrs[1] * ns["u"].deg, frame="icrs") \
        .transform_to(frame).cartesian.xyz.value
    ex = np.cross(axis, centre)
    ex /= np.linalg.norm(ex)
    ey = np.cross(centre, ex)
    return np.array([ex, ey, centre]).T, axis


def rotation_about(axis, angle_deg):
    angle = math.radians(angle_deg)
    x, y, z = axis
    return np.array([
        [math.cos(angle) + x * x * (1 - math.cos(angle)),
         x * y * (1 - math.cos(angle)) - z * math.sin(angle),
         x * z * (1 - math.cos(angle)) + y * math.sin(angle)],
        [y * x * (1 - math.cos(angle)) + z * math.sin(angle),
         math.cos(angle) + y * y * (1 - math.cos(angle)),
         y * z * (1 - math.cos(angle)) - x * math.sin(angle)],
        [z * x * (1 - math.cos(angle)) - y * math.sin(angle),
         z * y * (1 - math.cos(angle)) + x * math.sin(angle),
         math.cos(angle) + z * z * (1 - math.cos(angle))]])


def three_frame_triplet(*, ha_hours, dec_deg, t0, theta1_deg, theta2_deg, interval_s=60.0,
                        inject_axis_deg=None, roll_deg=0.0):
    """Three synthetic attitudes exactly rotating about a known platform axis.

    ``inject_axis_deg`` adds an extra rotation about an axis perpendicular to the
    platform axis on frame C only (stray-motion simulation); ``roll_deg`` rotates
    frame B's CD matrix in the image plane (CD error simulation).
    """
    attitude_a, axis = synthetic_attitudes(ha_hours=ha_hours, dec_deg=dec_deg, t_unix=t0)
    attitude_b = rotation_about(axis, theta1_deg) @ attitude_a
    attitude_c = rotation_about(axis, theta2_deg) @ attitude_b
    if inject_axis_deg is not None:
        injection_axis = np.cross(axis, attitude_c[:, 2])
        injection_axis /= np.linalg.norm(injection_axis)
        attitude_c = rotation_about(injection_axis, inject_axis_deg) @ attitude_c
    frames = []
    for label, attitude, time_unix in (("A", attitude_a, t0), ("B", attitude_b, t0 + interval_s),
                                       ("C", attitude_c, t0 + 2 * interval_s)):
        wcs = wcs_from_attitude(attitude, time_unix)
        if label == "B" and roll_deg:
            phi = math.radians(roll_deg)
            in_plane = np.array([[math.cos(phi), -math.sin(phi)], [math.sin(phi), math.cos(phi)]])
            wcs = dict(wcs)
            wcs["cd"] = (np.asarray(wcs["cd"]) @ in_plane).tolist()
        frames.append({"name": f"syn-{label}", "path": None, "wcs": wcs, "time_unix": time_unix,
                       "time_utc": tp.iso_utc(time_unix), "width": W, "height": H})
    return frames, axis


def three_frame_kwargs(frames, mode, *, commanded=None):
    """Keyword arguments for a three-frame run in one of the two modes."""
    kwargs = dict(mode=mode, frame_a=frames[0], frame_b=frames[1], frame_c=frames[2],
                  sign_attested="synthetic three-frame test: pixels are constructed")
    if mode == "slew":
        kwargs.update(commanded_slew_deg=commanded, slew_within_marks_confirmed=True)
    return kwargs


class LogAndWcsParsingTests(unittest.TestCase):
    def test_log_lines_map_to_the_verified_tan_wcs(self):
        wcs = tp.parse_astap_log(LOG_A)
        a, b, d, e = 0.498638, -0.037888, -0.038139, -0.498595
        self.assertAlmostEqual(wcs["crval"][0], (18 + 53 / 60 + 42.91 / 3600) * 15.0, places=9)
        self.assertAlmostEqual(wcs["crval"][1], 33 + 10 / 60 + 4.2 / 3600, places=9)
        self.assertEqual(wcs["crpix"], [W / 2 + 0.5, H / 2 + 0.5])
        np.testing.assert_allclose(np.asarray(wcs["cd"]), np.array([[-a, -b], [d, e]]) / 3600.0,
                                   rtol=1e-15, atol=0.0, err_msg="verified log-to-WCS sign mapping")
        expected_scale = math.sqrt(abs((-a) * e - (-b) * d))     # arcsec/px from the log coefficients
        self.assertAlmostEqual(wcs["scale_arcsec_px"], expected_scale, places=9)
        self.assertIn("verified", wcs["log"]["mapping"])

    def test_cli_format_log_lines_are_accepted(self):
        text = ('Solution["] x:=0.498638*x+ -0.037891*y+ -919.812884,  y:=-0.038133*x+ -0.498608*y+ 616.699653\n'
                'Solution found: 18: 53  42.9 +33d 10  04\t Solved in 0.1 sec.')
        wcs = tp.parse_astap_log(text)
        self.assertAlmostEqual(wcs["crval"][0], (18 + 53 / 60 + 42.9 / 3600) * 15.0, places=9)
        self.assertAlmostEqual(wcs["crval"][1], 33 + 10 / 60 + 4 / 3600, places=9)
        self.assertAlmostEqual(wcs["cd"][0][0], -0.498638 / 3600.0, places=12)

    def test_log_lines_reject_incomplete_text(self):
        with self.assertRaisesRegex(ValueError, "Solution found"):
            tp.parse_astap_log('Solution["] x:=0.4x+ 0.1y+ 1,  y:=0.1x+ 0.4y+ 2')

    def test_wcs_keywords_parse_fixed_records_and_ini_style(self):
        records = [("SIMPLE", "T"), ("NAXIS1", "3856"), ("NAXIS2", "2180"),
                   ("CRPIX1", "1928.5"), ("CRPIX2", "1090.5"), ("CRVAL1", "283.4287933374"),
                   ("CRVAL2", "33.1678352685"), ("CD1_1", "-1.385055356652E-004"),
                   ("CD1_2", "1.059219328744E-005"), ("CD2_1", "-1.052555648903E-005"),
                   ("CD2_2", "-1.385072975028E-004")]
        fixed = "".join(f"{key:<8}= {value:>20}".ljust(80) for key, value in records)
        ini = "\n".join(f"{key}= {value} // comment" for key, value in records)
        wcs_fixed = tp.wcs_from_keywords(tp.parse_wcs_keywords(fixed), where="fixed")
        wcs_ini = tp.wcs_from_keywords(tp.parse_wcs_keywords(ini), where="ini")
        self.assertEqual({k: v for k, v in wcs_fixed.items() if k != "source"}, 
                         {k: v for k, v in wcs_ini.items() if k != "source"})
        self.assertAlmostEqual(wcs_fixed["scale_arcsec_px"], 0.50007, places=5)

    def test_missing_cd_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "CD2_2"):
            tp.wcs_from_keywords(tp.parse_wcs_keywords(
                "CRVAL1=1\nCRVAL2=2\nCRPIX1=3\nCRPIX2=4\nCD1_1=1E-4\nCD1_2=0\nCD2_1=0\n"), where="partial")

    def test_frame_name_validation(self):
        for good in ("ring__000400__00-56-17__data.fits", "target__001300__01-11-20__data.FIT"):
            tp.validate_original_frame_name(good)
        for bad in ("r_ring-nebula_00001.fit", "._ring__000400__00-56-17__data.fits",
                    "ring.fits", "ring__00400__00-56-17__data.fits", "ring__000400__00:56:17__data.fits",
                    "ring__000400__00-56-17__data.bak"):
            with self.assertRaises(ValueError, msg=bad):
                tp.validate_original_frame_name(bad)

    def test_ekos_frame_name_validation(self):
        """T11: name_check='ekos' accepts Ekos capture names; r_* and ._* stay refused."""
        for good in ("Light_001.fits", "Light_0001.fit", "Dark_042.fits", "Flat_025.fits",
                     "Camera2_001.fits"):
            tp.validate_original_frame_name(good, name_check="ekos")
            self.assertTrue(tp.is_original_frame_name(good, name_check="ekos"))
        for name, message in (("Light_001.fits", "AstroDMx"), ("Dark_042.fits", "AstroDMx")):
            # the default AstroDMx check refuses them (and every existing caller keeps it)
            with self.assertRaisesRegex(ValueError, message, msg=name):
                tp.validate_original_frame_name(name)
            self.assertFalse(tp.is_original_frame_name(name))
        for bad in ("r_Light_001.fits", "._Light_001.fits", "Light.fits", "Light_1.fits",
                    "Light_001.txt", "_001.fits", "Light_001.fts",
                    "mcp_cache_SVBONY CCD SV705C.fits"):
            with self.assertRaises(ValueError, msg=bad):
                tp.validate_original_frame_name(bad, name_check="ekos")
            self.assertFalse(tp.is_original_frame_name(bad, name_check="ekos"))
        with self.assertRaisesRegex(ValueError, "name_check"):
            tp.validate_original_frame_name("Light_001.fits", name_check="kstars")


class AstapCommandAndPlanTests(unittest.TestCase):
    def test_hint_and_blind_commands(self):
        hint = tp.build_astap_command("/out/a_ring.fits", hint_ra_hours=18.8952528, hint_dec_deg=33.167833,
                                      astap_bin=tp.ASTAP_BIN)
        self.assertEqual(hint, [tp.ASTAP_BIN, "-f", "/out/a_ring.fits", "-ra", "18.895253", "-spd", "123.167833",
                                "-fov", "0.3", "-r", "30", "-z", "2", "-wcs", "-d", tp.ASTAP_DATABASE_DIR])
        blind = tp.build_astap_command("/out/a_ring.fits", blind=True, astap_bin=tp.ASTAP_BIN)
        self.assertEqual(blind, [tp.ASTAP_BIN, "-f", "/out/a_ring.fits", "-fov", "0.3", "-r", "180",
                                 "-z", "2", "-wcs", "-d", tp.ASTAP_DATABASE_DIR])
        with self.assertRaisesRegex(ValueError, "hint"):
            tp.build_astap_command("/out/a_ring.fits", hint_ra_hours=18.0, astap_bin=tp.ASTAP_BIN)

    def test_hint_search_radius_is_passed_and_blind_refuses_it(self):
        """T11: search_radius_deg reaches ASTAP as -r; a blind solve keeps its own 180."""
        command = tp.build_astap_command("/out/a_ring.fits", hint_ra_hours=18.8952528, hint_dec_deg=33.167833,
                                         astap_bin=tp.ASTAP_BIN, search_radius_deg=10)
        self.assertEqual(command[command.index("-r") + 1], "10")
        self.assertEqual(command[command.index("-spd") + 1], "123.167833")
        with self.assertRaisesRegex(ValueError, "search_radius_deg"):
            tp.build_astap_command("/out/a_ring.fits", blind=True, astap_bin=tp.ASTAP_BIN,
                                   search_radius_deg=10)
        with self.assertRaisesRegex(ValueError, "search_radius_deg"):
            tp.build_astap_command("/out/a_ring.fits", hint_ra_hours=18.0, hint_dec_deg=33.0,
                                   astap_bin=tp.ASTAP_BIN, search_radius_deg=0)
        with self.assertRaisesRegex(ValueError, "search_radius_deg"):
            tp.build_astap_command("/out/a_ring.fits", hint_ra_hours=18.0, hint_dec_deg=33.0,
                                   astap_bin=tp.ASTAP_BIN, search_radius_deg=float("nan"))

    def test_solver_auto_detection_prefers_astap_cli_then_gui_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli_bin = Path(tmp) / "astap_cli"
            cli_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            cli_bin.chmod(0o755)
            self.assertEqual(tp.find_solver(candidates=(str(cli_bin),), gui_fallback="/nonexistent"),
                             str(cli_bin.resolve()))
            blocked = Path(tmp) / "blocked_cli"
            blocked.write_text("#!/bin/sh\nexit 137\n", encoding="utf-8")
            blocked.chmod(0o755)
            self.assertEqual(tp.find_solver(candidates=(str(blocked),), gui_fallback=tp.ASTAP_BIN), tp.ASTAP_BIN)
            self.assertEqual(tp.find_solver(candidates=(str(cli_bin),), gui_fallback=tp.ASTAP_BIN,
                                            probe=lambda path: False), tp.ASTAP_BIN)
            self.assertEqual(tp.find_solver(candidates=(), gui_fallback=tp.ASTAP_BIN), tp.ASTAP_BIN)
            with self.assertRaisesRegex(ValueError, "no ASTAP solver"):
                tp.find_solver(candidates=(), gui_fallback="/nonexistent")
            with self.assertRaisesRegex(ValueError, "no such executable"):
                tp.find_solver(explicit=str(Path(tmp) / "missing"))

    def test_plan_copies_before_solving_and_refuses_renamed_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            frame = Path(tmp) / "ring__000400__00-56-17__data.fits"
            frame.write_bytes(b"0" * 2880)
            plan = tp.solve_plan(output_dir=Path(tmp) / "out",
                                 frames=[{"path": str(frame)}, {"path": str(frame)}],
                                 hints={"a": (18.9, 33.1), "b": (None, None)}, blind=True)
            for entry in plan["entries"]:
                self.assertTrue(entry["copy_path"].startswith(str(Path(tmp) / "out")))
                self.assertEqual(entry["command"][2], entry["copy_path"])
                self.assertNotEqual(entry["command"][2], entry["source"])
            bad = Path(tmp) / "r_ring.fits"
            bad.write_bytes(b"0" * 2880)
            with self.assertRaisesRegex(ValueError, "r_"):
                tp.solve_plan(output_dir=Path(tmp) / "out2", frames=[{"path": str(bad)}], blind=True)


class SolveCopySafetyTests(unittest.TestCase):
    WCS_TEXT = ("CRVAL1  =  2.834287933374E+002\nCRVAL2  =  3.316783526847E+001\n"
                "CRPIX1  =  1.928500000000E+003\nCRPIX2  =  1.090500000000E+003\n"
                "CD1_1   = -1.385055356652E-004\nCD1_2   =  1.059219328744E-005\n"
                "CD2_1   = -1.052555648903E-005\nCD2_2   = -1.385072975028E-004\n")

    def _fake_astap(self, directory, *, extra_during_solve=None):
        script = directory / "fake_astap.sh"
        extra = f'printf x > "{extra_during_solve}"\n' if extra_during_solve else ""
        script.write_text(
            "#!/bin/sh\n"
            "prev=\"\"\n"
            "image=\"\"\n"
            "for arg in \"$@\"; do if [ \"$prev\" = \"-f\" ]; then image=\"$arg\"; fi; prev=\"$arg\"; done\n"
            f"{extra}"
            f"printf '%s' \"{self.WCS_TEXT}\" > \"${{image%.fits}}.wcs\"\n"
            "echo solved\n", encoding="utf-8")
        script.chmod(0o755)
        return str(script)

    def _one_frame(self, tmp, seed):
        raw = Path(tmp) / "raw"
        raw.mkdir(exist_ok=True)
        frame_path = raw / "ring__000400__00-56-17__data.fits"
        write_synthetic_fits(frame_path, star_field(np.random.default_rng(seed), 64, 80),
                             date_obs="2026-09-17T04:56:16.716")
        return raw, frame_path

    def test_solve_uses_a_copy_and_leaves_the_raw_directory_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            raw, frame_path = self._one_frame(tmp, 2)
            frame = tp.frame_metadata(frame_path)
            before = tp.source_signature(frame_path)
            record = tp.solve_frame(frame, tmp / "out", hint_ra_hours=18.8952, hint_dec_deg=33.1678,
                                    astap_bin=self._fake_astap(tmp), label="a")
            self.assertEqual(set(tp.directory_snapshot(raw)), {frame_path.name})
            self.assertEqual(tp.source_signature(frame_path), before)
            self.assertTrue(Path(record["copy_path"]).parent == tmp / "out")
            self.assertEqual(tp.file_sha256(record["copy_path"]), before["sha256"])
            self.assertAlmostEqual(record["wcs"]["scale_arcsec_px"], 0.50007, places=4)
            self.assertTrue(Path(record["wcs_path"]).parent == tmp / "out")

    def test_new_file_in_raw_directory_during_solve_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            raw, frame_path = self._one_frame(tmp, 3)
            frame = tp.frame_metadata(frame_path)
            with self.assertRaisesRegex(tp.AstapSolveError, "new entries"):
                tp.solve_frame(frame, tmp / "out", hint_ra_hours=18.8952, hint_dec_deg=33.1678,
                               astap_bin=self._fake_astap(tmp, extra_during_solve=raw / "surprise.tmp"),
                               label="a")

    def test_second_solve_into_same_directory_refuses_the_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            raw, frame_path = self._one_frame(tmp, 4)
            frame = tp.frame_metadata(frame_path)
            (tmp / "out").mkdir()
            tp.solve_frame(frame, tmp / "out", hint_ra_hours=1.0, hint_dec_deg=1.0,
                           astap_bin=self._fake_astap(tmp), label="a")
            with self.assertRaisesRegex(ValueError, "already exists"):
                tp.solve_frame(frame, tmp / "out", hint_ra_hours=1.0, hint_dec_deg=1.0,
                               astap_bin=self._fake_astap(tmp), label="a")

    def test_first_launch_kill_is_retried_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            raw, frame_path = self._one_frame(tmp, 6)
            frame = tp.frame_metadata(frame_path)
            marker = tmp / "first_launch"
            script = tmp / "flaky_cli.sh"
            script.write_text(
                "#!/bin/sh\n"
                "prev=\"\"; image=\"\"\n"
                "for arg in \"$@\"; do if [ \"$prev\" = \"-f\" ]; then image=\"$arg\"; fi; prev=\"$arg\"; done\n"
                f"if [ -f \"{marker}\" ]; then printf '%s' \"{self.WCS_TEXT}\" > \"${{image%.fits}}.wcs\"; echo solved; exit 0; fi\n"
                f"touch \"{marker}\"; exit 137\n", encoding="utf-8")
            script.chmod(0o755)
            record = tp.solve_frame(frame, tmp / "out", hint_ra_hours=1.0, hint_dec_deg=1.0,
                                    astap_bin=str(script), label="a")
            self.assertEqual(record["exit_code"], 0)
            self.assertEqual([attempt["exit_code"] for attempt in record["attempts"]], [137, 0])
            self.assertTrue(Path(record["wcs_path"]).is_file())

    def test_ini_warning_is_merged_into_the_solve_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            raw, frame_path = self._one_frame(tmp, 7)
            frame = tp.frame_metadata(frame_path)
            script = tmp / "warn_cli.sh"
            script.write_text(
                "#!/bin/sh\n"
                "prev=\"\"; image=\"\"\n"
                "for arg in \"$@\"; do if [ \"$prev\" = \"-f\" ]; then image=\"$arg\"; fi; prev=\"$arg\"; done\n"
                f"printf '%s' \"{self.WCS_TEXT}\" > \"${{image%.fits}}.wcs\"\n"
                "printf 'PLTSOLVD=T\\nWARNING=scale was inaccurate!\\n' > \"${image%.fits}.ini\"\n"
                "echo solved\n", encoding="utf-8")
            script.chmod(0o755)
            record = tp.solve_frame(frame, tmp / "out", hint_ra_hours=1.0, hint_dec_deg=1.0,
                                    astap_bin=str(script), label="a")
            self.assertEqual(record["wcs"]["astap_warning"], "scale was inaccurate!")
            self.assertTrue(record["ini_path"].endswith(".ini"))

    def test_astap_failure_reports_the_exact_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            raw, frame_path = self._one_frame(tmp, 5)
            frame = tp.frame_metadata(frame_path)
            script = tmp / "fail.sh"
            script.write_text("#!/bin/sh\nexit 2\n", encoding="utf-8")
            script.chmod(0o755)
            with self.assertRaisesRegex(tp.AstapSolveError, "exit code 2.*not enough stars"):
                tp.solve_frame(frame, tmp / "out", hint_ra_hours=1.0, hint_dec_deg=1.0,
                               astap_bin=str(script), label="a")

    def test_ekos_named_frame_solves_only_with_the_ekos_name_check(self):
        """T11: an Ekos-named frame is refused by default, solved (on a verified copy) with name_check."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            raw = tmp / "ekos" / "Light"
            raw.mkdir(parents=True)
            frame_path = raw / "Light_001.fits"
            write_synthetic_fits(frame_path, star_field(np.random.default_rng(11), 64, 80),
                                 date_obs="2026-11-08T01:58:59.567")
            before = tp.source_signature(frame_path)
            with self.assertRaisesRegex(ValueError, "AstroDMx"):
                tp.frame_metadata(frame_path)
            meta = tp.frame_metadata(frame_path, name_check="ekos")
            self.assertEqual(meta["name"], "Light_001.fits")
            refused = tmp / "refused"
            with self.assertRaisesRegex(ValueError, "AstroDMx"):
                tp.solve_frame(meta, refused, hint_ra_hours=5.2917, hint_dec_deg=45.943,
                               astap_bin=self._fake_astap(tmp), label="a")
            self.assertEqual(list(refused.iterdir()), [])          # nothing copied, nothing solved
            record = tp.solve_frame(meta, tmp / "out", hint_ra_hours=5.2917, hint_dec_deg=45.943,
                                    search_radius_deg=10, name_check="ekos",
                                    astap_bin=self._fake_astap(tmp), label="a")
            self.assertEqual(record["name_check"], "ekos")
            self.assertEqual(record["search_radius_deg"], 10.0)
            self.assertEqual(Path(record["copy_path"]), tmp / "out" / "a_Light_001.fits")
            self.assertEqual(record["command"][record["command"].index("-r") + 1], "10")
            # the copy is byte-identical to the Ekos frame and the raw tree is untouched
            self.assertEqual(tp.file_sha256(record["copy_path"]), before["sha256"])
            self.assertEqual(tp.source_signature(frame_path), before)
            self.assertEqual(set(tp.directory_snapshot(raw)), {"Light_001.fits"})
            self.assertTrue(Path(record["wcs_path"]).parent == tmp / "out")


class JumpCheckTests(unittest.TestCase):
    def _write_run(self, tmp, displacements):
        raw = Path(tmp) / "raw"
        raw.mkdir(exist_ok=True)
        rng = np.random.default_rng(7)
        field = star_field(rng, 140, 180, nstars=50)
        base = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        names = []
        for index, (dx, dy) in enumerate(displacements):
            shifted = np.roll(np.roll(field, int(round(dy)), axis=0), int(round(dx)), axis=1)
            stamp = base + timedelta(seconds=30 * index)
            name = f"syn__{index:06d}__{stamp.strftime('%H-%M-%S')}__data.fits"
            write_synthetic_fits(raw / name, shifted, date_obs=stamp.strftime("%Y-%m-%dT%H:%M:%S.000"))
            names.append(raw / name)
        return names

    def test_smooth_drift_passes_and_fixed_pattern_does_not_lock_the_shift(self):
        with tempfile.TemporaryDirectory() as tmp:
            names = self._write_run(tmp, [(4 * i, 1 * i) for i in range(8)])
            result = tp.jump_check(tp.frame_metadata(names[0]), tp.frame_metadata(names[-1]),
                                   downsample=1, threshold_px=6.0)
            self.assertEqual(result["status"], "pass")
            for increment in result["increments"]:
                self.assertAlmostEqual(increment["shift_x_px"], 4.0, delta=1.0)
                self.assertAlmostEqual(increment["shift_y_px"], 1.0, delta=1.0)
            self.assertEqual(len(result["samples"]), 8)
            self.assertEqual(result["increments"][0]["from"], names[0].name)

    def test_position_step_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            displacements = [(4 * i, 0) for i in range(4)] + [(4 * i + 15, 0) for i in range(4, 8)]
            names = self._write_run(tmp, displacements)
            result = tp.jump_check(tp.frame_metadata(names[0]), tp.frame_metadata(names[-1]),
                                   downsample=1, threshold_px=6.0)
            self.assertEqual(result["status"], "fail")
            self.assertEqual(len(result["steps"]), 1)
            self.assertGreater(result["steps"][0]["magnitude_px"], 10.0)
            self.assertLess(result["steps"][0]["magnitude_px"], 17.0)
            self.assertEqual(result["steps"][0]["to"], names[4].name)
            self.assertIn("same side", result["reason"])

    def test_short_pair_returns_not_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            names = self._write_run(tmp, [(0, 0) for _ in range(2)])
            result = tp.jump_check(tp.frame_metadata(names[0]), tp.frame_metadata(names[1]),
                                   downsample=1)
            self.assertEqual(result["status"], "not_run")

    def test_frames_from_different_folders_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            names = self._write_run(tmp, [(0, 0), (0, 0)])
            other = Path(tmp) / "other"
            other.mkdir()
            moved = other / names[1].name
            moved.write_bytes(names[1].read_bytes())
            with self.assertRaisesRegex(ValueError, "same capture folder"):
                tp.jump_check(tp.frame_metadata(names[0]), tp.frame_metadata(moved))


class CorrelationTests(unittest.TestCase):
    def test_phase_correlation_recovers_a_known_shift(self):
        rng = np.random.default_rng(11)
        image = rng.normal(0.0, 1.0, (96, 128))
        shifted = np.roll(np.roll(image, 13, axis=0), -21, axis=1)
        dy, dx, peak = tp.phase_correlation_shift(image, shifted)
        self.assertAlmostEqual(dy, 13.0, delta=0.5)
        self.assertAlmostEqual(dx, -21.0, delta=0.5)
        self.assertGreater(peak, 0.2)

    def test_anchored_correlation_measures_beyond_the_wrap_limit(self):
        rng = np.random.default_rng(12)
        image = 200.0 + rng.normal(0.0, 8.0, (500, 700))
        for y, x in zip(rng.integers(20, 480, 90), rng.integers(20, 680, 90)):
            image[y - 2:y + 3, x - 2:x + 3] += 400.0
        # a real translation (content walks out of the frame, no cyclic wrap):
        # content at A (y, x) appears at B (y + 377, x - 243)
        canvas = np.zeros((1300, 1400))
        canvas[400:900, 400:1100] = image
        shifted = canvas[400 - 377:900 - 377, 400 + 243:1100 + 243].copy()
        predicted = (-245.0, 380.0)                     # both beyond half the frame
        result = tp.correlate_anchored(image, shifted, predicted, downsample=2)
        self.assertAlmostEqual(result["residual_px"][0], 2.0, delta=1.0)
        self.assertAlmostEqual(result["residual_px"][1], -3.0, delta=1.0)
        self.assertAlmostEqual(result["measured_px"][0], -243.0, delta=1.0)
        self.assertAlmostEqual(result["measured_px"][1], 377.0, delta=1.0)
        self.assertFalse(result["alias_risk"])
        self.assertGreater(result["correlation_peak"], 0.2)

    def test_tiny_overlap_is_refused(self):
        rng = np.random.default_rng(13)
        image = rng.normal(0.0, 1.0, (200, 200))
        with self.assertRaisesRegex(ValueError, "overlap"):
            tp.correlate_anchored(image, image, (170.0, 170.0))


class TravelAndRateTests(unittest.TestCase):
    def test_travel_refuses_overrun_and_missing_confirmation(self):
        self.assertEqual(tp.travel_check(5.0, confirmed_within_marks=True)["status"], "pass")
        advisory = tp.travel_check(10.0, confirmed_within_marks=True)
        self.assertEqual(advisory["status"], "warn")
        self.assertIn("6-8 deg", advisory["advice"][0])
        refuse = tp.travel_check(18.0, confirmed_within_marks=True)
        self.assertEqual(refuse["status"], "refused")
        self.assertIn("exceeds", refuse["advice"][0])
        self.assertEqual(tp.travel_check(10.0, confirmed_within_marks=None)["status"], "refused")
        warn = tp.travel_check(16.0, confirmed_within_marks=True)
        self.assertEqual(warn["status"], "warn")
        with self.assertRaisesRegex(ValueError, "commanded"):
            tp.travel_check(None)

    def test_travel_derived_from_observing_setup(self):
        with tempfile.TemporaryDirectory() as tmp:
            setup = Path(tmp) / "observing_setup.json"
            setup.write_text(json.dumps({"platform": {"installed_sector_design": {
                "operating_travel_limit": "User choice 2026-10-12: operate within the C4 130 mm (dotted) end "
                                          "positions for now, about 71.0 min modelled geometric travel between "
                                          "resets incl. 5 mm margins; a conservative observer-chosen limit"}}}),
                encoding="utf-8")
            args = cli.argparse.Namespace(marked_travel_deg=None, observing_setup=setup)
            degrees, source = cli._marked_travel(args)
            self.assertAlmostEqual(degrees, 71.0 * tp.SIDEREAL_RATE_ARCSEC_S / 60.0, places=6)
            self.assertIn("71.0 min", source)
            args = cli.argparse.Namespace(marked_travel_deg=None, observing_setup=None)
            self.assertEqual(cli._marked_travel(args)[0], tp.MARKED_TRAVEL_DEG_DEFAULT)
            args = cli.argparse.Namespace(marked_travel_deg=12.0, observing_setup=None)
            self.assertEqual(cli._marked_travel(args)[0], 12.0)

    def test_rate_note_requires_confirmed_active_value_and_source(self):
        withheld = tp.rate_note(1.14)
        self.assertIsNone(withheld["conditional_steps_per_degree"])
        self.assertIn("not both confirmed", withheld["withheld"])
        note = tp.rate_note(1.14, active_steps_per_degree=232000.0, active_source="Config.h")
        self.assertAlmostEqual(note["conditional_steps_per_degree"]["suggested_new_value"], 232000.0 / 1.14)
        self.assertIn("Config.h", note["conditional_steps_per_degree"]["requires"])
        self.assertIn("local", note["scope"])

    def test_axis_uncertainty_matches_the_prompt_examples(self):
        self.assertAlmostEqual(tp.axis_uncertainty_deg(10.0) * 60.0, 5.7, delta=0.2)
        self.assertAlmostEqual(tp.axis_uncertainty_deg(3.8) * 60.0, 15.1, delta=0.5)


class GeometryTests(unittest.TestCase):
    def test_store_load_and_update_geometry(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "platform_geometry.json"
            self.assertIsNone(tp.geometry_from_file(path))
            stored = tp.store_geometry(path, l_az_mm=300.0, l_alt_mm=200.0, feet_adjustable=True,
                                       source="test-run")
            self.assertEqual(stored["l_az_mm"], 300.0)
            self.assertEqual(stored["l_alt_mm"], 200.0)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["fields"]["l_az_mm"]["basis"], "reported")
            self.assertEqual(data["fields"]["l_az_mm"]["value"], 300.0)
            with self.assertRaisesRegex(ValueError, "geometry-update"):
                tp.store_geometry(path, l_az_mm=1.0, l_alt_mm=1.0, feet_adjustable=False, source="x")
            updated = tp.store_geometry(path, l_az_mm=310.0, l_alt_mm=190.0, feet_adjustable="unknown",
                                        source="x", update=True)
            self.assertEqual(updated["l_az_mm"], 310.0)
            self.assertEqual(updated["feet_adjustable"], "unknown")

    def test_correction_directions_and_half_application(self):
        axis = {"az_error_angle_deg_west": 4.0, "az_error_sky_deg_west": 2.9, "alt_error_deg": 3.0}
        geometry = {"l_az_mm": 300.0, "l_alt_mm": 200.0, "feet_adjustable": True, "path": "test",
                    "source": "test"}
        correction = tp.physical_correction(axis, geometry)
        self.assertAlmostEqual(correction["azimuth"]["full_mm"], 300.0 * math.tan(math.radians(4.0)))
        self.assertTrue(correction["azimuth"]["half_applied"])
        self.assertAlmostEqual(correction["azimuth"]["apply_mm"], 300.0 * math.tan(math.radians(4.0)) / 2.0)
        self.assertIn("EAST", correction["azimuth"]["direction"])
        self.assertIn("(turn the base clockwise as seen from above)", correction["azimuth"]["direction"])
        self.assertNotIn("anticlockwise", correction["azimuth"]["direction"])
        self.assertTrue(correction["altitude"]["half_applied"])
        self.assertIn("LOWER", correction["altitude"]["direction"])

        axis = {"az_error_angle_deg_west": -1.0, "az_error_sky_deg_west": -0.7, "alt_error_deg": -1.5}
        correction = tp.physical_correction(axis, geometry)
        self.assertFalse(correction["azimuth"]["half_applied"])
        self.assertIn("WEST", correction["azimuth"]["direction"])
        self.assertIn("(turn the base anticlockwise as seen from above)", correction["azimuth"]["direction"])
        self.assertIn("RAISE", correction["altitude"]["direction"])
        self.assertAlmostEqual(correction["altitude"]["apply_mm"], abs(200.0 * math.tan(math.radians(1.5))))

    def test_azimuth_plain_words_match_base_rotation(self):
        """The plain-word azimuth fix must reflect the geometry of a north-pointing base.

        A positive azimuth error means the axis points west of the pole, so the correction
        swings the base's north end east. Seen from above with north up and east to the right,
        moving the north end toward the east is a CLOCKWISE turn (the prompt's suggestion of
        "anticlockwise" for this case is wrong). An east error is the mirror image: the north
        end swings west, which is anticlockwise seen from above.
        """
        geometry = {"l_az_mm": 300.0, "l_alt_mm": 200.0, "feet_adjustable": True,
                    "path": "test", "source": "test"}
        west = tp.physical_correction(
            {"az_error_angle_deg_west": 3.0, "az_error_sky_deg_west": 2.0, "alt_error_deg": 0.0},
            geometry)["azimuth"]["direction"]
        east = tp.physical_correction(
            {"az_error_angle_deg_west": -3.0, "az_error_sky_deg_west": -2.0, "alt_error_deg": 0.0},
            geometry)["azimuth"]["direction"]
        # axis west of the pole -> north end east -> clockwise as seen from above
        self.assertIn("north end of the base EAST", west)
        self.assertIn("(turn the base clockwise as seen from above)", west)
        self.assertNotIn("anticlockwise", west)
        # axis east of the pole -> north end west -> anticlockwise as seen from above
        self.assertIn("north end of the base WEST", east)
        self.assertIn("(turn the base anticlockwise as seen from above)", east)
        self.assertNotIn("(turn the base clockwise", east)

    def test_correction_without_feet_notes_shims(self):
        axis = {"az_error_angle_deg_west": 0.0, "az_error_sky_deg_west": 0.0, "alt_error_deg": 1.0}
        geometry = {"l_az_mm": 300.0, "l_alt_mm": 200.0, "feet_adjustable": False, "path": "test", "source": "t"}
        correction = tp.physical_correction(axis, geometry)
        self.assertIn("shims", correction["altitude"]["feet_note"])
        self.assertEqual(correction["azimuth"]["direction"], "no movement needed")


@unittest.skipUnless(HAVE_ASTROPY, "astropy is not installed")
class RegressionTests(unittest.TestCase):
    def _log_frames(self):
        frame_a = {"name": "ring__000400__00-56-17__data.fits", "path": None,
                   "wcs": tp.parse_astap_log(LOG_A), "wcs_source": "log",
                   "time_unix": tp.parse_iso_utc(TIME_A), "time_utc": TIME_A,
                   "exposure_s": 1.0, "width": W, "height": H}
        frame_b = {"name": "ring__001300__01-11-20__data.fits", "path": None,
                   "wcs": tp.parse_astap_log(LOG_B), "wcs_source": "log",
                   "time_unix": tp.parse_iso_utc(TIME_B), "time_utc": TIME_B,
                   "exposure_s": 1.0, "width": W, "height": H}
        return frame_a, frame_b

    def test_sept17_m57_pair_reproduction(self):
        """The prompt's regression case: theta ~4.30 deg, ratio ~1.14, HA +3.18 h, Dec 82.31 deg."""
        frame_a, frame_b = self._log_frames()
        results = tp.run_alignment(mode="tracking", frame_a=frame_a, frame_b=frame_b,
                                   sign_attested="regression test without pixels")
        computed = results["computed"]
        self.assertEqual(results["status"], "ok")
        self.assertAlmostEqual(computed["theta_deg"], 4.300, delta=0.01)
        self.assertAlmostEqual(computed["rate_ratio"], 1.1406, delta=0.002)
        self.assertAlmostEqual(computed["axis_ha_hours"], 3.1815, delta=0.01)
        self.assertAlmostEqual(computed["axis_dec_deg"], 82.3096, delta=0.02)
        self.assertAlmostEqual(computed["pole_error_deg"], 7.690, delta=0.03)
        # Exact spherical alt/az (2026-10-18 fix); the old small-angle split gave alt 5.173, az angle 8.103.
        self.assertAlmostEqual(computed["alt_error_deg"], 4.849, delta=0.03)
        self.assertGreater(computed["alt_error_deg"], 0.0)          # axis too high
        self.assertAlmostEqual(computed["az_error_sky_deg_west"], 5.696, delta=0.03)
        self.assertGreater(computed["az_error_sky_deg_west"], 0.0)  # axis points west
        self.assertAlmostEqual(computed["az_error_angle_deg_west"], 8.906, delta=0.05)
        predicted = results["measured"]["frame_shift_predicted_px"]
        self.assertAlmostEqual(predicted["x"], -773.8, delta=1.5)
        self.assertAlmostEqual(predicted["y"], 1811.9, delta=1.5)
        checks = {check["id"]: check["status"] for check in results["checks"]}
        self.assertEqual(checks["scales"], "pass")
        self.assertEqual(checks["axis_from_pole"], "pass")
        self.assertEqual(checks["wcs_sign"], "pass")
        self.assertIsNone(results["rate_note"]["conditional_steps_per_degree"])
        markdown = tp.render_markdown(results)
        self.assertIn("4.300", markdown)
        self.assertIn("Rate ratio", markdown)
        self.assertIn("WCS sign check", markdown)

    def test_detected_star_gate_and_astap_warning_stop(self):
        frame_a, frame_b = self._log_frames()
        frame_a = dict(frame_a, solve={"detected_stars": 12})
        frame_b = dict(frame_b, solve={"detected_stars": 45})
        results = tp.run_alignment(mode="tracking", frame_a=frame_a, frame_b=frame_b, sign_attested="x")
        checks = {check["id"]: check["status"] for check in results["checks"]}
        self.assertEqual(checks["detected_stars"], "fail")
        self.assertEqual(results["status"], "fail")
        frame_a = dict(frame_a, solve={"detected_stars": 25})
        results = tp.run_alignment(mode="tracking", frame_a=frame_a, frame_b=frame_b, sign_attested="x")
        checks = {check["id"]: check["status"] for check in results["checks"]}
        self.assertEqual(checks["detected_stars"], "warn")
        self.assertEqual(results["status"], "ok")
        frame_a = dict(frame_a, solve={"detected_stars": 45})
        results = tp.run_alignment(mode="tracking", frame_a=frame_a, frame_b=frame_b, sign_attested="x")
        checks = {check["id"]: check["status"] for check in results["checks"]}
        self.assertEqual(checks["detected_stars"], "pass")
        warned = dict(self._log_frames()[0])
        warned["wcs"] = dict(warned["wcs"], astap_warning="inexact scale!")
        results = tp.run_alignment(mode="tracking", frame_a=warned, frame_b=frame_b, sign_attested="x")
        checks = {check["id"]: check["status"] for check in results["checks"]}
        self.assertEqual(checks["astap_warning"], "fail")
        self.assertEqual(results["status"], "fail")

    def test_confirmed_active_value_gives_the_conditional_note(self):
        frame_a, frame_b = self._log_frames()
        results = tp.run_alignment(mode="tracking", frame_a=frame_a, frame_b=frame_b,
                                   sign_attested="regression test without pixels",
                                   active_steps_per_degree=232000.0, active_source="Config.h")
        suggestion = results["rate_note"]["conditional_steps_per_degree"]
        self.assertAlmostEqual(suggestion["suggested_new_value"], 232000.0 / results["computed"]["rate_ratio"])
        self.assertIn("NV", suggestion["requires"])

    def test_naive_log_sign_mapping_is_the_known_wrong_alternative(self):
        """With the coefficients copied unnegated the prediction was (+1002, +1696) px."""
        wcs_a = tp.parse_astap_log(LOG_A)
        wcs_b = tp.parse_astap_log(LOG_B)
        naive_a, naive_b = dict(wcs_a), dict(wcs_b)
        naive_a["cd"] = [[v / 3600.0 for v in row] for row in
                         [[0.498638, -0.037888], [-0.038139, -0.498595]]]
        naive_b["cd"] = [[v / 3600.0 for v in row] for row in
                         [[0.498922, -0.032647], [-0.032697, -0.498691]]]
        shift = tp.predicted_shift_px(naive_a, naive_b, [[W / 2 + 0.5, H / 2 + 0.5]])[0]
        self.assertAlmostEqual(shift[0], 1003.3, delta=1.5)
        self.assertAlmostEqual(shift[1], 1695.4, delta=1.5)
        verified = tp.predicted_shift_px(wcs_a, wcs_b, [[W / 2 + 0.5, H / 2 + 0.5]])[0]
        self.assertLess(verified[0], 0.0)

    def test_measured_shift_mismatch_stops_with_explanation(self):
        frame_a, frame_b = self._log_frames()
        good = {"measured_px": [-763.0, 1819.1], "correlation_peak": 0.4, "alias_risk": False}
        results = tp.run_alignment(mode="tracking", frame_a=frame_a, frame_b=frame_b, measured_shift=good,
                                   sign_attested="x")
        self.assertEqual(results["status"], "ok")
        wrong = {"measured_px": [1003.3, 1695.4], "correlation_peak": 0.3, "alias_risk": False}
        geometry = {"l_az_mm": 300.0, "l_alt_mm": 200.0, "feet_adjustable": True, "path": "test",
                    "source": "test"}
        results = tp.run_alignment(mode="tracking", frame_a=frame_a, frame_b=frame_b, measured_shift=wrong,
                                   sign_attested="x", geometry=geometry)
        self.assertEqual(results["status"], "fail")
        sign_check = [check for check in results["checks"] if check["id"] == "wcs_sign"][0]
        self.assertEqual(sign_check["status"], "fail")
        self.assertIn("does not match", sign_check["detail"])
        self.assertIsNone(results["correction"])
        self.assertIn("check failed", results["correction_withheld"])
        results = tp.run_alignment(mode="tracking", frame_a=frame_a, frame_b=frame_b, measured_shift=good,
                                   sign_attested="x", geometry=geometry)
        self.assertEqual(results["status"], "ok")
        self.assertIsNotNone(results["correction"])

    def test_synthetic_round_trip_recovers_axis_and_sign_conventions(self):
        """A constructed axis + exact rotation must be recovered with correct alt/az signs."""
        t0 = tp.parse_iso_utc("2026-10-06T06:00:00")
        for ha_hours, dec_deg in ((+2.5, 75.0), (-2.5, 75.0)):
            attitude_a, axis = synthetic_attitudes(ha_hours=ha_hours, dec_deg=dec_deg, t_unix=t0)
            theta = 6.0
            attitude_b = rotation_about(axis, theta) @ attitude_a
            t_b = t0 + 900.0
            wcs_a = wcs_from_attitude(attitude_a, t0)
            wcs_b = wcs_from_attitude(attitude_b, t_b)
            frame_a = {"name": "syn-a", "path": None, "wcs": wcs_a, "time_unix": t0, "time_utc": tp.iso_utc(t0),
                       "width": W, "height": H}
            frame_b = {"name": "syn-b", "path": None, "wcs": wcs_b, "time_unix": t_b, "time_utc": tp.iso_utc(t_b),
                       "width": W, "height": H}
            results = tp.run_alignment(mode="slew", frame_a=frame_a, frame_b=frame_b,
                                       commanded_slew_deg=6.0, slew_within_marks_confirmed=True,
                                       sign_attested="synthetic round trip: pixels are constructed")
            computed = results["computed"]
            checks = {check["id"]: check["status"] for check in results["checks"]}
            self.assertEqual(results["status"], "ok")
            self.assertEqual(checks["theta_vs_commanded"], "pass")
            self.assertEqual(checks["travel"], "pass")
            # Tolerances come from the construction chain, not the measurement: the
            # ICRS<->HADec transforms include aberration and their numerical inverse
            # is exact only to ~1e-4 deg, while the tool's own noise floor is ~1e-2 deg
            # (about 1' per attitude).
            self.assertAlmostEqual(computed["theta_deg"], theta, delta=1e-4)
            self.assertAlmostEqual(computed["axis_ha_hours"], ha_hours, delta=1e-3)
            self.assertAlmostEqual(computed["axis_dec_deg"], dec_deg, delta=1e-3)
            pole_error = 90.0 - dec_deg
            hour_angle_rad = math.radians(ha_hours * 15.0)
            latitude = math.radians(SITE["lat_deg"])
            self.assertAlmostEqual(computed["pole_error_deg"], pole_error, delta=1e-2)
            # Independent expectation: astropy AltAz of the constructed axis direction at the pair midpoint.
            ns = tp._astropy()
            loc = tp._site_location(SITE)
            t_mid = ns["Time"](0.5 * (t0 + t_b), format="unix", scale="utc")
            sky = ns["SkyCoord"](ha=ha_hours * ns["u"].hourangle, dec=dec_deg * ns["u"].deg,
                                 frame=ns["HADec"](obstime=t_mid, location=loc))
            from astropy.coordinates import AltAz
            altaz = sky.transform_to(AltAz(obstime=t_mid, location=loc, pressure=0 * ns["u"].hPa))
            az_west = -((altaz.az.deg + 180.0) % 360.0 - 180.0)
            self.assertAlmostEqual(computed["alt_error_deg"], altaz.alt.deg - SITE["lat_deg"], delta=2e-2)
            self.assertAlmostEqual(computed["az_error_angle_deg_west"], az_west, delta=2e-2)
            self.assertAlmostEqual(computed["az_error_sky_deg_west"], az_west * math.cos(altaz.alt.radian), delta=2e-2)
            # sign conventions: +HA is west of the pole; a positive alt error means the axis is too high
            self.assertGreater(computed["az_error_sky_deg_west"] * ha_hours, 0.0)
            self.assertGreater(computed["alt_error_deg"], 0.0)

    def test_synthetic_axis_near_the_pole_fails_the_20_degree_check(self):
        t0 = tp.parse_iso_utc("2026-10-06T06:00:00")
        attitude_a, axis = synthetic_attitudes(ha_hours=+1.0, dec_deg=45.0, t_unix=t0)
        attitude_b = rotation_about(axis, 8.0) @ attitude_a
        frame_a = {"name": "a", "path": None, "wcs": wcs_from_attitude(attitude_a, t0),
                   "time_unix": t0, "time_utc": tp.iso_utc(t0), "width": W, "height": H}
        frame_b = {"name": "b", "path": None, "wcs": wcs_from_attitude(attitude_b, t0 + 900.0),
                   "time_unix": t0 + 900.0, "time_utc": tp.iso_utc(t0 + 900.0), "width": W, "height": H}
        results = tp.run_alignment(mode="slew", frame_a=frame_a, frame_b=frame_b, commanded_slew_deg=8.0,
                                   slew_within_marks_confirmed=True, sign_attested="synthetic")
        self.assertEqual(results["status"], "fail")
        self.assertEqual([c["status"] for c in results["checks"] if c["id"] == "axis_from_pole"], ["fail"])
        self.assertIsNone(results["correction"])

    def test_frames_long_after_the_last_measured_iers_day_still_solve_and_record_ut1_age(self):
        """Offline runs must not refuse frames > 30 days past the cached table (2026-10-26 decision)."""
        last = tp.parse_iso_utc(tp.ut1_basis(0.0)["iers_last_measured_utc"].rstrip("Z"))
        for t0, basis in ((last - 5 * 86400.0, "measured"), (last + 75 * 86400.0, "predicted")):
            attitude_a, axis = synthetic_attitudes(ha_hours=+2.0, dec_deg=80.0, t_unix=t0)
            attitude_b = rotation_about(axis, 3.0) @ attitude_a
            computed = tp.rotation_and_axis(wcs_from_attitude(attitude_a, t0), t0,
                                            wcs_from_attitude(attitude_b, t0 + 600.0), t0 + 600.0, SITE)
            self.assertAlmostEqual(computed["pole_error_deg"], 10.0, delta=1e-2)
            self.assertEqual(computed["ut1"]["basis"], basis)
            if basis == "predicted":
                self.assertAlmostEqual(computed["ut1"]["prediction_age_days"], 75.0, delta=0.1)
            else:
                self.assertEqual(computed["ut1"]["prediction_age_days"], 0.0)


class ThreeFrameMathTests(unittest.TestCase):
    """Pure-numpy checks of the joint rotation-vector fit, circle fit and separations."""

    @staticmethod
    def _circle_points(phi_deg, *, radius_deg=57.0, normal=(0.0, 0.0, 1.0)):
        normal = np.asarray(normal, dtype=np.float64)
        radius = math.radians(radius_deg)
        points = []
        for phi in phi_deg:
            angle = math.radians(phi)
            east = np.array([math.cos(angle), math.sin(angle), 0.0])
            points.append(math.cos(radius) * normal + math.sin(radius) * east)
        return np.array(points)

    def test_circle_fit_recovers_a_known_normal(self):
        points = self._circle_points((0.0, 4.0, 8.0))
        fit = tp.circle_fit_axis(points)
        np.testing.assert_allclose(np.asarray(fit["axis_unit"]), np.array([0.0, 0.0, 1.0]), atol=1e-9)
        self.assertAlmostEqual(fit["radius_deg"], 57.0, places=6)
        # the angular distance between two centres 4 deg apart on a 57-deg circle is foreshortened
        foreshortened = math.degrees(math.acos(math.cos(math.radians(57.0)) ** 2
                                               + math.sin(math.radians(57.0)) ** 2
                                               * math.cos(math.radians(4.0))))
        self.assertAlmostEqual(fit["centre_angles_deg"]["ab"], foreshortened, places=6)
        self.assertLessEqual(fit["centre_angles_deg"]["ab"], 4.0)
        # three points on a shallow arc constrain the plane tilt well along track and poorly across
        self.assertGreater(fit["sigma_radial_deg"], 10.0 * fit["sigma_track_deg"])
        self.assertIn("roll", fit["estimator"])

    def test_circle_fit_rejects_degenerate_inputs(self):
        with self.assertRaisesRegex(ValueError, "three frame-centre"):
            tp.circle_fit_axis(np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]))
        # three unit vectors on one line (duplicate + antipodal) give no small circle
        degenerate = np.array([[1.0, 0.0, 0.0], [1.0, 0.0, 0.0], [-1.0, 0.0, 0.0]])
        with self.assertRaisesRegex(ValueError, "collinear|degenerate"):
            tp.circle_fit_axis(degenerate)

    def test_joint_axis_fit_weights_pairs_by_theta_squared(self):
        axis = np.array([0.2, -0.3, 0.93])
        axis /= np.linalg.norm(axis)
        thetas = (1.0, 2.0, 4.0)
        fit = tp.joint_axis_fit([(theta, axis) for theta in thetas])
        np.testing.assert_allclose(np.asarray(fit["axis_unit"]), axis, atol=1e-12)
        expected = sum(theta ** 3 for theta in thetas) / sum(theta ** 2 for theta in thetas)
        self.assertAlmostEqual(fit["theta_weighted_mean_deg"], expected, places=12)
        # a sign-flipped input axis is aligned before averaging
        flipped = tp.joint_axis_fit([(thetas[0], axis), (thetas[1], -axis), (thetas[2], axis)])
        np.testing.assert_allclose(np.abs(np.asarray(flipped["axis_unit"])), np.abs(axis), atol=1e-12)
        # the heaviest pair dominates: perturbing the small-theta pair barely moves the fit
        nudged = axis + np.array([0.0, 1.0, 0.0])
        nudged /= np.linalg.norm(nudged)
        mixed = tp.joint_axis_fit([(thetas[0], nudged), (thetas[1], axis), (thetas[2], axis)])
        self.assertLess(tp.axis_separation_deg(mixed["axis_unit"], axis),
                        tp.axis_separation_deg(nudged, axis))
        with self.assertRaisesRegex(ValueError, "positive finite"):
            tp.joint_axis_fit([(0.0, axis)])

    def test_axis_separation_deg_is_undirected(self):
        self.assertAlmostEqual(tp.axis_separation_deg([1, 0, 0], [1, 0, 0]), 0.0, places=6)
        self.assertAlmostEqual(tp.axis_separation_deg([1, 0, 0], [-1, 0, 0]), 0.0, places=6)
        self.assertAlmostEqual(tp.axis_separation_deg([1, 0, 0], [0, 1, 0]), 90.0, places=6)


@unittest.skipUnless(HAVE_ASTROPY, "astropy is not installed")
class ThreeFrameAlignmentTests(unittest.TestCase):
    """The synthetic three-attitude round trip, injected stray motion, roll check and travel."""

    T0 = tp.parse_iso_utc("2026-10-06T06:00:00")
    SIDEREAL_900_DEG = 900.0 * tp.SIDEREAL_RATE_ARCSEC_S / 3600.0

    def test_synthetic_three_frame_round_trip_recovers_the_axis(self):
        """Both modes: A, B, C rotating exactly about a known axis must recover it and all rate ratios."""
        for mode, theta, interval, commanded in (("slew", 3.0, 60.0, 6.0),
                                                 ("tracking", self.SIDEREAL_900_DEG, 900.0, None)):
            frames, _ = three_frame_triplet(ha_hours=+2.5, dec_deg=75.0, t0=self.T0,
                                            theta1_deg=theta, theta2_deg=theta, interval_s=interval)
            results = tp.run_three_frame_alignment(**three_frame_kwargs(frames, mode, commanded=commanded))
            computed = results["computed"]
            checks = {check["id"]: check["status"] for check in results["checks"]}
            self.assertEqual(results["status"], "ok", (mode, results["checks"]))
            self.assertEqual(checks["three_frame_consistency"], "pass")
            self.assertLess(computed["consistency"]["max_ratio"], 0.01)
            self.assertEqual(checks["wcs_sign"], "pass")
            self.assertEqual(checks["axis_from_pole"], "pass")
            self.assertAlmostEqual(computed["pairs"]["ab"]["theta_deg"], theta, delta=1e-3)
            self.assertAlmostEqual(computed["pairs"]["bc"]["theta_deg"], theta, delta=1e-3)
            self.assertAlmostEqual(computed["pairs"]["ac"]["theta_deg"], 2.0 * theta, delta=1e-3)
            # the joint fit recovers the known axis; the roll-independent circle fit agrees with it
            self.assertAlmostEqual(computed["joint"]["axis_ha_hours"], 2.5, delta=2e-3)
            self.assertAlmostEqual(computed["joint"]["axis_dec_deg"], 75.0, delta=2e-3)
            self.assertLess(computed["circle_fit"]["separation_from_joint_deg"], 0.01)
            self.assertAlmostEqual(computed["circle_fit"]["axis_ha_hours"], 2.5, delta=0.02)
            self.assertAlmostEqual(computed["circle_fit"]["axis_dec_deg"], 75.0, delta=0.02)
            pole_error = 90.0 - 75.0
            hour_angle_rad = math.radians(2.5 * 15.0)
            self.assertAlmostEqual(computed["joint"]["pole_error_deg"], pole_error, delta=0.02)
            self.assertGreater(computed["joint"]["alt_error_deg"], 0.0)          # axis too high
            self.assertGreater(computed["joint"]["az_error_sky_deg_west"], 0.0)  # west of the pole
            if mode == "slew":
                self.assertEqual(checks["theta_vs_commanded"], "pass")
                self.assertEqual(checks["travel"], "pass")
                self.assertNotIn("slew_interval", checks)   # only warns when out of range
            else:
                for key in ("ab", "bc", "ac"):
                    self.assertAlmostEqual(computed["rate_ratios"][key], 1.0, delta=1e-3)
                self.assertLess(computed["rate_ratio_spread"], 1e-3)
                self.assertNotIn("tracking_interval", checks)   # 30 min span: no warn

    def test_injected_stray_motion_on_c_fails_consistency_while_pair_passes(self):
        """5' of extra rotation about a different axis on frame C: the triplet verdict must fail."""
        for mode, theta, interval, commanded in (("slew", 3.5, 60.0, 7.0),
                                                 ("tracking", self.SIDEREAL_900_DEG, 900.0, None)):
            frames, _ = three_frame_triplet(ha_hours=+2.5, dec_deg=75.0, t0=self.T0,
                                            theta1_deg=theta, theta2_deg=theta, interval_s=interval,
                                            inject_axis_deg=5.0 / 60.0)
            results = tp.run_three_frame_alignment(**three_frame_kwargs(frames, mode, commanded=commanded))
            checks = {check["id"]: check["status"] for check in results["checks"]}
            self.assertEqual(checks["three_frame_consistency"], "fail", (mode, results["checks"]))
            self.assertEqual(results["status"], "fail")
            self.assertGreater(results["computed"]["consistency"]["max_ratio"], 1.2)
            detail = [check["detail"] for check in results["checks"]
                      if check["id"] == "three_frame_consistency"][0]
            self.assertIn("non-platform motion or bad solve suspected", detail)
            # the clean A->B two-frame pair still passes on its own
            pair_kwargs = dict(mode=mode, frame_a=frames[0], frame_b=frames[1],
                               sign_attested="synthetic three-frame test: pixels are constructed")
            if mode == "slew":
                pair_kwargs.update(commanded_slew_deg=theta, slew_within_marks_confirmed=True)
            pair = tp.run_alignment(**pair_kwargs)
            self.assertEqual(pair["status"], "ok", pair["checks"])

    def test_circle_fit_is_roll_independent_and_catches_a_roll_error(self):
        """A 2-deg in-plane CD error corrupts the attitude axis but not the circle fit."""
        clean, _ = three_frame_triplet(ha_hours=+2.5, dec_deg=75.0, t0=self.T0,
                                       theta1_deg=3.0, theta2_deg=3.0)
        rolled, _ = three_frame_triplet(ha_hours=+2.5, dec_deg=75.0, t0=self.T0,
                                        theta1_deg=3.0, theta2_deg=3.0, roll_deg=2.0)
        clean_results = tp.run_three_frame_alignment(**three_frame_kwargs(clean, "slew", commanded=6.0))
        rolled_results = tp.run_three_frame_alignment(**three_frame_kwargs(rolled, "slew", commanded=6.0))
        clean_joint = np.asarray(clean_results["computed"]["joint"]["axis_unit_hadec_signed"])
        clean_circle = np.asarray(clean_results["computed"]["circle_fit"]["axis_unit_hadec_signed"])
        rolled_joint = np.asarray(rolled_results["computed"]["joint"]["axis_unit_hadec_signed"])
        rolled_circle = np.asarray(rolled_results["computed"]["circle_fit"]["axis_unit_hadec_signed"])
        self.assertLess(tp.axis_separation_deg(clean_joint, clean_circle), 0.01)
        # the in-plane CD error moves the attitude-based joint axis by degrees...
        self.assertGreater(tp.axis_separation_deg(rolled_joint, clean_joint), 1.0)
        # ...but the centre-only circle fit is unchanged (it contains no roll information)
        self.assertLess(tp.axis_separation_deg(rolled_circle, clean_circle), 1e-3)
        self.assertLess(tp.axis_separation_deg(rolled_circle, clean_joint), 0.02)
        checks = {check["id"]: check["status"] for check in rolled_results["checks"]}
        self.assertEqual(checks["three_frame_consistency"], "fail")
        self.assertGreater(rolled_results["computed"]["consistency"]["max_ratio"], 5.0)

    def test_travel_check_covers_the_full_span(self):
        frames, _ = three_frame_triplet(ha_hours=+2.5, dec_deg=75.0, t0=self.T0,
                                        theta1_deg=5.0, theta2_deg=5.0)
        results = tp.run_three_frame_alignment(**three_frame_kwargs(frames, "slew", commanded=10.0))
        self.assertEqual(results["travel"]["status"], "warn")        # above the 6-8 deg advisory
        self.assertEqual(results["status"], "ok")
        checks = {check["id"]: check for check in results["checks"]}
        self.assertEqual(checks["theta_vs_commanded"]["status"], "pass")
        self.assertEqual(checks["travel"]["status"], "warn")
        refused = tp.run_three_frame_alignment(**three_frame_kwargs(frames, "slew", commanded=18.0))
        self.assertEqual(refused["travel"]["status"], "refused")
        self.assertEqual(refused["status"], "fail")
        self.assertIn("exceeds", [c["detail"] for c in refused["checks"] if c["id"] == "travel"][0])
        unconfirmed = tp.run_three_frame_alignment(
            mode="slew", frame_a=frames[0], frame_b=frames[1], frame_c=frames[2],
            commanded_slew_deg=10.0, slew_within_marks_confirmed=None,
            sign_attested="synthetic three-frame test: pixels are constructed")
        self.assertEqual(unconfirmed["travel"]["status"], "refused")
        self.assertEqual(unconfirmed["status"], "fail")
        self.assertIn("confirm", [c["detail"] for c in unconfirmed["checks"] if c["id"] == "travel"][0])
        with self.assertRaisesRegex(ValueError, "commanded"):
            tp.run_three_frame_alignment(**three_frame_kwargs(frames, "slew", commanded=None))

    def test_three_times_must_be_distinct_and_in_capture_order(self):
        frames, _ = three_frame_triplet(ha_hours=+2.5, dec_deg=75.0, t0=self.T0,
                                        theta1_deg=3.0, theta2_deg=3.0)
        good = three_frame_kwargs(frames, "slew", commanded=6.0)
        swapped = [frames[0], dict(frames[2]), dict(frames[1])]
        with self.assertRaisesRegex(ValueError, "capture order"):
            tp.run_three_frame_alignment(**three_frame_kwargs(swapped, "slew", commanded=6.0))
        duplicated = [frames[0], dict(frames[1], time_unix=frames[0]["time_unix"]), frames[2]]
        with self.assertRaisesRegex(ValueError, "capture order"):
            tp.run_three_frame_alignment(**three_frame_kwargs(duplicated, "slew", commanded=6.0))
        missing = three_frame_kwargs(frames, "slew", commanded=6.0)
        missing["frame_c"] = {"name": "no-wcs"}
        with self.assertRaisesRegex(ValueError, "frame C"):
            tp.run_three_frame_alignment(**missing)
        self.assertEqual(tp.run_three_frame_alignment(**good)["status"], "ok")

    def test_geometry_gives_a_joint_correction_and_failures_withhold_it(self):
        geometry = {"l_az_mm": 300.0, "l_alt_mm": 200.0, "feet_adjustable": True, "path": "test",
                    "source": "test"}
        frames, _ = three_frame_triplet(ha_hours=+2.5, dec_deg=75.0, t0=self.T0,
                                        theta1_deg=5.0, theta2_deg=5.0)
        results = tp.run_three_frame_alignment(**three_frame_kwargs(frames, "slew", commanded=10.0),
                                               geometry=geometry)
        self.assertEqual(results["status"], "ok")
        self.assertIsNotNone(results["correction"])
        self.assertAlmostEqual(results["correction"]["altitude"]["error_deg_positive_too_high"],
                               results["computed"]["joint"]["alt_error_deg"], places=9)
        markdown = tp.render_three_frame_markdown(results)
        self.assertIn("Consistency verdict", markdown)
        self.assertIn("travel safety", markdown)
        injected, _ = three_frame_triplet(ha_hours=+2.5, dec_deg=75.0, t0=self.T0,
                                          theta1_deg=5.0, theta2_deg=5.0, inject_axis_deg=5.0 / 60.0)
        failed = tp.run_three_frame_alignment(**three_frame_kwargs(injected, "slew", commanded=10.0),
                                              geometry=geometry)
        self.assertEqual(failed["status"], "fail")
        self.assertIsNone(failed["correction"])
        self.assertIn("check failed", failed["correction_withheld"])


class CliTests(unittest.TestCase):
    def test_slew_mode_refusals_happen_before_any_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            base = ["--mode", "slew", "--output", str(output)]
            self.assertEqual(cli.main(base + ["--commanded-slew", "18", "--confirm-within-marks"]), 2)
            self.assertFalse(output.exists())
            self.assertEqual(cli.main(base + ["--commanded-slew", "10"]), 2)
            self.assertFalse(output.exists())
            self.assertEqual(cli.main(base + []), 1)

    def test_literal_wcs_text_is_accepted(self):
        spec = ("CRVAL1=283.428793,CRVAL2=33.167835,CRPIX1=1928.5,CRPIX2=1090.5,"
                "CD1_1=-1.385055356652E-004,CD1_2=1.059219328744E-005,"
                "CD2_1=-1.052555648903E-005,CD2_2=-1.385072975028E-004")
        wcs = cli._frame_wcs_from_spec(spec, width=W, height=H, label="A", kind="wcs")
        self.assertAlmostEqual(wcs["crval"][0], 283.428793, places=5)
        self.assertAlmostEqual(wcs["scale_arcsec_px"], 0.50007, places=5)

    def test_tracking_run_with_pasted_logs_writes_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            code = cli.main(["--mode", "tracking", "--output", str(output),
                             "--log-a", LOG_A, "--log-b", LOG_B,
                             "--time-a", TIME_A, "--time-b", TIME_B,
                             "--sign-attested", "cli test"])
            self.assertEqual(code, 0 if HAVE_ASTROPY else 1)
            if HAVE_ASTROPY:
                results = json.loads((output / "results.json").read_text(encoding="utf-8"))
                self.assertEqual(results["status"], "ok")
                self.assertAlmostEqual(results["computed"]["theta_deg"], 4.300, delta=0.01)
                self.assertTrue((output / "report.md").is_file())

    def test_three_frame_cli_refusals_before_any_work_and_plan_lists_c(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            output = tmp / "out"
            frames = []
            for index in (1, 2, 3):
                path = tmp / f"ring__{index:06d}__00-00-{index:02d}__data.fits"
                write_synthetic_fits(path, star_field(np.random.default_rng(index), 32, 40),
                                     date_obs=f"2026-09-17T00:00:{index:02d}.000")
                frames.append(path)
            base = ["--mode", "slew", "--output", str(output),
                    "--frame-a", str(frames[0]), "--frame-b", str(frames[1]), "--frame-c", str(frames[2])]
            self.assertEqual(cli.main(base + ["--commanded-slew", "18", "--confirm-within-marks"]), 2)
            self.assertFalse(output.exists())
            self.assertEqual(cli.main(base + ["--commanded-slew", "7"]), 2)
            self.assertFalse(output.exists())
            plan_out = tmp / "plan"
            code = cli.main(["--mode", "slew", "--output", str(plan_out), "--plan", "--blind",
                             "--frame-a", str(frames[0]), "--frame-b", str(frames[1]), "--frame-c", str(frames[2])])
            self.assertEqual(code, 0)
            plan = json.loads((plan_out / "plan.json").read_text(encoding="utf-8"))
            self.assertEqual([entry["label"] for entry in plan["entries"]], ["A", "B", "C"])
            for entry in plan["entries"]:
                self.assertNotEqual(entry["command"][2], entry["source"])

    def test_three_frame_cli_run_from_literal_wcs_writes_outputs(self):
        t0 = tp.parse_iso_utc("2026-10-06T06:00:00")
        sidereal = 900.0 * tp.SIDEREAL_RATE_ARCSEC_S / 3600.0
        frames, _ = three_frame_triplet(ha_hours=+2.5, dec_deg=75.0, t0=t0, theta1_deg=sidereal,
                                        theta2_deg=sidereal, interval_s=900.0)

        def literal_wcs(wcs):
            cd = np.asarray(wcs["cd"], dtype=np.float64)
            values = [("CRVAL1", wcs["crval"][0]), ("CRVAL2", wcs["crval"][1]),
                      ("CRPIX1", wcs["crpix"][0]), ("CRPIX2", wcs["crpix"][1]),
                      ("CD1_1", cd[0][0]), ("CD1_2", cd[0][1]), ("CD2_1", cd[1][0]), ("CD2_2", cd[1][1])]
            return ",".join(f"{key}={float(value)!r}" for key, value in values)

        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            code = cli.main(["--mode", "tracking", "--output", str(output),
                             "--wcs-a", literal_wcs(frames[0]["wcs"]),
                             "--wcs-b", literal_wcs(frames[1]["wcs"]),
                             "--wcs-c", literal_wcs(frames[2]["wcs"]),
                             "--time-a", frames[0]["time_utc"], "--time-b", frames[1]["time_utc"],
                             "--time-c", frames[2]["time_utc"],
                             "--site-lat", "45.5", "--site-lon", "-78.0", "--site-height", "400",
                             "--sign-attested", "synthetic cli three-frame test"])
            self.assertEqual(code, 0 if HAVE_ASTROPY else 1)
            if HAVE_ASTROPY:
                results = json.loads((output / "results.json").read_text(encoding="utf-8"))
                self.assertTrue(results["three_frame"])
                self.assertEqual(results["site"]["lat_deg"], 45.5)
                self.assertEqual(results["site"]["lon_deg"], -78.0)
                self.assertEqual(results["site"]["height_m"], 400.0)
                self.assertIn("user-supplied on the command line", results["site"]["source"])
                self.assertEqual(results["status"], "ok", results["checks"])
                self.assertEqual(results["computed"]["consistency"]["status"], "pass")
                self.assertAlmostEqual(results["computed"]["rate_ratios"]["ac"], 1.0, delta=1e-3)
                self.assertEqual([frame["label"] for frame in results["frames"]], ["A", "B", "C"])
                report = (output / "report.md").read_text(encoding="utf-8")
                self.assertIn("Consistency verdict", report)
                self.assertIn("Roll-independent circle cross-check", report)


def _self_test_fixture():
    """The north-align self-test fixture frame (burst 00h25m41s), or None when absent.

    ``ADP_FIXTURE`` overrides the fixture directory (mac/dragon-sync.sh uses the same variable);
    the default matches pi/toolkit_selftest.py: four parents up from the analysis directory (the
    resolved ``versions/<stamp>`` and ``current`` shapes both land on the toolkit root).
    """
    fixture = os.environ.get("ADP_FIXTURE") or \
        str(Path(__file__).resolve().parent.parents[4] / "selftest" / "north-align")
    burst = Path(fixture) / "00h25m41s"
    if not burst.is_dir():
        return None
    frames = sorted(p for p in burst.glob("*.fits") if not p.name.startswith("._"))
    return frames[0] if frames else None


def _real_solver():
    try:
        return tp.find_solver()
    except ValueError:
        return None


class EkosFixtureSolveTests(unittest.TestCase):
    """T11 on real data: an Ekos-named copy of the fixture frame solves with name_check="ekos"
    and is refused without it (expected RA 5.2917 h / Dec +45.943).

    Skips when the fixture or a real ASTAP solver is missing, so the Mac suite stays green.
    """

    @classmethod
    def setUpClass(cls):
        if _self_test_fixture() is None:
            raise unittest.SkipTest("north-align self-test fixture not present (ADP_FIXTURE overrides)")
        if _real_solver() is None:
            raise unittest.SkipTest("no ASTAP solver available")

    def test_ekos_named_copy_solves_and_a_plain_name_is_refused(self):
        tmp = Path(tempfile.mkdtemp(prefix="adp-ekos-fixture-"))
        try:
            raw = tmp / "ekos" / "Light"
            raw.mkdir(parents=True)
            ekos_path = raw / "Light_001.fits"
            shutil.copyfile(_self_test_fixture(), ekos_path)
            with self.assertRaisesRegex(ValueError, "AstroDMx"):
                tp.frame_metadata(ekos_path)
            meta = tp.frame_metadata(ekos_path, name_check="ekos")
            refused = tmp / "refused"
            with self.assertRaisesRegex(ValueError, "AstroDMx"):
                tp.solve_frame(meta, refused, hint_ra_hours=5.2917, hint_dec_deg=45.943,
                               search_radius_deg=10, label="a")
            self.assertEqual(list(refused.iterdir()), [])
            record = tp.solve_frame(meta, tmp / "out", hint_ra_hours=5.2917, hint_dec_deg=45.943,
                                    search_radius_deg=10, name_check="ekos", label="a")
            self.assertEqual(record["name_check"], "ekos")
            self.assertEqual(record["search_radius_deg"], 10.0)
            self.assertAlmostEqual(record["wcs"]["crval"][0] / 15.0, 5.2917, delta=0.01)
            self.assertAlmostEqual(record["wcs"]["crval"][1], 45.943, delta=0.01)
            self.assertEqual(record["raw_signature_after"], record["raw_signature_before"])
            self.assertTrue(record["raw_directory_verified_unchanged"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
