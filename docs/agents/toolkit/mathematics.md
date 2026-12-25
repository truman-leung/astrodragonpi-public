---
title: "Tracking mathematics and platform design models"
status: current
summary: "The ON/OFF vector model, the Vogel and VNS geometry, and what the installed C4 sectors allow."
read_when: "Changing or explaining the drift arithmetic, a platform model or a travel limit."
---

# Tracking mathematics and platform design models

Paths and commands are relative to `toolkit/stars/2026-10-06/`.

## Mathematics and design applicability

For compatible local vectors `O=OFF`, `T=ON`, `P=T-O`, the empirical model is `R(f)=O+fP`. The two-axis pixel-norm optimum is `f*=-dot(O,P)/dot(P,P)`; its residual is perpendicular to `P`. Degenerate/nonfinite response and nonpositive physical multipliers are withheld. One-axis cancellation, per-axis feasibility and constrained worst-field optimization are different objectives. Individual stars/windows must be checked separately. Shared OFF references are correlated; QUICK supplies point estimates, while admitted advanced models propagate joint draws and distinguish optimized multipliers from predictions at the actual fixed achievable multiplier.

The original [Vogel planning](https://www.reinervogel.net/Plattform/Planung_e.html), [VNS](https://www.reinervogel.net/Plattform/plattform_VNS_e.html) and [drive](https://www.reinervogel.net/Plattform/plattform_drive_e.html) pages are design references, not calibration of this build. Vogel projects a polar-axis-perpendicular circular segment into a vertical ellipse with `cos(latitude)`, then splits/rotates and stretches by `sec(sector yaw)`. VNS required drive speed can vary with travel; the quoted design deviation is not an as-built bound. Other platform designs need their own verified kinematics.

The installed sectors were built from the C4 extended template (`../../vns templates/eq-sector-extended-template-C4.pdf`) at the 170 mm finished length (user-confirmed 2026-10-12; template models 94.1 min geometric travel between resets including 5 mm margins). For now the user operates only within the 130 mm end positions (about 71.0 min modelled travel); this is a conservative observer-chosen limit, not a verified safe mechanical limit. C4 uses the same inputs as the P1 model (45.27889° latitude, 15° twist, contacts 410 mm apart, 470 mm pivot run, pivot 30 mm above contacts; about 402.29 mm polar-axis radius). The 480 mm/14.26° VNS values in `observing_setup.json` are the superseded original intent, not the installed design. P1/C4 is a custom zero-width envelope, not an exact reproduction of Vogel's template or a finite-width/load/traction certification; the C4 sheet itself states block fit, load strength and field tracking are unverified. The `VNS_Template_480mm_Radius*.pdf` drawings are 1.225× actual size at 100% printing, and `-2`/`-2-1` place the wood cut line on the ellipse. Roller radius, polar-axis radius and local effective rolling lever are different quantities. Use a sidereal day (`86164.0905 s`) for theoretical anchors, not exactly 24 hours; `cos(declination)` belongs in expected sky motion, not as a second correction to measured image vectors. Old checklist speed/compass/certification claims are not current authority.

Optional `platforms.<id>.model` requires `kind`, `source`, `basis`, `parameters`, `assumptions` and `conventions`; a design label alone selects no model. Supported interpretations are `circular_segment` with explicit tangent/no-slip rigid contact, `measured_effective_lever` interpolated only within measured positions, and `vogel_vns` template geometry with explicit latitude/yaw/radius conventions. VNS uses `x=R sin(phi)/cos(beta)`, `z=-R cos(latitude) cos(phi)` with analytic tangent/curvature; template parameter `phi` is not automatically table travel. A Vogel rolling lever/drive law remains unavailable without actual contact kinematics. Unknown/P1 designs remain empirical-only unless independently modeled; no intended/measured revision is merged or certified.
