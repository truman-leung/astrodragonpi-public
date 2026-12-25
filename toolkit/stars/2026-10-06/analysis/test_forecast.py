#!/usr/bin/env python3
"""Offline unit tests for forecast.py.

No network access: Astrospheric/Open-Meteo responses are synthetic fixtures
and HTTP is stubbed. Run with:
    python -m unittest test_forecast
"""

import datetime as _dt
import io
import json
import os
import tempfile
import unittest
from contextlib import contextmanager

import forecast as f


UTC = _dt.timezone.utc


def _transit(dt_guess, ra_hours, lon):
    """UTC datetime when the given RA culminates at lon."""
    lst = f.local_sidereal_hours(dt_guess, lon)
    shift = (ra_hours - lst) % 24.0
    return dt_guess + _dt.timedelta(hours=shift / 1.00273790935)


class TestAstronomy(unittest.TestCase):
    def test_sun_altitude_summer_high_winter_low(self):
        lon = -75.715
        lat = 45.394
        guess = _dt.datetime(2026, 6, 21, 16, 0, tzinfo=UTC)
        ra, _ = f.sun_ra_dec(guess)
        summer = f.sun_altitude_deg(_transit(guess, ra, lon), lat, lon)
        guess_w = _dt.datetime(2026, 12, 21, 16, 0, tzinfo=UTC)
        ra_w, _ = f.sun_ra_dec(guess_w)
        winter = f.sun_altitude_deg(_transit(guess_w, ra_w, lon), lat, lon)
        self.assertAlmostEqual(summer, 90 - lat + 23.44, delta=1.0)
        self.assertAlmostEqual(winter, 90 - lat - 23.44, delta=1.0)
        self.assertGreater(summer, winter)

    def test_sun_below_horizon_at_local_midnight(self):
        alt = f.sun_altitude_deg(_dt.datetime(2026, 10, 15, 4, 0, tzinfo=UTC),
                                 45.394, -75.715)
        self.assertLess(alt, -20.0)

    def test_target_transit_altitude_formula(self):
        ra, dec = f.TARGETS["sadr"]
        guess = _dt.datetime(2026, 10, 15, 4, 0, tzinfo=UTC)
        when = _transit(guess, ra, -75.715)
        alt = f.altitude_deg(ra, dec, when, 45.394, -75.715)
        self.assertAlmostEqual(alt, 90 - abs(45.394 - dec), delta=0.2)

    def test_vega_target_defined(self):
        self.assertIn("vega", f.TARGETS)

    def test_julian_day_epoch(self):
        # 2000-01-01 12:00 UTC is JD 2451545.0
        self.assertAlmostEqual(
            f.julian_day(_dt.datetime(2000, 1, 1, 12, 0, tzinfo=UTC)),
            2451545.0, places=5)


class TestAstrosphericParse(unittest.TestCase):
    def _hourly_payload(self):
        return {
            "ModelTime": "2026101418",
            "APICreditCostOfCall": 130,
            "APICreditsRemaining": 99465,
            "HourlyForecast": [
                {"UTCForecastHour": "2026-10-14T21:00:00Z", "HourOffset": 0,
                 "Cloud": {"ValueColor": "#DADADA", "ActualValue": 87.0588},
                 "Transparency": {"ValueColor": "#F8F7F7", "ActualValue": 29.0},
                 "Seeing": {"ValueColor": "#C6C6C6", "ActualValue": 1.0},
                 "Temperature": {"ValueColor": "#FDCE00", "ActualValue": 288.15},
                 "DewPoint": {"ValueColor": "#8FFD66", "ActualValue": 281.15},
                 "WindDirection": {"ValueColor": "#FF4900", "ActualValue": 328.0},
                 "Wind": {"ValueColor": "#3979BB", "ActualValue": 3.8}},
                {"UTCForecastHour": "2026-10-14T22:00:00Z", "HourOffset": 1,
                 "Cloud": {"ValueColor": "#A3E3E3", "ActualValue": 10.0},
                 "Transparency": {"ValueColor": "#B9C3C3", "ActualValue": 8.0},
                 "Seeing": {"ValueColor": "#C6C6C6", "ActualValue": 4.0},
                 "Temperature": {"ValueColor": "#FDDB00", "ActualValue": 287.15},
                 "DewPoint": {"ValueColor": "#8FFD66", "ActualValue": 281.15},
                 "WindDirection": {"ValueColor": "#FF4E00", "ActualValue": 333.0},
                 "Wind": {"ValueColor": "#3575B6", "ActualValue": 2.0}},
            ],
        }

    def test_hourly_forecast_units(self):
        rows = f.parse_astrospheric(self._hourly_payload())
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["utc"], _dt.datetime(2026, 10, 14, 21, tzinfo=UTC))
        self.assertAlmostEqual(rows[0]["Temperature"], 15.0, places=2)
        self.assertAlmostEqual(rows[0]["DewPoint"], 8.0, places=2)
        self.assertAlmostEqual(rows[0]["Wind"], 3.8 * 3.6, places=3)
        # unit-less indices stay raw
        self.assertEqual(rows[0]["Transparency"], 29.0)
        self.assertEqual(rows[0]["Seeing"], 1.0)

    def test_per_variable_arrays_parsed(self):
        payload = {
            "Cloud": [{"Value": {"ValueColor": "#x", "ActualValue": 5.0},
                       "HourOffset": 0, "UTCForecastHour": "2026-10-14T21:00:00Z"}],
            "Seeing": [{"Value": {"ActualValue": 3.0},
                        "UTCForecastHour": "2026-10-14T21:00:00Z"}],
            "Temperature": [{"Value": {"ActualValue": 280.0},
                             "UTCForecastHour": "2026-10-14T21:00:00Z"}],
        }
        rows = f.parse_astrospheric(payload)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Cloud"], 5.0)
        self.assertEqual(rows[0]["Seeing"], 3.0)
        self.assertAlmostEqual(rows[0]["Temperature"], 6.85, places=2)

    def test_transparency_and_seeing_labels(self):
        self.assertEqual(f.transparency_label(3), "Excellent")
        self.assertEqual(f.transparency_label(25), "Poor")
        self.assertEqual(f.transparency_label(40), "Cloudy")
        self.assertEqual(f.seeing_label(5), "Excellent")
        self.assertEqual(f.seeing_label(0), "Cloudy")

    def test_credits_read_both_field_names(self):
        c = f.astro_credits({"APICreditCostOfCall": 130, "APICreditsRemaining": 9,
                             "ModelTime": "x"})
        self.assertEqual(c["cost"], 130)
        self.assertEqual(c["remaining"], 9)
        c2 = f.astro_credits({"APICreditCostOfCall": 15,
                              "APICreditsRemainingToday": 7})
        self.assertEqual(c2["remaining"], 7)


class TestOpenMeteoParse(unittest.TestCase):
    def test_plain_keys(self):
        payload = {"hourly": {"time": ["2026-10-14T22:00", "2026-10-14T23:00"],
                              "cloud_cover": [10, 20],
                              "wind_gusts_10m": [12.0, 30.0]}}
        rows = f.parse_open_meteo(payload)
        self.assertEqual(rows["2026-10-14T22:00"]["cloud_cover"], 10)
        self.assertEqual(rows["2026-10-14T23:00"]["wind_gusts_10m"], 30.0)

    def test_suffixed_model_keys(self):
        payload = {"hourly": {"time": ["2026-10-14T22:00"],
                              "cloud_cover_gem_seamless": [55],
                              "wind_gusts_10m_gem_seamless": [9.0]}}
        rows = f.parse_open_meteo(payload, model="gem_seamless")
        self.assertEqual(rows["2026-10-14T22:00"]["cloud_cover"], 55)
        self.assertEqual(rows["2026-10-14T22:00"]["wind_gusts_10m"], 9.0)


class TestScoringAndVerdict(unittest.TestCase):
    def _astro(self, cloud, seeing=4, transp=6):
        return {"Cloud": cloud, "Seeing": seeing, "Transparency": transp,
                "Temperature": 10, "DewPoint": 5, "Wind": 5, "WindDirection": 0}

    def _om(self, cloud, gust, temp=10.0, dew=4.0):
        return {"cloud_cover": cloud, "wind_gusts_10m": gust,
                "temperature_2m": temp, "dew_point_2m": dew}

    def _row(self, **kw):
        base = {"local": _dt.datetime(2026, 10, 15, 2, 0),
                "sun_alt": -30.0, "target_alt": 60.0, "dark12": True,
                "astro": self._astro(10), "om": self._om(10, 5.0)}
        base.update(kw)
        return base

    def test_qualifying_row_all_criteria(self):
        row = self._row()
        f._score_row(row, f.Criteria())
        self.assertTrue(row["usable"])
        self.assertTrue(row["qualifying"])
        self.assertAlmostEqual(row["spread"], 6.0)

    def test_gust_fails_row(self):
        row = self._row(om=self._om(10, 45.0))
        f._score_row(row, f.Criteria())
        self.assertFalse(row["qualifying"])
        self.assertFalse(row["checks"]["gust"])

    def test_dew_spread_fails(self):
        row = self._row(om=self._om(10, 5.0, temp=10.0, dew=9.0))
        f._score_row(row, f.Criteria())
        self.assertFalse(row["qualifying"])
        self.assertFalse(row["checks"]["dew"])

    def test_cloud_disagreement_flag(self):
        row = self._row(astro=self._astro(5), om=self._om(80, 5.0))
        f._score_row(row, f.Criteria())
        self.assertTrue(row["disagree"])

    def test_no_disagreement_when_close(self):
        row = self._row(astro=self._astro(5), om=self._om(30, 5.0))
        f._score_row(row, f.Criteria())
        self.assertFalse(row.get("disagree"))

    def _night(self, hourapairs):
        rows = []
        for i, (usable, qualifying) in enumerate(hourapairs):
            row = self._row(local=_dt.datetime(2026, 10, 15, 0, 0)
                            + _dt.timedelta(hours=i))
            f._score_row(row, f.Criteria())
            row["usable"] = usable
            row["qualifying"] = qualifying
            rows.append(row)
        return {"rows": rows}

    def test_verdict_go(self):
        night = self._night([(True, True)] * 3)
        w = f._best_window(night["rows"], f.Criteria())
        self.assertEqual(w["verdict"], "GO")
        self.assertEqual(w["qualifying_hours"], 3)

    def test_verdict_marginal_short(self):
        night = self._night([(True, True)])
        w = f._best_window(night["rows"], f.Criteria(min_window_min=120))
        self.assertEqual(w["verdict"], "MARGINAL")
        self.assertEqual(w["qualifying_hours"], 1)

    def test_verdict_marginal_single_factor(self):
        rows = []
        for i in range(3):
            row = self._row(local=_dt.datetime(2026, 10, 15, 0, 0)
                            + _dt.timedelta(hours=i), om=self._om(10, 45.0))
            f._score_row(row, f.Criteria())
            rows.append(row)
        w = f._best_window(rows, f.Criteria())
        self.assertEqual(w["verdict"], "MARGINAL")
        self.assertIn("gust", w["limiting"])

    def test_verdict_no_go_no_window(self):
        rows = []
        for i in range(3):
            row = self._row(local=_dt.datetime(2026, 10, 15, 0, 0)
                            + _dt.timedelta(hours=i), dark12=False,
                            target_alt=10.0)
            f._score_row(row, f.Criteria())
            rows.append(row)
        w = f._best_window(rows, f.Criteria())
        self.assertEqual(w["verdict"], "NO-GO")

    def test_required_hours(self):
        self.assertEqual(f.Criteria(min_window_min=60).required_hours, 1)
        self.assertEqual(f.Criteria(min_window_min=120).required_hours, 2)


class TestNightAssembly(unittest.TestCase):
    def test_night_hours_span(self):
        hours = f.night_hours(_dt.date(2026, 10, 15))
        self.assertEqual(hours[0], _dt.datetime(2026, 10, 15, 18, 0))
        self.assertEqual(hours[-1], _dt.datetime(2026, 10, 16, 6, 0))
        self.assertEqual(len(hours), 13)

    def test_build_night_aligns_local_hours(self):
        hours = f.night_hours(_dt.date(2026, 10, 15))
        # Astrospheric 2026-10-16T02:00Z -> 2026-10-15 22:00 local (EDT -4)
        astro_rows = [{"utc": _dt.datetime(2026, 10, 16, 2, 0, tzinfo=UTC),
                       "Cloud": 5.0, "Seeing": 4.0, "Transparency": 5.0,
                       "Temperature": 8.0, "DewPoint": 4.0, "Wind": 7.0,
                       "WindDirection": 0.0}]
        om_rows = {"2026-10-15T22:00": {"cloud_cover": 10,
                                        "wind_gusts_10m": 8.0,
                                        "temperature_2m": 8.0,
                                        "dew_point_2m": 4.0}}
        night = f.build_night(hours, 45.394, -75.715, "sadr",
                              astro_rows, om_rows, None, f.Criteria())
        row = next(r for r in night["rows"]
                   if r["local"] == _dt.datetime(2026, 10, 15, 22, 0))
        self.assertEqual(row["astro_cloud"], 5.0)
        self.assertEqual(row["om_cloud"], 10)
        self.assertAlmostEqual(row["spread"], 4.0)
        self.assertTrue(row["dark12"])
        self.assertEqual(row["usable"], row["target_alt"] > 30.0)

    def test_darkness_thresholds(self):
        hours = f.night_hours(_dt.date(2026, 10, 15))
        crit = f.Criteria(deep_dark_alt=-18.0, max_sun_alt=-12.0)
        night = f.build_night(hours, 45.394, -75.715, "sadr", [], {}, None, crit)
        for row in night["rows"]:
            self.assertEqual(row["dark12"], row["sun_alt"] < -12.0)
            self.assertEqual(row["dark18"], row["sun_alt"] < -18.0)
        self.assertTrue(any(r["dark18"] for r in night["rows"]))

    def test_render_table_has_legend_and_columns(self):
        hours = f.night_hours(_dt.date(2026, 10, 15))
        crit = f.Criteria()
        night = f.build_night(hours, 45.394, -75.715, "sadr", [], {}, None, crit)
        meta = {"credits": {"cost": 0, "remaining": None, "model_time": None,
                            "cached": False}, "site_note": None}
        text = f.render_report("balcony", 45.394, -75.715,
                               [(_dt.date(2026, 10, 15), night)], "sadr",
                               crit, meta)
        self.assertIn("dark", text)
        self.assertIn("Clear Dark Sky", text)
        self.assertIn("YourSitekey.html", text)


def _fake_opener(response, calls):
    """Return an opener stub that counts calls and replays ``response``."""
    class FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout=None):
        calls["n"] += 1
        return FakeResp(json.dumps(response).encode())

    return opener


class TestCacheAndKey(unittest.TestCase):
    @contextmanager
    def _tmp(self):
        with tempfile.TemporaryDirectory() as d:
            yield d

    def test_cache_round_trip_and_no_key(self):
        with self._tmp() as d:
            payload = {"ModelTime": "2030010100", "APICreditCostOfCall": 130,
                       "HourlyForecast": [], "_cached": False,
                       "_fetched_at": f._now_utc().isoformat()}
            path = f._cache_path(d, 45.394, -75.715, f.ASTRO_VARS)
            f._write_cache(path, payload)
            self.assertTrue(os.path.exists(path))
            with open(path) as fh:
                blob = fh.read()
            self.assertNotIn("SECRET-KEY", blob)
            got = f._read_cache(path, f._now_utc())
            self.assertEqual(got["ModelTime"], "2030010100")

    def test_fetch_uses_cache_second_time(self):
        with self._tmp() as d:
            calls = {"n": 0}
            opener = _fake_opener(
                {"ModelTime": "2030010100", "APICreditCostOfCall": 130,
                 "HourlyForecast": []}, calls)
            p1 = f.fetch_astrospheric(45.394, -75.715, "SECRET-KEY",
                                      cache_dir=d, opener=opener)
            p2 = f.fetch_astrospheric(45.394, -75.715, "SECRET-KEY",
                                      cache_dir=d, opener=opener)
            self.assertEqual(calls["n"], 1)
            self.assertFalse(p1["_cached"])
            self.assertTrue(p2["_cached"])

    def test_cache_file_never_contains_key(self):
        with self._tmp() as d:
            calls = {"n": 0}
            opener = _fake_opener({"ModelTime": "m", "APICreditCostOfCall": 1,
                                   "HourlyForecast": []}, calls)
            f.fetch_astrospheric(45.394, -75.715, "SUPER-SECRET-KEY",
                                 cache_dir=d, opener=opener)
            for name in os.listdir(d):
                with open(os.path.join(d, name)) as fh:
                    self.assertNotIn("SUPER-SECRET-KEY", fh.read())

    def test_get_api_key_env_override(self):
        self.assertEqual(f.get_api_key({"ASTROSPHERIC_API_KEY": " from-env "}),
                         "from-env")

    def test_json_report_hides_key(self):
        # The renderer must not embed any key; feed a sentinel and assert absence.
        hours = f.night_hours(_dt.date(2026, 10, 15))
        night = f.build_night(hours, 45.394, -75.715, "sadr", [], {},
                              None, f.Criteria())
        meta = {"credits": {"cost": 0, "remaining": None, "model_time": None,
                            "cached": False}}
        text = f.report_to_json("balcony", 45.394, -75.715,
                                [(_dt.date(2026, 10, 15), night)], "sadr",
                                f.Criteria(), meta)
        self.assertNotIn("SECRET", text)
        self.assertIn("clear_dark_sky", text)


class TestModelRunCachePolicy(unittest.TestCase):
    """Reuse is bounded by the next expected model run, not a fixed TTL."""

    @contextmanager
    def _tmp(self):
        with tempfile.TemporaryDirectory() as d:
            yield d

    def _write(self, d, model_time="2026101418",
               fetched_at="2026-10-14T18:30:00+00:00", **extra):
        payload = {"ModelTime": model_time, "APICreditCostOfCall": 130,
                   "HourlyForecast": [], "_fetched_at": fetched_at}
        payload.update(extra)
        path = f._cache_path(d, 45.394, -75.715, f.ASTRO_VARS)
        f._write_cache(path, payload)
        return path

    def test_parse_model_time(self):
        self.assertEqual(f.parse_model_time("2026101418"),
                         _dt.datetime(2026, 10, 14, 18, tzinfo=UTC))
        self.assertIsNone(f.parse_model_time("nonsense"))
        self.assertIsNone(f.parse_model_time(None))
        self.assertIsNone(f.parse_model_time(""))

    def test_refresh_boundary_is_model_time_plus_interval_plus_lag(self):
        # RDPS 18Z run + 6 h interval + default 4 h lag = 04:00Z next day.
        self.assertEqual(f.refresh_boundary("2026101418"),
                         _dt.datetime(2026, 10, 15, 4, 0, tzinfo=UTC))

    def test_refresh_boundary_honours_lag_override(self):
        self.assertEqual(f.refresh_boundary("2026101418", model_lag_hours=0),
                         _dt.datetime(2026, 10, 15, 0, 0, tzinfo=UTC))
        self.assertEqual(f.refresh_boundary("2026101418", model_lag_hours=8),
                         _dt.datetime(2026, 10, 15, 8, 0, tzinfo=UTC))

    def test_refresh_boundary_fallback_without_model_time(self):
        self.assertEqual(
            f.refresh_boundary(None, fetched_at="2026-10-14T18:30:00+00:00",
                               fallback_max_age_s=3600),
            _dt.datetime(2026, 10, 14, 19, 30, tzinfo=UTC))
        self.assertIsNone(f.refresh_boundary(None))

    def test_reused_just_before_boundary(self):
        with self._tmp() as d:
            path = self._write(d)
            now = _dt.datetime(2026, 10, 15, 3, 59, 59, tzinfo=UTC)
            got = f._read_cache(path, now)
            self.assertIsNotNone(got)
            self.assertEqual(got["_next_refresh_at"],
                             "2026-10-15T04:00:00+00:00")

    def test_expired_at_boundary(self):
        with self._tmp() as d:
            path = self._write(d)
            self.assertIsNone(
                f._read_cache(path, _dt.datetime(2026, 10, 15, 4, 0, tzinfo=UTC)))

    def test_lag_override_shifts_reuse_window(self):
        with self._tmp() as d:
            path = self._write(d)
            self.assertIsNotNone(f._read_cache(
                path, _dt.datetime(2026, 10, 14, 23, 59, tzinfo=UTC),
                model_lag_hours=0))
            self.assertIsNone(f._read_cache(
                path, _dt.datetime(2026, 10, 15, 0, 0, tzinfo=UTC),
                model_lag_hours=0))

    def test_fallback_ttl_without_model_time(self):
        with self._tmp() as d:
            path = self._write(d, model_time=None)
            self.assertIsNotNone(f._read_cache(
                path, _dt.datetime(2026, 10, 14, 19, 29, tzinfo=UTC)))
            self.assertIsNone(f._read_cache(
                path, _dt.datetime(2026, 10, 14, 19, 31, tzinfo=UTC)))

    def test_fetch_refetches_only_after_boundary(self):
        with self._tmp() as d:
            calls = {"n": 0}
            opener = _fake_opener(
                {"ModelTime": "2026101418", "APICreditCostOfCall": 130,
                 "HourlyForecast": []}, calls)
            clock = [_dt.datetime(2026, 10, 14, 21, 0, tzinfo=UTC)]
            orig = f._now_utc
            f._now_utc = lambda: clock[0]
            try:
                p1 = f.fetch_astrospheric(45.394, -75.715, "K",
                                          cache_dir=d, opener=opener)
                self.assertFalse(p1["_cached"])
                clock[0] = _dt.datetime(2026, 10, 15, 3, 30, tzinfo=UTC)
                p2 = f.fetch_astrospheric(45.394, -75.715, "K",
                                          cache_dir=d, opener=opener)
                self.assertTrue(p2["_cached"])
                self.assertEqual(calls["n"], 1)
                clock[0] = _dt.datetime(2026, 10, 15, 4, 30, tzinfo=UTC)
                p3 = f.fetch_astrospheric(45.394, -75.715, "K",
                                          cache_dir=d, opener=opener)
                self.assertFalse(p3["_cached"])
                self.assertEqual(calls["n"], 2)
            finally:
                f._now_utc = orig

    def test_refresh_flag_forces_call(self):
        with self._tmp() as d:
            calls = {"n": 0}
            opener = _fake_opener(
                {"ModelTime": "2030010100", "APICreditCostOfCall": 130,
                 "HourlyForecast": []}, calls)
            f.fetch_astrospheric(45.394, -75.715, "K", cache_dir=d, opener=opener)
            p2 = f.fetch_astrospheric(45.394, -75.715, "K", cache_dir=d,
                                      refresh=True, opener=opener)
            self.assertEqual(calls["n"], 2)
            self.assertFalse(p2["_cached"])

    def test_no_cache_ignores_and_skips_disk(self):
        with self._tmp() as d:
            calls = {"n": 0}
            opener = _fake_opener(
                {"ModelTime": "2030010100", "APICreditCostOfCall": 130,
                 "HourlyForecast": []}, calls)
            f.fetch_astrospheric(45.394, -75.715, "K", cache_dir=d,
                                 use_cache=False, opener=opener)
            f.fetch_astrospheric(45.394, -75.715, "K", cache_dir=d,
                                 use_cache=False, opener=opener)
            self.assertEqual(calls["n"], 2)
            self.assertEqual(os.listdir(d), [])

    def test_credits_expose_age_and_next_refresh(self):
        now = _dt.datetime(2026, 10, 15, 3, 0, tzinfo=UTC)
        payload = {"ModelTime": "2026101418", "APICreditCostOfCall": 15,
                   "APICreditsRemaining": 7, "HourlyForecast": [],
                   "_cached": True,
                   "_fetched_at": "2026-10-14T18:30:00+00:00",
                   "_next_refresh_at": "2026-10-15T04:00:00+00:00"}
        c = f.astro_credits(payload, now)
        self.assertEqual(c["model_time"], "2026101418")
        self.assertTrue(c["cached"])
        self.assertEqual(c["age_s"], 8.5 * 3600)
        self.assertEqual(c["next_refresh"], "2026-10-15T04:00:00+00:00")


class TestReportCacheHeader(unittest.TestCase):
    def _night(self):
        hours = f.night_hours(_dt.date(2026, 10, 15))
        return f.build_night(hours, 45.394, -75.715, "sadr", [], {},
                             None, f.Criteria())

    def _render(self, credits):
        return f.render_report("balcony", 45.394, -75.715,
                               [(_dt.date(2026, 10, 15), self._night())],
                               "sadr", f.Criteria(), {"credits": credits})

    def test_cache_hit_header(self):
        text = self._render({
            "cost": 0, "remaining": 99465, "model_time": "2026101418",
            "cached": True, "age_s": 1800.0,
            "next_refresh": "2026-10-15T04:00:00+00:00"})
        self.assertIn("served from cache", text)
        self.assertIn("model run=2026101418", text)
        self.assertIn("age 30 min", text)
        self.assertIn("next refresh", text)
        self.assertIn("2026-10-15 00:00 EDT", text)  # 04:00Z in the local zone

    def test_network_header(self):
        text = self._render({
            "cost": 130, "remaining": 99465, "model_time": "2026101418",
            "cached": False, "age_s": 0.0,
            "next_refresh": "2026-10-15T04:00:00+00:00"})
        self.assertIn("served from network", text)
        self.assertIn("age 0 min", text)

    def test_header_tolerates_missing_fields(self):
        text = self._render({"cost": 0, "remaining": None, "model_time": None,
                             "cached": False})
        self.assertIn("served from network", text)
        self.assertIn("age unknown", text)
        self.assertIn("next refresh n/a", text)


if __name__ == "__main__":
    unittest.main()
