"""Shared bounded-work line fits; no image, controller or dated-session assumptions.

Theil--Sen medians are channelwise, but every channel uses the same time pairs.
Intercepts refer to the first supplied time, not epoch zero. Dense inputs use a
fixed stratification of the full upper-triangle pair ranks, never an N by N
array; this is an approximation to the exact pair median, not a new OLS fit.
"""

from numbers import Integral

import numpy as np


def robust_line(t, values, max_pairs=32768):
    """Fit finite strictly increasing times and N x D (or N) observations.

    At most ``max_pairs`` pair slopes per channel are computed. Exact fits use
    every i<j pair. Otherwise evenly stratified pair ranks include both ends of
    the triangle and cover short and long time separations deterministically.
    Working storage is O(N*D + max_pairs*D), not O(N**2). Returned intercepts
    satisfy ``prediction = intercepts + (t-time_origin)*slopes``.
    """
    if isinstance(max_pairs, bool) or not isinstance(max_pairs, Integral) or max_pairs < 2:
        raise ValueError("max_pairs must be an integer of at least 2")
    times = np.asarray(t, dtype=np.float64)
    data = np.asarray(values, dtype=np.float64)
    if data.ndim == 1:
        data = data[:, None]
    if (times.ndim != 1 or data.ndim != 2 or len(times) != len(data)
            or len(times) < 2 or data.shape[1] < 1):
        raise ValueError("line fits require at least two times and matching N x D values")
    if not np.isfinite(times).all() or not np.isfinite(data).all():
        raise ValueError("line-fit times and values must be finite")
    if not np.isfinite(float(times[-1]) - float(times[0])):
        raise ValueError("line-fit time span exceeds finite numerical range")
    if np.any(np.diff(times) <= 0):
        raise ValueError("line-fit times must be strictly increasing")
    n = len(times)
    total_pairs = n * (n - 1) // 2
    count = min(total_pairs, int(max_pairs))
    if count == total_pairs:
        ranks = np.arange(count, dtype=np.int64)
        estimator = "exact_theil_sen"
    else:
        # Integer ranks avoid rounded duplicate pairs and random-state coupling.
        ranks = np.fromiter((k * (total_pairs - 1) // (count - 1)
                             for k in range(count)), dtype=np.int64, count=count)
        estimator = "bounded_pair_theil_sen"
    rows = np.arange(n, dtype=np.int64)
    row_starts = rows * (2 * n - rows - 1) // 2
    i = np.searchsorted(row_starts, ranks, side="right") - 1
    j = i + 1 + ranks - row_starts[i]
    origin = float(times[0])
    relative = times - origin
    pair_slopes = (data[j] - data[i]) / (relative[j] - relative[i])[:, None]
    slopes = np.median(pair_slopes, axis=0)
    intercepts = np.median(data - relative[:, None] * slopes, axis=0)
    residuals = data - (intercepts + relative[:, None] * slopes)
    if not np.isfinite(slopes).all() or not np.isfinite(residuals).all():
        raise ValueError("line fit overflowed finite numerical range")
    return {"slopes": slopes.tolist(), "intercepts": intercepts.tolist(),
            "residuals": residuals, "estimator": estimator,
            "pair_count": count, "possible_pair_count": total_pairs,
            "time_origin": origin,
            "pair_strategy": "all_pairs" if count == total_pairs else "stratified_upper_triangle_ranks"}
