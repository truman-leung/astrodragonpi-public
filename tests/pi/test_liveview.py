"""liveview worker: FITS parsing, superpixel/HFR maths, JPEG budget, settings restore.

Needs numpy + pillow (the worker's pinned pair); run with

    uv run --offline --no-project --python 3.14 --managed-python \
        --with numpy==2.5.3 --with pillow==12.3.0 python -m unittest tests.pi.test_liveview

Without them the class is skipped so the plain stdlib discovery still passes.
"""
from __future__ import annotations

import inspect
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from tests.pi.fakes import liveview_fake_indi as fake_indi
from tests.pi.fakes import stream_indi

PI_DIR = Path(__file__).resolve().parents[2] / "pi"
if str(PI_DIR) not in sys.path:
    sys.path.insert(0, str(PI_DIR))

try:
    import numpy as np
    from PIL import Image

    import adp_indi
    import liveview

    HAVE_DEPS = True
    MISSING = ""
except ImportError as exc:  # pragma: no cover - depends on how the suite is invoked
    HAVE_DEPS = False
    MISSING = str(exc)

TOOLKIT = Path(__file__).resolve().parents[2] / "toolkit" / "stars" / "2026-10-06" / "analysis"
DEVICE = "SV705C"
GAUSSIAN_HFR_OVER_SIGMA = 1.1774100225154747      # sqrt(2 ln 2)


def load_tracking_synthetic():
    if not (TOOLKIT / "tracking_synthetic.py").is_file():
        return None
    if str(TOOLKIT) not in sys.path:
        sys.path.insert(0, str(TOOLKIT))
    try:
        import tracking_synthetic
    except ImportError:
        return None
    return tracking_synthetic


def gaussian_grey(shape, stars, *, background=1000.0, sigma=1.2, noise=0.0, seed=1):
    """A grey frame with Gaussian stars: ``stars`` is [(x, y, peak_adu)] in display pixels."""
    yy, xx = np.mgrid[0:shape[0], 0:shape[1]]
    image = np.full(shape, float(background))
    for x, y, peak in stars:
        image = image + peak * np.exp(-(((xx - x) ** 2 + (yy - y) ** 2) / (2.0 * sigma ** 2)))
    if noise:
        image = image + np.random.default_rng(seed).normal(0.0, noise, shape)
    return image


def upsample2(grey):
    """Camera-pixel stand-in for a grey frame: every display pixel is one 2x2 Bayer block."""
    return np.repeat(np.repeat(np.clip(np.rint(grey), 0, 65535).astype(np.uint16), 2, axis=0),
                     2, axis=1)


def camera_frame(shape, *, stars=(), hot=(), background=900.0, sigma=25.0, seed=11):
    """A camera-pixel frame: sky noise + Gaussian stars + hot pixels.

    ``stars`` is [(x, y, peak_adu, sigma_px)] in camera pixels (sigma_px 0.85-1.7 = FWHM 2-4 px,
    the SV705C's realistic range at 0.5001"/px); ``hot`` is [(x, y, adu_above_sky)] single pixels.
    The default sky/peak scale is the 2026-11-09 bench frame (sky ~900 ADU, peak 2752 ADU).
    """
    yy, xx = np.mgrid[0:shape[0], 0:shape[1]]
    image = np.full(shape, float(background))
    for x, y, peak, psf in stars:
        image = image + peak * np.exp(-(((xx - x) ** 2 + (yy - y) ** 2) / (2.0 * psf ** 2)))
    image = image + np.random.default_rng(seed).normal(0.0, sigma, shape)
    for x, y, value in hot:
        image[y, x] = background + value
    return np.clip(np.rint(image), 0, 65535).astype(np.uint16)


def camera_props(*, with_ccd_frame=True, with_binning=True, with_ccd_controls=True,
                 simulator=False):
    """A property dictionary like an INDI CCD driver (SVBONY-style or the simulator-style)."""
    props = {
        (DEVICE, "UPLOAD_MODE"): fake_indi.prop(
            "Switch", {"UPLOAD_CLIENT": "Off", "UPLOAD_LOCAL": "On", "UPLOAD_BOTH": "Off"}),
        (DEVICE, "CCD_FRAME_TYPE"): fake_indi.prop("Switch", {"FRAME_LIGHT": "Off", "FRAME_DARK": "On"}),
        (DEVICE, "CCD_TRANSFER_FORMAT"): fake_indi.prop("Switch", {"FORMAT_FITS": "Off", "FORMAT_NATIVE": "On"}),
        (DEVICE, "CCD_EXPOSURE"): fake_indi.prop("Number", {"CCD_EXPOSURE_VALUE": 1.0}),
        (DEVICE, "CCD_INFO"): fake_indi.prop("Number", {"CCD_MAX_X": 1280, "CCD_MAX_Y": 1024}),
    }
    if simulator:
        props[(DEVICE, "CCD_COMPRESSION")] = fake_indi.prop("Switch", {"INDI_ENABLED": "Off",
                                                                       "INDI_DISABLED": "On"})
        props[(DEVICE, "CCD_CAPTURE_FORMAT")] = fake_indi.prop("Switch", {"INDI_MONO": "On",
                                                                          "INDI_RGB": "Off"})
        props[(DEVICE, "CCD_GAIN")] = fake_indi.prop("Number", {"GAIN": 90})
        props[(DEVICE, "CCD_OFFSET")] = fake_indi.prop("Number", {"OFFSET": 0})
    else:
        props[(DEVICE, "CCD_COMPRESSION")] = fake_indi.prop("Switch", {"CCD_RAW": "Off", "CCD_FITS": "On"})
        props[(DEVICE, "CCD_CAPTURE_FORMAT")] = fake_indi.prop("Switch", {"RAW16": "Off", "RGB24": "On"})
        props[(DEVICE, "CCD_CONTROLS")] = fake_indi.prop("Number", {"Gain": 100, "Offset": 5})
    if with_binning:
        props[(DEVICE, "CCD_BINNING")] = fake_indi.prop("Number", {"HOR_BIN": 2, "VER_BIN": 2})
    if with_ccd_frame:
        props[(DEVICE, "CCD_FRAME")] = fake_indi.prop("Number", {"X": 4, "Y": 6, "WIDTH": 800,
                                                                 "HEIGHT": 600})
    return props


@unittest.skipUnless(HAVE_DEPS, f"needs numpy/pillow ({MISSING})")
class LiveViewWorkerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    # --- FITS and image maths
    def test_superpixel_averages_bayer_blocks(self):
        image = np.array([[10, 20, 30, 40],
                          [50, 60, 70, 80],
                          [90, 100, 110, 120],
                          [130, 140, 150, 160]], dtype=np.uint16)
        grey = liveview.superpixel(image)
        np.testing.assert_allclose(grey, [[35.0, 55.0], [115.0, 135.0]])

    def test_superpixel_and_block_bin_crop_odd_shapes(self):
        grey = liveview.superpixel(np.arange(15, dtype=np.uint16).reshape(5, 3))
        self.assertEqual(grey.shape, (2, 1))
        binned = liveview.block_bin(np.arange(36, dtype=np.float32).reshape(6, 6), 4)
        self.assertEqual(binned.shape, (1, 1))
        self.assertAlmostEqual(float(binned[0, 0]), float(np.arange(36).reshape(6, 6)[:4, :4].mean()))

    def test_superpixel_rgb_grbg_order(self):
        """GRBG 2x2 blocks -> (R, mean G, B): R top-right, B bottom-left, G both corners."""
        image = np.array([[10, 20, 30, 40],
                          [50, 60, 70, 80],
                          [90, 100, 110, 120],
                          [130, 140, 150, 160]], dtype=np.uint16)
        rgb = liveview.superpixel_rgb(image)
        self.assertEqual(rgb.shape, (2, 2, 3))
        np.testing.assert_allclose(rgb[0, 0], [20.0, 35.0, 50.0])
        np.testing.assert_allclose(rgb[0, 1], [40.0, 55.0, 70.0])
        np.testing.assert_allclose(rgb[1, 0], [100.0, 115.0, 130.0])
        np.testing.assert_allclose(rgb[1, 1], [120.0, 135.0, 150.0])
        odd = liveview.superpixel_rgb(np.arange(15, dtype=np.uint16).reshape(5, 3))
        self.assertEqual(odd.shape, (2, 1, 3))
        binned = liveview.block_bin(np.ones((6, 6, 3), dtype=np.float32), 4)
        self.assertEqual(binned.shape, (1, 1, 3))

    def test_white_balance_neutral_stays_neutral(self):
        """A neutral frame is left unchanged; a green cast is scaled back to neutral."""
        rgb = np.full((32, 32, 3), 1000.0, dtype=np.float32)
        out, info = liveview.white_balance(rgb)
        np.testing.assert_allclose(out, rgb)
        self.assertEqual(info["scale"], [1.0, 1.0, 1.0])
        self.assertEqual(info["background"], [1000.0, 1000.0, 1000.0])
        self.assertEqual(info["target"], 1000.0)
        green = rgb.copy()
        green[:, :, 1] *= 2.0
        balanced, info = liveview.white_balance(green)
        medians = [float(np.median(balanced[:, :, c])) for c in range(3)]
        self.assertAlmostEqual(medians[0], medians[1], places=1)
        self.assertAlmostEqual(medians[1], medians[2], places=1)
        self.assertAlmostEqual(info["scale"][1], 0.667, places=3)
        with self.assertRaises(ValueError):
            liveview.white_balance(np.ones((4, 4), dtype=np.float32))

    def test_render_frame_colour_keeps_grey_star_measurement(self):
        """``color=True`` changes the display only: HFR/star stay on the grey view."""
        grey = gaussian_grey((32, 32), [(16.0, 15.0, 5000.0)], sigma=1.2)
        pixels = upsample2(grey)
        roi = {"x": 0, "y": 0, "width": 64, "height": 64, "cx": 32, "cy": 32, "size": 64}
        jpeg_grey, meta_grey = liveview.render_frame(pixels, mode="roi", roi=roi,
                                                     stretch={"mode": "auto"},
                                                     quality=liveview.DEFAULT_QUALITY, color=False)
        jpeg_colour, meta_colour = liveview.render_frame(pixels, mode="roi", roi=roi,
                                                         stretch={"mode": "auto"},
                                                         quality=liveview.DEFAULT_QUALITY, color=True)
        self.assertEqual(meta_grey["hfr_px"], meta_colour["hfr_px"])
        self.assertEqual(meta_grey["star"], meta_colour["star"])
        self.assertFalse(meta_grey["color"])
        self.assertTrue(meta_colour["color"])
        self.assertNotIn("white_balance", meta_grey)
        self.assertIn("white_balance", meta_colour)
        self.assertEqual(Image.open(io.BytesIO(jpeg_grey)).mode, "L")
        colour = Image.open(io.BytesIO(jpeg_colour))
        self.assertEqual(colour.mode, "RGB")
        self.assertEqual(colour.size, (32, 32))

    def test_render_frame_colour_jpeg_budget(self):
        """The 3-channel JPEG must stay small enough for the same streaming budget."""
        rng = np.random.default_rng(7)
        grey = gaussian_grey((256, 256), [], background=800.0, sigma=1.3, noise=60.0, seed=7)
        yy, xx = np.mgrid[0:256, 0:256]
        for _ in range(24):
            x, y = rng.uniform(12, 244, 2)
            peak = rng.uniform(600, 4500)
            grey = grey + peak * np.exp(-(((xx - x) ** 2 + (yy - y) ** 2) / (2 * 1.3 ** 2)))
        pixels = upsample2(grey).astype(np.float32)
        pixels[0::2, 1::2] *= 0.7                    # a realistic OSC cast: red low, blue high
        pixels[1::2, 0::2] *= 1.4
        pixels = np.clip(pixels, 0, 65535).astype(np.uint16)
        roi = {"x": 0, "y": 0, "width": 512, "height": 512, "cx": 256, "cy": 256, "size": 512}
        jpeg, meta = liveview.render_frame(pixels, mode="roi", roi=roi, stretch={"mode": "auto"},
                                           quality=liveview.DEFAULT_QUALITY, color=True)
        self.assertGreater(len(jpeg), 1_000)
        self.assertLess(len(jpeg), 120_000)
        print(f"\nliveview colour JPEG: {len(jpeg)} B at quality {liveview.DEFAULT_QUALITY}, "
              f"white balance {meta['white_balance']}")
        image = Image.open(io.BytesIO(jpeg))
        self.assertEqual(image.mode, "RGB")
        self.assertEqual(image.size, (256, 256))

    def test_parse_fits_roundtrip_with_toolkit_writer(self):
        synthetic = load_tracking_synthetic()
        if synthetic is None:
            self.skipTest("toolkit tracking_synthetic.py is not in this checkout")
        image = gaussian_grey((24, 32), [(16.0, 12.0, 4000.0)])
        path = self.tmp / "frame.fits"
        synthetic.write_fits_frame(path, image, "2026-11-08T05:00:00", 0.5, gain=260, bayer="GRBG")
        pixels, cards = liveview.parse_fits(path.read_bytes())
        self.assertEqual(pixels.shape, (24, 32))
        np.testing.assert_array_equal(pixels.astype(float), np.rint(np.clip(image, 0, 65535)))
        self.assertEqual(int(float(cards["BZERO"])), 32768)
        self.assertEqual(int(float(cards["EXPTIME"])), 0)

    def test_parse_fits_rejects_a_short_payload(self):
        synthetic = load_tracking_synthetic()
        if synthetic is None:
            self.skipTest("toolkit tracking_synthetic.py is not in this checkout")
        path = self.tmp / "frame.fits"
        synthetic.write_fits_frame(path, np.zeros((8, 8)), "2026-11-08T05:00:00", 0.5)
        with self.assertRaises(adp_indi.FrameError):
            liveview.parse_fits(path.read_bytes()[:-16])

    def test_normalize_roi_rounds_and_clamps(self):
        roi = liveview.normalize_roi({"cx": 101, "cy": 77, "size": 513}, 1280, 1024)
        self.assertEqual(roi, {"x": 0, "y": 0, "width": 512, "height": 512, "cx": 256, "cy": 256,
                               "size": 512})
        roi = liveview.normalize_roi({"cx": 1279, "cy": 1023, "size": 64}, 1280, 1024)
        self.assertEqual((roi["x"], roi["y"], roi["width"]), (1216, 960, 64))
        roi = liveview.normalize_roi({"cx": 0, "cy": 0, "size": 10000}, 1280, 1024)
        self.assertEqual((roi["x"], roi["y"], roi["width"], roi["height"]), (0, 0, 1024, 1024))
        self.assertEqual((roi["cx"], roi["cy"]), (512, 512))

    def test_measure_star_hfr_matches_the_gaussian_relation(self):
        grey = gaussian_grey((64, 64), [(32.0, 30.0, 5000.0)], sigma=1.2)
        star = liveview.measure_star(grey, 32, 30)
        self.assertIsNotNone(star)
        expected = GAUSSIAN_HFR_OVER_SIGMA * 1.2
        self.assertAlmostEqual(star["hfr_sp_px"], expected, delta=0.15 * expected)
        self.assertAlmostEqual(star["cx_sp"], 32.0, delta=0.3)
        self.assertAlmostEqual(star["cy_sp"], 30.0, delta=0.3)

    def test_find_brightest_star_skips_saturated_stars(self):
        grey = gaussian_grey((64, 64), [(12.0, 12.0, 8000.0), (44.0, 40.0, 3000.0)], sigma=1.2)
        pixels = upsample2(grey)
        star, count = liveview.find_brightest_star(pixels, grey, bin_factor=2)
        self.assertEqual(count, 2)
        self.assertLess(star["cx_sp"], 20.0)                     # the brighter star
        clipped = pixels.copy()
        clipped[0:40, 0:40] = 65535                              # star 1 clipped in the camera domain
        star, _ = liveview.find_brightest_star(clipped, grey, bin_factor=2)
        self.assertGreater(star["cx_sp"], 30.0)                  # the unsaturated one
        all_clipped = np.full_like(pixels, 65535)
        star, _ = liveview.find_brightest_star(all_clipped, grey, bin_factor=2)
        self.assertIsNone(star)

    def test_footprint_size_counts_connected_camera_pixels(self):
        window = np.full((5, 5), 900.0)
        self.assertEqual(liveview.footprint_size(window, 1000.0, 2, 2), 0)
        window[2, 2] = 2000.0                                   # a lone hot pixel
        self.assertEqual(liveview.footprint_size(window, 1000.0, 2, 2), 1)
        window[1, 1] = window[3, 3] = 2000.0                    # diagonal counts: 8-connected
        self.assertEqual(liveview.footprint_size(window, 1000.0, 2, 2), 3)
        window[1:4, 1:4] = 2000.0                               # a 3x3 star footprint
        self.assertEqual(liveview.footprint_size(window, 1000.0, 2, 2), 9)
        self.assertEqual(liveview.footprint_size(window, 1000.0, 2, 2, limit=4), 4)

    def test_find_brightest_star_rejects_a_noise_and_hot_pixel_field(self):
        """Bench 2026-11-09: a capped frame at gain 260, 0.5 s reported 6 stars and hfr 8.474 px.

        Sky noise plus single-pixel and 1x2 hot spots (the frame's peak, 2752 ADU, was a hot pixel)
        must report no stars at all, so the app shows the dash instead of a made-up HFR.
        """
        pixels = camera_frame((256, 256), sigma=45.0,
                              hot=[(40, 30, 1800.0), (90, 60, 1700.0), (150, 40, 1900.0),
                                   (200, 90, 1650.0), (60, 150, 1750.0), (120, 200, 1850.0),
                                   (30, 200, 1700.0), (31, 200, 800.0),        # a 1x2 hot pair
                                   (220, 170, 1800.0), (220, 171, 700.0)])
        grey = liveview.superpixel(pixels)
        star, count = liveview.find_brightest_star(pixels, grey, bin_factor=2)
        self.assertIsNone(star)
        self.assertEqual(count, 0)
        _jpeg, meta = liveview.render_frame(pixels, mode="roi", roi=None,
                                            stretch={"mode": "auto"},
                                            quality=liveview.DEFAULT_QUALITY)
        self.assertEqual(meta["stars"], 0)
        self.assertIsNone(meta["hfr_px"])                       # the phone shows "—"
        self.assertIsNone(meta["fwhm_arcsec"])
        self.assertIsNone(meta["star"])

    def test_find_brightest_star_rejects_a_blob_wider_than_a_psf(self):
        """A broad low-contrast blob (cloud, defocus) is not a star: its HFR is far too large."""
        pixels = camera_frame((256, 256), sigma=8.0, stars=[(128.0, 128.0, 600.0, 12.0)])
        grey = liveview.superpixel(pixels)
        star, count = liveview.find_brightest_star(pixels, grey, bin_factor=2)
        self.assertIsNone(star)
        self.assertEqual(count, 0)

    def test_find_brightest_star_keeps_real_stars_in_noise(self):
        """Noise + Gaussian stars of realistic FWHM (2-4 camera px) are still found with a sane HFR.

        The bench regime (sky 900 ADU, sigma 25 ADU, stars 1200-2000 ADU above the sky).  The HFR is
        measured on the 2-camera-pixel display grid and the noise inflates the half-flux radius, so
        the tolerance is 30% for the resolved PSFs and one camera pixel for the tightest one.
        """
        stars = [(80.0, 90.0, 2000.0, 0.85, 1.0),      # FWHM 2.0 camera px
                 (170.0, 60.0, 1500.0, 1.27, 0.3),      # FWHM 3.0
                 (60.0, 190.0, 1200.0, 1.70, 0.3)]      # FWHM 4.0
        pixels = camera_frame((256, 256), stars=[star[:4] for star in stars])
        grey = liveview.superpixel(pixels)
        background = float(np.median(grey))
        star, count = liveview.find_brightest_star(pixels, grey, bin_factor=2)
        self.assertIsNotNone(star)
        self.assertEqual(count, 3)                              # every star, and no noise blob
        self.assertAlmostEqual(star["hfr_sp_px"] * 2, GAUSSIAN_HFR_OVER_SIGMA * 1.27,
                               delta=0.3 * GAUSSIAN_HFR_OVER_SIGMA * 1.27)
        for x, y, _peak, psf, tolerance in stars:
            measured = liveview.measure_star(grey, int(x) // 2, int(y) // 2, background=background)
            expected = GAUSSIAN_HFR_OVER_SIGMA * psf
            self.assertAlmostEqual(measured["hfr_sp_px"] * 2, expected, delta=tolerance * expected)

    def test_render_frame_roi_and_overview_metadata(self):
        grey = gaussian_grey((32, 32), [(16.0, 15.0, 5000.0)], sigma=1.2)
        pixels = upsample2(grey)
        roi = {"x": 0, "y": 0, "width": 64, "height": 64, "cx": 32, "cy": 32, "size": 64}
        jpeg, meta = liveview.render_frame(pixels, mode="roi", roi=roi, stretch={"mode": "auto"},
                                           quality=liveview.DEFAULT_QUALITY)
        self.assertEqual(meta["image"], {"width": 32, "height": 32, "bin": 2})
        expected = round(2 * GAUSSIAN_HFR_OVER_SIGMA * 1.2, 3)
        self.assertAlmostEqual(meta["hfr_px"], expected, delta=0.2 * expected)
        self.assertAlmostEqual(meta["fwhm_arcsec"], round(2 * meta["hfr_px"] * 0.5001, 3), places=3)
        self.assertEqual(meta["peak_adu"], int(pixels.max()))
        self.assertFalse(meta["saturated"])
        self.assertEqual(meta["stars"], 1)
        self.assertTrue(jpeg.startswith(b"\xff\xd8"))

        big = upsample2(gaussian_grey((96, 128), [(64.0, 48.0, 9000.0)]))
        jpeg, meta = liveview.render_frame(big, mode="overview", roi=None,
                                           stretch={"mode": "auto"}, quality=liveview.DEFAULT_QUALITY)
        self.assertEqual(meta["image"], {"width": 32, "height": 24, "bin": 8})
        # The overview is an 8x view: a tight PSF is undersampled there, so its HFR sits on the
        # pixel-grid floor (a few camera pixels) rather than the ROI figure.
        self.assertGreater(meta["hfr_px"], 2.0)
        self.assertLess(meta["hfr_px"], 8.0)
        blurred = upsample2(gaussian_grey((96, 128), [(64.0, 48.0, 9000.0)], sigma=4.0))
        _, meta = liveview.render_frame(blurred, mode="overview", roi=None,
                                        stretch={"mode": "auto"}, quality=liveview.DEFAULT_QUALITY)
        expected = round(8 * GAUSSIAN_HFR_OVER_SIGMA * 1.0, 3)      # sigma 4 -> 1 binned pixel
        self.assertAlmostEqual(meta["hfr_px"], expected, delta=0.25 * expected)

    def test_render_frame_hardware_roi_is_not_cropped_again(self):
        """A hardware ROI frame already is the ROI: a non-zero origin must not crop it away."""
        grey = gaussian_grey((128, 128), [(64.0, 60.0, 5000.0)], sigma=1.2)
        pixels = upsample2(grey)
        roi = liveview.normalize_roi({"cx": 640, "cy": 512, "size": 256}, 1280, 1024)
        self.assertEqual((roi["x"], roi["y"]), (512, 384))
        jpeg, meta = liveview.render_frame(pixels, mode="roi", roi=roi, roi_mode="hardware",
                                           stretch={"mode": "auto"}, quality=liveview.DEFAULT_QUALITY)
        self.assertEqual(meta["image"], {"width": 128, "height": 128, "bin": 2})
        expected = round(2 * GAUSSIAN_HFR_OVER_SIGMA * 1.2, 3)
        self.assertAlmostEqual(meta["hfr_px"], expected, delta=0.2 * expected)
        self.assertGreater(len(jpeg), 500)

    def test_render_frame_software_roi_crops_the_full_frame(self):
        """R2 fallback: ``pixels`` is the full frame and the ROI region is cropped out of it."""
        full_grey = gaussian_grey((256, 256), [(64.0, 48.0, 5000.0)], sigma=1.2)
        pixels = upsample2(full_grey)                       # 512x512 camera pixels
        roi = {"x": 64, "y": 32, "width": 128, "height": 128, "cx": 128, "cy": 96, "size": 128}
        jpeg, meta = liveview.render_frame(pixels, mode="roi", roi=roi, roi_mode="software",
                                           stretch={"mode": "auto"}, quality=liveview.DEFAULT_QUALITY)
        self.assertEqual(meta["image"], {"width": 64, "height": 64, "bin": 2})
        self.assertAlmostEqual(meta["star"]["x"], 32.0, delta=0.5)   # 64 - 32 display columns
        self.assertAlmostEqual(meta["star"]["y"], 32.0, delta=0.5)   # 48 - 16 display rows
        crop = pixels[32:160, 64:192]                                # the ROI in camera pixels
        self.assertEqual(meta["peak_adu"], int(crop.max()))
        self.assertGreater(meta["peak_adu"], 4000)
        empty = {"x": 512, "y": 256, "width": 128, "height": 128, "cx": 576, "cy": 320, "size": 128}
        with self.assertRaises(ValueError):
            liveview.render_frame(pixels, mode="roi", roi=empty, roi_mode="software",
                                  stretch={"mode": "auto"}, quality=liveview.DEFAULT_QUALITY)

    def test_render_frame_reports_saturation(self):
        grey = gaussian_grey((32, 32), [(16.0, 16.0, 90000.0)], sigma=1.2)
        pixels = upsample2(grey)
        roi = {"x": 0, "y": 0, "width": 64, "height": 64, "cx": 32, "cy": 32, "size": 64}
        _, meta = liveview.render_frame(pixels, mode="roi", roi=roi, stretch={"mode": "auto"},
                                        quality=liveview.DEFAULT_QUALITY)
        self.assertTrue(meta["saturated"])
        self.assertIsNone(meta["hfr_px"])           # no unsaturated star to measure

    def test_jpeg_size_budget_for_a_512_roi(self):
        """The 512x512 ROI -> 256x256 grey JPEG must stay inside the design's ~30 KB budget."""
        rng = np.random.default_rng(7)
        grey = gaussian_grey((256, 256), [], background=800.0, sigma=1.3, noise=60.0, seed=7)
        yy, xx = np.mgrid[0:256, 0:256]
        for _ in range(24):
            x, y = rng.uniform(12, 244, 2)
            peak = rng.uniform(600, 4500)
            grey = grey + peak * np.exp(-(((xx - x) ** 2 + (yy - y) ** 2) / (2 * 1.3 ** 2)))
        pixels = upsample2(grey)
        roi = {"x": 0, "y": 0, "width": 512, "height": 512, "cx": 256, "cy": 256, "size": 512}
        jpeg, meta = liveview.render_frame(pixels, mode="roi", roi=roi, stretch={"mode": "auto"},
                                           quality=liveview.DEFAULT_QUALITY)
        self.assertGreater(len(jpeg), 1_000, "a starfield JPEG should carry real detail")
        self.assertLess(len(jpeg), 60_000, "the design budget is ~30 KB per frame")
        print(f"\nliveview JPEG: {len(jpeg)} B at quality {liveview.DEFAULT_QUALITY}, "
              f"{meta['stars']} stars, peak {meta['peak_adu']} ADU, "
              f"hfr {meta['hfr_px']} px, stretch {meta['stretch']}")
        image = Image.open(io.BytesIO(jpeg))
        self.assertEqual(image.size, (256, 256))
        self.assertEqual(image.mode, "L")
        self.assertGreater(meta["stars"], 10)
        # A noisy sky with the same stretch: the JPEG must not balloon (4 fps at 250 ms budget).
        noisy = upsample2(gaussian_grey((256, 256), [], background=2000.0, sigma=1.3, noise=300.0))
        jpeg, _ = liveview.render_frame(noisy, mode="roi", roi=roi, stretch={"mode": "auto"},
                                        quality=liveview.DEFAULT_QUALITY)
        self.assertLess(len(jpeg), 60_000)

    def test_pace_period_holds_fps_and_never_queues(self):
        self.assertAlmostEqual(liveview.pace_period(0.1, 4.0, "roi"), 0.25)      # 250 ms
        self.assertAlmostEqual(liveview.pace_period(0.1, 2.0, "roi"), 0.5)       # default 500 ms
        self.assertAlmostEqual(liveview.pace_period(0.1, 0.2, "roi"), 5.0)
        self.assertAlmostEqual(liveview.pace_period(0.5, 4.0, "roi"), 0.62)      # exposure wins
        self.assertAlmostEqual(liveview.pace_period(5.0, 4.0, "roi"), 5.12)
        self.assertAlmostEqual(liveview.pace_period(0.1, 4.0, "overview"), 3.0)  # overview budget
        self.assertAlmostEqual(liveview.pace_period(5.0, 4.0, "overview"), 5.12)

    def test_stretch_to_uint8_auto_and_manual(self):
        grey = np.array([[100.0, 1000.0], [2000.0, 5000.0]], dtype=np.float32)
        view = liveview.stretch_to_uint8(grey, 1000.0, 5000.0)
        self.assertEqual(view.tolist(), [[0, 0], [63, 255]])       # (2000-1000)/4000*255 truncated
        black, white = liveview.auto_stretch(gaussian_grey((32, 32), [(16.0, 16.0, 4000.0)]))
        self.assertLess(black, white)
        view = liveview.stretch_to_uint8(gaussian_grey((32, 32), [(16.0, 16.0, 4000.0)]), black, white)
        self.assertEqual(int(view[16, 16]), 255)
        self.assertLess(int(view[0, 0]), 20)

    def test_auto_stretch_renders_a_saturated_frame_bright(self):
        """The bench regression: a near-saturated frame must not come out solid black."""
        rng = np.random.default_rng(11)
        grey = rng.uniform(64000.0, 65520.0, (64, 64)).astype(np.float32)
        grey.ravel()[::97] = 65520.0                          # a few fully saturated pixels
        black, white = liveview.auto_stretch(grey)
        self.assertGreaterEqual(black, 0.0)
        self.assertLessEqual(white, 65535.0)
        self.assertLess(black, white)
        view = liveview.stretch_to_uint8(grey, black, white)
        self.assertGreater(float(view.mean()), 128.0)         # bright, not black
        self.assertGreater(int(view.max()), 200)

    def test_auto_stretch_keeps_a_dark_frame_dim_but_alive(self):
        """Cap on: a dim noise field, and a hot pixel must not set the white point."""
        rng = np.random.default_rng(3)
        grey = (1000.0 + rng.normal(0.0, 50.0, (64, 64))).astype(np.float32)
        grey[5, 5] = 65520.0
        grey[40, 40] = 65520.0
        black, white = liveview.auto_stretch(grey)
        self.assertLess(black, white)
        self.assertLess(white, 60000.0)                       # the hot pixels did not set white
        view = liveview.stretch_to_uint8(grey, black, white)
        self.assertGreater(float(view.mean()), 0.0)
        self.assertLess(float(view.mean()), 128.0)            # dim
        self.assertGreater(float(view.std()), 2.0)            # visible noise, not a flat black

    def test_auto_stretch_shows_stars_over_a_dim_sky(self):
        grey = gaussian_grey((128, 128), [(30.0, 30.0, 6000.0), (90.0, 80.0, 8000.0)],
                             background=2000.0, sigma=1.5, noise=40.0, seed=5)
        black, white = liveview.auto_stretch(grey)
        self.assertLess(black, white)
        view = liveview.stretch_to_uint8(grey, black, white)
        self.assertGreaterEqual(int(view[80, 90]), 250)       # star core reaches white
        background = int(np.median(view))
        self.assertGreater(background, 0)                     # sky dim but not black
        self.assertLess(background, 60.0)

    def test_manual_stretch_with_black_at_or_above_white_is_corrected(self):
        grey = upsample2(gaussian_grey((32, 32), [(16.0, 16.0, 4000.0)]))
        roi = {"x": 0, "y": 0, "width": 64, "height": 64, "cx": 32, "cy": 32, "size": 64}
        for values in ({"black": 5000.0, "white": 1000.0},
                       {"black": 65535.0, "white": 65535.0},
                       {"black": -100.0, "white": 70000.0}):
            jpeg, meta = liveview.render_frame(
                grey, mode="roi", roi=roi, stretch={"mode": "manual", **values},
                quality=liveview.DEFAULT_QUALITY)
            used = meta["stretch"]
            self.assertEqual(used["mode"], "manual")
            self.assertGreaterEqual(used["black"], 0.0)
            self.assertLessEqual(used["white"], 65535.0)
            self.assertLess(used["black"], used["white"])
            self.assertTrue(jpeg.startswith(b"\xff\xd8"))
        # stretch_to_uint8 must not crash on a degenerate pair either
        view = liveview.stretch_to_uint8(np.zeros((2, 2), dtype=np.float32), 5000.0, 1000.0)
        self.assertEqual(view.tolist(), [[0, 0], [0, 0]])

    # --- camera settings: snapshot, apply, restore
    def test_camera_setup_applies_and_restores_every_property(self):
        client = fake_indi.FakeIndiClient(camera_props())
        setup = liveview.CameraSetup(client, DEVICE)
        setup.snapshot()
        setup.apply_upload_and_formats()
        setup.apply_binning()
        setup.apply_frame(0, 0, 512, 512)
        setup.apply_gain_offset(260, 10)

        self.assertEqual(client.prop(DEVICE, "UPLOAD_MODE")["values"]["UPLOAD_CLIENT"], "On")
        self.assertEqual(client.prop(DEVICE, "CCD_FRAME_TYPE")["values"]["FRAME_LIGHT"], "On")
        self.assertEqual(client.prop(DEVICE, "CCD_TRANSFER_FORMAT")["values"]["FORMAT_FITS"], "On")
        self.assertEqual(client.prop(DEVICE, "CCD_COMPRESSION")["values"]["CCD_RAW"], "On")
        self.assertEqual(client.prop(DEVICE, "CCD_CAPTURE_FORMAT")["values"]["RAW16"], "On")
        self.assertEqual(client.prop(DEVICE, "CCD_BINNING")["values"], {"HOR_BIN": "1", "VER_BIN": "1"})
        self.assertEqual(client.prop(DEVICE, "CCD_FRAME")["values"],
                         {"X": "0", "Y": "0", "WIDTH": "512", "HEIGHT": "512"})
        self.assertEqual(client.prop(DEVICE, "CCD_CONTROLS")["values"]["Gain"], "260")
        self.assertEqual(set(setup.changed), {"UPLOAD_MODE", "CCD_FRAME_TYPE", "CCD_TRANSFER_FORMAT",
                                              "CCD_COMPRESSION", "CCD_CAPTURE_FORMAT", "CCD_BINNING",
                                              "CCD_FRAME", "CCD_CONTROLS"})

        self.assertEqual(setup.frame_readback(), {"X": 0, "Y": 0, "WIDTH": 512, "HEIGHT": 512})
        self.assertEqual(setup.restore(), [])
        self.assertEqual(client.prop(DEVICE, "UPLOAD_MODE")["values"],
                         {"UPLOAD_CLIENT": "Off", "UPLOAD_LOCAL": "On", "UPLOAD_BOTH": "Off"})
        self.assertEqual(client.prop(DEVICE, "CCD_FRAME_TYPE")["values"],
                         {"FRAME_LIGHT": "Off", "FRAME_DARK": "On"})
        self.assertEqual(client.prop(DEVICE, "CCD_TRANSFER_FORMAT")["values"],
                         {"FORMAT_FITS": "Off", "FORMAT_NATIVE": "On"})
        self.assertEqual(client.prop(DEVICE, "CCD_COMPRESSION")["values"],
                         {"CCD_RAW": "Off", "CCD_FITS": "On"})
        self.assertEqual(client.prop(DEVICE, "CCD_CAPTURE_FORMAT")["values"],
                         {"RAW16": "Off", "RGB24": "On"})
        # R5: never the snapshot for CCD_BINNING -- it always goes back to 1x1 (a driver config
        # saved at 2x2 would otherwise stay binned through the next capture)
        self.assertEqual(client.prop(DEVICE, "CCD_BINNING")["values"], {"HOR_BIN": "1", "VER_BIN": "1"})
        self.assertEqual(client.prop(DEVICE, "CCD_FRAME")["values"],
                         {"X": "4", "Y": "6", "WIDTH": "800", "HEIGHT": "600"})
        self.assertEqual(client.prop(DEVICE, "CCD_CONTROLS")["values"], {"Gain": "100", "Offset": "5"})
        # never written back: writing CCD_EXPOSURE starts an exposure (left the SV705C Busy, bench B6)
        self.assertEqual(client.sent("CCD_EXPOSURE"), [])

    def test_camera_setup_restore_keeps_the_pre_session_value_after_a_change(self):
        client = fake_indi.FakeIndiClient(camera_props())
        setup = liveview.CameraSetup(client, DEVICE)
        setup.snapshot()
        setup.apply_gain_offset(260, 10)
        setup.apply_gain_offset(300, 12)
        self.assertEqual(setup.changed["CCD_CONTROLS"]["values"], {"Gain": "100", "Offset": "5"})
        setup.restore()
        self.assertEqual(client.prop(DEVICE, "CCD_CONTROLS")["values"], {"Gain": "100", "Offset": "5"})

    def test_camera_setup_without_ccd_frame_falls_back_to_notes(self):
        client = fake_indi.FakeIndiClient(camera_props(with_ccd_frame=False, with_binning=False))
        setup = liveview.CameraSetup(client, DEVICE)
        setup.snapshot()
        self.assertFalse(setup.apply_frame(0, 0, 64, 64))
        self.assertFalse(setup.apply_binning())
        self.assertIsNone(setup.frame_readback())
        self.assertEqual(setup.restore(), [])
        self.assertTrue(any("CCD_BINNING" in note for note in setup.notes))

    def test_camera_setup_simulator_gain_offset_properties(self):
        client = fake_indi.FakeIndiClient(camera_props(simulator=True))
        setup = liveview.CameraSetup(client, DEVICE)
        setup.snapshot()
        setup.apply_upload_and_formats()
        setup.apply_gain_offset(200, 8)
        self.assertEqual(client.prop(DEVICE, "CCD_GAIN")["values"]["GAIN"], "200")
        self.assertEqual(client.prop(DEVICE, "CCD_OFFSET")["values"]["OFFSET"], "8")
        self.assertTrue(any("no RAW16" in note for note in setup.notes))
        self.assertEqual(setup.restore(), [])
        self.assertEqual(client.prop(DEVICE, "CCD_GAIN")["values"]["GAIN"], "90")
        self.assertEqual(client.prop(DEVICE, "CCD_OFFSET")["values"]["OFFSET"], "0")

    def test_camera_setup_reports_restore_failures(self):
        client = fake_indi.FakeIndiClient(camera_props())
        setup = liveview.CameraSetup(client, DEVICE)
        setup.snapshot()
        setup.apply_binning()
        client.fail_names.add("CCD_BINNING")
        errors = setup.restore()
        self.assertEqual(len(errors), 1)
        self.assertIn("CCD_BINNING", errors[0])

    # --- spool
    def test_read_settings_clamps_and_defaults(self):
        spool = self.tmp / "spool"
        spool.mkdir()
        (spool / "settings.json").write_text(json.dumps(
            {"generation": 7, "exposure_s": 99, "fps_max": 99, "gain": "x", "offset": 5,
             "roi": {"cx": 10}, "stretch": {"mode": "weird"}}), encoding="utf-8")
        settings = liveview.read_settings(spool)
        self.assertEqual(settings["generation"], 7)
        self.assertEqual(settings["exposure_s"], 30.0)
        self.assertEqual(settings["fps_max"], 6.0)   # clamped to the stream cap (decision 11)
        self.assertEqual(settings["gain"], 260)
        self.assertEqual(settings["offset"], 5)
        self.assertIsNone(settings["roi"])
        self.assertEqual(settings["stretch"], {"mode": "auto"})
        defaults = liveview.read_settings(self.tmp / "missing")
        self.assertEqual(defaults["fps_max"], 4.0)   # stream default (decision 5)
        self.assertEqual(defaults["exposure_s"], 0.5)

    def test_write_frame_prunes_old_frames(self):
        spool = self.tmp / "spool"
        spool.mkdir()
        for seq in range(1, liveview.KEEP_FRAMES + 6):
            liveview.write_frame(spool, seq, b"J" * 10, {"seq": seq})
        frames = sorted(path.name for path in spool.glob("frame-*.jpg"))
        self.assertEqual(len(frames), liveview.KEEP_FRAMES)
        self.assertNotIn("frame-000001.jpg", frames)
        latest = json.loads((spool / "latest.json").read_text(encoding="utf-8"))
        self.assertEqual(latest["seq"], liveview.KEEP_FRAMES + 5)
        self.assertEqual(latest["jpeg_bytes"], 10)

    # --- one exposure
    def test_expose_frame_returns_the_blob(self):
        client = fake_indi.FakeExposure(data=b"ABCDEF")
        data = liveview.expose_frame(client, "dev", 0.5, stop=threading.Event(), extra=1.0)
        self.assertEqual(data, b"ABCDEF")
        self.assertEqual(client.sent[0], ("CCD_EXPOSURE", {"CCD_EXPOSURE_VALUE": "0.5"}))

    def test_expose_frame_rejects_a_non_fits_blob(self):
        client = fake_indi.FakeExposure(fmt=".jpg")
        with self.assertRaises(adp_indi.FrameError):
            liveview.expose_frame(client, "dev", 0.5, stop=threading.Event(), extra=1.0)

    def test_expose_frame_raises_on_alert_and_silence(self):
        with self.assertRaises(adp_indi.FrameError):
            liveview.expose_frame(fake_indi.FakeExposure(alert=True), "dev", 0.5,
                                  stop=threading.Event(), extra=1.0)
        with self.assertRaises(adp_indi.FrameError):
            liveview.expose_frame(fake_indi.FakeExposure(silent=True), "dev", 0.5,
                                  stop=threading.Event(), extra=1.0)

    def test_expose_frame_notices_the_stop_flag(self):
        stop = threading.Event()
        stop.set()
        with self.assertRaises(liveview.Stopped):
            liveview.expose_frame(fake_indi.FakeExposure(), "dev", 0.5, stop=stop, extra=1.0)

    def test_expose_frame_recovers_a_busy_camera_once(self):
        """Soak 2026-11-18: a mid-session idle timeout must clear the stuck camera (abort +
        settle via clear_busy) and retry, not count straight towards the fatal rule."""
        client = fake_indi.FakeExposure(data=b"ABCDEF", busy=True)
        calls = []
        data = liveview.expose_frame(
            client, "dev", 0.5, stop=threading.Event(), extra=1.0,
            clear_busy=lambda: (calls.append(1), client.clear_busy()))
        self.assertEqual(data, b"ABCDEF")
        self.assertEqual(len(calls), 1)
        self.assertEqual(client.sent[0], ("CCD_EXPOSURE", {"CCD_EXPOSURE_VALUE": "0.5"}))

    def test_expose_frame_raises_the_clear_error_when_the_camera_never_idles(self):
        """A clear_busy that cannot recover (clear_stuck_exposure's own error) propagates; no
        exposure is sent while the camera is Busy."""
        client = fake_indi.FakeExposure(busy=True)

        def clear_busy():
            raise adp_indi.StuckCameraError("dev CCD_EXPOSURE is still Busy after CCD_ABORT_EXPOSURE")

        with self.assertRaises(adp_indi.StuckCameraError):
            liveview.expose_frame(client, "dev", 0.5, stop=threading.Event(), extra=1.0,
                                  clear_busy=clear_busy)
        self.assertEqual(client.sent, [])


# --- the stream mode (docs/design/liveview-stream-2026-11-15.md) -----------------------------------

def stream_props(*, sensor=(1280, 1024), pre_binning=(1, 1), frame=None, stream_frame=None,
                 with_stream=True,
                 with_binning=True, with_limits=True, with_depth=True, with_encoder=True):
    """camera_props() plus the SV705C's stream properties and their def limits.

    ``frame``/``stream_frame`` set CCD_FRAME/CCD_STREAM_FRAME (both unbinned units); the stream
    frame defaults to the full sensor."""
    props = camera_props(with_binning=with_binning)
    props[(DEVICE, "CCD_INFO")] = fake_indi.prop("Number", {"CCD_MAX_X": sensor[0],
                                                            "CCD_MAX_Y": sensor[1]})
    if with_binning:
        props[(DEVICE, "CCD_BINNING")] = fake_indi.prop("Number", {"HOR_BIN": pre_binning[0],
                                                                    "VER_BIN": pre_binning[1]})
    if frame is None:
        frame = (0, 0, sensor[0], sensor[1])
    props[(DEVICE, "CCD_FRAME")] = fake_indi.prop("Number", {"X": frame[0], "Y": frame[1],
                                                             "WIDTH": frame[2], "HEIGHT": frame[3]})
    if with_stream:
        props[(DEVICE, "CCD_VIDEO_STREAM")] = fake_indi.prop(
            "Switch", {"STREAM_ON": "Off", "STREAM_OFF": "On"})
        if stream_frame is None:
            stream_frame = (0, 0, sensor[0], sensor[1])
        stream = fake_indi.prop("Number", {"X": stream_frame[0], "Y": stream_frame[1],
                                           "WIDTH": stream_frame[2], "HEIGHT": stream_frame[3]})
        stream["limits"] = {"X": {"min": "0", "max": str(sensor[0] - 1)},
                            "Y": {"min": "0", "max": str(sensor[1] - 1)},
                            "WIDTH": {"min": "10", "max": str(sensor[0] // pre_binning[0])},
                            "HEIGHT": {"min": "10", "max": str(sensor[1] // pre_binning[1])}}
        props[(DEVICE, "CCD_STREAM_FRAME")] = stream
        props[(DEVICE, "STREAMING_EXPOSURE")] = fake_indi.prop(
            "Number", {"STREAMING_EXPOSURE_VALUE": 0.1, "STREAMING_DIVISOR_VALUE": 1})
    if with_limits:
        props[(DEVICE, "LIMITS")] = fake_indi.prop("Number", {"LIMITS_BUFFER_MAX": 512,
                                                              "LIMITS_PREVIEW_FPS": 10})
    if with_depth:
        props[(DEVICE, "STREAM_FULL_DEPTH")] = fake_indi.prop(
            "Switch", {"FULL_DEPTH_8BIT": "On", "FULL_DEPTH_16BIT": "Off"})
    if with_encoder:
        props[(DEVICE, "CCD_STREAM_ENCODER")] = fake_indi.prop("Switch", {"RAW": "On", "MJPEG": "Off"})
    return props


def write_settings(spool, **overrides):
    settings = {"generation": 1, "exposure_s": 0.1, "gain": 100, "offset": 0, "roi": None,
                "fps_max": 4, "stretch": {"mode": "auto"}, "color": False}
    settings.update(overrides)
    spool.mkdir(parents=True, exist_ok=True)
    (spool / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    return settings


def read_json_file(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def wait_for(predicate, timeout=15.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def start_worker(server, spool, *extra_args):
    """The real worker, in-process, against the fake driver."""
    args = liveview.parse_args(["--host", "127.0.0.1", "--port", str(server.port),
                                "--device", stream_indi.DEVICE, "--spool", str(spool),
                                *extra_args])
    worker = liveview.Worker(args)
    thread = threading.Thread(target=worker.run, daemon=True)
    thread.start()
    return worker, thread


def stop_worker(worker, thread):
    worker.stop.set()
    thread.join(timeout=25)
    return not thread.is_alive()


@unittest.skipUnless(HAVE_DEPS, f"needs numpy/pillow ({MISSING})")
class LiveViewStreamTests(unittest.TestCase):
    """Decode, stream detection, the restore order and the binned-overview render."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_decode_stream_frame_8bit_scales_by_64(self):
        """N2: 8-bit x 64 = 16-bit-equivalent ADU (measured on a dark flat only; B26 checks it).

        The driver's 8-bit value is its 16-bit level / 64 (8-bit 255 = 16 320 ADU = 12-bit level
        1020), so the old x256 scale read a star at 23 % of the sensor range as saturated and put
        the peak readout 4x above the exposure frames' scale."""
        pixels, depth = liveview.decode_stream_frame(bytes([0, 1, 255, 7]), 2, 2)
        self.assertEqual(depth, 8)
        self.assertEqual(liveview.STREAM_8BIT_SCALE, 64)
        self.assertEqual(liveview.STREAM_8BIT_CEILING_ADU, 255 * 64)
        np.testing.assert_array_equal(pixels, [[0, 64], [16320, 448]])

    def test_decode_stream_frame_16bit_is_little_endian(self):
        """Measured on the SV705C 2026-11-15: the 12-bit level x16, low byte first."""
        values = [0x0AB0, 0x0000, 0xFFF0, 0x1230]
        self.assertTrue(all(value % 16 == 0 for value in values))     # the driver's levels are x16
        data = b"".join(int(value).to_bytes(2, "little") for value in values)
        pixels, depth = liveview.decode_stream_frame(data, 2, 2)
        self.assertEqual(depth, 16)
        np.testing.assert_array_equal(pixels.ravel(), values)
        swapped, _ = liveview.decode_stream_frame(data, 2, 2, byteorder=">")
        self.assertNotEqual(int(swapped.ravel()[0]), values[0])       # big-endian would differ

    def test_decode_stream_frame_rejects_a_wrong_length_or_format(self):
        with self.assertRaises(adp_indi.FrameError):
            liveview.decode_stream_frame(b"\x00" * 3, 2, 2)
        with self.assertRaises(adp_indi.FrameError):
            liveview.decode_stream_frame(b"\x00" * 4, 2, 2, fmt=".stream_jpg")
        with self.assertRaises(adp_indi.FrameError):
            liveview.decode_stream_frame(b"", 0, 2)

    def test_stream_supported_needs_all_three_properties(self):
        self.assertTrue(liveview.stream_supported(fake_indi.FakeIndiClient(stream_props()), DEVICE))
        for name in liveview.STREAM_PROPS:
            props = stream_props()
            del props[(DEVICE, name)]
            self.assertFalse(liveview.stream_supported(fake_indi.FakeIndiClient(props), DEVICE), name)

    def test_camera_setup_restores_binning_before_the_frames(self):
        """The bench failure: a frame restore while still binned is refused by the driver."""
        client = fake_indi.FakeIndiClient(stream_props(sensor=(1280, 1024)), range_check=True)
        setup = liveview.CameraSetup(client, DEVICE)
        setup.snapshot()
        setup.apply_binning(2, 2)
        setup.apply_frame(0, 0, 640, 512)
        setup.apply_frame(0, 0, 320, 256, name="CCD_STREAM_FRAME")   # unbinned: 160x128 under 2x2
        setup.apply_number("STREAMING_EXPOSURE", {"STREAMING_EXPOSURE_VALUE": 0.05})
        setup.apply_stream_fps(4)
        setup.apply_switch_element("STREAM_FULL_DEPTH", "FULL_DEPTH_16BIT")
        self.assertEqual(setup.restore(), [])            # reversed, the range check would refuse
        names = [name for name, _values in client.sets]
        self.assertLess(names.index("CCD_BINNING"), names.index("CCD_FRAME"))
        self.assertLess(names.index("CCD_FRAME"), names.index("CCD_STREAM_FRAME"))
        self.assertEqual(client.prop(DEVICE, "CCD_BINNING")["values"], {"HOR_BIN": "1", "VER_BIN": "1"})
        self.assertEqual(client.prop(DEVICE, "CCD_FRAME")["values"],
                         {"X": "0", "Y": "0", "WIDTH": "1280", "HEIGHT": "1024"})
        self.assertEqual(client.prop(DEVICE, "LIMITS")["values"]["LIMITS_PREVIEW_FPS"], "10")
        self.assertEqual(client.prop(DEVICE, "STREAM_FULL_DEPTH")["values"],
                         {"FULL_DEPTH_8BIT": "On", "FULL_DEPTH_16BIT": "Off"})

    def test_apply_binning_waits_the_measured_re_send_out(self):
        """Measured 2026-11-19: a CCD_BINNING write makes the SV705C re-send the frame/stream
        def*Vectors ~35 ms later (it deletes nothing; 2026-11-18 believed it did).  A re-send
        arriving after the next write counts as that write's echo, so apply_binning waits the
        re-send out before the caller writes anything else."""
        client = fake_indi.FakeIndiClient(stream_props(sensor=(1280, 1024)))
        setup = liveview.CameraSetup(client, DEVICE)
        setup.snapshot()
        setup.apply_binning(2, 2)
        self.assertEqual(client.sent("CCD_BINNING"), [{"HOR_BIN": "2", "VER_BIN": "2"}])
        self.assertGreaterEqual(time.monotonic() - client.last_definition_at[DEVICE],
                                liveview.DEFINITIONS_QUIET_S)

    def test_camera_setup_snapshots_and_restores_the_stream_properties(self):
        client = fake_indi.FakeIndiClient(stream_props())
        setup = liveview.CameraSetup(client, DEVICE)
        setup.snapshot()
        self.assertTrue({"CCD_STREAM_FRAME", "STREAMING_EXPOSURE", "LIMITS", "CCD_STREAM_ENCODER",
                         "STREAM_FULL_DEPTH"} <= set(setup.saved))
        self.assertNotIn("CCD_VIDEO_STREAM", setup.saved)     # switched off, never restored by value

    def test_camera_setup_reports_a_stream_restore_failure(self):
        client = fake_indi.FakeIndiClient(stream_props())
        setup = liveview.CameraSetup(client, DEVICE)
        setup.snapshot()
        setup.apply_number("STREAMING_EXPOSURE", {"STREAMING_EXPOSURE_VALUE": 0.05})
        client.fail_names.add("STREAMING_EXPOSURE")
        errors = setup.restore()
        self.assertEqual(len(errors), 1)
        self.assertIn("STREAMING_EXPOSURE", errors[0])

    def test_camera_setup_restore_forces_binning_1x1_and_logs_the_snapshot(self):
        """R5: the snapshot is never put back for CCD_BINNING -- a 2x2 config survives a restart."""
        client = fake_indi.FakeIndiClient(camera_props())        # the snapshot is binned 2x2
        log = []
        setup = liveview.CameraSetup(client, DEVICE, log=log.append)
        setup.snapshot()
        setup.apply_binning()                                    # the stream wants 1x1
        self.assertEqual(setup.restore(), [])
        self.assertEqual(client.prop(DEVICE, "CCD_BINNING")["values"],
                         {"HOR_BIN": "1", "VER_BIN": "1"})
        self.assertTrue(any("was binned 2x2" in message for message in log), log)

    def test_camera_setup_restore_writes_binning_1x1_even_when_untouched(self):
        """R5: a session that never wrote CCD_BINNING (already 2x2) still restores 1x1."""
        client = fake_indi.FakeIndiClient(camera_props())
        log = []
        setup = liveview.CameraSetup(client, DEVICE, log=log.append)
        setup.snapshot()
        setup.apply_gain_offset(260, 10)                          # never touches CCD_BINNING
        self.assertEqual(setup.restore(), [])
        self.assertEqual(client.prop(DEVICE, "CCD_BINNING")["values"],
                         {"HOR_BIN": "1", "VER_BIN": "1"})
        self.assertTrue(any("was binned 2x2" in message for message in log), log)

    def test_camera_setup_restores_properties_defined_after_the_snapshot(self):
        """2026-12-25: a definition later than the snapshot must not lose its restore.  The first
        write records the value it replaces; a frame defined while this session already had the
        camera binned reads in binned units, so the full sensor is recorded for it instead."""
        client = fake_indi.FakeIndiClient(stream_props(sensor=(1280, 1024)))
        late = {name: client.props.pop((DEVICE, name))
                for name in ("CCD_BINNING", "CCD_STREAM_FRAME", "LIMITS", "STREAMING_EXPOSURE")}
        setup = liveview.CameraSetup(client, DEVICE)
        setup.snapshot()
        setup.sensor = (1280, 1024)
        for name, spec in late.items():
            client.props[(DEVICE, name)] = spec
        setup.apply_binning(2, 2)                 # the stored full frame now reads back 640x512
        setup.apply_frame(0, 0, 640, 512, name="CCD_STREAM_FRAME")
        setup.apply_stream_fps(4)
        setup.apply_number("STREAMING_EXPOSURE", {"STREAMING_EXPOSURE_VALUE": 0.05})
        self.assertEqual(setup.restore(), [])
        self.assertEqual(client.prop(DEVICE, "CCD_BINNING")["values"],
                         {"HOR_BIN": "1", "VER_BIN": "1"})
        self.assertEqual(client.prop(DEVICE, "CCD_STREAM_FRAME")["values"],
                         {"X": "0", "Y": "0", "WIDTH": "1280", "HEIGHT": "1024"})
        self.assertEqual(client.prop(DEVICE, "LIMITS")["values"]["LIMITS_PREVIEW_FPS"], "10")

    def test_camera_setup_restores_the_full_stream_frame_of_a_binned_snapshot(self):
        """A killed overview session leaves the camera at 2x2, where the full stream frame reads
        640x512; that snapshot written back under 1x1 would leave a quarter of the sensor."""
        client = fake_indi.FakeIndiClient(stream_props(sensor=(1280, 1024)))
        client.new_vector(DEVICE, "CCD_BINNING", "Number", {"HOR_BIN": 2, "VER_BIN": 2})
        setup = liveview.CameraSetup(client, DEVICE)
        setup.snapshot()
        setup.sensor = (1280, 1024)
        self.assertEqual(setup.saved["CCD_STREAM_FRAME"]["values"]["WIDTH"], "640")
        setup.apply_binning(1, 1)
        setup.apply_frame(0, 0, 64, 64, name="CCD_STREAM_FRAME")
        self.assertEqual(setup.restore(), [])
        self.assertEqual(client.prop(DEVICE, "CCD_STREAM_FRAME")["values"],
                         {"X": "0", "Y": "0", "WIDTH": "1280", "HEIGHT": "1024"})

    def test_an_unconfirmed_stream_off_is_settled_only_by_another_write(self):
        """A later source that never switched the stream on must not clear an earlier one's debt
        because the last readback happens to say off."""
        client = fake_indi.FakeIndiClient(stream_props())
        worker = liveview.Worker(liveview.parse_args(["--spool", str(self.tmp / "owed")]))
        worker.stream_off_owed = True
        worker.stream = liveview.StreamSource(
            client, DEVICE, liveview.CameraSetup(client, DEVICE), shape="overview", roi=None,
            width=1280, height=1024, exposure_s=0.1, fps=2, stop=threading.Event(),
            log=lambda message: None)
        before = client.updates(DEVICE, "CCD_VIDEO_STREAM")
        worker._stop_stream()
        self.assertEqual(client.updates(DEVICE, "CCD_VIDEO_STREAM"), before + 1)
        self.assertFalse(worker.stream_off_owed)

    def test_camera_setup_restore_reports_a_write_the_driver_never_applied(self):
        """set_and_confirm only warns when the driver stays silent, so the restore reads the
        binning and the frames back: a camera still windowed or binned is a restore error."""
        for ignored in ("CCD_BINNING", "CCD_FRAME", "CCD_STREAM_FRAME"):
            with self.subTest(ignored=ignored):
                client = fake_indi.FakeIndiClient(stream_props(sensor=(1280, 1024)))
                setup = liveview.CameraSetup(client, DEVICE)
                setup.snapshot()
                setup.apply_binning(2, 2)
                setup.apply_frame(0, 0, 640, 512)
                setup.apply_frame(0, 0, 320, 256, name="CCD_STREAM_FRAME")
                write = client.set_and_confirm

                def silent(device, name, kind, values, timeout=5.0):
                    if name != ignored:
                        write(device, name, kind, values, timeout)
                client.set_and_confirm = silent
                errors = setup.restore()
                self.assertTrue(any(ignored in error for error in errors), errors)

    def test_stream_depth_defaults_to_8_bit_with_a_16_bit_env_override(self):
        """R3: 8-bit until bench B26 step 5 passes at 16-bit; the env brings 16-bit back."""
        os.environ.pop(liveview.STREAM_16BIT_ENV, None)
        self.assertEqual(liveview.stream_depth_element(), "FULL_DEPTH_8BIT")
        os.environ[liveview.STREAM_16BIT_ENV] = "1"
        self.addCleanup(lambda: os.environ.pop(liveview.STREAM_16BIT_ENV, None))
        self.assertEqual(liveview.stream_depth_element(), "FULL_DEPTH_16BIT")
        os.environ[liveview.STREAM_16BIT_ENV] = "0"
        self.assertEqual(liveview.stream_depth_element(), "FULL_DEPTH_8BIT")

    def test_stream_fps_element_rounds_to_the_driver_throttle(self):
        """N1: fps_max is camera-facing only when this value changes (LIMITS_PREVIEW_FPS 1..6)."""
        self.assertEqual(liveview.stream_fps_element(4.0), 4)
        self.assertEqual(liveview.stream_fps_element(4.2), 4)      # same driver value: no restart
        self.assertEqual(liveview.stream_fps_element(4.6), 5)
        self.assertEqual(liveview.stream_fps_element(0.5), 1)      # clamped
        self.assertEqual(liveview.stream_fps_element(9), 6)

    def test_the_driver_throttle_has_headroom_over_the_pace(self):
        """Review 2026-11-18 F4, measured on the Pi 2026-11-19: with LIMITS_PREVIEW_FPS equal to
        the rate the exposure allows (0.5 s -> 2 fps, the overview default) the SV705C drops every
        other frame: fps_max 2 ran at ~950 ms, 3 and 4 at ~480 ms. The worker paces at fps_max;
        the driver gets one frame per second of headroom (clamped to 6)."""
        self.assertEqual(liveview.stream_fps_limit(2.0), 3)
        self.assertEqual(liveview.stream_fps_limit(4.0), 5)
        self.assertEqual(liveview.stream_fps_limit(4.2), 5)
        self.assertEqual(liveview.stream_fps_limit(0.5), 2)
        self.assertEqual(liveview.stream_fps_limit(6.0), 6)
        self.assertEqual(liveview.stream_fps_limit(9), 6)

    def test_wait_for_definitions_waits_out_a_burst_and_reports_presence(self):
        """Measured 2026-11-19: the SV705C defines its core properties first and its stream set a
        moment later (twice), so presence must not be read until the burst is quiet -- and the
        wait reports the stream properties present once they are there."""
        device = DEVICE

        class Client:
            def __init__(self):
                self.props = {(device, "CCD_FRAME"): {"kind": "Number"}}
                self.last_definition_at = {device: time.monotonic()}
                self.pumps = 0

            def prop(self, d, name):
                return self.props.get((d, name))

            def pump(self, timeout):
                self.pumps += 1
                time.sleep(min(timeout, 0.01))
                if self.pumps == 2:               # the stream group arrives a moment later
                    self.props[(device, "STREAMING_EXPOSURE")] = {"kind": "Number"}
                    self.last_definition_at[device] = time.monotonic()

        client = Client()
        self.assertTrue(liveview.wait_for_definitions(client, device, ["STREAMING_EXPOSURE"],
                                                      timeout=2.0, quiet=0.05))
        self.assertGreaterEqual(client.pumps, 2)   # it waited, not read presence at the door
        self.assertIsNotNone(client.prop(device, "STREAMING_EXPOSURE"))

    def test_wait_for_definitions_keeps_waiting_for_a_missing_name(self):
        """Quiet is not settled while a named property is missing: a busy CPU can hold the stream
        set back for longer than the quiet window (2026-12-25).  A driver that genuinely lacks it
        costs the whole timeout, once per session start; without names the quiet window decides."""
        device = DEVICE

        class Client:
            def __init__(self):
                self.last_definition_at = {device: time.monotonic()}

            def prop(self, d, name):
                return None

            def pump(self, timeout):
                time.sleep(min(timeout, 0.01))

        started = time.monotonic()
        self.assertFalse(liveview.wait_for_definitions(Client(), device, ["STREAMING_EXPOSURE"],
                                                       timeout=0.4, quiet=0.05))
        self.assertGreaterEqual(time.monotonic() - started, 0.4)
        started = time.monotonic()
        self.assertTrue(liveview.wait_for_definitions(Client(), device, timeout=5.0, quiet=0.05))
        self.assertLess(time.monotonic() - started, 2.0)     # the quiet window, not the timeout

    def test_wait_for_definitions_since_waits_out_the_measured_re_send(self):
        """A CCD_BINNING write makes the driver re-send def*Vectors ~35 ms later (measured
        2026-11-19).  ``since`` is the write's timestamp, so a def that arrives after it restarts
        the quiet window -- the next write must not be confirmed by it."""
        device = DEVICE

        class Client:
            def __init__(self):
                self.props = {(device, "CCD_FRAME"): {"kind": "Number"}}
                self.last_definition_at = {device: time.monotonic() - 5.0}
                self.def_at = None
                self.pumps = 0

            def prop(self, d, name):
                return self.props.get((d, name))

            def pump(self, timeout):
                self.pumps += 1
                time.sleep(min(timeout, 0.01))
                if self.pumps == 1:               # the re-send, right after the write
                    self.def_at = time.monotonic()
                    self.last_definition_at[device] = self.def_at

        client = Client()
        since = time.monotonic()                  # like apply_binning's pre-write timestamp
        self.assertTrue(liveview.wait_for_definitions(client, device, since=since, timeout=2.0,
                                                      quiet=0.05))
        self.assertIsNotNone(client.def_at)
        # the quiet window ran from the re-send, not from the write
        self.assertGreaterEqual(time.monotonic() - client.def_at, 0.05)

    def test_wait_for_definitions_settled_burst_costs_nothing(self):
        """A client with no def on record (the unit fakes, and every driver past its burst) is
        settled at once -- the session start must not pay the quiet window again."""
        client = fake_indi.FakeIndiClient(stream_props())
        started = time.monotonic()
        self.assertTrue(liveview.wait_for_definitions(client, DEVICE, liveview.STREAM_PROPS))
        self.assertLess(time.monotonic() - started, liveview.DEFINITIONS_QUIET_S)

    def test_overview_stream_default_is_two_fps(self):
        """Soak 2026-11-18 (heat): the overview stream ran at 3 fps at 77.6 C average (the soft
        limit flagged most of the time) against 73.0 C for the region stream at 4 fps, and KStars
        receives every stream frame anyway; the app's overview default drops to 2 fps.  The user's
        fps_max still caps it and the region default stays 4.  (The default lives in the front
        end's liveFpsMax, so pin the sent value there.)"""
        text = (PI_DIR / "app" / "app.js").read_text(encoding="utf-8")
        self.assertIn('function liveFpsMax() { return state.focusView === "overview" ? 2 : 4; }',
                      text)

    def test_stream_source_geometry_is_in_unbinned_sensor_units(self):
        """Measured 2026-11-18: CCD_FRAME and CCD_STREAM_FRAME are written in unbinned sensor
        units even under 2x2 -- the driver converts and rounds itself (a 1928x1090 request under
        2x2 became a top-left 960x544 stream) -- so the overview asks for the full sensor and
        never assumes width // 2."""
        client = fake_indi.FakeIndiClient(stream_props(sensor=(3856, 2180)))
        setup = liveview.CameraSetup(client, DEVICE)
        setup.snapshot()
        stop = threading.Event()
        overview = liveview.StreamSource(client, DEVICE, setup, shape="overview", roi=None,
                                         width=3856, height=2180, exposure_s=0.1, fps=4,
                                         stop=stop, log=lambda message: None)
        overview.setup.apply_binning(2, 2)
        self.assertEqual(overview.frame_geometry(), (0, 0, 3856, 2180))   # unbinned, not /2
        # the driver's conversion is a candidate, not an assumption: the full-sensor request
        # becomes the binned sensor, and 1928x1090 rounds to 960x544 (964x545 binned)
        self.assertEqual(overview._frame_size_candidates((0, 0, 3856, 2180),
                                                         {"X": 0, "Y": 0, "WIDTH": 1928,
                                                          "HEIGHT": 1090}),
                         [(1928, 1090)])
        self.assertEqual(overview._frame_size_candidates((0, 0, 1928, 1090), None), [(960, 544)])
        region = liveview.StreamSource(client, DEVICE, setup, shape="roi",
                                       roi=liveview.normalize_roi({"cx": 1928, "cy": 1090, "size": 512},
                                                                  3856, 2180),
                                       width=3856, height=2180, exposure_s=0.1, fps=4,
                                       stop=stop, log=lambda message: None)
        region.setup.apply_binning(1, 1)
        self.assertEqual(region.frame_geometry(), (1672, 834, 512, 512))
        # a stale readback (the old value) stays a candidate; the first frame picks (see below)
        self.assertEqual(region._frame_size_candidates((1672, 834, 512, 512),
                                                       {"X": 0, "Y": 0, "WIDTH": 3856,
                                                        "HEIGHT": 2180}),
                         [(512, 512), (3856, 2180)])

    def test_stream_source_puts_the_full_frame_back_before_the_stream_frame(self):
        """The Pi failure of 2026-11-18: the stream frame's limits follow the current CCD_FRAME.

        With the 512 px region left on CCD_FRAME, the driver refused the centred 512 px window at
        X=1672 ("Invalid range for Left (X). Valid range is from 0 to 511. Requested value is
        1672") and the session fell back to single exposures.  The stream source must write the
        full frame back first, then the stream frame."""
        client = fake_indi.FakeIndiClient(stream_props(sensor=(3856, 2180),
                                                       frame=(1672, 834, 512, 512),
                                                       stream_frame=(0, 0, 3856, 2180)),
                                          range_check=True)
        setup = liveview.CameraSetup(client, DEVICE)
        setup.snapshot()
        source = liveview.StreamSource(client, DEVICE, setup, shape="roi",
                                       roi=liveview.normalize_roi({"cx": 1928, "cy": 1090,
                                                                   "size": 512}, 3856, 2180),
                                       width=3856, height=2180, exposure_s=0.1, fps=4,
                                       stop=threading.Event(), log=lambda message: None)
        client.script_blob(bytes([9]) * (512 * 512))
        source.start()
        names = [name for name, _values in client.sets]
        self.assertLess(names.index("CCD_FRAME"), names.index("CCD_STREAM_FRAME"))
        self.assertEqual(client.sent("CCD_FRAME")[-1],
                         {"X": "0", "Y": "0", "WIDTH": "3856", "HEIGHT": "2180"})
        self.assertEqual(client.sent("CCD_STREAM_FRAME")[-1],
                         {"X": "1672", "Y": "834", "WIDTH": "512", "HEIGHT": "512"})
        self.assertTrue(source.stop())

    def test_stream_source_overview_writes_the_unbinned_full_sensor(self):
        """The overview start, measured 2026-11-18: binning 2x2 with CCD_FRAME and
        CCD_STREAM_FRAME both 0,0,W,H in unbinned units; the driver reads back (and streams) the
        binned, rounded size -- 128x96 here -- and that is what the source decodes."""
        client = fake_indi.FakeIndiClient(stream_props(sensor=(256, 192), frame=(0, 0, 128, 96),
                                                      stream_frame=(0, 0, 128, 96)))
        setup = liveview.CameraSetup(client, DEVICE)
        setup.snapshot()
        source = liveview.StreamSource(client, DEVICE, setup, shape="overview", roi=None,
                                       width=256, height=192, exposure_s=0.1, fps=3,
                                       stop=threading.Event(), log=lambda message: None)
        client.script_blob(bytes([7]) * (128 * 96))          # what the driver's stream sends
        source.start()
        self.assertEqual(client.sent("CCD_FRAME")[-1],
                         {"X": "0", "Y": "0", "WIDTH": "256", "HEIGHT": "192"})
        self.assertEqual(client.sent("CCD_STREAM_FRAME")[-1],
                         {"X": "0", "Y": "0", "WIDTH": "256", "HEIGHT": "192"})
        self.assertEqual(client.prop(DEVICE, "CCD_STREAM_FRAME")["values"],
                         {"X": "0", "Y": "0", "WIDTH": "128", "HEIGHT": "96"})
        self.assertEqual((source.frame_width, source.frame_height), (128, 96))
        pixels, depth = source.next_frame(timeout=0.5)       # the frame start() already had
        self.assertEqual(depth, 8)
        self.assertEqual(pixels.shape, (96, 128))
        self.assertTrue(source.stop())

    def test_stream_source_decides_the_frame_size_from_the_first_frame(self):
        """Measured 2026-11-18 (E6): the CCD_STREAM_FRAME readback can lag -- the driver showed
        0,0,3856,2180 while the frames were already 512x512 -- so the first frame's own length
        picks the size out of the candidates (the request's converted size and the echo), and an
        exact readback match is not a fallback condition."""
        client = fake_indi.FakeIndiClient(stream_props(sensor=(1280, 1024)),
                                          range_check=True, stale_stream_frame_readback=True)
        setup = liveview.CameraSetup(client, DEVICE)
        setup.snapshot()
        source = liveview.StreamSource(client, DEVICE, setup, shape="roi",
                                       roi=liveview.normalize_roi({"cx": 640, "cy": 512, "size": 64},
                                                                  1280, 1024),
                                       width=1280, height=1024, exposure_s=0.1, fps=4,
                                       stop=threading.Event(), log=lambda message: None)
        source._apply_config()
        # the write's echo was still the old 1280x1024 (it catches up only on the next pump)
        self.assertEqual(client.prop(DEVICE, "CCD_STREAM_FRAME")["values"],
                         {"X": "0", "Y": "0", "WIDTH": "1280", "HEIGHT": "1024"})
        self.assertEqual(source.candidates, [(64, 64), (1280, 1024)])
        client.script_blob(bytes([5]) * (64 * 64))
        source.switch_on()
        _pixels, depth = source._first_frame()
        self.assertEqual(depth, 8)
        self.assertEqual((source.frame_width, source.frame_height), (64, 64))
        self.assertEqual(source.malformed, 0)
        self.assertTrue(source.stop())

    def test_stream_source_refuses_a_refused_stream_frame(self):
        client = fake_indi.FakeIndiClient(stream_props(), range_check=True)
        setup = liveview.CameraSetup(client, DEVICE)
        setup.snapshot()
        client.fail_names.add("CCD_STREAM_FRAME")
        source = liveview.StreamSource(client, DEVICE, setup, shape="roi",
                                       roi=liveview.normalize_roi({"cx": 640, "cy": 512, "size": 64},
                                                                  1280, 1024),
                                       width=1280, height=1024, exposure_s=0.1, fps=4,
                                       stop=threading.Event(), log=lambda message: None)
        with self.assertRaises(liveview.StreamFallback):
            source.start()
        self.assertTrue(source.stop())     # the driver still confirms the stream is off

    def test_stream_source_yields_only_the_newest_frame(self):
        client = fake_indi.FakeIndiClient(stream_props())
        setup = liveview.CameraSetup(client, DEVICE)
        setup.snapshot()
        source = liveview.StreamSource(client, DEVICE, setup, shape="roi",
                                       roi=liveview.normalize_roi({"cx": 640, "cy": 512, "size": 64},
                                                                  1280, 1024),
                                       width=1280, height=1024, exposure_s=0.1, fps=4,
                                       stop=threading.Event(), log=lambda message: None)
        first = bytes([3]) * (64 * 64)
        client.script_blob(first)                            # the driver's first frame
        source.start()
        self.assertEqual(source.frame_width, 64)
        self.assertEqual(client.max_blobs, liveview.STREAM_MAX_BLOBS)
        client.feed_blob(bytes([4]) * (64 * 64))
        client.feed_blob(bytes([5]) * (64 * 64))
        self.assertEqual(len(client.blobs), 1)               # bounded: the newest frame only
        pixels, depth = source.next_frame(timeout=0.5)       # the frame start() already had
        self.assertEqual(depth, 8)
        self.assertEqual(int(pixels[0, 0]), 3 * liveview.STREAM_8BIT_SCALE)
        pixels, _depth = source.next_frame(timeout=0.5)      # ... then the newest of the two
        self.assertEqual(int(pixels[0, 0]), 5 * liveview.STREAM_8BIT_SCALE)
        self.assertTrue(source.stop())
        self.assertIsNone(client.max_blobs)

    def test_stream_source_counts_five_malformed_frames(self):
        client = fake_indi.FakeIndiClient(stream_props())
        setup = liveview.CameraSetup(client, DEVICE)
        setup.snapshot()
        source = liveview.StreamSource(client, DEVICE, setup, shape="roi",
                                       roi=liveview.normalize_roi({"cx": 640, "cy": 512, "size": 64},
                                                                  1280, 1024),
                                       width=1280, height=1024, exposure_s=0.1, fps=4,
                                       stop=threading.Event(), log=lambda message: None)
        source.frame_width, source.frame_height = 64, 64
        source.candidates = [(64, 64)]
        for count in range(1, 5):
            self.assertIsNone(source._decode({"data": b"\x00\x01", "format": ".stream"}))
            self.assertEqual(source.malformed, count)
        with self.assertRaises(liveview.StreamFallback) as caught:
            source._decode({"data": b"\x00\x01", "format": ".stream"})
        self.assertEqual(source.malformed, 5)
        self.assertTrue(caught.exception.view)        # a bad size is a view problem, retried later
        # a good frame resets the counter (one bad frame in a row is not a failure)
        source._decode({"data": bytes([9]) * (64 * 64), "format": ".stream"})
        self.assertEqual(source.malformed, 0)

    def test_render_frame_binned_overview_keeps_the_jpeg_and_metadata(self):
        """The 2x camera bin + 4x software bin equals today's single-exposure overview."""
        grey = gaussian_grey((48, 64), [(32.0, 24.0, 9000.0)], background=800.0, sigma=1.4)
        full = upsample2(grey)                              # 128x96 camera pixels
        binned = np.clip(np.rint(grey), 0, 65535).astype(np.uint16)   # what the camera would send
        jpeg_a, meta_a = liveview.render_frame(full, mode="overview", roi=None,
                                               stretch={"mode": "auto"},
                                               quality=liveview.DEFAULT_QUALITY)
        jpeg_b, meta_b = liveview.render_frame(binned, mode="overview", roi=None,
                                               stretch={"mode": "auto"},
                                               quality=liveview.DEFAULT_QUALITY, camera_bin=2)
        self.assertEqual(meta_a["image"], {"width": 16, "height": 12, "bin": 8})
        self.assertEqual(meta_b["image"], meta_a["image"])
        self.assertEqual(meta_b["hfr_px"], meta_a["hfr_px"])
        self.assertEqual(meta_b["peak_adu"], meta_a["peak_adu"])
        self.assertEqual(jpeg_b, jpeg_a)                    # the same display image
        self.assertFalse(meta_b["color"])
        _jpeg, meta_colour = liveview.render_frame(binned, mode="overview", roi=None,
                                                   stretch={"mode": "auto"},
                                                   quality=liveview.DEFAULT_QUALITY, camera_bin=2,
                                                   color=True)
        self.assertFalse(meta_colour["color"])              # a camera-binned overview is grey only
        self.assertNotIn("white_balance", meta_colour)


@unittest.skipUnless(HAVE_DEPS, f"needs numpy/pillow ({MISSING})")
class LiveViewStreamWorkerTests(unittest.TestCase):
    """The worker against the stream-capable fake driver: every exit path and both shapes."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def spool(self, name):
        spool = self.tmp / name
        spool.mkdir(parents=True)
        return spool

    def assert_camera_clean(self, server, *, width=256, height=192):
        """The safety invariant: stream off, binning 1x1, both frames full, settings back."""
        self.assertEqual(server.values("CCD_VIDEO_STREAM"),
                         {"STREAM_ON": "Off", "STREAM_OFF": "On"})
        self.assertEqual(server.binning(), (1, 1))
        self.assertEqual(server.values("CCD_STREAM_FRAME")["WIDTH"], str(width))
        self.assertEqual(server.values("CCD_STREAM_FRAME")["HEIGHT"], str(height))
        self.assertEqual(server.values("CCD_FRAME")["WIDTH"], str(width))
        self.assertEqual(server.values("CCD_FRAME")["HEIGHT"], str(height))
        self.assertEqual(server.values("LIMITS")["LIMITS_PREVIEW_FPS"], "10")
        self.assertEqual(server.values("STREAM_FULL_DEPTH"),
                         {"FULL_DEPTH_8BIT": "On", "FULL_DEPTH_16BIT": "Off"})
        self.assertEqual(server.values("CCD_STREAM_ENCODER"), {"RAW": "On", "MJPEG": "Off"})
        self.assertEqual(server.values("STREAMING_EXPOSURE")["STREAMING_EXPOSURE_VALUE"], "0.1")

    def _shorten_timeouts(self):
        """The 10 s live-view waits are the behaviour under test, not the duration."""
        for name, value in (("READY_TIMEOUT_S", 0.3), ("IDLE_TIMEOUT_S", 0.5)):
            old = getattr(liveview, name)
            setattr(liveview, name, value)
            self.addCleanup(setattr, liveview, name, old)

    def test_worker_streams_region_frames_and_restores_everything(self):
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0) as server:
            spool = self.spool("region")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64}, fps_max=4)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 3),
                            "the stream never produced three frames")
            meta = read_json_file(spool / "latest.json")
            self.assertEqual(meta["capture"], "stream")
            self.assertEqual(meta["depth_bits"], 8)               # R3: the default is 8-bit
            self.assertEqual(meta["mode"], "roi")
            self.assertEqual(meta["roi_mode"], "hardware")
            self.assertEqual(meta["image"], {"width": 32, "height": 32, "bin": 2})
            self.assertGreaterEqual(meta["interval_ms"], 200)      # paced at fps_max 4
            self.assertEqual(server.values("LIMITS")["LIMITS_PREVIEW_FPS"], "5")   # F4 headroom
            self.assertEqual(server.values("STREAMING_EXPOSURE")["STREAMING_EXPOSURE_VALUE"], "0.1")
            self.assertEqual(server.values("CCD_STREAM_FRAME")["WIDTH"], "64")
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)
            self.assertEqual(server.stream_starts, 1)
            self.assertEqual(server.stream_stops, 1)
            self.assertEqual(read_json_file(spool / "status.json")["capture"], "stream")

    def test_worker_streams_the_binned_overview_and_restores_binning_first(self):
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0) as server:
            spool = self.spool("overview")
            write_settings(spool, roi=None, fps_max=3)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 3),
                            "the overview stream never produced three frames")
            meta = read_json_file(spool / "latest.json")
            self.assertEqual(meta["capture"], "stream")
            self.assertEqual(meta["mode"], "overview")
            self.assertEqual(meta["roi"], None)
            self.assertEqual(meta["image"], {"width": 32, "height": 24, "bin": 8})
            self.assertEqual(server.binning(), (2, 2))             # binned while streaming
            self.assertEqual(server.values("CCD_STREAM_FRAME")["WIDTH"], "128")
            self.assertEqual(server.values("LIMITS")["LIMITS_PREVIEW_FPS"], "4")   # F4 headroom
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)
            self.assertEqual(server.values("CCD_FRAME")["WIDTH"], "256")

    def test_a_fresh_overview_start_streams_through_the_definition_burst(self):
        """The post-install check of 2026-11-18 (owner, on the Pi): 1 of 10 fresh overview
        sessions streamed, 9 fell back with "the driver has no CCD_VIDEO_STREAM/
        CCD_STREAM_FRAME/STREAMING_EXPOSURE" and their view switches stayed on exposures.
        Measured 2026-11-19: the driver sends its definitions in a burst after connect with the
        stream properties last (and defined twice), so the worker's presence read happened too
        early -- the 2026-11-18 "the driver deletes them with the binning change" premise was
        wrong.  The fake delays the stream set like the driver does (harder here than measured:
        0.3 s against ~15 ms); the worker must wait the burst out and stream."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0,
                                          definitions_delay_s=0.3) as server:
            spool = self.spool("overview-definition-burst")
            write_settings(spool, roi=None, fps_max=2)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "status.json") or {}).get("capture") == "stream",
                25.0), f"the overview fell back: {read_json_file(spool / 'status.json')}")
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 2, 25.0),
                f"the overview never streamed: {read_json_file(spool / 'latest.json')}")
            status = read_json_file(spool / "status.json")
            self.assertEqual(status["capture"], "stream")
            self.assertIsNone(status["stream_note"])
            self.assertEqual(server.binning(), (2, 2))
            self.assertEqual(server.stream_starts, 1)
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)

    def test_a_fresh_region_start_streams_through_the_definition_burst(self):
        """The same burst race in the region view (soak 2 streamed 30/30 there: the region path
        pumps more before it checks, which is luck, not a fix); a fresh region start must stream
        with the stream properties delayed."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0,
                                          definitions_delay_s=0.3) as server:
            spool = self.spool("region-definition-burst")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64}, fps_max=4)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "status.json") or {}).get("capture") == "stream",
                25.0), f"the region fell back: {read_json_file(spool / 'status.json')}")
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 1, 25.0),
                "the region stream never produced a frame")
            self.assertEqual(read_json_file(spool / "latest.json")["roi_mode"], "hardware")
            self.assertEqual(server.stream_starts, 1)
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)

    def _shorten_definitions_wait(self):
        """Definitions held back until a worker write come after any wait: do not sit it out."""
        old = liveview.DEFINITIONS_SETTLE_S
        liveview.DEFINITIONS_SETTLE_S = 0.4
        self.addCleanup(setattr, liveview, "DEFINITIONS_SETTLE_S", old)

    def test_a_stream_set_later_than_the_quiet_window_still_streams(self):
        """2026-12-25, the load race without the load: the stream set comes 1 s after the core
        set, over three quiet windows, so a start that takes "quiet" for "settled" snapshots
        without it and falls back.  Its second copy, one second later still, says STREAM_OFF."""
        for name, roi in (("region", {"cx": 128, "cy": 96, "size": 64}), ("overview", None)):
            with self.subTest(view=name), \
                    stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0,
                                                 definitions_delay_s=1.0) as server:
                spool = self.spool(f"late-set-{name}")
                write_settings(spool, roi=roi, fps_max=4)
                worker, thread = start_worker(server, spool)
                self.assertTrue(wait_for(
                    lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 5, 25.0))
                self.assertEqual(read_json_file(spool / "status.json")["capture"], "stream")
                self.assertTrue(stop_worker(worker, thread))
                self.assertEqual(worker.restore_errors, [])
                self.assert_camera_clean(server)
                self.assertEqual((server.stream_starts, server.stream_stops), (1, 1))

    def test_stream_properties_defined_after_the_snapshot_are_restored(self):
        """Later than any wait: the stream set arrives with a write the worker makes after its
        snapshot.  The session streams, and the stop still puts every property back."""
        self._shorten_definitions_wait()
        for name, roi, write in (("region", {"cx": 128, "cy": 96, "size": 64}, "CCD_FRAME"),
                                 ("overview", None, "CCD_CONTROLS")):
            with self.subTest(view=name), \
                    stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0,
                                                 stream_defs_on_write=write) as server:
                spool = self.spool(f"after-snapshot-{name}")
                write_settings(spool, roi=roi, fps_max=4)
                worker, thread = start_worker(server, spool)
                self.assertTrue(wait_for(
                    lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 1, 25.0))
                self.assertEqual(read_json_file(spool / "status.json")["capture"], "stream")
                self.assertTrue(stop_worker(worker, thread))
                self.assertEqual(worker.restore_errors, [])
                self.assert_camera_clean(server)

    def test_stop_switches_the_stream_off_whatever_the_readback_says(self):
        """2026-12-25: a definition composed before STREAM_ON and read after it left the client
        believing the stream was off, so the stop sent no STREAM_OFF and reported no error."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0,
                                          stale_stream_off_def=True) as server:
            spool = self.spool("stale-off")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64}, fps_max=4)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 1, 25.0))
            self.assertTrue(server.stream_on)
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)
            self.assertEqual(server.stream_stops, 1)

    def test_a_stream_that_stays_on_after_a_fallback_is_a_restore_error(self):
        """The fallback has already dropped the stream source when the session ends; a STREAM_OFF
        the driver never confirmed must still be tried again and reported."""
        old = liveview.STREAM_OFF_WAIT_S
        liveview.STREAM_OFF_WAIT_S = 0.3
        self.addCleanup(setattr, liveview, "STREAM_OFF_WAIT_S", old)
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0,
                                          stream_malformed=1000, ignore_stream_off=True) as server:
            spool = self.spool("off-ignored")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64}, fps_max=4)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "status.json") or {}).get("stream_note"), 25.0))
            self.assertTrue(stop_worker(worker, thread))
            self.assertTrue(any("CCD_VIDEO_STREAM" in error for error in worker.restore_errors),
                            worker.restore_errors)

    def test_a_leftover_stream_defined_late_is_switched_off_at_the_end(self):
        """A killed session left the stream on and its definition comes after the start-up check:
        this session never streams, and its exit switches the leftover stream off anyway."""
        self._shorten_definitions_wait()
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0,
                                          stream_on_at_connect=True,
                                          stream_defs_on_write="CCD_EXPOSURE") as server:
            spool = self.spool("late-leftover")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64}, fps_max=4)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(lambda: server.exposure_requests >= 1, 25.0))
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)

    def test_ten_consecutive_overview_sessions_all_stream(self):
        """The post-install check ran 10 fresh overview sessions 2 s apart: 1 streamed, 9 fell
        back (2026-11-18).  Every session must stream now that the definition burst is waited
        out -- the fakes delay the stream set in every session, not just a marked one."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0) as server:
            for cycle in range(1, 11):
                spool = self.spool(f"ten-overview-{cycle}")
                write_settings(spool, roi=None, fps_max=2)
                worker, thread = start_worker(server, spool)
                self.assertTrue(wait_for(
                    lambda: (read_json_file(spool / "status.json") or {}).get("capture") == "stream",
                    25.0), f"session {cycle} fell back: {read_json_file(spool / 'status.json')}")
                self.assertTrue(stop_worker(worker, thread))
                self.assertEqual(worker.restore_errors, [], f"session {cycle}")
                self.assert_camera_clean(server)
            self.assertEqual(server.stream_starts, 10)

    def test_worker_switches_the_overview_to_the_region_across_the_binning_window(self):
        """Soak 2: a mid-session overview -> region switch fell back every time with "the driver
        does not accept a hardware ROI" (exposure mode, software ROI), blamed on the driver
        deleting CCD_FRAME with the region's CCD_BINNING 1x1.  Measured 2026-11-19: it never
        deletes anything -- it re-sends the frame/stream def*Vectors after the binning write, and
        a re-send arriving after the worker's own CCD_FRAME write could be read back as the
        driver's values.  The switch must land on a hardware ROI with the re-sends in play."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0) as server:
            spool = self.spool("overview-to-region-window")
            write_settings(spool, roi=None, fps_max=2)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("capture") == "stream",
                25.0), "the overview never streamed")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64}, fps_max=4, generation=2)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("mode") == "roi"
                and (read_json_file(spool / "latest.json") or {}).get("capture") == "stream",
                25.0), f"the region never streamed: {read_json_file(spool / 'status.json')}")
            self.assertEqual(read_json_file(spool / "latest.json")["roi_mode"], "hardware")
            self.assertEqual(server.binning(), (1, 1))
            self.assertGreaterEqual(server.stream_starts, 2)
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)

    def test_the_region_streams_again_after_the_colour_overview(self):
        """Owner's session on the Pi, 2026-12-25: region -> colour overview (single exposures) ->
        the same region.  CCD_STREAM_FRAME still read back as the region, so its write was
        skipped, although the CCD_FRAME writes had put the driver's stream back to the full
        sensor: five frames of the wrong size and the view stayed on single exposures."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0) as server:
            spool = self.spool("region-colour-overview-region")
            roi = {"cx": 128, "cy": 96, "size": 64}
            write_settings(spool, roi=roi, color=True)
            worker, thread = start_worker(server, spool)

            def shows(mode, capture):
                meta = read_json_file(spool / "latest.json") or {}
                return (meta.get("mode"), meta.get("capture")) == (mode, capture)
            self.assertTrue(wait_for(lambda: shows("roi", "stream"), 25.0))
            write_settings(spool, roi=None, color=True, generation=2)
            self.assertTrue(wait_for(lambda: shows("overview", "exposure"), 25.0))
            write_settings(spool, roi=roi, color=True, generation=3)
            self.assertTrue(wait_for(lambda: (read_json_file(spool / "latest.json") or {}).get("mode")
                                     == "roi", 25.0))
            self.assertEqual(read_json_file(spool / "latest.json")["capture"], "stream",
                             read_json_file(spool / "status.json"))
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)

    def test_overview_to_region_switch_waits_out_the_binning_followup(self):
        """Review 2026-11-18 F3, watched on the Pi 2026-11-19: every overview -> region switch fell
        back ("driver kept CCD_FRAME {..3856x2180} instead of (1672, 834, 512, 512)").  After the
        CCD_BINNING 1x1 write the SV705C sends a late set CCD_FRAME with its *old* full frame
        0.55-0.85 s later and only then applies writes it received meanwhile; the worker's ROI
        write at +0.3 s took that late set as its echo.  The switch must stream a hardware ROI."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0,
                                          binning_followup_s=0.6) as server:
            spool = self.spool("overview-to-region-followup")
            write_settings(spool, roi=None, fps_max=2)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("capture") == "stream",
                25.0), "the overview never streamed")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64}, fps_max=4, generation=2)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("mode") == "roi", 25.0),
                "the region view never produced a frame")
            meta = read_json_file(spool / "latest.json")
            status = read_json_file(spool / "status.json")
            self.assertEqual(meta["capture"], "stream", status)
            self.assertEqual(meta["roi_mode"], "hardware", status)
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)

    def test_two_overview_cycles_stop_without_restore_errors(self):
        """Soak 2: two overview cycles ended with `restored: false` on Stop.  Measured 2026-11-19:
        the restore's CCD_BINNING 1x1 write makes the driver re-send its def*Vectors (it does not
        delete CCD_STREAM_FRAME/CCD_FRAME, as 2026-11-18 believed), and a re-send arriving after
        the frame writes passed for their echo and was read back as "vanished".  Each Stop must
        wait the re-send out and restore the camera cleanly."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0) as server:
            for cycle in (1, 2):
                spool = self.spool(f"overview-cycle-{cycle}")
                write_settings(spool, roi=None, fps_max=2)
                worker, thread = start_worker(server, spool)
                self.assertTrue(wait_for(
                    lambda: (read_json_file(spool / "latest.json") or {}).get("capture") == "stream",
                    25.0), f"cycle {cycle}: the overview never streamed")
                self.assertTrue(stop_worker(worker, thread))
                self.assertEqual(worker.restore_errors, [],
                                 f"cycle {cycle} restore: {worker.restore_errors}")
                self.assert_camera_clean(server)
            self.assertEqual(server.stream_starts, 2)

    def test_worker_streams_the_overview_at_the_unbinned_full_sensor(self):
        """The Pi's numbers (2026-11-18): 2x2 + CCD_FRAME 0,0,3856,2180 (unbinned) + the same
        CCD_STREAM_FRAME request -> the driver streams 1928x1090 (2101520 B, the binned full
        frame), not the top-left 960x544 the old binned-units request produced; the region view
        then streams too, so one overview geometry error cannot leave the session on exposures."""
        with stream_indi.StreamIndiServer(width=3856, height=2180, stream_fps=6.0) as server:
            spool = self.spool("overview-3856")
            write_settings(spool, roi=None, fps_max=3)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 2, 30.0),
                f"the overview stream never produced frames: {read_json_file(spool / 'status.json')}")
            meta = read_json_file(spool / "latest.json")
            self.assertEqual(meta["capture"], "stream")
            self.assertEqual(meta["mode"], "overview")
            self.assertEqual(meta["image"], {"width": 482, "height": 272, "bin": 8})
            self.assertEqual(server.binning(), (2, 2))
            self.assertEqual(server.values("CCD_FRAME"),       # unbinned under 2x2
                             {"X": "0", "Y": "0", "WIDTH": "3856", "HEIGHT": "2180"})
            self.assertEqual(server.values("CCD_STREAM_FRAME"),
                             {"X": "0", "Y": "0", "WIDTH": "1928", "HEIGHT": "1090"})
            self.assertEqual(server.refusals, [])
            write_settings(spool, roi={"cx": 1928, "cy": 1090, "size": 512}, fps_max=4,
                           generation=2)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("mode") == "roi"
                and (read_json_file(spool / "latest.json") or {}).get("capture") == "stream", 30.0),
                f"the region stream never started after the overview: "
                f"{read_json_file(spool / 'status.json')}")
            self.assertEqual(read_json_file(spool / "latest.json")["image"],
                             {"width": 256, "height": 256, "bin": 2})
            self.assertEqual(server.values("CCD_STREAM_FRAME"),
                             {"X": "1672", "Y": "834", "WIDTH": "512", "HEIGHT": "512"})
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server, width=3856, height=2180)

    def test_worker_streams_the_region_when_the_stream_frame_readback_lags(self):
        """Measured 2026-11-18 (E6): right after the region stream frame was written the readback
        still showed 0,0,3856,2180 while the frames were already 512x512.  The old exact-readback
        check fell the session back; the first frame's own length decides now."""
        with stream_indi.StreamIndiServer(width=3856, height=2180, stream_fps=8.0,
                                          stale_stream_frame_readback=True) as server:
            spool = self.spool("stale-readback")
            write_settings(spool, roi={"cx": 1928, "cy": 1090, "size": 512}, fps_max=4)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("capture") == "stream",
                30.0), f"the region stream never started: {read_json_file(spool / 'status.json')}")
            meta = read_json_file(spool / "latest.json")
            self.assertEqual(meta["mode"], "roi")
            self.assertEqual(meta["roi_mode"], "hardware")
            self.assertEqual(meta["image"], {"width": 256, "height": 256, "bin": 2})
            self.assertEqual(server.refusals, [])
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server, width=3856, height=2180)

    def test_worker_streams_a_512_region_after_the_region_was_applied(self):
        """The Pi failure of 2026-11-18, with the Pi's numbers: live view never streamed.

        The region had been applied to CCD_FRAME, and the driver's CCD_STREAM_FRAME range check
        then allowed X only up to 511 = CCD_FRAME WIDTH - 1, so the centred 512 px window at
        X=1672 was refused and the session fell back to single exposures.  The stream start must
        put the full frame back before the stream frame."""
        with stream_indi.StreamIndiServer(width=3856, height=2180, stream_fps=8.0) as server:
            spool = self.spool("region-512")
            write_settings(spool, roi={"cx": 1928, "cy": 1090, "size": 512}, fps_max=4)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("capture") == "stream",
                30.0), f"the region stream never started: {read_json_file(spool / 'status.json')}")
            self.assertEqual(server.values("CCD_STREAM_FRAME"),
                             {"X": "1672", "Y": "834", "WIDTH": "512", "HEIGHT": "512"})
            self.assertEqual(server.refusals, [])
            meta = read_json_file(spool / "latest.json")
            self.assertEqual(meta["mode"], "roi")
            self.assertEqual(meta["roi_mode"], "hardware")
            self.assertEqual(meta["roi"], {"x": 1672, "y": 834, "width": 512, "height": 512,
                                           "cx": 1928, "cy": 1090, "size": 512})
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server, width=3856, height=2180)

    def test_worker_streams_a_region_when_the_camera_was_left_on_the_roi(self):
        """A previous session (or Ekos) left the 512 px ROI on CCD_FRAME before the worker's
        connect: the stream must still start, with the window at the ROI and not shifted to the
        sensor's corner by the narrowed limits the driver declared at connect."""
        with stream_indi.StreamIndiServer(width=3856, height=2180, stream_fps=8.0) as server:
            server.props["CCD_FRAME"] = {"X": "1672", "Y": "834", "WIDTH": "512", "HEIGHT": "512"}
            spool = self.spool("roi-left")
            write_settings(spool, roi={"cx": 1928, "cy": 1090, "size": 512}, fps_max=4)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("capture") == "stream",
                30.0), f"the region stream never started: {read_json_file(spool / 'status.json')}")
            self.assertEqual(server.values("CCD_STREAM_FRAME"),
                             {"X": "1672", "Y": "834", "WIDTH": "512", "HEIGHT": "512"})
            self.assertEqual(read_json_file(spool / "latest.json")["roi_mode"], "hardware")
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assertEqual(server.values("CCD_VIDEO_STREAM"),
                             {"STREAM_ON": "Off", "STREAM_OFF": "On"})
            self.assertEqual(server.binning(), (1, 1))
            self.assertEqual(server.values("CCD_STREAM_FRAME"),
                             {"X": "0", "Y": "0", "WIDTH": "3856", "HEIGHT": "2180"})
            self.assertEqual(server.values("CCD_FRAME"),       # the pre-session value, restored
                             {"X": "1672", "Y": "834", "WIDTH": "512", "HEIGHT": "512"})

    def test_worker_falls_back_when_the_driver_keeps_the_narrow_stream_limit(self):
        """If the frame is still refused, the fallback stays and stream_note keeps the driver's
        message (the measured one: "Invalid range for Left (X). Valid range is from 0 to 511")."""
        with stream_indi.StreamIndiServer(width=3856, height=2180, stream_fps=8.0,
                                          stream_frame_size=(512, 512)) as server:
            spool = self.spool("still-refused")
            write_settings(spool, roi={"cx": 1928, "cy": 1090, "size": 512}, fps_max=4)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "status.json") or {}).get("capture") == "exposure"
                and (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 1, 30.0),
                "no fallback to single exposures")
            note = read_json_file(spool / "status.json")["stream_note"]
            self.assertIn("rejected CCD_STREAM_FRAME", note)
            self.assertIn("Invalid range for Left (X). Valid range is from 0 to 511. "
                          "Requested value is 1672", note)
            self.assertEqual(server.refusals, ["CCD_STREAM_FRAME range"])
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server, width=3856, height=2180)

    def test_a_view_geometry_fallback_retries_on_the_next_view_change(self):
        """Soak 2026-11-18: one overview geometry error left the session on single exposures
        through 27 view switches (the fallback was sticky).  A view-geometry fallback blocks only
        the view that failed; a later change to another view tries the stream once more, and a
        retry that streams clears the state."""
        # a driver that refuses the overview's 2x2 binning (bin_max=1): the region still streams
        with stream_indi.StreamIndiServer(width=1024, height=768, stream_fps=10.0,
                                          bin_max=1) as server:
            spool = self.spool("view-retry")
            roi = {"cx": 256, "cy": 192, "size": 256}
            write_settings(spool, roi=roi, fps_max=4)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("capture") == "stream",
                25.0), f"the region stream never started: {read_json_file(spool / 'status.json')}")
            self.assertEqual(server.stream_starts, 1)
            write_settings(spool, roi=None, fps_max=3, generation=2)      # region -> overview
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "status.json") or {}).get("capture") == "exposure",
                25.0), "the overview did not fall back")
            self.assertIn("refused CCD_BINNING 2x2", read_json_file(spool / "status.json")["stream_note"])
            exposure_seq = (read_json_file(spool / "latest.json") or {}).get("seq", 0)
            write_settings(spool, roi=roi, fps_max=4, generation=3)       # back to the region
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) > exposure_seq
                and (read_json_file(spool / "latest.json") or {}).get("mode") == "roi"
                and (read_json_file(spool / "latest.json") or {}).get("capture") == "stream", 25.0),
                f"the region stream never came back: {read_json_file(spool / 'status.json')}")
            # the overview attempt failed before STREAM_ON: the region, then the region retry
            self.assertEqual(server.stream_starts, 2)
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server, width=1024, height=768)

    def test_worker_starts_when_the_previous_session_left_the_camera_busy(self):
        """Soak 2026-11-18 06:58 UTC: the worker exited 1 with "timed out after 10 s waiting for
        the camera to be idle" right after a start/stop block -- the previous session had left an
        exposure Busy, the single abort read Idle and the SV705C relapsed to Busy ~2 s later, for
        good (measured 2026-11-08).  clear_stuck_exposure now re-aborts like settle, so the
        camera is quiet before the first exposure; single exposures here (stream off) put the
        idle wait on the path."""
        with stream_indi.StreamIndiServer(width=256, height=192, camera_stuck=True) as server:
            spool = self.spool("busy-relapse")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64})
            os.environ["ADP_LIVEVIEW_STREAM"] = "0"
            self.addCleanup(lambda: os.environ.pop("ADP_LIVEVIEW_STREAM", None))
            worker, thread = start_worker(server, spool, "--heartbeat-timeout", "0")
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 1, 30.0),
                f"the session never produced a frame: {read_json_file(spool / 'status.json')}")
            self.assertEqual(read_json_file(spool / "status.json")["state"], "streaming")
            self.assertGreaterEqual(server.aborts, 2)          # the second abort holds
            self.assertTrue(stop_worker(worker, thread))

    def test_worker_starts_when_a_previous_exposure_is_still_winding_down(self):
        """The camera is left Busy for ~12 s (an interrupted readout still finishing): the start
        waits it out, bounded, and the session runs."""
        with stream_indi.StreamIndiServer(width=256, height=192, camera_busy_for_s=12.0) as server:
            spool = self.spool("busy-winding")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64})
            os.environ["ADP_LIVEVIEW_STREAM"] = "0"
            self.addCleanup(lambda: os.environ.pop("ADP_LIVEVIEW_STREAM", None))
            worker, thread = start_worker(server, spool, "--heartbeat-timeout", "0")
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 1, 40.0),
                f"the session never produced a frame: {read_json_file(spool / 'status.json')}")
            self.assertEqual(read_json_file(spool / "status.json")["state"], "streaming")
            self.assertTrue(stop_worker(worker, thread))

    def test_worker_gives_up_clearly_when_the_camera_stays_busy(self):
        """A camera Busy for good (its aborts ignored) must end the start with a clear error and
        a non-zero exit, not mask the hang; the app's own indi_hung path is untouched."""
        with stream_indi.StreamIndiServer(width=256, height=192, camera_stuck=True,
                                          abort_refused=True) as server:
            spool = self.spool("busy-forever")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64})
            args = liveview.parse_args(["--host", "127.0.0.1", "--port", str(server.port),
                                        "--device", stream_indi.DEVICE, "--spool", str(spool),
                                        "--heartbeat-timeout", "0"])
            worker = liveview.Worker(args)
            codes = []
            thread = threading.Thread(target=lambda: codes.append(worker.run()), daemon=True)
            thread.start()
            self.assertTrue(wait_for(lambda: bool(codes), 90.0), "the worker never gave up")
            self.assertEqual(codes, [1])                       # non-zero exit -> the app alerts
            status = read_json_file(spool / "status.json")
            self.assertEqual(status["state"], "error")
            self.assertIn("still Busy after CCD_ABORT_EXPOSURE", status["error"])
            self.assertFalse(read_json_file(spool / "latest.json"))

    def test_worker_recovers_when_the_camera_stalls_mid_session(self):
        """Soak 2 (2026-11-18): mid-session in exposure mode a readout stalled, CCD_EXPOSURE
        stayed Busy, and five 10 s "waiting for the camera to be idle" timeouts ended the session
        (worker exit 1, app restarted it).  9daaa92 only hardened the session start; the idle
        timeout now aborts + settles the camera the same way and retries, so frames continue."""
        with stream_indi.StreamIndiServer(width=256, height=192, stuck_at_exposure=1) as server:
            spool = self.spool("stall-recover")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64})
            os.environ["ADP_LIVEVIEW_STREAM"] = "0"
            self.addCleanup(lambda: os.environ.pop("ADP_LIVEVIEW_STREAM", None))
            self._shorten_timeouts()
            worker, thread = start_worker(server, spool, "--heartbeat-timeout", "0")
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 2, 30.0),
                f"the session never recovered: {read_json_file(spool / 'status.json')}")
            # two published frames after the failed one: the session kept running (the status
            # still says frame_error from the stall -- the worker only rewrites it on a
            # generation change -- so the frames are the recovery signal)
            self.assertGreaterEqual(server.aborts, 1)      # the settle re-aborted the camera
            self.assertTrue(thread.is_alive(), "the session ended after the stall")
            self.assertNotEqual(read_json_file(spool / "status.json")["state"], "error")
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])

    def test_worker_gives_up_when_a_stalled_camera_never_idles(self):
        """A camera that stays Busy after a mid-session stall (its aborts ignored) must end the
        session at once with clear_stuck_exposure's own error, not five idle timeouts later."""
        with stream_indi.StreamIndiServer(width=256, height=192, stuck_at_exposure=1,
                                          abort_refused=True) as server:
            spool = self.spool("stall-fatal")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64})
            os.environ["ADP_LIVEVIEW_STREAM"] = "0"
            self.addCleanup(lambda: os.environ.pop("ADP_LIVEVIEW_STREAM", None))
            self._shorten_timeouts()
            for name, value in (("ABORT_WAIT_S", 0.2), ("IDLE_TIMEOUT_S", 0.6)):
                old = getattr(adp_indi, name)
                setattr(adp_indi, name, value)
                self.addCleanup(setattr, adp_indi, name, old)
            args = liveview.parse_args(["--host", "127.0.0.1", "--port", str(server.port),
                                        "--device", stream_indi.DEVICE, "--spool", str(spool),
                                        "--heartbeat-timeout", "0"])
            worker = liveview.Worker(args)
            codes = []
            thread = threading.Thread(target=lambda: codes.append(worker.run()), daemon=True)
            thread.start()
            self.assertTrue(wait_for(lambda: bool(codes), 30.0), "the worker never gave up")
            self.assertEqual(codes, [1])                   # non-zero exit -> the app alerts
            status = read_json_file(spool / "status.json")
            self.assertEqual(status["state"], "error")
            self.assertIn("still Busy after CCD_ABORT_EXPOSURE", status["error"])

    def test_worker_clears_a_leftover_stream_at_start(self):
        """A session killed mid-stream leaves CCD_VIDEO_STREAM On: the next start confirms
        STREAM_OFF (bounded, drained) before it writes anything else."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0,
                                          stream_on_at_connect=True) as server:
            spool = self.spool("left-over-stream")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64})
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 2, 25.0),
                f"the session never streamed: {read_json_file(spool / 'status.json')}")
            self.assertEqual(server.commands[0],
                             ("CCD_VIDEO_STREAM", {"STREAM_ON": "Off", "STREAM_OFF": "On"}))
            self.assertGreaterEqual(server.stream_stops, 1)
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)

    def test_worker_sigterm_stops_the_stream_and_restores(self):
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0) as server:
            spool = self.spool("sigterm")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64})
            proc = subprocess.Popen(
                [sys.executable, str(PI_DIR / "liveview.py"), "--host", "127.0.0.1",
                 "--port", str(server.port), "--device", stream_indi.DEVICE, "--spool", str(spool)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            try:
                self.assertTrue(wait_for(
                    lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 2, 25.0),
                    "the worker never streamed before SIGTERM")
                proc.send_signal(signal.SIGTERM)
                self.assertEqual(proc.wait(timeout=30), 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
            self.assert_camera_clean(server)
            self.assertEqual(server.stream_starts, 1)
            self.assertEqual(server.stream_stops, 1)

    def test_worker_sigterm_mid_overview_restores_binning(self):
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0) as server:
            spool = self.spool("sigterm-overview")
            write_settings(spool, roi=None)
            proc = subprocess.Popen(
                [sys.executable, str(PI_DIR / "liveview.py"), "--host", "127.0.0.1",
                 "--port", str(server.port), "--device", stream_indi.DEVICE, "--spool", str(spool)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            try:
                self.assertTrue(wait_for(
                    lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 2, 25.0),
                    "the overview worker never streamed before SIGTERM")
                proc.send_signal(signal.SIGTERM)
                self.assertEqual(proc.wait(timeout=30), 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
            self.assert_camera_clean(server)

    def test_worker_falls_back_when_the_stream_is_silent(self):
        with stream_indi.StreamIndiServer(width=256, height=192, stream_silent=True) as server:
            spool = self.spool("silent")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64})
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "status.json") or {}).get("capture") == "exposure"
                and (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 1, 25.0),
                "no fallback to single exposures")
            note = read_json_file(spool / "status.json")["stream_note"]
            self.assertIn("no frame within", note)
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assertEqual(read_json_file(spool / "latest.json")["capture"], "exposure")
            self.assert_camera_clean(server)
            self.assertEqual(server.values("CCD_VIDEO_STREAM")["STREAM_OFF"], "On")

    def test_worker_falls_back_on_five_malformed_frames(self):
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0,
                                          stream_malformed=99) as server:
            spool = self.spool("malformed")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64})
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: "five malformed" in ((read_json_file(spool / "status.json") or {})
                                             .get("stream_note") or ""), 25.0),
                "no fallback after five malformed frames")
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)

    def test_worker_skips_a_couple_of_malformed_frames(self):
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0,
                                          stream_malformed=2) as server:
            spool = self.spool("two-bad")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64})
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 2, 25.0),
                "the stream did not recover from two bad frames")
            self.assertEqual(read_json_file(spool / "latest.json")["capture"], "stream")
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)

    def test_worker_without_stream_properties_uses_exposures(self):
        """A driver that genuinely lacks the stream properties: the start waits its bounded 3 s for
        them and the worker falls back with the same note, not a different message."""
        with stream_indi.StreamIndiServer(width=256, height=192, with_stream=False) as server:
            spool = self.spool("no-props")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64})
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 1, 20.0))
            status = read_json_file(spool / "status.json")
            self.assertEqual(status["capture"], "exposure")
            self.assertEqual(status["stream_note"], "the driver has no CCD_VIDEO_STREAM/"
                                                    "CCD_STREAM_FRAME/STREAMING_EXPOSURE")
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assertEqual(server.stream_starts, 0)

    def test_worker_stream_disabled_by_env(self):
        with stream_indi.StreamIndiServer(width=256, height=192) as server:
            spool = self.spool("env-off")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64})
            os.environ["ADP_LIVEVIEW_STREAM"] = "0"
            self.addCleanup(lambda: os.environ.pop("ADP_LIVEVIEW_STREAM", None))
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 1, 20.0))
            status = read_json_file(spool / "status.json")
            self.assertEqual(status["capture"], "exposure")
            self.assertIn("ADP_LIVEVIEW_STREAM=0", status["stream_note"])
            self.assertEqual(read_json_file(spool / "latest.json")["capture"], "exposure")
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assertEqual(server.stream_starts, 0)          # never switched on
            self.assertEqual(server.values("LIMITS")["LIMITS_PREVIEW_FPS"], "10")

    def test_worker_long_exposure_uses_exposures(self):
        with stream_indi.StreamIndiServer(width=256, height=192) as server:
            spool = self.spool("long")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64}, exposure_s=5.0)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: "above the 2 s stream limit" in ((read_json_file(spool / "status.json") or {})
                                                         .get("stream_note") or ""), 20.0))
            self.assertEqual(read_json_file(spool / "status.json")["capture"], "exposure")
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assertEqual(server.stream_starts, 0)

    def test_worker_settings_change_switches_the_stream_and_the_view(self):
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0) as server:
            spool = self.spool("settings")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64})
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 2,
                                     20.0))
            write_settings(spool, roi=None, fps_max=3, generation=2)   # region -> overview
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("mode") == "overview"
                and (read_json_file(spool / "latest.json") or {}).get("capture") == "stream", 25.0),
                "the settings change did not switch to the overview stream")
            self.assertGreaterEqual(server.stream_stops, 1)
            self.assertGreaterEqual(server.stream_starts, 2)
            self.assertEqual(server.binning(), (2, 2))
            write_settings(spool, roi=None, fps_max=3, exposure_s=5.0, generation=3)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "status.json") or {}).get("capture") == "exposure", 25.0),
                "a 5 s exposure did not stop the stream")
            self.assertEqual(server.values("CCD_VIDEO_STREAM")["STREAM_OFF"], "On")
            write_settings(spool, roi=None, fps_max=3, exposure_s=0.2, generation=4)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("capture") == "stream"
                and (read_json_file(spool / "latest.json") or {}).get("exposure_s") == 0.2, 25.0),
                "the stream did not come back for the short exposure")
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)

    def test_worker_reports_a_failed_restore(self):
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0,
                                          refuse_binning_after=1) as server:
            spool = self.spool("restore-fail")
            write_settings(spool, roi=None)                 # the overview bins: the restore fails
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 1,
                                     20.0))
            self.assertTrue(stop_worker(worker, thread))
            self.assertTrue(worker.restore_errors)
            self.assertTrue(any("CCD_BINNING" in error for error in worker.restore_errors))

    def test_worker_paces_and_drops_extra_frames(self):
        """A 200 fps driver must not turn into 200 frames a second: only the newest is taken."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=200.0) as server:
            spool = self.spool("fast")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64}, fps_max=4)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 4,
                                     20.0))
            meta = read_json_file(spool / "latest.json")
            self.assertGreaterEqual(meta["interval_ms"], 200)
            self.assertGreater(server.frames_sent, meta["seq"] * 5)     # most frames were dropped
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])

    def test_worker_sends_stream_off_before_the_restore(self):
        """STREAM_OFF must be confirmed before any snapshot property is written back."""
        # depth_16bit_default makes the depth snapshot 16-bit, so the worker writes it at start
        # and the restore must write it back only after STREAM_OFF (R6: never mid-stream).
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0,
                                          depth_16bit_default=True) as server:
            spool = self.spool("order")
            write_settings(spool, roi=None)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 1,
                                     20.0))
            self.assertTrue(stop_worker(worker, thread))
            names = [name for name, _values in server.commands]
            stream_off = names.index("CCD_VIDEO_STREAM", names.index("CCD_VIDEO_STREAM") + 1) \
                if names.count("CCD_VIDEO_STREAM") > 1 else names.index("CCD_VIDEO_STREAM")
            self.assertLess(stream_off, names.index("CCD_BINNING", stream_off))
            self.assertLess(stream_off, names.index("LIMITS", stream_off))
            self.assertLess(stream_off, names.index("STREAM_FULL_DEPTH", stream_off))

    # --- R1/R2/R6/R3: the 2026-11-15 review's stream fixes --------------------------------------
    def test_overview_exposures_after_a_fallback_are_unbinned(self):
        """R1: a silent overview stream falls back; the single-exposure overview must be 1x1.

        Binned 2x2 the driver would return a half-size frame and the overview would come out
        16x12 with tap coordinates and HFR off by 2."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_silent=True) as server:
            spool = self.spool("fallback-binning")
            write_settings(spool, roi=None)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "status.json") or {}).get("capture") == "exposure"
                and (read_json_file(spool / "latest.json") or {}).get("capture") == "exposure", 30.0),
                "the overview never fell back to single exposures")
            self.assertTrue(server.exposures, "no exposure was taken")
            self.assertEqual(server.exposures[-1]["binning"], (1, 1))       # during the exposure
            self.assertEqual((server.exposures[-1]["width"], server.exposures[-1]["height"]),
                             (256, 192))
            meta = read_json_file(spool / "latest.json")
            self.assertEqual(meta["mode"], "overview")
            self.assertEqual(meta["image"], {"width": 32, "height": 24, "bin": 8})
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)

    def test_overview_exposures_after_a_long_exposure_are_unbinned(self):
        """R1: a 5 s exposure stops the overview stream; the exposures must be 1x1."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0) as server:
            spool = self.spool("long-exposure-binning")
            write_settings(spool, roi=None)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 2,
                                     25.0), "the overview stream never produced frames")
            self.assertEqual(server.binning(), (2, 2))          # binned while streaming
            del server.exposures[:]
            write_settings(spool, roi=None, exposure_s=5.0, generation=2)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("capture") == "exposure", 40.0),
                "the 5 s exposure never arrived")
            self.assertTrue(server.exposures, "no exposure was taken")
            self.assertEqual(server.exposures[-1]["binning"], (1, 1))       # during the exposure
            self.assertEqual((server.exposures[-1]["width"], server.exposures[-1]["height"]),
                             (256, 192))
            meta = read_json_file(spool / "latest.json")
            self.assertEqual(meta["exposure_s"], 5.0)
            self.assertEqual(meta["image"], {"width": 32, "height": 24, "bin": 8})
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)

    def test_worker_stops_the_stream_before_a_view_change(self):
        """R2/decision 9: STREAM_OFF, then binning, frame, stream frame, then STREAM_ON."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0) as server:
            spool = self.spool("view-change-order")
            write_settings(spool, roi=None)                      # the overview stream: binned 2x2
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 2,
                                     25.0), "the overview stream never produced frames")
            self.assertEqual(server.binning(), (2, 2))
            mark = len(server.commands)
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64}, generation=2)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("mode") == "roi"
                and (read_json_file(spool / "latest.json") or {}).get("capture") == "stream", 25.0),
                "the view change did not switch to the region stream")
            commands = server.commands[mark:]
            names = [name for name, _values in commands]
            self.assertEqual(commands[0],
                             ("CCD_VIDEO_STREAM", {"STREAM_ON": "Off", "STREAM_OFF": "On"}))
            self.assertEqual(names[-1], "CCD_VIDEO_STREAM")      # STREAM_ON is the last command
            self.assertEqual(commands[-1][1], {"STREAM_ON": "On", "STREAM_OFF": "Off"})
            binning, frame = names.index("CCD_BINNING"), names.index("CCD_FRAME")
            stream_frame, on = names.index("CCD_STREAM_FRAME"), len(names) - 1
            self.assertLess(0, binning)
            self.assertLess(binning, frame)
            self.assertLess(frame, stream_frame)
            self.assertLess(stream_frame, on)
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)

    def test_worker_switches_the_region_stream_to_the_overview_stream(self):
        """Region -> overview (the other direction): STREAM_OFF, 2x2, the binned full frame, the
        stream frame, then STREAM_ON."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0) as server:
            spool = self.spool("region-to-overview")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64}, fps_max=4)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("capture") == "stream",
                25.0), "the region stream never produced frames")
            mark = len(server.commands)
            write_settings(spool, roi=None, fps_max=3, generation=2)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("mode") == "overview"
                and (read_json_file(spool / "latest.json") or {}).get("capture") == "stream", 25.0),
                "the view change did not switch to the overview stream")
            commands = server.commands[mark:]
            names = [name for name, _values in commands]
            self.assertEqual(commands[0],
                             ("CCD_VIDEO_STREAM", {"STREAM_ON": "Off", "STREAM_OFF": "On"}))
            self.assertEqual(names[-1], "CCD_VIDEO_STREAM")      # STREAM_ON is the last command
            self.assertLess(names.index("CCD_BINNING"), names.index("CCD_STREAM_FRAME"))
            self.assertEqual(server.binning(), (2, 2))
            self.assertEqual(server.values("CCD_FRAME"),        # unbinned: the full sensor, not /2
                             {"X": "0", "Y": "0", "WIDTH": "256", "HEIGHT": "192"})
            self.assertEqual(server.values("CCD_STREAM_FRAME")["WIDTH"], "128")   # the driver's
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)

    def test_worker_switches_a_colour_overview_to_the_region_stream(self):
        """Decision 2: the colour overview uses single exposures; switching to a region stream
        must put the full frame back first (X = 272 > 255 = the region width - 1 here, the same
        relation as the Pi's 1672 > 511 on 2026-11-18)."""
        with stream_indi.StreamIndiServer(width=800, height=600, stream_fps=8.0) as server:
            spool = self.spool("colour-to-region")
            write_settings(spool, roi=None, fps_max=3, color=True)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("capture") == "exposure",
                25.0), "the colour overview never used single exposures")
            self.assertIn("colour overview", read_json_file(spool / "status.json")["stream_note"])
            write_settings(spool, roi={"cx": 400, "cy": 300, "size": 256}, fps_max=4,
                           color=False, generation=2)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("capture") == "stream",
                30.0), f"the region stream never started: {read_json_file(spool / 'status.json')}")
            self.assertEqual(server.values("CCD_STREAM_FRAME"),
                             {"X": "272", "Y": "172", "WIDTH": "256", "HEIGHT": "256"})
            self.assertEqual(server.refusals, [])
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server, width=800, height=600)

    # --- N1/N2: the 2026-11-16 review's fixes ------------------------------------------------
    def test_render_only_changes_never_touch_the_camera(self):
        """N1: a stretch change and a region-view colour toggle change the render only.

        Every settings generation used to stop and restart the stream -- a USB reset and one more
        driver stream cycle per stretch tweak, and the driver wedged within 1-3 cycles on the bench
        (2026-11-15).  Neither change may send anything to the camera."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0) as server:
            spool = self.spool("render-only")
            roi = {"cx": 128, "cy": 96, "size": 64}
            write_settings(spool, roi=roi, fps_max=4)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 2,
                                     25.0), "the stream never produced frames")
            self.assertEqual(server.stream_starts, 1)
            mark = len(server.commands)
            stretched = {"mode": "manual", "black": 900, "white": 6000}
            write_settings(spool, roi=roi, fps_max=4, stretch=stretched, generation=2)
            self.assertTrue(wait_for(
                lambda: ((read_json_file(spool / "latest.json") or {}).get("stretch")
                         or {}).get("mode") == "manual", 25.0),
                "the stretch change never reached a frame")
            self.assertEqual(server.commands[mark:], [])          # nothing at all to the camera
            self.assertEqual(server.stream_starts, 1)
            mark = len(server.commands)
            write_settings(spool, roi=roi, fps_max=4, stretch=stretched, color=True, generation=3)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("color") is True, 25.0),
                "the region-view colour toggle never reached a frame")
            self.assertEqual(server.commands[mark:], [])
            self.assertEqual(server.stream_starts, 1)
            self.assertEqual(read_json_file(spool / "status.json")["capture"], "stream")
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)

    def test_a_camera_facing_change_still_restarts_the_stream_in_order(self):
        """N1/R2: an exposure change is camera-facing: STREAM_OFF, apply, STREAM_ON again."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0) as server:
            spool = self.spool("exposure-change")
            roi = {"cx": 128, "cy": 96, "size": 64}
            write_settings(spool, roi=roi, fps_max=4)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 2,
                                     25.0), "the stream never produced frames")
            mark = len(server.commands)
            write_settings(spool, roi=roi, fps_max=4, exposure_s=0.2, generation=2)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("exposure_s") == 0.2, 25.0),
                "the new exposure never reached a frame")
            commands = server.commands[mark:]
            names = [name for name, _values in commands]
            self.assertEqual(commands[0],
                             ("CCD_VIDEO_STREAM", {"STREAM_ON": "Off", "STREAM_OFF": "On"}))
            self.assertEqual(names[-1], "CCD_VIDEO_STREAM")       # STREAM_ON is the last command
            self.assertEqual(commands[-1][1], {"STREAM_ON": "On", "STREAM_OFF": "Off"})
            self.assertIn("STREAMING_EXPOSURE", names)            # the new exposure went out
            self.assertLess(names.index("STREAMING_EXPOSURE"), len(names) - 1)
            self.assertEqual(server.stream_starts, 2)
            self.assertEqual(server.values("STREAMING_EXPOSURE")["STREAMING_EXPOSURE_VALUE"], "0.2")
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)

    def test_gain_and_offset_changes_restart_the_stream_in_r2_order(self):
        """N6: a gain/offset change is camera-facing: STREAM_OFF, CCD_CONTROLS, STREAM_ON again."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0) as server:
            spool = self.spool("gain-change")
            roi = {"cx": 128, "cy": 96, "size": 64}
            write_settings(spool, roi=roi, fps_max=4)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 2,
                                     25.0), "the stream never produced frames")
            self.assertEqual(server.stream_starts, 1)
            # The worker's initial apply_gain_offset writes the session's gain/offset; the fake
            # driver starts at Offset 5, so the initial write already moves it to 0.
            self.assertEqual(server.values("CCD_CONTROLS"), {"Gain": "100", "Offset": "0"})
            mark = len(server.commands)
            write_settings(spool, roi=roi, fps_max=4, gain=200, offset=10, generation=2)
            self.assertTrue(wait_for(
                lambda: server.values("CCD_CONTROLS") == {"Gain": "200", "Offset": "10"}, 25.0),
                "the new gain/offset never reached the driver")
            # the stream restart follows the controls write; read the commands once it happened
            # (reading them the moment the controls landed raced the STREAM_ON, 2026-11-19)
            self.assertTrue(wait_for(lambda: server.stream_starts >= 2, 25.0),
                            "the stream never restarted after the gain/offset change")
            commands = server.commands[mark:]
            names = [name for name, _values in commands]
            self.assertEqual(commands[0],
                             ("CCD_VIDEO_STREAM", {"STREAM_ON": "Off", "STREAM_OFF": "On"}))
            self.assertIn("CCD_CONTROLS", names)
            self.assertEqual(names[-1], "CCD_VIDEO_STREAM")       # STREAM_ON is the last command
            self.assertEqual(commands[-1][1], {"STREAM_ON": "On", "STREAM_OFF": "Off"})
            self.assertEqual(server.stream_starts, 2)
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)

    def test_fps_max_restarts_the_stream_only_when_the_driver_value_changes(self):
        """N1: fps_max paces the loop anyway; the stream restarts only for LIMITS_PREVIEW_FPS."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0) as server:
            spool = self.spool("fps-change")
            roi = {"cx": 128, "cy": 96, "size": 64}
            write_settings(spool, roi=roi, fps_max=4)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 2,
                                     25.0), "the stream never produced frames")
            self.assertEqual(server.values("LIMITS")["LIMITS_PREVIEW_FPS"], "5")   # 4 + F4 headroom
            frames = (read_json_file(spool / "latest.json") or {}).get("seq", 0)
            mark = len(server.commands)
            write_settings(spool, roi=roi, fps_max=4.2, generation=2)   # the driver still gets 5
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) > frames, 25.0),
                "no frame after the fps change")
            self.assertEqual(server.commands[mark:], [])
            self.assertEqual(server.stream_starts, 1)
            mark = len(server.commands)
            write_settings(spool, roi=roi, fps_max=3, generation=3)     # 4 -> 3: driver change
            self.assertTrue(wait_for(
                lambda: server.values("LIMITS")["LIMITS_PREVIEW_FPS"] == "4", 25.0),
                "LIMITS_PREVIEW_FPS was never set to 4 (3 + F4 headroom)")
            self.assertEqual(server.commands[mark],
                             ("CCD_VIDEO_STREAM", {"STREAM_ON": "Off", "STREAM_OFF": "On"}))
            self.assertEqual(server.stream_starts, 2)
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)

    def test_an_overview_colour_toggle_follows_the_capture_path(self):
        """N1: colour in the overview flips between the grey stream and single exposures."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0) as server:
            spool = self.spool("overview-colour")
            write_settings(spool, roi=None, fps_max=3)
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("capture") == "stream", 25.0),
                "the grey overview never streamed")
            self.assertEqual(server.binning(), (2, 2))
            write_settings(spool, roi=None, fps_max=3, color=True, generation=2)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("capture") == "exposure"
                and (read_json_file(spool / "latest.json") or {}).get("color") is True, 30.0),
                "the colour overview never fell back to single exposures")
            self.assertEqual(server.values("CCD_VIDEO_STREAM")["STREAM_OFF"], "On")
            self.assertGreaterEqual(server.stream_stops, 1)
            self.assertEqual(server.binning(), (1, 1))            # the exposure overview is 1x1
            write_settings(spool, roi=None, fps_max=3, color=False, generation=3)
            self.assertTrue(wait_for(
                lambda: (read_json_file(spool / "latest.json") or {}).get("capture") == "stream", 30.0),
                "the grey overview stream never came back")
            self.assertEqual(server.stream_starts, 2)
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assert_camera_clean(server)

    def test_the_saturation_ceiling_follows_the_frame_depth(self):
        """N2: 8-bit frames saturate at 255 x 64 (their clip point), 16-bit at the sensor's 65 520."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0,
                                          stream_16bit=False) as server:
            spool = self.spool("depth-sat-8")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64})
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 2,
                                     25.0), "the 8-bit stream never produced frames")
            meta = read_json_file(spool / "latest.json")
            self.assertEqual(meta["depth_bits"], 8)
            self.assertEqual(meta["sat_threshold_adu"], liveview.STREAM_8BIT_CEILING_ADU)
            self.assertFalse(meta["saturated"])              # the fake pattern is well below the clip
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
        os.environ["ADP_LIVEVIEW_STREAM_16BIT"] = "1"
        self.addCleanup(lambda: os.environ.pop("ADP_LIVEVIEW_STREAM_16BIT", None))
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0) as server:
            spool = self.spool("depth-sat-16")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64})
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 2,
                                     25.0), "the 16-bit stream never produced frames")
            meta = read_json_file(spool / "latest.json")
            self.assertEqual(meta["depth_bits"], 16)
            self.assertEqual(meta["sat_threshold_adu"], liveview.SATURATION_ADU)
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])

    def test_the_depth_is_never_written_while_the_stream_runs(self):
        """R6: the 16-bit request is made before STREAM_ON; a 1 B/px frame changes nothing."""
        os.environ["ADP_LIVEVIEW_STREAM_16BIT"] = "1"            # ask for 16-bit ...
        self.addCleanup(lambda: os.environ.pop("ADP_LIVEVIEW_STREAM_16BIT", None))
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0,
                                          stream_16bit=False) as server:    # ... get 8-bit frames
            spool = self.spool("depth-order")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64})
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 3,
                                     25.0), "the stream never produced frames")
            self.assertEqual(read_json_file(spool / "latest.json")["depth_bits"], 8)
            names = [name for name, _values in server.commands]
            self.assertEqual(names.count("CCD_VIDEO_STREAM"), 1)          # still streaming
            on = names.index("CCD_VIDEO_STREAM")
            depth = names.index("STREAM_FULL_DEPTH")
            self.assertLess(depth, on)                          # asked before STREAM_ON
            self.assertEqual(server.commands[depth][1],
                             {"FULL_DEPTH_8BIT": "Off", "FULL_DEPTH_16BIT": "On"})
            self.assertTrue(all(name != "STREAM_FULL_DEPTH" for name in names[on:]),
                            names[on:])                          # nothing mid-stream
            self.assertTrue(stop_worker(worker, thread))
            names = [name for name, _values in server.commands]
            off = names.index("CCD_VIDEO_STREAM", on + 1)
            self.assertLess(off, names.index("STREAM_FULL_DEPTH", off))   # restored with it off
            self.assertEqual(server.values("STREAM_FULL_DEPTH"),
                             {"FULL_DEPTH_8BIT": "On", "FULL_DEPTH_16BIT": "Off"})

    def test_the_stream_asks_for_16_bit_with_the_env_override(self):
        """R3: the override brings 16-bit back (bench B26 step 5); it is delivered from frame 1."""
        os.environ["ADP_LIVEVIEW_STREAM_16BIT"] = "1"
        self.addCleanup(lambda: os.environ.pop("ADP_LIVEVIEW_STREAM_16BIT", None))
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0,
                                          depth_16bit_default=False) as server:
            spool = self.spool("depth-16")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64})
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 2,
                                     25.0), "the stream never produced frames")
            self.assertEqual(read_json_file(spool / "latest.json")["depth_bits"], 16)
            self.assertEqual(server.values("STREAM_FULL_DEPTH"),
                             {"FULL_DEPTH_8BIT": "Off", "FULL_DEPTH_16BIT": "On"})
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assertEqual(server.values("STREAM_FULL_DEPTH"),
                             {"FULL_DEPTH_8BIT": "On", "FULL_DEPTH_16BIT": "Off"})   # the snapshot

    def test_the_stream_asks_for_8_bit_depth_by_default(self):
        """R3: the default is 8-bit even when the driver's saved config carries 16-bit."""
        with stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0,
                                          depth_16bit_default=True) as server:
            spool = self.spool("depth-8")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64})
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 2,
                                     25.0), "the stream never produced frames")
            self.assertEqual(read_json_file(spool / "latest.json")["depth_bits"], 8)
            self.assertEqual(server.values("STREAM_FULL_DEPTH"),
                             {"FULL_DEPTH_8BIT": "On", "FULL_DEPTH_16BIT": "Off"})
            self.assertTrue(stop_worker(worker, thread))
            self.assertEqual(worker.restore_errors, [])
            self.assertEqual(server.values("STREAM_FULL_DEPTH"),
                             {"FULL_DEPTH_8BIT": "Off", "FULL_DEPTH_16BIT": "On"})   # the snapshot

    def test_worker_ends_cleanly_when_the_indi_server_disappears_mid_stream(self):
        """R3: the server vanishing mid-stream must end the session, not hang it."""
        server = stream_indi.StreamIndiServer(width=256, height=192, stream_fps=20.0).start()
        try:
            spool = self.spool("server-gone")
            write_settings(spool, roi={"cx": 128, "cy": 96, "size": 64})
            worker, thread = start_worker(server, spool)
            self.assertTrue(wait_for(lambda: (read_json_file(spool / "latest.json") or {}).get("seq", 0) >= 2,
                                     25.0), "the stream never produced frames")
            server.stop()                                        # the server and its drivers are gone
            self.assertTrue(wait_for(lambda: not thread.is_alive(), 40.0),
                            "the worker did not end after the INDI server disappeared")
            self.assertEqual(read_json_file(spool / "status.json")["state"], "error")
            self.assertIsNone(worker.stream)
            self.assertTrue(worker.restore_errors)      # non-zero exit -> the app raises the advice
        finally:
            server.stop()

    def test_indi_client_bounds_the_blob_list(self):
        with stream_indi.StreamIndiServer(width=64, height=64, stream_fps=50.0) as server:
            client = adp_indi.IndiClient("127.0.0.1", server.port, timeout=5.0, max_blobs=1)
            try:
                client.send(f"<getProperties version='1.7' device='{stream_indi.DEVICE}'/>")
                client.wait_until(lambda: client.prop(stream_indi.DEVICE, "CCD_STREAM_FRAME") is not None,
                                  5.0, "the camera properties")
                client.enable_blob(stream_indi.DEVICE, "Also")
                client.set_and_confirm(stream_indi.DEVICE, "CCD_VIDEO_STREAM", "Switch",
                                       {"STREAM_ON": "On", "STREAM_OFF": "Off"})
                self.assertTrue(wait_for(lambda: server.frames_sent >= 4, 10.0))
                for _ in range(10):                       # the client must pump to see them
                    client.pump(0.2)
                    if client.blobs:
                        break
                self.assertEqual(len(client.blobs), 1)    # bounded, newest only
                client.set_and_confirm(stream_indi.DEVICE, "CCD_VIDEO_STREAM", "Switch",
                                       {"STREAM_ON": "Off", "STREAM_OFF": "On"})
            finally:
                client.close()

    def test_indi_client_max_blobs_defaults_to_unbounded(self):
        self.assertIsNone(inspect.signature(adp_indi.IndiClient.__init__).parameters["max_blobs"].default)

    def test_indi_client_records_the_last_definition_time(self):
        """The live view's settle wait reads this (measured 2026-11-19): every def*Vector updates
        the device's timestamp, so a client can tell a settled driver from one still defining."""
        with stream_indi.StreamIndiServer(width=64, height=64) as server:
            client = adp_indi.IndiClient("127.0.0.1", server.port, timeout=5.0)
            try:
                self.assertEqual(client.last_definition_at, {})
                client.send(f"<getProperties version='1.7' device='{stream_indi.DEVICE}'/>")
                client.wait_until(lambda: client.prop(stream_indi.DEVICE, "CCD_FRAME") is not None,
                                  5.0, "the camera properties")
                first = client.last_definition_at[stream_indi.DEVICE]
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline \
                        and client.last_definition_at[stream_indi.DEVICE] == first:
                    client.pump(0.2)          # the stream groups arrive after the core set
                self.assertGreater(client.last_definition_at[stream_indi.DEVICE], first)
            finally:
                client.close()

    def test_fake_driver_converts_the_stream_frame_to_binned_units(self):
        """Measured 2026-11-18: the request is unbinned; the property reads back (and the driver
        streams) the binned, rounded size -- 3856x2180 under 2x2 -> 1928x1090 -- and the old
        binned-units 1928x1090 request becomes 964x545 -> 960x544 with the driver's own
        "Reducing" messages."""
        with stream_indi.StreamIndiServer(width=3856, height=2180) as server:
            client = adp_indi.IndiClient("127.0.0.1", server.port, timeout=5.0)
            try:
                client.send(f"<getProperties version='1.7' device='{stream_indi.DEVICE}'/>")
                client.wait_until(lambda: client.prop(stream_indi.DEVICE, "CCD_STREAM_FRAME") is not None,
                                  5.0, "the camera properties")
                client.enable_blob(stream_indi.DEVICE, "Also")
                client.set_and_confirm(stream_indi.DEVICE, "CCD_BINNING", "Number",
                                       {"HOR_BIN": 2, "VER_BIN": 2})
                client.set_and_confirm(stream_indi.DEVICE, "CCD_FRAME", "Number",
                                       {"X": 0, "Y": 0, "WIDTH": 3856, "HEIGHT": 2180})
                client.set_and_confirm(stream_indi.DEVICE, "CCD_STREAM_FRAME", "Number",
                                       {"X": 0, "Y": 0, "WIDTH": 3856, "HEIGHT": 2180})
                self.assertEqual(server.values("CCD_STREAM_FRAME"),
                                 {"X": "0", "Y": "0", "WIDTH": "1928", "HEIGHT": "1090"})
                client.set_and_confirm(stream_indi.DEVICE, "CCD_VIDEO_STREAM", "Switch",
                                       {"STREAM_ON": "On", "STREAM_OFF": "Off"})
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and not client.blobs:
                    client.pump(0.2)
                self.assertTrue(client.blobs, "the stream sent no frame")
                self.assertEqual(len(client.blobs[-1]["data"]), 1928 * 1090)   # the binned frame
                client.set_and_confirm(stream_indi.DEVICE, "CCD_VIDEO_STREAM", "Switch",
                                       {"STREAM_ON": "Off", "STREAM_OFF": "On"})
                client.set_and_confirm(stream_indi.DEVICE, "CCD_STREAM_FRAME", "Number",
                                       {"X": 0, "Y": 0, "WIDTH": 1928, "HEIGHT": 1090})
                self.assertEqual(server.values("CCD_STREAM_FRAME"),
                                 {"X": "0", "Y": "0", "WIDTH": "960", "HEIGHT": "544"})
                messages = " ".join(text for _device, text in client.messages)
                self.assertIn("Incompatible frame width 964px. Reducing by 4px.", messages)
                self.assertIn("Incompatible frame height 545px. Reducing by 1px.", messages)
            finally:
                client.close()

    def test_fake_driver_refuses_a_stream_frame_beyond_the_binned_limits(self):
        """The unbinned request is converted first: the full-sensor request under 2x2 is the
        binned full frame (accepted, values converted), while one that converts past the limits is
        refused with the driver's message and the values stay put."""
        with stream_indi.StreamIndiServer(width=256, height=192) as server:
            client = adp_indi.IndiClient("127.0.0.1", server.port, timeout=5.0)
            try:
                client.send(f"<getProperties version='1.7' device='{stream_indi.DEVICE}'/>")
                client.wait_until(lambda: client.prop(stream_indi.DEVICE, "CCD_STREAM_FRAME") is not None,
                                  5.0, "the camera properties")
                client.set_and_confirm(stream_indi.DEVICE, "CCD_BINNING", "Number",
                                       {"HOR_BIN": 2, "VER_BIN": 2})
                client.set_and_confirm(stream_indi.DEVICE, "CCD_FRAME", "Number",
                                       {"X": 0, "Y": 0, "WIDTH": 256, "HEIGHT": 192})
                client.set_and_confirm(stream_indi.DEVICE, "CCD_STREAM_FRAME", "Number",
                                       {"X": 0, "Y": 0, "WIDTH": 256, "HEIGHT": 192})
                self.assertEqual(server.values("CCD_STREAM_FRAME"),
                                 {"X": "0", "Y": "0", "WIDTH": "128", "HEIGHT": "96"})
                with self.assertRaises(adp_indi.IndiError):
                    client.set_and_confirm(stream_indi.DEVICE, "CCD_STREAM_FRAME", "Number",
                                           {"X": 0, "Y": 0, "WIDTH": 512, "HEIGHT": 384})
                self.assertEqual(server.refusals, ["CCD_STREAM_FRAME range"])
                self.assertEqual(server.values("CCD_STREAM_FRAME"),
                                 {"X": "0", "Y": "0", "WIDTH": "128", "HEIGHT": "96"})
            finally:
                client.close()

    def test_fake_driver_stream_frame_limits_follow_the_current_ccd_frame(self):
        """The measured Pi failure of 2026-11-18, in the fake: with the 512 px region as
        CCD_FRAME, X was valid only up to 511 = CCD_FRAME WIDTH - 1; the refusal names the
        element, the valid range and the requested value, and the values stay put."""
        with stream_indi.StreamIndiServer(width=3856, height=2180) as server:
            client = adp_indi.IndiClient("127.0.0.1", server.port, timeout=5.0)
            try:
                client.send(f"<getProperties version='1.7' device='{stream_indi.DEVICE}'/>")
                client.wait_until(lambda: client.prop(stream_indi.DEVICE, "CCD_STREAM_FRAME") is not None,
                                  5.0, "the camera properties")
                self.assertEqual(client.prop(stream_indi.DEVICE, "CCD_STREAM_FRAME")["limits"]["X"],
                                 {"min": "0", "max": "3855", "step": "0"})
                client.set_and_confirm(stream_indi.DEVICE, "CCD_FRAME", "Number",
                                       {"X": 1672, "Y": 834, "WIDTH": 512, "HEIGHT": 512})
                client.send(f"<getProperties version='1.7' device='{stream_indi.DEVICE}' "
                            "name='CCD_STREAM_FRAME'/>")
                client.wait_until(
                    lambda: (client.prop(stream_indi.DEVICE, "CCD_STREAM_FRAME")["limits"]["X"]
                             ["max"]) == "511", 5.0, "the narrowed stream frame limits")
                with self.assertRaises(adp_indi.IndiError) as caught:
                    client.set_and_confirm(stream_indi.DEVICE, "CCD_STREAM_FRAME", "Number",
                                           {"X": 1672, "Y": 834, "WIDTH": 512, "HEIGHT": 512})
                self.assertEqual(str(caught.exception),
                                 f"{stream_indi.DEVICE} rejected CCD_STREAM_FRAME: Error: Invalid "
                                 "range for Left (X). Valid range is from 0 to 511. Requested "
                                 "value is 1672")
                self.assertEqual(server.values("CCD_STREAM_FRAME"),
                                 {"X": "0", "Y": "0", "WIDTH": "3856", "HEIGHT": "2180"})
                client.set_and_confirm(stream_indi.DEVICE, "CCD_FRAME", "Number",
                                       {"X": 0, "Y": 0, "WIDTH": 3856, "HEIGHT": 2180})
                client.set_and_confirm(stream_indi.DEVICE, "CCD_STREAM_FRAME", "Number",
                                       {"X": 1672, "Y": 834, "WIDTH": 512, "HEIGHT": 512})
                self.assertEqual(server.values("CCD_STREAM_FRAME"),
                                 {"X": "1672", "Y": "834", "WIDTH": "512", "HEIGHT": "512"})
            finally:
                client.close()


if __name__ == "__main__":
    unittest.main()
