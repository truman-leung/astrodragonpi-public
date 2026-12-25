"""Print the state of the cached offline Earth-rotation (IERS) table, one line.

The toolkit (``tracking_platesolve._astropy``) solves with ``iers.conf.auto_download = False``, so
UT1 comes from the cached ``astropy-iers-data`` table. Since 2026-10-26 it also sets
``iers.conf.auto_max_age = None``: predictions past the table's last measured day are accepted (UT1
prediction drift is milliseconds, ~0.01-0.1 arcsec, far below the ~1 arcmin noise of these
measurements). Offline solving therefore has no hard deadline any more; the table age is
informational, and every solve records it (``ut1_basis`` / ``reading["ut1"]``).

Output (space-separated fields):
  ``<astropy-iers-data version> stale-ok <last measured date> <age days>``  toolkit with auto_max_age None
  ``<version> until|expired <date>``                                       older toolkit: 30-day deadline

The probe imports the synced toolkit and calls its own ``_astropy()``, so it reports the
configuration the plate solvers actually use. If the toolkit cannot be imported (not synced yet) it
falls back to astropy's default 30-day rule. Used by dragon-preflight (offline) and dragon-refresh.
"""
import os
import sys
from pathlib import Path

DEFAULT_ANALYSIS = "/home/astronaut/astrodragonpi-toolkit/current/stars/2026-10-06/analysis"


def toolkit():
    """Import tracking_platesolve from ADP_ANALYSIS (else the default Pi toolkit path)."""
    for candidate in (os.environ.get("ADP_ANALYSIS"), DEFAULT_ANALYSIS):
        if candidate and Path(candidate).is_dir():
            if candidate not in sys.path:
                sys.path.insert(0, candidate)
            import tracking_platesolve as tp
            return tp
    raise ImportError("no analysis directory (set ADP_ANALYSIS to the synced toolkit)")


def stale_ok(tp):
    """The stale-ok line, or None when the toolkit still enforces a 30-day deadline."""
    ns = tp._astropy()  # applies the toolkit's iers.conf (auto_download False, auto_max_age None)
    if ns["iers"].conf.auto_max_age is not None:
        return None
    basis = tp.ut1_basis(ns["Time"].now().unix)
    version = basis["iers_data_version"] or "unknown"
    return (f"{version} stale-ok {basis['iers_last_measured_utc'][:10]} "
            f"{basis['prediction_age_days']:.0f}")


def deadline():
    """The pre-2026-10-26 astropy rule: auto_max_age days past the last measured day."""
    from astropy.time import Time
    from astropy.utils import iers

    import astropy_iers_data

    iers.conf.auto_download = False
    last_measured_mjd = iers.IERS_Auto.open().meta["predictive_mjd"]
    expiry = Time(last_measured_mjd + float(iers.conf.auto_max_age), format="mjd")
    state = "expired" if Time.now() > expiry else "until"
    return f"{astropy_iers_data.__version__} {state} {expiry.iso[:10]}"


def main():
    try:
        line = stale_ok(toolkit())
    except Exception:  # toolkit not synced, or its import/apply failed: use the astropy default
        line = None
    print(line or deadline())


if __name__ == "__main__":
    main()
