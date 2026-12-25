(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const screenNode = $("#screen");
  const stopButton = $("#stop-button");
  const dialog = $("#confirm-dialog");
  const sheet = $("#sheet-dialog");
  const state = {
    screen: "tonight", status: null, mount: null, preflight: null, jobs: [], selectedJob: null,
    alerts: [], travelPrompt: null, autoStopped: null, autoStoppedDismissed: null, travelToneTimer: null, reconnect: null, reconnectResult: null, stopFailure: null, preconditions: null, sequenceNotes: [], restartRefusal: null, restartHintDone: null, trackingHintDone: null, preflightStale: false, lastRun: null, color: "night", previews: [], selectedPreview: null, previewUrl: null, previewUrlKey: null, previewStats: null, previewFetchKey: null, live: false, liveSeq: 0, liveTimer: null, frameActive: false, frameAbort: null, fpsMax: 4, liveIntervalMs: null, streamNote: null, capture: null, depthBits: null, hold: null, holdTimer: null, holdTimeout: null, gpsFresh: null,
    mountArmedUntil: 0, selectedSequence: null, sequenceSource: "quick", alignHint: null,
    whereJobId: null, whereResult: null, whereError: null, whereSource: null,
    whereStarted: 0, viewSwitchSeq: null, liveApply: "", liveApplyTimer: null, settingRepeat: null, settingPointerAt: 0, focusPaused: false, focusMessage: "", lastError: null,
    pending: {}, markCooldown: {},
    savedSequences: [], exposure: 0.5, gain: 260, offset: 10, roi: { cx: 1928, cy: 1090, size: 512 }, focusView: "star", zoom: 1, stretch: { mode: "auto", black: 1000, white: 5000 }, liveFrameUrl: null,
    sseAbort: null, sseRunning: false, sseGeneration: 0, lastEventId: localStorage.getItem("adp-last-event-id") || "0",
    audio: null, audioUnlocked: false, alertSeen: new Set(), preflightLoaded: false,
    imageProgress: null, shutdownCheck: null,
    helpMarkdown: "", helpLoaded: false,
    cpuHistory: [], rmsHistory: [], hfrHistory: [], lastSampleAt: null, lastHfrSeq: null,
    clockAnchor: null, alertsReadAt: null, alertsReadPending: false,
    stepping: false, lastStep: null, alignFolders: null, watchTrend: null,
    whereWaiting: false, roughOpen: false, roughChoices: [], hideTimer: null
  };


  const routeAliases = {
    main: "tonight", tonight: "tonight", align: "align-slew", alignrunning: "align-slew", "align-slew": "align-slew",
    alignresult: "align-result", "align-result": "align-result", alignwatch: "align-watch", "align-watch": "align-watch",
    aligntimelapse: "align-timelapse", "align-timelapse": "align-timelapse", focus: "focus",
    imagesetup: "image-setup", "image-setup": "image-setup", imagesaved: "image-saved", "image-saved": "image-saved",
    imagerunning: "image-running", "image-running": "image-running", mount: "mount", guide: "guide", monitor: "monitor",
    jobs: "jobs", endofnight: "end", end: "end", whereami: "whereami", help: "help"
  };
  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
  }
  // Missing values (spec 09 §3): "—" plus a short reason, never an example or stale-looking number.
  function na(reason) { return reason && reason !== "—" && reason !== "?" ? `<span class="na">— ${esc(reason)}</span>` : `<span class="na">—</span>`; }
  function num(value) {
    const n = value == null || value === "" ? NaN : Number(value);
    return Number.isFinite(n) ? n : null;
  }
  function shown(value, reason, format = v => v) {
    const missing = value == null || value === "" || (typeof value === "number" && !Number.isFinite(value));
    return missing ? na(reason) : esc(format(value));
  }
  // A trend line from real samples only; fewer than two samples shows the missing-value marker.
  function sparkline(values, label, reason, height = 48) {
    const pts = values.map(Number).filter(Number.isFinite);
    if (pts.length < 2) return `<p class="tiny">${na(reason)}</p>`;
    const min = Math.min(...pts), max = Math.max(...pts), span = max - min || 1;
    const step = 326 / (pts.length - 1);
    const coords = pts.map((v, i) => `${(i * step).toFixed(1)},${(height - 4 - (v - min) / span * (height - 8)).toFixed(1)}`).join(" ");
    return `<svg class="chart" viewBox="0 0 326 ${height}" role="img" aria-label="${esc(label)}"><polyline fill="none" stroke="#ff5a4f" stroke-width="2" points="${coords}"/></svg>`;
  }
  function icon(name, cls = "i") {
    const paths = {
      crosshair: '<circle cx="10" cy="10" r="6"></circle><path d="M10 2v4M10 14v4M2 10h4M14 10h4"></path>',
      check: '<path d="M4 10l4 4 8-8"></path>',
      warn: '<path d="M10 3l8 14H2z"></path><path d="M10 8v3.5M10 14.5v.3"></path>',
      back: '<path d="M12 5l-5 5 5 5"></path>',
      chevron: '<path d="M6 8l4 4 4-4"></path>',
      stop: '<rect x="4" y="4" width="12" height="12" rx="1.5"></rect>',
      lock: '<rect x="4" y="9" width="12" height="8" rx="1.5"></rect><path d="M7 9V6a3 3 0 016 0v3"></path>',
      up: '<path d="M10 16V4M5 9l5-5 5 5"></path>',
      rotate: '<path d="M15 5a7 7 0 10 1.8 6M16 2v4h-4"></path>',
      arrowW: '<path d="M16 10H4M9 5l-5 5 5 5"></path>',
      arrowE: '<path d="M4 10h12M11 5l5 5-5 5"></path>',
      moon: '<path d="M15 12.5A6.5 6.5 0 017.5 5a6.5 6.5 0 107.5 7.5z"></path>',
      scope: '<circle cx="10" cy="10" r="7"></circle><path d="M13 7l-2 4-4 2 2-4z"></path>',
      image: '<rect x="3" y="4" width="14" height="12" rx="2"></rect><path d="M3 13l4-4 4 4 2-2 4 4"></path>',
      menu: '<circle cx="5" cy="10" r="1"></circle><circle cx="10" cy="10" r="1"></circle><circle cx="15" cy="10" r="1"></circle>',
      power: '<path d="M10 2v8"></path><path d="M6 4.5a7 7 0 108 0"></path>',
      temp: '<path d="M8 3a2 2 0 014 0v8.5a4 4 0 11-4 0z"></path>',
      clock: '<circle cx="10" cy="11" r="6"></circle><path d="M10 8v3l2 1M8 2h4"></path>',
      drive: '<rect x="2" y="5" width="16" height="10" rx="2"></rect><path d="M6 11h.01"></path>',
      close: '<path d="M5 5l10 10M15 5L5 15"></path>',
      dots: '<path d="M4 5h12M4 10h12M4 15h8"></path>',
      help: '<circle cx="10" cy="10" r="7"></circle><path d="M7.8 7.4a2.3 2.3 0 014.3 1.1c0 1.5-2.1 1.9-2.1 3.5M10 14.8h.01"></path>'
    };
    return `<svg class="${cls}" viewBox="0 0 20 20" aria-hidden="true">${paths[name] || paths.check}</svg>`;
  }
  function formatDuration(seconds) {
    const s = Math.max(0, Math.floor(seconds || 0));
    return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
  }
  function leftTime() {
    const raw = state.status?.travel?.left_min;
    const left = raw == null ? NaN : Number(raw);
    if (!Number.isFinite(left)) return "--:--";
    return formatDuration(left * 60);
  }
  function truthyMotion(value) {
    if (typeof value === "boolean") return value;
    if (value == null) return false;
    return !["", "off", "false", "none", "0"].includes(String(value).toLowerCase());
  }
  function motionHeld() {
    const locks = state.status?.locks || {};
    return truthyMotion(locks.motion);
  }
  function clockOk() { return Boolean(state.status?.clock?.ok); }
  // PHD2 is moving the mount, or will again by itself: the states the server refuses on
  // (adp_app.PHD2_GUIDING_STATES). "Really guiding" (the checklist, the RMS trend) stays "Guiding".
  function guidingActive(phd = state.status?.phd2) {
    return ["guiding", "calibrating", "lostlock"].includes(String(phd?.state || "").toLowerCase());
  }
  // F19: GET /api/alerts marks the list read on the server, but a status sampled before that can
  // still arrive afterwards (the SSE replay and the 5 s poll keep their own pace) and would put the
  // unread dot back. The read is therefore remembered by the server's own `at`, and a status that
  // cannot be newer than it reports no unread alerts.
  function markAlertsRead() {
    const at = Date.parse(state.status?.at);
    state.alertsReadAt = Number.isFinite(at) ? at : null;
    state.alertsReadPending = !Number.isFinite(at);   // the read beat the first status: zero that one
    if (state.status) state.status.alerts_unread = 0;
    updateAlertsDot();
  }
  function setStatus(status) {
    if (!status) return;
    // A fresh GET /api/gps on entering an align screen beats a status sampled up to 5 s ago; the
    // next status that carries its own gps block (the poll/SSE) supersedes it, so the row stays live.
    if (status.gps) state.gpsFresh = null;
    if (state.alertsReadPending) {
      status.alerts_unread = 0;                       // this status was sampled before the read
      const at = Date.parse(status.at);
      state.alertsReadAt = Number.isFinite(at) ? at : null;   // and it dates the read
      state.alertsReadPending = false;
    } else if (state.alertsReadAt != null) {
      const at = Date.parse(status.at);
      if (Number.isFinite(at) && at <= state.alertsReadAt) status.alerts_unread = 0;
    }
    state.status = status;
    noteStream(status.liveview?.stream_note);          // "stream not used: <why>"
    noteCapture(status.liveview?.capture);             // ...shown only on single-exposure frames
  }
  // The worker says why a session is not streaming (stream mode off, exposure too long, a
  // fallback). It is shown once, as one small line, and only while the current frame is a single
  // exposure: a streaming frame never shows it (owner, 2026-11-18: the colour overview's note
  // stayed on screen after switching to Star 1:1 streaming).
  function noteStream(note) {
    const text = typeof note === "string" && note ? note : null;
    if (text === state.streamNote) return;
    state.streamNote = text;
    if (state.screen === "focus") render();
  }
  // The capture path of the current frame (the frame's X-Capture header, /liveview/start|settings,
  // or status.liveview.capture). "stream" hides the stream note, "exposure" shows it.
  function noteCapture(capture) {
    const value = capture === "stream" || capture === "exposure" ? capture : null;
    if (value === state.capture) return;
    state.capture = value;
    if (state.screen === "focus") render();
  }
  function streamNoteText() { return state.capture === "exposure" ? state.streamNote : null; }
  // 7adcc3b: the star finder reports no star on a starless frame (capped, cloudy), so the worker's
  // best_hfr_px stays null while frames do arrive -- the card says "no star yet" then, and
  // "no frame yet" only before the session's first frame.
  function bestHfrText() {
    const best = num(state.status?.liveview?.best_hfr_px);
    if (best != null) return `${best.toFixed(2)} px`;
    const seq = num(state.liveMetrics?.seq);
    const frames = seq != null ? seq : num(state.liveSeq);
    return na(frames != null && frames > 0 ? "no star yet" : "no frame yet");
  }
  function liveFpsMax() { return state.focusView === "overview" ? 2 : 4; }
  function liveFps() {
    const interval = Number(state.liveIntervalMs);
    return interval > 0 ? 1000 / interval : state.fpsMax;
  }
  function fpsText(value) { return `${Number(value).toFixed(1).replace(/\.0$/, "")} fps`; }
  function rateText() {
    const fps = liveFps();
    return `${fpsText(fps)} · one frame every ${(1 / fps).toFixed(fps >= 3 ? 2 : 1)} s`;
  }
  // N2: an 8-bit stream frame reads in 16-bit-equivalent ADU (x64) and clips at 16 320 (255 x 64),
  // which is the 8-bit representation's ceiling, not the sensor's -- say which it is.
  function saturationText(metrics) {
    const label = Number(metrics?.depth) === 8 ? "8-bit clip" : "Saturation warning";
    return `${label} · peak ${metrics?.peak ?? "—"} ADU`;
  }
  // ---- date and time stamps ------------------------------------------------------------------
  // The Pi reports its own site zone (status.clock.tz.offset_s). Every stamp in the app — alert
  // times, the strip clock — is rendered in that zone, so the field log reads the same on any
  // phone; when the Pi cannot report one, the phone's own zone is used.
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const pad2 = value => String(value).padStart(2, "0");
  function piZoneOffset() {
    const offset = num(state.status?.clock?.tz?.offset_s);
    return offset == null ? null : offset;
  }
  function piParts(epochMs) {
    const offset = piZoneOffset();
    const date = new Date(offset == null ? epochMs : epochMs + offset * 1000);
    const utc = offset != null;                    // shifted into the Pi's zone: read it as UTC
    return {
      year: utc ? date.getUTCFullYear() : date.getFullYear(),
      month: utc ? date.getUTCMonth() : date.getMonth(),
      day: utc ? date.getUTCDate() : date.getDate(),
      hours: utc ? date.getUTCHours() : date.getHours(),
      minutes: utc ? date.getUTCMinutes() : date.getMinutes(),
      seconds: utc ? date.getUTCSeconds() : date.getSeconds()
    };
  }
  function piTime(epochMs, withSeconds = false) {
    const p = piParts(epochMs);
    return `${pad2(p.hours)}:${pad2(p.minutes)}${withSeconds ? `:${pad2(p.seconds)}` : ""}`;
  }
  // The pill's date line carries the year on purpose: an unsynced Pi says September (or last year),
  // and that must be visible, not inferred.
  function piDayLabel(epochMs) {
    const p = piParts(epochMs);
    return `${MONTHS[p.month]} ${p.day} ${p.year}`;
  }
  // "Nov 12 22:14:05": the alert stamp the user reads in the field.
  function piStamp(epochMs) {
    const p = piParts(epochMs);
    return `${MONTHS[p.month]} ${p.day} ${piTime(epochMs, true)}`;
  }
  function piZoneLabel() {
    const offset = piZoneOffset();
    if (offset == null) return "phone time zone";
    const sign = offset < 0 ? "-" : "+";
    const hours = Math.floor(Math.abs(offset) / 3600);
    const minutes = Math.floor((Math.abs(offset) % 3600) / 60);
    return `${state.status?.clock?.tz?.name || "site"} (UTC${sign}${hours}${minutes ? `:${pad2(minutes)}` : ""})`;
  }
  // The strip clock: the server's `at` is the anchor and the phone's clock moves it between status
  // updates, so the pill never looks frozen. A server time that moved re-anchors (the Pi clock was
  // synced, or drifted); an unchanged one leaves the local tick in charge.
  function anchorClock(at) {
    const atMs = Date.parse(at);
    if (!Number.isFinite(atMs)) return;
    const anchor = state.clockAnchor;
    if (!anchor || Math.abs(atMs - anchor.atMs) > 1000) state.clockAnchor = { atMs, seenAt: Date.now() };
  }
  function clockNow() {
    const anchor = state.clockAnchor;
    return anchor ? anchor.atMs + (Date.now() - anchor.seenAt) : null;
  }
  // "22:14" with the date under it; both red and dashed, with a warning icon, when the Pi clock is
  // not set (its time is then not the real time — see Tonight → Set Pi clock).
  function updateClockChip() {
    const chip = $("#clock-chip");
    if (!chip) return;
    const loaded = Boolean(state.status);       // nothing to flag before the first status arrives
    const ok = !loaded || clockOk();
    chip.classList.toggle("off", !ok);
    chip.classList.toggle("warn", !ok);
    const now = clockNow();
    const time = $("#clock-time"), day = $("#clock-day");
    if (time) time.textContent = now == null ? "--:--" : piTime(now);
    if (day) day.textContent = now == null || !loaded ? "—" : piDayLabel(now);
    const p = now == null || !loaded ? null : piParts(now);
    chip.title = p == null ? "Pi clock: waiting for status"
      : `Pi clock: ${MONTHS[p.month]} ${p.day}, ${p.year} ${piTime(now, true)} · ${piZoneLabel()}${ok ? "" : " · not set: use Tonight → Set Pi clock"}`;
  }
  function gatedAttrs(feature = "set the Pi clock first") {
    return clockOk() ? "" : `disabled aria-disabled="true" title="${esc(feature)}"`;
  }
  // Actions that wait on the server (PHD2 start/guide can take ~30–70 s) share one in-flight guard:
  // the tapped button disables, gets aria-busy and a short "…" label until the request ends, and a
  // repeat tap is a no-op. The state lives in `state.pending` (keyed per button, see pendingKeyOf),
  // so a status re-render re-applies the busy state instead of re-enabling the button.
  const PENDING_RESERVED = Symbol("pending");   // blocks a repeat tap while a confirm dialog is open
  function pendingKeyOf(node) {
    const action = node.dataset.action;
    if (action === "watch-mark") return `watch-mark:${node.dataset.mark}`;
    if (action === "start-capture") return `start-capture:${node.dataset.preset}`;
    if (action === "ekos-restart-anyway") return "ekos-restart";
    return action;
  }
  // `confirm` (optional) runs before the busy state: the button is reserved against a repeat tap at
  // once but is not marked busy until the dialog is accepted, so the guard starts after confirmation.
  // On failure the server's message goes through the usual error box and the button re-enables.
  async function runPending(key, label, body, confirm = null) {
    if (state.pending[key]) return false;
    state.pending[key] = PENDING_RESERVED;
    try {
      if (confirm && !(await confirm())) { delete state.pending[key]; return false; }
      state.pending[key] = label;
      state.lastError = null;
      render();
      await body();
    } catch (error) {
      delete state.pending[key];
      showError(error);
      return false;
    }
    delete state.pending[key];
    render();
    return true;
  }
  // One id per watch mark (the server de-duplicates a repeated id or a same-kind mark within 2 s).
  function randomMarkId() {
    const bytes = new Uint8Array(12);
    if (globalThis.crypto?.getRandomValues) globalThis.crypto.getRandomValues(bytes);
    else for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256);
    return Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("");
  }
  // Re-apply the busy state after a render: only nodes whose key is pending with a label change.
  function applyPendingButtons(root) {
    if (typeof state.pending["ekos-restart"] === "string") {   // a restart in flight locks Start/Stop/Restart
      root.querySelectorAll('[data-action="ekos-start"],[data-action="ekos-stop"],[data-action="ekos-restart"],[data-action="ekos-restart-anyway"]').forEach(node => {
        node.disabled = true;
        node.setAttribute("aria-disabled", "true");
      });
    }
    root.querySelectorAll("[data-action]").forEach(node => {
      const label = state.pending[pendingKeyOf(node)];
      if (typeof label !== "string" || !label) return;
      node.disabled = true;
      node.setAttribute("aria-disabled", "true");
      node.setAttribute("aria-busy", "true");
      node.textContent = label;
    });
  }
  // STOP (spec 09 §7.1) comes from server state: a slew cycle that is running (waiting for frames,
  // slewing, settling, solving), a held motion lock, a hold or a step. Hidden when nothing can move.
  function hasMotionPossibility() {
    if (state.hold || state.stepping) return true;
    if (state.status?.nudge?.holding) return true;
    if (motionHeld()) return true;
    return (state.status?.jobs || []).some(job => job.kind === "slew" && ["queued", "running"].includes(job.state));
  }
  // The server owns the nudge arm window (`nudge.armed` / `nudge.left_s`); locally we only ever
  // extend the countdown anchor, and local actions (arm, disarm, STOP) move it forward or clear it.
  function syncNudge(nudge) {
    if (!nudge || nudge.armed !== true) return;
    const left = Number(nudge.left_s);
    state.mountArmedUntil = Math.max(state.mountArmedUntil, Date.now() + (Number.isFinite(left) ? Math.max(0, left) : 0) * 1000);
  }
  function updateStatusStrip() {
    const status = state.status;
    if (!status) return;
    syncNudge(status.nudge);
    if (status.at !== state.lastSampleAt) {
      state.lastSampleAt = status.at;
      const temp = num(status.cpu?.temp_c);
      if (temp != null) state.cpuHistory = [...state.cpuHistory, temp].slice(-720);
      const rms = num(status.phd2?.rms_ra_arcsec);
      if (rms != null && status.phd2?.state === "Guiding") state.rmsHistory = [...state.rmsHistory, rms].slice(-120);
    }
    anchorClock(status.at);
    updateClockChip();
    const temp = Number(status.cpu?.temp_c);
    const hot = Number.isFinite(temp) && temp >= 78;
    const throttled = status.cpu?.throttled_hex && !/^0x0+$/i.test(status.cpu.throttled_hex);
    const cpu = $("#cpu-chip");
    cpu.classList.toggle("warn", !hot && Boolean(throttled));
    cpu.classList.toggle("fail", hot);
    cpu.title = `CPU ${Number.isFinite(temp) ? temp.toFixed(1) : "--.-"} °C · throttle ${status.cpu?.throttled_hex || "unknown"}`;
    $("#cpu-chip span").textContent = Number.isFinite(temp) ? `${temp.toFixed(1)}°` : "--.-°";
    const storage = status.storage || {};
    const free = Number(storage.free_gb);
    const storageText = Number.isFinite(free) ? `${Math.round(free)} GB` : `${storage.buffer_hours ?? "--"} h`;
    // storage.stale: the free-space probe has been stuck on the disk for 5 s or more (a hung SSD)
    $("#storage-chip span").textContent = storage.stale ? "disk?" : storageText;
    $("#storage-chip").title = storage.stale ? `the disk is not answering (last reading ${storage.age_s ?? "?"} s old)` : "";
    const bufferHours = num(storage.buffer_hours);   // only matters when the SSD is absent; null is not 0 h
    $("#storage-chip").classList.toggle("warn", Boolean(storage.stale) || (Number.isFinite(free) ? free < 20 : bufferHours != null && bufferHours < 2));
    // A fifth chip exists only while the mount reports a fault (status.mount.error).
    let mountChip = $("#mount-chip");
    if (mountFault()) {
      if (!mountChip) {
        mountChip = document.createElement("div");
        mountChip.className = "chip fail";
        mountChip.id = "mount-chip";
        mountChip.innerHTML = `${icon("warn", "i")}<span>MOUNT</span>`;
        $("#travel-chip").before(mountChip);
      }
      mountChip.title = String(status.mount?.detail || "Mount stopped tracking");
    } else if (mountChip) {
      mountChip.remove();
    }
    $("#travel-chip span").textContent = leftTime();
    const travelUnknown = status.travel?.left_min == null || !Number.isFinite(Number(status.travel.left_min));
    $("#travel-chip").classList.toggle("off", travelUnknown);
    stopButton.hidden = !hasMotionPossibility();
    updateWakeLock();
  }
  function setOffline(value) {
    $("#network-banner").hidden = !value;
  }
  // Keep the screen awake while a job, a sequence, live view or an unanswered travel prompt is
  // active (spec §3); re-acquired on visibilitychange. Best-effort: WebKit may refuse.
  let wakeLock = null;
  async function updateWakeLock() {
    if (!("wakeLock" in navigator)) return;
    const travel = state.status?.travel?.prompt;
    const active = Boolean(
      state.live ||
      state.status?.ekos?.capture?.state === "Running" ||
      (state.status?.jobs || []).some(job => ["running", "waiting_input"].includes(job.state)) ||
      (travel && !travel.answered && !travel.auto_stopped)
    );
    try {
      if (active && !wakeLock) {
        wakeLock = await navigator.wakeLock.request("screen");
        wakeLock.addEventListener("release", () => { wakeLock = null; });
      } else if (!active && wakeLock) {
        await wakeLock.release();
        wakeLock = null;
      }
    } catch (_) { /* wake lock is optional */ }
  }
  // F19: unread dot on the More tab, driven by the server's alerts_unread (GET /api/alerts marks
  // the list read, so the local list length is not the unread count).
  function updateAlertsDot() {
    const moreTab = document.querySelector('.tab[data-tab="monitor"]');
    const unread = Number(state.status?.alerts_unread) || 0;
    if (moreTab) moreTab.classList.toggle("has-alerts", unread > 0);
  }
  function apiErrorMessage(error) {
    if (error?.payload?.error?.message != null) return String(error.payload.error.message);
    return error?.message || String(error);
  }
  class ApiFailure extends Error {
    constructor(response, payload) {
      super(payload?.error?.message || `${response.status} ${response.statusText}`);
      this.status = response.status;
      this.payload = payload;
    }
  }
  async function api(path, options = {}) {
    const init = { method: options.method || "GET", headers: { Accept: "application/json", ...(options.headers || {}) }, credentials: "same-origin", signal: options.signal };
    if (options.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(options.body);
    }
    const response = await fetch(path.startsWith("/api") ? path : `/api${path}`, init);
    const type = response.headers.get("content-type") || "";
    if (type.includes("application/json")) {
      const data = await response.json();
      if (!response.ok) throw new ApiFailure(response, data);
      return data;
    }
    if (!response.ok) throw new ApiFailure(response, { error: { code: "http_error", message: await response.text(), exit_code: null, detail: null } });
    return response;
  }
  function showError(error, rerender = true) {
    const payload = error?.payload || { error: { code: "network_error", message: apiErrorMessage(error), exit_code: null, detail: null } };
    state.lastError = payload;
    setOffline(error instanceof TypeError || !navigator.onLine);
    if (rerender) render();
  }
  function errorBox() {
    if (!state.lastError) return "";
    const message = state.lastError?.error?.message || "Request failed";
    return `<section class="error-box" role="alert"><strong>${esc(message)}</strong><pre class="log-box">${esc(JSON.stringify(state.lastError, null, 2))}</pre>${/tap Restart KStars\s*$/i.test(message) && !usbDead() ? `<button class="btn2" data-action="ekos-restart" ${gatedAttrs()}>Restart KStars</button>` : ""}<button class="btn2" data-action="dismiss-error">Dismiss</button></section>`;
  }
  function toast(message) {
    const node = $("#toast");
    node.textContent = message;
    node.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => { node.hidden = true; }, 4200);
  }
  // Non-modal on purpose (spec 09 §7.1): a modal <dialog> lives in the top layer above STOP. This one
  // stays under STOP (CSS z-index, own backdrop), so STOP is always tappable and closes it as cancelled.
  function confirmDialog(message, title = "Confirm") {
    $("#confirm-title").textContent = title;
    $("#confirm-message").textContent = message;
    if (typeof dialog.show !== "function") return Promise.resolve(window.confirm(message));
    dialog.returnValue = "";
    document.body.classList.add("dialog-open");
    dialog.show();
    $("#confirm-accept")?.focus();
    return new Promise(resolve => {
      dialog.addEventListener("close", () => {
        document.body.classList.toggle("dialog-open", sheet.open);
        resolve(dialog.returnValue === "confirm");
      }, { once: true });
    });
  }
  function openSheet(html) {
    $("#sheet-body").innerHTML = html;
    sheet.returnValue = "";
    document.body.classList.add("dialog-open");
    if (!sheet.open) sheet.show();
  }
  function closeOverlays() {
    if (dialog.open) dialog.close("cancel");
    if (sheet.open) sheet.close("cancel");
    document.body.classList.remove("dialog-open");
  }
  function unlockAudio() {
    if (state.audioUnlocked) return;
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      state.audio = new AudioCtx();
      state.audio.resume();
      state.audioUnlocked = true;
    } catch (_) { /* Audio is optional on unsupported browsers. */ }
  }
  function playAlertTone() {
    if (!state.audioUnlocked || !state.audio) return;
    try {
      const osc = state.audio.createOscillator();
      const gain = state.audio.createGain();
      osc.frequency.value = 660;
      gain.gain.setValueAtTime(0.04, state.audio.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, state.audio.currentTime + 0.2);
      osc.connect(gain); gain.connect(state.audio.destination); osc.start(); osc.stop(state.audio.currentTime + 0.2);
    } catch (_) { /* Ignore audio-device failures. */ }
  }
  // F6: repeating tone while the travel prompt is open (best-effort; needs unlocked audio).
  function syncTravelTone() {
    const prompt = state.status?.travel?.prompt;
    const wanted = Boolean(prompt && !prompt.answered && !prompt.auto_stopped && state.audioUnlocked);
    if (wanted && !state.travelToneTimer) {
      state.travelToneTimer = setInterval(() => playAlertTone(), 5000);
    } else if (!wanted && state.travelToneTimer) {
      clearInterval(state.travelToneTimer);
      state.travelToneTimer = null;
    }
  }
  // ---- alerts: ordering and stamps -----------------------------------------------------------
  // The list is filled from two places — GET /api/alerts (the server's ring, oldest first) and the
  // live `alert` SSE event (which arrives newest) — so it is always re-sorted here. The order cannot
  // be the stamp: the Pi's clock is set from the phone after boot, so alerts raised before that sync
  // carry a wrong date (September, or the stale power-on date) while later ones carry tonight's.
  //   * same boot -> CLOCK_BOOTTIME (`mono_s`) descending: monotonic, so a clock sync in the middle
  //     of the night cannot scramble it;
  //   * an alert from an earlier boot — its `mono_s` is past this boot's uptime, or it has no
  //     CLOCK_BOOTTIME and its stamp is not tonight's — sorts after this boot's, by its stamp (the
  //     file keeps no boot id, so a stamp is all there is to compare two earlier boots);
  //   * ties by id descending (the server's ids only go up).
  const ALERT_MONO_SLACK_S = 10;    // the status snapshot can trail a live alert by a few seconds
  const ALERT_FRESH_MS = 60000;     // a stamp this close to the server's clock is from this boot
  function alertStampMs(alert) {
    const at = Date.parse(alert?.at);
    return Number.isFinite(at) ? at : -Infinity;
  }
  function alertId(alert) {
    const value = alert?.id == null || alert.id === "" ? NaN : Number(alert.id);
    return Number.isFinite(value) ? value : null;
  }
  // An alert is "earlier" when its stamp cannot belong to this boot: it is older than this boot's
  // start (the Pi clock was not set yet, so it carries a wrong date — September, not tonight), or
  // its CLOCK_BOOTTIME is past this boot's uptime, so it came from an earlier boot.
  function alertEarlier(alert) {
    const uptime = num(state.status?.mono_s);
    const mono = num(alert?.mono_s);
    if (uptime != null && mono != null && mono > uptime + ALERT_MONO_SLACK_S) return true;
    const serverNow = Date.parse(state.status?.at);
    const at = alertStampMs(alert);
    if (uptime == null || !Number.isFinite(serverNow) || at === -Infinity) return false;
    return at < serverNow - uptime * 1000 - ALERT_MONO_SLACK_S * 1000;
  }
  function alertSameBoot(alert) {
    const uptime = num(state.status?.mono_s);
    const mono = num(alert?.mono_s);
    const at = alertStampMs(alert);
    const serverNow = Date.parse(state.status?.at);
    // A stamp within a minute of the server's own clock cannot be a boot old, whatever mono_s says.
    if (Number.isFinite(serverNow) && at !== -Infinity && serverNow - at <= ALERT_FRESH_MS) return true;
    if (uptime == null || mono == null) return !alertEarlier(alert);   // no CLOCK_BOOTTIME: the stamp
    return mono <= uptime + ALERT_MONO_SLACK_S;
  }
  function sortAlerts(list) {
    return [...(list || [])].sort((a, b) => {
      const aBoot = alertSameBoot(a), bBoot = alertSameBoot(b);
      if (aBoot !== bBoot) return aBoot ? -1 : 1;                     // this boot's alerts first
      if (aBoot) {
        const aMono = num(a?.mono_s), bMono = num(b?.mono_s);
        if (aMono != null && bMono != null && aMono !== bMono) return bMono - aMono;
      }
      const aAt = alertStampMs(a), bAt = alertStampMs(b);
      if (aAt !== bAt) return bAt - aAt;
      const aId = alertId(a), bId = alertId(b);
      if (aId != null && bId != null && aId !== bId) return bId - aId;
      return 0;
    });
  }
  function alertRowHtml(alert, repeats = 1) {
    const at = alertStampMs(alert);
    const when = at === -Infinity ? "" : piStamp(at);
    return `<div class="alert-row"><div class="alert-when"><time datetime="${esc(alert?.at || "")}">${when ? esc(when) : na("time unknown")}</time>${alertEarlier(alert) ? `<span class="alert-flag">earlier</span>` : ""}${repeats > 1 ? `<span class="alert-flag alert-repeat">×${repeats}</span>` : ""}</div><span class="alert-msg">${esc(alert?.message || "AstroDragonPi alert")}</span></div>`;
  }
  // The same alert raised again and again in a row (e.g. "PHD2: star lost, guiding resumed") is one
  // row with a ×N count and the newest time, so one noisy source cannot push the rest off the
  // screen (usability 2026-11-19 O3). Only neighbours in the sorted list merge.
  function groupedAlertRows(alerts) {
    const rows = [];
    for (const alert of alerts) {
      const last = rows[rows.length - 1];
      if (last && last.alert.message === alert.message && last.alert.kind === alert.kind && alertEarlier(last.alert) === alertEarlier(alert)) last.repeats++;
      else rows.push({ alert, repeats: 1 });
    }
    return rows.map(row => alertRowHtml(row.alert, row.repeats)).join("");
  }
  function acceptAlert(item) {
    const key = item.id || `${item.kind}:${item.message}:${item.at || ""}`;
    if (state.alertSeen.has(key)) return;
    state.alertSeen.add(key);
    state.alerts = sortAlerts([...state.alerts, { ...item, at: item.at || new Date().toISOString() }]).slice(0, 20);
    if (state.status) state.status.alerts_unread = (Number(state.status.alerts_unread) || 0) + 1;
    playAlertTone();
    updateAlertsDot();
    if ($("#alert-banner").hidden) showAlertBanner(item);
    if (["monitor", "mount", "tonight"].includes(state.screen)) statusTick();   // the list and the tracking_lost card
  }
  function showAlertBanner(item) {
    const node = $("#alert-banner");
    const msg = item.message || "AstroDragonPi alert";
    node.innerHTML = `${icon("warn", "alert-icon")}<div class="alert-copy"><strong>${esc(msg)}</strong></div><button type="button" data-action="dismiss-alert" aria-label="Dismiss alert">${icon("close", "i")}</button>`;
    node.hidden = false;
  }
  function clearAlertBanner() { $("#alert-banner").hidden = true; }
  // ---- jobs: SSE `job` events ----------------------------------------------------------------
  // The server sends flat events {id, kind, state, exit_code, waiting_for}, plus `line` for each
  // console line, and never the job's `result`: that comes from GET /api/jobs/<id>.
  const JOB_TERMINAL = ["succeeded", "failed", "refused", "cancelled"];
  // Put a job (an event's fields or a whole record) into state.jobs; true when something changed.
  // A finished job never goes back to running: responses and replayed events can arrive late.
  function mergeJob(job) {
    if (!job?.id) return false;
    const i = state.jobs.findIndex(j => j.id === job.id);
    if (i < 0) {                                     // newest first, like GET /api/jobs
      const startedAt = j => String(j.started_at || "~");
      const at = state.jobs.findIndex(j => startedAt(j) <= startedAt(job));
      state.jobs.splice(at < 0 ? state.jobs.length : at, 0, job);
      return true;
    }
    const old = state.jobs[i];
    if (JOB_TERMINAL.includes(old.state) && !JOB_TERMINAL.includes(job.state)) return false;
    const next = { ...old, ...job };
    if (JSON.stringify(next) === JSON.stringify(old)) return false;
    state.jobs[i] = next;
    return true;
  }
  // A whole GET /api/jobs list, with the same rule for the jobs already known to be finished.
  function replaceJobs(list) {
    state.jobs = list.map(job => {
      const old = state.jobs.find(j => j.id === job.id);
      return old && JOB_TERMINAL.includes(old.state) && !JOB_TERMINAL.includes(job.state) ? old : job;
    });
  }
  function jobEvent(data) {
    if (!data?.id) return;
    const { line, ...job } = data;
    const known = state.jobs.find(j => j.id === job.id);
    if (known && JOB_TERMINAL.includes(known.state) && (known.result != null || !JOB_TERMINAL.includes(job.state))) return;   // a replay
    const changed = known ? mergeJob(job) : false;
    if (known && !changed && line !== undefined) return;   // one per console line: nothing new
    refetchJob(job.id);                      // unknown, a new state, or a new result
    if (changed) jobsChanged();
  }
  // One request at a time and one per job for a burst of events; an event that lands while its
  // job is being fetched queues it once more, since that answer may be older than the event.
  const jobRefetch = new Set();
  let jobRefetching = false;
  async function refetchJob(id) {
    jobRefetch.add(id);
    if (jobRefetching) return;
    jobRefetching = true;
    while (jobRefetch.size) {
      await new Promise(resolve => setTimeout(resolve, 150));
      for (const next of [...jobRefetch]) {
        jobRefetch.delete(next);
        try {
          const before = JSON.stringify(state.jobs.find(j => j.id === next)?.result ?? null);
          const job = await api(`/jobs/${encodeURIComponent(next)}`);
          if (!mergeJob(job)) continue;
          adoptWhere(job);
          jobsChanged();
          // a new cycle or a finished run also moves the pole-error trend
          if (["slew", "watch", "align"].includes(job.kind) && state.screen.startsWith("align-") && JSON.stringify(job.result ?? null) !== before) loadAlignData();
        } catch (_) { /* pruned, or offline: the next event or list brings it back */ }
      }
    }
    jobRefetching = false;
  }
  // A solve this page is not waiting for (started before a reload, or on another phone).
  function adoptWhere(job) {
    if (job.kind !== "whereami" || job.state !== "succeeded" || job.result?.ra_h == null) return;
    if (state.whereWaiting || state.whereResult || state.whereError) return;
    state.whereJobId = job.id;
    state.whereResult = job.result;
  }
  function jobsChanged() {
    if (state.screen === "jobs" || state.screen.startsWith("align-") || state.screen === "whereami") statusTick();
  }
  function addSseEvent(name, data, id) {
    if (id) {
      state.lastEventId = id;
      localStorage.setItem("adp-last-event-id", id);
    }
    if (name === "status") {
      setStatus(data);
      statusTick();
    } else if (name === "alert") {
      acceptAlert(data);
    } else if (name === "job") {
      jobEvent(data);
    } else if (name === "liveview") {
      const viewState = data.state;
      if (viewState === "stopped" || viewState === "error") state.live = false;
      else if (viewState) state.live = true;
      if (Number(data.interval_ms) > 0) state.liveIntervalMs = Number(data.interval_ms);
      if (viewState === "paused" || viewState === "pausing") state.focusPaused = true;
      else if (["started", "streaming", "resumed", "settings", "frame"].includes(viewState)) state.focusPaused = false;
      if (!state.live || state.focusPaused) stopFramePoll();
      if (viewState === "resumed" && state.focusMessage.includes("live view resuming…")) state.focusMessage = state.focusMessage.replace("live view resuming…", "live view resumed.");
      if (viewState === "frame") {
        state.liveSeq = Number(data.seq ?? state.liveSeq);
        state.depthBits = Number(data.depth_bits) || null;
        state.liveMetrics = {
          seq: state.liveSeq,
          hfr: data.hfr_px == null ? "—" : Number(data.hfr_px).toFixed(2),
          fwhm: data.fwhm_arcsec == null ? "—" : Number(data.fwhm_arcsec).toFixed(1),
          peak: data.peak_adu == null ? "—" : Number(data.peak_adu).toLocaleString("en-US"),
          depth: state.depthBits,
          saturated: data.saturated === true || ["1", "true"].includes(String(data.saturated).toLowerCase())
        };
      }
      if (viewState === "error" && data.message) toast(data.message);
      if (viewState === "frame") updateFocusFrame();
      else if (state.screen === "focus" || state.screen === "whereami" && state.focusPaused) render();
      if (["started", "resumed", "streaming"].includes(viewState) && state.screen === "focus" && state.live && !state.focusPaused) startFramePoll();
    }
  }
  function parseSseBlock(block) {
    let event = "message", id = null, data = "";
    for (const line of block.split(/\r?\n/)) {
      if (!line || line.startsWith(":")) continue;
      const colon = line.indexOf(":");
      const key = colon < 0 ? line : line.slice(0, colon);
      const value = colon < 0 ? "" : line.slice(colon + 1).replace(/^ /, "");
      if (key === "event") event = value;
      else if (key === "id") id = value;
      else if (key === "data") data += (data ? "\n" : "") + value;
    }
    if (data) {
      try { addSseEvent(event, JSON.parse(data), id); } catch (_) { /* Ignore malformed server events. */ }
    }
  }
  async function sseLoop() {
    if (state.sseRunning || document.hidden) return;
    state.sseRunning = true;
    const generation = ++state.sseGeneration;
    while (!document.hidden && generation === state.sseGeneration) {
      const controller = new AbortController();
      state.sseAbort = controller;
      try {
        const response = await fetch("/api/events", { headers: { Accept: "text/event-stream", "Last-Event-ID": state.lastEventId }, cache: "no-store", signal: controller.signal });
        if (!response.ok || !response.body) throw new Error(`SSE ${response.status}`);
        setOffline(false);
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        while (!document.hidden && generation === state.sseGeneration) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          let boundary;
          while ((boundary = buffer.indexOf("\n\n")) >= 0) {
            parseSseBlock(buffer.slice(0, boundary));
            buffer = buffer.slice(boundary + 2);
          }
        }
      } catch (error) {
        if (error.name !== "AbortError" && generation === state.sseGeneration) setOffline(true);
      }
      if (state.sseAbort === controller) state.sseAbort = null;
      if (!document.hidden && generation === state.sseGeneration) await new Promise(resolve => setTimeout(resolve, 1200));
    }
    if (state.sseGeneration === generation) state.sseRunning = false;
  }
  function stopSse() {
    state.sseGeneration++;
    if (state.sseAbort) state.sseAbort.abort();
    state.sseAbort = null;
    state.sseRunning = false;
  }
  async function refreshStatus() {
    try {
      setStatus(await api("/status"));
      const view = state.status?.liveview;
      if (view && typeof view.running === "boolean") {
        state.live = view.running;
        state.focusPaused = view.paused === true;
        if (typeof view.color === "boolean") state.color = view.color ? "colour" : "night";
      } else {
        const cameraLock = state.status?.locks?.camera;
        if (cameraLock && /live.?view/i.test(String(cameraLock))) state.live = true;
        else if (cameraLock == null && state.screen === "focus") state.live = false;
      }
      if (Number(view?.interval_ms) > 0) state.liveIntervalMs = Number(view.interval_ms);
      setOffline(false);
      statusTick();
      if (state.screen === "focus" && state.live && !state.focusPaused) startFramePoll();
      else if (state.screen === "focus") stopFramePoll();
    } catch (error) {
      setOffline(true);
      if (!state.status) showError(error, true);
    }
  }
  async function loadAlerts() {
    try {
      const data = await api("/alerts");           // marks them read server-side
      state.alerts = sortAlerts(Array.isArray(data.alerts) ? data.alerts : []);
      markAlertsRead();
      if (state.screen === "monitor") render();   // the Monitor list is rendered from state.alerts
    } catch (error) { /* alerts are best-effort */ }
  }
  async function loadPreflight() {
    if (state.preflightLoaded) return;
    state.preflightLoaded = true;
    try {
      const data = await api("/preflight/last");
      if (data && data.checks) { state.preflight = data; state.preflightStale = data.stale === true; render(); }
    } catch (error) { if (error.status !== 404) showError(error); }
  }
  async function loadHelp() {
    if (state.helpLoaded) return;
    state.helpLoaded = true;
    try {
      const response = await fetch("/help.md", { credentials: "same-origin", cache: "no-cache" });
      if (!response.ok) throw new Error(`Help guide unavailable (${response.status})`);
      state.helpMarkdown = await response.text();
      if (state.screen === "help") render();
    } catch (error) {
      state.helpLoaded = false;
      showError(error);
    }
  }
  function navigate(screen, setHash = true) {
    const canonical = routeAliases[String(screen).toLowerCase()] || screen;
    state.screen = canonical;
    state.lastError = null;
    state.roughOpen = false;
    if (canonical !== "image-setup" && canonical !== "image-saved") dropPreconditions();
    clearAlertBanner();
    if (setHash) history.replaceState(null, "", `${location.pathname}${location.search}#${canonical}`);
    render();
    if (canonical === "mount") loadMount();
    if (canonical === "image-setup" || canonical === "image-saved") loadSequences();
    const jobsLoaded = canonical === "jobs" || canonical.startsWith("align-") || canonical === "whereami" ? loadJobs() : Promise.resolve();
    if (canonical.startsWith("align-")) jobsLoaded.then(loadAlignData);
    if (canonical.startsWith("align-")) loadGps();
    if (canonical === "whereami") loadExistingWhere();
    if (canonical === "end") checkShutdown();
    if (canonical === "tonight") loadPreflight();
    if (canonical === "monitor") loadAlerts();
    if (canonical === "help") loadHelp();
    if (canonical === "focus" && state.live && !state.focusPaused) startFramePoll();
    else stopFramePoll();
  }
  function commonTitle(title, back = null, right = "") {
    return `<div class="title-row ${back ? "start" : ""}">${back ? `<button class="back-button" type="button" data-action="back" data-screen="${esc(back)}" aria-label="Back">${icon("back")}</button>` : ""}<h1 class="${back ? "small" : ""}">${esc(title)}</h1>${right}</div>`;
  }
  function whereButton({ caption = "", width = "" } = {}) {
    const availability = state.status?.whereami;
    const clockLocked = !clockOk();
    const disabled = clockLocked || availability?.available === false;
    const reason = clockLocked ? (state.status?.clock?.detail || "set the Pi clock first") : (availability?.reason || "");
    const plan = availability?.frame_plan;
    const shownCaption = caption || (plan?.source === "burst" && plan.burst != null ? `uses burst ${plan.burst}` : "");
    const style = width ? ` style="width:${width}"` : "";
    const desc = disabled && reason ? ` aria-describedby="where-motion-reason"` : "";
    return `<button type="button" class="where-button btn-whereami" data-action="whereami"${disabled ? " disabled" : ""}${desc}${style}>${icon("crosshair")}<span>Where am I?</span>${shownCaption ? `<span class="caption">${esc(shownCaption)}</span>` : ""}</button>${disabled && reason ? `<span id="where-motion-reason" class="where-reason">${esc(reason)}</span>` : ""}`;
  }
  // ---- GPS and the observing site (frozen server contract) -------------------------------------
  // status.gps and status.site both exist on the current server; an older one has neither, which
  // reads as "no GPS" and the default balcony site. A fresh GET /api/gps (taken on entering an align
  // screen) is preferred until the next status carries its own block (see setStatus).
  function gpsBlock() { return state.gpsFresh || state.status?.gps || null; }
  function gpsDetail() { return gpsBlock()?.detail || "gpsd not read yet"; }
  function siteBlock() { return state.status?.site || null; }
  function latText(value) { return `${Math.abs(value).toFixed(2)}° ${value >= 0 ? "N" : "S"}`; }
  function lonText(value) { return `${Math.abs(value).toFixed(2)}° ${value >= 0 ? "E" : "W"}`; }
  // "Balcony (default)", or "GPS 46.12° N, 74.90° W, 250 m · set 21:40" (the height is dropped when
  // the fix has none; the set stamp uses the same Pi-zone formatting as the rest of the app).
  function siteValueText() {
    const site = siteBlock();
    if (!site || site.source !== "gps") return "Balcony (default)";
    const lat = num(site.lat), lon = num(site.lon), height = num(site.height_m);
    if (lat == null || lon == null) return "Balcony (default)";
    const setMs = Date.parse(site.set_at);
    const setPart = Number.isFinite(setMs) ? ` · set ${piTime(setMs)}` : "";
    const prefix = site.auto ? "GPS (auto)" : "GPS";
    return `${prefix} ${latText(lat)}, ${lonText(lon)}${height == null ? "" : `, ${Math.round(height)} m`}${setPart}`;
  }
  // One shared Site row for every align mode: label, value, the two actions, and the gpsd reason
  // whenever there is no 3D fix to store.
  function siteRowHtml() {
    const gps = gpsBlock();
    const isDefault = !siteBlock() || siteBlock().source !== "gps";
    const canUseGps = gps?.state === "3d";
    return `<section class="card compact stack site-row" aria-label="Observing site">
      <div class="row between"><span class="label">Site</span><span class="mono tiny site-value">${esc(siteValueText())}</span></div>
      <div class="row wrap site-actions"><button class="btn2 compact" type="button" data-action="site-gps"${canUseGps ? "" : " disabled"}>Use current location</button><button class="btn2 compact${isDefault ? " on" : ""}" type="button" data-action="site-default"${isDefault ? ' disabled aria-pressed="true"' : ""}>${isDefault ? "Default in use" : "Use default"}</button></div>
      ${canUseGps ? "" : `<p class="tiny site-note">${esc(gpsDetail())}</p>`}</section>`;
  }
  function gpsLineHtml() {
    // Owner request 2026-11-17: the site follows the first good fix by itself; say so on Tonight.
    const auto = siteBlock()?.source === "gps" && siteBlock()?.auto;
    const note = auto ? " · site follows GPS automatically" : "";
    const detail = String(gpsDetail() || "").replace(/^GPS\s+/i, "");   // the label already says GPS
    return `<p class="gps-line tiny"><span class="label">GPS</span><span class="mono">${esc(detail + note)}</span></p>`;
  }
  function routeNav() {
    const active = ["align-slew", "align-watch", "align-timelapse", "align-result"].includes(state.screen) ? "align-slew" :
      ["image-setup", "image-saved", "image-running"].includes(state.screen) ? "image-running" :
      ["mount", "guide", "jobs", "end", "whereami", "monitor", "help"].includes(state.screen) ? "monitor" : state.screen;
    document.querySelectorAll(".tab").forEach(tab => {
      const on = tab.dataset.tab === active;
      tab.classList.toggle("on", on);
      if (on) tab.setAttribute("aria-current", "page"); else tab.removeAttribute("aria-current");
    });
  }
  function noStatusMessage() { return state.status ? "" : `<p class="inline-note">Waiting for system status…</p>`; }
  // ---- the night checklist (status.night, spec Part 3.1) --------------------------------------
  // One row per Part 1 step, in order. The server owns the states; the app only renders them.
  // A server without status.night still gets the same rows from local status (nightFallback).
  const NIGHT_STEPS = [
    ["clock", "Pi clock"], ["preflight", "Preflight"], ["ekos", "Ekos & PHD2"], ["site", "Site"],
    ["focus", "Focus"], ["alignment", "Polar alignment"], ["travel", "Platform at START"],
    ["position", "Position sync"], ["guiding", "Guiding"]
  ];
  const NIGHT_TITLES = Object.fromEntries(NIGHT_STEPS);
  function nightBlock() { return state.status?.night || null; }
  // The local stand-in for status.night: same shape, derived from what the app already has.
  function nightFallback(key) {
    const status = state.status || {};
    const ekos = status.ekos || {}, mount = status.mount || {}, phd = status.phd2 || {};
    if (key === "clock") return { state: status.clock?.ok ? "done" : "attention", detail: status.clock?.detail || "set the Pi clock first" };
    if (key === "preflight") {
      const checks = state.preflight?.checks;
      if (!Array.isArray(checks) || !checks.length || state.preflight.exit_code == null) return { state: "todo", detail: "not run yet" };
      return checks.some(c => String(c.status || "").toUpperCase() === "FAIL")
        ? { state: "attention", detail: "a check failed" } : { state: "done", detail: "no FAIL" };
    }
    if (key === "ekos") {
      if (!ekos.connected) return { state: ekos.running ? "todo" : "todo", detail: ekos.running ? "connecting…" : "not started" };
      if (mountDown()) return { state: "attention", detail: mountDetail() || "mount not connected" };
      if (mountFault()) return { state: "attention", detail: String(mount.error) };
      if (mount.tracking === false) return { state: "attention", detail: "tracking is off" };
      return { state: "done", detail: "mount and camera connected" };
    }
    if (key === "site") return { state: status.site ? "done" : "todo", detail: siteValueText() };
    if (key === "focus") {
      const best = num(status.liveview?.best_hfr_tonight_px);
      return best != null ? { state: "done", detail: `best ${best.toFixed(2)} px` } : { state: "todo", detail: "" };
    }
    if (key === "alignment") return { state: "todo", detail: "" };
    if (key === "travel") { const left = travelLeft(); return left != null ? { state: "done", detail: `${Math.floor(left)} min left` } : { state: "todo", detail: "not reset this boot" }; }
    if (key === "position") { const pos = status.mount?.position; return pos && pos.synced ? { state: "done", detail: pos.reason || "" } : { state: "todo", detail: pos?.reason || "" }; }
    if (key === "guiding") return { state: phd.state === "Guiding" ? "done" : phd.running ? "todo" : "skip", detail: phd.state || "PHD2 not started (optional)" };
    if (key === "ready") return { state: nightLocalMissing().length ? "todo" : "done", detail: "" };
    return { state: "todo", detail: "" };
  }
  function nightStep(key) {
    const step = nightBlock()?.[key];
    if (step && typeof step === "object" && typeof step.state === "string") return step;
    return nightFallback(key);
  }
  function nightLocalMissing() {
    return NIGHT_STEPS.filter(([key]) => ["todo", "attention"].includes(nightFallback(key).state)).map(([key]) => key);
  }
  function nightMissing() {
    const ready = nightBlock()?.ready;
    if (Array.isArray(ready?.missing) && ready.missing.length) return ready.missing;
    return nightLocalMissing();
  }
  // The step that is next: the first one not done and not optional (Part 1 order). Only that row
  // says "Next" and gets the filled button; later open steps say "To do" (usability 2026-11-19 U1).
  function nightNextKey() {
    const ready = nightBlock()?.ready;
    if (ready && String(ready.state) === "done") return "ready";
    return nightMissing()[0] || "ready";
  }
  function nightBadge(key, step) {
    const stateName = ["done", "todo", "attention", "skip"].includes(String(step?.state)) ? String(step.state) : "todo";
    const label = key === "ready" ? (stateName === "done" ? "Ready" : "Waiting")
      : stateName === "todo" ? (key === nightNextKey() ? "Next" : "To do")
      : { done: "Done", attention: "Attention", skip: "Optional" }[stateName];
    return `<span class="badge night-state state-${stateName}">${esc(label)}</span>`;
  }
  // The row's one action button: filled on the next step, outlined everywhere else, so the eye
  // goes to the one thing to do now (U2).
  function nightButton(key, attrs, label) {
    const primary = key === nightNextKey() || nightStep(key).state === "attention";
    return `<button class="${primary ? "btn" : "btn2"}" ${attrs}>${label}</button>`;
  }
  // One checklist row: title and its button, then the state badge with the one-line detail (the
  // server's sentence when it has one; an explicit `detail` overrides it), then any extra lines.
  // The badge sits on the detail line, not in a column of its own, so a 375 px row keeps the
  // title on one line beside its button (U3).
  function nightRowHtml(key, title, { action = "", extra = "", detail = null } = {}) {
    const step = nightStep(key);
    const text = detail != null ? detail : step.detail;
    const cls = step.state === "attention" ? "night-attention" : "muted";
    const next = key === nightNextKey() && key !== "ready";
    return `<section class="card compact night-row${next ? " night-next" : ""}" id="night-row-${esc(key)}" data-night-step="${esc(key)}"><div class="night-head"><h2>${title}</h2>${action}</div><p class="night-status tiny">${nightBadge(key, step)}${text ? `<span class="${cls}">${esc(text)}</span>` : ""}</p>${extra}</section>`;
  }
  // "Next: <step>" with the step's own sentence; tapping it scrolls to the row (U4).
  function nightReadyHtml() {
    const next = nightNextKey();
    if (next === "ready") return `<section class="card compact row night-ready strong" id="night-ready" role="status">${icon("check")}<strong class="grow">Ready to image</strong></section>`;
    const detail = nightStep(next).detail;
    return `<button type="button" class="card compact row night-ready" id="night-ready" data-action="night-next" data-step="${esc(next)}">${icon("warn")}<span class="grow stack" style="gap:2px"><span>Next: <strong>${esc(NIGHT_TITLES[next] || next)}</strong></span>${detail ? `<span class="tiny muted">${esc(detail)}</span>` : ""}</span>${icon("chevron")}</button>`;
  }
  function preflightHtml() {
    // Step 2 of the checklist; the full FAIL/WARN/PASS detail stays inside the row.
    const runButton = label => nightButton("preflight", 'data-action="preflight"', label);
    // Not run until a run has produced checks (the server answers {checks: [], at: null} when none has).
    const ran = Array.isArray(state.preflight?.checks) && state.preflight.checks.length > 0 && state.preflight.exit_code != null;
    if (!ran) return nightRowHtml("preflight", "Preflight", { action: runButton("Run preflight"), detail: "Not run yet" });
    if (state.preflightStale) {
      const when = state.preflight.at ? new Date(state.preflight.at).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "unknown";
      return nightRowHtml("preflight", "Preflight", { action: runButton("Run preflight"), detail: `Not run yet tonight · last run ${when}` });
    }
    const checks = state.preflight.checks;
    const counts = { PASS: 0, WARN: 0, FAIL: 0 };
    checks.forEach(c => { const key = String(c.status || "").toUpperCase(); if (counts[key] != null) counts[key]++; });
    const detailOf = check => typeof check.detail === "string" ? check.detail : JSON.stringify(check.detail ?? "");
    const rowsFor = status => checks.filter(c => String(c.status || "").toUpperCase() === status);
    const problem = check => {
      const iconName = String(check.status || "WARN").toUpperCase() === "PASS" ? "check" : "warn";
      const fix = check.fix || check.readme_fix || "See README.md §11 for the corrective action.";
      return `<li><span aria-hidden="true">${icon(iconName)}</span><details><summary>${esc(`${check.check}: ${detailOf(check)}`)}</summary><p class="inline-note">${esc(fix)}</p></details></li>`;
    };
    const passed = rowsFor("PASS");
    const passGroup = passed.length ? `<li><details><summary>${passed.length} PASS${counts.WARN || counts.FAIL ? "" : " · all clear"}</summary><div class="stack" style="gap:6px;padding-top:6px">${passed.map(check => `<div class="status-line"><span aria-hidden="true">${icon("check")}</span><span class="mono">${esc(`${check.check}: ${detailOf(check)}`)}</span></div>`).join("")}</div></details></li>` : "";
    const at = state.preflight.at ? Date.parse(state.preflight.at) : NaN;
    const ageMin = Number.isFinite(at) ? Math.max(0, Math.round((Date.now() - at) / 60000)) : null;
    const ageText = ageMin == null ? "" : ageMin < 1 ? "run just now" : `run ${ageMin} min ago`;
    const countRow = `<div class="row">${Object.entries(counts).map(([k,v]) => `<span class="badge ${k === "FAIL" && v ? "fill" : ""}">${v} ${k}</span>`).join("")}</div>`;
    const list = `<ul class="status-list">${[...rowsFor("FAIL"), ...rowsFor("WARN")].map(problem).join("")}${passGroup}</ul>`;
    // A FAIL keeps the list open; a clean run (WARNs are information) folds it so the next step
    // stays on screen (U5).
    const body = counts.FAIL ? list : `<details class="preflight-fold"><summary class="tiny">${counts.WARN ? `${counts.WARN} WARN to read` : "all checks passed"} · show</summary>${list}</details>`;
    return nightRowHtml("preflight", "Preflight", { action: runButton("Run again"), detail: ageText || null, extra: `${countRow}${body}` });
  }
  // One "label · value" line inside a row: the label shrinks, the value never wraps.
  function kvLine(label, value) {
    return `<div class="kv tiny"><span class="kv-label">${esc(label)}</span><span class="mono kv-value">${esc(value)}</span></div>`;
  }
  function tonightHtml() {
    const ekos = state.status?.ekos || {};
    const phd = state.status?.phd2 || {};
    const mountLost = mountDown() && Boolean(ekos.running);   // before Start Ekos, "not started" says it
    const lostActions = mountLost ? mountActionsHtml(mountDetail()) : "";   // may lead with Restart KStars
    // 1. Clock: automatic (DS3231 at boot, GPS/NTP once one locks); "Set from this phone" is the fallback.
    const clockText = !clockOk() ? (state.status?.clock?.detail || "The Pi clock must be set before operating tools.")
      : state.clockResult ? `Set from this phone ${state.clockResult.after || ""}${state.clockResult.offset_s != null ? ` · offset ${Number(state.clockResult.offset_s).toFixed(1)} s` : ""}`
      : (state.status?.clock?.detail || "clock OK");
    const clockRow = nightRowHtml("clock", "Pi clock", { action: clockOk() ? "" : nightButton("clock", 'data-action="clock"', "Set from this phone"), detail: clockText });
    // 3. Ekos & PHD2. The PHD2 status stays here; its buttons live on the Guiding row. Restart
    // KStars is a repair, so it shows only once Ekos runs, small and outlined (U6).
    const restartLine = !ekos.running || lostActions.includes('data-action="ekos-restart"') || usbDead() ? ""
      : `<div class="row between tiny restart-line"><span class="muted">Stuck or after a USB blip:</span><button class="btn2 compact" data-action="ekos-restart" ${gatedAttrs()}>Restart KStars</button></div>`;
    const ekosExtra = `${ekos.running ? kvLine("Ekos · ADP Platform", mountLost ? "mount not connected" : ekos.connected ? "mount ✓ camera ✓" : "connecting…") : ""}
      ${mountLost ? `<p class="body-copy mount-detail">${esc(mountDetail() || "The Pi cannot reach the mount.")}</p>${lostActions}` : ""}
      ${kvLine("PHD2 · ASI120MM", phd.state || "stopped")}${restartLine}`;
    const ekosRow = nightRowHtml("ekos", "Ekos &amp; PHD2", { action: !ekos.running ? nightButton("ekos", `data-action="ekos-start" ${gatedAttrs()}`, "Start Ekos") : "", extra: ekosExtra });
    // 4. Site: the GPS line above carries the fix; adopting it is the row's only action. With a fix
    // in hand the default is a choice, not "no GPS fix" (U9).
    const fixReady = gpsBlock()?.state === "3d" && siteBlock()?.source !== "gps";
    const siteRow = nightRowHtml("site", "Site", { action: fixReady ? nightButton("site", 'data-action="site-gps"', "Use current location") : "",
      detail: fixReady ? "Balcony default in use. GPS has a fix: tap Use current location to use it." : null });
    // 5 + 9. Focus: rough focus and the final focus share tonight's best-HFR record. The button
    // starts live view itself (it used to only open the screen, U7).
    const focusRow = nightRowHtml("focus", `Focus <span class="muted tiny">rough and final</span>`, { action: nightButton("focus", 'data-action="focus-live"', state.live ? "Open Focus" : "Start live view") });
    // 6. Polar alignment.
    const alignmentRow = nightRowHtml("alignment", "Polar alignment", { action: nightButton("alignment", 'data-action="nav" data-screen="align-slew"', "Open Align") });
    // 7. Platform at START: the travel reset starts the 71-minute window.
    const travel = state.status?.travel || {};
    const basis = travel.basis === "mount" ? "from the mount" : "from the clock";
    const travelDetail = travel.left_min != null ? `${Math.floor(Number(travel.left_min))} min left · ${basis}` : "not reset this boot";
    const travelRow = nightRowHtml("travel", "Travel", { action: nightButton("travel", `data-action="travel-reset" ${gatedAttrs()}`, "Platform is at START"), detail: travelDetail });
    // 8. Position sync: solve, then Sync Ekos on the Where am I screen. A disabled button says why
    // in words (a title attribute never shows on a phone, U8).
    const whereAvail = state.status?.whereami;
    const whereDisabled = !clockOk() || whereAvail?.available === false;
    const whereReason = whereAvail?.reason || "";
    const positionRow = nightRowHtml("position", "Position sync", { action: nightButton("position", `data-action="whereami" ${whereDisabled ? "disabled" : ""}`, "Where am I"),
      extra: whereDisabled && whereReason ? `<p class="tiny muted where-row-reason">${esc(whereReason)}</p>` : "" });
    // 10. Guiding: settle state and the Recalibrate button live on the Guide screen.
    const guidingButton = !phd.running ? nightButton("guiding", `data-action="phd2-start" ${gatedAttrs()}`, "Start PHD2")
      : guidingActive(phd) ? nightButton("guiding", 'data-action="nav" data-screen="guide"', "Open Guide")
      : nightButton("guiding", `data-action="phd2-guide" ${gatedAttrs()}`, "Start guiding");
    const guidingRow = nightRowHtml("guiding", "Guiding", { action: guidingButton });
    // 11. Image.
    const imageRow = nightRowHtml("ready", "Image", { action: nightButton("ready", 'data-action="nav" data-screen="image-running"', "Open Image"),
      detail: nightNextKey() === "ready" ? "every step is done: pick a sequence" : "the steps above come first; you can still start" });
    return `${commonTitle("Tonight", null, `<span class="mono muted tiny">AstroDragonPi · ${esc(location.hostname || "10.42.0.1")}</span>`)}
      ${nightReadyHtml()}
      ${gpsLineHtml()}
      ${clockRow}
      ${preflightHtml()}
      ${ekosRow}${restartKstarsHtml()}${mountFaultHtml()}${trackingLostHtml()}
      ${siteRow}${focusRow}${alignmentRow}${travelRow}${autoStopHtml()}${positionRow}${guidingRow}${imageRow}
      ${errorBox()}${noStatusMessage()}`;
  }
  function alignModeNav(current) {
    return `<nav class="seg" aria-label="Alignment method"><button data-action="nav" data-screen="align-slew" class="${current === "align-slew" ? "on" : ""}" aria-pressed="${current === "align-slew"}">Slew</button><button data-action="nav" data-screen="align-watch" class="${current === "align-watch" ? "on" : ""}" aria-pressed="${current === "align-watch"}">Watch</button><button data-action="nav" data-screen="align-timelapse" class="${current === "align-timelapse" ? "on" : ""}" aria-pressed="${current === "align-timelapse"}">Timelapse</button></nav>`;
  }
  function captureEditor(preset) {
    if (!state.captureEdit || state.capturePreset !== preset) return "";
    const values = state.alignSettings?.[preset] || { exposure: 1, gain: 260, offset: 10, frames: preset === "align" ? 5 : 3, interval: preset === "watch" ? 240 : 15, bursts: 2 };
    const fields = [["exposure", "Exposure s"], ["gain", "Gain"], ["offset", "Offset"], ["frames", "Frames/burst"], ["interval", "Interval s"], ["bursts", "Bursts"]];
    return `<form id="capture-form" class="card compact grid3"><input type="hidden" name="preset" value="${preset}">${fields.map(([key, label]) => `<label class="field"><span class="label">${label}</span><input name="${key}" inputmode="decimal" value="${esc(values[key])}"></label>`).join("")}<button type="button" class="btn2" style="grid-column:1/-1" data-action="save-capture">Save settings</button></form>`;
  }
  function latestJob(kinds, test = () => true) {
    return state.jobs.find(job => kinds.includes(job.kind) && test(job));
  }
  function slewPhaseList(active) {
    const phases = [["frames A", "Frames before (A)"], ["slewing", "Slewing"], ["settling", "Settle"], ["frames B", "Frames after (B)"], ["solving", "Solve and advise"]];
    if (!active) return na("no slew cycle running");
    if (active.state === "waiting_input") return `<p class="inline-note">Waiting for you: run the next cycle when ready.</p>`;
    const current = phases.findIndex(([key]) => key === active.waiting_for);
    const rows = phases.map(([, label], i) => {
      const done = current >= 0 && i < current, now = i === current;
      return `<div class="row"><span class="dot ${done ? "done" : now ? "now" : ""}">${done ? icon("check") : i + 1}</span><span class="grow ${now ? "" : "muted"}">${now ? `<strong>${esc(label)}</strong>` : esc(label)}</span></div>`;
    }).join("");
    return rows + (current < 0 ? `<p class="tiny">${na(`phase ${active.waiting_for || active.state}`)}</p>` : "");
  }
  function captureLine(preset, capture) {
    const s = state.alignSettings?.[preset];
    const detail = s ? `${esc(s.frames)} × ${esc(s.exposure)} s every ${esc(s.interval)} s · gain ${esc(s.gain)} · offset ${esc(s.offset)}` : na("capture settings not loaded");
    const bursts = Array.isArray(capture?.result?.bursts) ? capture.result.bursts.length : null;
    const title = capture ? `Capture running${bursts != null ? ` · ${bursts} burst${bursts === 1 ? "" : "s"} saved` : ""}` : `${preset[0].toUpperCase()}${preset.slice(1)} capture preset`;
    return `<section class="card compact row"><span class="status-dot"></span><div class="grow stack" style="gap:2px"><strong style="font-size:14px">${esc(title)}</strong><span class="mono muted tiny">${detail}</span></div><button class="btn2 compact" data-action="edit-capture" data-preset="${preset}">Edit</button></section>`;
  }
  function alignSlewHtml() {
    const active = latestJob(["slew"], j => ["running", "waiting_input", "queued"].includes(j.state));
    const last = latestJob(["slew"], j => j.result?.last_cycle);
    const capture = latestJob(["capture"], j => ["running", "queued"].includes(j.state));
    const cycle = (active || last)?.result?.last_cycle;
    const label = active?.params?.label || "";
    const pos = num(state.status?.travel?.position_deg);
    const platform = pos == null ? na(state.status?.travel?.reason || "travel not reset") : `<div class="row between"><span class="label">Platform · estimate</span><span class="mono tiny">${pos.toFixed(1)}° of 17.8°</span></div><div class="progress"><span style="width:${Math.max(0, Math.min(100, pos / 17.8 * 100)).toFixed(0)}%"></span></div><div class="row between tiny muted"><span>START (east)</span><span>END</span></div>`;
    return `<div class="title-row"><h1>Align</h1>${alignModeNav("align-slew")}</div>${mountDownCard()}${siteRowHtml()}
      <div class="row between"><strong style="font-size:17px">${label ? esc(label) : "Slew alignment"}${active ? ` · cycle ${esc((active.result?.cycles?.length || 0) + (active.state === "waiting_input" ? 0 : 1))}` : ""}</strong><span class="mono muted tiny">pole error ${shown(num(cycle?.pole_error_deg), "no reading yet", v => `${v.toFixed(2)}°`)}</span></div>
      ${captureLine("slew", capture)}
      ${captureEditor("slew")}
      <section class="card compact stack" aria-label="Cycle progress">${slewPhaseList(active)}</section>
      <section class="card compact stack">${platform}</section>
      ${cycle ? `<button class="list-row nav-row" data-action="nav" data-screen="align-result"><span class="grow">Last result · cycle ${esc(cycle.cycle ?? "")}</span><span>›</span></button>` : ""}
      <div class="where-slew-wrap">${whereButton({ width: "258px" })}</div>
      ${capture ? "" : `<div class="where-slew-wrap"><button class="btn2" data-action="start-capture" data-preset="slew" ${gatedAttrs()}>Start capture</button></div>`}
      ${active ? `<button class="btn" data-action="slew-cycle" ${gatedAttrs()}>Run next cycle</button>` : `<button class="btn" data-action="slew-start" ${gatedAttrs()}>Start slew alignment</button>`}${errorBox()}`;
  }
  // The toolkit's own verdict (pw.advise): move = mm first with degrees for reference; the other
  // statuses (aligned, no_move, withheld, unavailable) show the toolkit's reason verbatim.
  function adviceHtml(status, reason, move) {
    if (!status) return `<section class="card stack">${na("no advice yet")}</section>`;
    if (status === "move" && move) {
      const row = (part, iconName, title) => part && part.direction ? `<div class="row"><span class="hub-link" style="width:44px;height:44px;padding:0;align-items:center">${icon(iconName)}</span><div class="grow"><strong>${esc(title)}</strong><p class="mono muted tiny">${shown(num(part.deg), "degrees not reported", v => `${v.toFixed(2)}°`)}</p></div><strong class="mono" style="font-size:30px">${shown(num(part.mm), "no mm", v => `${v.toFixed(0)} mm`)}</strong></div>` : "";
      const rows = row(move.tilt, "up", `${move.tilt?.direction || ""} the north end`) + row(move.heading, "rotate", `Swing north end ${move.heading?.direction || ""}`);
      const texts = ["heading", "tilt"].map(key => move[key]?.text).filter(Boolean);
      return `<section class="card strong stack"><span class="label">Make this one move</span>${rows || na("no component to move")}</section>${texts.length ? `<details class="card compact"><summary>Toolkit advice, verbatim</summary><p class="mono tiny" style="margin-top:8px;line-height:1.45">${texts.map(esc).join("<br>")}</p></details>` : ""}`;
    }
    const title = { aligned: "Aligned", no_move: "No move needed", withheld: "Correction withheld", unavailable: "No reading" }[status] || status;
    return `<section class="card strong stack"><span class="label">${esc(title)}</span><p class="body-copy">${reason ? esc(reason) : na("the toolkit gave no reason")}</p></section>`;
  }
  function alignResultHtml() {
    const job = latestJob(["slew", "align"], j => (j.kind === "slew" && j.result?.last_cycle) || (j.kind === "align" && j.result?.output_dir && j.state !== "running"));
    if (!job) return `${commonTitle("Result", "align-slew")}<section class="card stack">${na("no alignment result yet")}</section><button class="btn2" data-action="nav" data-screen="align-slew">Back to Align</button>${errorBox()}`;
    const points = (state.alignTrend?.points || []).map(p => p.pole_error_deg).map(v => Array.isArray(v) ? v[0] : v);
    const trend = sparkline(points, "Pole error trend", "trend after two readings", 60);
    if (job.kind === "slew") {
      const c = job.result.last_cycle;
      return `${commonTitle(`Cycle ${c.cycle ?? ""} result`, "align-slew", `<span class="mono muted tiny">${esc(job.params?.label || "")}</span>`)}
      <section class="card compact stack"><span class="label">Pole error</span><strong class="mono" style="font-size:56px;line-height:1">${shown(num(c.pole_error_deg), "no reading", v => `${v.toFixed(2)}°`)}</strong><span class="muted tiny">target under 0.5°</span>${trend}</section>
      ${adviceHtml(c.advice, c.advice_reason, c.move)}
      <button class="btn" data-action="align-again">I moved the base · measure again</button><button class="btn2" data-action="nav" data-screen="align-slew">Done for now</button><span class="mono tiny muted" style="text-align:center">${shown(job.output_dir, "no output folder")}</span>${errorBox()}`;
    }
    const corrections = job.result.corrections || [];
    return `${commonTitle("Timelapse result", "align-timelapse", `<span class="mono muted tiny">${esc(job.params?.label || "")}</span>`)}
      <section class="card compact stack"><span class="label">Pole error</span>${trend}</section>
      <section class="card strong stack"><span class="label">Toolkit correction, verbatim</span>${corrections.length ? corrections.map(line => `<p class="mono tiny">${esc(line)}</p>`).join("") : na(job.result.message || "no correction lines in the output")}</section>
      <button class="btn2" data-action="nav" data-screen="align-timelapse">Done for now</button><span class="mono tiny muted" style="text-align:center">${shown(job.result.output_dir, "no output folder")}</span>${errorBox()}`;
  }
  function alignWatchHtml() {
    const watch = latestJob(["watch"], j => ["running", "waiting_input"].includes(j.state));
    const capture = latestJob(["capture"], j => ["running", "queued"].includes(j.state));
    const latest = state.watchTrend?.latest;
    const pole = num(latest?.reading?.pole_error_deg);
    const advice = latest?.advice || {};
    return `<div class="title-row"><h1>Align</h1>${alignModeNav("align-watch")}</div>${mountDownCard()}${siteRowHtml()}
      <div class="card compact row"><span class="status-dot"></span><div class="grow stack" style="gap:2px"><strong style="font-size:14px">${watch ? `Watching ${esc(watch.params?.label || "")}` : "Watch ready"}</strong><span class="mono muted tiny">${watch ? "mark slews and base moves below" : "start a watch capture first"}</span></div><button class="btn2 compact" data-action="edit-capture" data-preset="watch">Edit</button></div>
      ${captureEditor("watch")}
      <section class="card strong stack"><div class="row between"><span class="label">Latest reading</span><strong class="mono" style="font-size:30px">${shown(pole, "no reading yet", v => `${v.toFixed(2)}°`)}</strong></div></section>
      ${latest ? adviceHtml(advice.status, advice.reason, advice.move) : ""}
      <section><span class="label">Readings</span>${latest ? `<div class="list-row"><span class="mono muted tiny">burst</span><span class="grow">${esc(latest.burst ?? "")}</span><span class="mono">${shown(pole, "no reading", v => `${v.toFixed(2)}°`)}</span></div>` : `<div class="list-row">${na("no reading yet")}</div>`}</section>
      <div class="mark-row"><button class="mark-btn" data-action="watch-mark" data-mark="mark_slew">I slewed</button><button class="mark-btn" data-action="watch-mark" data-mark="mark_move">I moved<br>the base</button></div>
      <button class="btn2" data-action="watch-stop">Stop watching</button>
      ${whereButton()}
      ${capture ? "" : `<button class="btn2" data-action="start-capture" data-preset="watch" ${gatedAttrs()}>Start capture</button>`}
      ${watch ? "" : `<button class="btn" data-action="watch-start" ${gatedAttrs()}>Start watching</button>`}${errorBox()}`;
  }
  function folderPicker() {
    const folders = state.alignFolders;
    if (folders == null) return `<p class="tiny">${na("loading capture folders")}</p>`;
    if (!folders.length) return `<p class="tiny">${na("no capture folders yet")}</p>`;
    return `<div class="seg-picker" role="radiogroup" aria-label="Capture folder">${folders.map(f => {
      const on = state.selectedFolder === f.path;
      const when = f.newest_at ? new Date(f.newest_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false }) : null;
      return `<button class="pick ${on ? "on" : ""}" role="radio" aria-checked="${on}" data-action="folder" data-folder="${esc(f.path)}"><span>${esc(f.object)}</span><span class="mono muted tiny">${esc(f.date)} · ${esc(f.bursts)} burst${f.bursts === 1 ? "" : "s"}${when ? ` · ${esc(when)}` : ""}</span></button>`;
    }).join("")}</div>`;
  }
  function alignTimelapseHtml() {
    const hint = state.alignHint;
    const hintCaption = hint && state.alignHintSource === "whereami" ? `filled from Where am I · ${state.alignHintAge || "just now"}` : "";
    const manuallyEdited = state.hintManuallyEdited;
    const settings = state.alignSettings?.align;
    const folder = (state.alignFolders || []).find(f => f.path === state.selectedFolder);
    return `<div class="title-row"><h1>Align</h1>${alignModeNav("align-timelapse")}</div>${mountDownCard()}${siteRowHtml()}
      <span class="label">Recent capture folders</span>${folderPicker()}
      <button class="btn2" data-action="edit-capture" data-preset="align" ${gatedAttrs()}>Capture settings · ${settings ? `${esc(settings.frames)} × ${esc(settings.exposure)} s, ${esc(settings.bursts)} bursts` : na("not loaded")}</button>${captureEditor("align")}<button class="btn2" data-action="start-capture" data-preset="align" ${gatedAttrs()}>Start capture</button>
      <div class="row between"><span class="label">Hint</span>${whereButton()}</div>
      <div class="hint-grid"><label class="field"><span class="label">RA (h)</span><input id="hint-ra" inputmode="decimal" value="${esc(hint?.ra_h ?? "")}" placeholder="—" data-hint-field></label><label class="field"><span class="label">Dec (°)</span><input id="hint-dec" inputmode="decimal" value="${esc(hint?.dec_deg ?? "")}" placeholder="—" data-hint-field></label>${hintCaption && !manuallyEdited ? `<span id="hint-caption" class="where-caption">${esc(hintCaption)}</span>` : ""}</div>
      <button class="btn" data-action="timelapse-solve" ${folder ? "" : "disabled"} ${gatedAttrs()}>${folder ? `Solve ${esc(folder.object)}` : "Pick a folder to solve"}</button><p class="body-copy">Corrections over 2° are halved and marked “re-measure”.</p>${errorBox()}`;
  }
  function liveViewHtml() {
    const paused = state.focusPaused;
    const live = state.live;
    const metrics = state.liveMetrics || { hfr: null, fwhm: null, peak: null, seq: null };
    return `<div class="title-row"><div class="row"><h1>Focus</h1>${live ? `<span class="pill fill mono">${paused ? "PAUSED" : `LIVE ${fpsText(liveFps())}`}</span>` : ""}</div><div class="seg" aria-label="View"><button data-action="focus-view" data-view="overview" class="${state.focusView === "overview" ? "on" : ""}" aria-pressed="${state.focusView === "overview"}">Overview</button><button data-action="focus-view" data-view="star" class="${state.focusView === "star" ? "on" : ""}" aria-pressed="${state.focusView === "star"}">Star 1:1</button></div></div>
      <div class="row between live-controls"><span class="stack grow" style="gap:2px"><span class="label">Frame rate</span><span class="mono tiny muted"><span id="live-rate-text">${rateText()}</span> <span id="live-depth" class="mono tiny muted"${metrics.depth === 8 ? "" : " hidden"}>8-bit</span></span></span><button class="btn2 compact" data-action="toggle-live-color">${colorToggleLabel()}</button><div class="seg zoom-seg" aria-label="Zoom"><button data-action="focus-zoom" data-zoom="1" aria-pressed="${state.zoom === 1}" class="${state.zoom === 1 ? "on" : ""}">1×</button><button data-action="focus-zoom" data-zoom="2" aria-pressed="${state.zoom === 2}" class="${state.zoom === 2 ? "on" : ""}">2×</button></div></div>
      <div class="live-view crosshair" role="group" aria-label="Live view star field">${state.liveFrameUrl ? `<img class="frame-img${state.color === "colour" ? " colour" : ""}" id="frame-image" src="${esc(state.liveFrameUrl)}" alt="" aria-hidden="true" style="transform:scale(${state.zoom})">` : `<div class="live-empty">${na(live ? "waiting for frame" : "live view off")}</div>`}<span id="live-seq" class="mono tiny muted" style="position:absolute;left:10px;bottom:8px">${state.focusView === "overview" ? "Full frame" : `ROI ${state.roi?.size || 512} px`} · frame ${metrics.seq == null ? "—" : esc(metrics.seq)}</span><div class="stretch-control"><button class="btn2 compact" data-action="focus-stretch">${state.stretch.mode === "auto" ? "Auto stretch" : "Manual stretch"}</button>${state.stretch.mode === "manual" ? `<label class="sr-only" for="stretch-black">Stretch black</label><input id="stretch-black" data-stretch="black" aria-label="Stretch black level" type="range" min="0" max="60000" step="100" value="${state.stretch.black}"><label class="sr-only" for="stretch-white">Stretch white</label><input id="stretch-white" data-stretch="white" aria-label="Stretch white level" type="range" min="100" max="65535" step="100" value="${state.stretch.white}">` : ""}</div>${paused ? `<span class="pill fill" style="position:absolute;left:50%;top:50%;transform:translate(-50%,-50%)">live view paused</span>` : state.viewSwitchSeq != null ? `<span id="view-switch" class="pill fill view-switch" role="status">switching view · first frame in about 5 s</span>` : ""}</div>
      <div class="grid3 focus-metrics"><div class="stack" style="gap:2px"><span class="label">HFR</span><strong id="live-hfr" class="mono" style="font-size:28px">${esc(metrics.hfr ?? "—")}<small style="font-size:14px"> px</small></strong></div><div class="stack" style="gap:2px"><span class="label">FWHM</span><strong id="live-fwhm" class="mono" style="font-size:28px">${esc(metrics.fwhm ?? "—")}″</strong></div><div class="stack" style="gap:2px"><span class="label">Peak</span><strong id="live-peak" class="mono" style="font-size:20px">${esc(metrics.peak ?? "—")}</strong></div></div>
      ${state.liveMetrics?.saturated ? `<p id="saturation-note" class="inline-note" role="status">${esc(saturationText(metrics))}</p>` : ""}
      ${streamNoteText() ? `<p id="stream-note" class="inline-note">single exposures: ${esc(streamNoteText())}</p>` : ""}
      <div class="card compact stack" style="gap:6px"><div class="row between"><span class="label">HFR · last 30 frames</span><strong class="mono tiny">best ${bestHfrText()}</strong></div>${sparkline(state.hfrHistory, "HFR trend over the last 30 frames", "trend after two frames")}</div>
      ${exposureControlHtml()}
      <div class="grid2 focus-steps">${stepControl("Gain", state.gain, "gain", 10)}${stepControl("Offset", state.offset, "offset", 1)}</div>${cameraNoteHtml()}
      <div class="grid2">${whereButton()}<button class="btn2" style="height:50px" data-action="live-stop">${live ? "Stop live view" : "Start live view"}</button></div>
      ${state.focusMessage ? `<p class="inline-note" role="status">${esc(state.focusMessage)}</p>` : ""}${errorBox()}`;
  }
  // The colour toggle names what a tap does, on Focus and on the preview alike (U15: Focus used
  // to name the current state and the preview the action, with the same words).
  function colorToggleLabel() { return state.color === "colour" ? "Show night red" : "Show colour"; }
  // ---- live-view camera settings on a touch screen (owner request 2026-11-19) ---------------------
  // Exposure: one tap on a preset, or −/+ along a ladder of usable values (0.5 → 0.7 → 1 s), never
  // 0.01 s steps. Gain/offset: −/+ that repeat while held. Every change shows at once and is sent
  // once, 0.7 s after the last tap, so a run of taps costs one stream restart, not one per tap.
  const EXPOSURE_LADDER = [0.01, 0.02, 0.03, 0.05, 0.07, 0.1, 0.15, 0.2, 0.3, 0.5, 0.7, 1, 1.5, 2, 3, 4, 5];
  const EXPOSURE_PRESETS = [0.1, 0.2, 0.5, 1, 2, 5];
  const STREAM_EXPOSURE_MAX_S = 2;          // liveview.py: a longer exposure uses single exposures
  const LIVE_LIMITS = { exposure: [0.01, 5], gain: [0, 600], offset: [0, 255] };
  const LIVE_APPLY_DELAY_MS = 700;
  function exposureText(value) {
    const v = Number(value);
    return v < 0.1 ? `${Math.round(v * 1000)} ms` : `${Number(v.toFixed(2))} s`;
  }
  function presetText(value) { return value < 1 ? String(value).replace(/^0/, "") : `${value} s`; }
  function exposureControlHtml() {
    const exp = Number(state.exposure);
    const presets = EXPOSURE_PRESETS.map(v => `<button type="button" data-action="live-exposure" data-value="${v}" aria-pressed="${Math.abs(exp - v) < 1e-6}" class="${Math.abs(exp - v) < 1e-6 ? "on" : ""}" aria-label="Exposure ${exposureText(v)}">${presetText(v)}</button>`).join("");
    return `<section class="card compact stack exposure-card" aria-label="Exposure"><div class="row between"><span class="label">Exposure</span><span id="live-apply" class="tiny muted" role="status">${esc(state.liveApply || "")}</span></div>
      <div class="exposure-step"><button type="button" class="pm-btn" data-action="live-setting" data-key="exposure" data-dir="-1" aria-label="Shorter exposure">−</button><strong id="live-exposure" class="mono">${esc(exposureText(exp))}</strong><button type="button" class="pm-btn" data-action="live-setting" data-key="exposure" data-dir="1" aria-label="Longer exposure">+</button></div>
      <div class="seg exposure-presets" role="group" aria-label="Exposure presets">${presets}</div></section>`;
  }
  function stepControl(label, value, key, step) {
    return `<div class="step"><span class="label">${label}</span><strong id="live-${key}" class="mono" style="font-size:17px">${esc(value)}</strong><div class="pm"><button type="button" data-action="live-setting" data-key="${key}" data-delta="-${step}" aria-label="Lower ${label.toLowerCase()} (hold to repeat)">−</button><button type="button" data-action="live-setting" data-key="${key}" data-delta="${step}" aria-label="Raise ${label.toLowerCase()} (hold to repeat)">+</button></div></div>`;
  }
  // The camera rules worth a line: the stream limit, and gain 260 (B7: below 255 the SV705C leaves
  // its high-conversion gain). One tap puts gain/offset back to 260/10.
  function cameraNoteHtml() {
    const notes = [];
    if (Number(state.exposure) > STREAM_EXPOSURE_MAX_S) notes.push(`Over ${STREAM_EXPOSURE_MAX_S} s the live view uses single exposures (slower).`);
    if (Number(state.gain) < 255) notes.push("Gain below 255 leaves the camera's high-conversion gain: use 260.");
    const reset = Number(state.gain) !== 260 || Number(state.offset) !== 10;
    if (!notes.length && !reset) return `<div id="camera-note"></div>`;
    return `<div id="camera-note" class="row between camera-note"><span class="tiny muted grow">${esc(notes.join(" "))}</span>${reset ? `<button type="button" class="btn2 compact" data-action="live-defaults">Gain 260 · offset 10</button>` : ""}</div>`;
  }
  function ladderStep(value, dir) {
    const v = Number(value);
    const next = dir > 0 ? EXPOSURE_LADDER.find(x => x > v + 1e-6) : [...EXPOSURE_LADDER].reverse().find(x => x < v - 1e-6);
    return next ?? (dir > 0 ? EXPOSURE_LADDER[EXPOSURE_LADDER.length - 1] : EXPOSURE_LADDER[0]);
  }
  function updateFocusFrame() {
    if (state.screen !== "focus") return;
    const view = $(".live-view");
    if (!view) return;
    let image = $("#frame-image");
    if (state.liveFrameUrl) {
      if (!image) {
        $(".live-empty", view)?.remove();
        view.insertAdjacentHTML("afterbegin", `<img class="frame-img${state.color === "colour" ? " colour" : ""}" id="frame-image" src="${esc(state.liveFrameUrl)}" alt="" aria-hidden="true" style="transform:scale(${state.zoom})">`);
        image = $("#frame-image");
      } else if (image.src !== state.liveFrameUrl) image.src = state.liveFrameUrl;
    }
    const metrics = state.liveMetrics || {};
    const hfrValue = num(metrics.hfr);
    if (hfrValue != null && metrics.seq != null && metrics.seq !== state.lastHfrSeq) {
      state.lastHfrSeq = metrics.seq;
      state.hfrHistory = [...state.hfrHistory, hfrValue].slice(-30);
    }
    const label = $("#live-seq");
    if (label) label.textContent = `${state.focusView === "overview" ? "Full frame" : `ROI ${state.roi?.size || 512} px`} · frame ${metrics.seq ?? state.liveSeq}`;
    const hfr = $("#live-hfr"), fwhm = $("#live-fwhm"), peak = $("#live-peak");
    if (hfr) hfr.innerHTML = `${esc(metrics.hfr ?? "—")}<small style="font-size:14px"> px</small>`;
    if (fwhm) fwhm.textContent = `${metrics.fwhm ?? "—"}″`;
    if (peak) peak.textContent = metrics.peak ?? "—";
    const rate = $("#live-rate-text");
    if (rate) rate.textContent = rateText();
    const depth = $("#live-depth");
    if (depth) depth.hidden = Number(metrics.depth) !== 8;
    let saturation = $("#saturation-note");
    if (metrics.saturated && !saturation) {
      $(".focus-metrics")?.insertAdjacentHTML("afterend", `<p id="saturation-note" class="inline-note" role="status"></p>`);
      saturation = $("#saturation-note");
    }
    if (saturation) {
      saturation.hidden = !metrics.saturated;
      saturation.textContent = metrics.saturated ? saturationText(metrics) : "";
    }
  }
  function savedSequences() { return (state.savedSequences || []).filter(seq => !seq.template); }
  // N2: a frame costs its exposure plus the download/save overhead measured on the Pi (SV705C, frames
  // saved to the SSD, bench 2026-11-15: frames every 8.1 s at 5 s, 13.1-13.2 s at 10 s, 33.2-33.3 s at 30 s).
  const FRAME_OVERHEAD_S = 3.2;
  const TRAVEL_FULL_MIN = 71;       // the whole travel, used while the travel timer is not reset
  function estimateMinutes(exposure, count) {
    const exp = num(exposure), n = num(count);
    return exp != null && n != null ? n * (exp + FRAME_OVERHEAD_S) / 60 : null;
  }
  function wholeMinutes(minutes) { return Math.max(1, Math.round(minutes)); }
  // An .esq file can hold several <Job> elements; every job counts (item 1).
  function sequenceJobs(seq) { return Array.isArray(seq?.jobs) ? seq.jobs : []; }
  function sequenceMinutes(seq) {
    const totals = sequenceJobs(seq).map(job => estimateMinutes(job?.exposure_s, job?.count));
    return totals.length && totals.every(total => total != null) ? totals.reduce((a, b) => a + b, 0) : null;
  }
  // "3 jobs · 90 × 30 s + 45 × 60 s" (compact; every job of the file; a single job drops the count).
  function jobsText(seq) {
    const jobs = sequenceJobs(seq);
    if (!jobs.length) return na("no jobs");
    const parts = jobs.map(job => `${shown(job.count, "?", v => v)} × ${shown(job.exposure_s, "?", v => `${v} s`)}`);
    return `${jobs.length > 1 ? `${jobs.length} jobs · ` : ""}${parts.join(" + ")}`;
  }
  // Dark/Flat/Bias frames do not need the platform: a sequence is exempt only if every job is one.
  function isCalibration(seq) {
    const jobs = sequenceJobs(seq);
    return jobs.length > 0 && jobs.every(job => ["dark", "flat", "bias"].includes(String(job?.type || "").toLowerCase()));
  }
  function calibrationTypes(seq) {
    return [...new Set(sequenceJobs(seq).map(job => String(job?.type || "calibration")))].join("/");
  }
  function travelLeft() { return num(state.status?.travel?.left_min); }
  function travelBudget() { return travelLeft() ?? TRAVEL_FULL_MIN; }
  // "about 59 min · 44 min of travel left" (plain text; callers escape it).
  function fitLine(total) {
    const left = travelLeft();
    const travel = left != null ? `${Math.floor(left)} min of travel left` : `travel not reset: ${TRAVEL_FULL_MIN} min from START`;
    return `about ${wholeMinutes(total)} min · ${travel}`;
  }
  function fitsTravel(total) { return total <= travelBudget(); }
  function framesThatFit(exposure) {
    const exp = num(exposure);
    return exp == null ? null : Math.max(1, Math.floor(travelBudget() * 60 / (exp + FRAME_OVERHEAD_S)));
  }
  // The quick form's numbers, shared by the first render and the live update while typing.
  function quickFit(quick) {
    const total = estimateMinutes(quick?.exposure_s, quick?.count);
    if (total == null) return { total: null, totalText: "— min", line: "Enter exposure and count.", over: false, frames: null, shortenText: "" };
    const over = !fitsTravel(total);
    const frames = framesThatFit(quick.exposure_s);
    const shorter = over && frames != null && frames < Number(quick.count);
    return { total, totalText: `about ${wholeMinutes(total)} min`, over, frames: shorter ? frames : null,
      line: `${fitLine(total)}${over ? ". Longer than the travel: shorten it, or rewind the platform first." : "."}`,
      shortenText: shorter ? `Use ${frames} frames (fits the ${Math.floor(travelBudget())} min left)` : "" };
  }
  // Server refused the start with 409 `preconditions` (spec 3.3): one sheet listing every unmet
  // condition, with Start anyway (re-posts the same body with accept_warnings: [the warn codes it
  // listed], F6) / Cancel; a condition that appeared meanwhile comes back as a new sheet.
  // Info-only items come back as `notes` on the 200 answer and never refuse. The old
  // sequence_exceeds_travel error and allow_past_travel body are folded into this (clean cutover).
  function preconditionsRefusal(error, cfg) {
    const payload = error?.payload || {};
    const detail = payload.error?.detail && typeof payload.error.detail === "object" ? payload.error.detail : payload;
    const items = Array.isArray(detail.items) ? detail.items : Array.isArray(payload.items) ? payload.items : [];
    return { message: apiErrorMessage(error), items, estimate_min: num(detail.estimate_min), left_min: num(detail.left_min), cfg };
  }
  function dropPreconditions() {
    if (!state.preconditions && !sheet.open) return;
    state.preconditions = null;
    if (sheet.open) closeOverlays();
  }
  // Each precondition code in plain words, and the Tonight row that fixes it (U12). The code stays
  // in data-code for programs; the owner reads the title and the server's sentence.
  const PRECONDITION_INFO = {
    mount_unreachable: ["Mount not connected", "ekos"], not_tracking: ["Mount not tracking", "ekos"],
    mount_error: ["Mount error", "ekos"], position_not_synced: ["Position not synced", "position"],
    travel_not_reset: ["Platform not set at START", "travel"], exceeds_travel: ["Longer than the travel left", "travel"],
    not_guiding: ["Not guiding", "guiding"], no_alignment_tonight: ["No polar alignment tonight", "alignment"]
  };
  function preconditionsSheetHtml() {
    const refusal = state.preconditions;
    if (!refusal) return "";
    const items = refusal.items.map(item => {
      const [title] = PRECONDITION_INFO[item.code] || [String(item.code || "Check")];
      const info = item.severity === "info";
      return `<li class="precondition" data-code="${esc(item.code || "")}">${icon(info ? "help" : "warn")}<span class="stack" style="gap:2px"><strong>${esc(title)}${info ? ` <span class="muted tiny">(note)</span>` : ""}</strong><span class="body-copy">${esc(item.message || "")}</span></span></li>`;
    }).join("");
    const estimate = refusal.estimate_min != null ? `The run needs about ${wholeMinutes(refusal.estimate_min)} min${refusal.left_min != null ? ` and ${Math.floor(refusal.left_min)} min of travel is left` : ""}.` : "";
    return `<h2>Before the sequence starts</h2><p class="body-copy">${esc(refusal.message || "The server listed unmet conditions.")}</p>${estimate ? `<p class="body-copy">${esc(estimate)}</p>` : ""}<ul class="precondition-list">${items}</ul><button class="btn" data-action="preconditions-tonight">Fix on Tonight</button><div class="confirm-actions"><button class="btn2" data-action="preconditions-cancel">Cancel</button><button class="btn2" data-action="preconditions-anyway">Start anyway</button></div>`;
  }
  // Before Start: the Tonight steps still open, so the precondition sheet is never a surprise
  // (U13). Light sequences only; calibration frames skip the mount/travel/guiding checks.
  function nightOpenHtml(calibration) {
    if (calibration) return "";
    const open = nightMissing().filter(key => key !== "ready");
    if (!open.length) return "";
    return `<section class="card warn stack night-open" id="night-open"><div class="row">${icon("warn")}<span class="grow body-copy">Not done tonight: <strong>${esc(open.map(key => NIGHT_TITLES[key] || key).join(", "))}</strong>. You can still start; the app will list them first.</span></div><button class="btn2" data-action="nav" data-screen="tonight">Open Tonight</button></section>`;
  }
  // The framing target vs the sequence target (spec 3.5): the server sets the target itself on a
  // start when none was set this boot or it is older than the last travel reset; when the two
  // still differ, this row says so and Use <target> switches the framing target in one tap.
  function framingTargetHtml(targetName) {
    const want = String(targetName || "").trim();
    if (!want) return "";
    const current = state.status?.whereami?.target;
    const now = current?.name ? String(current.name).trim() : "";
    if (now && now.toLowerCase() === want.toLowerCase()) return "";
    const source = current ? `Framing target is ${now || "RA/Dec only"}` : "Framing target is not set";
    return `<section class="card compact row" id="framing-target" role="status"><span class="grow tiny">${esc(source)}, the sequence target is ${esc(want)}</span><button class="btn2 compact" data-action="use-target" data-name="${esc(want)}">Use ${esc(want)}</button></section>`;
  }
  function updateQuickFraming() {
    const slot = $("#framing-target-slot");
    if (slot) slot.innerHTML = framingTargetHtml(state.quickSequence?.target);
  }
  // ---- mount state ---------------------------------------------------------------------------
  // status.mount.reachable === false is a fact to show, with the server's reason (status.mount.detail)
  // verbatim: never "Tracking" or coordinates from an earlier sample.
  function mountDown() { return state.status?.mount?.reachable === false; }
  // status.mount.error: the mount stopped tracking by itself (e.g. "Under Pole Limit Exceeded").
  // A fault, not a neutral "tracking off": the server's sentence verbatim in the error style.
  function mountFault() {
    const m = state.status?.mount;
    return m && m.reachable !== false && m.error ? String(m.error) : "";
  }
  function mountNotTracking() { return Boolean(mountFault()) || (state.status?.mount?.reachable === true && state.status.mount.tracking === false); }
  function mountFaultHtml() {
    const error = mountFault();
    if (!error) return "";
    const detail = String(state.status?.mount?.detail || `The mount reports: ${error} — tracking is off`);
    const reset = /pole limit/i.test(error) ? `<button class="btn" data-action="reset-position" ${gatedAttrs()}>Reset mount position</button>` : "";
    return `<section class="error-box mount-fault" role="alert"><strong>Mount stopped tracking</strong><p class="mount-detail">${esc(detail)}</p>${reset}</section>`;
  }
  // The newest alert says the mount stopped tracking. "tap Start Ekos" alone is a one-tap fix; a
  // message that also says power-cycle (the limit case) needs the E4 switched off and on first, so it
  // gets the message and no button.
  function trackingAlert() {
    const latest = sortAlerts(state.alerts)[0];
    if (!latest || latest.kind !== "tracking_lost") return null;
    const m = state.status?.mount;
    if (m && m.reachable === true && m.tracking === true && !m.error) return null;   // tracking is back
    return (latest.id ?? latest.at ?? latest.message) === state.trackingHintDone ? null : latest;
  }
  function trackingLostHtml() {
    const alert = trackingAlert();
    if (!alert) return "";
    const message = String(alert.message || "The mount stopped tracking. Stars will trail.");
    const oneTap = /tap start ekos/i.test(message) && !/power-cycle/i.test(message);
    // Power-cycle texts and the pole-limit fault offer Reset mount position first (spec 3.6).
    const reset = !oneTap && (/power-?cycle/i.test(message) || /pole limit/i.test(mountFault()));
    return `<section class="card warn stack" id="tracking-lost" role="alert"><div class="row">${icon("warn")}<span class="grow body-copy">${esc(message)}</span></div>${oneTap ? `<button class="btn2" data-action="ekos-start" data-tracking-hint="1" ${gatedAttrs()}>Start Ekos</button>` : reset ? `<button class="btn" data-action="reset-position" ${gatedAttrs()}>Reset mount position</button>` : ""}</section>`;
  }
  function mountDetail() { return String(state.status?.mount?.detail || (state.mount?.reachable === false ? state.mount?.detail : "") || ""); }
  // The next buttons for a mount that is not connected. A reason that ends "tap Restart KStars"
  // (INDI or the mount driver not answering: the indi_hung incident) leads with Restart KStars; one
  // that names Ekos leads with Start Ekos; otherwise Reconnect mount leads.
  function mountActionsHtml(detail, { reconnect = true } = {}) {
    if (usbDead()) return "";   // only a reboot helps: the USB card above every screen says so
    const ekosRunning = Boolean(state.status?.ekos?.running);
    const wantsRestart = /tap restart kstars\s*$/i.test(detail);
    const wantsStop = !wantsRestart && /stop ekos/i.test(detail) && ekosRunning;
    const wantsStart = !wantsRestart && /start ekos/i.test(detail);
    const buttons = [];
    if (wantsRestart) buttons.push(`<button class="btn" data-action="ekos-restart" ${gatedAttrs()}>Restart KStars</button>`);
    if (wantsStop) buttons.push(`<button class="btn" data-action="ekos-stop">Stop Ekos</button>`);
    if (wantsStart || wantsStop) buttons.push(`<button class="${wantsStop ? "btn2" : "btn"}" data-action="ekos-start" ${gatedAttrs()}>Start Ekos</button>`);
    if (reconnect) buttons.push(`<button class="${buttons.length ? "btn2" : "btn"}" data-action="reconnect" ${gatedAttrs()}>Reconnect mount</button>`);
    return `<div class="stack mount-actions">${buttons.join("")}</div>`;
  }
  // Restart KStars: replaces a stuck or crashed KStars + INDI server with fresh ones (about a minute).
  // The hint card shows when the newest alert says INDI hung or a sequence got no frame; tapping
  // Restart KStars (or a restart that worked) hides it for that alert.
  const RESTART_ALERT_KINDS = new Set(["indi_hung", "sequence_no_frame"]);
  function restartAlert() {
    if (usbDead()) return null;   // H12: Restart KStars cannot bring dead USB back
    const latest = sortAlerts(state.alerts)[0];
    if (!latest || !RESTART_ALERT_KINDS.has(latest.kind)) return null;
    return (latest.id ?? latest.at ?? latest.message) === state.restartHintDone ? null : latest;
  }
  function restartKstarsHtml() {
    const refusal = state.restartRefusal;
    if (refusal) return `<section class="card strong stack" id="restart-refusal" role="alert"><div class="row">${icon("warn")}<strong class="grow">${esc(refusal.message)}</strong></div><div class="button-row"><button class="btn2" data-action="ekos-restart-anyway" ${gatedAttrs()}>Restart anyway</button><button class="btn2" data-action="ekos-restart-cancel">Cancel</button></div></section>`;
    const alert = restartAlert();
    if (!alert) return "";
    return `<section class="card warn stack" id="restart-hint" role="status"><div class="row">${icon("warn")}<span class="grow body-copy">${esc(alert.message || "KStars may be stuck.")}</span></div><button class="btn2" data-action="ekos-restart" ${gatedAttrs()}>Restart KStars</button></section>`;
  }
  async function restartKstars(force = false) {
    let restarted = false;
    const hint = restartAlert();
    await runPending("ekos-restart", "Restarting KStars…", async () => {
      try {
        await api("/ekos/restart", { method: "POST", body: force ? { confirm: true, force: true } : { confirm: true } });
      } catch (error) {
        const code = error?.payload?.error?.code;
        if (code === "sequence_running" || code === "phd2_guiding" || code === "usb_dead") { state.restartRefusal = { message: apiErrorMessage(error) }; return; }
        throw error;
      }
      state.restartRefusal = null;
      state.reconnectResult = null;
      if (hint) state.restartHintDone = hint.id ?? hint.at ?? hint.message;
      restarted = true;
      await refreshStatus();
    }, force ? null : () => confirmDialog("Restart KStars? This closes KStars and the camera/mount drivers and starts them fresh. About one minute.", "Restart KStars"));
    if (restarted) toast("KStars restarted");
  }
  // Reachable, no fault, but the server still says why the state is not known ("the mount is
  // connected but not reporting its state yet"): show that sentence, never a guessed tracking state.
  function mountStateHtml() {
    const m = state.status?.mount;
    if (!m || m.reachable !== true || m.error || m.tracking != null || !m.detail) return "";
    return `<section class="card warn stack mount-state" role="status"><div class="row">${icon("warn")}<span class="grow body-copy mount-detail">${esc(String(m.detail))}</span></div></section>`;
  }
  function mountDownCard({ actions = false, link = true } = {}) {
    if (!mountDown()) return mountFaultHtml() || mountStateHtml();
    const detail = mountDetail();
    return `<section class="card warn stack mount-down" role="status"><div class="row">${icon("warn")}<strong class="grow">Mount not connected</strong></div><p class="body-copy mount-detail">${detail ? esc(detail) : "The Pi cannot reach the mount. Start Ekos on Tonight, or tap Reconnect mount on the Mount screen."}</p>${actions ? mountActionsHtml(detail) : link ? `<button class="btn2" data-action="nav" data-screen="mount">Open Mount</button>` : ""}</section>`;
  }
  // After Reconnect mount: the server's own report, verbatim, until dismissed or the next attempt.
  function reconnectResultHtml() {
    const result = state.reconnectResult;
    if (!result || mountDown()) return "";
    const needsEkos = result.tracking === "Off" || result.tracking === false || result.pulse_ready === false || /start ekos/i.test(result.detail);
    return `<section class="card ${needsEkos ? "warn" : ""} stack reconnect-result" role="status"><p class="body-copy mount-detail">${esc(result.detail)}</p>${needsEkos ? `<button class="btn" data-action="ekos-start" ${gatedAttrs()}>Start Ekos</button>` : ""}<button class="btn2" data-action="dismiss-reconnect-result">OK</button></section>`;
  }
  // H12: every USB device dropped off the Pi (status.usb.dead: the USB controller stopped). Only a
  // reboot brings the cameras, the mount and the SSD back, so this card leads every screen, points
  // at Shut down, and no screen offers Restart KStars or Reconnect mount meanwhile.
  function usbDead() { return state.status?.usb?.dead === true; }
  function usbDeadHtml() {
    if (!usbDead()) return "";
    const alert = sortAlerts(state.alerts).find(item => item.kind === "usb_dead");
    const message = String(alert?.message || "Every USB device has dropped off the Pi: the cameras, the mount and the SSD are gone. Only a reboot brings them back: shut down the Pi, check that the USB hub has its own power, then power on and start again.");
    return `<section class="usb-dead" id="usb-dead" role="alert"><strong>USB stopped: reboot the Pi</strong><p>${esc(message)}</p>${state.screen === "end" ? "" : `<button class="btn2" data-action="nav" data-screen="end">Shut down the Pi</button>`}</section>`;
  }
  // STOP that the mount did not confirm: persistent and sticky at the top of every screen.
  function stopFailureHtml() {
    const failure = state.stopFailure;
    if (!failure) return "";
    return `<section class="stop-failure" id="stop-failure" role="alert"><div class="row">${icon("warn")}<strong class="grow">${esc(failure.title)}</strong></div><p>If the platform is still moving, switch off the E4 power.</p>${failure.detail ? `<p class="stop-failure-detail">${esc(failure.detail)}</p>` : ""}<button class="btn2" data-action="dismiss-stop-failure">Dismiss</button></section>`;
  }
  // F6: sheet while a travel prompt is open (answered false). Countdown from server time.
  function travelPromptHtml() {
    const prompt = state.status?.travel?.prompt;
    if (!prompt || prompt.answered || prompt.auto_stopped) return "";   // auto-stopped: closed for good
    const at = state.status?.at ? Date.parse(state.status.at) : NaN;
    const deadline = prompt.deadline_at ? Date.parse(prompt.deadline_at) : NaN;
    let left = null;
    if (Number.isFinite(deadline)) {
      const fromServer = Number.isFinite(at) ? (deadline - at) / 1000 : null;
      left = fromServer != null ? fromServer : Math.max(0, (deadline - Date.now()) / 1000);
    } else {
      const mins = num(state.status?.travel?.left_min);
      left = mins != null ? mins * 60 : null;
    }
    const countdown = left == null ? "m:ss" : formatDuration(left);
    return `<div class="sheet-prompt" role="alertdialog" aria-label="Travel ends soon"><p class="body-copy">Travel ends in <strong class="mono">${countdown}</strong>. Keep imaging past the end?</p><div class="button-row"><button class="btn" data-action="travel-continue">Keep going</button><button class="btn2" data-action="travel-stop-now">Stop now</button></div></div>`;
  }
  // F6: persistent card after the auto-stop ran (until dismissed).
  function autoStopHtml() {
    const travel = state.status?.travel;
    if (!travel?.auto_stopped_at || state.autoStoppedDismissed === travel.auto_stopped_at) return "";   // dismissal is per auto-stop
    const hooks = Array.isArray(travel.auto_stopped) ? travel.auto_stopped : [];
    const detail = hooks.map(h => `${h.name}: ${h.stopped ? "stopped" : "not running"}${h.detail ? ` (${h.detail})` : ""}`).join("; ");
    return `<div class="card strong stack auto-stop" role="alert"><div class="row between"><strong>Stopped at end of travel</strong><button class="btn2 compact" data-action="dismiss-auto-stop">OK</button></div><p class="body-copy">${esc(detail || "Nothing was running.")} The motor and tracking were left alone. Rewind the platform, then tap Platform is at START.</p></div>`;
  }
  // F12: last frames panel. Rows come from /api/preview/frames; the JPEG from /api/preview/frame.
  // The frame is fetched once (loadPreviewFrame) so the X-Frame-* exposure statistics come with it
  // and the image is shown from an object URL -- never fetched twice, and the old URL is revoked.
  function previewKey(path) {
    return `${path}|${state.color === "colour" ? 1 : 0}`;
  }
  function previewStatsHtml(path) {
    const stats = state.previewStats && state.previewStats.key === previewKey(path) ? state.previewStats : null;
    const sky = stats ? num(stats.sky_adu) : null;
    const skyPct = stats ? num(stats.sky_pct) : null;
    const saturated = stats ? num(stats.saturated_pct) : null;
    const parts = [
      `Sky ${sky == null ? "—" : `${formatAdu(sky)} ADU`}${skyPct == null ? "" : ` (${Math.round(skyPct)} %)`}`,
      `saturated ${saturated == null ? "—" : `${formatPct(saturated)} %`}`,
    ];
    const hints = [];
    if (skyPct != null && skyPct > 50) hints.push("sky is bright: use shorter subs");
    if (saturated != null && saturated > 1) hints.push("frame is overexposed");
    return `<p class="preview-stats mono tiny${hints.length ? " warn" : ""}" role="status">${parts.join(" · ")}${hints.map(hint => ` · ${esc(hint)}`).join("")}</p>`;
  }
  // "21 120" -- a plain thousands separator, readable in the night-red theme at phone size.
  function formatAdu(value) {
    return String(Math.round(value)).replace(/\B(?=(\d{3})+(?!\d))/g, " ");
  }
  function formatPct(value) {
    if (value === 0) return "0";
    return value < 10 ? value.toFixed(2) : String(Math.round(value));
  }
  async function loadPreviewFrame(path, key) {
    if (state.previewFetchKey === key) return;              // already in flight
    state.previewFetchKey = key;
    try {
      const response = await fetch(`/api/preview/frame?path=${encodeURIComponent(path)}&color=${state.color === "colour" ? 1 : 0}`, { cache: "no-store" });
      if (!response.ok) throw new Error(`Preview ${response.status}`);
      const blob = await response.blob();
      if (state.previewFetchKey !== key) return;            // the selection moved on while fetching
      const previous = state.previewUrl;
      state.previewUrl = URL.createObjectURL(blob);
      state.previewUrlKey = key;
      if (previous) URL.revokeObjectURL(previous);
      state.previewStats = {
        key,
        sky_adu: num(response.headers.get("X-Frame-Sky-ADU")),
        sky_pct: num(response.headers.get("X-Frame-Sky-Pct")),
        saturated_pct: num(response.headers.get("X-Frame-Saturated-Pct")),
      };
      render();
    } catch (error) {
      if (state.previewFetchKey === key) state.previewStats = { key };   // a failed fetch shows "—"
    } finally {
      if (state.previewFetchKey === key) state.previewFetchKey = null;
    }
  }
  // The shown frame: the tapped row, else the newest. Called from render(), so a status poll that
  // changes nothing schedules nothing.
  function ensurePreviewFrame() {
    if (state.screen !== "image-running") return;
    const selected = state.selectedPreview;
    const path = selected?.path || state.previews?.[0]?.path || "";
    if (!path) return;
    const key = previewKey(path);
    if (state.previewUrlKey !== key && state.previewFetchKey !== key) loadPreviewFrame(path, key);
  }
  function previewPanelHtml() {
    const frames = state.previews || [];
    const selected = state.selectedPreview;
    const selectedPath = selected?.path || (frames[0]?.path ?? "");
    const key = previewKey(selectedPath);
    const image = !selectedPath ? `<p class="inline-note">No frames yet.</p>`
      : state.previewUrlKey === key && state.previewUrl
        ? `<img class="preview-img" src="${state.previewUrl}" alt="Preview of ${esc(selected?.name || selectedPath)}">`
        : `<div class="preview-img preview-wait mono tiny">loading preview…</div>`;
    return `<section class="card stack preview-panel"><div class="row between"><strong>Last frames</strong><div class="row"><button class="btn2 compact" data-action="toggle-preview-color">${colorToggleLabel()}</button><button class="btn2 compact" data-action="load-previews">Refresh</button></div></div>${image}${selectedPath ? previewStatsHtml(selectedPath) : ""}<div class="list">${frames.slice(0, 10).map(f => `<button class="list-row preview-row" data-action="preview-frame" data-path="${esc(f.path)}"><span class="grow">${esc(f.name || f.path.split("/").pop())}</span><span class="mono tiny muted">${esc(f.object || "")}</span></button>`).join("")}</div></section>`;
  }
  async function loadPreviews() {
    try {
      const data = await api("/preview/frames");
      state.previews = Array.isArray(data.frames) ? data.frames : [];
      if (!state.selectedPreview && state.previews.length) state.selectedPreview = state.previews[0];
      render();
    } catch (error) { showError(error); }
  }
  function fitNote(seq) {
    if (isCalibration(seq)) return `${esc(calibrationTypes(seq))} frames: not checked against the travel.`;
    const total = sequenceMinutes(seq);
    if (total == null) return na("sequence length unknown");
    return esc(`${fitLine(total)}${fitsTravel(total) ? "." : ". Longer than the travel: it will run past the end."}`);
  }
  function imageFormHtml(saved = false) {
    const sequences = savedSequences();
    const selected = sequences.find(seq => seq.path === state.selectedSequence?.path) || sequences[0] || null;
    if (saved) return `${commonTitle("New sequence", "image-running", `<nav class="seg"><button class="on" data-action="nav" data-screen="image-saved">Saved</button><button data-action="nav" data-screen="image-setup">Quick</button></nav>`)}
      ${sequences.length ? `<div class="seg-picker" role="radiogroup" aria-label="Saved sequences">${sequences.map((seq,i)=>`<button class="pick ${selected?.path === seq.path ? "on" : ""}" role="radio" aria-checked="${selected?.path === seq.path}" data-action="select-sequence" data-index="${i}"><span class="stack" style="gap:4px"><strong>${esc(seq.name)}</strong><span class="mono muted tiny">${shown(sequenceJobs(seq)[0]?.target, "no target")} · ${jobsText(seq)}</span></span></button>`).join("")}</div>
      <section class="card warn row">${icon("warn")}<span class="grow tiny">${fitNote(selected)}</span></section>${framingTargetHtml(sequenceJobs(selected)[0]?.target)}${nightOpenHtml(isCalibration(selected))}
      <button class="btn2" data-action="copy-quick">Copy as quick sequence (edit values)</button><button class="btn" data-action="sequence-start" ${gatedAttrs()}>Start “${esc(selected.name)}”</button>` : `<section class="card stack">${na("no saved sequences in ~/adp-sequences")}</section>`}<p class="inline-note" style="text-align:center">Saved sequences are edited in Ekos (VNC); the app never changes them.</p>${errorBox()}`;
    const quick = state.quickSequence || { target: "", exposure_s: 60, count: 50, gain: 260, offset: 10 };
    const fit = quickFit(quick);
    const camera = state.status?.locks?.camera;
    const free = num(state.status?.storage?.free_gb);
    const checkItem = (ok, text) => `<span class="check">${icon(ok ? "check" : "warn")}${text}</span>`;
    return `${commonTitle("New sequence", "image-running", `<nav class="seg"><button data-action="nav" data-screen="image-saved">Saved</button><button class="on" data-action="nav" data-screen="image-setup">Quick</button></nav>`)}
      <form class="grid2" id="quick-form"><label class="field" style="grid-column:1/-1"><span class="label">Target</span><input name="target" value="${esc(quick.target)}"></label><label class="field"><span class="label">Exposure (s)</span><input name="exposure_s" inputmode="decimal" value="${esc(quick.exposure_s)}"></label><label class="field"><span class="label">Count</span><input name="count" inputmode="numeric" value="${esc(quick.count)}"></label><label class="field"><span class="label">Gain</span><input name="gain" inputmode="numeric" value="${esc(quick.gain)}"></label><label class="field"><span class="label">Offset</span><input name="offset" inputmode="numeric" value="${esc(quick.offset)}"></label></form>
      <section class="card warn stack"><div class="row between"><span class="label">Total</span><strong class="mono" id="quick-total" style="font-size:26px">${esc(fit.totalText)}</strong></div><p class="inline-note" id="quick-travel-state">${esc(fit.line)}</p><button class="btn2" id="quick-shorten" data-action="shorten-sequence" ${fit.frames == null ? "hidden" : ""}>${esc(fit.shortenText)}</button></section><div id="framing-target-slot">${framingTargetHtml(quick.target)}</div>
      <div class="check-grid">${checkItem(Boolean(state.status?.ekos?.connected), `Ekos ${state.status?.ekos?.connected ? "connected" : "not connected"}`)}${checkItem(!camera, camera ? `Camera busy: ${esc(camera)}` : "Camera free")}${checkItem(state.status?.phd2?.state === "Guiding", `PHD2 ${state.status?.phd2?.state === "Guiding" ? "guiding" : "not guiding"}`)}${checkItem(free != null, free != null ? `SSD ${esc(Math.round(free))} GB free` : na("SSD not mounted"))}</div>
      ${nightOpenHtml(false)}<button class="btn" data-action="sequence-start" ${gatedAttrs()}>Start sequence</button><span class="mono tiny muted sequence-file" style="text-align:center">saves a one-off in ~/adp-sequences/quick/ (the newest 10 are kept)</span>${errorBox()}`;
  }
  function imagingState() {
    const ekos = state.status?.ekos;
    if (!ekos) return "unknown";
    const s = String(ekos.capture?.state || "").toLowerCase();
    if (s === "running") return "running";
    if (s === "paused" || s === "suspended") return "paused";
    if (!ekos.running || ["idle", "complete", "aborted", "invalid", "error", ""].includes(s)) return "stopped";
    return "unknown";
  }
  function imageRunningHtml() {
    const ekos = state.status?.ekos;
    const cap = ekos?.capture || {};
    const imaging = imagingState();
    const frame = num(cap.frame), of = num(cap.of), pct = num(cap.percent), exp = num(cap.exposure_s), elapsed = num(cap.elapsed_s), remaining = num(cap.remaining_s);
    const body = !ekos?.running ? na("Ekos not running") : imaging === "stopped" && frame == null ? na("no sequence running") : `<div class="row" style="align-items:baseline;gap:8px"><strong class="mono image-big">${shown(frame, "—")}</strong><span class="mono" style="font-size:20px">of ${shown(of, "—")} frames</span></div><div class="stack" style="gap:6px"><div class="row between tiny"><span>Exposure</span><span class="mono">${shown(elapsed, "—", v => v.toFixed(0))} / ${shown(exp, "—", v => `${v} s`)}</span></div><div class="progress"><span style="width:${exp && elapsed != null ? Math.max(0, Math.min(100, elapsed / exp * 100)).toFixed(0) : 0}%"></span></div><div class="progress" style="height:4px"><span style="width:${pct != null ? Math.max(0, Math.min(100, pct)).toFixed(0) : 0}%;background:var(--secondary)"></span></div><div class="row between tiny muted"><span>whole sequence ${shown(pct, "—", v => `${v.toFixed(0)} %`)}</span><span class="mono">${shown(remaining, "time left unknown", v => `about ${Math.round(v / 60)} min left`)}</span></div></div>`;
    const travel = travelLeft();
    const lastRun = ekos?.sequence_last;
    const lastRunLine = lastRun ? `<p class="mono tiny muted" style="text-align:center">Last run: ${esc(lastRun.target || lastRun.name || "unknown")} · ${shown(num(lastRun.frames), "?")} of ${shown(num(lastRun.frames_planned), "?")} frames · ${esc(lastRun.ended_state || "ended")}${lastRun.ended_at ? ` ${esc(new Date(lastRun.ended_at).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit",hour12:false}))}` : ""}</p>` : "";
    const phdMoving = guidingActive() || String(state.status?.phd2?.state || "").toLowerCase() === "looping";
    const trailing = (mountDown() || mountNotTracking()) && (["running", "paused"].includes(imaging) || phdMoving);
    const trailWarn = trailing ? `<section class="card warn stack mount-trail" role="alert"><div class="row">${icon("warn")}<strong class="grow">${mountDown() ? "Mount not connected: frames will trail" : "Mount is not tracking: frames will trail"}</strong></div>${mountDetail() ? `<p class="body-copy mount-detail">${esc(mountDetail())}</p>` : ""}<button class="btn2" data-action="nav" data-screen="mount">Open Mount</button></section>` : "";
    // Info-only preconditions (guiding optional, no alignment tonight) come back in the 200 answer.
    const notes = (state.sequenceNotes || []).map(note => note?.message).filter(Boolean);
    const notesHtml = notes.length ? `<section class="card compact stack" id="sequence-notes"><span class="label">Notes</span>${notes.map(message => `<p class="tiny muted">${esc(message)}</p>`).join("")}</section>` : "";
    const basis = state.status?.travel?.basis === "mount" ? " · from the mount" : " · from the clock";
    return `<div class="title-row"><h1>Image</h1><span class="pill fill mono">${esc(imaging.toUpperCase())}</span></div>${trailWarn}
      <section class="card stack">${body}</section>${notesHtml}
      <section class="card compact row">${icon("clock")}<div class="grow"><strong>Travel left</strong><p class="mono muted tiny">${travel == null ? na(state.status?.travel?.reason || "travel not reset") : `${Math.floor(travel)} min travel${basis}${remaining != null ? ` · ${Math.round(remaining / 60)} min sequence` : ""}`}</p></div></section>
      <section class="card compact stack"><div class="row between"><span class="label">PHD2 guiding</span><strong class="mono">RMS RA ${shown(num(state.status?.phd2?.rms_ra_arcsec), "not guiding", v => `${v.toFixed(2)}″`)}</strong></div>${sparkline(state.rmsHistory, "Recent guide RMS", "guide trend after two readings", 44)}</section>
      <button class="btn2" data-action="nav" data-screen="image-setup">New sequence</button>
      ${["running", "paused"].includes(imaging) ? `<button class="btn2" data-action="sequence-stop">Stop sequence</button>` : ""}${lastRunLine}${autoStopHtml()}${previewPanelHtml()}${errorBox()}`;
  }
  // The tracking switch and Reset mount position (spec Part 3.6). The server has the last word -
  // Off is refused while PHD2 guides or a sequence runs (409); the reason is shown on the button.
  function mountTrackingStateText() {
    const m = state.status?.mount;
    if (!m || m.reachable === false) return "Mount not connected";
    if (m.error) return "Tracking stopped";
    if (m.tracking === true) return "Tracking on · sidereal";
    if (m.tracking === false) return "Tracking off";
    return "tracking state unknown";
  }
  function mountTrackingHtml() {
    const m = state.status?.mount || {};
    const offline = m.reachable === false;
    const guiding = guidingActive();
    const sequenceRunning = imagingState() === "running";
    const offReason = guiding ? "PHD2 is guiding: stop guiding first" : sequenceRunning ? "A sequence is running: stop it first" : "";
    return `<section class="card compact stack mount-tracking" aria-label="Tracking">
      <div class="row between"><span class="label">Tracking</span><strong class="mono">${esc(mountTrackingStateText())}</strong></div>
      <div class="button-row"><button class="btn2${!offline && m.tracking === true && !m.error ? " on" : ""}" data-action="tracking-on" aria-pressed="${!offline && m.tracking === true && !m.error}" ${offline || (m.tracking === true && !m.error) ? "disabled" : ""}>On</button><button class="btn2${!offline && m.tracking === false && !m.error ? " on" : ""}" data-action="tracking-off" aria-pressed="${!offline && m.tracking === false && !m.error}" ${offline || offReason || m.tracking === false || m.error ? `disabled title="${esc(offReason || "the mount is not tracking")}"` : ""}>Off</button></div>
      ${offReason ? `<p class="tiny muted">${esc(offReason)}</p>` : ""}
      <button class="btn2" data-action="reset-position" ${offline || offReason ? `disabled${offReason ? ` title="${esc(offReason)}"` : ""}` : ""}>Reset mount position</button>
      <p class="tiny muted">Clears the OnStepX position count (Under Pole Limit Exceeded, or a long night of tracking) without power-cycling the E4. Pointing is approximate until Sync Ekos.</p>
    </section>`;
  }
  // RA/Dec are the mount's own count until Sync Ekos (U17). After Reset mount position the E4 reads
  // back the synced RA - 12 h near the pole (bench 2026-11-19): the same point at Dec 90, not an error.
  function positionNoteHtml(offline) {
    const pos = state.status?.mount?.position;
    if (offline || !pos || pos.synced) return "";
    return `<p class="tiny muted position-note" style="grid-column:1/-1">Not synced: these are the mount's own count${pos.reason ? ` (${esc(pos.reason)})` : ""}. Near the pole the RA can read 12 h off after Reset mount position; that is the same point.</p>`;
  }
  function mountHtml() {
    const m = (state.hold ? state.mount || state.status?.mount : state.status?.mount || state.mount) || {};   // live values; frozen only mid-press
    const armed = state.mountArmedUntil > Date.now();
    const remaining = Math.max(0, Math.ceil((state.mountArmedUntil - Date.now()) / 1000));
    const offline = m.reachable === false || mountDown();
    const ra = offline ? na("not connected") : shown(num(m.ra_h), "no position yet", v => `${v.toFixed(4)} h`);
    const dec = offline ? na("not connected") : shown(num(m.dec_deg), "no position yet", v => `${v.toFixed(2)}°`);
    const tracking = offline ? "Mount not connected" : m.tracking === true ? "Tracking on · sidereal" : m.error ? "Tracking stopped" : m.tracking === false ? "Tracking off" : na("tracking state unknown");
    const last = state.lastStep;
    return `${commonTitle("Mount", "monitor", `<span class="mono muted tiny">LX200 OnStep</span>`)}${restartKstarsHtml()}${trackingLostHtml()}
      <section class="card compact grid2"><div class="stack" style="gap:2px"><span class="label">RA</span><strong class="mono" style="font-size:20px">${ra}</strong></div><div class="stack" style="gap:2px"><span class="label">Dec</span><strong class="mono" style="font-size:20px">${dec}</strong></div><span class="muted" style="grid-column:1/-1">${tracking}</span>${positionNoteHtml(offline)}</section>${mountTrackingHtml()}${mountDownCard({ actions: true })}${reconnectResultHtml()}
      <section class="card compact row strong">${icon("lock")}<div class="grow"><strong>${armed ? "Nudge armed" : "Nudge disarmed"}</strong><p class="mono muted tiny">${armed ? `disarms in ${formatDuration(remaining)}` : "arming expires after 2 min"}</p></div>${armed ? `<button class="btn2 inline" data-action="nudge-disarm">Disarm</button>` : `<button class="btn2 inline" data-action="nudge-arm" ${gatedAttrs()}>Arm nudge</button>`}</section>
      <section class="stack"><span class="label">Step</span><div class="row"><strong style="width:44px">West</strong><button class="stepbtn" data-action="mount-step" data-dir="west" data-arcsec="300" ${!armed ? "disabled" : ""}>≈5′</button><button class="stepbtn" data-action="mount-step" data-dir="west" data-arcsec="60" ${!armed ? "disabled" : ""}>1′</button><button class="stepbtn" data-action="mount-step" data-dir="west" data-arcsec="15" ${!armed ? "disabled" : ""}>15″</button></div><div class="row"><strong style="width:44px">East</strong><button class="stepbtn" data-action="mount-step" data-dir="east" data-arcsec="15" ${!armed ? "disabled" : ""}>15″</button><button class="stepbtn" data-action="mount-step" data-dir="east" data-arcsec="60" ${!armed ? "disabled" : ""}>1′</button><button class="stepbtn" data-action="mount-step" data-dir="east" data-arcsec="300" ${!armed ? "disabled" : ""}>≈5′</button></div></section>
      <section class="stack"><span class="label">Hold</span><div class="hold-row"><button class="hold-btn" data-action="hold" data-dir="west" ${!armed ? "disabled" : ""}>${icon("arrowW")}Hold WEST</button><button class="hold-btn" data-action="hold" data-dir="east" ${!armed ? "disabled" : ""}>${icon("arrowE")}Hold EAST</button></div><span class="inline-note">Moves while pressed · stops on release · 9 s maximum</span></section>
      ${whereButton({width:"258px"})}${last ? `<p class="mono tiny" id="last-step">${esc(stepResultText(last))}</p>` : ""}<p class="inline-note">Nudges are refused while PHD2 is guiding.</p>${!offline && state.reconnect === "needed" ? `<button class="btn" data-action="reconnect" ${gatedAttrs()}>Reconnect mount</button>` : ""}${errorBox()}`;
  }
  // The settle state (status.phd2.settle, spec 3.4): the server's sentence verbatim, composed from
  // state/rms_px when it has none. Recalibrate re-guides with recalibrate: true behind a confirm.
  function settleText(p) {
    const settle = p?.settle || null;
    if (settle?.detail) return String(settle.detail);
    if (settle?.state === "settling") return "settling…";
    if (settle?.state === "settled") return `settled${settle.rms_px != null ? ` (${Number(settle.rms_px).toFixed(2)} px)` : ""}`;
    if (settle?.state === "failed") return `settle failed: ${settle.error || "PHD2 did not report a reason"}`;
    return "no settle yet";
  }
  function guideHtml() {
    const p = state.status?.phd2 || {};
    const guiding = guidingActive(p);
    const pill = `<span class="pill fill mono">${esc(p.running ? (p.state || "running").toUpperCase() : "NOT RUNNING")}</span>`;
    if (!p.running) return `${commonTitle("Guide", "monitor", pill)}
      <section class="card stack"><p class="body-copy">PHD2 is not running.</p><button class="btn" data-action="phd2-start" ${gatedAttrs()}>Start PHD2</button></section>${errorBox()}`;
    const lastAlert = p.last_alert;
    return `${commonTitle("Guide", "monitor", pill)}
      <section class="card stack"><div class="row between"><span class="label">RMS RA · last 60 steps</span><strong class="mono" style="font-size:28px">${shown(num(p.rms_ra_arcsec), "not guiding", v => `${v.toFixed(2)}″`)}</strong></div>${sparkline(state.rmsHistory, "Guide RMS trend", "trend after two readings", 70)}</section>
      <section class="card compact stack" id="guide-settle"><div class="row between"><span class="label">Settle</span><strong class="mono">${esc(settleText(p))}</strong></div></section>
      <section class="card grid2"><div class="stack"><span class="label">Star SNR</span><strong class="mono" style="font-size:20px">${shown(num(p.star_snr), "no star")}</strong></div><div class="stack"><span class="label">Exposure</span><strong class="mono" style="font-size:20px">${na("not reported")}</strong></div><span class="muted tiny" style="grid-column:1/-1">${p.connected ? "equipment connected" : na("equipment not connected")}</span></section>
      <div class="grid2"><button class="gbtn" data-action="phd2-loop">Loop</button><button class="gbtn" data-action="phd2-select">Auto-select star</button><button class="gbtn ${guiding ? "on" : ""}" data-action="phd2-guide">Guide</button><button class="gbtn" data-action="phd2-stop">Stop</button></div>
      <button class="btn2" data-action="phd2-recalibrate" ${gatedAttrs()}>Recalibrate</button><p class="tiny muted">Recalibrate after moving the Dob a lot or turning the guide camera; wait for "settled".</p>
      <section><span class="label">Recent</span>${lastAlert ? `<div class="list-row"><span>${esc(typeof lastAlert === "string" ? lastAlert : lastAlert.message || JSON.stringify(lastAlert))}</span></div>` : `<div class="list-row">${na("no events yet")}</div>`}</section>${errorBox()}`;
  }
  function monitorHtml() {
    const cpu = state.status?.cpu || {};
    const temp = num(cpu.temp_c);
    const free = num(state.status?.storage?.free_gb);
    const alerts = sortAlerts(state.alerts);   // newest first, whatever order they arrived in
    const throttle = !cpu.throttled_hex ? na("throttle state unknown") : cpu.throttled_hex === "0x0" ? "not throttled" : `throttled ${esc(cpu.throttled_hex)}${cpu.flags?.length ? ` · ${cpu.flags.map(esc).join(" · ")}` : ""}`;
    return `<h1>More</h1>
      <nav class="more-nav" aria-label="More screens"><button class="hub-link" data-action="nav" data-screen="mount">${icon("arrowW")}Mount</button><button class="hub-link" data-action="nav" data-screen="guide">${icon("crosshair")}Guide</button><button class="hub-link" data-action="nav" data-screen="jobs">${icon("dots")}Jobs</button><button class="hub-link" data-action="nav" data-screen="end">${icon("power")}End</button><button class="hub-link" data-action="nav" data-screen="help">${icon("help")}Help</button></nav>
      <section class="card compact stack"><div class="row between"><span class="label">CPU · last hour</span><strong class="mono" style="font-size:22px">${shown(temp, "no reading", v => `${v.toFixed(1)} °C`)}</strong></div>${sparkline(state.cpuHistory, "CPU temperature trend", "trend after two readings", 64)}<span class="mono tiny muted">${throttle}</span></section>
      <section class="card compact grid2"><div><span class="label">SSD</span><strong class="mono" style="display:block;font-size:20px">${shown(free, "not mounted", v => `${Math.round(v)} GB free`)}</strong></div><div><span class="label">SD buffer</span><strong class="mono" style="display:block;font-size:20px">${shown(state.status?.storage?.buffer_files, "unknown", v => `${v} files`)}</strong></div></section>
      <section><span class="label">Alerts</span>${alerts.length ? groupedAlertRows(alerts) : `<div class="list-row muted">No alerts tonight</div>`}</section>${errorBox()}`;
  }
  function guideInline(markdown) {
    return esc(markdown).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  }
  function renderGuideMarkdown(markdown) {
    const output = [];
    let paragraph = [];
    let list = null;
    const flushParagraph = () => {
      if (paragraph.length) output.push(`<p>${guideInline(paragraph.join(" "))}</p>`);
      paragraph = [];
    };
    const closeList = () => {
      if (list) output.push(`</${list}>`);
      list = null;
    };
    for (const line of markdown.split(/\r?\n/)) {
      const trimmed = line.trim();
      if (!trimmed) { flushParagraph(); closeList(); continue; }
      const heading = /^(#{1,3})\s+(.*)$/.exec(trimmed);
      if (heading) {
        flushParagraph(); closeList();
        output.push(`<h${heading[1].length}>${guideInline(heading[2])}</h${heading[1].length}>`);
        continue;
      }
      const item = /^-\s+(.*)$/.exec(trimmed);
      const ordered = /^\d+\.\s+(.*)$/.exec(trimmed);
      if (item || ordered) {
        flushParagraph();
        const nextList = ordered ? "ol" : "ul";
        if (list !== nextList) { closeList(); list = nextList; output.push(`<${list}>`); }
        output.push(`<li>${guideInline((item || ordered)[1])}</li>`);
        continue;
      }
      if (list && /^\s+/.test(line) && output.length && output[output.length - 1].endsWith("</li>")) {
        const last = output.length - 1;
        output[last] = output[last].replace(/<\/li>$/, ` ${guideInline(trimmed)}</li>`);
        continue;
      }
      closeList();
      paragraph.push(trimmed);
    }
    flushParagraph(); closeList();
    return output.join("");
  }
  function helpHtml() {
    return `${commonTitle("Help", "monitor")}<article class="help-content">${state.helpMarkdown ? renderGuideMarkdown(state.helpMarkdown) : `<p class="inline-note">Loading the offline usage guide…</p>`}</article>${errorBox()}`;
  }
  function jobOutcome(job) {
    if (job.exit_code === 0 || job.state === "succeeded") return "done";
    if (job.exit_code === 130 || job.state === "cancelled") return "stopped";
    if (job.exit_code === 2 || job.state === "refused") return job.refusal_line || job.result?.refused || job.error || job.result?.error || job.result?.message || "Refused: the operation was not run.";
    if (job.exit_code === 1 || job.state === "failed") {
      const detail = job.error || job.result?.error || job.result?.message || job.result?.reason || "runtime failure";
      return `failed: ${String(detail).split(/\r?\n/).filter(Boolean).at(-1) || "runtime failure"}`;
    }
    if (job.exit_code === 3) return `failed: ${job.error || job.result?.message || "unmount failed; Pi not powered off"}`;
    return job.waiting_for ? `${job.state} · ${job.waiting_for}` : job.state;
  }
  function jobsHtml() {
    const selected = state.jobs.find(j => j.id === state.selectedJob) || state.jobs[0];
    const jobs = state.jobs.length ? state.jobs : [];
    return `${commonTitle("Jobs", "monitor")}
      <section aria-label="Jobs tonight">${jobs.length ? jobs.map(job => `<button class="job-row" style="width:100%;border-left:0;border-right:0;border-bottom:0;background:transparent;color:var(--ink);text-align:left" data-action="select-job" data-id="${esc(job.id)}"><span class="job-state ${esc(job.state)}">${esc(job.state === "succeeded" ? "DONE" : job.state.toUpperCase())}</span><span class="grow">${esc(job.params?.label || job.params?.target || job.kind)}</span><span class="mono tiny muted">${esc(job.started_at ? new Date(job.started_at).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit",hour12:false}) : "now")}</span></button>`).join("") : `<p class="inline-note">No jobs yet.</p>`}</section>
      ${selected ? `<section class="card stack"><div class="row between"><strong>${esc(selected.kind)}${selected.params?.label ? ` · ${esc(selected.params.label)}` : ""}</strong><span class="mono tiny">${selected.exit_code != null ? `exit ${esc(selected.exit_code)}` : esc(selected.state)}</span></div><p>${esc(jobOutcome(selected))}</p><pre id="job-log" class="log-box">${esc(state.logText?.[selected.id] ?? "Loading log…")}</pre>${selected.state === "running" || selected.state === "queued" ? `<button class="btn2" data-action="job-cancel" data-id="${esc(selected.id)}">Cancel job</button>` : ""}</section>` : ""}${errorBox()}`;
  }
  function endHtml() {
    const check = state.shutdownCheck;
    const holders = check?.holders || [];
    const phd = state.status?.phd2;
    return `${commonTitle("End of night", "monitor")}
      ${(() => { const s = imagingState(); return `<section class="card compact end-step"><span class="num ${s === "stopped" ? "done" : "hollow"}">1</span><strong class="grow">Stop the sequence</strong><span class="mono tiny muted">${s === "unknown" ? na("imaging state unknown") : esc(s)}</span>${["running", "paused"].includes(s) ? `<button class="btn2 compact" data-action="sequence-stop">Stop</button>` : ""}</section>`; })()}
      <section class="card compact end-step"><span class="num ${guidingActive() ? "hollow" : "done"}">2</span><strong class="grow">Stop guiding</strong><span class="mono tiny muted">PHD2 ${phd ? (phd.state === "Guiding" ? "guiding" : esc(guidingActive() ? phd.state : phd.running ? "not guiding" : "not running")) : na("state unknown")}</span>${guidingActive() ? `<button class="btn2 compact" data-action="phd2-stop">Stop</button>` : ""}</section>
      <section class="card strong stack"><div class="row"><span class="num">3</span><h2 style="font-size:16px">Free the SSD</h2></div>${check ? holders.length ? `<div class="alert-banner" style="margin:0"><strong>${holders.length} app${holders.length===1?" is":"s are"} still using the SSD</strong></div><p class="mono tiny">${holders.map(h=>`${esc(h.comm)} · pid ${esc(h.pid)}`).join("\n")}</p><p class="body-copy">Close it in VNC, or cd out of /Volumes/DragonSSD, then check again.</p>` : `<p class="inline-note">No processes are using the SSD.</p>` : `<p class="inline-note">Check which processes are using the SSD before shutdown.</p>`}<button class="btn2" data-action="shutdown-check">Check again</button></section>
      <section class="card compact end-step"><span class="num">4</span><div class="grow"><h2 style="font-size:16px">Shut down the Pi</h2><p class="body-copy">Then wait for the green ACT LED to stop, and remove power: Pi → hub → E4.</p></div></section>
      <button class="btn" data-action="shutdown" ${holders.length ? "disabled" : ""}>Shut down Pi${holders.length ? " (free the SSD first)" : ""}</button>${errorBox()}`;
  }
  function targetRow(result) {
    const target = state.status?.whereami?.target;
    const name = target?.name || (target ? `RA ${num(target.ra_h)?.toFixed(3)} h` : "");
    const offset = result?.target_offset ? offsetHtml(result.target_offset) : "";
    return `<section class="card ${offset ? "strong" : "compact"} stack target-row"><div class="row between"><span class="grow">${name ? `Target <strong>${esc(name)}</strong>` : na("no target set")}</span><button class="btn2 compact" data-action="target-sheet">${name ? "Change" : "Set"}</button></div>${offset}</section>`;
  }
  function offsetHtml(t) {
    const dra = num(t.d_ra_deg), ddec = num(t.d_dec_deg), sep = num(t.sep_deg), cost = num(t.cost_min);
    const ew = dra == null ? na("RA offset unknown") : `${Math.abs(dra).toFixed(2)}° ${dra < 0 ? "W" : "E"}`;
    const ns = ddec == null ? na("Dec offset unknown") : `${Math.abs(ddec).toFixed(2)}° ${ddec < 0 ? "S" : "N"}`;
    const travel = dra == null || cost == null ? na("platform time unknown") : `Target is ${dra < 0 ? "west" : "east"} · costs about ${cost.toFixed(1)} min of platform travel`;
    return `<div class="target-offset stack"><strong style="font-size:20px">${shown(sep, "separation unknown", v => `${v.toFixed(2)}° away`)}: ${ew}, ${ns}</strong><span class="body-copy">${travel}</span></div>`;
  }
  function targetSheetHtml() {
    const target = state.status?.whereami?.target;
    return `<h2>Target</h2><p class="tiny">${target ? `Now: ${esc(target.name || `RA ${num(target.ra_h)?.toFixed(3)} h, Dec ${num(target.dec_deg)?.toFixed(2)}°`)}` : na("no target set")}</p>
      <label class="field"><span class="label">Name (e.g. M31)</span><input id="target-name" autocomplete="off"></label><button class="btn" data-action="target-set-name">Set by name</button>
      <div class="grid2"><label class="field"><span class="label">RA (h)</span><input id="target-ra" inputmode="decimal"></label><label class="field"><span class="label">Dec (°)</span><input id="target-dec" inputmode="decimal"></label></div><button class="btn2" data-action="target-set-coords">Set by RA/Dec</button>
      <div class="confirm-actions"><button class="btn2" data-action="target-clear">Clear</button><button class="btn2" data-action="sheet-cancel">Cancel</button></div>`;
  }
  function whereHtml() {
    const result = state.whereResult;
    const job = state.jobs.find(j => j.id === state.whereJobId);
    // The job event can end the job just before startWhereAmI has the result: still "working".
    if (job && (!JOB_TERMINAL.includes(job.state) || (state.whereWaiting && !result && !state.whereError))) {
      const phase = job.waiting_for || job.result?.phase || null;
      return `${commonTitle("Where am I?", state.whereSource || "mount")}<section class="card stack"><div class="row"><span class="status-dot"></span><strong>${phase === "solving" ? "Solving…" : phase === "capturing" ? "Capturing…" : "Working…"}</strong></div><p class="mono muted">Hint: ${shown(job.result?.hint_source, "auto (target / last solve ladder)")}</p><p class="mono tiny muted">Elapsed ${Math.max(0,((Date.now()-state.whereStarted)/1000)).toFixed(1)} s</p>${state.focusPaused ? `<p class="inline-note">live view paused</p>` : ""}</section>${errorBox()}`;
    }
    if (state.whereError) return `${commonTitle("Where am I?", state.whereSource || "mount")}<section class="error-box" role="alert"><strong>${esc(state.whereError)}</strong></section><p class="inline-note">No result was saved. The camera is available again.</p><button class="btn" data-action="whereami">Again</button>${state.focusPaused ? `<p class="inline-note">live view paused</p>` : ""}${errorBox()}`;
    if (!result) return `${commonTitle("Where am I?", state.whereSource || "mount")}${targetRow(null)}<p class="inline-note">One frame is solved with the target/last-solve hint ladder. During a watch, the newest usable burst is reused.</p><button class="btn" data-action="whereami">Where am I?</button><button class="btn2" data-action="blind-ask">No usable hint · blind solve</button>${errorBox()}`;
    const nearby = result.nearest || [];
    return `${commonTitle("Where am I?", state.whereSource || "mount")}
      <section class="card stack"><div class="grid2"><div class="stack" style="gap:2px"><span class="label">RA</span><strong class="mono" style="font-size:22px">${shown(num(result.ra_h), "not solved", formatRa)}</strong></div><div class="stack" style="gap:2px"><span class="label">Dec</span><strong class="mono" style="font-size:22px">${shown(num(result.dec_deg), "not solved", formatDec)}</strong></div></div><span class="mono tiny muted">rotation ${shown(num(result.rotation_deg), "—", v => `${v.toFixed(1)}°`)} · ${shown(num(result.scale_arcsec_px), "—", v => `${v.toFixed(2)}″/px`)} · solved in ${shown(num(result.solve_s), "—", v => `${v.toFixed(1)} s`)} · hint: ${shown(result.hint_source, "—")}</span></section>
      ${targetRow(result)}
      <button class="btn" data-action="sync-ekos">Sync Ekos to this position</button><span class="tiny muted" style="text-align:center;margin-top:-4px">The app reads the mount back to confirm the sync took.</span>
      <section><span class="label">Nearby</span>${nearby.length ? nearby.map(o=>`<div class="list-row"><span class="grow">${esc(o.name)}</span><span class="mono">${shown(num(o.sep_deg), "—", v => `${v.toFixed(2)}°`)}</span></div>`).join("") : `<div class="list-row">${na("nothing in the offline catalog nearby")}</div>`}</section>
      <p class="body-copy">Valid until you move the Dob by hand. Platform motion is followed automatically.</p><div class="grid2"><button class="btn2" data-action="whereami">Again</button><button class="btn2" data-action="use-align-hint">Use as align hint</button></div>${errorBox()}`;
  }
  function formatRa(hours) {
    let total = ((Number(hours) % 24) + 24) % 24 * 3600;
    const h=Math.floor(total/3600), m=Math.floor(total%3600/60), s=Math.floor(total%60);
    return `${String(h).padStart(2,"0")}h ${String(m).padStart(2,"0")}m ${String(s).padStart(2,"0")}s`;
  }
  function formatDec(degrees) {
    const value=Number(degrees), sign=value>=0?"+":"−", a=Math.abs(value), d=Math.floor(a), m=Math.floor((a-d)*60);
    return `${sign}${d}° ${String(m).padStart(2,"0")}′`;
  }
  function editingOnScreen() {
    const active = document.activeElement;
    return Boolean(active && screenNode.contains(active) && active.matches("input, select, textarea"));
  }
  // Periodic status ticks must not replace the screen DOM: replaying HTML aborts an active hold
  // press and wipes whatever the user is typing or dragging.
  function statusTick() {
    if (state.hold || editingOnScreen()) { updateStatusStrip(); return; }
    render();
  }
  function render() {
    if (!screenNode) return;
    if (state.hold) { updateStatusStrip(); return; }
    let html;
    switch (state.screen) {
      case "tonight": html = tonightHtml(); break;
      case "align-slew": html = alignSlewHtml(); break;
      case "align-result": html = alignResultHtml(); break;
      case "align-watch": html = alignWatchHtml(); break;
      case "align-timelapse": html = alignTimelapseHtml(); break;
      case "focus": html = liveViewHtml(); break;
      case "image-setup": html = imageFormHtml(false); break;
      case "image-saved": html = imageFormHtml(true); break;
      case "image-running": html = imageRunningHtml(); break;
      case "mount": html = mountHtml(); break;
      case "guide": html = guideHtml(); break;
      case "monitor": html = monitorHtml(); break;
      case "jobs": html = jobsHtml(); break;
      case "end": html = endHtml(); break;
      case "whereami": html = whereHtml() + roughHtml(); break;
      case "help": html = helpHtml(); break;
      default: state.screen = "tonight"; html = tonightHtml();
    }
    // F6: the travel sheet floats under STOP on every screen, not just Tonight.
    screenNode.innerHTML = stopFailureHtml() + usbDeadHtml() + html + travelPromptHtml();
    updateAlertsDot();
    syncTravelTone();
    if (!clockOk()) {
      const reason = state.status?.clock?.detail || "set the Pi clock first";
      const allowed = new Set(["nav", "clock", "preflight", "shutdown-check", "shutdown", "dismiss-error", "dismiss-alert", "dismiss-stop-failure", "dismiss-reconnect-result", "preconditions-cancel", "ekos-stop", "ekos-restart-cancel"]);
      screenNode.querySelectorAll("button[data-action]").forEach(button => {
        if (allowed.has(button.dataset.action)) return;
        button.disabled = true;
        button.setAttribute("aria-disabled", "true");
        button.title = reason;
        button.setAttribute("aria-describedby", "clock-gate-reason");
      });
      ($("#stop-failure") || screenNode).insertAdjacentHTML($("#stop-failure") ? "afterend" : "afterbegin", `<p id="clock-gate-reason" class="clock-lock-note" role="status">${esc(reason)} · controls are locked until the clock is set.</p>`);
    }
    applyPendingButtons(screenNode);
    routeNav();
    updateStatusStrip();
    ensurePreviewFrame();
    if (state.screen === "jobs" && state.selectedJob) loadJobLog(state.selectedJob);
  }
  async function loadJobs() {
    try {
      const response = await api("/jobs");
      replaceJobs(Array.isArray(response) ? response : response.jobs || []);
      if (!state.selectedJob && state.jobs.length) state.selectedJob = state.jobs[0].id;
      render();
    } catch (error) { showError(error); }
  }
  function scheduleJobLog(id) {
    state.logTimers ||= {};
    clearTimeout(state.logTimers[id]);
    state.logTimers[id] = setTimeout(() => {
      delete state.logTimers[id];
      if (state.screen === "jobs" && state.selectedJob === id) loadJobLog(id);
    }, 3000);
  }
  async function loadJobLog(id) {
    if (!id || state.logLoading?.[id]) return;
    state.logLoading ||= {};
    state.logOffsets ||= {};
    state.logText ||= {};
    state.logLoading[id] = true;
    const from = state.logOffsets[id] || 0;
    try {
      const data = await api(`/jobs/${encodeURIComponent(id)}/log?from=${from}`);
      state.logText[id] = (state.logText[id] || "") + (data.text || "");
      state.logOffsets[id] = Number(data.next ?? from);
    } catch (error) {
      state.logText[id] = apiErrorMessage(error);
    } finally {
      state.logLoading[id] = false;
      const node = $("#job-log");
      if (node && state.screen === "jobs" && state.selectedJob === id) {
        node.dataset.id = id;
        node.textContent = state.logText[id] || "";
      }
      if (state.screen === "jobs" && state.selectedJob === id) scheduleJobLog(id);
    }
  }
  // The fresh read the Site row prefers (see gpsBlock): one non-blocking GET on entering an align
  // screen. A server without /api/gps simply leaves the status block (or its absence) in charge.
  async function loadGps() {
    try {
      const gps = await api("/gps");
      if (gps && typeof gps === "object") {
        if (state.status) state.status.gps = gps;   // one source: the next status replaces this
        else state.gpsFresh = gps;                  // ...unless no status has arrived yet
        if (state.screen.startsWith("align-")) render();
      }
    } catch (error) { /* older server, or no /api/gps: status.gps is all there is */ }
  }
  // Store the current 3D fix, or go back to the default site. The row re-renders from the answer's
  // site object; a 409 (no fix) goes through the usual error box.
  async function chooseSite(source) {
    await runPending(`site-${source}`, source === "gps" ? "Using GPS site…" : "Using default site…", async () => {
      const data = await api("/site", { method: "POST", body: { source } });
      if (data?.site && state.status) state.status.site = data.site;
    });
  }
  async function loadAlignData() {
    const preset = state.screen === "align-watch" ? "watch" : state.screen === "align-timelapse" ? "align" : "slew";
    try {
      const folders = preset === "align" ? await api("/align/folders?limit=20") : null;
      if (folders) state.alignFolders = folders.folders || [];
      const folder = (state.alignFolders || []).find(f => f.path === state.selectedFolder);
      const object = preset === "align" ? folder?.object : preset === "watch" ? "north-2" : "north-1";
      const run = state.screen === "align-result" ? latestJob(["slew", "align"], j => j.result) : latestJob([preset], j => j.state !== "queued");
      const [presetData, labels, hintData, trend] = await Promise.all([
        api("/align/presets"),
        object ? api(`/align/labels?${new URLSearchParams({ preset, object })}`) : Promise.resolve(null),
        api("/align/hint"),
        run ? api(`/align/trend?job_id=${encodeURIComponent(run.id)}`).catch(() => null) : Promise.resolve(null)
      ]);
      state.alignSettings = presetData.presets || state.alignSettings || {};
      if (labels) { state.alignLabels = labels; state.nextLabel = labels.next_label || labels.label; }
      if (preset === "watch") state.watchTrend = trend; else state.alignTrend = trend;
      if (state.screen === "align-timelapse" && hintData?.hint && !hintData.hint.stale && !state.hintManuallyEdited) {
        state.alignHint = { ra_h: hintData.hint.ra_h, dec_deg: hintData.hint.dec_deg };
        state.alignHintSource = "whereami";
        state.alignHintAge = hintData.hint.age_s != null ? `${Math.floor(hintData.hint.age_s / 60)} min ago` : "recent";
      }
      if (state.screen.startsWith("align-")) statusTick();
    } catch (error) {
      if (error.status !== 404) showError(error);
    }
  }
  async function loadExistingWhere() {
    if (state.whereJobId || Date.now() - state.whereStarted < 10000) return;
    try {
      const data = await api("/jobs");
      const jobs = Array.isArray(data) ? data : data.jobs || [];
      replaceJobs(jobs);
      const latest = jobs.find(job => job.kind === "whereami" && job.state === "succeeded");
      if (latest) {
        state.whereJobId = latest.id;
        state.whereResult = latest.result || null;
      }
      if (state.screen === "whereami") render();
    } catch (error) {
      if (error.status !== 404) showError(error);
    }
  }
  async function loadMount() {
    try {
      state.mount = await api("/mount");
      syncNudge(state.mount?.nudge);
      updateStatusStrip();
      render();
    } catch (error) { showError(error); }
  }
  async function loadSequences() {
    try {
      const data = await api("/ekos/sequences");
      state.savedSequences = data.sequences || data || [];
      if (!state.selectedSequence && state.savedSequences.length) state.selectedSequence = state.savedSequences[0];
      render();
    } catch (error) { if (error.status !== 404) showError(error); }
  }
  async function checkShutdown() {
    try { state.shutdownCheck = await api("/shutdown/check"); render(); }
    catch (error) { showError(error); }
  }
  async function doClock() {
    const data = await api("/clock", { method: "POST", body: { epoch_ms: Date.now() } });
    state.clockResult = data;
    setStatus(await api("/status"));
    toast(`Clock set · offset ${Number(data.offset_s || 0).toFixed(1)} s`);
    render();
  }
  async function runPreflight() {
    await runPending("preflight", "Running preflight…", async () => {
      const data = await api("/preflight", { method: "POST", body: {} });
      if (data.checks) state.preflight = data;
      else if (data.job_id) {
        const job = await waitJob(data.job_id);
        state.preflight = job.result;
      }
      state.preflightLoaded = true;
      await refreshStatus();       // the night checklist's preflight row updates at once
      render();
    });
  }
  async function createJob(kind, params = {}) {
    const data = await api("/jobs", { method: "POST", body: { kind, params } });
    const id = data.job_id || data.id;
    if (id) {
      state.selectedJob = id;
      const job = await api(`/jobs/${encodeURIComponent(id)}`);
      mergeJob(job);
      return state.jobs.find(existing => existing.id === job.id);
    }
    return data;
  }
  function captureSettings(preset) {
    return state.alignSettings?.[preset] || { exposure: 1, gain: 260, offset: 10, frames: preset === "align" ? 5 : 3, interval: preset === "watch" ? 240 : 15, bursts: 2 };
  }
  async function saveCaptureSettings() {
    const form = $("#capture-form");
    if (!form) return;
    const preset = state.capturePreset;
    const values = Object.fromEntries(["exposure", "gain", "offset", "frames", "interval", "bursts"].map(key => [key, Number(form.elements[key].value)]));
    const result = await api("/align/presets", { method: "POST", body: { preset, ...values } });
    state.alignSettings ||= {};
    state.alignSettings[preset] = result.values || values;
    state.captureEdit = false;
    render();
    toast("Capture settings saved.");
  }
  async function startCapture(preset) {
    const folder = (state.alignFolders || []).find(f => f.path === state.selectedFolder);
    const object = preset === "align" ? folder?.object || "north-3" : preset === "watch" ? "north-2" : state.alignLabels?.label || "north-1";
    await runPending(`start-capture:${preset}`, "Starting capture…", async () => {
      const job = await createJob("capture", { object, preset, ...captureSettings(preset) });
      state.captureJobId = job.id;
      render();
      toast("Capture started.");
    });
  }
  function completeCapture(object) {
    return state.jobs.find(job => job.kind === "capture" && job.state === "succeeded" &&
      (job.params?.object === object || job.result?.summary?.object === object) &&
      (job.result?.summary?.watch_dir || job.result?.summary?.object_dir));
  }
  async function waitJob(id, timeout = 180000) {
    const start = Date.now();
    while (Date.now() - start < timeout) {
      const job = await api(`/jobs/${encodeURIComponent(id)}`);
      mergeJob(job);
      if (JOB_TERMINAL.includes(job.state)) return job;
      if ((state.screen === "whereami" && job.id === state.whereJobId) || state.screen.startsWith("align-")) statusTick();
      await new Promise(resolve => setTimeout(resolve, 700));
    }
    throw new Error("Job is still running; open Jobs for its status.");
  }
  async function startWhereAmI(hint = "auto") {
    if (!clockOk()) { toast("set the Pi clock first"); return; }
    if (state.screen !== "whereami") state.whereSource = state.screen;
    state.whereResult = null;
    state.whereError = null;
    state.whereStarted = Date.now();
    state.whereJobId = null;
    if (state.whereSource === "focus" && state.live) state.focusPaused = true;
    navigate("whereami");
    state.whereWaiting = true;
    try {
      const data = await api("/whereami", { method: "POST", body: { hint, frame: "auto", confirm: hint === "blind" } });
      state.whereJobId = data.job_id;
      render();
      const job = await waitJob(data.job_id);
      if (job.state === "succeeded") {
        state.whereResult = job.result || {};
        state.whereError = null;
        if (state.whereSource === "align-timelapse") {
          state.alignHint = { ra_h: state.whereResult.ra_h, dec_deg: state.whereResult.dec_deg };
          state.alignHintSource = "whereami";
          state.alignHintAge = "just now";
          state.hintManuallyEdited = false;
          navigate("align-timelapse");
          return;
        }
        if (state.whereSource === "focus") {
          state.focusMessage = state.focusPaused ? "Where am I solved · live view resuming…" : "Where am I solved · live view resumed.";
          navigate("focus");
          return;
        }
      } else {
        state.whereError = job.error || job.result?.reason || job.result?.message || job.result?.refusal || job.state;
        if (state.whereSource === "focus") {
          state.focusMessage = state.focusPaused ? `Where am I failed: ${state.whereError} · live view resuming…` : `Where am I failed: ${state.whereError} · live view resumed.`;
          navigate("focus");
          return;
        }
      }
      render();
    } catch (error) {
      if (error?.payload?.error?.code === "no_hint" && hint === "auto") {
        state.lastError = null;
        state.whereWaiting = false;
        await askBlind();
      } else if (state.whereSource === "focus") {
        state.focusPaused = false;
        state.focusMessage = `Where am I failed: ${apiErrorMessage(error)} · live view resumed.`;
        navigate("focus");
      } else showError(error);
    } finally {
      state.whereWaiting = false;
    }
  }
  async function askBlind() {
    const ok = await confirmDialog("No usable hint — a blind solve takes ~3 min on the Pi. Pick a rough area instead?", "Blind solve");
    if (!ok) return;
    state.screen = "whereami";
    state.roughOpen = true;
    render();
  }
  // Rough areas for a solve without a usable hint. Everything here is true for tonight: the target
  // the user set, and the zenith and bright stars worked out from the site and the Pi's clock.
  const BRIGHT_STARS = [                     // J2000: RA (h), Dec (deg)
    ["Alpheratz", 0.140, 29.09], ["Mirfak", 3.405, 49.86], ["Aldebaran", 4.599, 16.51], ["Capella", 5.278, 46.00],
    ["Betelgeuse", 5.920, 7.41], ["Sirius", 6.752, -16.72], ["Procyon", 7.655, 5.23], ["Pollux", 7.755, 28.03],
    ["Regulus", 10.139, 11.97], ["Dubhe", 11.062, 61.75], ["Spica", 13.420, -11.16], ["Arcturus", 14.261, 19.18],
    ["Antares", 16.490, -26.43], ["Vega", 18.616, 38.78], ["Altair", 19.846, 8.87], ["Deneb", 20.690, 45.28],
    ["Fomalhaut", 22.961, -29.62]
  ];
  const STAR_MIN_ALT_DEG = 25;
  function siderealHours(epochMs, lonDeg) {   // mean sidereal time; seconds do not matter here
    const days = epochMs / 86400000 + 2440587.5 - 2451545.0;
    return ((((280.46061837 + 360.98564736629 * days + lonDeg) / 15) % 24) + 24) % 24;
  }
  function altitudeDeg(raH, decDeg, lstH, latDeg) {
    const rad = Math.PI / 180, dec = decDeg * rad, lat = latDeg * rad;
    return Math.asin(Math.sin(dec) * Math.sin(lat) + Math.cos(dec) * Math.cos(lat) * Math.cos((lstH - raH) * 15 * rad)) / rad;
  }
  function roughAreas() {
    const target = state.status?.whereami?.target;
    const ra = num(target?.ra_h), dec = num(target?.dec_deg);
    const areas = [
      ra != null && dec != null ? { label: `Tonight’s target${target.name ? `: ${target.name}` : ""}`, ra_h: ra, dec_deg: dec }
        : { label: "Tonight’s target: none set" },
      { label: "Polaris area", ra_h: 2.53, dec_deg: 89.26 }
    ];
    const lat = num(siteBlock()?.lat), lon = num(siteBlock()?.lon), now = clockNow();
    if (lat == null || lon == null || now == null) return areas;
    const lst = siderealHours(now, lon);
    const stars = BRIGHT_STARS.map(([name, raH, decDeg]) => ({ label: name, ra_h: raH, dec_deg: decDeg, alt: altitudeDeg(raH, decDeg, lst, lat) }))
      .filter(star => star.alt >= STAR_MIN_ALT_DEG).sort((a, b) => b.alt - a.alt);
    return [...areas, { label: "Zenith (straight up)", ra_h: Number(lst.toFixed(3)), dec_deg: lat },
      ...stars.map(star => ({ ...star, label: `${star.label} · ${Math.round(star.alt)}° up`, star: true }))];
  }
  function roughHtml() {
    if (!state.roughOpen) return "";
    const choices = state.roughChoices = roughAreas();
    const button = (c, i) => `<button class="btn2" data-action="rough-hint" data-index="${i}"${c.ra_h == null ? " disabled" : ""}>${esc(c.label)}</button>`;
    const stars = choices.map((c, i) => c.star ? button(c, i) : "").join("");
    return `<section class="card stack modal-choice"><span class="label">Choose a rough area</span>${choices.map((c, i) => c.star ? "" : button(c, i)).join("")}${stars ? `<div class="grid2">${stars}</div>` : ""}<button class="btn2" data-action="blind-confirm">Blind solve anyway</button></section>`;
  }
  async function syncEkos() {
    await runPending("sync-ekos", "Syncing…", async () => {
      const selected = state.jobs.find(j => j.id === state.whereJobId) || state.jobs.find(j => j.kind === "whereami" && j.state === "succeeded");
      await api("/mount/sync", { method: "POST", body: { job_id: selected?.id || state.whereJobId, confirm: true } });
      // A 200 means the mount read the position back (a sync that did not take is a 500).
      toast("Ekos synced: the mount reads back this position.");
      if (state.whereSource === "tonight") navigate("tonight");   // straight back to the checklist (U14)
    }, () => confirmDialog("Sync Ekos to this solved position? Confirm the Dob has not been moved by hand since the solve.", "Sync Ekos"));
  }
  async function startSlew() {
    const label = state.alignLabels?.label || "north-1";
    const capture = completeCapture("north-1");
    if (!capture) { toast("Start capture and wait for its bursts before starting the slew."); return; }
    await runPending("slew-start", "Starting…", async () => {
      const job = await createJob("slew", { label, capture_job_id: capture.id, hint_ra: state.alignHint?.ra_h, hint_dec: state.alignHint?.dec_deg });
      if (job.id) state.slewJobId = job.id;
      navigate("align-slew");
    }, () => confirmDialog("Platform at START end, tracking on. This slews the platform ~6° west/east.", "Start slew cycle"));
  }
  async function slewCycle() {
    const current = state.jobs.find(j => j.kind === "slew" && ["running", "waiting_input"].includes(j.state));
    if (current) await runPending("slew-cycle", "Running cycle…", async () => {
      await api(`/jobs/${encodeURIComponent(current.id)}/input`, { method: "POST", body: { action: "cycle" } });
      toast("Cycle started.");
    });
    else await startSlew();
  }
  async function startWatch() {
    const capture = completeCapture("north-2");
    if (!capture) { toast("Start capture and wait for its bursts before starting the watch."); return; }
    await runPending("watch-start", "Starting watch…", async () => {
      await createJob("watch", { label: state.alignLabels?.label || "north-2", capture_job_id: capture.id });
      render();
    });
  }
  async function watchInput(action, markId) {
    const watch = state.jobs.find(j => j.kind === "watch" && ["running", "waiting_input"].includes(j.state));
    // A 200 {"duplicate": true} for a repeated id or a same-kind mark within 2 s is success, not an
    // error (api() only throws on a non-2xx status).
    if (watch) await api(`/jobs/${encodeURIComponent(watch.id)}/input`, { method: "POST", body: { action, mark_id: markId } });
    toast(action === "mark_slew" ? "Marked I slewed." : "Marked base moved.");
  }
  async function startTimelapse() {
    const folder = (state.alignFolders || []).find(f => f.path === state.selectedFolder);
    if (!folder) { toast("Pick a capture folder first."); return; }
    const ra = num($("#hint-ra")?.value), dec = num($("#hint-dec")?.value);
    const label = state.alignLabels?.label || String(folder.object).replace(/[^A-Za-z0-9._+-]+/g, "-").replace(/^[-.]+/, "");
    const params = { raw_dir: folder.path, label };
    if (ra != null && dec != null) { params.hint_ra = ra; params.hint_dec = dec; }
    await runPending("timelapse-solve", "Solving…", async () => {
      const job = await createJob("align", params);
      state.selectedJob = job.id;
      navigate("align-result");
    }, (ra == null || dec == null) ? async () => {
      const ok = await confirmDialog("No RA/Dec hint. A blind solve takes about 3 min per frame on the Pi. Solve blindly?", "Blind solve");
      if (ok) params.blind = true;
      return ok;
    } : null);
  }
  async function armNudge(armed) {
    if (armed) {
      const ok = await confirmDialog("Arm W/E nudge controls? Nudges are refused while PHD2 is guiding and disarm after 120 seconds.", "Arm nudge");
      if (!ok) return;
    }
    const result = await api("/mount/arm", { method: "POST", body: { armed } });
    state.mount = { ...state.mount, nudge: { ...(state.mount?.nudge || {}), ...result } };
    state.mountArmedUntil = result.armed ? Date.now() + Math.max(0, Number(result.left_s) || 0) * 1000 : 0;
    render();
  }
  // H7: below 120" the server deliberately does not measure the move (the mount's RA readback is
  // 15" quantized and lags): show that instead of a made-up number.  A measured step keeps "moved".
  function stepResultText(last) {
    const moved = num(last.measured);
    const tail = moved != null ? `moved ${(moved / 60).toFixed(1)}′` : (last.reason || "not measured");
    return `Commanded ${last.commanded}″ ${last.dir} · ${tail}`;
  }
  async function stepMount(dir, arcsec) {
    state.stepping = true;
    updateStatusStrip();
    try {
      const result = await api("/mount/step", { method: "POST", body: { dir, arcsec: Number(arcsec) } });
      const moved = num(result.measured_arcsec);
      state.lastStep = { dir, commanded: result.commanded_arcsec ?? arcsec, measured: moved,
                         reason: moved == null ? (result.measured_reason || "not measured") : null };
      toast(stepResultText(state.lastStep));
    } catch (error) {
      const code = error?.payload?.error?.code;
      if (code === "mount_stalled" || code === "mount_error") {
        state.reconnect = "needed";   // F7: a stalled/errored step offers Reconnect mount too
        render();
        showError(error);
      } else if (code !== "stopped") {
        throw error;                  // STOP aborted the step: stay quiet
      }
    } finally {
      state.stepping = false;
    }
    await refreshStatus();
  }
  function newPressId() {
    if (window.crypto?.randomUUID) return window.crypto.randomUUID();
    return `press-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
  }
  function clearHoldTimers() {
    clearInterval(state.holdTimer);
    clearTimeout(state.holdTimeout);
    state.holdTimer = null;
    state.holdTimeout = null;
  }
  // The press is over: clear the timers and forget the token first, then render (the guard in
  // render() otherwise keeps refusing to touch the screen) and fire the idempotent off.
  function releaseHold() {
    if (!state.hold) return null;
    const press = state.hold;
    clearHoldTimers();
    state.hold = null;
    render();
    return press;
  }
  // "press_ended" (the server already stopped it) and "stopped" (a STOP aborted the motion) are
  // outcomes of a release/stop, not failures: clear up quietly instead of raising an error box.
  function quietMotionError(error) {
    const code = error?.payload?.error?.code;
    return code === "press_ended" || code === "stopped";
  }
  function sendRelease(press, error = null) {
    api("/mount/hold", { method: "POST", body: { dir: press.dir, state: "off", press_id: press.id } })
      .catch(releaseError => { if (!quietMotionError(releaseError)) showError(releaseError); });
    if (error) showError(error);
  }
  async function startHold(dir, pointerId) {
    if (state.hold) return;
    const id = newPressId();
    state.hold = { id, dir, pointerId };
    updateStatusStrip();                      // STOP shows for the whole press
    const send = async () => {
      if (state.hold?.id !== id) return;      // a stale timer must never re-press after release
      try { await api("/mount/hold", { method: "POST", body: { dir, state: "on", press_id: id } }); }
      catch (error) {
        if (state.hold?.id !== id) return;    // released while this request was in flight
        const press = releaseHold();
        sendRelease(press, quietMotionError(error) ? null : error);
      }
    };
    state.holdTimer = setInterval(send, 1000);
    state.holdTimeout = setTimeout(() => { if (state.hold?.id === id) stopHold(); }, 9000);
    await send();
  }
  async function stopHold() {
    const press = releaseHold();
    if (press) sendRelease(press);
  }
  // Both STOP paths (the floating button and "Stop now" on the travel sheet). The answer is read:
  // a STOP the mount did not confirm (confirmed === false, or readback === false from a server
  // without "confirmed") or that never reached the Pi stays on screen until the next confirmed
  // STOP or a Dismiss. It is never a toast.
  async function stopMotion() {
    void stopHold();                        // clear the hold token/timers and send its off as well
    let result = null, failure = null;
    try {
      result = await api("/stop", { method: "POST", body: {} });
    } catch (error) {
      failure = { title: "STOP not confirmed: the Pi did not answer.", detail: apiErrorMessage(error) };
      setOffline(error instanceof TypeError || !navigator.onLine);
    }
    if (result) {
      state.mountArmedUntil = 0;            // STOP disarms server-side; stay disarmed until re-armed
      state.mount = state.mount ? { ...state.mount, nudge: { ...(state.mount?.nudge || {}), armed: false, left_s: 0 } } : state.mount;
      const unconfirmed = result.confirmed === false || (result.confirmed == null && result.readback === false);
      if (unconfirmed) failure = { title: "STOP not confirmed: the mount did not answer.", detail: result.detail ? String(result.detail) : "" };
    }
    state.stopFailure = failure;
    if (failure) { render(); screenNode.scrollTop = 0; }
    else toast("Motion stopped.");
    if (result) await refreshStatus();
  }
  function stopFramePoll() {
    clearTimeout(state.liveTimer);
    state.liveTimer = null;
    state.frameActive = false;
    if (state.frameAbort) state.frameAbort.abort();
    state.frameAbort = null;
  }
  function startFramePoll() {
    if (state.frameActive) return;
    if (!state.live || document.hidden || state.screen !== "focus" || state.focusPaused) return;
    state.frameActive = true;
    const poll = async () => {
      if (!state.frameActive || !state.live || document.hidden || state.screen !== "focus" || state.focusPaused) return;
      const controller = new AbortController();
      state.frameAbort = controller;
      try {
        const response = await fetch(`/api/liveview/frame?after=${encodeURIComponent(state.liveSeq)}`, { cache: "no-store", signal: controller.signal });
        if (state.frameAbort === controller) state.frameAbort = null;
        if (!state.frameActive) return;
        if (response.status === 204) {
          state.liveTimer = setTimeout(poll, 250);
          return;
        }
        if (!response.ok) throw new Error(`Live view ${response.status}`);
        const next = Number(response.headers.get("X-Seq") || state.liveSeq);
        const interval = Number(response.headers.get("X-Interval-Ms"));
        const colorHeader = response.headers.get("X-Color");
        if (colorHeader != null) { state.color = colorHeader === "1" ? "colour" : "night"; $("#frame-image")?.classList.toggle("colour", state.color === "colour"); }
        if (interval > 0) state.liveIntervalMs = interval;
        state.depthBits = Number(response.headers.get("X-Depth-Bits")) || null;
        const blob = await response.blob();
        if (!state.frameActive) return;
        state.liveSeq = next;
        if (state.viewSwitchSeq != null && next > state.viewSwitchSeq) { state.viewSwitchSeq = null; $("#view-switch")?.remove(); }
        if (blob.size > 4) {
          const previous = state.liveFrameUrl;
          state.liveFrameUrl = URL.createObjectURL(blob);
          if (previous) URL.revokeObjectURL(previous);
        }
        state.liveMetrics = {
          seq: next,
          hfr: response.headers.get("X-HFR-Px") || "—",
          fwhm: response.headers.get("X-FWHM-Arcsec") || "—",
          peak: response.headers.get("X-Peak-ADU") ? Number(response.headers.get("X-Peak-ADU")).toLocaleString("en-US") : "—",
          depth: state.depthBits,
          saturated: ["1", "true"].includes(String(response.headers.get("X-Saturated")).toLowerCase())
        };
        noteCapture(response.headers.get("X-Capture"));   // the current frame's own capture path
        updateFocusFrame();
      } catch (error) {
        if (state.frameAbort === controller) state.frameAbort = null;
        if (error.name === "AbortError" || !state.frameActive) return;
        toast(apiErrorMessage(error));
        state.liveTimer = setTimeout(poll, 1000);
        return;
      }
      if (state.frameActive) state.liveTimer = setTimeout(poll, 0);
    };
    poll();
  }
  async function startLive() {
    state.color = "night";   // grey is the default on every start (item 11)
    state.streamNote = null;
    state.capture = null;
    state.depthBits = null;
    state.fpsMax = liveFpsMax();
    const result = await api("/liveview/start", { method: "POST", body: { exposure_s: state.exposure, gain: state.gain, offset: state.offset, roi: state.focusView === "overview" ? null : state.roi, fps_max: state.fpsMax, stretch: state.stretch, color: false } });
    state.live = true;
    state.liveSeq = Number(result.seq || 0);
    state.liveIntervalMs = Number(result.interval_ms) > 0 ? Number(result.interval_ms) : null;
    noteStream(result.stream_note);
    noteCapture(result.capture);
    startFramePoll(); render();
  }
  async function stopLive() {
    stopFramePoll();
    await api("/liveview/stop", { method: "POST", body: {} });
    state.live = false; state.focusPaused = false; state.streamNote = null; state.capture = null; state.viewSwitchSeq = null; render();
  }
  async function liveSettings() {
    const result = await api("/liveview/settings", { method: "POST", body: { exposure_s: state.exposure, gain: state.gain, offset: state.offset, roi: state.focusView === "overview" ? null : state.roi, fps_max: state.fpsMax, stretch: state.stretch, color: state.color === "colour" } });
    noteStream(result.stream_note);
    noteCapture(result.capture);
    return result;
  }
  // One step of a live setting: exposure moves along the ladder (`dir`), gain/offset by `delta`.
  function stepLiveValue(element) {
    const key = element.dataset.key;
    if (key === "exposure") setLiveValue("exposure", ladderStep(state.exposure, Number(element.dataset.dir) || 1));
    else setLiveValue(key, Number(state[key]) + Number(element.dataset.delta));
  }
  // Show the new value at once (no full render, so a held button keeps its pointer) and send it once
  // after the last change.
  function setLiveValue(key, value) {
    const [min, max] = LIVE_LIMITS[key];
    const clamped = Math.min(max, Math.max(min, Number(value)));
    state[key] = key === "exposure" ? Math.round(clamped * 1000) / 1000 : Math.round(clamped);
    const shown = $(`#live-${key}`);
    if (shown) shown.textContent = key === "exposure" ? exposureText(state.exposure) : String(state[key]);
    if (key === "exposure") document.querySelectorAll('[data-action="live-exposure"]').forEach(node => {
      const on = Math.abs(Number(node.dataset.value) - state.exposure) < 1e-6;
      node.classList.toggle("on", on);
      node.setAttribute("aria-pressed", String(on));
    });
    const note = $("#camera-note");
    if (note) note.outerHTML = cameraNoteHtml();
    scheduleLiveApply();
  }
  function scheduleLiveApply() {
    clearTimeout(state.liveApplyTimer);
    if (!state.live) { state.liveApply = ""; return; }   // used by the next Start live view
    state.liveApply = "applying…";
    const label = $("#live-apply");
    if (label) label.textContent = state.liveApply;
    state.liveApplyTimer = setTimeout(async () => {
      try {
        await liveSettings();
        state.liveApply = "";
      } catch (error) {
        state.liveApply = "";
        showError(error, false);
      }
      const done = $("#live-apply");
      if (done) done.textContent = state.liveApply;
    }, LIVE_APPLY_DELAY_MS);
  }
  // Hold-to-repeat for the −/+ buttons: the press applies one step, then repeats while held.
  function stopSettingRepeat() {
    clearTimeout(state.settingRepeat);
    clearInterval(state.settingRepeat);
    state.settingRepeat = null;
  }
  async function setLiveView(view) {
    const changed = state.focusView !== view;
    state.focusView = view;
    if (view === "star" && !state.roi) state.roi = { cx: 1928, cy: 1090, size: 512 };
    state.fpsMax = liveFpsMax();
    state.streamNote = null;   // the new view's own plan arrives with the settings answer
    state.capture = null;
    // The old view's frame stays until the new view's first one: say so (bench 2026-11-19: the
    // first overview frame after a region view takes about 5 s, U16).
    if (state.live && changed) state.viewSwitchSeq = state.liveSeq;
    if (state.live) await liveSettings();
    render();
  }
  function setZoom(value) {
    state.zoom = Number(value) === 2 ? 2 : 1;
    render();
  }
  async function setStretchMode() {
    state.stretch.mode = state.stretch.mode === "auto" ? "manual" : "auto";
    if (state.live) await liveSettings();
    render();
  }
  async function setStretch(key, value) {
    const next = Number(value);
    if (key === "black") state.stretch.black = Math.min(next, state.stretch.white - 100);
    else state.stretch.white = Math.max(next, state.stretch.black + 100);
    if (state.live) await liveSettings();
  }
  async function startSequence() {
    if (!clockOk()) { toast("set the Pi clock first"); return; }
    const form = $("#quick-form");
    const quick = form ? Object.fromEntries(new FormData(form).entries()) : null;
    if (quick) {
      for (const key of ["exposure_s", "count", "gain", "offset"]) quick[key] = Number(quick[key]);
      state.quickSequence = quick;
    }
    const selected = savedSequences().find(seq => seq.path === state.selectedSequence?.path) || savedSequences()[0];
    if (!quick && !selected) { toast("No saved sequence to start."); return; }
    const cfg = quick ? { quick } : { file: selected.path };
    // Any Light job is checked for every precondition on the server (409 preconditions → sheet with
    // Start anyway / Cancel); a sequence whose every job is Dark/Flat/Bias skips them all.
    const totalMin = quick ? estimateMinutes(quick.exposure_s, quick.count) : isCalibration(selected) ? null : sequenceMinutes(selected);
    const question = `Start the ${quick?.target || selected?.name || "saved"} sequence?${totalMin != null ? ` ${fitLine(totalMin)}.` : ""}`;
    state.preconditions = null;
    state.sequenceNotes = [];
    await runPending("sequence-start", "Starting…", () => postSequence(cfg, false), () => confirmDialog(question, "Start sequence"));
  }
  async function postSequence(cfg, acceptWarnings) {
    let result;
    try {
      // F6 (review 2026-11-18): accept only the warnings the sheet showed; a newer condition makes
      // the server ask again instead of being overridden
      result = await api("/ekos/sequence", { method: "POST", body: acceptWarnings ? { ...cfg, accept_warnings: acceptWarnings } : cfg });
    } catch (error) {
      if (error?.payload?.error?.code !== "preconditions") throw error;
      state.preconditions = preconditionsRefusal(error, cfg);
      openSheet(preconditionsSheetHtml());    // Start anyway / Cancel; runPending re-renders underneath
      return;
    }
    state.preconditions = null;
    state.sequenceNotes = Array.isArray(result?.notes) ? result.notes : [];
    const estimate = num(result?.sequence?.estimate_min);
    navigate("image-running");
    toast(estimate != null ? `Sequence started: about ${wholeMinutes(estimate)} min.` : "Sequence started.");
  }
  async function whereUseHint() {
    if (!state.whereResult) return;
    state.alignHint = { ra_h: state.whereResult.ra_h, dec_deg: state.whereResult.dec_deg };
    state.alignHintSource = "whereami";
    state.alignHintAge = "just now";
    state.hintManuallyEdited = false;
    navigate("align-timelapse");
  }
  async function handleAction(action, element) {
    switch (action) {
      case "nav": navigate(element.dataset.screen); break;
      case "back": navigate(element.dataset.screen || (state.screen === "whereami" ? state.whereSource || "mount" : "monitor")); break;
      case "dismiss-error": state.lastError = null; render(); break;
      case "site-gps": await chooseSite("gps"); break;
      case "site-default": await chooseSite("default"); break;
      case "dismiss-alert": clearAlertBanner(); break;
      case "clock": await doClock(); break;
      case "preflight": await runPreflight(); break;
      case "ekos-start": await runPending("ekos-start", "Starting Ekos…", async () => { const hint = trackingAlert(); await api("/ekos/start", { method: "POST", body: {} }); state.reconnectResult = null; if (hint) state.trackingHintDone = hint.id ?? hint.at ?? hint.message; await refreshStatus(); }); break;
      case "ekos-stop": await runPending("ekos-stop", "Stopping Ekos…", async () => { await api("/ekos/stop", { method: "POST", body: {} }); await refreshStatus(); toast("Ekos stopped. Now tap Start Ekos."); }, () => confirmDialog("Stop Ekos? A running sequence ends. Then tap Start Ekos.", "Stop Ekos")); break;
      case "dismiss-stop-failure": state.stopFailure = null; render(); break;
      case "dismiss-reconnect-result": state.reconnectResult = null; render(); break;
      case "preconditions-anyway": { const refusal = state.preconditions; if (refusal) await runPending("preconditions-anyway", "Starting…", () => postSequence(refusal.cfg, refusal.items.filter(item => item.severity !== "info").map(item => String(item.code || "")))); break; }
      case "ekos-restart": await restartKstars(false); break;
      case "ekos-restart-anyway": await restartKstars(true); break;
      case "ekos-restart-cancel": state.restartRefusal = null; render(); break;
      case "preconditions-cancel": dropPreconditions(); render(); break;
      case "preconditions-tonight": {
        const codes = (state.preconditions?.items || []).filter(item => item.severity !== "info").map(item => item.code);
        const step = codes.map(code => PRECONDITION_INFO[code]?.[1]).find(Boolean);
        dropPreconditions();
        navigate("tonight");
        const row = step && document.getElementById(`night-row-${step}`);
        if (row) row.scrollIntoView({ block: "center" });
        break;
      }
      case "tracking-on": await runPending("tracking-on", "Turning tracking on…", async () => {
        const result = await api("/mount/tracking", { method: "POST", body: { on: true } });
        if (result?.tracking === false) toast(String(result.detail || result.error || "Tracking did not turn on"));
        await refreshStatus();
      }); break;
      case "tracking-off": await runPending("tracking-off", "Turning tracking off…", async () => {
        const result = await api("/mount/tracking", { method: "POST", body: { on: false } });
        toast(result?.tracking === false ? "Tracking off" : String(result?.detail || "Tracking is still on"));
        await refreshStatus();
      }, () => confirmDialog("Stop tracking? The mount stops following the sky, so stars will trail until you turn tracking on again.", "Tracking off")); break;
      case "reset-position": await runPending("reset-position", "Resetting position…", async () => {
        const result = await api("/mount/reset_position", { method: "POST", body: {} });
        toast(String(result?.detail || "position reset to the meridian; Where Am I → Sync Ekos to restore accurate pointing"));
        await refreshStatus();
      }, () => confirmDialog("Reset the mount position to the meridian? This clears the OnStepX position count (Under Pole Limit Exceeded, or after a long night of tracking) without power-cycling the E4; pointing is only approximate until you Sync Ekos from Where am I.", "Reset mount position")); break;
      case "phd2-recalibrate": await runPending("phd2-recalibrate", "Recalibrating…", async () => {
        await api("/phd2/guide", { method: "POST", body: { recalibrate: true } });
        toast("PHD2 recalibrating; wait for settled.");
        await refreshStatus();
      }, () => confirmDialog("Recalibrate PHD2 guiding? Do this after moving the Dob a lot or turning the guide camera.", "Recalibrate")); break;
      case "use-target": { const name = String(element.dataset.name || "").trim(); if (!name) break; await runPending("use-target", "Setting target…", async () => { await api("/whereami/target", { method: "POST", body: { name } }); await refreshStatus(); toast(`Framing target set to ${name}`); }); break; }
      case "phd2-start": await runPending("phd2-start", "Starting PHD2…", async () => { await api("/phd2/start", { method: "POST", body: {} }); await refreshStatus(); }); break;
      case "phd2-loop": await runPending("phd2-loop", "Looping…", async () => { await api("/phd2/loop", { method: "POST", body: {} }); await refreshStatus(); }); break;
      case "phd2-select": await runPending("phd2-select", "Selecting star…", async () => { await api("/phd2/find_star", { method: "POST", body: {} }); toast("Auto-select star requested."); await refreshStatus(); }); break;
      case "phd2-guide": await runPending("phd2-guide", "Guiding…", async () => { await api("/phd2/guide", { method: "POST", body: {} }); await refreshStatus(); }); break;
      case "phd2-stop": await api("/phd2/stop", { method: "POST", body: {} }); await refreshStatus(); break;
      case "travel-reset": await runPending("travel-reset", "Resetting…", async () => { await api("/travel/reset", { method: "POST", body: { confirm: true } }); state.autoStoppedDismissed = null; await refreshStatus(); }, () => confirmDialog("Confirm the platform is at the START/east end. Reset the 71-minute travel estimate?", "Platform at START")); break;
      case "travel-continue": await runPending("travel-continue", "Continuing…", async () => { await api("/travel/continue", { method: "POST", body: { confirm: true } }); await refreshStatus(); }); break;
      case "travel-stop-now": await stopMotion(); break;
      case "reconnect": await runPending("reconnect", "Reconnecting…", async () => {
        const result = await api("/mount/reconnect", { method: "POST", body: {} });
        state.reconnect = "connected";
        state.reconnectResult = { detail: String(result.detail || "mount reconnected"), tracking: result.tracking ?? null, pulse_ready: result.pulse_ready ?? null };
        await refreshStatus();
      }); break;
      case "dismiss-auto-stop": state.autoStoppedDismissed = state.status?.travel?.auto_stopped_at || true; render(); break;
      case "load-previews": await loadPreviews(); break;
      case "preview-frame": state.selectedPreview = state.previews.find(f => f.path === element.dataset.path); render(); break;
      case "toggle-preview-color": state.color = state.color === "colour" ? "night" : "colour"; render(); break;
      case "toggle-live-color": state.color = state.color === "colour" ? "night" : "colour"; if (state.live) await liveSettings(); render(); break;
      case "slew-start": await startSlew(); break;
      case "slew-cycle": await slewCycle(); break;
      case "align-again": await runPending("align-again", "Loading…", async () => { navigate("align-slew"); }); break;
      case "watch-start": await startWatch(); break;
      case "watch-mark": { const mark = element.dataset.mark; const key = `watch-mark:${mark}`; if (Date.now() < (state.markCooldown[key] || 0)) break; const markId = randomMarkId(); if (await runPending(key, "Marking…", () => watchInput(mark, markId))) state.markCooldown[key] = Date.now() + 2000; break; }
      case "watch-stop": { const w = state.jobs.find(j => j.kind === "watch" && ["running", "waiting_input"].includes(j.state)); if (w) await api(`/jobs/${encodeURIComponent(w.id)}/cancel`, { method: "POST", body: {} }); toast("Watch stopped."); await loadJobs(); break; }
      case "folder": state.selectedFolder = element.dataset.folder; render(); loadAlignData(); break;
      case "start-capture": await startCapture(element.dataset.preset); break;
      case "save-capture": await saveCaptureSettings(); break;
      case "timelapse-solve": await startTimelapse(); break;
      case "whereami": await startWhereAmI("auto"); break;
      case "night-next": {
        const row = document.getElementById(`night-row-${element.dataset.step}`);
        if (row) {
          row.scrollIntoView({ block: "center", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
          row.classList.add("flash");
          setTimeout(() => document.getElementById(row.id)?.classList.remove("flash"), 1400);
        }
        break;
      }
      case "focus-live":
        navigate("focus");
        if (!state.live) await runPending("live-stop", "Starting live view…", () => startLive());
        break;
      case "blind-ask": await askBlind(); break;
      case "blind-confirm": await startWhereAmI("blind"); break;
      case "rough-hint": { const choice = state.roughChoices?.[Number(element.dataset.index)]; if (choice) await startWhereAmI({ ra_h: choice.ra_h, dec_deg: choice.dec_deg }); break; }
      case "use-align-hint": await whereUseHint(); break;
      case "sync-ekos": await syncEkos(); break;
      case "nudge-arm": await armNudge(true); break;
      case "nudge-disarm": await armNudge(false); break;
      case "mount-step": await stepMount(element.dataset.dir, element.dataset.arcsec); break;
      case "live-stop": { const wasLive = state.live; await runPending("live-stop", wasLive ? "Stopping live view…" : "Starting live view…", async () => { if (wasLive) await stopLive(); else await startLive(); }); break; }
      case "live-setting":
        // A pointer press already stepped it (pointerdown); a click from the keyboard steps here.
        if (Date.now() - (state.settingPointerAt || 0) > 1000) stepLiveValue(element);
        break;
      case "live-exposure": setLiveValue("exposure", Number(element.dataset.value)); break;
      case "live-defaults": setLiveValue("gain", 260); setLiveValue("offset", 10); render(); break;
      case "focus-view": await setLiveView(element.dataset.view); break;
      case "focus-zoom": setZoom(element.dataset.zoom); break;
      case "focus-stretch": await setStretchMode(); break;
      case "sequence-start": await startSequence(); break;
      case "sequence-stop": await api("/ekos/sequence/stop", { method: "POST", body: {} }); await refreshStatus(); break;
      case "copy-quick": { const seq = savedSequences().find(s => s.path === state.selectedSequence?.path) || savedSequences()[0]; const job = seq ? (sequenceJobs(seq)[0] || {}) : null; if (seq) state.quickSequence = { target: job.target || "", exposure_s: job.exposure_s ?? 60, count: job.count ?? 50, gain: 260, offset: 10 }; navigate("image-setup"); break; }
      case "select-sequence": state.selectedSequence = savedSequences()[Number(element.dataset.index)]; state.preconditions = null; render(); break;
      case "shorten-sequence": { const form = $("#quick-form"); const frames = form ? framesThatFit(form.elements.exposure_s.value) : null; if (frames != null) { form.elements.count.value = frames; form.dispatchEvent(new Event("input", { bubbles: true })); } break; }
      case "select-job": state.selectedJob = element.dataset.id; render(); break;
      case "job-cancel": await api(`/jobs/${encodeURIComponent(element.dataset.id)}/cancel`, { method: "POST", body: {} }); await loadJobs(); break;
      case "shutdown-check": await checkShutdown(); break;
      case "shutdown": if (await confirmDialog("Shut down the Pi after the SSD is cleanly unmounted? Wait for the green ACT LED to stop, then remove power: Pi → hub → E4.", "Shut down Pi")) { await api("/shutdown", { method: "POST", body: { confirm: true } }); toast("Shutdown started. Wait for the ACT LED to stop."); } break;
      case "edit-capture": state.captureEdit = true; state.capturePreset = element.dataset.preset; render(); break;
      case "target-sheet": openSheet(targetSheetHtml()); $("#target-name")?.focus(); break;
      case "target-set-name": { const name = $("#target-name")?.value.trim(); if (!name) { toast("Type a target name."); break; } await api("/whereami/target", { method: "POST", body: { name } }); closeOverlays(); await refreshStatus(); render(); toast(`Target set: ${name}`); break; }
      case "target-set-coords": { const ra = num($("#target-ra")?.value), dec = num($("#target-dec")?.value); if (ra == null || dec == null) { toast("Enter RA (h) and Dec (°)."); break; } await api("/whereami/target", { method: "POST", body: { ra_h: ra, dec_deg: dec } }); closeOverlays(); await refreshStatus(); render(); toast("Target set."); break; }
      case "target-clear": await api("/whereami/target", { method: "POST", body: { clear: true } }); closeOverlays(); await refreshStatus(); render(); toast("Target cleared."); break;
      case "sheet-cancel": closeOverlays(); break;
    }
  }
  screenNode.addEventListener("click", async event => {
    unlockAudio();
    const target = event.target.closest("[data-action]");
    if (!target) {
      if (event.target.closest(".stretch-control")) return;
      if (event.target.closest(".live-view") && state.screen === "focus" && state.live && !state.focusPaused && state.focusView === "overview") {
        const box = event.target.closest(".live-view").getBoundingClientRect();
        state.roi = { cx: Math.round((event.clientX-box.left)/box.width*3856), cy: Math.round((event.clientY-box.top)/box.height*2176), size: 512 };
        state.focusView = "star";
        liveSettings().then(render).catch(showError);
      }
      return;
    }
    if (target.disabled) return;
    try { await handleAction(target.dataset.action, target); }
    catch (error) { showError(error); }
  });
  stopButton.addEventListener("click", async () => {
    unlockAudio();
    closeOverlays();                         // STOP closes any open confirm/sheet as cancelled
    await stopMotion();
  });
  $("#alert-banner").addEventListener("click", event => { if (event.target.closest("[data-action=dismiss-alert]")) clearAlertBanner(); });
  document.querySelectorAll(".tab").forEach(tab => tab.addEventListener("click", () => navigate(tab.dataset.tab)));
  screenNode.addEventListener("input", event => {
    if (event.target.matches("[data-hint-field]")) {
      state.hintManuallyEdited = true;
      $("#hint-caption")?.remove();
      state.alignHint = { ra_h: num($("#hint-ra")?.value), dec_deg: num($("#hint-dec")?.value) };
    }
    if (event.target.matches("[data-stretch]")) state.stretch[event.target.dataset.stretch] = Number(event.target.value);
    if (event.target.closest("#quick-form")) {
      state.quickSequence = Object.fromEntries(new FormData($("#quick-form")).entries());
      state.quickSequence.exposure_s = Number(state.quickSequence.exposure_s);
      state.quickSequence.count = Number(state.quickSequence.count);
      state.quickSequence.gain = Number(state.quickSequence.gain);
      state.quickSequence.offset = Number(state.quickSequence.offset);
      const fit = quickFit(state.quickSequence);
      $("#quick-total").textContent = fit.totalText;
      $("#quick-travel-state").textContent = fit.line;
      const shorten = $("#quick-shorten");
      shorten.hidden = fit.frames == null;
      shorten.textContent = fit.shortenText;
      state.preconditions = null;             // the refused values changed: ask the server again
      updateQuickFraming();
    }
  });
  screenNode.addEventListener("change", event => {
    if (event.target.matches("[data-stretch]")) setStretch(event.target.dataset.stretch, event.target.value).catch(showError);
  });
  screenNode.addEventListener("pointerdown", event => {
    const setting = event.target.closest('[data-action="live-setting"]');
    if (setting && !setting.disabled) {
      stopSettingRepeat();
      state.settingPointerAt = Date.now();
      stepLiveValue(setting);
      const key = setting.dataset.key, dir = setting.dataset.dir, delta = setting.dataset.delta;
      const again = () => { state.settingPointerAt = Date.now(); stepLiveValue({ dataset: { key, dir, delta } }); };
      state.settingRepeat = setTimeout(() => { state.settingRepeat = setInterval(again, key === "exposure" ? 350 : 120); }, 450);
      return;
    }
    const hold = event.target.closest('[data-action="hold"]');
    if (hold && !hold.disabled) { event.preventDefault(); hold.setPointerCapture?.(event.pointerId); startHold(hold.dataset.dir, event.pointerId).catch(showError); }
  });
  // Window-level release: the press must end even when its button node is gone or the pointer
  // capture was lost (WebKit dispatches lostpointercapture at the document in that case).
  ["pointerup", "pointercancel", "lostpointercapture", "pointerleave"].forEach(name => window.addEventListener(name, event => {
    if (!state.hold) return;
    if (Number.isFinite(event.pointerId) && event.pointerId !== state.hold.pointerId) return;
    stopHold();
  }));
  // Finger sliding off the hold button ends the press (pointer capture keeps the moves coming here).
  window.addEventListener("pointermove", event => {
    if (!state.hold || event.pointerId !== state.hold.pointerId) return;
    const button = document.querySelector(`[data-action="hold"][data-dir="${state.hold.dir}"]`);
    const box = button?.getBoundingClientRect();
    if (!box || event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) stopHold();
  });
  window.addEventListener("blur", () => { if (state.hold) stopHold(); });
  // iOS Safari does not flash a native :active state on tap, so flash a short-lived class on the
  // pressed control (pointerdown plus a click fallback for keyboard/assistive taps). The class only
  // darkens the night-red theme (see .pressed in app.css) — never a white highlight.
  let pressedNode = null;
  function flashPressed(node) {
    if (!node || node.disabled) return;
    if (pressedNode && pressedNode !== node) pressedNode.classList.remove("pressed");
    pressedNode = node;
    node.classList.add("pressed");
    clearTimeout(flashPressed.timer);
    flashPressed.timer = setTimeout(() => { node.classList.remove("pressed"); if (pressedNode === node) pressedNode = null; }, 180);
  }
  const pressTarget = event => event.target.closest("button, a, [role=radio], summary");
  ["pointerup", "pointercancel"].forEach(type => document.addEventListener(type, stopSettingRepeat));
  document.addEventListener("pointerdown", event => flashPressed(pressTarget(event)), true);
  document.addEventListener("click", event => flashPressed(pressTarget(event)), true);
  document.addEventListener("keydown", event => { if (event.key === "Escape" && (dialog.open || sheet.open)) closeOverlays(); });
  sheet.addEventListener("click", async event => {
    const target = event.target.closest("[data-action]");
    if (!target || target.disabled) return;
    try { await handleAction(target.dataset.action, target); }
    catch (error) { toast(apiErrorMessage(error)); }
  });
  window.addEventListener("hashchange", () => { const key=location.hash.slice(1); if (routeAliases[key.toLowerCase()]) navigate(key, false); });
  window.addEventListener("online", () => { setOffline(false); refreshStatus(); });
  window.addEventListener("offline", () => setOffline(true));
  // A glance at another app or a short screen lock keeps the live view: the worker stops only when
  // the page is still hidden after this long. A locked iPhone suspends the timer; then the server's
  // own "no client" stop (adp_liveview_api.AUTO_STOP_S, 3 min without a frame poll) frees the camera.
  const HIDE_GRACE_MS = 25000;
  function stopLiveIfStillHidden() {
    const grace = Number(window.adpHideGraceMs) || HIDE_GRACE_MS;   // the override is for the UI tests
    const hiddenAt = Date.now();
    clearTimeout(state.hideTimer);
    state.hideTimer = setTimeout(() => {
      // Much later than asked: the phone slept and is waking now, so this is a return, not a hide.
      if (!document.hidden || !state.live || Date.now() - hiddenAt > grace + 5000) return;
      state.live = false;
      api("/liveview/stop", { method: "POST", body: {} }).catch(() => {});
    }, grace);
  }
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      stopSettingRepeat();
      if (state.hold) stopHold();
      stopFramePoll();
      if (state.live) stopLiveIfStillHidden();
      stopSse();
    } else {
      clearTimeout(state.hideTimer);
      refreshStatus();              // says whether live view still runs, and resumes its frames
      sseLoop();
      updateWakeLock();
      if (state.screen === "monitor") loadAlerts();   // F19: refresh the list on return to the Monitor
    }
  });
  window.addEventListener("pagehide", () => { if (state.hold) stopHold(); stopFramePoll(); stopSse(); });

  function boot() {
    const query = new URLSearchParams(location.search);
    const requested = query.get("screen") || location.hash.slice(1) || "tonight";
    state.screen = routeAliases[requested.toLowerCase()] || "tonight";
    if (!location.hash) history.replaceState(null, "", `${location.pathname}${location.search}#${state.screen}`);
    navigate(state.screen, false);
    refreshStatus();
    sseLoop();
    loadPreflight();
    const activePoll = setInterval(() => {
      if (!document.hidden) refreshStatus();
      if (state.screen === "jobs" && !document.hidden) loadJobs();
      // F12: re-list the preview frames while a sequence runs, at most every 10 s.
      if (state.screen === "image-running" && !document.hidden && imagingState() === "running") {
        const now = Date.now();
        if (now - (state.lastPreviewAt || 0) >= 10000) {
          state.lastPreviewAt = now;
          loadPreviews();
        }
      }
    }, 5000);
    window.addEventListener("pagehide", () => clearInterval(activePoll), { once: true });
    // The strip clock ticks locally between the 5 s status updates (the strip must never look
    // frozen); only its two text nodes change, so this is cheap enough for every second.
    const clockTick = setInterval(() => { if (!document.hidden) updateClockChip(); }, 1000);
    window.addEventListener("pagehide", () => clearInterval(clockTick), { once: true });
  }
  boot();
})();
