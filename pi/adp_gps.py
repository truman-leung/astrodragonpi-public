#!/usr/bin/env python3
"""adp_gps -- GPS fix (gpsd) and the night site for the ADP app (phase-2 hardware, G72).

Wave-3 feature module for adp_app. ``register(app)`` wires:

    GET  /api/gps    -- the current gpsd reading (a fresh, bounded read; 200 always)
    POST /api/site   -- {"source": "gps"} stores the current 3D fix as the night's site;
                        {"source": "default"} clears it. 409 ``no_gps_fix`` without a 3D fix.

and the status providers ``gps`` and ``site``.

The gpsd client is stdlib only: a socket to ``ADP_GPSD_HOST``:``ADP_GPSD_PORT`` (default
127.0.0.1:2947, gpsd runs with ``GPSD_OPTIONS="-n"`` on the Pi), ``?WATCH={"enable":true,
"json":true}``, then newline-delimited JSON read for a bounded time (TPV for the fix, SKY for the
satellites).  Every read runs in the app's ``BackgroundProbe``, never on the ``/api/status``
request path, so a dead or silent gpsd costs at most one probe thread and never a stalled status
(the H12 pattern).  ``/api/gps`` starts a read when none is running and waits at most
``GPS_FRESH_WAIT_S`` for it.

``status.gps`` / ``GET /api/gps``::

    {"state": "absent"|"no_fix"|"2d"|"3d",
     "lat": 46.123456|null, "lon": -74.901234|null, "height_m": 250.0|null,
     "satellites_used": 7|null, "satellites_seen": 12|null,
     "age_s": 3.2|null,                       # seconds since this reading was taken
     "detail": "GPS 3D fix (7 satellites used)"}

``absent`` = gpsd is not answering (or answered but sent nothing), ``no_fix`` = gpsd answers with
no fix (TPV mode 0/1), ``2d`` = a 2D fix (lat/lon, no height), ``3d`` = a 3D fix (the same test as
``dragon-gps``: TPV ``mode==3`` with numeric ``lat``/``lon``; height from ``altMSL`` else ``alt``).
The first status before any read says "gpsd has not been read yet".

The night site is one record in the app's ``state.json`` (``night_site``)::

    {"source": "gps", "auto": false, "lat": 46.12, "lon": -74.9, "height_m": 250.0,
     "set_at": "2026-11-17T02:40:12Z", "boot_id": "<this boot>"}
    {"source": "default", "set_at": "2026-11-17T02:41:00Z", "boot_id": "<this boot>"}

``status.site``::

    {"source": "default", "auto": false, "lat": 45.394, "lon": -75.715, "height_m": 100.0,
     "set_at": null}
    {"source": "gps", "auto": true, "lat": 46.12, "lon": -74.9, "height_m": 250.0,
     "set_at": "2026-11-17T02:40:12Z"}

``default`` carries the balcony site the toolkit's ``SITE_DEFAULTS`` uses (no ``--site-*`` flags
are sent; the toolkit default applies).

**Automatic adoption (owner request, 2026-11-17).**  When no site was chosen this boot -- no stored
record whose ``boot_id`` is the current boot -- the first *good* fix a background read sees is
adopted once: ``source:"gps"``, ``auto:true``, an ``info`` alert "site set from GPS: <lat> <lon>,
<height> m" (the Align row's formatting) and one log line, all on the ``BackgroundProbe`` thread
(no request needed).  A good fix is ``state == "3d"`` with ``satellites_used >= 4``, finite
``lat``/``lon``, not exactly (0, 0), ``|lat| <= 90`` (and ``|lon| <= 180``), and a height, when
present, between -500 and 9000 m.  Adoption happens **once** per boot: later readings never move
the site (a stable site for the night; a lost fix keeps it).  "Use current location" overwrites it
with a fresh manual fix (``auto:false``); "Use default" stores an explicit ``source:"default"``
record for this boot, which turns automatic adoption off for the rest of the boot.  A record from
an earlier boot is **stale**: it is neither reported nor used (the rig may be somewhere else), and
a fresh boot adopts again -- exactly like ``preflight_last``.  The CLI wrappers are unchanged: they
pass ``--site-gps`` only when asked (the V7/V18 regression replays depend on the toolkit default).

Job integration: ``night_site_params(app, params, height=...)`` fills a job's params with the
night site's ``site_lat``/``site_lon`` (and ``site_height`` when ``height``) unless the request
gave explicit ``site_lat``/``site_lon`` -- ``adp_align`` applies it to every slew/watch/align
(timelapse) job it starts.  ``height=False`` is the watch path, which passes no height today; when
a stored fix has no height (rare) the height-taking kinds fall back to the toolkit default rather
than pass a partial ``--site-*`` set the tools refuse.  Where am I takes no site (its tools have
no ``--site-*`` flags), so nothing is injected there.
"""
from __future__ import annotations

import json
import logging
import math
import os
import socket
import time
from xml.sax.saxutils import quoteattr

import adp_indi
from adp_app import ApiError, BackgroundProbe, utc_iso

LOG = logging.getLogger("adp_app.gps")

GPS_STATE_KEY = "night_site"          # the app's state.json record (see the module docstring)
GPSD_HOST_DEFAULT = "127.0.0.1"
GPSD_PORT_DEFAULT = 2947
GPS_READ_S = 2.0                      # one bounded gpsd read (connect timeout <= 1 s)
GPS_FRESH_WAIT_S = 3.0                # GET /api/gps waits at most this long for a fresh read
GPS_INTERVAL_S = 5.0                  # a status build starts a read when the last is older
BALCONY_SITE = {"lat": 45.394, "lon": -75.715, "height_m": 100.0}   # toolkit SITE_DEFAULTS
AUTO_MIN_SATELLITES = 4               # automatic adoption needs a real fix, not a lucky one
AUTO_HEIGHT_RANGE = (-500.0, 9000.0)  # metres; a fix outside this is junk, not a site
SITE_ALERT_KIND = "site"              # the alert kind automatic adoption raises (level info)
GEOGRAPHIC_PROP = "GEOGRAPHIC_COORD"  # INDI mount site: LAT (signed), LONG (0-360 east), ELEV
SITE_MATCH_DEG = 0.01                 # "the mount already has it" tolerance (V17's 0.01 deg)
PUSH_TIMEOUT_S = 5.0                  # one INDI connect + read + write + readback budget
PUSH_STATE_KEY = "night_site_push"    # state.json: the last push result (status.site)


def gpsd_target() -> tuple[str, int]:
    """(host, port) from ``ADP_GPSD_HOST``/``ADP_GPSD_PORT``, with the Pi defaults."""
    host = (os.environ.get("ADP_GPSD_HOST") or "").strip() or GPSD_HOST_DEFAULT
    raw = (os.environ.get("ADP_GPSD_PORT") or "").strip()
    try:
        port = int(raw)
    except ValueError:
        port = GPSD_PORT_DEFAULT
    return host, port if 0 < port < 65536 else GPSD_PORT_DEFAULT


def _json_object(line: bytes):
    try:
        value = json.loads(line.decode("utf-8", "replace"))
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def read_gpsd(host: str, port: int, *, read_s: float = GPS_READ_S):
    """One bounded gpsd read: ``(tpv, sky, error)``; never raises.

    ``error`` is None when gpsd sent something, else a short reason ("not answering" when the
    connection failed, "not sending data" when it connected but stayed silent).  Stops as soon as
    both a TPV and a SKY have arrived, or when ``read_s`` passes.
    """
    deadline = time.monotonic() + max(0.05, float(read_s))
    try:
        sock = socket.create_connection((host, port), timeout=min(1.0, max(0.05, float(read_s))))
    except OSError:
        return None, None, "not answering"
    tpv = sky = None
    buf = b""
    try:
        with sock:
            sock.sendall(b'?WATCH={"enable":true,"json":true}\n')
            sock.settimeout(0.25)
            while time.monotonic() < deadline and (tpv is None or sky is None):
                try:
                    chunk = sock.recv(65536)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    obj = _json_object(line)
                    if obj is None:
                        continue
                    if obj.get("class") == "TPV":
                        tpv = obj
                    elif obj.get("class") == "SKY":
                        sky = obj
    except OSError:
        pass
    if tpv is None and sky is None:
        return None, None, "not sending data"
    return tpv, sky, None


def _float(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _int(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def _satellites(sky):
    """(used, seen) from a SKY object: the satellites list when present, else uSat/nSat."""
    used = seen = None
    if isinstance(sky, dict):
        sats = sky.get("satellites")
        if isinstance(sats, list):
            seen = len(sats)
            used = sum(1 for sat in sats if isinstance(sat, dict) and sat.get("used"))
        if used is None:
            used = _int(sky.get("uSat"))
        if seen is None:
            seen = _int(sky.get("nSat"))
    return used, seen


def reading(tpv, sky, error, *, host: str, port: int) -> dict:
    """The ``status.gps`` object for one gpsd read (the state test mirrors dragon-gps)."""
    used, seen = _satellites(sky)
    out = {"state": "absent", "lat": None, "lon": None, "height_m": None,
           "satellites_used": used, "satellites_seen": seen, "detail": ""}
    if error is not None or (tpv is None and sky is None):
        out["detail"] = f"gpsd is {error or 'not answering'} on {host}:{port}"
        return out
    mode = _int(tpv.get("mode")) if isinstance(tpv, dict) else None
    lat = _float(tpv.get("lat")) if isinstance(tpv, dict) else None
    lon = _float(tpv.get("lon")) if isinstance(tpv, dict) else None
    count = used if used is not None else seen
    kind = "used" if used is not None else "seen"
    if mode is not None and mode >= 3 and lat is not None and lon is not None:
        height = _float(tpv.get("altMSL"))
        if height is None:
            height = _float(tpv.get("alt"))
        out.update(state="3d", lat=lat, lon=lon, height_m=height)
        out["detail"] = (f"GPS 3D fix ({used} satellites used)" if used is not None
                         else "GPS 3D fix")
    elif mode is not None and mode >= 2 and lat is not None and lon is not None:
        out.update(state="2d", lat=lat, lon=lon)
        out["detail"] = ("GPS 2D fix: needs open sky for a 3D fix" if count is None else
                         f"GPS 2D fix ({count} satellites {kind}): needs open sky for a 3D fix")
    else:
        out["state"] = "no_fix"
        out["detail"] = ("No GPS fix yet: needs open sky" if count is None else
                         f"No GPS fix yet ({count} satellites {kind}): needs open sky")
    return out


class GpsReader:
    """gpsd reads in a ``BackgroundProbe`` (never on the request path)."""

    def __init__(self, app):
        self.app = app
        self._probe = BackgroundProbe("gps", self._read)

    def _read(self) -> dict:
        host, port = gpsd_target()
        tpv, sky, error = read_gpsd(host, port)
        value = reading(tpv, sky, error, host=host, port=port)
        maybe_adopt(self.app, value)   # owner request: adopt the first good fix of the boot, once
        return value

    def status(self) -> dict:
        """The cached reading; refreshes in the background when due. Never blocks."""
        self._probe.refresh(max_age_s=GPS_INTERVAL_S, wait_s=0.0)
        return self._snapshot()

    def fresh(self) -> dict:
        """A fresh read for ``GET /api/gps``: waits up to ``GPS_FRESH_WAIT_S`` for the probe."""
        self._probe.refresh(force=True, wait_s=0.0)
        deadline = time.monotonic() + GPS_FRESH_WAIT_S
        while True:
            _value, _age, running = self._probe.snapshot()
            if running is None or time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        return self._snapshot()

    def _snapshot(self) -> dict:
        value, age, _running = self._probe.snapshot()
        out = dict(value) if isinstance(value, dict) else {
            "state": "absent", "lat": None, "lon": None, "height_m": None,
            "satellites_used": None, "satellites_seen": None,
            "detail": "gpsd has not been read yet"}
        out["age_s"] = None if age is None else round(age, 1)
        return out


def manager(app) -> "GpsReader | None":
    """The reader registered by ``register(app)`` (None when the module was skipped)."""
    return getattr(app, "gps", None)


def site_choice(app) -> dict | None:
    """The site record chosen THIS boot (any source), or None when nothing was chosen yet.

    The explicit ``source:"default"`` record matters as much as a GPS one: it is how "Use default"
    turns automatic adoption off for the rest of the boot.  A record from an earlier boot is stale
    (the rig may have moved) and does not count.
    """
    record = app.state.get(GPS_STATE_KEY)
    if not isinstance(record, dict):
        return None
    boot = app.clock.boot_id()
    if not boot or record.get("boot_id") != boot:
        return None
    return record


def night_site(app) -> dict | None:
    """The stored GPS night site for THIS boot, or None (default, unchosen, or a stale boot)."""
    record = site_choice(app)
    if record is None or record.get("source") != "gps":
        return None
    return record


def _finite(value):
    """A finite float, or None (bools and non-numbers are not coordinates)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _prop_number(value):
    """A finite float from an INDI property value (``adp_indi`` stores the strings) or a number."""
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    return _finite(value)


def good_fix(reading: dict) -> bool:
    """True for a fix worth adopting automatically (the module docstring has the exact rules)."""
    if not isinstance(reading, dict) or reading.get("state") != "3d":
        return False
    used = reading.get("satellites_used")
    if isinstance(used, bool) or not isinstance(used, (int, float)) \
            or used < AUTO_MIN_SATELLITES:
        return False
    lat, lon = _finite(reading.get("lat")), _finite(reading.get("lon"))
    if lat is None or lon is None or (lat == 0.0 and lon == 0.0):
        return False
    if abs(lat) > 90.0 or abs(lon) > 180.0:
        return False
    height = reading.get("height_m")
    if height is not None:
        height = _finite(height)
        if height is None or not AUTO_HEIGHT_RANGE[0] <= height <= AUTO_HEIGHT_RANGE[1]:
            return False
    return True


def _lat_text(lat: float) -> str:
    return f"{abs(lat):.2f}° {'N' if lat >= 0 else 'S'}"


def _lon_text(lon: float) -> str:
    return f"{abs(lon):.2f}° {'E' if lon >= 0 else 'W'}"


def site_usable(record: dict | None) -> bool:
    """True when a stored GPS site is worth pushing to the mount (never (0,0) or junk)."""
    if not isinstance(record, dict) or record.get("source") != "gps":
        return False
    lat, lon = _finite(record.get("lat")), _finite(record.get("lon"))
    if lat is None or lon is None or (lat == 0.0 and lon == 0.0):
        return False
    if abs(lat) > 90.0 or abs(lon) > 180.0:
        return False
    height = record.get("height_m")
    if height is not None:
        height = _finite(height)
        if height is None or not AUTO_HEIGHT_RANGE[0] <= height <= AUTO_HEIGHT_RANGE[1]:
            return False
    return True


def east_longitude(lon: float) -> float:
    """INDI's ``GEOGRAPHIC_COORD.LONG`` is 0-360 east: a negative degree becomes 180-360."""
    return lon % 360.0


def _close_deg(a, b) -> bool:
    return a is not None and b is not None and abs(a - b) <= SITE_MATCH_DEG


def _close_lon(a, b) -> bool:
    """Longitudes equal within SITE_MATCH_DEG, in either form: INDI's 0-360 east or signed.

    Review 2026-11-18 F5: the E4 reads ``GEOGRAPHIC_COORD.LONG`` -75.72 (signed, as KStars pushes
    it; measured 2026-11-19) while the app writes 0-360 east (284.28): the same place."""
    if a is None or b is None:
        return False
    return abs(((float(a) - float(b) + 180.0) % 360.0) - 180.0) <= SITE_MATCH_DEG


def mount_match(app) -> bool | None:
    """True when the mount's cached site matches the night site; None when there is no site/prop."""
    record = night_site(app)
    if record is None or not site_usable(record):
        return None
    monitor = getattr(app, "indi", None)
    # the cache, never prop(): this runs inside GET /api/status and must not wait for INDI
    values = (monitor.site_coord() if monitor is not None else None) or {}
    lat, lon = _prop_number(values.get("LAT")), _prop_number(values.get("LONG"))
    if lat is None or lon is None:
        return None
    return (_close_deg(lat, float(record["lat"]))
            and _close_lon(lon, east_longitude(float(record["lon"]))))


def push_mount_site(app) -> dict | None:
    """Write the night site into the mount's INDI ``GEOGRAPHIC_COORD`` when the mount is reachable.

    Best effort and never raises: the callers are the probe thread (after an automatic adoption),
    the Align row's ``POST /api/site`` and ``adp_ekos``/``adp_mount`` after Start Ekos / Restart
    KStars / Reconnect mount.  **KStars' own location is not pushed**: the app's D-Bus path is a
    ``dbus-send`` wrapper with no introspection to check ``setGPSLocation`` against, so the promise
    the code can keep is the mount readback (V17's INDI "Site Management", which is what OnStep
    uses).  Returns ``{"pushed", "match", "detail"}``, or None when there is no usable GPS site;
    the result is remembered in ``state.json`` and surfaces as ``status.site.pushed_at`` /
    ``mount_match``.
    """
    record = night_site(app)
    if record is None or not site_usable(record):
        return None
    result = {"pushed": False, "match": None, "detail": None}
    try:
        monitor = getattr(app, "indi", None)
        view = monitor.mount_view() if monitor is not None else None
        if view is not None and not view.get("reachable"):
            result["detail"] = "the mount is not reachable: site not pushed"
            result["match"] = mount_match(app)
        else:
            _write_mount_site(app, record, result)
    except Exception as exc:                    # a push must never break its caller
        LOG.error("site push failed: %s", exc)
        result["detail"] = f"site push failed: {exc}"
        try:
            result["match"] = mount_match(app)
        except Exception:
            pass
    try:
        app.state.set(PUSH_STATE_KEY, {"pushed_at": utc_iso(), "pushed": result["pushed"],
                                       "match": result["match"], "detail": result["detail"]})
    except Exception as exc:
        LOG.error("cannot store the site push result: %s", exc)
    return result


def _write_mount_site(app, record: dict, result: dict) -> None:
    """The INDI half of :func:`push_mount_site`: read, write when it differs, read back."""
    device = str(getattr(app.config, "mount_device", "") or "LX200 OnStep")
    site_lat = float(record["lat"])
    site_lon = east_longitude(float(record["lon"]))
    height = record.get("height_m")
    elevation = float(height) if height is not None else 0.0
    client = None
    try:
        client = adp_indi.IndiClient(app.config.indi_host, app.config.indi_port,
                                     timeout=PUSH_TIMEOUT_S)
        client.send(f"<getProperties version='1.7' device={quoteattr(device)}/>")
        client.wait_until(lambda: client.prop(device, GEOGRAPHIC_PROP) is not None,
                          PUSH_TIMEOUT_S, f"{device} {GEOGRAPHIC_PROP}")

        def current():
            values = (client.prop(device, GEOGRAPHIC_PROP) or {}).get("values") or {}
            return (_prop_number(values.get("LAT")), _prop_number(values.get("LONG")))

        lat, lon = current()
        if _close_deg(lat, site_lat) and _close_lon(lon, site_lon):
            result.update(match=True, detail="the mount already has the site")
            return
        before = client.updates(device, GEOGRAPHIC_PROP)
        client.new_vector(device, GEOGRAPHIC_PROP, "Number",
                          {"LAT": f"{site_lat:g}", "LONG": f"{site_lon:g}", "ELEV": f"{elevation:g}"})

        def confirmed() -> bool:
            lat_now, lon_now = current()
            return (client.updates(device, GEOGRAPHIC_PROP) > before
                    and _close_deg(lat_now, site_lat) and _close_lon(lon_now, site_lon))

        client.wait_until(confirmed, PUSH_TIMEOUT_S, "the mount to confirm the site")
        result.update(pushed=True, match=True, detail="mount site set from GPS")
        LOG.info("mount site set: %s %.5f %.5f %.0f m", device, site_lat, site_lon, elevation)
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def maybe_adopt(app, reading: dict) -> dict | None:
    """Adopt the first good fix of the boot, once (called on the probe thread; None otherwise).

    Runs on every gpsd read; after the first adoption (or any explicit choice this boot) it is a
    no-op, so the site does not move with the fix.  Raises the one ``info`` alert.
    """
    if site_choice(app) is not None or not good_fix(reading):
        return None
    record = {"source": "gps", "auto": True, "lat": float(reading["lat"]),
              "lon": float(reading["lon"]), "height_m": reading.get("height_m"),
              "set_at": utc_iso(), "boot_id": app.clock.boot_id()}
    app.state.set(GPS_STATE_KEY, record)
    message = f"site set from GPS: {_lat_text(record['lat'])}, {_lon_text(record['lon'])}"
    if record["height_m"] is not None:
        message += f", {round(float(record['height_m']))} m"
    LOG.info("%s (auto)", message)
    app.alert(SITE_ALERT_KIND, message, "info")
    push_mount_site(app)          # the mount (and OnStep's Site Management) follows the site
    return record


def site_status(app) -> dict:
    """``status.site``: the chosen night site, else the balcony default the toolkit uses.

    ``pushed_at``/``mount_match`` report the last mount push (see :func:`push_mount_site`);
    ``mount_match`` is read live from the monitor's cached ``GEOGRAPHIC_COORD``.
    """
    record = site_choice(app)
    if record is None or record.get("source") != "gps":
        out = {"source": "default", "auto": False, "lat": BALCONY_SITE["lat"],
               "lon": BALCONY_SITE["lon"], "height_m": BALCONY_SITE["height_m"], "set_at": None}
    else:
        out = {"source": "gps", "auto": bool(record.get("auto")), "lat": record.get("lat"),
               "lon": record.get("lon"), "height_m": record.get("height_m"),
               "set_at": record.get("set_at")}
    pushed = app.state.get(PUSH_STATE_KEY)
    out["pushed_at"] = pushed.get("pushed_at") if isinstance(pushed, dict) else None
    try:
        out["mount_match"] = mount_match(app)
    except Exception:                       # a status provider must never raise
        out["mount_match"] = None
    return out


def set_site(app, source: str, *, reading: dict | None = None) -> dict:
    """Store the night site; 409 ``no_gps_fix`` without a current 3D fix.

    ``gps`` (the Align row's "Use current location") stores a manual fix (``auto:false``) and
    overwrites an auto-adopted one.  ``default`` (the "Use default" button) stores an explicit
    ``source:"default"`` record for this boot -- which is exactly what turns automatic adoption
    off for the rest of the boot -- and answers the balcony site.
    """
    if source == "default":
        app.state.set(GPS_STATE_KEY, {"source": "default", "set_at": utc_iso(),
                                      "boot_id": app.clock.boot_id()})
        return site_status(app)
    if source != "gps":
        raise ApiError(400, "bad_request", 'source must be "gps" or "default"')
    if reading is None:
        instance = manager(app)
        reading = instance.fresh() if instance is not None else {}
    if reading.get("state") != "3d" or reading.get("lat") is None or reading.get("lon") is None:
        raise ApiError(409, "no_gps_fix",
                       reading.get("detail") or "No GPS 3D fix yet: needs open sky")
    app.state.set(GPS_STATE_KEY, {
        "source": "gps", "auto": False, "lat": reading["lat"], "lon": reading["lon"],
        "height_m": reading.get("height_m"), "set_at": utc_iso(),
        "boot_id": app.clock.boot_id()})
    LOG.info("night site set from GPS: %.5f %.5f %.1f m",
             reading["lat"], reading["lon"], reading.get("height_m") or 0.0)
    push_mount_site(app)          # "Use current location": the mount follows immediately
    return site_status(app)


def night_site_params(app, params: dict, *, height: bool = True) -> dict:
    """A copy of a job's params with the night site filled in (explicit ``site_*`` always win).

    ``height=False`` (the watch path) never adds ``site_height``.  With ``height=True`` and a
    stored fix that has no height, nothing is added at all: the tools refuse a partial
    ``--site-lat/--site-lon`` set, so the toolkit default applies instead.
    """
    if not isinstance(params, dict):
        return params
    if params.get("site_lat") is not None or params.get("site_lon") is not None:
        return params
    record = night_site(app)
    if record is None:
        return params
    lat, lon = record.get("lat"), record.get("lon")
    if not isinstance(lat, (int, float)) or isinstance(lat, bool) \
            or not isinstance(lon, (int, float)) or isinstance(lon, bool):
        return params
    if height and not isinstance(record.get("height_m"), (int, float)):
        return params
    out = dict(params)
    out["site_lat"] = float(lat)
    out["site_lon"] = float(lon)
    if height:
        out["site_height"] = float(record["height_m"])
    return out


def register(app) -> None:
    """Wire the GPS endpoints and status providers into the app core."""
    instance = GpsReader(app)
    app.gps = instance

    def site_handler(request):
        payload = request.json if isinstance(request.json, dict) else {}
        return {"site": set_site(app, payload.get("source"))}

    app.route("GET", "/api/gps", lambda request: instance.fresh(), gate=False)
    # gate=False: choosing a site is a preference, not an operation -- the Site row is usable
    # before the clock sync (the stored set_at stamp is cosmetic; staleness is boot-based).
    app.route("POST", "/api/site", site_handler, gate=False)
    app.status_provider("gps", instance.status)
    app.status_provider("site", lambda: site_status(app))
    host, port = gpsd_target()
    LOG.info("adp_gps registered (gpsd %s:%d)", host, port)
