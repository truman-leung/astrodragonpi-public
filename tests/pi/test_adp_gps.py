"""adp_gps: the gpsd client, status.gps/status.site, /api/gps and /api/site, and job site params.

The gpsd server is faked (``tests/pi/fakes/gpsd_fake.py``); the alignment jobs run the fake
``dragon-*`` tools, so nothing touches hardware, INDI or a real GPS.
"""
from __future__ import annotations

import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.pi import support
from tests.pi.fakes import align_tools, fake_indi, gpsd_fake

PI_DIR = support.PI_DIR
if str(PI_DIR) not in sys.path:
    sys.path.insert(0, str(PI_DIR))

import adp_gps  # noqa: E402


def closed_port() -> int:
    """A port nothing listens on (bind then close), for the "no gpsd" case."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class GpsReadingTests(unittest.TestCase):
    """The pure state/detail mapping (adp_gps.reading)."""

    def test_3d_fix_from_altmsl(self):
        out = adp_gps.reading({"class": "TPV", "mode": 3, "lat": 46.123456, "lon": -74.901234,
                               "altMSL": 250.0},
                              {"class": "SKY", "uSat": 7, "nSat": 12},
                              None, host="127.0.0.1", port=2947)
        self.assertEqual(out["state"], "3d")
        self.assertEqual((out["lat"], out["lon"], out["height_m"]), (46.123456, -74.901234, 250.0))
        self.assertEqual((out["satellites_used"], out["satellites_seen"]), (7, 12))
        self.assertEqual(out["detail"], "GPS 3D fix (7 satellites used)")

    def test_3d_fix_falls_back_to_alt(self):
        out = adp_gps.reading({"class": "TPV", "mode": 3, "lat": 44.0, "lon": -78.0, "alt": 123.0},
                              None, None, host="h", port=1)
        self.assertEqual((out["state"], out["height_m"]), ("3d", 123.0))
        self.assertEqual(out["detail"], "GPS 3D fix")

    def test_3d_fix_without_altitude_has_no_height(self):
        out = adp_gps.reading({"class": "TPV", "mode": 3, "lat": 44.0, "lon": -78.0},
                              {"class": "SKY", "satellites": [{"used": True}, {"used": False}]},
                              None, host="h", port=1)
        self.assertEqual(out["state"], "3d")
        self.assertIsNone(out["height_m"])
        self.assertEqual((out["satellites_used"], out["satellites_seen"]), (1, 2))

    def test_2d_fix_has_no_height_and_says_so(self):
        out = adp_gps.reading({"class": "TPV", "mode": 2, "lat": 44.0, "lon": -78.0},
                              {"class": "SKY", "uSat": 5, "nSat": 9}, None, host="h", port=1)
        self.assertEqual((out["state"], out["lat"], out["lon"], out["height_m"]),
                         ("2d", 44.0, -78.0, None))
        self.assertEqual(out["detail"],
                         "GPS 2D fix (5 satellites used): needs open sky for a 3D fix")

    def test_no_fix_reports_the_satellites(self):
        out = adp_gps.reading({"class": "TPV", "mode": 1}, {"class": "SKY", "uSat": 0, "nSat": 3},
                              None, host="h", port=1)
        self.assertEqual(out["state"], "no_fix")
        self.assertIsNone(out["lat"])
        self.assertEqual(out["detail"], "No GPS fix yet (0 satellites used): needs open sky")

    def test_sky_only_is_no_fix_with_seen_satellites(self):
        out = adp_gps.reading(None, {"class": "SKY", "nSat": 4}, None, host="h", port=1)
        self.assertEqual(out["state"], "no_fix")
        self.assertEqual(out["detail"], "No GPS fix yet (4 satellites seen): needs open sky")

    def test_absent_when_gpsd_did_not_answer(self):
        out = adp_gps.reading(None, None, "not answering", host="127.0.0.1", port=2947)
        self.assertEqual(out["state"], "absent")
        self.assertEqual(out["detail"], "gpsd is not answering on 127.0.0.1:2947")
        self.assertIsNone(out["lat"])

    def test_absent_when_gpsd_was_silent(self):
        out = adp_gps.reading(None, None, "not sending data", host="10.0.0.1", port=2947)
        self.assertEqual(out["state"], "absent")
        self.assertEqual(out["detail"], "gpsd is not sending data on 10.0.0.1:2947")


class GpsTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        support.clock_marker(self.tmp / "field")
        self._env = {}
        self._server = None
        self.addCleanup(self._cleanup)

    def set_env(self, key, value):
        if key not in self._env:
            self._env[key] = os.environ.get(key)
        os.environ[key] = value

    def _cleanup(self):
        try:
            if self._server is not None:
                self._server.__exit__(None, None, None)
        finally:
            for key, old in self._env.items():
                if old is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old
            self._tmp.cleanup()

    def server(self, features=("adp_gps",), **overrides):
        if self._server is None:
            self._server = support.Server(self.tmp, feature_modules=features, **overrides)
            self._server.__enter__()
        return self._server

    @property
    def app(self):
        return self.server().app

    def start_gpsd(self, **kwargs) -> gpsd_fake.FakeGpsd:
        fake = gpsd_fake.FakeGpsd(**kwargs).start()
        self.addCleanup(fake.stop)
        self.set_env("ADP_GPSD_PORT", str(fake.port))
        return fake

    def no_gpsd(self):
        self.set_env("ADP_GPSD_PORT", str(closed_port()))

    def get_gps(self) -> dict:
        status, body = self.server().get_json("/api/gps")
        self.assertEqual(status, 200, body)
        return body

    def get_status_gps(self) -> dict:
        status, body = self.server().get_json("/api/status")
        self.assertEqual(status, 200, body)
        return body["gps"]

    def get_site(self) -> dict:
        status, body = self.server().get_json("/api/status")
        self.assertEqual(status, 200, body)
        return body["site"]


class GpsApiTests(GpsTestBase):
    def test_api_gps_reports_a_3d_fix(self):
        self.start_gpsd(mode=3)
        self.server()
        gps = self.get_gps()
        self.assertEqual(gps["state"], "3d")
        self.assertEqual((gps["lat"], gps["lon"], gps["height_m"]),
                         (46.123456, -74.901234, 250.0))
        self.assertEqual((gps["satellites_used"], gps["satellites_seen"]), (3, 5))
        self.assertEqual(gps["detail"], "GPS 3D fix (3 satellites used)")
        self.assertIsNotNone(gps["age_s"])
        self.assertLess(gps["age_s"], 2.0)
        self.assertEqual(self.get_status_gps()["state"], "3d")

    def test_api_gps_reports_2d_and_no_fix(self):
        fake = self.start_gpsd(mode=2)
        self.server()
        gps = self.get_gps()
        self.assertEqual(gps["state"], "2d")
        self.assertIsNone(gps["height_m"])
        self.assertIn("needs open sky for a 3D fix", gps["detail"])
        fake.mode = 1
        gps = self.get_gps()
        self.assertEqual(gps["state"], "no_fix")
        self.assertEqual(gps["detail"], "No GPS fix yet (3 satellites used): needs open sky")

    def test_api_gps_reports_absent_without_gpsd(self):
        self.no_gpsd()
        self.server()
        gps = self.get_gps()
        self.assertEqual(gps["state"], "absent")
        self.assertIn("gpsd is not answering", gps["detail"])
        self.assertIsNone(gps["lat"])
        self.assertEqual(self.get_status_gps()["state"], "absent")

    def test_status_never_waits_for_a_silent_gpsd(self):
        """A gpsd that accepts and sends nothing must not stall /api/status (H12 pattern)."""
        self.start_gpsd(silent=True)
        self.server()
        for _ in range(3):
            started = time.monotonic()
            status, _body = self.server().get_json("/api/status")
            self.assertEqual(status, 200)
            self.assertLess(time.monotonic() - started, 0.6, "status waited for gpsd")
        gps = self.get_gps()                       # /api/gps is the bounded fresh read
        self.assertEqual(gps["state"], "absent")
        self.assertIn("gpsd is not sending data", gps["detail"])

    def test_site_requires_a_3d_fix(self):
        fake = self.start_gpsd(mode=2)
        self.server()
        status, body = self.server().post_json("/api/site", {"source": "gps"})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "no_gps_fix")
        self.assertIn("needs open sky for a 3D fix", body["error"]["message"])
        self.assertEqual(self.get_site()["source"], "default")
        fake.mode = 3
        status, body = self.server().post_json("/api/site", {"source": "gps"})
        self.assertEqual(status, 200, body)
        site = body["site"]
        self.assertEqual(site["source"], "gps")
        self.assertEqual((site["lat"], site["lon"], site["height_m"]),
                         (46.123456, -74.901234, 250.0))
        self.assertTrue(site["set_at"])
        record = self.app.state.get("night_site")
        self.assertEqual(record["boot_id"], self.app.clock.boot_id())
        self.assertEqual(self.get_site()["source"], "gps")

    def test_site_default_clears(self):
        self.start_gpsd(mode=3)
        self.server()
        self.server().post_json("/api/site", {"source": "gps"})
        self.assertIsNotNone(self.app.state.get("night_site"))
        status, body = self.server().post_json("/api/site", {"source": "default"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["site"]["source"], "default")
        self.assertFalse(body["site"]["auto"])
        self.assertEqual(body["site"]["lat"], adp_gps.BALCONY_SITE["lat"])
        # "Use default" is an explicit choice: the record stays (it blocks auto-adoption) but it is
        # not a GPS site, so night_site() is None and the jobs keep the toolkit default.
        record = self.app.state.get("night_site")
        self.assertEqual(record["source"], "default")
        self.assertEqual(record["boot_id"], self.app.clock.boot_id())
        self.assertIsNone(adp_gps.night_site(self.app))
        self.assertEqual(self.get_site()["source"], "default")

    def test_site_rejects_an_unknown_source(self):
        self.no_gpsd()
        self.server()
        status, body = self.server().post_json("/api/site", {"source": "moon"})
        self.assertEqual(status, 400, body)
        self.assertEqual(body["error"]["code"], "bad_request")
        status, body = self.server().post_json("/api/site", {})
        self.assertEqual(status, 400, body)

    def test_site_can_be_set_before_the_clock_sync(self):
        """The Site row works before the phone sets the clock (a preference, not an operation)."""
        self.start_gpsd(mode=3)
        self.server()
        (self.tmp / "field" / "timesync").unlink()
        self.app.refresh_clock(force=True)
        status, body = self.server().post_json("/api/site", {"source": "gps"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["site"]["source"], "gps")

    def test_stored_site_from_an_earlier_boot_is_stale(self):
        self.no_gpsd()
        self.server()
        self.app.state.set("night_site", {
            "source": "gps", "lat": 45.0, "lon": -77.0, "height_m": 400.0,
            "set_at": "2026-11-01T00:00:00Z", "boot_id": "an-earlier-boot"})
        self.assertIsNone(adp_gps.night_site(self.app))
        self.assertEqual(self.get_site()["source"], "default")

    def test_default_site_is_the_balcony(self):
        self.no_gpsd()
        self.server()
        site = self.get_site()
        self.assertEqual(site, {"source": "default", "auto": False, "lat": 45.394, "lon": -75.715,
                                "height_m": 100.0, "set_at": None, "pushed_at": None,
                                "mount_match": None})


class GpsAutoAdoptTests(GpsTestBase):
    """Owner request 2026-11-17: the first good fix of the boot is adopted automatically, once."""

    def good(self, **overrides) -> dict:
        reading = {"state": "3d", "lat": 46.123456, "lon": -74.901234, "height_m": 250.0,
                   "satellites_used": 7, "satellites_seen": 12,
                   "detail": "GPS 3D fix (7 satellites used)"}
        reading.update(overrides)
        return reading

    def alerts(self) -> list[dict]:
        status, body = self.server().get_json("/api/alerts?limit=20")
        self.assertEqual(status, 200, body)
        return body["alerts"]

    def test_auto_adopts_the_first_good_fix_on_the_background_tick(self):
        """No request at all: the status tick's gpsd read adopts the fix and raises one info alert."""
        self.start_gpsd(mode=3, satellites_used=7, satellites_seen=12)
        self.server(status_interval_s=0.3)
        support.wait_until(
            lambda: (self.app.state.get("night_site") or {}).get("auto") is True, timeout=8.0,
            what="the background read to adopt the fix")
        record = self.app.state.get("night_site")
        self.assertEqual((record["lat"], record["lon"], record["height_m"]),
                         (46.123456, -74.901234, 250.0))
        self.assertEqual(record["boot_id"], self.app.clock.boot_id())
        site = self.get_site()
        self.assertEqual((site["source"], site["auto"]), ("gps", True))
        alerts = [alert for alert in self.alerts() if alert["kind"] == "site"]
        self.assertEqual(len(alerts), 1, alerts)
        self.assertEqual(alerts[0]["level"], "info")
        self.assertEqual(alerts[0]["message"], "site set from GPS: 46.12° N, 74.90° W, 250 m")

    def test_no_adoption_without_a_good_fix(self):
        self.no_gpsd()
        self.server()
        bad = [self.good(state="2d", height_m=None), self.good(satellites_used=3),
               self.good(satellites_used=None), self.good(lat=0.0, lon=0.0),
               self.good(lat=91.0), self.good(height_m=9500.0), self.good(height_m=-600.0)]
        for reading in bad:
            with self.subTest(reading=reading):
                self.assertIsNone(adp_gps.maybe_adopt(self.app, reading))
                self.assertIsNone(self.app.state.get("night_site"))
        self.assertEqual([alert for alert in self.alerts() if alert["kind"] == "site"], [])

    def test_adopts_only_once_and_later_fixes_never_move_it(self):
        self.no_gpsd()
        self.server()
        first = adp_gps.maybe_adopt(self.app, self.good())
        self.assertEqual((first["lat"], first["auto"]), (46.123456, True))
        second = adp_gps.maybe_adopt(self.app, self.good(lat=45.5, lon=-77.0, height_m=400.0,
                                                          satellites_used=11))
        self.assertIsNone(second)
        record = self.app.state.get("night_site")
        self.assertEqual((record["lat"], record["lon"]), (46.123456, -74.901234))
        self.assertEqual(len([alert for alert in self.alerts() if alert["kind"] == "site"]), 1)

    def test_use_default_blocks_auto_for_the_boot(self):
        self.no_gpsd()
        self.server()
        status, _body = self.server().post_json("/api/site", {"source": "default"})
        self.assertEqual(status, 200)
        self.assertIsNone(adp_gps.maybe_adopt(self.app, self.good()))
        record = self.app.state.get("night_site")
        self.assertEqual(record["source"], "default")
        self.assertEqual(self.get_site()["source"], "default")
        self.assertEqual([alert for alert in self.alerts() if alert["kind"] == "site"], [])

    def test_stale_site_is_ignored_and_the_new_boot_adopts(self):
        self.no_gpsd()
        self.server()
        self.app.state.set("night_site", {
            "source": "gps", "auto": False, "lat": 45.0, "lon": -77.0, "height_m": 400.0,
            "set_at": "2026-11-01T00:00:00Z", "boot_id": "an-earlier-boot"})
        self.assertEqual(self.get_site()["source"], "default")
        record = adp_gps.maybe_adopt(self.app, self.good())
        self.assertIsNotNone(record)
        self.assertEqual(record["boot_id"], self.app.clock.boot_id())
        self.assertTrue(record["auto"])

    def test_use_current_location_overwrites_an_auto_site(self):
        self.start_gpsd(mode=3, satellites_used=7, satellites_seen=12)
        self.server()
        adp_gps.maybe_adopt(self.app, self.good())
        self.assertTrue(self.get_site()["auto"])
        status, body = self.server().post_json("/api/site", {"source": "gps"})
        self.assertEqual(status, 200, body)
        self.assertFalse(body["site"]["auto"])
        self.assertFalse(self.app.state.get("night_site")["auto"])
        self.assertIsNone(adp_gps.maybe_adopt(self.app, self.good(lat=45.5, lon=-77.0)))

    def test_the_adopted_site_stays_when_the_fix_is_lost(self):
        self.no_gpsd()
        self.server()
        adp_gps.maybe_adopt(self.app, self.good())
        self.assertIsNone(adp_gps.maybe_adopt(
            self.app, self.good(state="absent", lat=None, lon=None, height_m=None)))
        site = self.get_site()
        self.assertEqual((site["source"], site["auto"]), ("gps", True))


class GpsMountPushTests(GpsTestBase):
    """Owner request 2026-11-17: the GPS site is pushed into the mount's INDI GEOGRAPHIC_COORD."""

    def mount_server(self):
        """A server whose monitor reaches the fake INDI mount (the fake serves GEOGRAPHIC_COORD)."""
        self.no_gpsd()
        self.server()
        self.fake = fake_indi.FakeIndiServer().start()
        self.addCleanup(self.fake.stop)
        self.app.config.indi_port = self.fake.port
        support.wait_until(lambda: bool(self.app.indi.mount_view()["reachable"]), timeout=8.0,
                          what="the fake mount to be reachable")

    def store_site(self, *, lat=46.123456, lon=-74.901234, height=250.0):
        self.app.state.set("night_site", {
            "source": "gps", "auto": False, "lat": lat, "lon": lon, "height_m": height,
            "set_at": "2026-11-17T02:40:12Z", "boot_id": self.app.clock.boot_id()})

    def mount_values(self):
        dev = self.app.config.mount_device
        return (self.app.indi.prop(dev, adp_gps.GEOGRAPHIC_PROP) or {}).get("values") or {}

    def test_push_writes_the_site_with_east_longitude(self):
        self.mount_server()
        self.store_site()
        result = adp_gps.push_mount_site(self.app)
        self.assertTrue(result["pushed"], result)
        self.assertTrue(result["match"], result)
        support.wait_until(lambda: adp_gps.mount_match(self.app) is True, timeout=5.0,
                          what="the mount readback")
        values = self.mount_values()
        self.assertAlmostEqual(float(values["LAT"]), 46.123456, places=3)
        # -74.901234 % 360; the write carries 6 significant digits ("285.099"), like --site-* args
        self.assertAlmostEqual(float(values["LONG"]), 285.098766, places=3)
        self.assertAlmostEqual(float(values["ELEV"]), 250.0, places=1)
        site = self.get_site()
        self.assertTrue(site["pushed_at"])
        self.assertTrue(site["mount_match"])

    def test_a_signed_mount_longitude_matches_the_same_site(self):
        # review 2026-11-18 F5: the E4 reads LONG -75.72 (signed); the site is the same place
        self.mount_server()                       # the fake reads LAT 45.4, LONG -75.7 (signed)
        self.store_site(lat=45.4, lon=-75.7)
        self.assertIs(adp_gps.mount_match(self.app), True)
        result = adp_gps.push_mount_site(self.app)
        self.assertTrue(result["match"], result)
        self.assertEqual(result["detail"], "the mount already has the site")
        self.assertFalse([c for c in self.fake.commands if c["name"] == "GEOGRAPHIC_COORD"])

    def test_mount_match_never_waits_for_the_indi_connection(self):
        """It runs inside GET /api/status: a stalled INDI send holds ``_io`` (review 2026-12-24)."""
        self.mount_server()
        self.store_site(lat=45.4, lon=-75.7)
        support.wait_until(lambda: adp_gps.mount_match(self.app) is True, timeout=5.0,
                           what="the mount readback")
        results = []
        with self.app.indi._io:
            reader = threading.Thread(target=lambda: results.append(adp_gps.mount_match(self.app)))
            reader.start()
            reader.join(2.0)
            self.assertEqual(results, [True])

    def test_push_is_confirmed_when_the_driver_echoes_a_signed_longitude(self):
        self.mount_server()
        self.fake.signed_longitude = True
        self.store_site()
        result = adp_gps.push_mount_site(self.app)
        self.assertTrue(result["pushed"], result)
        self.assertTrue(result["match"], result)
        self.assertAlmostEqual(float(self.fake.geo["LONG"]), -74.901234, places=2)

    def test_close_longitude_wraps(self):
        self.assertTrue(adp_gps._close_lon(-75.72, 284.28))
        self.assertTrue(adp_gps._close_lon(359.999, 0.001))
        self.assertFalse(adp_gps._close_lon(-75.72, 279.37))

    def test_push_is_a_noop_when_the_mount_already_has_the_site(self):
        self.mount_server()
        self.store_site()
        adp_gps.push_mount_site(self.app)
        again = adp_gps.push_mount_site(self.app)
        self.assertFalse(again["pushed"], again)
        self.assertTrue(again["match"], again)
        self.assertIn("already has", again["detail"])

    def test_no_push_without_a_usable_site(self):
        self.mount_server()
        self.assertIsNone(adp_gps.push_mount_site(self.app))       # nothing chosen
        self.store_site(lat=0.0, lon=0.0)
        self.assertIsNone(adp_gps.push_mount_site(self.app))       # never (0,0)
        self.store_site(lat=95.0)
        self.assertIsNone(adp_gps.push_mount_site(self.app))       # out of range
        self.store_site(height=9500.0)
        self.assertIsNone(adp_gps.push_mount_site(self.app))       # junk height
        self.assertIsNone(self.app.state.get("night_site_push"))

    def test_push_is_skipped_when_the_mount_is_unreachable(self):
        self.no_gpsd()
        self.server()                       # indi_port 1: nothing listens
        self.store_site()
        result = adp_gps.push_mount_site(self.app)
        self.assertFalse(result["pushed"], result)
        self.assertIn("not reachable", result["detail"])
        self.assertIsNone(self.app.state.get("night_site_push")["match"])

    def test_the_reconnect_hook_pushes_through_the_module(self):
        """adp_mount's reconnect tail calls adp_gps.push_mount_site (the app owns the site now)."""
        self.mount_server()
        self.store_site()
        seen = []
        with mock.patch.object(adp_gps, "push_mount_site", lambda app: seen.append(app)):
            import adp_mount
            adp_mount._push_night_site(self.app)
        self.assertEqual(seen, [self.app])


class GpsJobSiteTests(GpsTestBase):
    """adp_align + adp_gps: the night site reaches the alignment jobs' argv."""

    def setUp(self):
        super().setUp()
        align_tools.install(self.tmp / "bin")
        self.watch = self.tmp / "watch"
        self.watch.mkdir()
        self.raw = self.tmp / "raw" / "north-1" / "22h05m10s"
        self.raw.mkdir(parents=True)

    def store_site(self, *, lat=46.123456, lon=-74.901234, height=250.0, boot_id=None):
        self.app.state.set("night_site", {
            "source": "gps", "auto": False, "lat": lat, "lon": lon, "height_m": height,
            "set_at": "2026-11-17T02:40:12Z",
            "boot_id": boot_id if boot_id is not None else self.app.clock.boot_id()})

    def start_job(self, kind, params):
        status, body = self.server().post_json("/api/jobs", {"kind": kind, "params": params})
        self.assertEqual(status, 202, body)
        job = self.app.jobs.get(body["job_id"])
        self.assertIsNotNone(job)
        return job

    def test_job_argv_uses_the_auto_adopted_site(self):
        """Owner request 2026-11-17: a job started after the auto-adopt gets the GPS site."""
        self.no_gpsd()
        self.server(features=("adp_align", "adp_gps"))
        adp_gps.maybe_adopt(self.app, {
            "state": "3d", "lat": 46.123456, "lon": -74.901234, "height_m": 250.0,
            "satellites_used": 7, "satellites_seen": 12, "detail": "GPS 3D fix (7 satellites used)"})
        self.assertTrue(self.get_site()["auto"])
        job = self.start_job("slew", {"watch_dir": str(self.watch), "label": "auto"})
        index = job.argv.index("--site-lat")
        self.assertEqual(job.argv[index:index + 6],
                         ["--site-lat", "46.1235", "--site-lon", "-74.9012",
                          "--site-height", "250"])

    def test_slew_job_gets_the_night_site(self):
        self.no_gpsd()
        self.server(features=("adp_align", "adp_gps"))
        self.store_site()
        job = self.start_job("slew", {"watch_dir": str(self.watch), "label": "site"})
        self.assertIn("--site-lat", job.argv)
        index = job.argv.index("--site-lat")
        self.assertEqual(job.argv[index:index + 6],
                         ["--site-lat", "46.1235", "--site-lon", "-74.9012",
                          "--site-height", "250"])

    def test_watch_job_gets_lat_lon_without_height(self):
        self.no_gpsd()
        self.server(features=("adp_align", "adp_gps"))
        self.store_site()
        job = self.start_job("watch", {"watch_dir": str(self.watch), "label": "site"})
        self.assertIn("--site-lat", job.argv)
        self.assertIn("--site-lon", job.argv)
        self.assertNotIn("--site-height", job.argv)

    def test_align_job_gets_the_night_site(self):
        self.no_gpsd()
        self.server(features=("adp_align", "adp_gps"))
        self.store_site()
        job = self.start_job("align", {"raw_dir": str(self.raw), "blind": True, "label": "site"})
        index = job.argv.index("--site-lat")
        self.assertEqual(job.argv[index:index + 6],
                         ["--site-lat", "46.1235", "--site-lon", "-74.9012",
                          "--site-height", "250"])

    def test_explicit_site_params_win(self):
        self.no_gpsd()
        self.server(features=("adp_align", "adp_gps"))
        self.store_site()
        job = self.start_job("slew", {
            "watch_dir": str(self.watch), "label": "site",
            "site_lat": 45.4557126, "site_lon": -71.15, "site_height": 400.0})
        index = job.argv.index("--site-lat")
        self.assertEqual(job.argv[index:index + 6],
                         ["--site-lat", "45.4557", "--site-lon", "-71.15",
                          "--site-height", "400"])

    def test_without_a_night_site_no_flags_are_added(self):
        self.no_gpsd()
        self.server(features=("adp_align", "adp_gps"))
        job = self.start_job("slew", {"watch_dir": str(self.watch), "label": "site"})
        self.assertNotIn("--site-lat", job.argv)
        self.assertNotIn("--site-height", job.argv)

    def test_stale_night_site_is_not_used(self):
        self.no_gpsd()
        self.server(features=("adp_align", "adp_gps"))
        self.store_site(boot_id="an-earlier-boot")
        job = self.start_job("slew", {"watch_dir": str(self.watch), "label": "site"})
        self.assertNotIn("--site-lat", job.argv)

    def test_a_fix_without_height_is_skipped_for_slew_but_used_for_watch(self):
        """The tools refuse a partial --site-* set, so slew falls back to the toolkit default."""
        self.no_gpsd()
        self.server(features=("adp_align", "adp_gps"))
        self.store_site(height=None)
        job = self.start_job("slew", {"watch_dir": str(self.watch), "label": "site"})
        self.assertNotIn("--site-lat", job.argv)
        job = self.start_job("watch", {"watch_dir": str(self.watch), "label": "site2"})
        self.assertIn("--site-lat", job.argv)
        self.assertNotIn("--site-height", job.argv)


if __name__ == "__main__":
    unittest.main()
