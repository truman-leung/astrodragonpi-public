#!/usr/bin/env python3
"""Calibration-night go/no-go forecast.

Combines the Astrospheric Data API v2 (primary astronomy forecast) with
Open-Meteo (free, independent models + wind gusts) into a per-night
GO / MARGINAL / NO-GO verdict for equatorial-platform calibration nights.

Clear Dark Sky is deliberately *not* fetched (its terms forbid scraping);
the browser URL for the nearest chart is printed for a manual look.

Stdlib only. See AGENTS.md "Calibration-night forecast" for usage.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as _dt
import hashlib
import json
import math
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

# --- Constants -------------------------------------------------------------

ASTRO_ENDPOINT = "https://v2-api-public.astrospheric.com/api/GetForecastData"
OPEN_METEO_ENDPOINT = "https://api.open-meteo.com/v1/forecast"

KEYCHAIN_SERVICE = "astrospheric-api"
KEY_ENV = "ASTROSPHERIC_API_KEY"

LOCAL_TZ = ZoneInfo("America/Toronto")

# Astrospheric GetForecastData variable names, in display order.
ASTRO_VARS = (
    "Cloud",
    "Transparency",
    "Seeing",
    "Temperature",
    "DewPoint",
    "Wind",
    "WindDirection",
)

# Open-Meteo hourly variables (all free).
OPEN_METEO_VARS = (
    "cloud_cover",
    "cloud_cover_low",
    "cloud_cover_mid",
    "cloud_cover_high",
    "wind_speed_10m",
    "wind_gusts_10m",
    "relative_humidity_2m",
    "dew_point_2m",
    "temperature_2m",
)

# Documented Astrospheric units/scales (see api_info_v2 / api_info v1 tables):
#   Cloud        0-100 %
#   Transparency unit-less index (lower better):
#                0-5 Excellent, 6-9 Above Average, 10-13 Average,
#                14-23 Below Average, 24-27 Poor, >27 Cloudy
#   Seeing       unit-less 0-5 index (higher better): 0 Cloudy, 1 Poor,
#                2 Below Average, 3 Average, 4 Above Average, 5 Excellent
#   Temperature  Kelvin
#   DewPoint     Kelvin
#   Wind         metres per second
#   WindDirection degrees (0 = North)
KELVIN_OFFSET = 273.15
MS_TO_KMH = 3.6

TRANSPARENCY_LABELS = (
    (5, "Excellent"),
    (9, "Above Average"),
    (13, "Average"),
    (23, "Below Average"),
    (27, "Poor"),
)
SEEING_LABELS = {
    0: "Cloudy",
    1: "Poor",
    2: "Below Average",
    3: "Average",
    4: "Above Average",
    5: "Excellent",
}

DEFAULT_CACHE_DIR = str(Path(__file__).resolve().parents[3] / "platform_controller" / "forecast_cache")

# Astrospheric serves the Canadian RDPS model, which is re-run every 6 h
# (00/06/12/18 UTC). A response stays valid until the *next* run is expected
# to be published: model run + one interval + a publication lag.
MODEL_RUN_INTERVAL_HOURS = 6.0
DEFAULT_MODEL_LAG_HOURS = 4.0
# Fallback TTL used only when a cached response carries no parseable ModelTime.
DEFAULT_CACHE_MAX_AGE_S = 3600

SITES = {
    "balcony": (45.394, -75.715),
    "darksite": (45.45571, -71.15000),
}

# Fixed equatorial targets (J2000): default Cygnus/Sadr, plus Vega.
TARGETS = {
    "sadr": (20.0 + 22.0 / 60 + 13.7 / 3600, 40.0 + 15.0 / 60 + 24.0 / 3600),
    "vega": (18.0 + 36.0 / 60 + 56.3 / 3600, 38.0 + 47.0 / 60 + 1.0 / 3600),
}
DEFAULT_TARGET = "sadr"

# Clear Dark Sky chart page (verified HTTP 200). CDS forbids automated access.
CDS_CHART_URL = "https://www.cleardarksky.com/c/YourSitekey.html"
ASTRO_WEB_URL = "https://www.astrospheric.com/"


# --- Small helpers ---------------------------------------------------------

def _now_utc() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


def _parse_iso(value: str) -> _dt.datetime:
    """Parse an ISO 8601 UTC timestamp (accepts a trailing Z)."""
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = _dt.datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_dt.timezone.utc)
    return dt.astimezone(_dt.timezone.utc)


def _to_local(dt: _dt.datetime) -> _dt.datetime:
    return dt.astimezone(LOCAL_TZ)


# --- Local astronomy (stdlib approximations) -------------------------------

def julian_day(dt_utc: _dt.datetime) -> float:
    """Julian Day for an aware UTC datetime."""
    dt = dt_utc.astimezone(_dt.timezone.utc)
    y, m = dt.year, dt.month
    d = (dt.day + dt.hour / 24.0 + dt.minute / 1440.0
         + (dt.second + dt.microsecond / 1e6) / 86400.0)
    if m <= 2:
        y -= 1
        m += 12
    a = y // 100
    b = 2 - a + a // 4
    return (math.floor(365.25 * (y + 4716)) + math.floor(30.6001 * (m + 1))
            + d + b - 1524.5)


def gmst_hours(dt_utc: _dt.datetime) -> float:
    """Greenwich mean sidereal time in hours."""
    n = julian_day(dt_utc) - 2451545.0
    return (18.697374558 + 24.06570982441908 * n) % 24.0


def local_sidereal_hours(dt_utc: _dt.datetime, lon_deg: float) -> float:
    return (gmst_hours(dt_utc) + lon_deg / 15.0) % 24.0


def altitude_deg(ra_hours: float, dec_deg: float, dt_utc: _dt.datetime,
                 lat_deg: float, lon_deg: float) -> float:
    """Altitude of a fixed RA/Dec target (no refraction, J2000 coords)."""
    hour_angle = math.radians((local_sidereal_hours(dt_utc, lon_deg) - ra_hours) * 15.0)
    dec = math.radians(dec_deg)
    lat = math.radians(lat_deg)
    sin_alt = (math.sin(lat) * math.sin(dec)
               + math.cos(lat) * math.cos(dec) * math.cos(hour_angle))
    return math.degrees(math.asin(max(-1.0, min(1.0, sin_alt))))


def sun_ra_dec(dt_utc: _dt.datetime) -> tuple[float, float]:
    """Low-precision solar apparent RA (hours) and Dec (deg)."""
    n = julian_day(dt_utc) - 2451545.0
    mean_lon = math.radians((280.460 + 0.9856474 * n) % 360.0)
    mean_anom = math.radians((357.528 + 0.9856003 * n) % 360.0)
    ecl_lon = (mean_lon + math.radians(1.915) * math.sin(mean_anom)
               + math.radians(0.020) * math.sin(2 * mean_anom))
    obl = math.radians(23.439 - 0.0000004 * n)
    ra = math.atan2(math.cos(obl) * math.sin(ecl_lon), math.cos(ecl_lon))
    dec = math.asin(math.sin(obl) * math.sin(ecl_lon))
    return (math.degrees(ra) % 360.0) / 15.0, math.degrees(dec)


def sun_altitude_deg(dt_utc: _dt.datetime, lat_deg: float, lon_deg: float) -> float:
    ra, dec = sun_ra_dec(dt_utc)
    return altitude_deg(ra, dec, dt_utc, lat_deg, lon_deg)


# --- Astrospheric ----------------------------------------------------------

class AstrosphericError(RuntimeError):
    pass


def get_api_key(env: dict | None = None) -> str:
    """Return the Astrospheric API key (env override, else macOS keychain).

    The key value is never logged, printed or persisted by callers.
    """
    env = os.environ if env is None else env
    key = env.get(KEY_ENV)
    if key:
        return key.strip()
    try:
        out = subprocess.run(
            ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"],
            check=True, capture_output=True, text=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise AstrosphericError(
            f"no API key: set ${KEY_ENV} or store it in the keychain "
            f"service '{KEYCHAIN_SERVICE}' ({exc})") from exc
    key = out.stdout.strip()
    if not key:
        raise AstrosphericError("keychain lookup returned an empty key")
    return key


def _cache_path(cache_dir: str, lat: float, lon: float, variables) -> str:
    sig = json.dumps([round(lat, 4), round(lon, 4), sorted(variables)],
                     sort_keys=True)
    digest = hashlib.sha256(sig.encode()).hexdigest()[:16]
    return os.path.join(cache_dir, f"astro_{digest}.json")


def parse_model_time(value) -> _dt.datetime | None:
    """Parse an Astrospheric ``ModelTime`` (e.g. ``2026101418``) as UTC."""
    if not value:
        return None
    text = str(value).strip()
    for fmt in ("%Y%m%d%H", "%Y%m%d%H%M"):
        try:
            return _dt.datetime.strptime(text, fmt).replace(tzinfo=_dt.timezone.utc)
        except ValueError:
            continue
    return None


def refresh_boundary(model_time, model_lag_hours: float = DEFAULT_MODEL_LAG_HOURS,
                     fetched_at: str | None = None,
                     fallback_max_age_s: int = DEFAULT_CACHE_MAX_AGE_S
                     ) -> _dt.datetime | None:
    """UTC time after which a newer Astrospheric model run is expected.

    With a parseable model run this is ``ModelTime + 6 h + lag``. Without
    one it degrades to ``fetched_at + fallback_max_age_s`` (or ``None`` if
    neither is known).
    """
    run = parse_model_time(model_time)
    if run is not None:
        return run + _dt.timedelta(
            hours=MODEL_RUN_INTERVAL_HOURS + model_lag_hours)
    try:
        fetched = _parse_iso(fetched_at) if fetched_at else None
    except ValueError:
        fetched = None
    if fetched is None:
        return None
    return fetched + _dt.timedelta(seconds=fallback_max_age_s)


def fetch_astrospheric(lat: float, lon: float, api_key: str,
                       variables=ASTRO_VARS, forecast_length: int | None = None,
                       cache_dir: str = DEFAULT_CACHE_DIR,
                       model_lag_hours: float = DEFAULT_MODEL_LAG_HOURS,
                       fallback_max_age_s: int = DEFAULT_CACHE_MAX_AGE_S,
                       use_cache: bool = True, refresh: bool = False,
                       timeout: float = 30.0, opener=None) -> dict:
    """Fetch (or serve from cache) an Astrospheric forecast.

    A cached response is reused until a newer model run is expected
    (``ModelTime + 6 h + model_lag_hours``); ``refresh=True`` forces a call
    regardless, while ``--no-cache`` (``use_cache=False``) ignores the disk
    cache entirely (no read, no write).

    Returns the raw response dict augmented with bookkeeping keys:
    ``_cached`` (bool), ``_fetched_at`` (ISO string) and ``_next_refresh_at``
    (ISO string, when a refresh will next be attempted). The API key is only
    ever sent in the request body.
    """
    variables = list(variables)
    path = _cache_path(cache_dir, lat, lon, variables)
    now = _now_utc()
    if use_cache and not refresh:
        cached = _read_cache(path, now, model_lag_hours, fallback_max_age_s)
        if cached is not None:
            cached["_cached"] = True
            return cached

    body = {"APIKey": api_key, "Latitude": lat, "Longitude": lon,
            "Variables": variables}
    if forecast_length is not None:
        body["ForecastLength"] = forecast_length
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        ASTRO_ENDPOINT, data=data,
        headers={"Content-Type": "application/json", "Accept": "application/json"})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace") if hasattr(exc, "read") else ""
        raise AstrosphericError(f"HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise AstrosphericError(f"network error: {exc.reason}") from exc

    if isinstance(payload, dict) and "ErrorInfo" in payload:
        raise AstrosphericError(f"API error: {payload['ErrorInfo']}")
    if not isinstance(payload, dict):
        raise AstrosphericError("unexpected (non-object) response")

    payload["_cached"] = False
    payload["_fetched_at"] = now.isoformat()
    boundary = refresh_boundary(payload.get("ModelTime"), model_lag_hours,
                                payload["_fetched_at"], fallback_max_age_s)
    payload["_next_refresh_at"] = boundary.isoformat() if boundary else None
    if use_cache:
        _write_cache(path, payload)
    return payload


def _read_cache(path: str, now: _dt.datetime,
                model_lag_hours: float = DEFAULT_MODEL_LAG_HOURS,
                fallback_max_age_s: int = DEFAULT_CACHE_MAX_AGE_S) -> dict | None:
    """Return a cached response if still covered by its model run, else None."""
    try:
        with open(path) as fh:
            blob = json.load(fh)
    except (OSError, ValueError):
        return None
    try:
        _parse_iso(blob["_fetched_at"])
    except (KeyError, ValueError):
        return None
    payload = blob.get("response")
    if not isinstance(payload, dict):
        return None
    boundary = refresh_boundary(payload.get("ModelTime"), model_lag_hours,
                                blob.get("_fetched_at"), fallback_max_age_s)
    if boundary is not None and now >= boundary:
        return None
    payload["_next_refresh_at"] = boundary.isoformat() if boundary else None
    return payload


def _write_cache(path: str, payload: dict) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump({"_fetched_at": payload.get("_fetched_at"),
                       "response": payload}, fh)
        os.replace(tmp, path)
    except OSError:
        pass  # cache is best-effort


def _value_of(entry):
    """Extract a scalar from an Astrospheric Value object or scalar."""
    if isinstance(entry, dict):
        if "ActualValue" in entry:
            return entry["ActualValue"]
        if "Value" in entry:
            return _value_of(entry["Value"])
        return None
    return entry


def parse_astrospheric(payload: dict) -> list[dict]:
    """Normalise an Astrospheric response into per-hour rows.

    Handles both the documented per-variable arrays and the live
    ``HourlyForecast`` array. Converts units to % / C / km/h; indices are
    left raw (unit-less). Rows are sorted by UTC time.
    """
    rows: list[dict] = []
    hourly = payload.get("HourlyForecast")
    if isinstance(hourly, list):
        for entry in hourly:
            if not isinstance(entry, dict):
                continue
            stamp = entry.get("UTCForecastHour")
            if not stamp:
                continue
            row = {"utc": _parse_iso(stamp)}
            for var in ASTRO_VARS:
                row[var] = _convert_astro(var, _value_of(entry.get(var)))
            rows.append(row)
    else:
        by_hour: dict[str, dict] = {}
        for var in ASTRO_VARS:
            for entry in payload.get(var) or []:
                if not isinstance(entry, dict):
                    continue
                stamp = entry.get("UTCForecastHour")
                if not stamp:
                    continue
                by_hour.setdefault(stamp, {})[var] = _value_of(entry.get("Value"))
        for stamp, values in by_hour.items():
            row = {"utc": _parse_iso(stamp)}
            for var in ASTRO_VARS:
                row[var] = _convert_astro(var, values.get(var))
            rows.append(row)
    rows.sort(key=lambda r: r["utc"])
    return rows


def _convert_astro(var: str, value):
    if value is None:
        return None
    if var in ("Temperature", "DewPoint"):
        return value - KELVIN_OFFSET            # Kelvin -> Celsius
    if var == "Wind":
        return value * MS_TO_KMH                # m/s -> km/h
    return value                                # Cloud %, indices, degrees


def astro_credits(payload: dict, now: _dt.datetime | None = None) -> dict:
    """Credit and cache bookkeeping fields from an Astrospheric response."""
    return {
        "cost": payload.get("APICreditCostOfCall"),
        "remaining": (payload.get("APICreditsRemaining")
                      if payload.get("APICreditsRemaining") is not None
                      else payload.get("APICreditsRemainingToday")),
        "model_time": payload.get("ModelTime"),
        "cached": bool(payload.get("_cached")),
        "age_s": _age_s(payload, now),
        "next_refresh": payload.get("_next_refresh_at"),
    }


def _empty_credits() -> dict:
    """Zeroed bookkeeping used when Astrospheric is skipped or unavailable."""
    return {"cost": 0, "remaining": None, "model_time": None, "cached": False,
            "age_s": None, "next_refresh": None}


def _age_s(payload: dict, now: _dt.datetime | None = None) -> float | None:
    """Seconds since the response was fetched (None if unknown)."""
    try:
        fetched = _parse_iso(payload["_fetched_at"])
    except (KeyError, TypeError, ValueError):
        return None
    return round(((now or _now_utc()) - fetched).total_seconds(), 1)


def transparency_label(value):
    if value is None:
        return "?"
    for upper, label in TRANSPARENCY_LABELS:
        if value <= upper:
            return label
    return "Cloudy"


def seeing_label(value):
    if value is None:
        return "?"
    return SEEING_LABELS.get(int(round(value)), "?")


# --- Open-Meteo ------------------------------------------------------------

def fetch_open_meteo(lat: float, lon: float, forecast_days: int = 3,
                     model: str | None = None, timeout: float = 30.0,
                     opener=None) -> dict:
    """Fetch Open-Meteo hourly data (free, no key) in local time."""
    params = {
        "latitude": f"{lat}",
        "longitude": f"{lon}",
        "hourly": ",".join(OPEN_METEO_VARS),
        "timezone": "America/Toronto",
        "forecast_days": f"{forecast_days}",
    }
    if model:
        params["models"] = model
    query = urllib.parse.urlencode(params)
    req = urllib.request.Request(f"{OPEN_METEO_ENDPOINT}?{query}",
                                 headers={"Accept": "application/json"})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace") if hasattr(exc, "read") else ""
        raise AstrosphericError(f"Open-Meteo HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise AstrosphericError(f"Open-Meteo network error: {exc.reason}") from exc


def parse_open_meteo(payload: dict, model: str | None = None) -> dict:
    """Return {local naive ISO hour: {var: value}} with de-suffixed keys."""
    hourly = payload.get("hourly") or {}
    times = hourly.get("time") or []
    suffix = f"_{model}" if model else ""
    out: dict[str, dict] = {}
    for i, stamp in enumerate(times):
        row = {}
        for var in OPEN_METEO_VARS:
            key = var + suffix if (var + suffix) in hourly else var
            series = hourly.get(key)
            if series is not None and i < len(series):
                row[var] = series[i]
        out[stamp] = row
    return out


# --- Combination & verdict -------------------------------------------------

@dataclasses.dataclass
class Criteria:
    min_window_min: int = 60
    max_sun_alt: float = -12.0
    deep_dark_alt: float = -18.0
    min_target_alt: float = 30.0
    max_astro_cloud: float = 20.0
    max_om_cloud: float = 30.0
    max_gust_kmh: float = 20.0
    min_dew_spread: float = 2.0
    disagreement_pts: float = 40.0

    @property
    def required_hours(self) -> int:
        return max(1, int(math.ceil(self.min_window_min / 60.0)))


def night_hours(night_date: _dt.date, start_hour: int = 18, end_hour: int = 6):
    """Local naive-hour timestamps spanning one night (evening -> morning)."""
    start = _dt.datetime.combine(night_date, _dt.time(start_hour, 0))
    hours = []
    h = start
    end = start + _dt.timedelta(days=1)
    end = end.replace(hour=end_hour, minute=0)
    while h <= end:
        hours.append(h)
        h += _dt.timedelta(hours=1)
    return hours


def build_night(local_hours, lat, lon, target, astro_rows, om_rows,
                om_gust_rows=None, criteria: Criteria | None = None) -> dict:
    """Combine both sources and astronomy into one structured night."""
    criteria = criteria or Criteria()
    ra_h, dec_deg = TARGETS[target]
    astro_by_utc = {_to_local(r["utc"]).replace(
        tzinfo=None, minute=0, second=0, microsecond=0): r
        for r in astro_rows}
    rows = []
    for local_h in local_hours:
        dt_utc = local_h.replace(tzinfo=LOCAL_TZ).astimezone(_dt.timezone.utc)
        key = local_h
        a = astro_by_utc.get(key)
        o = om_rows.get(local_h.strftime("%Y-%m-%dT%H:%M"))
        g = (om_gust_rows or {}).get(local_h.strftime("%Y-%m-%dT%H:%M"))
        sun_alt = sun_altitude_deg(dt_utc, lat, lon)
        tgt_alt = altitude_deg(ra_h, dec_deg, dt_utc, lat, lon)
        row = {
            "local": local_h,
            "utc": dt_utc,
            "sun_alt": sun_alt,
            "target_alt": tgt_alt,
            "dark12": sun_alt < criteria.max_sun_alt,
            "dark18": sun_alt < criteria.deep_dark_alt,
            "astro": a,
            "om": o,
            "om_gust_model": g,
        }
        _score_row(row, criteria)
        rows.append(row)
    window = _best_window(rows, criteria)
    return {"rows": rows, "window": window}


def _score_row(row: dict, criteria: Criteria) -> None:
    a = row.get("astro") or {}
    o = row.get("om") or {}
    astro_cloud = a.get("Cloud")
    om_cloud = o.get("cloud_cover")
    gust = o.get("wind_gusts_10m")
    if gust is None and row.get("om_gust_model"):
        gust = row["om_gust_model"].get("wind_gusts_10m")
    temp = o.get("temperature_2m")
    dew = o.get("dew_point_2m")
    spread = (temp - dew) if (temp is not None and dew is not None) else None

    checks = {
        "dark12": row["dark12"],
        "target": row["target_alt"] > criteria.min_target_alt,
    }
    if astro_cloud is not None:
        checks["astro_cloud"] = astro_cloud <= criteria.max_astro_cloud
        if om_cloud is not None:
            row["disagree"] = abs(astro_cloud - om_cloud) > criteria.disagreement_pts
    if om_cloud is not None:
        checks["om_cloud"] = om_cloud <= criteria.max_om_cloud
    if gust is not None:
        checks["gust"] = gust <= criteria.max_gust_kmh
    if spread is not None:
        checks["dew"] = spread >= criteria.min_dew_spread

    row["spread"] = spread
    row["gust"] = gust
    row["astro_cloud"] = astro_cloud
    row["om_cloud"] = om_cloud
    row["checks"] = checks
    row["usable"] = row["dark12"] and checks.get("target", False)
    row["qualifying"] = bool(row["usable"] and all(
        v for k, v in checks.items() if k not in ("dark12", "target")))


def _runs(rows, predicate):
    """Yield lists of consecutive rows where predicate(row) is true."""
    run: list = []
    for row in rows:
        if predicate(row):
            run.append(row)
        elif run:
            yield run
            run = []
    if run:
        yield run


def _best_window(rows, criteria: Criteria) -> dict:
    min_hours = criteria.required_hours
    longest = max(_runs(rows, lambda r: r["usable"]),
                  key=len, default=[])
    qualifying = max(_runs(rows, lambda r: r["qualifying"]),
                     key=len, default=[])

    limiting = _limiting_factors(longest)
    if len(qualifying) >= min_hours:
        verdict = "GO"
    elif len(qualifying) >= 1:
        verdict = "MARGINAL"
    elif len(longest) >= min_hours and len(set(limiting)) == 1:
        verdict = "MARGINAL"
    else:
        verdict = "NO-GO"
    if not longest:
        verdict = "NO-GO"
        limiting = ["no dark window with target above "
                    f"{criteria.min_target_alt:.0f} deg"]

    return {
        "start": longest[0]["local"] if longest else None,
        "end": longest[-1]["local"] if longest else None,
        "hours": len(longest),
        "qualifying_hours": len(qualifying),
        "verdict": verdict,
        "limiting": limiting,
    }


def _limiting_factors(window_rows) -> list[str]:
    factors = []
    for row in window_rows:
        for name, ok in row["checks"].items():
            if not ok and name not in ("dark12", "target"):
                factors.append(name)
    return factors or ["none"]


# --- Rendering -------------------------------------------------------------

def _fmt(value, width=5, prec=0):
    if value is None:
        return "  -- ".rjust(width)
    return f"{value:.{prec}f}".rjust(width)


def _fmt_age(seconds) -> str:
    if seconds is None:
        return "unknown"
    if seconds < 3600:
        return f"{seconds / 60:.0f} min"
    return f"{seconds / 3600:.1f} h"


def _fmt_when(value) -> str:
    """Render a UTC ISO timestamp as local time + UTC."""
    if not value:
        return "n/a"
    try:
        dt = _parse_iso(value).astimezone(LOCAL_TZ)
    except (TypeError, ValueError):
        return "n/a"
    return f"{dt.strftime('%Y-%m-%d %H:%M %Z')} ({_parse_iso(value):%H:%M} UTC)"


def render_night(name, lat, lon, night_date, night: dict, target: str,
                 criteria: Criteria, site_note: str | None = None) -> str:
    lines = [f"\n=== {name} ({lat:.3f}, {lon:.3f})  night {night_date.isoformat()}"
             f"  target={target} ==="]
    if site_note:
        lines.append(f"  note: {site_note}")
    rows = night["rows"]
    has_model2 = any(r.get("om_gust_model") for r in rows)
    tcol = f"{target.capitalize()}Alt"
    header = (f"  {'time':>5} {'dark':>4} {'SunAlt':>7} {tcol:>7} "
              f"{'AScloud':>7} {'OMcloud':>7} {'gust':>5} {'dspread':>7} "
              f"{'ASsee':>5} {'AStransp':>8}")
    if has_model2:
        header += "  m2cloud m2gust"
    header += "  flags"
    lines.append(header)
    for row in rows:
        if not row["dark12"] and row["sun_alt"] > -4:
            # skip plain daylight rows to keep the table compact
            continue
        flags = []
        if row.get("disagree"):
            flags.append("CLOUD-DISAGREE")
        for name_, ok in row["checks"].items():
            if not ok and name_ not in ("dark12", "target"):
                flags.append(f"fail:{name_}")
        a = row.get("astro") or {}
        m2 = row.get("om_gust_model") or {}
        dark = "*" if row["dark18"] else ("+" if row["dark12"] else " ")
        line = (
            f"  {row['local'].strftime('%H:%M'):>5}"
            f" {dark:>4}"
            f" {_fmt(row['sun_alt'], 7, 0)}"
            f" {_fmt(row['target_alt'], 7, 0)}"
            f" {_fmt(row['astro_cloud'], 7, 0)}"
            f" {_fmt(row['om_cloud'], 7, 0)}"
            f" {_fmt(row['gust'], 5, 0)}"
            f" {_fmt(row['spread'], 7, 1)}"
            f" {_fmt(a.get('Seeing'), 5, 0)}"
            f" {_fmt(a.get('Transparency'), 8, 1)}")
        if has_model2:
            line += (f" {_fmt(m2.get('cloud_cover'), 7, 0)}"
                     f" {_fmt(m2.get('wind_gusts_10m'), 6, 0)}")
        line += f"  {' '.join(flags)}"
        lines.append(line)

    w = night["window"]
    lines.append(f"  verdict: {w['verdict']}")
    if w["start"] is not None:
        lines.append(f"  best window: {w['start'].strftime('%H:%M')}-"
                     f"{w['end'].strftime('%H:%M')} "
                     f"({w['hours']} h usable, {w['qualifying_hours']} h qualifying)")
    lines.append(f"  limiting factor(s): {', '.join(sorted(set(w['limiting'])))}")
    return "\n".join(lines)


def render_report(name, lat, lon, nights, target, criteria, meta) -> str:
    out = [f"Calibration-night forecast - {name}"]
    if meta.get("astro_error"):
        out.append(f"  Astrospheric: UNAVAILABLE ({meta['astro_error']})")
    else:
        c = meta.get("credits") or {}
        out.append(
            f"  Astrospheric: cost={c.get('cost')} credits, "
            f"remaining={c.get('remaining')}, model run={c.get('model_time')}")
        out.append(
            f"    served from {'cache' if c.get('cached') else 'network'}; "
            f"age {_fmt_age(c.get('age_s'))}; "
            f"next refresh {_fmt_when(c.get('next_refresh'))}")
    if meta.get("om_error"):
        out.append(f"  Open-Meteo: UNAVAILABLE ({meta['om_error']})")
    else:
        out.append(f"  Open-Meteo: {meta.get('om_model') or 'best_match'}"
                   + (f" (+ {meta['om_model2']} spread)"
                      if meta.get("om_model2") else ""))
    for night_date, night in nights:
        out.append(render_night(name, lat, lon, night_date, night, target,
                                criteria, meta.get("site_note")))
    out.append("")
    out.append("Manual check (Clear Dark Sky, not fetched automatically):")
    out.append(f"  chart: {CDS_CHART_URL}")
    out.append(f"  web:   {ASTRO_WEB_URL}")
    out.append("darkness: * = Sun < -18 deg (astronomical), "
               "+ = Sun < -12 deg (nautical)")
    return "\n".join(out)


def report_to_json(name, lat, lon, nights, target, criteria, meta) -> str:
    blob = {
        "site": {"name": name, "latitude": lat, "longitude": lon},
        "target": target,
        "criteria": dataclasses.asdict(criteria),
        "sources": {
            "astrospheric": meta.get("credits"),
            "astrospheric_error": meta.get("astro_error"),
            "open_meteo_model": meta.get("om_model"),
            "open_meteo_model2": meta.get("om_model2"),
            "open_meteo_error": meta.get("om_error"),
        },
        "links": {"clear_dark_sky": CDS_CHART_URL, "astrospheric": ASTRO_WEB_URL},
        "nights": [],
    }
    for night_date, night in nights:
        rows = []
        for row in night["rows"]:
            a = row.get("astro") or {}
            o = row.get("om") or {}
            rows.append({
                "local": row["local"].strftime("%Y-%m-%dT%H:%M"),
                "utc": row["utc"].strftime("%Y-%m-%dT%H:%M:%SZ"),
                "sun_alt": round(row["sun_alt"], 2),
                "target_alt": round(row["target_alt"], 2),
                "astro": {k: (round(v, 2) if isinstance(v, (int, float)) else v)
                          for k, v in a.items()},
                "open_meteo": o,
                "open_meteo_model2": row.get("om_gust_model") or None,
                "gust_kmh": row.get("gust"),
                "dew_spread_c": (round(row["spread"], 2)
                                 if row["spread"] is not None else None),
                "cloud_disagree": bool(row.get("disagree")),
                "usable": row["usable"],
                "qualifying": row["qualifying"],
            })
        w = night["window"]
        blob["nights"].append({
            "date": night_date.isoformat(),
            "verdict": w["verdict"],
            "best_window": {
                "start": w["start"].strftime("%Y-%m-%dT%H:%M") if w["start"] else None,
                "end": w["end"].strftime("%Y-%m-%dT%H:%M") if w["end"] else None,
                "hours": w["hours"],
                "qualifying_hours": w["qualifying_hours"],
            },
            "limiting": sorted(set(w["limiting"])),
            "hours": rows,
        })
    return json.dumps(blob, indent=2, default=str)


# --- CLI -------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Calibration-night go/no-go forecast (Astrospheric + Open-Meteo).")
    p.add_argument("--site", choices=sorted(SITES), default="balcony",
                   help="named site (default: balcony; override with --lat/--lon)")
    p.add_argument("--lat", type=float, help="latitude (overrides --site)")
    p.add_argument("--lon", type=float, help="longitude (overrides --site)")
    p.add_argument("--nights", type=int, default=3, help="number of nights (default 3)")
    p.add_argument("--target", choices=sorted(TARGETS), default=DEFAULT_TARGET,
                   help="fixed ASCOM target (default sadr = Cygnus)")
    p.add_argument("--model", default=None,
                   help="extra Open-Meteo model for spread (e.g. gem_seamless)")
    p.add_argument("--no-astrospheric", action="store_true",
                   help="skip the Astrospheric call (save credits)")
    p.add_argument("--no-cache", action="store_true", help="ignore the on-disk cache")
    p.add_argument("--refresh", action="store_true",
                   help="force a fresh Astrospheric call "
                        "(still updates the cache)")
    p.add_argument("--model-lag-hours", type=float,
                   default=DEFAULT_MODEL_LAG_HOURS,
                   help="publication lag added to the model-run interval before a "
                        f"cached response is refreshed (default "
                        f"{DEFAULT_MODEL_LAG_HOURS:g})")
    p.add_argument("--cache-dir", default=DEFAULT_CACHE_DIR)
    p.add_argument("--json", action="store_true", help="emit JSON instead of a table")
    p.add_argument("--min-window", type=int, default=60, help="min window minutes")
    p.add_argument("--min-target-alt", type=float, default=30.0)
    p.add_argument("--astro-cloud-max", type=float, default=20.0)
    p.add_argument("--om-cloud-max", type=float, default=30.0)
    p.add_argument("--gust-max", type=float, default=20.0)
    p.add_argument("--dew-spread-min", type=float, default=2.0)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    lat = args.lat if args.lat is not None else SITES[args.site][0]
    lon = args.lon if args.lon is not None else SITES[args.site][1]
    name = "custom" if args.lat is not None or args.lon is not None else args.site

    criteria = Criteria(
        min_window_min=args.min_window,
        min_target_alt=args.min_target_alt,
        max_astro_cloud=args.astro_cloud_max,
        max_om_cloud=args.om_cloud_max,
        max_gust_kmh=args.gust_max,
        min_dew_spread=args.dew_spread_min,
    )

    meta: dict = {"site_note": None}
    if name == "balcony":
        meta["site_note"] = ("8th-floor balcony: real wind gusts are likely higher "
                             "than the model gusts shown")

    astro_rows: list = []
    if not args.no_astrospheric:
        try:
            key = get_api_key()
            payload = fetch_astrospheric(
                lat, lon, key, cache_dir=args.cache_dir,
                model_lag_hours=args.model_lag_hours,
                use_cache=not args.no_cache, refresh=args.refresh,
                forecast_length=args.nights * 24)
            astro_rows = parse_astrospheric(payload)
            meta["credits"] = astro_credits(payload)
        except AstrosphericError as exc:
            meta["astro_error"] = str(exc)
            meta["credits"] = _empty_credits()
    else:
        meta["credits"] = _empty_credits()

    om_rows: dict = {}
    om_gust_rows: dict = {}
    try:
        om_payload = fetch_open_meteo(lat, lon, forecast_days=args.nights + 1)
        om_rows = parse_open_meteo(om_payload)
        meta["om_model"] = None
        if args.model:
            om2 = parse_open_meteo(
                fetch_open_meteo(lat, lon, forecast_days=args.nights + 1,
                                 model=args.model), model=args.model)
            om_gust_rows = om2
            meta["om_model2"] = args.model
    except AstrosphericError as exc:
        meta["om_error"] = str(exc)

    today = _dt.datetime.now(LOCAL_TZ).date()
    nights = []
    for i in range(args.nights):
        night_date = today + _dt.timedelta(days=i)
        hours = night_hours(night_date)
        nights.append((night_date,
                       build_night(hours, lat, lon, args.target, astro_rows,
                                   om_rows, om_gust_rows, criteria)))

    if args.json:
        print(report_to_json(name, lat, lon, nights, args.target, criteria, meta))
    else:
        print(render_report(name, lat, lon, nights, args.target, criteria, meta))
    return 0


if __name__ == "__main__":
    sys.exit(main())
