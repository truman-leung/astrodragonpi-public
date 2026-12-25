# ADP web app — usage guide

The ADP web app runs the night from your iPhone. It is served by the Pi itself over the Pi's own
Wi-Fi hotspot. There is no internet, no account and no login: the hotspot password is the only lock,
so **change it from the default `<AstroArch default>`** (a bench step, not a button in the app: re-run
`provision.sh` at home and type a new one at the hotspot prompt; until you do, Tonight's preflight
keeps WARNing about the default). A copy of this guide is in the app under **More → Help**.

## 1. First time: install on the iPhone

1. Join the Wi-Fi network **AstroDragonPi**.
2. In Safari open **http://10.42.0.1**.
3. Share → **Add to Home Screen**. Open ADP from the home-screen icon from now on: it runs
   full-screen in the red night theme.

If the app says it cannot reach the Pi, check the phone is still on AstroDragonPi (iOS sometimes
switches back to a network with internet).

## 2. The screen

- **Status strip** (top of every screen): the Pi's own date and time (from the server, in the
  Pi's time zone — red, dashed and marked with a warning icon while the clock is not set), then its
  temperature and throttle flags, SSD free space (or SD-buffer hours) and travel time left (an
  estimate from the mount's hour angle while the mount answers, from the clock otherwise). The
  storage chip reads **disk?** (dashed) while the disk does not answer the free-space check (a hung
  SSD); the app itself keeps answering.
- **Tabs**: Tonight · Align · Focus · Image · More. **More** holds Mount, Guide, Jobs, Monitor, End
  of night and Help.
- **STOP** (red floating button): shown whenever something can move. It stops the platform motor
  at once, never asks, and works even when Ekos is closed. It does not stop tracking, guiding or
  imaging. If the mount does not confirm the stop, a filled red box stays at the top of every screen:
  "STOP not confirmed: the mount did not answer. If the platform is still moving, switch off the E4
  power." It stays until a later STOP is confirmed or you tap **Dismiss** (see section 12).
- **Alerts** appear as a banner with a short tone while the app is open (travel nearly used, Pi hot,
  guiding lost, a job failed, a sequence started but wrote no frame, storage low, sequence finished).
  Nothing reaches the lock screen. Past alerts are loaded from the Pi when the app opens or comes
  back to the foreground, so one that fired while the phone was locked is still there: an unread dot
  on **More** means new ones, and **Monitor** lists them ("No alerts tonight" when there are none),
  each row with the local date and time (`Nov 12 22:14:05`). Newest first — but the Pi sets its
  clock from the phone *after* boot, so an alert raised before that sync carries a wrong date
  (September, or the stale power-on date) and is marked **earlier**: that date is not tonight's. The
  order is therefore by boot and by the Pi's own uptime — this boot's alerts first, newest first
  within it, and an earlier boot's below them, by their dates.
- **The screen stays awake** while a job, a sequence, live view or the travel prompt is active
  (`navigator.wakeLock`); it is re-taken when you come back to the app.

## 3. Start of night, step by step

Tonight **is** the checklist: one row per step, in the order the steps have to happen (the order
is about what each step needs, not about habit). The badge on each row says **Done**, **Next** (only
the one step to do now), **To do** (a later step), **Attention** or **Optional**. The next step's row
has a bright border and the only filled button; every other button is outlined. The line at the top
says **Ready to image** or **Next: <step>** with that step's sentence — tap it to jump to the row.
A clean preflight folds its WARN list ("2 WARN to read · show"); a FAIL keeps it open.

Before the app: platform level and on its north marks, Dob on it, caps off; **rewind the platform
to the east end (START)**. Power on **Pi → hub → E4** (a fresh E4 power-on also restarts its
24-hour tracking count; if tracking later stops with "Under Pole Limit Exceeded", see section 12 —
**Reset mount position** first, no power cycle needed).

1. **Pi clock** — automatic: the DS3231 sets it at boot, GPS/NTP keeps it right. The row goes green
   by itself; **Set from this phone** is only the fallback when the clock is not set. The one-line
   **GPS** status above it shows the dongle: "GPS 3D fix (7 satellites used)", or why not — e.g.
   "No GPS fix yet (3 satellites seen): needs open sky".
2. **Preflight** — tap **Run preflight**. FAIL needs fixing, WARN is information. A stored result
   from before this boot does not count (the row says "Not run yet tonight · last run <date>");
   run it again. It shows "all clear" only when there is no WARN or FAIL.
3. **Start Ekos** (KStars with the `ADP Platform` profile; connects mount and camera and pushes
   time and site, and OnStepX starts tracking on connect) and, if you guide, **Start PHD2** on the
   Guide screen. One tap is enough: while KStars is still loading its profiles the app keeps
   trying, and only if it is still loading at the end of the launch budget does it say "KStars is
   still loading its profiles: tap Start Ekos again". **Restart KStars** (behind a confirm) closes
   KStars, the INDI server and the camera/mount drivers and starts them fresh, then does what Start
   Ekos does. Use it after the mount or camera lost power or USB, when a sequence starts but no
   frame arrives, or when Start Ekos fails; the app offers the button next to the message when an
   error ends with "tap Restart KStars" or the alert says INDI hung. It takes **about a minute**:
   the button says "Restarting KStars…" and Start/Stop are locked meanwhile. If a sequence is
   running or PHD2 is guiding, it says so and offers **Restart anyway** or **Cancel**. **Field
   rule: after any mount or camera unplug or power blip, tap Restart KStars before the next
   sequence** — a damaged KStars session can look connected while exposures hang. (Verified on the
   Pi 2026-11-14: the restart took about 17 s and the mount came back tracking with no error.)
4. **Site** — the GPS fix is adopted by itself on the first good fix of the night ("site follows
   GPS automatically"); otherwise the balcony default applies. The row says which; **Use current
   location** adopts a fresh 3D fix (see section 6).
5. **Rough focus** on a bright star (Focus, Star 1:1) — plate solving needs round stars. The row's
   **Start live view** opens Focus and starts the stream in one tap. The row goes green with
   tonight's best HFR ("best 2.40 px at 21:41").
6. **Polar alignment** (Align): slew / watch / timelapse until the advice says aligned or the error
   is small (section 6). The base moves, so anything synced before this is stale.
7. **Platform at START** (the **Travel** row) — rewind to the east end of the marks and tap
   **Platform is at START**.
   From here the ~71-minute travel countdown is your imaging window; the row shows the minutes
   left and whether the estimate comes from the mount (tracking off uses no travel) or from the
   clock (mount unreachable).
   - At **5 minutes left**, if a sequence or guiding is running, a sheet appears on every screen:
     **"Travel ends in m:ss. Keep imaging past the end?"** with **Keep going** and **Stop now**.
     One answer covers this run.
   - If nobody answers, the Pi stops the Ekos sequence and guiding at zero and shows the card
     **"Stopped at end of travel"**. Tracking and the motor were left alone; rewind the platform,
     then tap **Platform is at START** again and dismiss the card with **OK**.
8. **Frame the target** — set the target by name (Where am I → Target), then **Where am I** and
   move the Dob until "x deg away" is small, then **Sync Ekos** so KStars and the mount know where
   the scope points (section 5). A sync started from this row brings you back to Tonight. The row
   goes green for a sync since the mount connected; rewinding the platform afterwards makes it stale
   again, so sync again.
9. **Final focus** on a star near the target (the alignment moves and falling temperature shift
   focus; the same best-HFR row covers it).
10. **Guiding** — Start PHD2 → Loop → Find star → Guide (calibrates the first time). Wait for
    **settled**; **Recalibrate** after moving the Dob a lot or turning the guide camera (section 8).
11. **Image** — pick a sequence or Quick (section 9). The New sequence screen already lists the
    Tonight steps not done ("Not done tonight: …" with **Open Tonight**). Before a Light sequence
    starts, the app lists anything missing (tracking, position, travel — and guiding/alignment as
    notes) with **Fix on Tonight**, **Cancel** and **Start anyway**. Nothing is blocked: Start
    anyway runs the sequence past its warnings.

During the night: the travel prompt at 5 min left; at the end, rewind and repeat from step 7 (the
sync and guiding are redone after a rewind: the Dob moved). After any mount/camera power or USB
blip: **Restart KStars**, then steps 3, 8 and 10. End of night: More → End.

## 4. Focus (live view)

- **Start live view**: a small box (512 px) around a star. The app uses the camera's own video
  stream when the driver offers one: about **4 frames a second** in the box (at a 0.1 s exposure)
  and about **3 frames a second** for the full-frame overview (binned 2×2 at the camera). The rate
  on screen ("5 fps · one frame every 0.2 s") is the achieved one, measured per frame. When the
  stream is not available — an exposure above 2 s, a driver without stream support,
  `ADP_LIVEVIEW_STREAM=0`, or a stream that failed — the app falls back to single exposures
  (typically **about one frame every 2–3 s** with 0.5 s exposures, the driver adds about a second
  per frame) and says why in one small line.
- A small **8-bit** tag appears when the stream runs at 8 bits per pixel. The stream asks for
  8 bits by default (since 2026-11-15 the driver wedged during focusing at 16 bits; 16-bit must
  pass bench B26 step 5 before it can become the default, and `ADP_LIVEVIEW_STREAM_16BIT=1` asks
  for it by hand — the bench route sets it for the app service, see README §11). HFR and focus are
  unaffected. An 8-bit value is shown in 16-bit-equivalent units (×64), so **Peak** reads on the
  same scale as a normal frame, in steps of 64 ADU, and clips at 16 320 ADU — the app says **8-bit
  clip** there, not a saturation warning.
- **Show colour / Show night red** (the button names what a tap does): the live view is red by
  default (keeps your dark adaptation). Tap **Show colour** for a white-balanced RGB view of the same frames — useful to see a star field or a
  planet as it really is. It is live view only (HFR and star finding still use the grey image, and
  captures stay raw FITS), and it resets to **Night red** every time you start the stream. Colour
  uses the stream in the box view; the colour overview keeps single exposures.
- Tap the overview to move the box. Adjust exposure, gain, offset, stretch and zoom.
  - **Exposure**: tap a preset (.1 · .2 · .5 · 1 s · 2 s · 5 s), or **−/+** to step to the next
    useful value (… 0.3 → 0.5 → 0.7 → 1 → 1.5 → 2 s …). Over 2 s the live view uses single
    exposures (slower), and the screen says so.
  - **Gain / Offset**: **−/+** step by 10 / 1; **hold** to repeat. Below 255 the screen reminds you
    to keep gain 260 (the camera's high-conversion gain), with a one-tap **Gain 260 · offset 10**.
  - The new value shows at once ("applying…") and goes to the camera once, 0.7 s after your last
    tap, so a run of taps costs one stream restart. **Exposure, gain, offset and the view/box change
    the camera**: the stream stops, the change is applied and the stream starts again (about a
    second). **Stretch, zoom and Colour in the box view** change only
  the picture on the phone — focusing does not cost a stream cycle.
- Watch **HFR** (smaller is sharper) and its trend; "best so far" marks your best focus. A Bahtinov
  mask works too: just use the stretched view. HFR and FWHM show **—** when the frame holds no star
  clearly above the noise (a capped lens, a cloud, an empty field) or when everything is saturated:
  the app says nothing rather than a made-up number.
- Live view takes the main camera. Stop it before imaging (the app refuses otherwise:
  "camera busy"). Stop also puts the camera back: the stream off, binning 1×1 and the full frame.
  **Stop Ekos** ends a running live view the same way first, so a normal end of night never shows
  the "tap Restart KStars" alert. If the stop cannot put the camera back (a wedged driver killed
  mid-restore), the app raises the alert "the camera may be left streaming or binned; tap Restart
  KStars" — the next Start forces binning 1×1, so a binned camera does not persist.
- A short look at another app keeps the live view running; it stops when the app has been in the
  background for 25 seconds (or after 3 minutes when the phone is locked).
- If the INDI server dies while the stream runs (the known 2026-11-15 camera wedge ends with
  `indiserver` exiting), the live view stops and the app raises the **INDI is not answering: tap
  Restart KStars** alert — KStars is still running, so Restart KStars is the cure.

## 5. Where am I?

On Align, Focus and Mount. One tap: the Pi takes one frame (or reuses a fresh one), plate-solves it
and shows RA/Dec, field rotation, the nearest named objects and how far you are from your target.

- It is fast (a few seconds) when it has a good guess: your **target**, or the last solve. With no
  guess it asks you to pick a rough area: your target, Polaris, straight up, or a bright star that is
  up right now. A blind solve takes about 3 minutes and needs a confirm.
- During a slew it is disabled ("Available after the slew: the field is moving").
- While watching it reuses the newest burst ("uses burst N") and never takes its own exposure.
- During live view it pauses the stream for about 5 seconds, then resumes it.
- **Use as alignment hint** fills the RA/Dec hint fields on Align.
- **Sync Ekos** (confirm; right under the target distance) tells KStars where the scope really
  points, so its sky map is right until you move the Dob by hand. It only counts if the mount's
  coordinates actually change; "Ekos synced" means the mount read the position back.

## 6. Polar alignment (Align tab)

Pick a method:

- **Slew (fast)**: the app starts the capture and the slew loop. Tap **Run cycle**; the platform
  slews, frames are solved and a result card shows the move in **mm** (degrees for reference) and the
  toolkit's advice. Move the base, tap **I moved the base, measure again**, repeat; **Done** ends it.
- **Watch**: no motor moves. Tap **I slewed** / **I moved the base** when you do so.
- **Timelapse**: solve a finished capture folder with RA/Dec hints (Where am I can fill them).

**Site** (the row on the Align screens): the alignment jobs solve for this location. It reads
**Balcony (default)** — the toolkit's home coordinates — or a GPS fix. On the first good fix of the
night (4 or more satellites) the app **adopts it by itself**: the row reads "GPS (auto) 46.12° N,
74.90° W, 250 m", an info alert confirms it, and the site then stays put for the night. **Use
current location** (only enabled with a 3D fix; otherwise the row says why, e.g. "No GPS fix yet
(3 satellites seen): needs open sky") takes a fresh fix and replaces the automatic one; **Use
default** goes back to the balcony for the rest of the night and stops the automatic choice. The
site lasts until the Pi reboots; after a reboot the balcony default applies again until a new fix
is adopted.

Indoors nothing solves (no stars), so a cycle stalls at "solving": test alignment under the sky.

## 7. Mount (More → Mount)

RA/Dec and tracking. **Tracking** row: the state plus **On** / **Off**. Off asks first (the mount
stops following the sky; stars will trail) and is refused with the reason while PHD2 guides or a
sequence runs — stop those first. PHD2 also counts as guiding while it calibrates or has lost its star
("LostLock"): it moves the mount again by itself. Turning tracking off yourself does not raise the
stopped-tracking alert; an unexpected stop still does.

**Reset mount position** (with the tracking row, and prominent under the "Under Pole Limit
Exceeded" fault): the one-tap fix for OnStepX's position count (the limit error after power-on, or
after ~24 h of tracking). It syncs the mount to the meridian (RA = LST, HA 0) — a **position
reset, not a position sync**: pointing is approximate until you Sync Ekos from Where am I (the
Mount screen says "Not synced" under RA/Dec meanwhile; near the pole the E4 can read the RA 12 h
off after a reset — at Dec +90 that is the same point, not a fault). Prefer
it; power-cycling the E4 stays the fallback if the error does not clear. It is refused while PHD2
guides or a sequence runs, and it takes a few seconds. When the Pi cannot reach the mount, the screen
says **Mount not connected**
with the reason and the buttons to tap next, instead of coordinates (see section 12); Tonight and the
Align screens say the same. **Arm nudge** (valid 2 minutes), then:

- **hold** West / East: moves while your finger is down (max 9 s; stops within 2 s if the phone
  loses the connection);
- **steps** 15″ · 1′ · **≈5′**. The 15″ and 1′ steps are too small to measure (the mount's readback is
  quantized to 15″ and lags up to ~1 s), so they report the amount commanded, not the actual move.
  The ≈5′ press stops itself closed-loop and shows the measured move ("moved 3.5′") — about 5
  arcminutes commanded, and on this rig a 300″ command lands within about ±210″ (±3.5′), so read
  the measured figure rather than assuming 5′. Each step sends both directions explicitly, so a
  second step cannot be mistaken for the first one.

Nudges are refused while PHD2 guides ("stop guiding first") or a slew runs. 15″/1′ steps need Ekos
started (it pushes time and site to the mount) and the mount tracking. Near the west end of travel
a west step is refused with "the mount stopped tracking mid-move: Under Pole Limit Exceeded": nudge
**east**, then tap **Reset mount position** (it clears the position count and turns tracking on) or
**Start Ekos** (it connects the mount and turns tracking on; the INDI panel does the same), and
re-arm.

**Reconnect mount** (on this screen): drops and re-opens the mount's INDI connection — the fix when
the E4 lost its 12 V or its USB cable and came back as a different `ttyUSB`. The app then stops any
leftover motor press, checks that the mount answers and reports what it found:

- "mount reconnected" — the mount answers, motor presses are Off, and Ekos's time and site are still
  there (the 15″/1′ steps and pulse guides work again);
- "mount reconnected, but Ekos has not pushed time and site: tap Start Ekos again" — the mount is
  back but has no date/time/site yet;
- "mount reconnected; PHD2 was not reconnected (<reason>)" — reconnect PHD2 from the Guide screen.

The report stays on the Mount screen until you tap **OK**. When the mount came back without tracking
or without time and site, **Start Ekos** is the first button under it.

It takes a couple of seconds (up to about 20 s if the driver is slow) and the button says
"Reconnecting…" meanwhile. It refuses while the platform is moving ("platform moving"), while a slew
cycle runs, or while PHD2 guides ("stop guiding first").

## 8. Guide (More → Guide)

Start PHD2, **Loop**, **Find star**, **Guide**, **Stop**. RMS and star SNR are on the Guide screen;
a lost star raises an alert. Tap **Start Ekos** before **Start PHD2**: PHD2 reaches the mount
through the INDI server that Ekos runs, so without Ekos it answers "equipment failed to connect:
mount".

The **Settle** line shows the last settle: "settling…" while PHD2 settles, "settled (0.6 px)" when
it finished (the checklist's Guiding row shows the same), and "settle failed: <PHD2 reason>" when
it gave up. **Recalibrate** (behind a confirm) makes PHD2 re-run its calibration — do it after
moving the Dob a lot or turning the guide camera — and the line stays "settling…" until PHD2
reports SettleDone.

## 9. Image (Image tab)

- Pick a saved Ekos sequence, or **Quick sequence** (target, exposure, count, gain, offset; the app
  writes a new sequence file and never overwrites one). The saved list is the `.esq` files in
  `~/adp-sequences/` — the 12 files provision installs from the repo (dark, flat, `test-5s`, the two
  nebula/broadband 30 s files, the 60 s file and the two `bright-hdr` files). If you edit one in Ekos,
  provisioning will not overwrite it; the app's quick sequences are written to `~/adp-sequences/quick/`
  (only the newest 10 are kept) and never appear in the list. The first quick sequence needs a
  template: save any sequence once in Ekos as `~/adp-sequences/template.esq`. A saved file may hold
  several jobs (Ekos appends them): the row lists them all — `2 jobs · 150 × 10 s + 20 × 60 s` — and
  the length estimate counts them all.
- A frame is named for what it is — `<target>_<Type>_<exposure>_<date and time>_<n>.fits` under
  `ekos/<target>/<Type>/`, for example `nebula_Light_30_secs_2026-11-14T05-18-46_001.fits` — so two
  nights of darks, or two exposures, never mix in one numbered series.
- The length is estimated as count × (exposure + 3.2 s) over **every job** in the file and shown
  beside the travel left: "about 59 min · 44 min of travel left" (the full 71 min while the travel
  is not reset).
- Before a sequence with any **Light** job starts, the app checks the Tonight rows again and shows
  a sheet listing anything missing in plain words — mount, tracking, position sync, travel reset,
  the travel fit — with **Fix on Tonight** (closes the sheet and opens Tonight at the first row to
  fix), **Cancel** (starts nothing) and **Start anyway** (runs past every warning). PHD2 not guiding
  and no alignment tonight are notes, not blockers; after the start they come back under **Notes**
  on the Image screen. A sequence whose every job is Dark, flat or bias skips all of it.
- Two things always stop a start, darks included: the sequence saves to the SSD and the SSD is missing
  or not answering, or another sequence is already running (also one started in Ekos over VNC).
- If the framing target differs from the sequence's target, the screen says so with **Use
  <target>** so the solver starts from the right object.
- Progress shows frame n/N and the current exposure; the app warns when the sequence outlasts the
  travel left. "Mount not connected: frames will trail" appears while a sequence runs or PHD2 is
  guiding or looping with the mount not connected. **Stop sequence** ends it. When nothing is running the screen leads with **New
  sequence** and **Stop sequence** is hidden (nothing to stop).
- **Last run** (when idle): target, frames done of the plan, how it ended and at what time —
  "Last run: M57 · 42 of 60 frames · stopped 23:41".
- **Last frames**: the newest frames on the Pi (Ekos and AstroDMx/dragon-capture), newest first. Tap
  a row to see a JPEG preview of that frame; **Show colour** / **Show night red** switches the preview,
  **Refresh** re-reads the list, and while a sequence runs the list refreshes by itself when a new
  frame lands (at most every 10 s). The preview is read-only — the frame is never changed. The
  preview also shows the sky's green level and the share of saturated pixels, with a "sky is
  bright" hint above 50 % and a "frame is overexposed" hint above 1 %.
- If a started sequence writes no frame by exposure + 15 s, the app warns: "… started but no frame
  has arrived yet; check the camera, then tap Stop and start the sequence again".

## 10. Jobs (More → Jobs)

Every command the app runs is a job with a live log and an exit status in words: done, failed
(with the last error line), refused (the tool's own reason, e.g. "output exists — use <next>"),
stopped.

## 11. End of night (More → End)

1. **Check SSD in use**: lists programs still holding the SSD (close them).
2. **Shut down Pi** (confirm). Refused while jobs, live view or a sequence run.
3. Wait for the green ACT LED to stop flashing, then power off **Pi → hub → E4**.

## 12. When something is wrong

- **Page won't load**: phone not on AstroDragonPi, or the Pi is still booting (give it a minute).
- **"set the Pi clock first"**: Tonight → Set Pi clock. The alert says the same thing: "clock not set:
  Tonight → Set Pi clock".
- **"STOP not confirmed: the mount did not answer"** (or "the Pi did not answer"): STOP was sent
  but nothing confirmed that the motor is off. Look at the platform. If it is still moving, switch
  off the E4 power. The line under the message is the Pi's reason. Tap STOP again when the mount is
  back; a confirmed STOP clears the box.
- **"The mount stopped tracking"** (red alert, red MOUNT chip in the top strip, and a red box on
  Tonight, Mount and the Align screens with the mount's own reason). The mount switched its tracking
  off by itself, so stars will trail. The Image screen also says "Mount is not tracking: frames will
  trail" while a sequence runs or PHD2 guides.
  - **"Under Pole Limit Exceeded"** (the platform ran past the end of its travel): rewind the
    platform, then tap **Reset mount position** (Mount screen; the button sits right under the
    fault). It clears OnStepX's position count without a power cycle — pointing is approximate, so
    sync afterwards (Where am I → Sync Ekos). If it does not clear, switch the E4 off and on, then
    tap **Start Ekos**.
  - **Any other reason**, when the alert says "tap Start Ekos": tap **Start Ekos** (the button is under
    the alert on Tonight and Mount). It connects the mount and turns tracking on again.
- **"USB stopped: reboot the Pi"** (a filled red box at the top of every screen, and an alert
  "Every USB device has dropped off the Pi …"): the cameras, the mount and the SSD all left the Pi
  at once because the Pi's USB controller stopped (seen on 2026-11-15 with the camera and the SSD on
  an unpowered hub). Nothing in the app can bring them back: Restart KStars and Reconnect mount are
  not offered while this box is up, and every "Mount not connected" reason says "reboot the Pi".
  Tap **Shut down the Pi** (it opens End of night; if the Pi does not switch off, pull its power),
  check that the USB hub has its own power supply, then power everything on and start again. The
  frame that was being written may be cut short; check the SSD on the Mac. The box goes away by
  itself if the devices come back.
- **"Mount not connected"** with a reason. No tracking state or coordinates are shown until the
  mount answers again:
  - "INDI is not running: tap Start Ekos" or "INDI has no mount driver loaded: tap Start Ekos":
    Ekos is not started, or started without the mount. Tap **Start Ekos**.
  - "mount driver is not connected: tap Reconnect mount": the driver lost the E4 (power or USB).
    Check the 12 V supply and the cable, then tap **Reconnect mount**.
  - "INDI is not answering: tap Restart KStars" or "the mount driver is not answering: tap
    Restart KStars": the INDI server, or the mount's driver inside it, has stopped answering (the
    alert says the same). This happens when the E4's USB port disappears and comes back, e.g.
    after reflashing it: the driver keeps the dead port. Reconnect cannot fix this, and neither
    can Stop/Start Ekos. Tap **Restart KStars** (the first button): it starts KStars, the INDI
    server and the drivers fresh. A running sequence ends.
  - "the mount is connected but not reporting its state yet": the driver is connected but has not
    sent its tracking state. Wait a few seconds; if it stays, tap **Restart KStars**.
- **"Mount not connected: frames will trail"** (Image): the camera or guider is still exposing but
  the mount is not answering. Stop the sequence, fix the mount as above, then start again.
- **A sequence is refused with a list of missing steps** (the precondition sheet): tap **Fix on
  Tonight** and fix what matters, then start again, or tap **Start anyway** to run past the
  warnings. The sheet shows each item's title; the code in brackets is what programs see. The
  items:
  - Mount not connected / Mount not tracking / Mount error (`mount_unreachable` / `not_tracking` /
    `mount_error`): fix the mount — **Start Ekos**,
    Tracking **On**, or **Reset mount position**.
  - Position not synced (`position_not_synced`): Where am I → **Sync Ekos** (the sync counts only since the mount
    connected and the last rewind).
  - Platform not set at START / Longer than the travel left (`travel_not_reset` /
    `exceeds_travel`): rewind and tap **Platform is at START**, or shorten the
    run (**Use N frames**), or Start anyway.
  - Not guiding / No polar alignment tonight (`not_guiding` / `no_alignment_tonight`) are **notes**: guiding and alignment are recommended,
    not required; they never refuse, and they appear under **Notes** after the start.
  **Cancel** starts nothing. Dark/Flat/Bias sequences skip all of it (those jobs need no platform).
- **"the SSD is not mounted, so Ekos could not save any frame"** (or "is not answering"): check the
  SSD's USB cable, then start the sequence again. If it stays "not answering", reboot the Pi.
- **"the SSD is not answering …: the alignment folders have to wait"** (Align): the same cure.
- **"start Ekos first"** on a step nudge: start Ekos (it pushes time/site to the mount).
- **"the mount stopped tracking mid-move: Under Pole Limit Exceeded"** on a west nudge: the platform
  is at the west limit (the parked platform sits close to it). Nudge **east** (hold or ≈5′ step),
  then tap **Reset mount position** (or **Start Ekos**) to turn tracking back on, and re-arm.
- **"error: tracking is 'Off' on LX200 OnStep: tap Start Ekos (it connects the mount and turns
  tracking on), or turn tracking on in the INDI panel"** (from the alignment tools): tap **On** in
  the Mount screen's Tracking row (or **Start Ekos**, which connects the mount and turns tracking
  on).
- **Tracking Off is refused** ("stop guiding first" / "stop the sequence first"): stop PHD2 or the
  sequence, then tap **Off** again — the button is greyed with the reason while either runs.
- **"the mount did not turn tracking on: <error>"** after tapping **On**: the mount reported a
  fault instead (often the pole limit). Tap **Reset mount position** (section 7).
- **"the mount did not move: tap Reconnect mount on the Mount screen (or reconnect LX200 OnStep in
  the INDI panel) -- a stale session after an E4 power cycle?"**: the INDI session is dead. Tap
  **Reconnect mount** once.
- **The mount answers but nothing moves, or a step does nothing**: check the E4's 12 V supply (the
  controller runs on USB power alone), then tap **Reconnect mount**. If that reports "the mount did
  not reconnect: …", check the 12 V supply and the USB cable, then tap **Reconnect mount** again.
- **"mount reconnected, but Ekos has not pushed time and site: tap Start Ekos again"**: the mount is
  back but its date/time/site are missing, so steps and pulse guides are refused. Tap **Start Ekos**.
- **"Ekos MCP token changed — copy it again"**: Ekos → Options → MCP, copy the tokens into
  `~/.config/astrodragonpi/ekos-mcp.json` on the Pi.
- **Camera busy**: stop live view or the running capture/sequence first.
- **"Stopped at end of travel"**: nobody answered the travel prompt, so the Pi stopped the sequence
  (and guiding) at zero. Rewind the platform, tap **Platform is at START**, and start the sequence
  again; tracking and the motor were not touched.
- **Pi hot (≥ 78 °C)**: the app only warns. Close PHD2 when idle; fit the heatsink.
- **"PHD2: Lost connection to camera"**: PHD2 retries by itself, and one now and then is harmless.
  If it keeps coming back (on the bench, every 20–30 s until PHD2 stopped looping), stop guiding and
  reboot the Pi (**End → Shut down Pi**, then power it on): that cured it on 2026-11-17 on the same
  cable and socket. If it still drops, try another USB cable for the guide camera. The kernel's
  steady `usb … reset` lines while PHD2 loops went on just the same while it worked, so they are not
  the warning sign.
- **Anything else**: VNC still works, and every `dragon-*` command still works over SSH.
