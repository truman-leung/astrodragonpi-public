"""Conditional pixel-integrated elliptical-Gaussian source measurement.

This is an alternative to, not a replacement for, the historical positive-flux
moment centroid. Clipped values are censored lower bounds, NOT measured core
intensities. Unsaturated wings must independently identify the complete model.
A background plane and an unconstrained elliptical covariance are fitted jointly.
Model misspecification, blends, missing wings and rank-deficient fits are explicit
failures, with the candidate solution retained for diagnosis. Gaussian widths of
a clipped or trailed profile are NOT optical resolution or an exposure-blur test.

SciPy is imported only inside fit_psf. QUICK/moment capture measurement does not
import it. All returned values are JSON-safe; no image or historical file is read
or written here. Noise units are the supplied image units, not assumed electrons.
"""
from __future__ import annotations

import math

import numpy as np


PSF_VERSION = "pixel-integrated-elliptical-gaussian-v1"
_PARAMETER_NAMES = (
    "log_amplitude", "x_offset_px", "y_offset_px", "log_sigma_x_px",
    "log_sigma_y_px", "atanh_correlation", "background", "background_x", "background_y",
)
# Three-point Gauss-Legendre quadrature on each unit pixel. It avoids treating
# pixel-centre samples as exact pixel integrals, including mildly undersampled PSFs.
_QUADRATURE = ((-math.sqrt(3 / 5) / 2, 5 / 18), (0.0, 4 / 9),
               (math.sqrt(3 / 5) / 2, 5 / 18))
_PREREQUISITES = [
    "one adequately described isolated elliptical-Gaussian profile in the seeded aperture",
    "finite unsaturated background and informative wings on both sides of both image axes",
    "known saturation ceiling in the same scaled units as the pixels",
    "full-rank interior nonlinear solution and an adequate spatial residual pattern",
]
_LIMITATIONS = [
    "a conditional image-profile centre, not proof of astrophysical source identity",
    "unresolved symmetric blends can remain indistinguishable from a single broader profile",
    "Gaussian profile mismatch, diffraction structure, colour mosaics and within-exposure motion can invalidate the fit",
    "covariance is local statistical uncertainty conditional on the profile and independent-pixel noise model; it excludes centroid-method and registration systematics",
    "profile widths, especially clipped widths, are not optical resolution or inferred exposure blur",
]


def _base(reason=""):
    return dict(status="unavailable", reason=reason, method=PSF_VERSION,
                model="pixel_integrated_elliptical_gaussian_with_background_plane",
                settings=dict(quadrature_points_per_axis=3, maximum_evaluations=180,
                    minimum_background_pixels=50, maximum_background_fit_pixels=512,
                    background_annulus_aperture_factors=[1.375, 1.875],
                    minimum_informative_wing_pixels=24, minimum_wing_quadrant_pixels=3,
                    minimum_occupied_wing_sectors=6, minimum_pixels_per_occupied_sector=2,
                    informative_wing_snr=5., minimum_sigma_px=.45,
                    maximum_sigma_aperture_fraction=.5, maximum_absolute_profile_correlation=.97,
                    maximum_scaled_jacobian_condition=1e7, relative_jacobian_rank_tolerance=1e-8,
                    residual_lobe_pixel_threshold=4., residual_lobe_minimum_pixels=3,
                    residual_lobe_minimum_significance=8., residual_block_side_px=4,
                    residual_block_failure_significance=8., residual_block_strong_significance=5.,
                    maximum_strong_residual_blocks=2, covariance_neighbor_correlation_limit=.2,
                    coherent_overdispersion_noise_factor=3., coherent_overdispersion_correlation=.55,
                    foreground_variance_minimum_pixels=64, foreground_variance_log_MAD_sigma_factor=3.,
                    foreground_variance_minimum_ratio=1.15,
                    saturation_lower_bound_noise_factor=5., saturation_lower_bound_maximum_failure_fraction=.02),
                prerequisites=list(_PREREQUISITES), limitations=list(_LIMITATIONS),
                x=None, y=None, centroid_covariance=None,
                covariance_status="unavailable", flags=[], adequacy={},
                parameters=None, saturated_pixel_count=0, wing_pixel_count=0)


def _model(p, x, y, radius, *, jacobian=False):
    """Evaluate the integral and its analytic nine-parameter Jacobian."""
    amplitude, sx, sy = math.exp(p[0]), math.exp(p[3]), math.exp(p[4])
    rho = math.tanh(p[5])
    denominator = 1 - rho * rho
    signal = np.zeros_like(x)
    jac = np.zeros((len(x), 9), dtype=np.float64) if jacobian else None
    for dx, wx in _QUADRATURE:
        for dy, wy in _QUADRATURE:
            u, v = (x + dx - p[1]) / sx, (y + dy - p[2]) / sy
            numerator = u * u + v * v - 2 * rho * u * v
            component = amplitude * (wx * wy) * np.exp(-0.5 * numerator / denominator)
            signal += component
            if jacobian:
                jac[:, 0] += component
                jac[:, 1] += component * (u - rho * v) / (sx * denominator)
                jac[:, 2] += component * (v - rho * u) / (sy * denominator)
                jac[:, 3] += component * u * (u - rho * v) / denominator
                jac[:, 4] += component * v * (v - rho * u) / denominator
                jac[:, 5] += component * (u * v - rho * numerator / denominator)
    model = signal + p[6] + p[7] * x / radius + p[8] * y / radius
    if jacobian:
        jac[:, 6] = 1
        jac[:, 7] = x / radius
        jac[:, 8] = y / radius
        return model, jac
    return model


def fit_psf(pixels, seed_xy, *, saturation_level, noise=None, origin_xy=(0, 0),
            aperture_radius=None, checkpoint=None):
    """Fit one seeded cut; coordinates are absolute ``origin_xy + pixel index``.

    ``noise`` may be a positive standard deviation scalar or an image-shaped
    standard-deviation map in the SAME units as ``pixels``. Without it, a robust
    local-background estimate is used and explicitly described as conditional.
    Saturated/nonfinite pixels are never replaced by invented wing values.
    Candidate coordinates/parameters remain in failed results but MUST NOT be
    used when status is unavailable. A usable centre can have unavailable
    covariance when the residual independence diagnostics fail.
    """
    result = _base()
    if checkpoint is not None:
        checkpoint()
    try:
        image = np.asarray(pixels, dtype=np.float64)
        seed = np.asarray(seed_xy, dtype=np.float64)
        origin = np.asarray(origin_xy, dtype=np.float64)
        ceiling = float(saturation_level)
        radius = float(aperture_radius if aperture_radius is not None
                       else min(32.0, (min(image.shape) - 1) / 2))
    except (TypeError, ValueError, OverflowError):
        result["reason"] = "invalid_psf_cut_coordinates_or_saturation"
        return result
    if (image.ndim != 2 or seed.shape != (2,) or origin.shape != (2,)
            or not np.all(np.isfinite(seed)) or not np.all(np.isfinite(origin))
            or not math.isfinite(ceiling) or not math.isfinite(radius) or radius < 4):
        result["reason"] = "invalid_psf_cut_coordinates_or_saturation"
        return result
    if image.size == 0:
        result["reason"] = "empty_psf_cut"
        return result
    try:
        from scipy.ndimage import label
        from scipy.optimize import least_squares
        from scipy.special import log_ndtr
    except ImportError:
        result["reason"] = "scipy_unavailable_for_requested_psf_fit"
        return result
    yy, xx = np.indices(image.shape, dtype=np.float64)
    xx += origin[0] - seed[0]
    yy += origin[1] - seed[1]
    distance2 = xx * xx + yy * yy
    finite = np.isfinite(image)
    saturated = finite & (image >= ceiling)
    aperture = distance2 <= radius * radius
    background_mask = (finite & ~saturated & (distance2 >= (1.375 * radius) ** 2)
                       & (distance2 <= (1.875 * radius) ** 2))
    result["saturated_pixel_count"] = int(np.count_nonzero(saturated & aperture))
    if result["saturated_pixel_count"]:
        result["flags"].append("saturated_core_censored_not_exact_flux")
    result["saturation_level"] = ceiling
    result["fit_aperture_radius_px"] = radius
    result["nonfinite_pixel_count"] = int(np.count_nonzero(~finite & aperture))
    if np.count_nonzero(background_mask) < 50:
        result["reason"] = "insufficient_unsaturated_background"
        return result
    background_pixels = image[background_mask]
    background = float(np.median(background_pixels))
    background_noise = 1.4826 * float(np.median(np.abs(background_pixels - background)))
    if noise is None:
        if not math.isfinite(background_noise) or background_noise <= 0:
            result["reason"] = "background_noise_unidentifiable"
            return result
        sigma_image = np.full(image.shape, background_noise)
        noise_basis = "annular_background_MAD; conditional constant pixel variance"
    else:
        try:
            supplied_noise = np.asarray(noise, dtype=np.float64)
        except (TypeError, ValueError, OverflowError):
            result["reason"] = "invalid_pixel_noise"
            return result
        if supplied_noise.ndim == 0:
            if not np.isfinite(supplied_noise) or supplied_noise <= 0:
                result["reason"] = "invalid_pixel_noise"
                return result
            sigma_image = np.full(image.shape, float(supplied_noise))
            noise_basis = "supplied constant pixel standard deviation"
        elif supplied_noise.shape == image.shape:
            sigma_image = supplied_noise
            noise_basis = "supplied per-pixel standard-deviation map"
        else:
            result["reason"] = "invalid_pixel_noise_shape"
            return result
    valid_noise = np.isfinite(sigma_image) & (sigma_image > 0)
    fit_mask = finite & ~saturated & valid_noise & aperture
    noise_scale = float(np.median(sigma_image[fit_mask])) if np.any(fit_mask) else 0
    excess = np.maximum(image - background - 3 * noise_scale, 0)
    informative_initial = fit_mask & (excess > 2 * sigma_image)
    if np.count_nonzero(informative_initial) < 24:
        result["reason"] = "insufficient_unsaturated_signal_wings"
        result["wing_pixel_count"] = int(np.count_nonzero(informative_initial))
        return result
    # Retain every source-aperture pixel. Only the nuisance-background ring is
    # bounded: deterministic spatially spread ring pixels constrain its plane.
    ring_indices = np.flatnonzero(background_mask & valid_noise)
    if len(ring_indices) > 512:
        ring_indices = ring_indices[np.linspace(0, len(ring_indices) - 1, 512, dtype=int)]
    n_source = int(np.count_nonzero(fit_mask))
    n_uncensored = n_source + len(ring_indices)
    censored_indices = np.flatnonzero(saturated & aperture & valid_noise)
    indices = np.concatenate((np.flatnonzero(fit_mask), ring_indices, censored_indices))
    x, y = xx.ravel()[indices], yy.ravel()[indices]
    data, sigma = image.ravel()[indices], sigma_image.ravel()[indices]
    if n_uncensored <= 9:
        result["reason"] = "insufficient_unsaturated_fit_pixels"
        return result
    weights = np.where(aperture & finite, excess, 0.0)
    # Replace only nonfinite *initialization weights*, never measured data.
    weights[~np.isfinite(weights)] = 0
    flux = float(np.sum(weights))
    if flux <= 0:
        result["reason"] = "no_positive_profile_signal"
        return result
    cx, cy = float(np.sum(weights * xx) / flux), float(np.sum(weights * yy) / flux)
    sx2 = float(np.sum(weights * (xx - cx) ** 2) / flux)
    sy2 = float(np.sum(weights * (yy - cy) ** 2) / flux)
    cross = float(np.sum(weights * (xx - cx) * (yy - cy)) / flux)
    max_sigma = radius / 2
    sx, sy = np.clip(np.sqrt([max(sx2, .5 ** 2), max(sy2, .5 ** 2)]), .6, max_sigma * .9)
    rho = float(np.clip(cross / (sx * sy), -.85, .85))
    peak = max(float(np.max(image[aperture & finite])) - background, noise_scale * 6)
    amplitude_max = max(abs(ceiling - background), peak, noise_scale) * 1e6
    bg_bound = max(abs(background), peak, noise_scale) * 10
    if not all(math.isfinite(value) and value > 0 for value in (peak, amplitude_max, bg_bound, noise_scale)):
        result["reason"] = "unsupported_psf_numerical_dynamic_range"
        return result
    lower = np.array([math.log(noise_scale * .1), -radius, -radius,
                      math.log(.45), math.log(.45), np.arctanh(-.97),
                      background - bg_bound, -bg_bound, -bg_bound])
    upper = np.array([math.log(amplitude_max), radius, radius,
                      math.log(max_sigma), math.log(max_sigma), np.arctanh(.97),
                      background + bg_bound, bg_bound, bg_bound])
    initial = np.array([math.log(peak), cx, cy, math.log(sx), math.log(sy),
                        np.arctanh(rho), background, 0., 0.])
    initial = np.minimum(np.maximum(initial, lower + 1e-7), upper - 1e-7)
    evaluations = 0

    def censor_terms(z):
        # The survival probability is Phi((mean-ceiling)/sigma), evaluated in
        # log space even when an initial model is far below a clipped value.
        log_probability = log_ndtr(z)
        deviance_root = np.sqrt(np.maximum(0., -2 * log_probability))
        inverse_mills = np.exp(-.5 * z * z - .5 * math.log(2 * math.pi) - log_probability)
        return deviance_root, inverse_mills

    def residual(p):
        nonlocal evaluations
        evaluations += 1
        if checkpoint is not None:
            checkpoint()
        model = _model(p, x, y, radius)
        values = (model - data) / sigma
        if len(censored_indices):
            values[n_uncensored:] = censor_terms(
                (model[n_uncensored:] - ceiling) / sigma[n_uncensored:])[0]
        return values

    def jacobian(p):
        model, raw_jac = _model(p, x, y, radius, jacobian=True)
        scaled = raw_jac / sigma[:, None]
        if len(censored_indices):
            root, mills = censor_terms((model[n_uncensored:] - ceiling) / sigma[n_uncensored:])
            factor = np.divide(-mills, root, out=np.zeros_like(root), where=root > 0)
            scaled[n_uncensored:] *= factor[:, None]
        return scaled

    solution = least_squares(residual, initial, jac=jacobian, bounds=(lower, upper),
                             x_scale="jac", loss="linear", max_nfev=180,
                             ftol=1e-9, xtol=1e-9, gtol=1e-8)
    p = solution.x
    fitted, jac = _model(p, x, y, radius, jacobian=True)
    standardized = (data[:n_uncensored] - fitted[:n_uncensored]) / sigma[:n_uncensored]
    amplitude, sx, sy, rho = math.exp(p[0]), math.exp(p[3]), math.exp(p[4]), math.tanh(p[5])
    result.update(x=float(seed[0] + p[1]), y=float(seed[1] + p[2]),
                  parameters=dict(zip(_PARAMETER_NAMES, map(float, p))),
                  amplitude=amplitude, sigma_x_px=sx, sigma_y_px=sy,
                  profile_correlation=rho, noise_basis=noise_basis,
                  background_noise=background_noise, fitted_pixel_count=len(indices),
                  uncensored_pixel_count=n_uncensored, censored_pixel_count=len(censored_indices),
                  likelihood="unclipped: (I-model)^2/(2*sigma^2); clipped: -log Phi((model-ceiling)/sigma); fixed supplied or background-estimated pixel noise",
                  evaluations=evaluations, convergence=dict(success=bool(solution.success),
                      status=int(solution.status), message=str(solution.message),
                      optimality=float(solution.optimality)))
    result["parameters"].update(background_reference_xy=seed.tolist(),
                                background_gradient_units="image_units per aperture_radius_px")
    source_signal = fitted[:n_source] - (p[6] + p[7] * x[:n_source] / radius + p[8] * y[:n_source] / radius)
    informative = source_signal >= 5 * sigma[:n_source]
    wing_x, wing_y = x[:n_source][informative] - p[1], y[:n_source][informative] - p[2]
    sectors = np.mod(np.floor((np.arctan2(wing_y, wing_x) + np.pi) * 4 / np.pi), 8).astype(int)
    sector_counts = np.bincount(sectors, minlength=8)
    quadrants = [int(np.count_nonzero((wing_x * sign_x > 0) & (wing_y * sign_y > 0)))
                 for sign_x, sign_y in ((1, 1), (1, -1), (-1, 1), (-1, -1))]
    wings_adequate = (int(np.sum(informative)) >= 24 and min(quadrants) >= 3
                      and int(np.count_nonzero(sector_counts >= 2)) >= 6)
    result["wing_pixel_count"] = int(np.sum(informative))
    whitened_jac = jac / sigma[:, None]
    wing_jac = whitened_jac[:n_uncensored]
    column_norm = np.linalg.norm(wing_jac, axis=0)
    if np.any(column_norm <= 0) or not np.all(np.isfinite(column_norm)):
        singular_values = np.zeros(9)
        condition = math.inf
    else:
        singular_values = np.linalg.svd(wing_jac / column_norm, compute_uv=False)
        condition = float(singular_values[0] / max(singular_values[-1], np.finfo(float).tiny))
    rank = int(np.count_nonzero(singular_values > singular_values[0] * 1e-8))
    interior = bool(np.all((p - lower) / (upper - lower) > 1e-5)
                    and np.all((upper - p) / (upper - lower) > 1e-5)
                    and math.hypot(p[1], p[2]) < radius * .9)
    degrees_freedom = n_uncensored - 9
    chi2 = float(np.dot(standardized, standardized))
    reduced_chi2 = chi2 / degrees_freedom
    residual_scale = max(1., 1.4826 * float(np.median(np.abs(standardized - np.median(standardized)))))
    # Assess profile structure using at least the empirical source noise, not an
    # artificially small sky-only variance. That does not calibrate its weights.
    # Variance inflation cannot calibrate an unknown source-dependent variance
    # profile. Compare normalized source/background MADs; the asymptotic Gaussian
    # log-MAD standard error is about sqrt(1.36/n). This is a diagnostic, not a
    # proof that variance is constant, and its sample/contrast limits are exported.
    signal_residual = standardized[:n_source][informative]
    source_noise_mad = (1.4826 * float(np.median(np.abs(signal_residual - np.median(signal_residual))))
                        if len(signal_residual) else 0.)
    source_residual_scale = max(residual_scale, source_noise_mad)
    ring_residual = standardized[n_source:n_uncensored]
    ring_noise_mad = (1.4826 * float(np.median(np.abs(ring_residual - np.median(ring_residual))))
                      if len(ring_residual) else 0.)
    contrast_identifiable = (len(signal_residual) >= 64 and len(ring_residual) >= 64
                             and source_noise_mad > 0 and ring_noise_mad > 0)
    variance_ratio = source_noise_mad / ring_noise_mad if contrast_identifiable else None
    variance_ratio_limit = (math.exp(max(math.log(1.15),
        3 * math.sqrt(1.36 * (1 / len(signal_residual) + 1 / len(ring_residual)))))
        if contrast_identifiable else None)
    source_variance_unidentified = bool(contrast_identifiable and variance_ratio > variance_ratio_limit)
    residual_image = np.full(image.shape, np.nan)
    source_indices = indices[:n_source]
    residual_image.ravel()[source_indices] = standardized[:n_source]
    structure_image = residual_image / source_residual_scale
    components, component_count = label(np.isfinite(structure_image) & (structure_image > 4))
    lobes = []
    for component_id in range(1, component_count + 1):
        mask = components == component_id
        count = int(np.count_nonzero(mask))
        significance = float(np.nansum(structure_image[mask]) / math.sqrt(count))
        if count >= 3 and significance >= 8:
            lx, ly = float(np.mean(xx[mask])), float(np.mean(yy[mask]))
            lobes.append(dict(x=float(seed[0] + lx), y=float(seed[1] + ly),
                              pixel_count=count, significance=significance,
                              centre_distance_px=math.hypot(lx - p[1], ly - p[2])))
    # Low-frequency residual power distinguishes a coherent misspecified profile
    # from independent pixel noise. Four-pixel blocks with sparse clipped pixels
    # are omitted, not filled. Significance includes source-residual overdispersion.
    block_scores = []
    h, w = image.shape
    for row0 in range(0, h - 3, 4):
        for col0 in range(0, w - 3, 4):
            block = structure_image[row0:row0 + 4, col0:col0 + 4]
            valid = np.isfinite(block)
            if np.count_nonzero(valid) >= 12:
                block_scores.append(float(np.sum(block[valid]) / math.sqrt(np.count_nonzero(valid))))
    max_block_significance = max(map(abs, block_scores), default=0.)
    strong_blocks = sum(abs(value) > 5 for value in block_scores)
    correlations = []
    for first, second in ((residual_image[:, :-1], residual_image[:, 1:]),
                          (residual_image[:-1, :], residual_image[1:, :])):
        finite_pairs = np.isfinite(first) & np.isfinite(second)
        if np.count_nonzero(finite_pairs) >= 50:
            a, b = first[finite_pairs], second[finite_pairs]
            a, b = a - np.mean(a), b - np.mean(b)
            denominator = float(np.linalg.norm(a) * np.linalg.norm(b))
            correlations.append(float(np.dot(a, b) / denominator) if denominator else 0.)
        else:
            correlations.append(None)
    spatially_correlated = any(value is not None and abs(value) > .2 for value in correlations)
    coherent_overdispersion = (source_residual_scale > 3
                              and any(value is not None and abs(value) > .55 for value in correlations))
    poor_structure = bool(lobes or max_block_significance > 8 or strong_blocks >= 3
                          or coherent_overdispersion)
    saturated_consistent = True
    if result["saturated_pixel_count"]:
        sat_x, sat_y = xx[saturated & aperture], yy[saturated & aperture]
        saturated_model = _model(p, sat_x, sat_y, radius)
        sat_sigma = sigma_image[saturated & aperture]
        valid_sat_noise = np.isfinite(sat_sigma) & (sat_sigma > 0)
        # Clipped values are lower bounds, not observations of an exact core.
        inconsistent = valid_sat_noise & (saturated_model < ceiling - 5 * sat_sigma)
        saturated_consistent = bool(np.count_nonzero(inconsistent) <= max(1, .02 * len(sat_x)))
    result["adequacy"] = dict(converged=bool(solution.success), interior_solution=interior,
        jacobian_rank=rank, parameter_count=9,
        scaled_jacobian_condition=condition if math.isfinite(condition) else None,
        wing_geometry_adequate=wings_adequate, wing_quadrant_counts=quadrants,
        wing_sector_counts=sector_counts.tolist(), reduced_chi2=reduced_chi2,
        degrees_freedom=degrees_freedom, residual_scale_in_noise_units=residual_scale,
        source_residual_scale_in_noise_units=source_residual_scale,
        foreground_variance_diagnostic=dict(
            status="available" if contrast_identifiable else "unavailable",
            basis="normalized foreground/background MAD contrast, approximate Gaussian log-MAD sampling resolution",
            source_pixel_count=len(signal_residual), background_pixel_count=len(ring_residual),
            source_MAD_in_noise_units=source_noise_mad, background_MAD_in_noise_units=ring_noise_mad,
            source_background_MAD_ratio=variance_ratio, diagnostic_ratio_limit=variance_ratio_limit,
            source_dependent_variance_detected=source_variance_unidentified,
            limitation="a non-detection does not prove homoscedastic or externally calibrated pixels"),
        max_four_pixel_block_significance=max_block_significance,
        strong_four_pixel_blocks=strong_blocks,
        residual_neighbor_correlations=correlations,
        coherent_source_overdispersion=coherent_overdispersion,
        positive_residual_lobes=lobes, saturation_lower_bounds_consistent=saturated_consistent)
    if lobes or coherent_overdispersion:
        result["flags"].append("blend_or_profile_substructure")
    if poor_structure:
        result["flags"].append("poor_spatial_profile_fit")
    if spatially_correlated:
        result["flags"].append("spatially_correlated_fit_residuals")
    if source_variance_unidentified:
        result["flags"].append("source_dependent_pixel_noise_or_profile_residual_variance")
    if source_residual_scale > 2:
        result["flags"].append("pixel_noise_or_profile_overdispersion")
    if not saturated_consistent:
        result["flags"].append("saturation_model_inconsistent_with_clipped_core")
    failure = ("psf_optimizer_did_not_converge" if not solution.success else
               "psf_parameters_at_bounds_or_centre_outside_aperture" if not interior else
               "insufficient_unsaturated_wing_geometry" if not wings_adequate else
               "psf_parameters_unidentifiable" if rank < 9 or condition > 1e7 else
               "psf_inconsistent_with_saturation_lower_bounds" if not saturated_consistent else
               "blend_or_inadequate_single_psf_model" if poor_structure else None)
    if failure is not None:
        result["reason"] = failure
        return result
    result.update(status="available", reason="adequate identifiable conditional single-profile centre")
    # Local Gaussian/censored-normal likelihood information includes all nuisance
    # parameters. A core never becomes an invented exact flux observation.
    # Correlation or unidentified source-dependent variance invalidates these
    # statistical weights: retain the centre, withhold false covariance.
    covariance_scale = max(1., reduced_chi2, source_residual_scale ** 2)
    if spatially_correlated:
        result["covariance_reason"] = "neighbor-correlated residuals invalidate the independent-pixel covariance model"
    elif source_variance_unidentified:
        result["covariance_reason"] = "foreground/background residual variance contrast invalidates the supplied scalar or per-pixel noise model; source variance is uncalibrated"
    elif noise is None and not contrast_identifiable:
        result["covariance_reason"] = "insufficient foreground/background samples to assess a background-derived pixel variance; no precision inferred from widths"
    else:
        information_jac = whitened_jac
        if len(censored_indices):
            z = (fitted[n_uncensored:] - ceiling) / sigma[n_uncensored:]
            _, mills = censor_terms(z)
            # Curvature of -log Phi(z) with respect to its mean. This is NOT
            # the squared Jacobian of the transformed deviance residual.
            curvature = np.maximum(0., mills * (mills + z))
            information_jac = np.vstack((wing_jac,
                whitened_jac[n_uncensored:] * np.sqrt(curvature)[:, None]))
        _, singular, vt = np.linalg.svd(information_jac, full_matrices=False)
        covariance = (vt.T / (singular * singular)) @ vt * covariance_scale
        centre_covariance = covariance[1:3, 1:3]
        if np.all(np.isfinite(centre_covariance)) and np.all(np.linalg.eigvalsh(centre_covariance) > 0):
            result.update(centroid_covariance=centre_covariance.tolist(),
                          parameter_covariance=covariance.tolist(), covariance_status="available",
                          covariance_reason="local Gaussian/censored-normal likelihood information, full nuisance marginalization, nonshrinking residual-variance inflation",
                          covariance_scale=covariance_scale,
                          covariance_assumptions=[noise_basis, "independent pixels conditional on the fitted profile",
                                                  "clipped pixels are lower-bound censored Gaussian observations, not exact intensities",
                                                  "local likelihood linearization of an interior full-rank wing-identified optimum"])
        else:
            result["covariance_reason"] = "nonfinite or nonpositive fitted centre covariance"
    return result
