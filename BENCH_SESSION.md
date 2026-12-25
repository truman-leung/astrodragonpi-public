# Bench session runbook (AstroDragonPi)

This is the practical, numbered runbook for the next **bench session at home**: the evening where the
Pi gets provisioned properly for the first time, the cameras and the E4 are wired up, and the
plate-solve and power checks are run **without** a real sky.

How to use it:

- Do the steps **in order**. Each step says where the command runs (**Mac** or **Pi**) and what the
  **pass** looks like.
- Anything in a grey code block is meant to be copied exactly. Commands that start with `sudo` on the
  Pi ask for the `astronaut` password (the one you set with `passwd`, README section 4 step 7).
- At the end, step 10 lists exactly what to paste back to the assistant (into the chat) so the
  results can be recorded and any fix can be made in the repo.
- The same checks appear as `V1`–`V22` in `README.md` section 5 ("Bench checks after
  provisioning"). This file adds the ordering, the prerequisites and the exact commands; the
  reference numbers in brackets (e.g. `[V7]`) point at that list. The web app's own pass is
  `B1`–`B30` (spec `09-webapp-design.md` section 9.2), runnable in **Appendix B** below.
- Repo conventions, output vocabulary and exit codes are in `AGENTS.md`.

Host names used below (all of them are the same Pi):

| Where the Pi is | Name to type |
|---|---|
| Home Ethernet (the Pi's own RJ45) | `astrodragonpi.local` |
| Mac/iPhone joined to the Pi's own hotspot | `10.42.0.1` |
| Direct cable to the Mac + Internet Sharing | the address macOS shows for that link — see README §1, "Direct Ethernet from the Mac" |
| Freshly flashed card, before provisioning renames it | `astroarch.local` |

There is no home-Wi-Fi row: since 2026-11-11 the Pi does not join a home network, so `wlan0` always
runs the hotspot (owner decision, README §1). Home work is Ethernet or the direct cable below.

The SSH key is `~/.ssh/id_ed25519_astrodragonpi` and `~/.ssh/config` maps all of these names to user
`astronaut`, so `ssh astronaut@…` never asks for a password.

---

## 0. What to have ready

Lay everything out before starting; the session is mostly plugging and reading output.

- [ ] **All banks charged**: INIU 20 W PD (Pi), Charmast 20,800 mAh (Atolla hub), TalentCell 12 V
      (E4 + motor), Anker (USB dew strip — never powered from the Pi or the hub). README section 3.
- [ ] **DragonSSD** (Lexar E300 NVMe, exFAT, label `DragonSSD`) plus its USB cable. It starts the
      session on the Mac (step 1) and ends it on the Pi (step 3).
- [ ] **Cameras**: SV705C + its **short USB 3 (SS) cable**; ASI120MM + its USB cable.
- [ ] **FYSETC E4** (OnStepX) + its USB cable + the motor and the 12 V TalentCell. Do not power the
      motor until step 8.
- [ ] **Atolla 4-port powered hub** + its USB-A-to-barrel cable.
- [ ] **Pi USB-C cable — Rev 1.1 warning**: this Pi 4 is a **Rev 1.1 board** (`c03111`), which cannot
      take power through an **e-marked USB-C-to-C cable** (normally the 5 A / 100 W ones). Use a
      plain 3 A C-to-C cable or a USB-A-to-C cable. If the Pi stays dark on the bank, swap the cable
      first. README section 3.
- [ ] **Ethernet cable** + the Mac's **USB-C-to-Ethernet adapter** (a MacBook Air has no RJ45 port) —
      for the direct-cable row of step 2.
- [ ] **Heatsink/fan case if it has arrived.** Without it the Pi idles at 71–75 °C and the firmware
      raises the "soft temperature limit" flag (`0x80000`) — heat, not a power fault. Measured on
      this Pi 2026-10-26 before any session load: `temp=75.4'C`, `throttled=0x80000`.
- [ ] Mac with **TigerVNC Viewer** installed; iPhone with **RealVNC Viewer** and the Shortcuts
      (`ADP Time Sync`, `ADP Shutdown`, README section 8).
- [ ] Nothing from the phase-2 / AliExpress list (appendix) needs to be here — those steps are
      skipped until the parts arrive.

---

## 1. Provision on a tty — sets the first-time passwords and installs the new tools

This is the one step that **must** run on a terminal-attached session (`ssh -t`): `sudo` asks for the
astronaut password on a tty, and provisioning asks two interactive questions (VNC password, hotspot
password). Without `-t` those prompts are skipped and the passwords stay unset.

At this moment on the Pi: `/usr/local/bin/dragon-sync` is **missing**, the IERS timer
`astrodragonpi-iers-refresh.timer` is **not-found**, and there is no
`/etc/systemd/system/x0vncserver.service.d/` drop-in — i.e. this session is what installs them.

**Step 1.1 — Mac, push the current scripts** (SSD still on the Mac; the D80 database is already on
the Pi — 1476 files in `/usr/local/opt/astap` — so the `astap-d80` rsync is only needed if step 14
aborts with "D80 incomplete"):

```sh
rsync -a --delete --exclude '._*' ~/Documents/astrodragonpi/pi/ astronaut@astrodragonpi.local:astrodragonpi/
```

Pass: rsync lists the transferred files and ends without an error.

**Step 1.2 — Mac, push the toolkit from this repo** (the Pi keeps its own pinned copy; this is the
only toolkit sync path — README section 7. The SSD is needed here only for the self-test fixture, and
only if the Pi does not have it yet):

```sh
bash mac/dragon-sync.sh
```

Pass: the output ends with `toolkit <UTC stamp> active (was <old stamp>)`, or with
`already current (<stamp>)` if nothing changed. `self-test failed; keeping current toolkit` means the
Pi kept its previous version — paste that output back (README section 11) instead of retrying.

**Step 1.3 — Mac, provision on a tty** (this is the long one):

```sh
ssh -t astronaut@astrodragonpi.local 'sudo bash ~/astrodragonpi/provision.sh'
```

Answer as follows:

| Prompt | What to do |
|---|---|
| `sudo` password | the astronaut password |
| `Set a VNC password? [Y/n]` | Enter (yes) → then type the VNC password twice at `vncpasswd`'s own prompts (**6–8 characters**: VNC uses only 8, and longer input is refused with "Password should not be greater than 8 characters"); answer `n` to the view-only question. The same password is used by TigerVNC Viewer and by the browser page `http://<pi>:8080/vnc.html` |
| `New hotspot (AP) Wi-Fi password (blank keeps current):` | type the new hotspot password (at least 8 characters, or it is refused and a WARN is printed); this applies **after the reboot** |

**Step 1.4 — Mac, reboot the Pi:**

```sh
ssh astronaut@astrodragonpi.local 'sudo reboot'
```

Wait for it to come back (about a minute), then:

**Step 1.5 — Mac, check what provisioning installed:**

```sh
ssh astronaut@astrodragonpi.local 'command -v dragon-sync; systemctl is-enabled astrodragonpi-iers-refresh.timer; nmcli -g 802-11-wireless.ssid con show astroarch-hotspot; hostname'
```

Pass (all four):

1. a path is printed for `dragon-sync` (expected `/usr/local/bin/dragon-sync`),
2. `enabled` for the IERS timer (provisioning prints `[15 python] changed IERS auto-refresh timer
   (after boot + daily)` when it installs it),
3. the hotspot SSID prints `AstroDragonPi`,
4. `hostname` prints `astrodragonpi`.

Also re-check the closing line of the provisioning run: it must read `Reboot now: sudo reboot` and the
run must not have aborted. Re-running provisioning later must print only `ok`/expected `WARN`s
(idempotent).

Pass for the VNC password: TigerVNC Viewer connects **and asks for that password** (before this step
the stock unit used `-SecurityTypes None`, i.e. no password at all).

---

## 2. Remote access matrix — Ethernet, hotspot or a direct cable to the Mac

Whichever row you use, the Mac-side flow is the same: SSH first (for the command-line steps), then
TigerVNC Viewer for the desktop. The browser fallback is `http://<address>:8080/vnc.html`.

| Pi is connected by | SSH | TigerVNC Viewer | Notes / pass |
|---|---|---|---|
| **Home Ethernet** (Pi's own RJ45, shown as `end0`) | `ssh astronaut@astrodragonpi.local` | `astrodragonpi.local:5900` | The fastest and most reliable home option; nothing to configure. Pass: `dragon-preflight` runs with no FAIL. |
| ~~Home Wi-Fi (client mode)~~ — **not used since 2026-11-11** | — | — | The Pi no longer joins a home network (owner decision, README §1): `wlan0` always runs the `astroarch-hotspot` AP, so the phone sees `AstroDragonPi` at home exactly as in the field. Do **not** add a home-Wi-Fi profile — it would take `wlan0` from the AP and the app would be unreachable. Home work goes over Ethernet (row above) or the direct cable (row below). |
| **Pi hotspot** (field mode) | `ssh astronaut@10.42.0.1` | `10.42.0.1:5900` | Join the Mac/iPhone to SSID `AstroDragonPi` with the password set in step 1.3. Passing the Pi's own IP as the address is fine; the `mac/dragon-*.sh` helpers find the Pi on their own (`ADP_HOST` → `astrodragonpi.local` → `astroarch.local` → `10.42.0.1`) and print "cannot reach the Pi as …" (exit 1) if none answers. Pass: VNC desktop + `ssh` both work while the home network is out of range. |
| **Direct Ethernet cable to the Mac + Internet Sharing** | README §1, "Direct Ethernet from the Mac" | README §1, "Direct Ethernet from the Mac" | Use this when there is no router and no hotspot (bench, field hospital case). The Pi side is the same RJ45 port (`end0`); the Mac side needs its USB-C-to-Ethernet adapter. **Do not duplicate the settings here** — the commands, the address macOS hands out and the Internet Sharing pane path live in that README section. Bonus of this row: with Internet Sharing on, the Pi has internet through the Mac, so chrony/NTP sets the clock with no manual sync at all (step 7 test C). Pass: SSH + VNC over the shared link, and `chronyc tracking` shows `Leap status : Normal`. |

Closing any viewer never stops the Pi: KStars, PHD2 and AstroDMx keep running.

---

## 3. SSD to the Pi + toolkit check + preflight

The plate-solve replays in step 4 read the raw frames from the SSD tree and write their output
directories there, so the routing used here is the SSD-on-the-Pi one. If the repo's
**"Without the DragonSSD (SD-card buffer)"** path has landed (README section 6) the SSD may stay on
the Mac instead: captures land in the Pi's SD-card buffer and `dragon-offload` moves them to the SSD
afterwards. Which one you are running shows up in preflight's `ssd` line.

**Step 3.1 — unmount the SSD on the Mac cleanly and move it to the Pi.**

```sh
diskutil unmount /Volumes/DragonSSD
```

Pass: the volume disappears from Finder; then plug it into the **Atolla hub** port (README section 3)
and give the Pi a few seconds.

**Step 3.2 — Pi, confirm the mount:**

```sh
ls /Volumes/DragonSSD >/dev/null && findmnt -n -o FSTYPE /Volumes/DragonSSD
```

Pass: a line `exfat` (an `autofs` line next to it is normal — that is the automount unit waking up).

**Step 3.3 — Pi, compare the installed toolkit with the last push, then refresh the Earth-rotation
(IERS) table** (do the refresh while the Pi still has internet):

```sh
dragon-sync --check
dragon-refresh
```

- `dragon-sync --check` compares `current` with the last push from the Mac: `same` exits 0, `differs:
  <n> changed, <n> added, <n> removed` exits 10, and `no Pi toolkit yet` exits 11. The push itself
  happens on the Mac in step 1.2; if `--check` differs, re-run `bash mac/dragon-sync.sh` there — it
  installs the push, prints `running self-test...` and only then switches `current` (`toolkit <stamp>
  active`); a failing self-test leaves the old version active.
- `dragon-refresh` needs internet. With the current toolkit it normally prints "offline plate solving
  continues on IERS predictions …" — that is a success, not an error.
- The toolkit no longer comes from the SSD. On the without-SSD route (SSD still on the Mac) this check
  is unchanged; only captures and validation outputs move to the SD-card buffer (step 3.4's `ssd`
  line).

**Step 3.4 — Pi, the nightly gate:**

```sh
dragon-preflight
```

Pass: **no line says `FAIL`** and the exit status is 0 (`echo $?`), and the line set must include
`clock`, `main_cam`, `guide_cam`, `e4`, `ssd`, `swap`, `rootfs`, `platesolve` and `toolkit`. With the
heatsink fitted every line should read `PASS` (README V2); the only permitted deviations at this
stage are:

- `WARN  power: 0x80000 heat: …` — no heatsink yet; not a power fault (the heatsink is appendix item
  A1).
- `WARN  toolkit: the last push from the Mac is not installed (<n> changed, …): rerun
  mac/dragon-sync.sh and read its self-test` — only if step 1.2 did not install the current push; run
  it again on the Mac. `WARN  toolkit: no Pi toolkit: run mac/dragon-sync.sh on the Mac` means no push
  has ever been installed.
- `WARN  ssd: SSD not attached: captures go to the SD-card buffer …` or `WARN  ssd: exfat, … GB free; …
  files / … GB in the SD buffer: run dragon-offload` — both only in the without-SSD routing; with the
  SSD attached and the buffer empty the line is `PASS  ssd: exfat, <n> GB free`.
- no `travel` line until the travel camera is calibrated (step 9).
- no `rtc`/`gps` lines at all in phase 1 (they appear only after `provision.sh --clock-gps`).

A `FAIL` here stops the session: paste the failing line back (step 10) rather than working around it.

---

## 4. Real-capture plate-solve replay — the Pi against the Mac on two real nights

Both replays read raw AstroDMx frames from the SSD and write new output directories; the raw frames
are only ever read. Nothing here needs the sky, tracking or the mount — it is pure solving, so it can
run with the mount unplugged.

The two capture folders and the hint to pass were taken from the frozen replay scripts kept next to
each earlier analysis: `validation/*/scripts/solve_timelapse.py`, line `HINT = (…)`.

| Capture folder on the SSD | `--hint-ra` / `--hint-dec` | Source of the hint |
|---|---|---|
| `/Volumes/DragonSSD/Astrophotography/2026-10-18/north align` (3 bursts: `21h31m50s`, `21h36m55s`, `21h41m59s`; note the space in the folder name) | `2.367` / `58.56` | `HINT = (2.367, 58.56)  # blind-solved field 2026-10-18 21:31 (near the Double Cluster); site: a nearby park` |
| `/Volumes/DragonSSD/Astrophotography/2026-10-24/north-align` (2 bursts: `00h25m41s`, `00h30m46s`) | `5.2917` / `45.943` | `HINT = (5.2917, 45.943)  # blind-solved first frame 2026-10-24` |

**Offline precondition (V7).** These replays read local frames with local `astap_cli`/D80 and run
`uv` with `--offline`, so they need no network — but to *prove* that, take the Pi's internet away
first (Internet Sharing off on the Mac, or the Wi-Fi client connection down). The 2026-10-26 runs were
made with internet available over the cable, so the offline property had not been exercised at that
point.

**Do not add `--site-lat/--site-lon/--site-height` (or `--site-gps`) to these replays.** Both Mac
references used the toolkit's default site — the frozen scripts say `site = tp.SITE_DEFAULTS` — and
leaving the flags out makes the Pi do the same. Passing a real site would move the numbers and break
the comparison.

**Step 4.1 — Pi, 2026-10-18 replay:**

```sh
dragon-align "/Volumes/DragonSSD/Astrophotography/2026-10-18/north align" --hint-ra 2.367 --hint-dec 58.56 --label pi_replay_1018
```

**Step 4.2 — Pi, 2026-10-24 replay** (this is also bench check V7):

```sh
dragon-align /Volumes/DragonSSD/Astrophotography/2026-10-24/north-align --hint-ra 5.2917 --hint-dec 45.943 --label pi_replay_1024
```

Both write to `/Volumes/DragonSSD/Astrophotography/validation/<date>_field_<label>/` (so
`2026-10-18_field_pi_replay_1018` and `2026-10-24_field_pi_replay_1024`) and both refuse to run if
that folder already exists — an existing result is never overwritten. If the label is taken, add a
new suffix, e.g. `--label pi_replay_1024b`.

Pass for each run:

- exit status 0 and a final line `summary: /Volumes/DragonSSD/Astrophotography/validation/<…>/summary.json`;
- the output folder contains `scripts/solve_timelapse.py`, `solves/`, `solves.json`, `summary.json`
  and `console.txt`;
- **frames solved** (measured on the Pi 2026-10-26): 13/15 for 2026-10-18 and 10/10 for 2026-10-24,
  each solved frame printed with `raw_ok True` in `console.txt`. The 2026-10-18 misses are ASTAP
  "exit code 1 (no solution)" on `north align__000007__21-36-56` and `north align__000010__21-36-59`
  (the middle burst `21h36m55s` solves 3 of 5) — the same 3-of-5 the Mac reference had, so the pair
  counts are 15/25/15, not 25/25/15. A failure there is expected, not a regression;
- a `correction <pair>: …` line per burst pair **only when a geometry was supplied** (these replays
  run without one, so both the Pi and the Mac reference print `physical_correction: null`).

**Step 4.3 — compare with the Mac.** Read the median (first element) of `pole_error_deg` and
`theta_deg` for the first pair from the Pi's `summary.json`, and compare against the Mac values in
the reference summaries:

| Run | Mac reference (from the earlier analysis' `summary.json`) | Tolerance |
|---|---|---|
| 2026-10-24 `north-align`, pair `00h25m41s->00h30m46s` | `pole_error_deg` 9.009 (spread 0.289), `theta_deg` 1.2068 (spread 0.0106), 25 pairs | pole within **±0.05°**, theta within **±0.005°** (looser than usual because the Pi runs a newer `astap_cli`: 2026.09.19 vs the Mac's 2026.09.01) |
| 2026-10-18 `north align`, pair `21h31m50s->21h36m55s` | `pole_error_deg` 4.522 (the reference run solved only 3 of the 5 A-frames, so it had 15 pairs) | **measured on the Pi 2026-10-26: the Pi matches it exactly** — same 3-of-5 burst, 15 pairs, `pole_error_deg` 4.5224 and `theta_deg` 1.1786; the sibling pairs matched too (`21h31m50s->21h41m59s` 4.9872 / 25 pairs, `21h36m55s->21h41m59s` 5.4936 / 15 pairs). Treat ±0.05/±0.005 as the tolerance; expect the **range ≈4–6°** if astap_cli or the frames change; each replay is compared with its own night's reference — the two nights are two different base setups, so they are not compared with each other |

The other Mac pairs for that 2026-10-18 folder, for context: `21h31m50s->21h41m59s` 4.987° (25 pairs)
and `21h36m55s->21h41m59s` 5.494° (15 pairs).

**Step 4.4 — record the Pi's own solve speed.** In `solves.json`, each frame carries `elapsed_s`.
Note the maximum. Pass: below about 60 s per frame (README section 11, "Pi plate solves too slow");
blind solves are the slow case and are not used here.

**Step 4.5 — the refusal check.** Run step 4.2's exact command a second time: it must print
`refused: /Volumes/DragonSSD/Astrophotography/validation/2026-10-24_field_pi_replay_1024 exists; pass
--label <new name>` and exit 2.

---

## 5. Cameras — record the USB IDs, fix udev if needed, then Ekos / PHD2 / AstroDMx

**Step 5.1 — Pi, with both cameras and the E4 plugged in, record the USB IDs:**

```sh
lsusb
ls -l /dev/onstep 2>&1
find /dev -maxdepth 1 -name 'ttyUSB*'
```

(`find` with the quoted pattern rather than `ls /dev/ttyUSB*`: the Pi's login shell is zsh, which
aborts a line when a glob matches nothing.)

Write down the **whole `lsusb` output** (it is what step 10 asks for). What to look for:

| Device | Expected | What preflight checks |
|---|---|---|
| FYSETC E4 (OnStepX) | `1a86:7523` (CH340), and the udev rule symlinks it to `/dev/onstep` | `e4` |
| SV705C main camera | a line containing `svbony` (case-insensitive); **verified 2026-11-07: `f266:9a0a`, product string `SVBONY SV705C`** | `main_cam` (matches `svbony\|f266:9a0a`) and `main_cam_link` (must be a **5 Gb/s** link: blue port + USB 3 cable) |
| ASI120MM guide camera | a line containing `03c3:` (ZWO's vendor ID); **verified 2026-11-07: `03c3:120c`, `ASI120MM Mini`** | `guide_cam` |

`/dev/onstep` missing while `/dev/ttyUSB*` exists means the rule did not match:

**Step 5.2 — if the E4's IDs differ from the rule**, edit the first line of
`pi/99-astrodragonpi.rules` on the Mac (ids, or switch both lines to port-based matching with
`ENV{ID_PATH}` — README section 11), then re-push and either re-run provisioning or reload by hand:

```sh
# Mac
rsync -a --delete --exclude '._*' ~/Documents/astrodragonpi/pi/ astronaut@astrodragonpi.local:astrodragonpi/
# Pi
sudo install -m 0644 ~/astrodragonpi/99-astrodragonpi.rules /etc/udev/rules.d/99-astrodragonpi.rules
sudo udevadm control --reload-rules && sudo udevadm trigger
ls -l /dev/onstep
```

Pass: `/dev/onstep` exists.

**Step 5.3 — if preflight `main_cam` FAILs while the SV705C is plugged in**, the match string is
wrong. It is a fixed default at the top of `pi/dragon-preflight` (`SVBONY_USB_MATCH='svbony'`) — not
an environment variable — so the durable fix is a one-line change in the repo, and it reaches the Pi
with the next provisioning run. Do not hand-edit `/usr/local/bin/dragon-preflight`: the next
`rsync` + `provision.sh` overwrites it. Paste the `lsusb` line back (step 10) and it will be changed
in the repo. Same story for the ASI120MM's `ZWO_USB_MATCH='03c3:'`.

**Step 5.4 — Ekos, PHD2 and AstroDMx first frames.** Follow README section 6 in this order, then run
the checks:

1. Ekos profile `ADP Platform` (Local, mount `LX200 OnStep`, camera 1 `SVBONY CCD`, guiding PHD2 on
   `localhost:4400`) → INDI Control Panel → `LX200 OnStep`: Serial, `/dev/onstep`, 115200, "Use Pulse
   Cmd" On, then Options → Save. Verified present on the Pi 2026-11-07: `indi_lx200_OnStep`,
   `indi_svbony_ccd` (legacy `indi_svbonycam_ccd` is a different device) and `indi_asi_ccd`. There is
   no plain `indi_lx200`. Nothing is configured yet (`~/.config/kstars` absent), so this is a
   from-scratch setup — and `AstroDMx-Capture` lives at `/opt/AstroDMx-Capture/bin/`, not on PATH.
2. Optical trains (`200P` 203 mm / 1196 mm on `Main`, `SV106` 50/190 mm on `Guide`) and the KStars
   sites (home + the park).
3. PHD2 profile `ASI120 guide` (imported from the Mac), camera `ZWO ASI Camera`, mount `INDI Mount`
   → `localhost:7624`, device `LX200 OnStep`, 190 mm, 3.75 µm, Dec Off, rebuild the dark library.
4. AstroDMx: capture root `/Volumes/DragonSSD/Astrophotography`, FITS 16-bit, alignment preset
   (1 s, gain 260, offset 10, 5 frames per burst, 2 bursts, 1 every 5 m). Never select the CSI camera
   here — it is reserved for the travel camera.

Then the checks (all from README section 5):

- [ ] **[V3]** Ekos connects `LX200 OnStep`; PHD2 Manual Guide 2× East 5000 ms → Ekos RA **+5.0 s**,
      2× West → **−5.0 s**. Pass: both agree.
- [ ] **[V4]** PHD2 Loop shows ASI120MM frames. Pass: frames arrive.
- [ ] **[V5]** A 1 s Ekos capture writes a FITS of about **16.8 MB** under
      `/Volumes/DragonSSD/Astrophotography/ekos/`. Pass: file present with that size.
- [ ] **[V6]** AstroDMx hand-off: after Ekos → AstroDMx (stop the sequence, disconnect `SVBONY CCD` in
      the INDI panel, connect in AstroDMx), a 5×1 s AstroDMx timelapse writes
      `/Volumes/DragonSSD/Astrophotography/<today>/<object>/<HHhMMmSSs>/` with **5 `*__data.fits` and
      1 `*_log.txt`**. Pass: those counts, and the log's `Platform` line says Linux.

**Step 5.5 — the 12 sequences installed from the repo (I3).** Provision step 20 installs
`pi/sequences/*.esq` into `~/adp-sequences/` (rules and the full table: README section 6,
*Sequences*). On the Pi:

```sh
ssh astronaut@astrodragonpi.local
ls -l ~/adp-sequences/                                      # 12 .esq files + an empty quick/
(cd ~/adp-sequences && sha256sum -c /var/lib/astrodragonpi/adp-sequences.sha256)   # all OK
curl -fsS http://10.42.0.1/api/ekos/sequences | jq -r '.sequences[] | "\(.name) \(.job.target) \(.job.type) \(.job.exposure_s)x\(.job.count)"'
```

Pass: 12 files, every manifest line `OK`, and the app listing exactly the targets/counts of the
README table (`bb-30s broadband Light 30.0x90`, `cal-darks-30s darks-30s Dark 30.0x30`, …), with no
`quick/` entry.

Then prove the file pattern keeps the three dark series apart. In Ekos, open `cal-darks-30s`,
`cal-darks-60s` and `cal-darkflats` in turn, **set the count to 1**, start each one (the lens cap
on), and look at where the frame landed:

```sh
ls -R /Volumes/DragonSSD/Astrophotography/ekos/darks-30s \
      /Volumes/DragonSSD/Astrophotography/ekos/darks-60s \
      /Volumes/DragonSSD/Astrophotography/ekos/darkflats
```

Pass: one folder per target (`ekos/darks-30s/Dark/`, `ekos/darks-60s/Dark/`,
`ekos/darkflats/Dark/`) each holding **one** file named
`<target>_Dark_<exposure>_<date>T<time>_001.fits` (for example
`darks-30s_Dark_30_secs_2026-11-14T05-18-46_001.fits`) — **not** a shared `ekos/Dark/_Dark_001.fits`
series. Restore each count to its table value afterwards; because that edit is on the Pi, provisioning
will keep your version from then on (README §11 explains how to get the repo version back).

Status: **not run.** The files, targets, counts and pattern are unit-tested
(`tests/pi/test_sequences.py`) and the 12 files were installed on the Pi on 2026-11-14 05:33 UTC
(backup of the old files in `~/adp-sequences-backup-20261114/`), but no real capture has yet used the
new pattern.

---

## 6. Power bench — 30 minutes on the planned banks [V12]

Put **everything on the power sources it will use in the field** (README section 3), in this order:
Pi (INIU 20 W PD + the Rev 1.1-safe USB-C cable) → hub (Charmast) → E4 (TalentCell 12 V). The dew
strip stays on its own Anker bank. Never power the dew strip from the Pi or the hub.

| Bank | Feeds |
|---|---|
| INIU 20 W PD | the Pi only |
| Charmast 20,800 mAh (USB-A-to-barrel) | the Atolla hub → DragonSSD |
| TalentCell 12 V | E4 + motor |
| Anker | USB dew strip only |

**Step 6.1** — start the load: AstroDMx looping the SV705C (1 s frames) **and** PHD2 looping the
guide camera. This is the worst realistic USB/power case.

**Step 6.2 — Pi, start the 30-minute logger.** Paste the whole block; it writes one line every 10 s
to `~/power-bench.csv`:

```sh
{
  echo "utc,throttled,temp_c,core_v,usb_devices,load1"
  end=$(( $(date +%s) + 1800 ))
  while (( $(date +%s) < end )); do
    printf '%s,%s,%s,%s,%s,%s\n' \
      "$(date -u +%FT%TZ)" \
      "$(vcgencmd get_throttled | cut -d= -f2)" \
      "$(vcgencmd measure_temp | tr -dc '0-9.')" \
      "$(vcgencmd measure_volts | cut -d= -f2)" \
      "$(lsusb | wc -l)" \
      "$(cut -d' ' -f1 /proc/loadavg)"
    sleep 10
  done
} > ~/power-bench.csv
```

Notes on the three `vcgencmd` subcommands used here, checked on this Pi on 2026-10-26: `vcgencmd
commands` lists `get_throttled`, `measure_temp`, `measure_volts`, `measure_clock` and `get_mem` (there
is no `measure_current`); `measure_volts` prints the **core** voltage (`volt=0.8893V`), not the 5 V
rail, so it is a health indicator rather than an input-voltage reading. `get_throttled` is the real
check — bits 0/16 are under-voltage, 1/17 frequency capped, 2/18 throttled, 3/19 soft temperature
limit.

Run it in Konsole on the Pi's own desktop, not through an SSH session that might drop — the loop lives
in the foreground. Let the load run the full 30 minutes; Ctrl-C stops the loop early (fine — just
note it). Your `dragon-preflight` re-run at the end (step 6.4) is the pass/fail line that counts.

**Step 6.3 — Pi, the summary to paste back:**

```sh
wc -l ~/power-bench.csv
cut -d, -f2 ~/power-bench.csv | sort -u
awk -F, 'NR>1 { n++; s+=$3; if ($3>m) m=$3 } END { printf "samples=%d temp_mean=%.1f temp_max=%.1f\n", n, s/n, m }' ~/power-bench.csv
```

**Step 6.4 — pass criteria:**

- **the under-voltage bits never appear**: bit 0 (`0x1`, under-voltage right now) or bit 16
  (`0x10000`, under-voltage happened since boot) in any value. Before the heatsink arrives the
  expected set is `0x0` and/or `0x80000`. If either bit shows up, move the Pi to the Charmast and the
  hub to the INIU and re-test (README section 11);
- `temp_max` below 80 °C (throttling starts at 80–85 °C) and, once the heatsink is fitted, `throttled`
  reading `0x0` in every sample. Before the heatsink arrives `0x80000` (soft temperature limit) is
  expected; `0x2`/`0x20000` (frequency capped) or `0x4`/`0x40000` (throttled) mean the cooling is
  inadequate;
- `usb_devices` constant after the load starts — a device dropping out appears here as a falling
  count;
- and finally `dragon-preflight` prints `PASS  power` (with the heatsink; otherwise the documented
  heat WARN).

---

## 7. Time without GPS — the three fallbacks [V10, V11]

The GPS dongle is phase 2 and is not fitted yet, so chrony (NTP) is the only automatic time source,
and outdoors it is absent. Test all three fallbacks now, while they are still easy to fix.

**Test A — the Mac helper (`mac/dragon-timesync.sh`).**

1. Pi, break the clock on purpose (chronyd down + a wrong year):
   ```sh
   sudo systemctl stop chronyd && sudo date -u -s '2020-01-01'
   ```
   `dragon-preflight` must now print `FAIL  clock: run time sync (…)` — that is the expected state,
   not a fault. SSH keeps working with a wrong clock (nothing here authenticates by time), and the Pi
   has no RTC in phase 1, so nothing else depends on it.
2. Mac:
   ```sh
   bash mac/dragon-timesync.sh
   ```
   It prints `offset_s=<seconds>` (a few years' worth of seconds here) followed by `before:` and
   `after:` lines from `dragon-settime`.
3. Pass: `after:` is within **2 s** of the Mac's own `date -u`, and on the Pi `dragon-preflight` now
   prints `PASS  clock: manual sync at <UTC time>`. It reads the marker
   `/var/lib/astrodragonpi/timesync`, which is tied to the current boot, and since 2026-11-08 it also
   FAILs if the clock now reads earlier than that sync or before 2026. So breaking the clock again
   after a sync shows `FAIL  clock: clock reads … behind the manual sync at …` without a reboot.
4. Pi, put chrony back: `sudo systemctl start chronyd`.

**Test B — the iPhone Shortcut (`ADP Time Sync`, README section 8).** It runs `sudo
/usr/local/bin/dragon-settime "<now>"` over SSH to `10.42.0.1`, so the iPhone has to be on the Pi
hotspot (step 2, third row) — the Shortcut cannot reach a home-network address. With the clock broken
as in test A: run the Shortcut → the result shows `before:`/`after:` with the current UTC time. Pass:
the same 2-second agreement as test A. Judge it by the Shortcut's own `after:` line: preflight's
`clock` line proves a manual sync happened this boot and that the clock has not gone backwards since,
not that it is accurate to the second.

**Test C — Internet Sharing (NTP through the Mac).** With the direct-Ethernet row of step 2 up and
Internet Sharing on, the Pi has internet through the Mac:

```sh
chronyc tracking
chronyc sources
dragon-preflight
```

Pass: `chronyc tracking` shows `Leap status : Normal` (the Pi gets time from public NTP servers, so
no manual sync is needed at all) and preflight prints `PASS  clock: synchronized, <refid>`.

**Test D — bad input is refused [V11]:**

```sh
sudo dragon-settime garbage; echo "exit=$?"
```

Pass: `exit=2`, an error saying it could not parse the time, and `date -u` unchanged. (The script also
refuses anything that resolves to before 2026-01-01 — that guard is what stops a wrong-format
Shortcut variable from silently setting midnight.)

---

## 8. Slew direction and dry cycle [V19]

**Motor safety, read first.** The platform moves for real in this step. Before every attempt: the
platform is at the **START (east) end** of its marks, the camera is not going to hit anything, and
your hand is on the E4's power switch. `dragon-slew` always sends `MOTION_WEST=Off` and
`MOTION_EAST=Off` in a `finally` block (also on Ctrl-C), and OnStep cuts every single motion press
after 10 s (`GUIDE_TIME_LIMIT`), so nothing runs away — but the platform is still heavy.

**Step 8.1 — direction, in INDI.** Connect `LX200 OnStep` in the INDI Control Panel and press **West**
and hold about 10 s, then **East** about 10 s. Pass: West moves the platform in the tracking
direction (forward along its marks) and East moves it back, and OnStep cuts each press after 10 s.

**Step 8.2 — the dry cycle, indoors.** Reset the platform to the START (east) end, start an AstroDMx
timelapse into an object folder (the `dragon-slew` shape is 1 s frames, **3 frames per burst, one
burst every 15 s**) — or write the same bursts with no AstroDMx, `dragon-capture <object>` (README
section 7) — switch tracking on, then:

```sh
dragon-slew /Volumes/DragonSSD/Astrophotography/<date>/<object> --label bench_dry
```

- It prompts for a single `y/N` confirmation that the platform is at the START end with AstroDMx
  running and tracking on.
- Pass: each cycle slews, stops and prints a cycle line, the move/stop cycle is clean, and
  **Ctrl-C always stops the mount** (check the platform really stands still after the Ctrl-C).
- **Indoors only cycle 1's slew can be checked**: `dragon-slew` always plate-solves the A/B frames
  before the next cycle, and a starless bench frame does not fail fast — on 2026-11-08 a blind attempt
  ran 8+ min and a 30°-hinted one was unfinished after 150 s. So Ctrl-C *during a slew* and the
  later cycles are checked with the scope mounted under the sky (8.2 deferred to then).
- Output: `validation/<date>_slew_bench_dry/` with `cycles.ndjson`, `run.json`, `latest.json`.
- The first cycle also catches a **stale INDI session**: if it prints "the mount did not move:
  reconnect LX200 OnStep …", reconnect the mount in the INDI panel and re-run. That message is the
  guard working, not a failure.
- The travel-camera hook is off by itself until the calibration file exists (step 9); pass
  `--no-travel-cam` if it misbehaves.

**Step 8.3 (optional, same session if time allows) — `dragon-watch`**, which needs no motor moves:

```sh
dragon-watch /Volumes/DragonSSD/Astrophotography/<date>/<object> --label bench_watch
```

Pass: one reading per burst pair, a `summary.md` and `latest.json` in
`validation/<date>_polarwatch_bench_watch/`, and Ctrl-C stopping it cleanly. Prefix each group of
bursts with Enter in the terminal after any base move, so bursts are never paired across a move.

---

## 9. Travel camera [V20] — only when the parts have arrived

The alpha Pi-camera platform-position tool needs the parts from the appendix (LED module, jumpers,
camera holder / ball head, and a ribbon good enough to pass `check-camera`). Everything in README
section 5's **V20** is "untested on hardware"; a FAIL here only means the travel camera stays off
(`--no-travel-cam`) and nothing else in the night is affected.

Order, short version (details, wiring and the marker geometry are in README section 7, "Travel
camera (alpha)"):

1. Print `pi/travel_markers.pdf` at **100 %** (never "fit to page") and check the 50 mm scale bar with
   a ruler before cutting it out. Marker 0 on the fixed base, marker 1 on the moving platform, camera
   on the **fixed** base 50–80 cm away. Pi powered off for the wiring and the ribbon.
2. `cam -l` → lists the `ov5647` camera with the `vc4` pipeline and its tuning file. Pass: the OV5647
   appears (this is also the check for a creased ribbon).
3. `dragon-travel led blink --count 5` → the red LED on GPIO17 blinks five times and ends dark.
4. `dragon-travel check-camera --frames 20` → 20 good frames, no timeout or garbled frame, exit 0.
   Extra: `dragon-travel snap --out /tmp/markers.png` and look at it before calibrating — both
   markers must be fully in frame.
5. `dragon-travel calibrate start` (platform at the START end) → move it by hand to the far end →
   `dragon-travel calibrate end` → `dragon-travel calibrate show`.
6. `dragon-travel where` near the start reads ≈0 mm and near the far end ≈130 mm; a ruler-measured
   position agrees within **±2 mm** with `off_axis_mm` below **3 mm**.
7. `dragon-travel watch --interval 60` → one line per reading, a desktop notification at an end,
   Ctrl-C turns the LED off.
8. `dragon-preflight` now prints a `travel` line (`PASS at <X> mm (<Y> %), <Z> mm left`); `dragon-slew`
   then logs `travel_cam` before/after mm and `observed_mm_per_deg` in `cycles.ndjson`.
9. Note the real `observed_mm_per_deg` and pass it to `dragon-slew --mm-per-deg` for a tighter room
   check — the default 7 is only an inference from the C4 lever notes.

---

## 10. What to report back

Paste these into the chat (the assistant records them and changes the repo where needed). Keep the
raw text — do not retype numbers.

1. **Provision run**: the last ~20 lines of the `ssh -t … provision.sh` output, and the output of
   step 1.5's four checks.
2. **Preflight**: the full `dragon-preflight` output (same command as step 3.4) with its exit status
   (`echo $?`), from a run with **every device connected**.
3. **Replays**: for each of the two runs — the last ~15 lines of `console.txt`, the `summary:` line,
   and the pair line(s) with `pole_error_deg` / `theta_deg` / `alt_error_deg` /
   `az_error_sky_deg_west`. Then the same numbers from the Mac reference, so the comparison in
   step 4.3 can be checked.
4. **Cameras**: the complete `lsusb` output (step 5.1), plus `ls -l /dev/onstep` and the
   `find /dev -maxdepth 1 -name 'ttyUSB*'` output. If the
   SV705C's line does not contain `svbony`, that line is the fix for `SVBONY_USB_MATCH`.
5. **Bench checks V3–V6**: the four pass/fail results, the Ekos FITS **file size**, and the
   `Platform` line from the AstroDMx run's `*_log.txt`. For step 5.5: the `ls -l ~/adp-sequences/`,
   the `sha256sum -c` output and the three dark folders' file listing.
6. **Power bench**: the three outputs of step 6.3 (`wc -l`, unique `throttled` values, the `awk`
   summary line) plus `dragon-preflight`'s `power` line, and whether a heatsink was fitted.
7. **Time**: for test A the `offset_s` and `before:`/`after:` lines; for test B the Shortcut's shown
   result; for test C the `chronyc tracking` and `chronyc sources` output; for test D the `exit=` line.
   Say which of the two Shortcut names your phone actually has if it is not `ADP Time Sync`.
8. **Slew**: the step 8.1 direction result and, for the dry cycle, `cycles.ndjson` (or the cycle
   lines from `console.txt`).
9. **Travel camera** (if it ran): `cam -l`, the `check-camera` output, `calibrate show`,
   `dragon-travel where --json`, and preflight's `travel` line.
10. **Web app B1–B30** (Appendix B): the pass/fail result for each, the `systemctl show` environment
    lines from B2, and any refused/failed JSON response verbatim.
11. **Anything unexpected**: the exact message, the command that produced it and which step you were
    on.

When the session is over: close AstroDMx, KStars and any Konsole sitting in the SSD, then

```sh
bash mac/dragon-shutdown.sh
```

Pass: it prints "Powering off" (it refuses with exit 2 and lists the processes while the SSD still has
open files — close those first). Once the ACT LED goes dark, remove power in the reverse order: E4,
then hub, then Pi.

---

## Appendix A — Phase-2 and pending AliExpress list

Specification source: `README.md` sections 2, 3 and 7 (the travel-camera "Parts list"). No prices or
links here on purpose. Nothing in this list blocks phase 1.

**Phase 2 — clock & GPS (fitted by `provision.sh --clock-gps` after the reboot):**

| Item | Spec / caveat |
|---|---|
| Heatsink or fan case for the Pi 4 | Currently absent: 71–75 °C idle, 77.9 °C during a plate-solve run, firmware flag `0x80000` ("soft temperature limit") — heat, not a power fault. Throttling starts at 80–85 °C. Pass after fitting: `dragon-preflight` `power` PASS after a plate-solve run. Must fit a 4B **Rev 1.1** (`c03111`) and leave the GPIO header and both HDMI/USB edges usable. |
| DS3231 RTC, mini "for Raspberry Pi" module + **CR1220** cell | 5-hole socket, no charging circuit; plugs straight onto physical pins 1, 3, 5, 7, 9 (3.3 V, SDA/GPIO2, SCL/GPIO3, GPIO4 unused, GND), pin marked 3.3V/VCC on physical pin 1 nearest the microSD. **Caveat:** the alternative **ZS-042** breakout uses a CR2032/LIR2032 and has a 200 Ω resistor marked `201` next to the cell holder — if you cannot desolder it, do **not** fit a CR2032; buy the mini CR1220 module instead. Pass: `sudo i2cdetect -y 1` shows `UU` at 0x68 and `/dev/rtc0` exists. |
| G72 G-Mouse USB GNSS dongle | USB 2, ~50 mA; plugged into an **Atolla hub** port; a udev rule names it `/dev/gps0` (u-blox 7, `1546:01a7`, verified 2026-11-17). Mount the puck with open sky, as far as its cable allows from the SSD and the USB 3 cables (USB 3 noise degrades GPS). Pass: `cgps -s` shows a 3D fix and `chronyc sources` lists the `NMEA` refclock. |

**Travel camera (alpha) parts — README section 7 "Parts list (ordering on AliExpress)":**

| Item | Spec / caveat |
|---|---|
| Red 10 mm LED indicator module with resistor, 3.3–5 V, **×5** | One in use, four spares. 3-pin version: `S` → pin 11 (GPIO17), `-` → pin 14 (GND), `+`/VCC → pin 17 (**3.3 V**, never 5 V — pins 1–9 stay free for the DS3231). 2-pin version: `+` → pin 11, `-` → pin 14. Diffuse it (white tape/paper) or angle it away if the markers go too bright. |
| Dupont F-F jumpers, 30 cm | LED/module wiring. |
| 2-pin dupont extension, ~1 m | Runs the LED out to the fixed base. |
| Male pin header strip | For the module end of the jumpers. |
| Spare Pi camera cable, 15-pin 1.0 mm "same side", 1 m | The current ribbon has shallow creases; `check-camera` is the test for whichever ribbon is fitted. Contacts toward the **HDMI ports** on the Pi 4, no sharp folds, clipped to the fixed base so the moving platform cannot tug it. |
| v1.3 camera holder | The alpha camera is a v1.3 / OV5647 module. |
| Mini ball head / tripod, 1/4" | Aiming the camera on the fixed base, 50–80 cm from the markers (the module is focused at roughly 1 m to infinity). |
| Adhesive cable clips | Ribbon and jumper management. |
| *Optional* lens focus tool | Only if the geometry forces the camera closer than ~50 cm and the markers go soft. |
| *Optional* retroreflective tape, matte sticker paper | Marker contrast/anti-glare experiments. |
| *Optional* CSI-to-HDMI extender | Only if the 1 m ribbon proves unreliable (the first suspect when `where` warns "camera or a marker moved: recalibrate"). |
| Pi Zero W plan B: camera cable **22-pin (Zero) to 15-pin (camera)**, 1.0 mm FPC | For driving the travel camera from a Pi Zero W if the Pi 4's single CSI port becomes a constraint. |
| Pi Zero W plan B: **8 GB microSD** | A separate card for the Zero's own OS — do not reuse the Pi 4's card (that one is the SanDisk High Endurance 128 GB U3/V30, and provisioning sizes swap and `rootfs` for it). |

---

## Appendix B — Web app bench pass (B1–B30)

Run this after V1–V22, with the app installed by provision step 20 and the Pi on its hotspot. Every
check can be done from the app screens; the `curl` forms below are the reproducible version for the
log. On the Pi (or from a Mac joined to the hotspot), set up the two helpers once:

```sh
ADP=http://10.42.0.1
adp() { curl -fsS -H "Origin: $ADP" -H 'Content-Type: application/json' "$@"; }
```

Every POST needs the `Origin` header equal to the URL origin (the app rejects cross-site requests),
so use `adp -X POST "$ADP/api/..." -d '{...}'`. `jq` is installed by provision step 4.

B1–B14 are the original pass (2026-11-08); **B15–B19** cover what was added on 2026-11-11: the travel
prompt and auto-stop, Reconnect mount, colour live view, the Last frames preview, and one-tap Start Ekos
plus a hands-off hotspot after a reboot (B15, B16 and the one-tap Start Ekos of B19 were exercised on the Pi
on 2026-11-12/13, B18 and the cold boot of B19 by the owner on 2026-11-12, B17 needs a re-test after the
red-tint fix; see `HANDOFF.md`). **B20–B24** cover the fault recovery added in `51951ef`/`0ffa137`
(2026-11-13): Restart KStars, "STOP not confirmed", the mount "not connected" states, the
sequence-longer-than-travel refusal and the 6-hour tracking limit. They need the new code **installed**
(`provision.sh`); B20–B24 were re-run on **`19258eb`** (2026-11-14; the installed app is **`090f58e`** since
2026-11-19) —
each check below records what the 2026-11-14 session proved and what is still owed. **B25**
(2026-11-15, H12) covers the dead-USB-controller state and status answering while the SSD hangs;
**B26** (2026-11-15) the live-view video stream. **B27** (2026-11-17, phase 2) the GPS site; **B28–B30**
(2026-11-18, night-start) the Tonight checklist on a real night, **Reset mount position** on the real
E4 and the HA-based travel against a stopwatch. B26–B30 are **not yet run**, except the three post-install
checks of the review 2026-11-18 fixes (B26 1a, B29 step 6, B30 step 6: passed on `090f58e`, 2026-11-19).

### B1 — install and launch (iPhone, hotspot)

1. iPhone -> Settings -> Wi-Fi -> join `AstroDragonPi`.
2. Safari -> `http://10.42.0.1` -> Share -> **Add to Home Screen** -> open the icon.
3. Pass: standalone full-screen with the night-red theme, no white flash; the 4-chip status strip
   (clock, CPU temperature, storage, travel) updates within 5 s; Tonight shows the clock card and the
   preflight step. A quick pre-check from the Mac: `curl -sI http://10.42.0.1/ | head -1` -> `200`.

### B2 — unit environment

```sh
systemctl show astrodragonpi-app -p User -p Environment -p ExecStart -p Nice -p CPUQuota -p MemoryMax
journalctl -u astrodragonpi-app -n 40 --no-pager
```

From the app press **Start Ekos** and **Start PHD2**; both windows must appear in VNC and be owned by
`astronaut` (`pgrep -a kstars; pgrep -a phd2`). Pass: the unit has `DISPLAY=:0`,
`XDG_RUNTIME_DIR=/run/user/1000` and `DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus`; the app
log's `launched … (DISPLAY=:0, XAUTHORITY=/tmp/xauth_…)` names the live session's file (SDDM writes a
new one per login; the app reads it from `systemctl --user show-environment`); no `cannot bind` line.
`CPUQuota` is the 200 % quota (was 50 %) and `MemoryMax` prints unset/`infinity`: the unit
deliberately has no memory limit (this kernel boots with `cgroup_disable=memory`, so the old
`MemoryMax=300M` was never enforced).

### B3 — Ekos start via D-Bus

App: Tonight -> **Start Ekos**. Curl equivalent:

```sh
adp -X POST "$ADP/api/ekos/start" -d '{}' | jq .
```

Pass: `{kstars:true, ekos:true, mount:true, camera:true}` (or the equivalent app state), profile
`ADP Platform`, `LX200 OnStep` and `SVBONY CCD SV705C` connected; time and site were pushed
(`indi_getprop -1 'LX200 OnStep.TIME_UTC'` is not empty) so pulse guides are accepted (B7).

### B4 — PHD2 start, loop, guide

App: More -> **Guide** -> Start, Connect, Loop, Guide. Curl equivalent:

```sh
adp -X POST "$ADP/api/phd2/start" -d '{}'
adp -X POST "$ADP/api/phd2/guide" -d '{}'
curl -fsS "$ADP/api/status" | jq .phd2
```

Pass: `state` is `Guiding` (or `Looping` before Guide), `rms_ra_arcsec` updates, and
`journalctl -u astrodragonpi-app` shows `GuideStep`/`StarLost` events; the app's Guide screen shows
the same RMS.

### B5 — Ekos sequence (D-Bus)

First save a template `.esq` once in Ekos (the quick form needs it). App: Image -> a saved sequence
or Quick sequence -> Start; then Stop. Curl equivalent:

```sh
curl -fsS "$ADP/api/ekos/sequences" | jq .
adp -X POST "$ADP/api/ekos/sequence" -d '{"file":"/home/astronaut/adp-sequences/M57.esq"}'
adp -X POST "$ADP/api/ekos/sequence/stop" -d '{}'
```

Pass: frames land in the Ekos capture directory configured in Ekos (`ekos/` on the SSD, or the
buffer), the app advances frame n/N with the current exposure, and Stop ends the sequence cleanly.

### B6 — live view and focus

App: Focus -> **Start**, tap a star, change exposure/gain/offset, then Stop. Curl equivalent:

```sh
adp -X POST "$ADP/api/liveview/start" \
  -d '{"exposure_s":0.5,"gain":260,"offset":10,"roi":{"cx":1928,"cy":1090,"size":512}}'
curl -fsS -D /tmp/lv.h "$ADP/api/liveview/frame?after=0" -o /tmp/lv.jpg
grep -i '^x-' /tmp/lv.h; file /tmp/lv.jpg
adp -X POST "$ADP/api/liveview/stop" -d '{}'
```

Pass (**amended 2026-11-08 after the bench measurement**): ≥ 0.5 fps at 512×512 and 0.5 s. The INDI
single-exposure path limits the rate: measured direct on the Pi with the SV705C, 512×512 at 0.5 s is
1.57 s/frame (0.64 fps) and at 0.01 s is 1.16 s/frame (≈ 1.1 s fixed driver/readout overhead); full
frame at 0.5 s is 2.2–2.5 s/frame. Through the app the achieved rate was ≈ 0.6 fps (interval
≈ 1.6–1.7 s). Headers `X-Seq`, `X-HFR-Px`, `X-FWHM-Arcsec`, `X-Peak-ADU`, `X-Saturated`,
`X-Exposure-S` are present and the JPEG is red-mapped; then a normal Ekos capture is full-frame again
(settings restored) and the camera ends `Idle`/`Ok`. Note whether `CCD_FRAME` and `CCD_BINNING` were
accepted by `indi_svbony_ccd` or the software-binning fallback was used (B6 in spec 09).

### B7 — nudges, STOP and the heartbeat

App: More -> **Mount** -> Arm nudge -> W/E hold and the 15″/1′/5′ steps. Curl equivalent:

```sh
adp -X POST "$ADP/api/mount/arm" -d '{"armed":true}'
adp -X POST "$ADP/api/mount/hold" -d '{"dir":"west","state":"on"}'    # repeat every 1 s
adp -X POST "$ADP/api/mount/hold" -d '{"dir":"west","state":"off"}'
adp -X POST "$ADP/api/mount/step" -d '{"dir":"west","arcsec":60}'
adp -X POST "$ADP/api/stop" -d '{}'
```

Pass: measured RA change within ±20 % of the commanded 15″/1′; the **≈5′** button reports the measured
move (`measured_arcsec`, e.g. "moved 3.5′") rather than a fixed 5′; `POST /api/stop` reads back
`MOTION_WEST=Off` and `MOTION_EAST=Off` in under 1 s; dropping the hold heartbeat stops the press in
under 2 s; nudge is refused while PHD2 guides.

**Amended 2026-11-08 and 2026-11-12 after the bench runs:** 15″/1′ pulses measure exactly (±15.0″,
±60.0″). The 5′ press is closed-loop (predictive stop + settle) and reports the settled move; on this
rig a 300″ command measured **+210″ and −210″** (70 % of the command, in both directions — the OnStep
driver serves RA ~1 s stale in ~15-100″ steps, so the press stops early and its coarse readback bounds
the accuracy). The button is therefore labelled **≈5′** and the result card prints the measured move.
A west nudge at the under-pole limit is refused with 409 `mount_error` ("Under Pole Limit Exceeded");
recover with an east nudge (`step`/hold), tap **Start Ekos** to turn tracking back on, and re-arm — the
run ends `TRACK_ON=On`, `Error=None`, both `MOTION_*` Off (they read that way when no move is in
flight). Note the parked platform sits close to the limit, so tracking alone trips it within about a
minute: check the error before judging it.

### B8 — slew loop end to end

App: Align -> **Slew (fast)** -> confirm -> **Run cycle** (repeat). Curl equivalent:

```sh
adp -X POST "$ADP/api/jobs" -d '{"kind":"slew","params":{"watch_dir":"/Volumes/DragonSSD/Astrophotography/<date>/<object>","label":"bench","hint_ra":5.2917,"hint_dec":45.943}}'
adp -X POST "$ADP/api/jobs/<id>/input" -d '{"action":"cycle"}'
curl -fsS "$ADP/api/jobs/<id>" | jq .
```

Pass: A frames -> slewing (STOP large) -> settle -> B frames -> result card with the mm move and the
toolkit advice verbatim; the app history matches `cycles.ndjson`; STOP or Ctrl-C during the slew
leaves both motion elements Off.

### B9 — clock sync from the phone

```sh
sudo date -u -s '2020-01-01'                  # on the Pi: break the clock first
```

App: Tonight -> **Set Pi clock from this phone**, then re-run preflight. Curl equivalent from the
Mac (the Pi's `date` is wrong, so take the epoch from the Mac):

```sh
EPOCH_MS=$(( $(date +%s) * 1000 ))
adp -X POST "$ADP/api/clock" -d "{\"epoch_ms\":$EPOCH_MS}"
adp -X POST "$ADP/api/preflight" -d '{}'
```

Pass: the response shows `before`, `after` and an offset within 2 s; preflight `clock` is PASS; the
app unlocks alignment, motion, live view and imaging only after that.

### B10 — shutdown check and refusal

On the Pi open a Konsole and `cd /Volumes/DragonSSD/Astrophotography` (an open file on the SSD).
App: More -> **End** -> **Check SSD in use**, then **Shut down Pi**. Curl equivalent:

```sh
curl -fsS "$ADP/api/shutdown/check" | jq .
adp -X POST "$ADP/api/shutdown" -d '{"confirm":true}'
```

Pass: `check` lists the holder (pid/command); the shutdown POST is refused with 409 and the same
list; after closing the Konsole it powers off cleanly; on the Mac `diskutil verifyVolume
/Volumes/DragonSSD` reports OK after reattaching.

### B11 — thermal and CPU under the app

Run KStars + PHD2 looping + live view with the phone screen on for 10 minutes, then record:

```sh
vcgencmd measure_temp; vcgencmd get_throttled
top -b -n1 -o %CPU | head -15
curl -fsS "$ADP/api/status" | jq '.cpu,.storage,.travel'
```

Pass: temperature/throttle history recorded; the app process is under 10 % CPU (with the heatsink);
alerts appear at ≥ 78 °C and on new throttle bits, and nothing is refused for temperature.

### B12 — reconnect (phone / network)

Lock and unlock the phone, then walk out of Wi-Fi range for 30 s and come back. Check:

```sh
journalctl -u astrodragonpi-app --since '-2 min' --no-pager
curl -fsS "$ADP/api/status" | jq '.locks,.mount.motion'
```

Pass: the SSE stream resumes and the strip updates without a reload; no motion element is stuck
`On`; no job is left running after a dropped connection.

### B13 — Ekos MCP setup, tokens and Sync Ekos

Ekos -> Options -> MCP, in order: keep the existing full token; untick every control tool except
`mount_sync`; leave **Read-only mode** off; copy both tokens into
`~/.config/astrodragonpi/ekos-mcp.json` (0600, `{"read_only_token":"…","full_token":"…"}`).

```sh
TOKEN=$(jq -r .full_token ~/.config/astrodragonpi/ekos-mcp.json)
curl -fsS -X POST http://127.0.0.1:8765/mcp -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | jq -r '.result.tools[].name'
```

Pass: `tools/list` shows the seven read tools plus `mount_sync` only; the read-only token works for
reads and is refused for `mount_sync`; more than 60 calls on one connection work (or the client's
one-connection-per-call design dodges the limit); a Where am I solve -> **Sync Ekos** moves
`mount_coords` and INDI `EQUATORIAL_EOD_COORD` to within 0.1° of the solve (a `{"success":true}`
with unchanged coordinates is a FAIL, R5); after the sync PHD2 pulse guides and INDI W/E still work
(R6).

### B14 — Where am I?

App: Align/Focus/Mount -> **Where am I?** -> **Again** -> **Sync Ekos** / **Use as alignment
hint**. Curl equivalent:

```sh
adp -X POST "$ADP/api/jobs" -d '{"kind":"whereami","params":{"hint":"auto","frame":"auto"}}'
curl -fsS "$ADP/api/jobs/<id>" | jq '.state,.result'
```

Pass: hinted solve ≤ 3 s after the capture (also record tap-to-answer, O7); a wrong first hint falls
through the 10° ladder and the attempts list names each source; a fresh `dragon-capture` frame and
an Ekos frame during a running sequence are reused (never KStars's `/tmp/mcp_cache_*.fits`); live
view pauses and resumes when Where am I borrows the camera; the blind confirm is shown; camera,
solver and motion locks behave as section 4.4. Repeat cool (heatsink) and hot.

### B15 — travel prompt and auto-stop (F6)

The prompt opens at **5 minutes left** and the stop fires at zero, so the bench run moves the stored
start time back instead of waiting an hour. Set up first: clock set, platform at START, an Ekos
sequence running (B5), guiding if you like.

```sh
# On the Pi, as astronaut. Stop the app, age the travel record by 67 min, start it again.
sudo systemctl stop astrodragonpi-app
cp ~/.local/state/astrodragonpi-app/state.json /tmp/state.json.bak
jq '.travel.reset_boottime_s -= 4020' /tmp/state.json.bak > ~/.local/state/astrodragonpi-app/state.json
sudo systemctl start astrodragonpi-app
sleep 10
curl -fsS "$ADP/api/status" | jq .travel
```

Pass (prompt): within one status tick `travel.left_min` is about 4 and `travel.prompt` is non-null
with `answered:false`; the app shows the sheet **"Travel ends in m:ss. Keep imaging past the end?"**
under STOP on every screen with **Keep going** / **Stop now**, the countdown follows server time, and
the phone screen does not sleep.

Then choose one of the two paths:

1. **Keep going:** `adp -X POST "$ADP/api/travel/continue" -d '{"confirm":true}'` (or the button).
   Pass: `prompt.answered:true` with `answered_at`; at zero the sequence keeps running, only the
   usual alert appears, and a second call is still 200 (idempotent). A call with `{}` must be 400
   `confirm_required`; with no prompt open, 409 `no_prompt`.
2. **No answer:** leave it. Pass: at the deadline the app's own stop hooks run once — the Ekos
   sequence stops (progress stops advancing, `Capture` goes idle) and PHD2 stops if it was guiding —
   `travel.auto_stopped_at` is set, `travel.auto_stopped` lists each hook with `stopped` and `detail`,
   an error alert `travel_end` arrives ("Stopped at end of travel: …; … Rewind the platform, then tap
   Platform is at START."), and the app shows the card **"Stopped at end of travel"** until **OK**.
   Tracking stays On and both `MOTION_*` read Off (STOP remains the only motion control). Tapping
   STOP at the same moment must not produce an error card.

Finish either path with **Platform is at START** (`POST /api/travel/reset`), which clears the prompt
and the auto-stop record. Restore `/tmp/state.json.bak` only if you want the clock-exact record back.
Pass: the next block starts with a fresh 71 min and no prompt.

### B16 — Reconnect mount after the E4 drops (F7, also the B12 acceptance)

With the mount connected and tracking (B3), pull the E4's USB cable (or cut its 12 V and plug it
back) and wait for it to re-enumerate:

```sh
find /dev -maxdepth 1 -name 'ttyUSB*'; ls -l /dev/onstep
curl -fsS "$ADP/api/mount" | jq '{reachable,pulse_ready,tracking,mount_error,motion}'
adp -X POST "$ADP/api/mount/reconnect" -d '{}' | jq .
adp -X POST "$ADP/api/mount/arm" -d '{"armed":true}'
adp -X POST "$ADP/api/mount/step" -d '{"dir":"east","arcsec":60}'
```

Pass:

- **one tap**, about 2 s (up to 20 s): the app disables the button and shows "Reconnecting…".
- 200 with `{"device":"LX200 OnStep", "pulse_ready":true, "tracking":"On", "mount_error":null,
  "phd2":null, "detail":"mount reconnected"}` (or the "… but Ekos has not pushed time and site: tap
  Start Ekos again" detail after a full 12 V power cycle; then tap **Start Ekos** and re-check).
- `/dev/onstep` points at the new `ttyUSB` (the driver reopened the udev symlink); the mount answers
  again and a 1′ step measures about ±60″.
- nothing is stuck: `motion.west`/`motion.east` both Off, `tracking` On, no job left running; a
  second step works without a VNC reconnect.
- with PHD2 guiding the call is refused (409 `phd2_guiding`); during a hold press, 409
  `motion_busy`; the app shows the server's message verbatim.

### B17 — colour live view (item 11)

App: Focus -> **Start**, then toggle **Night red** / **Colour**. Curl equivalent:

```sh
adp -X POST "$ADP/api/liveview/start" -d '{"exposure_s":0.5,"gain":260,"offset":10,"color":true}'
curl -fsS -D /tmp/lv_c.h "$ADP/api/liveview/frame?after=0" -o /tmp/lv_c.jpg
grep -i '^x-color' /tmp/lv_c.h; curl -fsS "$ADP/api/status" | jq .liveview.color
adp -X POST "$ADP/api/liveview/settings" -d '{"color":"yes"}'    # must be refused
adp -X POST "$ADP/api/liveview/stop" -d '{}'
```

Pass: the frame is a white-balanced colour JPEG (not the red palette), `X-Color: 1`,
`liveview.color:true` in `/api/status`, and the metadata carries `"color":true` plus
`white_balance` with three per-channel scales. `"color":"yes"` is 400 `bad_request` "color must be
true or false". HFR and star finding are unchanged (they always use the grey frame). Stopping and
starting again **resets to Night red** (`X-Color: 0`) unless Colour is chosen again, and a normal
Ekos capture afterwards is still full-frame and unmodified.

### B18 — Last frames preview (item 12)

App: Image -> **Last frames**. Curl equivalent:

```sh
curl -fsS "$ADP/api/preview/frames?limit=10" | jq '.frames[0], .roots'
P=$(curl -fsS "$ADP/api/preview/frames?limit=1" | jq -r '.frames[0].path')
Q=$(python3 -c 'import sys,urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$P")
curl -fsS -D /tmp/pv.h "$ADP/api/preview/frame?path=$Q&color=1" -o /tmp/pv.jpg
grep -i '^x-' /tmp/pv.h; file /tmp/pv.jpg
curl -fsS -D /tmp/pv2.h "$ADP/api/preview/frame?path=$Q&color=1" -o /tmp/pv2.jpg
grep -i '^x-preview-cache' /tmp/pv2.h
```

Pass: the list is newest first, mixes Ekos and AstroDMx/`dragon-capture` frames under the capture
roots and skips `r_*`/`._*`; tapping a row shows a JPEG of that frame (a full 3856x2180 frame comes
back binned 8x, about 482x272) with the `X-Frame-Name/Object/Exposure/Gain/Date-Obs/Type/Size`,
`X-Preview-Color`, `X-Preview-Ms` and `X-Preview-Cache` headers; the second request reports
`X-Preview-Cache: 1`; the **Night red** / **Colour** toggle changes the preview and the frame itself
is unchanged on disk. A path outside the capture roots is 400 `bad_path`, a missing file 404
`not_found`. During a sequence the list refreshes by itself when a new frame lands, at most every
10 s. Live view and a sequence are never disturbed (the preview takes no camera lock).

### B19 — one-tap Start Ekos and a hands-off hotspot after a reboot (F17, F2)

Reboot with the phone off and nothing typing on the Pi:

```sh
ssh astronaut@astrodragonpi.local 'sudo reboot'    # from the Mac, Ethernet
# after ~1 min, on the phone: join AstroDragonPi, open http://10.42.0.1
curl -fsS "$ADP/api/status" | jq .ekos
```

Pass: the hotspot comes up on `wlan0` with nothing touched and the app answers on `10.42.0.1`
(`journalctl -u astrodragonpi-app` may show the one `bind retry: now listening` line); **one tap** of
Start Ekos after this boot returns 200 with the mount and camera connected — no `profile_missing`
409, even though KStars loads its profile list a few seconds late (the retry is inside the launch
budget, and a still-empty list at the deadline would be 503 `kstars_unavailable` "KStars is still
loading its profiles: tap Start Ekos again"). Then run one Where am I (B14) and record the timing:
with `CPUQuota=200%` the app's solve should be within 20 % of a direct run (1.6 s measured), and
`cat /sys/fs/cgroup/system.slice/astrodragonpi-app.service/cpu.stat` should not gain
`nr_throttled` periods during it (F3 acceptance).

### B20 — Restart KStars after the camera or the E4 loses USB (H5)

Run with Ekos started (B3) and a sequence idle. Pull the SV705C's USB cable (or the E4's), plug it back,
and wait for it to re-enumerate. Then:

```sh
curl -fsS "$ADP/api/status" | jq '{ekos, mount: .mount.reachable}'
adp -X POST "$ADP/api/ekos/restart" -d '{}'                    # must be 400 confirm_required
adp -X POST "$ADP/api/ekos/restart" -d '{"confirm":true}' | jq '{restarted, stopped, mount, camera}'
pgrep -a kstars; pgrep -a indiserver                           # new PIDs
```

Pass: without `confirm` the call is refused. With it, one tap (app: **Restart KStars** under the Ekos &
PHD2 card, behind a confirm; the button says "Restarting KStars…" for about a minute and Start/Stop are
locked) returns 200 with `restarted:true`, a `stopped` object, and **new** KStars and indiserver PIDs;
mount and camera are connected afterwards, and the next sequence writes its first frame (20 of 20
captures after a fresh start on 2026-11-13). Refusals: 409 `sequence_running` / `phd2_guiding` with a
running sequence or guiding (the phone offers **Restart anyway** / **Cancel**; `force` overrides only
those two); 409 `motion_busy` during a hold or step and 409 `camera_busy` during live view or a
`dragon-capture` job (never overridden); 409 `kstars_foreign` when KStars was started in VNC.
The button also appears next to an `indi_hung` or `sequence_no_frame` alert and next to a Start Ekos
error ending "tap Restart KStars".

Status: **pass on the installed app, 2026-11-14 04:51 UTC** (`19258eb`): after the owner pulled the E4's
USB and the `indi_hung` alert was up, `POST /api/ekos/restart` returned 200 in 17.2 s, the mount was
reachable and tracking on the next poll (OnStep `Tracking`, `Error=None`, port `/dev/onstep`). Earlier
scratch-copy runs: 200 in 17.1 s (2026-11-13) and 15.9 s (H11 cure, that day). **Still owed:** the phone
button and the refusal paths. The camera-USB trigger was not used — the E4 USB pull was.

### B21 — STOP not confirmed with INDI stopped (H3)

Mount connected and tracking. Stop INDI under the app (as `astronaut`: `pkill -STOP indiserver` hangs it
for this test, `pkill -CONT indiserver` releases it; or stop Ekos), then tap **STOP**:

```sh
adp -X POST "$ADP/api/stop" -d '{}' | jq .
curl -fsS "$ADP/api/alerts?limit=5" | jq .
```

Pass: the answer is 200 with `"confirmed": false`, `motion: {"west": null, "east": null}` and a `detail`
that starts "STOP was sent but the mount did not confirm it". The phone shows the red box "STOP not
confirmed: the mount did not answer. If the platform is still moving, switch off the E4 power." on every
screen until a later STOP is confirmed or **Dismiss** is tapped. Within about 15–25 s of a silent INDI
server one error alert `indi_hung` arrives ("INDI is not answering: tap Restart KStars") and
`status.mount.detail` says the same. With INDI healthy, STOP returns `"confirmed": true`,
`"detail": null` and both motion values `"Off"`.

Status: **partly exercised on the Pi 2026-11-13 from a scratch copy:** STOP with the mount driver
disconnected gave `confirmed:false`, null motion and the plain-words detail. The `indi_hung` alert and
the "Tap Restart KStars" wording are **verified on the installed app 2026-11-14** (23 s after the E4's
USB was pulled; see B20). **Still owed:** a really hung or stopped INDI server, the confirmed-true case on
the installed app, and the phone box.

### B22 — mount "not connected" with the E4 unpowered, and the Reconnect message (H2, H4)

Cut the E4's 12 V and pull its USB (or only the USB), so `/dev/onstep` disappears:

```sh
ls -l /dev/onstep                                          # missing
curl -fsS "$ADP/api/mount" | jq '{reachable,tracking,ra_h,dec_deg,motion,detail}'
adp -X POST "$ADP/api/mount/reconnect" -d '{}' | jq .
```

Pass: `reachable:false`; `ra_h`, `dec_deg`, `tracking` and both motion values are `null` (not the last
values seen; before 2026-11-13 the app showed the dead mount as tracking for 20 minutes); `detail` is
"mount driver is not connected: tap Reconnect mount". The Mount, Tonight and Align screens say **Mount not
connected** with that reason, and Image shows "Mount not connected: frames will trail" if a sequence or
guiding runs. Reconnect mount answers **503 `reconnect_failed`** "the E4 is not on USB (/dev/onstep is
missing): check its 12 V power and the USB cable, then tap Reconnect mount again" at once (no 20 s
wait). After the E4 is back, Reconnect mount returns 200 ("mount reconnected", or "... Ekos has not pushed
time and site: tap Start Ekos again"; then Start Ekos turns tracking on). Also try Reconnect with the
driver already disconnected (E4 present): 200, no refusal.

Status: **pass on the installed app, 2026-11-14 04:50 UTC** (`19258eb`): the owner pulled the E4's USB;
`GET /api/mount` showed `reachable:false` with RA, Dec, tracking and motion `null` and the reason in
`detail`; `POST /api/mount/reconnect` answered **503 `reconnect_failed`** "the E4 is not on USB
(/dev/onstep is missing): check its 12 V power and the USB cable, then tap Reconnect mount again" in 4 ms
(no 20 s wait). After the replug but while INDI was still deaf, Reconnect answered **503 `indi_hung`**
"INDI is not answering: tap Restart KStars". Earlier (2026-11-13, scratch copy): the disconnected-driver
case gave `reachable:false` with "mount driver is not connected: tap Reconnect mount", and Reconnect gave
200 "mount reconnected". **Still owed:** the phone screens.

### B23 — a Light sequence with unmet preconditions is refused (N2; amended 2026-11-18)

Platform at START with the travel reset (B15 explains how to age the record), or any time travel is
known:

```sh
curl -fsS "$ADP/api/status" | jq .travel.left_min
adp -X POST "$ADP/api/ekos/sequence" -d '{"quick":{"target":"b23","exposure_s":60,"count":100,"gain":260,"offset":10}}'
adp -X POST "$ADP/api/ekos/sequence" -d '{"quick":{"target":"b23","exposure_s":60,"count":100,"gain":260,"offset":10},"accept_warnings":true}'
```

Pass: the first call is 409 **`preconditions`**; `error.detail.items` names every unmet condition
(`exceeds_travel` carries "the sequence needs about 105.3 min but the platform has about 71 min of
travel left") with `severity` `warn`/`info`, and `error.detail` also carries `estimate_min`/`left_min`.
In the app the Image screen shows "about N min · M min of travel left" beside the form and, after the
refusal, the item list with **Start anyway** and **Cancel**; Cancel starts nothing, Start anyway
re-sends the same body with `"accept_warnings": true`. The second call above starts it (stop it with
`adp -X POST "$ADP/api/ekos/sequence/stop" -d '{}'`); info-only items (no guiding / no alignment
tonight) come back in its 200 as `notes` and never refuse. A Dark/flat/bias-only sequence skips the
mount, travel, position and guiding checks, so it is never refused for travel; with an unknown or stale
travel the check does not fire. The quick form is checked **before** the `.esq` is written, so a refused
call leaves no file; a started one writes `quick-b23-*.esq` into `~/adp-sequences/quick/` (H8, fixed
2026-11-14: the newest 10 are kept and the files never appear in the Saved list), delete it afterwards anyway.

Status: **server side exercised on the Pi 2026-11-13 from a scratch copy** on the older travel-only
refusal (60 s x 100 with 71 min left → 409 with both numbers). **Rewritten 2026-11-18 for the
`preconditions` list** (server unit/mock tests and the UI e2e cover each code, the `accept_warnings`
override and the calibration exemption; `accept_warnings` replaced the old single-purpose travel
override). **Still owed:** the phone's Start anyway / Cancel sheet on the installed app.

### B24 — tracking still On after more than 6 hours (H10 acceptance)

Run only **after** the E4 has been reflashed with `AXIS1_LIMIT_MAX 360` (and the new `Config.h` sha256 is
in `toolkit/platform_controller/HISTORY.md`). Power the E4, Start Ekos, and leave the rig tracking
(a sequence is not needed). Sample every 10 minutes for at least 7 hours:

```sh
while true; do date -u +%FT%TZ; curl -fsS "$ADP/api/mount" | jq -c '{tracking,reachable,ra_h,detail}'; sleep 600; done | tee ~/b24.log
```

Pass: `tracking` is still `"On"` and `reachable` true in every sample past the 6 h mark (before the reflash it
stopped at about 5.9 h with OnStep `Error=Under Pole Limit Exceeded`), the RA keeps advancing, and
OnStep's own error stays None. Record the first time `tracking` is not On, if any. With `19258eb` a drop also
raises the error alert `tracking_lost` and `status.mount.error` shows OnStep's error; check `/api/alerts` too,
and keep the log as the evidence.

Status: **pass, 2026-11-13/14** (`19258eb` was installed the next morning). `AXIS1_LIMIT_MAX 360` was
flashed at about 19:00 UTC on 2026-11-13 (`Config.h` sha256 `f885ee9a…5699c73`, in `HISTORY.md`); **719 of
719 samples** (every ~30 s, 19:07:14 to 01:35:58 UTC, 6 h 29 min) showed OnStep `Tracking`, `tracking: true`
and `error: null`, with no app alert — the old firmware failed the same test at about 5.9 h. H10 is fixed on
the bench. The `tracking_lost` alert itself was proved separately on the installed app on 2026-11-14
(04:45 UTC; tracking switched off outside the app, error alert 2 s later).

### B25 — every USB device gone: the reboot message, and status answers while the SSD is hung (H12)

On 2026-11-15 the Pi's USB controller died (`xhci_hcd … HC died`): every USB device left the bus, the app
said "tap Restart KStars", and `/api/status` stalled for minutes. The fix (not yet installed when this was
written) adds `status.usb`, the `usb_dead` error alert, the reboot wording and a `usb` preflight line, and
moves the SSD probes off the status path. **Never crash the controller on purpose.** Run the parts in order;
(a)–(c) touch no hardware.

(a) **Preflight `usb` line on the real tree and on fakes** (no sudo):

```sh
dragon-preflight --only usb; echo "exit=$?"
journalctl -k -b 0 -q -n 1 >/dev/null 2>&1 && echo "kernel log readable" || echo "kernel log NOT readable"
mkdir -p /tmp/b25/usb && cd /tmp/b25/usb && mkdir -p usb1 usb2 1-0:1.0 2-0:1.0 && cd ~
printf 'xhci_hcd 0000:01:00.0: HC died; cleaning up\n' > /tmp/b25/klog
ADP_USB_SYSFS=/tmp/b25/usb ADP_USB_KERNEL_LOG=/tmp/b25/klog dragon-preflight --only usb; echo "exit=$?"
ADP_USB_SYSFS=/tmp/b25/usb ADP_USB_KERNEL_LOG=/dev/null dragon-preflight --only usb; echo "exit=$?"
```

Pass: the real tree gives `PASS  usb: N USB devices on 2 root hubs, …` with exit 0 (record N and whether the
kernel log is readable as `astronaut`; a healthy Pi 4 should list the VL805 hub `1-1` even with nothing
plugged in — record what `ls /sys/bus/usb/devices` shows with only the root ports empty, if you can). The
fake dead tree with `HC died` gives `FAIL  usb: the USB controller died this boot …` and exit 1; with an
empty log it gives `WARN  usb: no USB device besides the 2 root hubs …` and exit 0.

(b) **The app's reaction, on a scratch copy** (port 8081, fake sysfs; the installed app keeps running):

```sh
mkdir -p /tmp/b25/healthy && cd /tmp/b25/healthy && mkdir -p usb1 usb2 1-1 2-2 2-2.1 && cd ~
cp -r /tmp/b25/healthy /tmp/b25/live
ADP_APP_PORT=8081 ADP_APP_BIND=127.0.0.1 ADP_APP_STATE=/tmp/b25/state ADP_USB_SYSFS=/tmp/b25/live \
  ADP_INDI_PORT=1 ADP_APP_FEATURES=adp_ekos \
  uv run --offline --no-project --python 3.14 --managed-python /usr/local/share/astrodragonpi/adp_app.py &
sleep 8; curl -fsS http://127.0.0.1:8081/api/status | jq -c .usb
rm -rf /tmp/b25/live/1-1 /tmp/b25/live/2-2 /tmp/b25/live/2-2.1; sleep 12
curl -fsS http://127.0.0.1:8081/api/status | jq -c '{usb, mount: .mount.detail}'
curl -fsS http://127.0.0.1:8081/api/alerts | jq -c '.alerts[] | select(.kind=="usb_dead")'
curl -sS -H 'Origin: http://127.0.0.1:8081' -H 'Content-Type: application/json' -X POST \
  http://127.0.0.1:8081/api/ekos/restart -d '{"confirm":true}' | jq -c .error
kill %1
```

Pass: first `{"devices":3,"root_hubs":2,"dead":false,…}`; after the removal `dead: true`, `devices: 0`,
`mount.detail` "every USB device is gone (the Pi's USB controller stopped): reboot the Pi", exactly one
`usb_dead` alert ("Every USB device has dropped off the Pi …"), and Restart KStars answers `usb_dead`
("… cannot bring the cameras and the mount back; reboot the Pi"; it needs the Pi clock set this boot,
else it answers `clock_not_set`). `ADP_INDI_PORT=1` keeps the scratch copy away from the real INDI server
(no MOTION Off from it). The scratch copy listens on 127.0.0.1 only; to see the phone screens bind
`ADP_APP_BIND=10.42.0.1` instead and open `http://10.42.0.1:8081`, or rely on the UI test.

(c) **Status while the SSD is gone** (installed app, no sequence running): unplug the SSD (or have it
absent), then

```sh
for i in 1 2 3 4 5; do /usr/bin/time -f '%e s' curl -fsS -o /dev/null "$ADP/api/status"; sleep 2; done
curl -fsS "$ADP/api/status" | jq -c .storage
```

Pass: every request answers in well under 1 s (before the fix each access to the automount point could
wait out its 10 s device timeout), and `storage` reports the SD buffer with `stale: false`. If you can hang
the SSD without risk (you usually cannot), `stale` must turn true within about 5 s and the chip must read
**disk?** while `/api/status` keeps answering.

(d) **Optional, owner only, sudo, SSD unplugged first, no sequence running** — the closest safe copy of
the crash: deauthorising a root hub disconnects everything under it but keeps the hub itself, which is the
state the crash left [INFERENCE: not tried on this Pi]:

```sh
echo 0 | sudo tee /sys/bus/usb/devices/usb1/authorized /sys/bus/usb/devices/usb2/authorized
sleep 15; ls /sys/bus/usb/devices; curl -fsS "$ADP/api/status" | jq -c .usb
echo 1 | sudo tee /sys/bus/usb/devices/usb1/authorized /sys/bus/usb/devices/usb2/authorized
```

Pass: only `usb1`, `usb2` and their `N-0:1.0` interfaces are left, the phone shows the red **USB stopped:
reboot the Pi** box on every screen with **Shut down the Pi** and no Restart KStars or Reconnect mount, and
after re-authorising the devices come back and the box goes away by itself. If the devices do not come
back, reboot.

Status: **not yet run.** Unit tests (`tests/pi/test_adp_app_usb.py`, `test_tools_t1_t3.py`) and the UI test
(`run_usb_dead_checks`) pass on the Mac; nothing here has been exercised on the Pi.

### B26 — live view on the camera's video stream (added 2026-11-15)

The live view uses the SV705C's own video stream (`CCD_VIDEO_STREAM`) when the driver offers it: an
unbinned stream of the ROI (~4 fps at 0.1 s) and a full-frame stream binned 2×2 at the camera for the
overview (~3 fps), with single exposures as the fallback. Design and measurements:
`docs/design/liveview-stream-2026-11-15.md`; code: `pi/liveview.py`, `pi/adp_liveview_api.py`.
**Not yet run** — this is the bench acceptance for that design (Part 3). Run it from a scratch copy
first, then again after the owner's `provision.sh`. Never leave the camera streaming or binned: every
step below ends by checking `CCD_VIDEO_STREAM` Off, `CCD_BINNING` 1×1 and both frames full.

```sh
# Mac -> Pi (deploy is safe for an agent; the install is not)
rsync -a --delete --exclude '._*' pi/ astronaut@astrodragonpi.local:astrodragonpi/
# the camera's own state, any time (the app's live view must be stopped)
ssh astronaut@astrodragonpi.local \
  "indi_getprop -m 'SVBONY CCD SV705C' | grep -E 'CCD_(BINNING|FRAME|VIDEO_STREAM|STREAM_FRAME)|STREAMING_EXPOSURE|LIMITS|STREAM_FULL_DEPTH'"
```

1. **Rate.** Region 512 px, 0.1 s: at least 3 frames a second for 60 s, `capture: "stream"` in
   `status.liveview` and in the SSE `liveview` frames. Region 512 px, 0.5 s: about 2 a second.
   Overview 0.1 s: at least 2.5 frames a second, JPEG 482 × 272, and a tap in the overview still
   selects the right region (the `overview` metadata and the ROI must map as before).
2. **Stop.** After **Stop live view**, from both views: `CCD_VIDEO_STREAM` Off, `CCD_BINNING` 1×1,
   `CCD_FRAME` and `CCD_STREAM_FRAME` full frame (3856 × 2180), `LIMITS` and `STREAM_FULL_DEPTH`
   back to their earlier values, `POST /api/liveview/stop` → `camera_free: true`, no alert.
3. **Kill.** `kill -TERM` the worker mid-stream, once in each view (find it with
   `pgrep -af liveview.py`): same end state as (2), and the app's job line says `cancelled`.
1a. **Overview → tap → region, and the overview's own rate (review 2026-11-18 F3/F4).** Start in the
   overview, tap a star: the region must report `capture: "stream"`, `roi_mode: "hardware"` (no
   "does not accept a hardware ROI"); 5 switches each way, all streaming. Overview at the app's
   2 fps with 0.5 s: `interval_ms` about 500, not ~950 (`LIMITS_PREVIEW_FPS` reads 3). Fresh starts
   and switch-backs must give the same rate.
4. **Sequence afterwards.** A 5 s × 3 quick sequence right after an overview stream session gives
   three full-frame 16.8 MB frames (not 1928 × 1090): `grep NAXIS1` on the newest `.fits`, or the
   Ekos frame counter and file sizes.
5. **Cycles, depths and view switches.** Twenty start/stop cycles, alternating views: no
   `error -71`, no `HC died` (`journalctl -k --since … | grep -E 'error -71|HC died'`),
   `dragon-preflight --only usb` PASS. **The 16-bit half:** `ADP_LIVEVIEW_STREAM_16BIT=1` must reach
   the *worker*, which inherits the app unit's environment, so give the unit a drop-in and restart
   it: `sudo systemctl edit astrodragonpi-app` → an `[Service]` section with
   `Environment=ADP_LIVEVIEW_STREAM_16BIT=1`, then `sudo systemctl restart astrodragonpi-app`
   (`systemctl edit` opens `$EDITOR` and writes
   `/etc/systemd/system/astrodragonpi-app.service.d/override.conf`), and repeat the twenty cycles
   (the Focus screen shows no **8-bit** tag). Remove it afterwards with
   `sudo systemctl revert astrodragonpi-app` — `revert` deletes every drop-in for the unit — plus
   `sudo systemctl restart astrodragonpi-app`. `provision.sh` step 20 writes only
   `/etc/systemd/system/astrodragonpi-app.service` and restarts the service; it never touches the
   `.service.d/` drop-ins (checked in `pi/provision.sh`), so the override survives a provision re-run.
   Alternatively run `liveview.py` by hand from a scratch copy with that env set.
   — **this step decides the depth default**: 8-bit stays the default until the
   16-bit run passes. Then exercise the mid-session changes in both depths: region ↔ overview
   switches (decision 9: `STREAM_OFF` first, then binning/frame, then `STREAM_ON` — the switch must
   not wedge the driver), a stretch change and a region-view colour toggle (N1: neither may send
   anything to the camera or restart the stream), an exposure or ROI change (N1/R2: those still
   restart it in the `STREAM_OFF` → apply → `STREAM_ON` order), an exposure above 2 s and back
   (`capture` flips to `"exposure"` and back),
   and a view switch right after a forced fallback — with the stream silent or malformed,
   `CCD_BINNING` must read 1×1 *during* the exposure overview (R1: the tap mapping and HFR depend
   on it). **Watch this one:** on 2026-11-15 a bench probe (not the app) saw the driver wedge after
   stream starts — `SVB_ERROR_INVALID_ID`, a USB re-enumeration and exposures timing out until
   KStars was restarted (HANDOFF, 2026-11-15). The worker's fallback and restore path is what keeps
   the app usable when that happens; record whether it recovers by itself, and whether the app
   raises the INDI hung / Restart KStars alert (an `indi_hung` error alert) when the server is gone.
6. **Fallback.** With `ADP_LIVEVIEW_STREAM=0` the session reports `capture: "exposure"` and behaves
   as today (single exposures); the same for an exposure above 2 s and for a driver without the
   stream properties (the Focus screen shows the one-line `stream_note`).
7. **Cost.** Sampler figures for the 512 px stream at the default 4 fps: KStars at or below about
   15 % of a core; the overview stream at 3 fps: KStars at or below about 45 %, below today's 72 %;
   temperature below 76 °C with the heatsink situation as it is.
8. **Real star (first night).** The HFR readout responds to the focuser, and the session's depth
   (8-bit by default, 16-bit after step 5) does not stop the HFR from finding a minimum. This is
   also the N2 check on a real star: an 8-bit frame reads in 16-bit-equivalent ADU (x64 into the
   pipeline; the factor was measured on a dark flat scene only, so the linearity is unverified
   until here). A moderately bright star must **not** read as saturated — with the old x256 scale
   it did from about a quarter of the sensor's range — and the **Peak** number must stay on the
   same scale as an exposure frame's, clipped at 16 320 ADU (the app says "8-bit clip" for an
   over-exposed 8-bit frame).

Status: **step 1a passed on the installed `090f58e`, 2026-11-19 13:46–13:49 UTC** (app API on port 80, scene dark):
a fresh overview at 0.5 s / fps 2 ran at `interval_ms` 500–503 with `LIMITS_PREVIEW_FPS` 3 and `CCD_BINNING` 2×2 while
streaming; 5 overview → region and 5 region → overview switches in one session were all `capture: "stream"`, the
region a hardware ROI (`CCD_STREAM_FRAME` X 1672, Y 834, 512 × 512 at 1×1 — the tap mapping of a centre tap; the
worker's `status.json` says `roi_mode: "hardware"`); a second fresh start gave the same rate; every Stop answered
`camera_free`/`restored: true` and the camera ended 1×1, full frame, stream off, `LIMITS_PREVIEW_FPS` 4.
**Reporting defect found:** `status.liveview.roi_mode` keeps the session-start value (`"none"` after an overview
start) through later view switches — `adp_liveview_api._refresh_status` does not copy it; the phone does not read the
field; fixed on the Mac 2026-11-19 (`_refresh_status` copies it), not yet installed. The other steps are
**not yet run.** The 16-bit byte order (little-endian, 2 B/px, values ×16) was measured on
the bench 2026-11-15; the 2×2 binned frame's mosaic was not determined (the bench scene is dark) —
see HANDOFF.

### B27 — GPS and the night site (added 2026-11-17, phase 2)

With the G72 dongle at a window or outdoors (V17 proves the GPS itself):

1. `cgps -s` shows a 3D fix. `curl -fsS "$ADP/api/gps" | jq '{state,satellites_used,lat,lon}'` reads
   `state:"3d"` with a plausible position within a few seconds; with gpsd stopped (or a silent
   socket) `/api/status` still answers fast and `status.gps.state` is `"absent"`/`"no_fix"`.
2. Within about 5 s of the first good fix the app **adopts the site by itself, once**: the Align
   **Site** row shows "GPS (auto) 46.12° N, 74.90° W, 250 m · set 21:40", `/api/alerts` carries one
   `info` "site set from GPS: …", and no tap was needed.
3. Start a slew/watch job from the app; its console shows the matching `--site-lat/--site-lon`
   (and `--site-height` where the tool takes one). After Start Ekos/Restart/Reconnect the mount's
   INDI `GEOGRAPHIC_COORD` matches the site (LONG 0–360 east).
4. Later readings and a lost fix never move the site. **Use current location** takes a fresh manual
   fix (`auto:false`, replaces the automatic one) and **Use default** returns to the balcony and
   blocks automatic adoption for the rest of the boot; after a reboot `status.site` is `default`
   again (stale) and the new boot adopts again.

Status: **not yet run** (unit + UI tests only; V17 proves the GPS hardware).

### B28 — a real start of night following the Tonight checklist (added 2026-11-18)
The ordered steps 1-11 of `docs/design/night-start-2026-11-18.md` Part 1, on the balcony, one at a
time, with the phone on `http://10.42.0.1`:
1. **Clock**: `status.clock.ok`; the Tonight row says done (DS3231) without tapping anything.
2. **Preflight**: run it; the row is done ("no FAIL") and turns todo again 6 h later (leave it and
   re-check).
3. **Hardware + Start Ekos** (Pi -> hub -> E4, caps off, platform at START): the `ekos` row is done
   when the mount tracks with no error; drive an under-pole limit (or wait for a real one) and check
   the row says **Reset mount position** (B29), not a power cycle.
4. **Site**: with the G72 plugged in, a 3D fix is adopted automatically and the row says the GPS
   site (and "the mount matches" after Start Ekos pushes it).
5. **Focus**: live view on a bright star; the focus row turns done with "best <hfr> px at HH:MM".
6. **Polar alignment**: one `Watch` or `Slew` cycle; the alignment row shows the pole error.
7. **Platform is at START**: the travel row is done with "71 min left"; the 60/5 min warnings fire
   later (or check `travel.basis`).
8. **Frame**: Where am I, move the Dob, Sync Ekos; the position row turns done; a START reset after
   it turns it attention ("the platform was rewound since the sync").
9. **Guiding**: start PHD2, Guide; the guiding row shows "settling…" then "settled (<rms> px)".
10. **Image**: start a Light sequence; the precondition sheet must list what is missing (and Start
    anyway must work — one confirm); a Dark-only sequence must list no mount/travel/position/guiding
    conditions at all.
11. Walk a full night: "Ready to image" with `night.ready.done`, "Next: <step>" otherwise.

Status: **not yet run.**

### B29 — Reset mount position on the real E4 (added 2026-11-18)
1. Drive the mount into `Under Pole Limit Exceeded` (a west nudge or the parked-platform track),
   then from the Mount screen tap **Reset mount position**. It must answer `{synced: true,
   tracking: true, error: null}` and the mount's RA readback must equal the local sidereal time
   (compare with an independent LST; within ~1 min of RA time).
2. The mount tracks again, and the limit error stays cleared (send a small west step; it must move,
   not refuse).
3. **Track off/on** on the Mount screen: off is refused while PHD2 guides or a sequence runs
   ("stop guiding first" / "stop the sequence first"); the app's own off/on raises no
   `tracking_lost` alert; an unexpected stop later still does.
4. After the reset the Tonight position row must read "not synced ... position was reset" and
   Where am I -> Sync Ekos must turn it done again.
5. While a `dragon-slew` cycle runs, both routes refuse 409 `slew_running`.
6. (Review 2026-11-18 F2.) Reset straight after **Start Ekos** (the definitions burst in flight) and
   at the power-on attitude (Dec 90): it must not answer 503 `time_unavailable` (that was the link
   reading before `GEOGRAPHIC_COORD` arrived, fixed in `3a5f68c`); afterwards `ON_COORD_SET` must
   read TRACK (`indi_getprop 'LX200 OnStep.ON_COORD_SET.*'`). If OnStep answers "[ERROR]
   Synchronization failed." (seen once at RA = LST 2.93 h, Dec 90, 2026-11-19 04:05 UTC), note the
   RA/Dec/LST and the `OnStep Status` values: that refusal is not explained yet. On 2026-11-19 it
   recurred 5/5 with "Outside limits: Max/Min Dec, Under Pole Limit, Meridian Limit, Sync attempted
   to wrong pier side", pier side West, HA ≈ +9 h in the app's frame (Dec 89 also refused). The app
   now says "rewind the platform to START, power-cycle the E4 and tap Start Ekos" for it. To find
   the cause: right after an E4 power-on (pier side?) try the reset, then compare the E4's own
   sidereal time (OnStep `:GS#`, e.g. from the OnStep web page or the driver log) with the app's
   `status.travel` LST; a difference of hours points at the longitude sign or time sent to the E4.

Status: **step 6 passed on the installed `090f58e`, 2026-11-19 13:44–13:56 UTC**; steps 1–5 not yet run. Five
resets through the app API, all `{synced: true, tracking: true, error: null}` with `ON_COORD_SET` back on TRACK; the
last one 6 s after a Stop/Start Ekos answered 200 in 0.94 s (no 503). **OnStep accepted all five**; the review's
"Outside limits … wrong pier side" refusal did not recur. The first was at the E4's power-on attitude: RA 13.9159 h,
Dec 90, pier side West, `:GU#` `NpvKW150`, `TIME_UTC` correct (offset −5), `GEOGRAPHIC_COORD` LONG −75.72, the app's
LST 12.5822 h at 13:43:23 UTC (HA −1.33 h in the app's frame). **New observation:** after every accepted reset the
E4's RA readback settles **12 h from the synced RA** (sync 12.5988 h → reads 0.5987 h; `:GU#` gains `e`:
`NpevKW150`), stable while tracking, no error; at Dec 90 the two are the same point. The refusals seen in the review
came after hours of tracking (RA 19.07 h vs LST 4.4 h); these resets were within 15 min of an E4 power-on. The cause
of the refusals is still unexplained; step 1 (a real under-pole limit) is the test that matters.

### B30 — HA-based travel against a stopwatch (added 2026-11-18)
1. Start Ekos (time/site pushed; `TIME_LST` readable on the E4), set the platform at START, and hold
   the phone's Tonight row open: `travel.basis` must be `"mount"` and `left_min` start at ~71.
2. Let it track 10 min; the row must show about 10 min less (the HA moved; watch the RA readback).
3. Turn **tracking off** (Mount screen) for 5 min: the row must **not** lose travel (`left_min`
   frozen; the RA readback drifts at the sidereal rate while HA stands still). Turn it back on and
   check the count resumes.
4. Nudge west 60": the HA moves by the pressed amount; the row drops by the same amount (no double
   count from both the mount and the app).
5. Power the E4 off/on or Restart KStars so `TIME_LST` is gone: the row must fall back to the time
   estimate (`travel.basis: "time"`) and still show sane minutes; the 5-min prompt/auto-stop must
   still work on that basis (walk it to the end with a sequence running).
6. (Review 2026-11-18 F1.) After the START reset, do **Where am I → Sync Ekos** (and separately a
   **Reset mount position**): `position_deg`/`left_min` must not jump (the RA readback moves by
   hours; `travel.rebases` gains one `ha_jump` entry), and the count goes on at the tracking rate.

Status: **step 6, Reset half, passed on the installed `090f58e`, 2026-11-19 13:52–13:58 UTC**; the Sync Ekos half
(needs a plate solve on the sky) and steps 1–5 not yet run. START reset 13:52:34 UTC: `basis: "mount"`,
`lst_source: "computed"` (the E4 publishes no `TIME_LST`), 71.0 min. A Reset mount position at 13:53:36 made the
readback jump twice — +179.44° (the echo of RA = LST) then −180.00° (the E4's 12 h flip, see B29) — and the guard
kept the position (0.26 → 0.27°); a Stop/Start Ekos + reset at 13:56 added a −7.6° reconnect blip and the same pair,
all caught (0.89–0.91°). The count went on at 0.25°/min (1.28° at 13:57:44, 5.17 min after START). The record
holds one `rebases` entry per re-base the status tick persisted (4 here; a re-base replaced within the same tick,
like the +179.44° one, is logged in the journal only).

### Review fixes of 2026-12-24 — hardware checks (9 passed, 10 in part)

Results so far are noted under each check. Install first (`provision.sh`), then:

1. **Provision step 15** on the real Pi: it warms numpy + pillow on their own and step 20 passes offline.
2. **Reset at Dec 90** (with B29): the record's `settled_ra_h` is LST + 12 h, and Where am I's last solve
   moves with the readback.
3. **Reconnect after an E4 power cycle** (with B16): the last solve's RA moves with the jump, `travel.left_min`
   does not, and tracking lost straight afterwards still raises `tracking_lost`. A plain Reconnect moves neither.
4. **SSD unplugged:** a sequence that saves to it is refused with "the SSD is not mounted …", a Dark one too,
   and nothing appears in the bare mount point or on the SD card.
5. **A sequence started in Ekos over VNC:** a start from the phone is refused (409 `sequence_running`) and the
   Ekos queue is untouched.
6. **A saved sequence** (`<target>/<Type>/` folders): the phone counts frames, with no false "no frame has arrived".
7. **Guide with Recalibrate:** the answer is 200 "Calibrating"; meanwhile tracking Off, nudges and Reset are refused.
   Cover the guide scope until PHD2 says LostLock: the same refusals, and **Stop** works.
8. **Sync Ekos near Dec 85–89:** a good sync is reported as synced.
9. **`dragon-offload` on the real exfat SSD:** a normal run; Ctrl-C in the middle of a file, then a rerun (no
   `.adp-partial.*` left, all files verified); a second run at the same time exits 1.
   **Passed 2026-12-25** from an uninstalled copy, with made-up files in a test folder on the SSD (stopped with
   SIGTERM, not Ctrl-C).
10. **Stalled `indiserver`** (`pkill -STOP indiserver`, motor idle, then `-CONT`): STOP answers within seconds
    instead of hanging, and `systemctl restart astrodragonpi-app` still ends cleanly.
    **In part 2026-12-25:** camera driver only, no mount driver, uninstalled copy: STOP answered in 1.0 s, the app
    ended in 2.9 s with exit 0. Still owed with the mount connected and the real service.
11. **iPhone:** look at another app for 10 s (live view goes on), then lock the phone for more than 3 min (the
    camera is free again); Jobs and Align follow a running job without waiting for the 5 s status.
12. **E4 re-flashed with `SERIAL_RADIO OFF`:** its own Wi-Fi network is gone from the phone's list, Start Ekos
    connects the mount over USB, tracking turns on, and a 1′ step each way measures about ±60″. Record the flash in
    `toolkit/platform_controller/HISTORY.md`.

### Live-view race fix of 2026-12-25 — hardware checks (passed from an uninstalled copy; repeat through Ekos)

Install first (`provision.sh`), tap **Start Ekos**, no other capture running, then:

1. **Region:** start and stop the live view about 10 times in the region view. Every start must stream (no
   "the driver has no CCD_VIDEO_STREAM/…" note) and every stop must answer `restored: true`.
2. **Overview:** the same, about 10 times. After the last stop the camera reads 1×1, `CCD_FRAME` and
   `CCD_STREAM_FRAME` full frame (3856 × 2180), stream off (commands in B26).
3. **False restore error:** in both runs watch for an alert or journal line "CCD_STREAM_FRAME reads … after the
   restore". The restore now reads the frames back within 1.5 s, and this readback was seen lagging on
   2026-11-18. If it appears, read the property again a few seconds later: full frame then means the wait is too
   short, not that the restore failed. Note how long the readback took.
4. **Region after the colour overview** (needs the version after `d4953d2`): start in the region view with colour
   on, switch to the overview, then back to the same region, three times. The region must stream each time
   (`capture: stream`, no "malformed stream frames" note), and the stop must answer `restored: true`.

Status: **1-3 passed 2026-12-25 05:56-06:01 UTC** on the real SV705C from an uninstalled copy of `d4953d2`, on a
private `indiserver` with only the camera driver: 10 of 10 region and 10 of 10 overview sessions streamed
(3.7-3.9 fps at 0.1 s) and answered `restored: true`; the camera read full frame, 1x1, stream off after sessions 1, 5
and 10 of each view, after a view switch, after a SIGTERM to the worker and after a SIGKILL of the app. No restore
error. Later the same night one 300 s
region session through the installed app, with the guide camera exposing beside it, also ended `restored: true`.
With Ekos and the mount driver running (2026-12-25 07:34 EST): 6 of 6 region sessions restored the camera.
Owed: the grey overview with Ekos running, and step 4 (it failed on `d4953d2`; fixed in the repo since).
