---
title: "Observing workflow and stopping rules"
status: current
summary: "The fast-decision observing workflow: what to report, when to stop, the current drift target and the analysis approval gate."
read_when: "Advising during a night, judging drift, or deciding whether a deeper analysis is allowed."
---

# Observing workflow and stopping rules

Paths and commands are relative to `toolkit/stars/2026-10-06/`.

## Observing Workflow — Fast Decisions First

This is the default for future experiments. Prioritise useful observing decisions over exhaustive characterisation; the historical full-analysis commands (`docs/agents/toolkit/historical.md`) are not the default.

1. **Identify and record.** Read completed capture logs and FITS headers; use actual timestamps, exposure and gain. Record reported heading, confirmed active speed, travel reset, camera movement and telescope recentering, with their sources. Mark unconfirmed details unknown rather than carrying assumptions between runs.
2. **Bounded preliminary first.** Use `analysis/tracking_session.py` with an explicit completed-run JSON, not a dated quick-check script. Sample throughout each capture and inspect successive windows before escalating. Do not automatically run all-frame processing, registration, spectra or coadds. Metadata audit reads every FITS header; pixel reads are bounded separately.
3. **Keep the observing report short.** Report only:
   - ON drift: X/Y direction and total native px/s (X right, Y down).
   - The timestamp-paired OFF reference, any reference reuse, and approximate tracking improvement.
   - Residual scatter separately from steady drift.
   - Whether repeats agree sufficiently to justify an adjustment.
   - One recommended next action; give direction and amount only when supported.
4. **Conditional speed estimates.** When valid, report the physical-speed multiplier and drift that speed cannot remove. Distinguish a mathematical prediction from a demonstrated adjustment. Convert to a controller setting only from its confirmed active value and verified physical-speed mapping; source configuration alone is not runtime confirmation.
5. **Interpretable experiments.** Change one variable at a time. Use physical marks and repeatable phone placement; respect nearest-degree compass readings. Control and record camera orientation, base tilt and travel-reset status. Use a return-to-baseline test when needed. Do not attribute improvement solely to an adjustment when reset, pointing, elapsed time or other changes are confounded.
6. **Consequential checks only.** Independently check only what could materially change the recommendation. Confirmed unchanged camera orientation and optics can support explicitly conditional vector comparisons; exhaustive multi-star registration must not block the preliminary result.
7. **Clear confidence and stopping rules.** Label results **preliminary** or **verified**, naming what was verified. Use sensible precision and state the specific uncertainty that could change the recommendation. If ambiguous, recommend the single shortest useful diagnostic, not an expanding capture list. When evidence is sufficient to begin imaging, say so; perfect calibration must not consume the session.
8. **Reproducibility and preservation.** Preserve raw FITS/logs. Save the selected capture/frame paths, timestamps, measurements, exclusions, reported setup/provenance, estimator/settings, software versions and any random seed needed to reproduce the preliminary result. Do not rename folders without updating affected analysis references.

**Current observing objective:** sustain `abs(vx) < 0.5` and `abs(vy) < 0.5` native px/s, preferably better. Assess whole-run estimates and successive windows separately; a near-zero average, a single passing window, and repeated stable performance are different claims. Preserve actual exposure/binning/optical-scale differences across sessions. The expanded historical review is explicitly approved; it does not remove the deep-analysis approval gate for future experiments.

**Explicit analysis gate:** QUICK is the default; never escalate automatically. STANDARD authorizes budgeted method comparisons, segmentation and uncertainty. DEEP explicitly authorizes dense processing and eligible exposure/spectral diagnostics. CAMPAIGN authorizes compatible cross-session review. Ask before running a more expensive mode than requested; a failed prerequisite is not permission to escalate.

**Job status:** Never claim background work continues unless a job is actually running. Report the status of already-running deeper jobs and let them finish without delaying immediate observing advice; do not launch additional ones by default. When none remain, say so.

## Practical observing procedure

Use QUICK first. Inspect source identity and complete trajectories; pause for poor conditions or setup changes. Match physical travel marks, allow independently established settling, and record any reset/reversal. If adjustment evidence is insufficient, make one feasible discriminating experiment, not several guessed changes. Apply only a supported increment manually; verify with repeated changed-state captures and a return-to-baseline check. Stop before the confirmed travel boundary or for loss of traction/source identity, worsening axes, unsafe behavior or failed predictions. Proceed to imaging when repeated observed sources/windows and available bounds meet the target, then inspect an actual intended exposure. No analysis establishes adhesive cure, structural strength or safe travel.
