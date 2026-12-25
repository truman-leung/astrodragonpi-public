# AstroDragonPi (ADP): Raspberry Pi 4 (4 GB) field computer

> **This is a cleaned public copy of a personal project.** The hardware is real; the site is not.
>
> - Coordinates are examples: the Dominion Observatory in Ottawa as "home" and Mont-Mégantic
>   Observatory as the dark site. Alignment results recorded at the real sites will not reproduce with them.
> - **Before you provision,** set `SSD_PARTUUID` and the time zone in `pi/provision.sh`, and `SITE_DEFAULTS`
>   in `toolkit/stars/2026-10-06/analysis/tracking_platesolve.py` (and `BALCONY_SITE` in `pi/adp_gps.py`).
> - Change the AstroArch default login and hotspot passwords. The hotspot password is the web app's only
>   lock, and the app moves a motorized mount.
> - Review documents and bench-log entries that the text cites by date are not included.
> - Free and open source: [MIT](LICENSE), except two files from other projects ([details](LICENSES/README.md)).
> - Using a coding agent? It starts at [AGENTS.md](AGENTS.md) and loads skills from `.claude/skills/`.


The Pi runs the whole night in the field: INDI, KStars/Ekos, PHD2, AstroDMx on the Pi, and the
plate-solve polar-alignment scripts (ASTAP CLI + D80 database + pinned `uv` Python). The Mac or the
iPhone is only a VNC/SSH screen.

Everything on the Pi is provisioned by `pi/provision.sh` and driven by the helper scripts in
`pi/` (installed to `/usr/local/bin/`). The Mac helpers are `mac/dragon-timesync.sh`,
`mac/dragon-shutdown.sh` and `mac/dragon-sync.sh` (the toolkit push).

## 1. What runs where

**On the Pi, in the field:**

- INDI, KStars/Ekos (deep-sky capture), PHD2 (guiding), AstroDMx (drift tests, planetary video,
  plate-solve alignment frames).
- Plate-solve polar alignment: `dragon-align` (timelapse burst solver) and
  `dragon-solve` (toolkit CLI), both running the pinned toolkit copy on the Pi at
  `/home/astronaut/astrodragonpi-toolkit/current/stars/2026-10-06/analysis` (pushed from this repo by
  `mac/dragon-sync.sh`) with the local `astap_cli` + `/usr/local/opt/astap` D80 database, offline.
- Travel camera (alpha, nothing verified on hardware yet): `dragon-travel` reads the platform
  position from the Pi camera and two printed ArUco markers, and `dragon-slew` can use it as a
  check around each slew (section 7, bench check V20).
- Capture storage on the DragonSSD, mounted at `/Volumes/DragonSSD` - the same path as on the Mac,
  so every existing path works unchanged. Without the SSD, captures go to the SD-card buffer
  (`~/adp-buffer/Astrophotography`, section 6) and `dragon-offload` moves them onto the SSD later.

**On the Mac:**

- Processing.
- The analysis toolkit itself — `toolkit/` in this repo (`tracking_session.py` drift analysis and the
  rest). It is the source of truth for the Pi copy; `mac/dragon-sync.sh` pushes it.
- Flashing E4 firmware (Arduino IDE).
- Possibly full-resolution high-frame-rate planetary video, decided by verification V15. If the Pi's
  AstroDMx SER capture (60 s at 1920x1080 RAW8) is slower than the Mac at the same ROI,
  full-resolution planetary stays on the Mac and Pi planetary is ROI-only.

### How you control it

| Device | Connects via | Used for |
|---|---|---|
| Mac | Wi-Fi `AstroDragonPi` (the stock `AstroArch-XXXXXXX` AP until provisioning renames it) -> Safari `http://10.42.0.1` (the web app) or TigerVNC Viewer `10.42.0.1:5900` (fallback: browser `http://10.42.0.1:8080/vnc.html`); Terminal `ssh astronaut@10.42.0.1`; `mac/dragon-timesync.sh`, `mac/dragon-shutdown.sh` | The web app for the nightly flow; full Pi desktop for setup/editing |
| iPhone | Same hotspot -> Safari `http://10.42.0.1` -> **Add to Home Screen** (the web app, section 8); RealVNC Viewer `10.42.0.1:5900` and the Shortcuts `ADP Time Sync` / `ADP Shutdown` as fallback | The whole night: status, clock + preflight, Ekos/PHD2, live view/focus, alignment, imaging, mount nudges, travel, Where am I, shutdown |
| iPhone (backup) | The E4's own Wi-Fi access point -> OnStep app. **Goes away at the next E4 flash** (`SERIAL_RADIO OFF` in `Config.h`, owner decision 2026-12-25, not flashed yet) | Manual platform moves/tracking if the Pi is down; after the flash, connect a computer to the E4 by USB instead. Do not press move buttons while PHD2 is guiding |
| At home | **Ethernet only**: the Pi's `end0` on the home LAN -> `astrodragonpi.local` (still `astroarch.local` on a freshly flashed card), or the Mac's direct cable (row below). The Pi does not join home Wi-Fi, so `wlan0` is always the hotspot and the phone works the same at home as in the field | Updates, toolkit sync, IERS refresh, bench tests |
| Mac (direct cable) | USB Ethernet dongle -> the Pi's `end0`; `ssh astronaut@astrodragonpi.local` — `192.168.2.x` with Mac Internet Sharing on, `169.254.x.x` link-local fallback with it off | Field clock (NTP) and IERS refresh over a private cable, with no hotspot, phone or router in the loop — see "Direct Ethernet from the Mac" |

The hotspot runs on `wlan0` all the time (owner decision 2026-11-11: the home Wi-Fi profile is gone).
At home that means the phone sees `AstroDragonPi` exactly as it does in the field, with no internet;
anything that needs the internet or the Mac (clock, IERS refresh, `dragon-sync`, rsync, SSH) goes over
**Ethernet** or the direct cable. Verified 2026-11-12 02:02 UTC: with the home profile deleted,
`astroarch-hotspot` took `wlan0` (`10.42.0.1/24`) by itself and the app logged "bind retry: now
listening on http://10.42.0.1:80"; the same cold boot proves it hands-off (bench check B19 checks the
hotspot and one-tap Start Ekos on one boot).

Closing the viewer never stops anything: KStars, PHD2 and AstroDMx keep running on the Pi.

### Direct Ethernet from the Mac

A USB Ethernet dongle on the Mac cabled straight into the Pi's Ethernet port (`end0`) is the field
fallback for the one thing the Pi cannot do offline: **set its clock** (and refresh the IERS table).
NTP needs a route to the internet, and the Pi's own hotspot provides none.

**Mac side (Internet Sharing).** System Settings -> General -> Sharing -> **Internet Sharing**: share
your connection from the Mac's uplink (home Wi-Fi at home, or the iPhone — `iPhone USB` or its hotspot
— in the field) "To computers using" the **USB LAN adapter** (the dongle's name, e.g.
`USB 10/100/1000 LAN`), then switch it on. macOS runs a DHCP server on that port: the Mac is
`192.168.2.1`, the Pi gets `192.168.2.x`, and the Pi reaches the internet through the Mac. Sharing
needs a real uplink — with the Mac's Wi-Fi pointed at nothing (a park), the Pi still gets
`192.168.2.x` and the cable, but no time.

**Mobile data.** "Share your connection from" is whatever the Mac is using; if that is the iPhone,
everything the Pi pulls — NTP and the few-MB IERS refresh — is billed to your mobile data. Leave
sharing on for the couple of minutes a sync needs, then switch it off.

**Mac asleep.** Internet Sharing stops when the Mac sleeps, and the Mac's DHCP server goes with it.
That is fine for Ekos (section 9: "the Mac can sleep"); just do the time sync while the Mac is awake,
or run `caffeinate -s` during it.

**Sharing off (the normal field case).** The cable link stays alive anyway: NetworkManager falls back
from DHCP to a link-local address, so `astrodragonpi.local` still resolves over the direct link.

```sh
ssh astronaut@astrodragonpi.local 'ip -br addr show end0'
#   Internet sharing on  -> end0  192.168.2.x/24
#   Internet sharing off -> end0  169.254.x.x/16     (link-local fallback)
ssh astronaut@astrodragonpi.local 'chronyc tracking'  # sharing on: synced clock within a minute
```

**How it is wired up (provision step 12b).** Two NetworkManager profiles live on `end0`:

| Profile | IPv4 | Autoconnect priority | Why |
|---|---|---|---|
| `Wired connection 1` (stock) | DHCP | 10 (raised by provisioning) | `ipv4.may-fail no` + `ipv4.dhcp-timeout 10` — a dead DHCP segment must be a *real* failure. With the stock `may-fail yes`, NetworkManager reports the port "connected" with no IPv4 address and never tries the fallback at all |
| `ADP-direct` (created by provisioning) | link-local `169.254.x.x` | -10 | link-local on IPv4 and IPv6, `autoconnect-retries 0`; this is the fallback profile |

The fallback therefore takes up to about 40 s (the stock four DHCP attempts x `dhcp-timeout 10`);
DHCP itself answers in well under a second, at home and through the Mac. NetworkManager never re-tries
DHCP while a profile is active, so **if you switch Internet Sharing on after the Pi has already fallen
back to `169.254.x.x`, tell it to try again**:

```sh
ssh astronaut@astrodragonpi.local 'nmcli con up "Wired connection 1"'   # or unplug/replug the dongle
```

Both cases were validated with NetworkManager 1.58.1 (container package 1.58.1-2; the Pi runs
1.58.1-1) in an Arch ARM container (a managed Ethernet port with a dead DHCP segment fell back to
`ADP-direct`/`169.254.x.x`; a `192.168.2.0/24` DHCP server appearing then gave `Wired connection
1`/`192.168.2.70`). The Mac's dongle, macOS's bootpd and the real Pi are bench check V21 —
**unverified on hardware**.

## 2. Prerequisites

- [x] **In use since 2026-10-25:** SanDisk High Endurance 128 GB (U3/V30), sold by Amazon.ca; the Pi
      reads its CID as genuine SanDisk (`manfid 0x000003`, `oemid 0x5344` "SD", name `SH128`, 05/2021).
      The old 16 GB NOOBS/Raspbian card is backed up whole at
      `/Volumes/DragonSSD/backups/pi-sd-16GB.img` (15,931,539,456 bytes) and kept as a spare.
- [ ] **Heatsink or fan case for the Pi 4.** Measured 2026-10-25 with no cooling: 71-74 C idle,
      77.9 C during a plate-solve run, firmware flag "soft temperature limit reached" (preflight
      `power` WARN `0x80000`). Throttling starts at 80-85 C. Pass: preflight `power` PASS after a
      plate-solve run.
- [ ] 64 GB+ A2 microSD card. Pass: `A2` marking on the card. **Temporary 16 GB card:** it boots and
      images fine, but provision sizes the swapfile `1G` instead of `2G` (step 7) and preflight
      `rootfs` WARNs below 3 GB free.
- [ ] Atolla 4-port powered hub plus its USB-A-to-barrel cable. Pass: hub powers on from its bank.
- [ ] Short USB 3 cable for the SV705C. Pass: cable is labelled USB 3 / SS.
- [ ] TigerVNC Viewer on the Mac, RealVNC Viewer on the iPhone. Pass: both installed.
- [ ] G72 G-Mouse USB GNSS dongle (phase 2). Pass: dongle present.
- [ ] DS3231 module plus a coin cell: CR1220 for the mini "for Raspberry Pi" module; CR2032 for a
      ZS-042 with the `201` resistor removed. Pass: module and cell present.

## 3. Wiring & power

| Pi port | Device | Reason |
|---|---|---|
| Blue USB 3 #1 | SV705C (short USB 3 cable, direct) | Needs a 5 Gb/s link; preflight checks it |
| Blue USB 3 #2 | Atolla 4-port powered hub -> DragonSSD (Lexar E300 NVMe) | The NVMe enclosure needs hub power; the Pi's total USB budget is ~1.2 A |
| Black USB 2 #1 | ASI120MM | USB 2 camera; avoid USB 3 ports and hubs |
| Black USB 2 #2 | FYSETC E4 (CH340 USB serial) | Shows up as `/dev/ttyUSB*`; a udev rule names it `/dev/onstep` |
| Atolla hub port (phase 2) | G72 G-Mouse GNSS dongle | USB 2, ~50 mA. A udev rule names it `/dev/gps0`. Put the puck on top of the scope/platform with open sky, as far as its cable allows from the SSD and the USB 3 cables (AstroArch notes USB 3 noise degrades GPS) |

Pass: every cable is in the port in this table, and no camera or the E4 sits on a hub.

**Power:**

- E4 + motor: TalentCell 12 V.
- Pi: INIU 20 W PD bank -> USB-C to USB-C (5 V/3 A). **This Pi is a Rev 1.1 board** (2019, revision
  `c03111`): Rev 1.1 cannot take power through e-marked USB-C-to-C cables (usually 5 A / 100 W ones),
  so use a plain 3 A C-to-C cable or a USB-A-to-C cable. If the Pi stays dark on the bank, swap the
  cable first.
- Hub: Charmast 20,800 mAh via the chosen USB-A-to-barrel cable.
- USB dew strip: Anker bank. Never power it from the Pi or the hub.

Pass: `dragon-preflight` reports `PASS power` (bench check V12).

**DS3231 on the GPIO header (phase 2; identify the module when it arrives):**

- **Mini "for Raspberry Pi" module** (5-hole socket, CR1220 cell, no charging circuit): plug it onto
  physical pins 1, 3, 5, 7, 9 (3.3 V, SDA/GPIO2, SCL/GPIO3, GPIO4 unused, GND), with its pin marked
  3.3V/VCC on physical pin 1 (the corner pin nearest the microSD end of the header).
- **ZS-042 breakout** (CR2032/LIR2032 holder, AT24C32 EEPROM, 6-pin header 32K/SQW/SCL/SDA/VCC/GND):
  wire VCC -> pin 1 (3.3 V, **never 5 V**: its I2C pull-ups go to VCC and 5 V would damage the Pi's
  GPIO), GND -> pin 9, SDA -> pin 3, SCL -> pin 5. Before using a non-rechargeable CR2032, desolder
  the 200 ohm resistor marked `201` next to the cell holder, which disables the charging path.
- Address 0x68 is the RTC; the ZS-042 also shows 0x57 (EEPROM).

Pass: with the DS3231 fitted and provisioned, `sudo i2cdetect -y 1` shows `UU` at 0x68.

**Power-on order** (AstroArch warns about back-powering): Pi, then hub, then E4. Shutdown order is in
section 9.

Pass: the Pi boots on its own bank without the hub attached.

## 4. Install AstroArch

1. Download `https://releases.astroarch.me/latest` and its sha256. Pass: `shasum -a 256 <img>` on the
   Mac matches the published value (bench check V1).
2. Flash to a 64 GB+ A2 microSD with balenaEtcher, or Raspberry Pi Imager -> "Use custom". The
   microSD is the boot drive; the DragonSSD stays a data drive. Pass: the flasher reports success.
3. Boot with only power attached. Join the Mac to Wi-Fi `AstroArch-XXXXXXX` (password `<AstroArch default>`).
   Connect TigerVNC Viewer to `10.42.0.1:5900`; the fallback is `http://10.42.0.1:8080/vnc.html`.
   Pass: the Pi desktop appears. Section 5 renames this AP to SSID `AstroDragonPi` and the host to
   `astrodragonpi.local`; the IP stays `10.42.0.1`.
4. Finish onboarding (locale en_CA). Pass: the desktop shows the en_CA locale.
5. **Do not add home Wi-Fi.** Home Wi-Fi is no longer a supported path (owner decision 2026-11-11):
   `wlan0` always runs the hotspot, and home work goes over Ethernet or the Mac's direct cable
   (section 1). Pass: `nmcli -t -g NAME con show` lists no home-Wi-Fi profile, and after provisioning
   the hotspot comes up on `10.42.0.1` with nothing to configure.
6. **Do not run `update-astroarch`.** It is on hold (section 9, *Day before*): the pending update
   moves KDE to Plasma 6.8, which drops the X11 session that VNC runs on. Stay on the AstroArch 2.0.10
   packages as shipped. Pass: `pacman -Q kstars kstars-bleeding 2>/dev/null` still shows the shipped
   version and nothing was updated.
7. Run `passwd` to change the default password. Pass: log in with the new password.
8. On the Mac: `ssh-copy-id -i ~/.ssh/id_ed25519_astrodragonpi.pub astronaut@astroarch.local` (the
   dedicated ADP key; `~/.ssh/config` maps `astroarch.local`, `astrodragonpi.local` and
   `10.42.0.1` to user `astronaut` with that key). Pass: `ssh astronaut@astroarch.local` logs in
   without a password prompt.

## 5. Provision

Run on the Mac, at home, with the Pi online. The deliverables live on the Mac in
`~/Documents/astrodragonpi/` (not on the DragonSSD), so the SSD can stay on the Pi. The D80
database comes from the Mac's copy; the toolkit itself comes from this repo:

```sh
rsync -a --progress /usr/local/opt/astap/ astronaut@astroarch.local:astap-d80/
rsync -a --delete --exclude '._*' ~/Documents/astrodragonpi/pi/ astronaut@astroarch.local:astrodragonpi/
ssh -t astronaut@astroarch.local 'sudo bash ~/astrodragonpi/provision.sh'
```

The first rsync copies the exact D80 database the Mac solves with: 1476 `d80_*.1476` files, 1.4 GB.
The toolkit's source of truth is `toolkit/` in this repo, so syncing is Mac-only: `bash
mac/dragon-sync.sh` (Mac on the same network as the Pi) rsyncs the toolkit code and the geometry to
the Pi's `~/astrodragonpi-toolkit/incoming/` and runs the Pi's `dragon-sync` there. Provisioning does
not push the toolkit; step 15 only installs a push that is already on the Pi (see step 15 below).
Provisioning works with or without the DragonSSD on the Pi; with it attached, step 6 checks the
partition. Re-running provisioning later (new card, script updates) starts with the same `pi/` rsync.
Pass: the last command ends with "Reboot now: sudo reboot" and no abort.

Those commands run before the rename takes effect, so they use the freshly flashed card's name
`astroarch.local` (the `~/astrodragonpi/` copy is the same directory either way). Step 1 sets the
hostname to `astrodragonpi` and step 12 renames the hotspot to SSID `AstroDragonPi`; after the reboot the
Pi is `astrodragonpi.local`, so re-running the same commands on a provisioned Pi uses
`astronaut@astrodragonpi.local`. The field hotspot IP `10.42.0.1` never changes.

`provision.sh` is Bash, `set -euo pipefail`, idempotent, prints `ok`/`changed`/`skipped <reason>` per
step, and aborts unless it runs as root on AstroArch (`/etc/os-release` `ID=archarm` or `ID=arch`)
with user `astronaut`. What it does, in order:

1. **Identity** `America/Toronto` timezone (AstroDMx date folders use local date) plus
   `hostnamectl set-hostname astrodragonpi`, so the Pi answers as `astrodragonpi.local` at home after the
   reboot (the hotspot IP stays `10.42.0.1`). Pass: `timedatectl` shows `America/Toronto` and
   `hostname` shows `astrodragonpi`.
2. **Groups** `usermod -aG uucp astronaut`. Pass: `id astronaut` lists `uucp`.
3. **ModemManager** disabled if present. Pass: `systemctl is-enabled ModemManager` is disabled or
   absent.
4. **Packages** `pacman -S --needed --noconfirm exfatprogs psmisc usbutils unzip file jq i2c-tools
   gpsd chrony uv diffutils libgpiod raspberrypi-utils`, plus `libcamera` and `libcamera-tools` when
   they are in the repos (`diffutils` provides `cmp` for the ok/changed checks; `libgpiod` 2.x carries
   the `gpioset` CLI the travel camera drives the LED with; `raspberrypi-utils` provides `vcgencmd`,
   which preflight `power` reads, since AstroArch 2.0.10 has neither it nor a `get_throttled` file). AstroArch ships
   `gpsd`, `chrony` and `i2c-tools`, so `--needed` skips them. The two camera packages are appended
   only after `pacman -Si` finds them, so a repo change cannot fail the step. On
   failure it prints "needs internet: run at home" and exits 1.

   Package names checked in a `menci/archlinuxarm` container (Arch Linux ARM aarch64): `libgpiod`
   2.3.1-1, `libcamera` 0.7.2-4 and `libcamera-tools` 0.7.2-4 are in `extra`; `rpicam-apps` and
   `libcamera-apps` are in no repo, and `libcamera-tools` ships `cam`, `qcam`, `lc-compliance` and
   `libcamera-bug-report` (no `libcamera-still`), while `libcamera` ships the Pi 4 OV5647 tuning at
   `/usr/share/libcamera/ipa/rpi/vc4/ov5647.json`. The travel camera therefore captures with
   `rpicam-still` when present, else `libcamera-still`, else `cam` (the working path on AstroArch,
   verified on this Pi 2026-10-25; auto exposure, or manual with `--shutter-us`/`--gain`). Only when **none** of the three is on PATH does the step end with
   `WARN travel camera (alpha): no camera capture tool: install libcamera-tools`, and provisioning
   carries on (the travel camera is alpha). Pass: `jq`, `exfatprogs` and `uv` are present, and that
   WARN is the only complaint about the camera.
5. **udev rules** `pi/99-astrodragonpi.rules` -> `/etc/udev/rules.d/99-astrodragonpi.rules`, content exactly:

   ```
   SUBSYSTEM=="tty", ATTRS{idVendor}=="1a86", ATTRS{idProduct}=="7523", SYMLINK+="onstep", GROUP="uucp", MODE="0660"
   SUBSYSTEM=="tty", ATTRS{idVendor}=="1546", ATTRS{idProduct}=="01a[78]", SYMLINK+="gps0", GROUP="uucp", MODE="0660"
   SUBSYSTEM=="gpio", KERNEL=="gpiochip*", GROUP="uucp", MODE="0660"
   ```

   The second line covers u-blox 7 (`1546:01a7`) and u-blox 8 (`1546:01a8`), the usual G72/VK-172
   chips. The E4's `1a86:7523` is **verified on this Pi** (2026-11-07: `/dev/onstep` → `ttyUSB0`); the
   G72's is still unverified (see section 11). Both rules match on vid:pid, so they do not care which
   port or hub the device is plugged into. The third line lets `astronaut` (in `uucp`)
   drive the travel camera's red LED on GPIO17 through the libgpiod CLI; the Pi camera itself is a
   group-`video` device and `astronaut` is already in `video` on AstroArch. Then `udevadm control
   --reload-rules && udevadm trigger`. Pass: `/dev/onstep` exists with the E4 plugged in, and
   `ls -l /dev/gpiochip*` shows `uucp` (unverified until the LED is wired).
6. **DragonSSD mount** creates `/Volumes/DragonSSD` and adds the fstab marker `# astrodragonpi
   DragonSSD` plus:

   ```
   PARTUUID=00000000-0000-0000-0000-000000000000 /Volumes/DragonSSD exfat uid=<uid>,gid=<gid>,umask=0022,noatime,nofail,x-systemd.automount,x-systemd.device-timeout=10s,errors=remount-ro 0 0
   ```

   It requires `TYPE="exfat"` and `LABEL="DragonSSD"` on that PARTUUID (Mac Disk/Partition UUID
   `00000000-0000-0000-0000-000000000000`); if the disk is not attached it warns and writes the entry
   anyway. Then `systemctl daemon-reload && systemctl start Volumes-DragonSSD.automount`. Pass:
   `ls /Volumes/DragonSSD >/dev/null; findmnt -n -o FSTYPE /Volumes/DragonSSD` prints a line `exfat`
   (the `ls` triggers the automount; an `autofs` line alongside it is normal).
7. **Swap** `fallocate -l 2G /swapfile` + `chmod 600` + `mkswap` + `swapon`, fstab line under marker
   `# astrodragonpi swap`, and `/etc/sysctl.d/99-swappiness.conf` with `vm.swappiness = 10`. The size is
   `1G` instead of `2G` when the root filesystem is smaller than 32 GiB
   (`findmnt -bno SIZE /`, i.e. the temporary 16 GB microSD), and the step prints the chosen size:
   `[07 swap] changed swapfile 1G`. It warns and
   skips if `/` is not `ext4` or `/swapfile` exists. Pass: `swapon --show` lists `/swapfile` and the
   step line names the size that fits the card.
8. **Compositor off** as `astronaut`: `kwriteconfig6 --file kwinrc --group Compositing --key Enabled
   false` (falling back to `kwriteconfig5`, or editing `[Compositing]`/`Enabled=false` directly).
   Pass: `kwinrc` has `Enabled=false`.
9. **Install to `/usr/local/bin/`** (root-owned, 0755): `dragon-settime`, `dragon-preflight`,
   `dragon-shutdown`, `dragon-solve`, `dragon-align`, `dragon-slew`,
   `dragon-watch`, `dragon-capture`, `dragon-whereami`, `dragon-gps`, `dragon-travel`, `dragon-refresh`,
   `dragon-sync`, `dragon-snapshot`, `dragon-offload`;
   `pi/solve_timelapse.py`, `pi/align_slew.py`, `pi/travel_cam.py`, `pi/iers_expiry.py`,
   `pi/burst_capture.py`, `pi/adp_indi.py` (the shared INDI client `burst_capture.py` imports),
   `pi/toolkit_selftest.py`, and the web-app server modules `pi/adp_app.py`, `pi/liveview.py`,
   `pi/adp_mount.py`, `pi/adp_liveview_api.py`, `pi/adp_ekos.py`, `pi/adp_whereami.py` (with its
   offline nearest-object list `pi/adp_catalog.json`), `pi/adp_align.py`,
   `pi/adp_preview.py` (sequence-frame preview routes) and `pi/adp_preview_worker.py` (its
   numpy+pillow render child) -> `/usr/local/share/astrodragonpi/` (0644); and
   `/var/lib/astrodragonpi` (0755). All required source files are also in the script's
   `REQUIRED_FILES`, so a partial `pi/` deploy aborts before anything is written. Pass: `command -v
   dragon-preflight`, `command -v dragon-slew` and `command -v dragon-travel` resolve.
10. **sudoers** `/etc/sudoers.d/astrodragonpi` (0440) with
    `astronaut ALL=(root) NOPASSWD: /usr/local/bin/dragon-settime, /usr/local/bin/dragon-shutdown`,
    validated with `visudo -cf` (deleted and aborted on failure). Pass: `sudo -n dragon-settime`
    does not ask for a password.
11. **VNC password** prompts `Set a VNC password? [Y/n]`. On yes it runs `vncpasswd
    /root/.vnc/passwd` (VNC authentication uses only the first 8 characters, and `vncpasswd` refuses
    longer input, so choose 6–8 characters) and writes `/etc/systemd/system/x0vncserver.service.d/astrodragonpi-auth.conf`:

    ```
    [Service]
    ExecStart=
    ExecStart=<command -v x0vncserver> -AlwaysShared -CompareFB 0 -display :0 -SecurityTypes VncAuth -rfbauth /root/.vnc/passwd
    ```

    The stock unit uses `-SecurityTypes None`; `-AlwaysShared` lets the Mac and iPhone connect
    together. The noVNC page then asks for the same password. Pass: TigerVNC Viewer and the browser
    page both connect and ask for that password.
12. **Hotspot** finds the NetworkManager connection whose `802-11-wireless.mode` is `ap` and renames
    it with `nmcli con modify <name> 802-11-wireless.ssid AstroDragonPi`; then it prompts silently for a
    new password (blank keeps the current one) and runs `nmcli con modify <name> wifi-sec.psk <pw>`.
    When it changes the password it also writes `/var/lib/astrodragonpi/hotspot_psk_set` (only once:
    a re-run prints `ok`/`skipped` as before), which is what turns the preflight `hotspot` WARN into a
    PASS — the hotspot password is the app's only lock.
    The prompt is skipped when the step has no terminal. It warns if there is no AP connection.
    **Both the SSID and the new password apply after the reboot.** Pass: the hotspot comes up as
    `AstroDragonPi` with the new password after rebooting.

    **Ethernet fallback (12b)** then creates or repairs the `ADP-direct` NetworkManager profile
    (link-local IPv4 + IPv6 on the wired port, `connection.autoconnect-priority -10`,
    `connection.autoconnect-retries 0`) and puts the wired DHCP profile (`Wired connection 1`) above
    it (`ipv4.may-fail no`, `ipv4.dhcp-timeout 10`, `connection.autoconnect-priority 10`), so the
    Mac's direct Ethernet cable keeps a working `169.254.x.x` address when DHCP hands out none
    (section 1, "Direct Ethernet from the Mac"). Idempotent (`ok`/`changed`); it warns — never aborts —
    when there is no wired profile or no Ethernet device. Pass: `nmcli -t con show` lists `ADP-direct`,
    and `nmcli -t -g connection.autoconnect-priority con show "Wired connection 1"` prints `10`.
13. **AstroDMx check**: accepts `AstroDMx-Capture` on PATH, `/opt/AstroDMx-Capture/bin/AstroDMx-Capture`
    (where AstroArch's `astro_dmx` 2.18.2 package installs it), `/usr/local/AstroDMx_Capture/bin/AstroDMx-Capture`
    or the installed `astro_dmx` package; otherwise it prints "AstroDMx not found: install with 'sudo
    pacman -S astro_dmx', else 'paru -S astrodmx-capture' (as astronaut)". Pass: AstroDMx runs from
    the desktop icon.
14. **ASTAP for the plate-solve scripts**:
    - **CLI:** installs `/usr/local/bin/astap_cli` from
      `https://sourceforge.net/projects/astap-program/files/linux_installer/astap_command-line_version_Linux_aarch64.zip/download`
      if missing, then requires `file /usr/local/bin/astap_cli` to contain `aarch64` and the first
      line of `astap_cli -h` to contain `ASTAP astrometric solver`, else aborts. This is the toolkit's
      preferred location (`tracking_platesolve.ASTAP_CLI_CANDIDATES` includes it), so no `--astap-bin`
      flag is needed.
    - **D80 database:** moves `/home/astronaut/astap-d80` into `/usr/local/opt/astap` and requires
      exactly 1476 `d80_*.1476` files there; otherwise it aborts with "D80 incomplete: re-run the
      rsync from the Mac". `/usr/local/opt/astap` is the toolkit default `ASTAP_DATABASE_DIR`, so no
      `--astap-db` flag is needed.

    Pass: `astap_cli -h` says `ASTAP astrometric solver` and the D80 count is 1476.
15. **Python for the plate-solve scripts**: installs `uv` as `astronaut` via
    `curl -LsSf https://astral.sh/uv/install.sh | sh` if pacman had none, then warms the offline
    cache online with
    `uv run --no-project --python 3.14 --managed-python --with numpy==2.5.3 --with astropy==8.0.1 python -c "import numpy, astropy; print(numpy.__version__, astropy.__version__)"`.
    `--managed-python` makes uv use its own CPython 3.14 rather than AstroArch's system Python, whose
    site-packages (astrometry.net's astropy and an old IERS table) would otherwise shadow the pins.
    Pass: it prints `2.5.3 8.0.1`.

    A second, separate run warms the travel camera's (alpha) environment — same pins plus
    `opencv-python-headless==5.0.0.93` and `pillow==12.3.0` — as
    `uv run --no-project --python 3.14 --managed-python ... python -c "import cv2, numpy, PIL; print('travel-cv-ok', numpy.__version__, cv2.__version__)"`.
    That pin is `TRAVEL_OPENCV_PIN` at the top of `provision.sh` and the identical string in
    `pi/dragon-travel`: 5.0.0.93 is the release that ships an abi3 `manylinux2014_aarch64` /
    `manylinux_2_28_aarch64` wheel, so the offline Pi run never builds OpenCV. Unlike the astropy
    warm-up this one only warns (`WARN travel camera (alpha): could not warm
    opencv-python-headless==5.0.0.93 ...`), because the camera is alpha and the plate-solve stack must
    not be held hostage to it. Pass: the step prints `ok`/`changed` with no `travel camera` WARN.

    If the Pi has no `current` toolkit but `mac/dragon-sync.sh` has already pushed one (into
    `~/astrodragonpi-toolkit/incoming/`), this step also installs it and prints `installed the toolkit
    pushed from the Mac`; with no toolkit at all it prints `skipped: no toolkit yet; run
    mac/dragon-sync.sh on the Mac`. The toolkit source is the repo's `toolkit/`, never the SSD.

**Steps 16-18 are phase 2.** The first phase-2 run needs `provision.sh --clock-gps`; it creates
`/var/lib/astrodragonpi/clock_gps_enabled`, and every later run sees that marker and keeps steps
16-18 without the flag (2026-11-17: a plain re-run had skipped them and left the gpsd fix
uninstalled). On a phase-1 Pi (no marker, no flag) the script prints `skipped clock/gps (phase 2:
rerun with --clock-gps once DS3231 + G72 are installed)` and continues to step 19 (finish) and step
20 (the web app).

16. **DS3231 overlay** in `/boot/config.txt` (or `/boot/firmware/config.txt`): a bare
    `dtoverlay=i2c-rtc` line is replaced by `dtoverlay=i2c-rtc,ds3231`, or the overlay is appended
    under a new `[all]` section if no `dtoverlay=i2c-rtc` line exists. AstroArch already loads the RTC
    module and sets system time from it at boot when the overlay is active. Pass: `/dev/rtc0` exists.
17. **gpsd** writes `/etc/default/gpsd` for udev hotplug, so the dongle works in every plug order
    (coldplug at boot, plugged later, re-enumerated by a hub):

    ```
    # astrodragonpi: generated by provision.sh
    USBAUTO="true"
    START_DAEMON="true"
    GPSD_OPTIONS="-n"
    DEVICES=""
    ```

    The stock `25-gpsd-usb.rules` fires its `gpsdctl@ttyACMn` unit for the u-blox `1546:01a7`, and
    that unit does nothing unless `USBAUTO` is true — with `USBAUTO="false"`/`DEVICES="/dev/gps0"`
    (the old text) a dongle plugged after boot stayed dead until a manual `systemctl restart gpsd`
    (measured 2026-11-17). Empty `DEVICES` lets gpsdctl own the receiver and avoids opening
    `/dev/gps0` and `/dev/ttyACM0` as two receivers. Then `systemctl enable --now gpsd.service`.
    `-n` makes gpsd poll the device without a client, so chrony gets time even when Ekos is not
    running. Pass: `systemctl is-active gpsd` is `active`, and a fix appears within seconds of a
    later plug (`cgps -s`).
18. **chrony**: requires `systemctl is-enabled chronyd` = `enabled` (otherwise enables it and masks
    `systemd-timesyncd`); appends `refclock SHM 0 offset 0.5 delay 0.2 refid NMEA` and `makestep 1.0
    3` to `/etc/chrony.conf` if missing; restarts chronyd. `makestep 1.0 3` steps the clock only
    during the first three updates after start, so imaging later in the night never sees a clock
    jump. Pass: `chronyc sources` lists the `NMEA` refclock.
19. **Finish marker.** Prints `[19 finish] ok`. Step 20 is the last action, then the reboot advice.
20. **Web app (`app`).** Installs what the phone app needs and starts its service:
    - `pi/adp_catalog.json` -> `/usr/local/share/astrodragonpi/adp_catalog.json` (0644), the offline
      "nearest named object" list;
    - the static front end `pi/app/` -> `/usr/local/share/astrodragonpi/app/` (files 0644,
      directories 0755), compared file by file before writing; a file removed from `pi/app/` is
      removed only inside that installed `app/` directory;
    - the 12 Ekos sequences `pi/sequences/*.esq` -> `/home/astronaut/adp-sequences/` (0644, owned by
      `astronaut`), conffile-style: a missing file is installed; a file still exactly as provision
      last installed it is updated when the repo version changes; a file you edited on the Pi (or one
      provision did not install) is **kept, never overwritten**. The installed sha256s are recorded
      in `/var/lib/astrodragonpi/adp-sequences.sha256`. An empty `quick/` subfolder is created for
      the app's quick sequences. There is no extra printed line: a sequence install shows up as
      `[20 app] changed`. Rules and the file table: section 6, *Sequences*;
    - the unit `/etc/systemd/system/astrodragonpi-app.service` (text compare; `systemctl
      daemon-reload` only when it changed). It runs as `astronaut` from `/home/astronaut` with
      desktop variables (`DISPLAY=:0`, `XDG_RUNTIME_DIR=/run/user/1000`,
      `DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus`; no fixed `XAUTHORITY`: SDDM writes a new
      `/tmp/xauth_*` per login, so the app reads it from `systemctl --user show-environment` at launch, B2),
      `ADP_APP_STATIC=/usr/local/share/astrodragonpi/app`, the pinned command
      `uv run --offline --no-project --python 3.14 --managed-python .../adp_app.py`,
      `Restart=on-failure`, `Nice=5`, `CPUQuota=200%` and
      `AmbientCapabilities=CAP_NET_BIND_SERVICE` for port 80. There is deliberately **no
      `MemoryMax`**: this kernel boots with `cgroup_disable=memory`, so the old 300 MB limit was
      never enforced, and it would have counted the app's solves, captures and live-view child if it
      ever were. `CPUQuota=200%` (was 50 %) because every job the app starts (plate solves, captures,
      the live-view and preview workers) is a child of the service: at half a core they were
      throttled too (measured 2026-11-12: a Where am I solve through the app took 3.6 s against 1.6 s
      direct, and the throttle counter rose during it). `Nice=5` still yields to the GUIs. It is
      ordered after `NetworkManager-wait-online.service` only — **not** `network-online.target`
      (2026-11-17: on this Pi that target waits for end0 through `systemd-networkd-wait-online`
      until its 2-minute timeout, which delayed the app 2 min after a boot without Ethernet;
      NetworkManager's own wait finished at 14 s). The wait is a nicety: the server binds
      `10.42.0.1` and `127.0.0.1` independently and retries a failed bind
      (`bind retry: now listening on http://10.42.0.1:80`), so a late hotspot address only costs
      the first retry;
    - `systemctl enable --now astrodragonpi-app.service`, or `systemctl restart` when a server
      module, the catalog, the front end or the unit changed (step 9 records module changes);
    - offline checks from the share directory as `astronaut`: `uv run --offline --no-project
      --python 3.14 --managed-python python -c 'import adp_app'`, and the live-view pins
      `numpy==2.5.3 pillow==12.3.0` that step 15 already warmed. A failure aborts and tells you to
      rerun step 15 at home with internet.

    Pass: `[20 app] ok` on a re-run (first run: `changed`), `systemctl status astrodragonpi-app`
    says `active (running)`, and from a device on the hotspot `curl -sI http://10.42.0.1/` answers
    `200`. The phone app itself is set up in section 8.

Then reboot: `sudo reboot`. With `--clock-gps`, and only while the DS3231 has never been set (the
marker `/var/lib/astrodragonpi/rtc_written` absent — section 10's one-time command, `dragon-settime`
or `dragon-shutdown` writes it on the first `hwclock --systohc`), provisioning also prints: "After
reboot, at home with internet: confirm `chronyc tracking` shows
`Leap status : Normal`, then run `sudo hwclock --systohc && sudo touch
/var/lib/astrodragonpi/rtc_written` once to set the DS3231." A re-run on a Pi whose RTC is already
set prints the `Reboot now` line only.

### Bench checks after provisioning

The numbered, step-by-step version of these checks for a first bench session — what to have ready,
the exact commands, what to paste back — is [`BENCH_SESSION.md`](BENCH_SESSION.md) at the repo root;
the `V` numbers below are the same checks.

The **web app** has its own bench pass, **B1–B30** (app install, unit environment, Ekos/PHD2, live
view, nudges, the slew loop, clock sync, shutdown, thermal, reconnect, Ekos MCP, Where am I, then
B15–B19 for the 2026-11-11 features: the travel prompt and its auto-stop, **Reconnect mount** after
pulling the E4's USB, colour live view, the **Last frames** preview, and one-tap Start Ekos plus a
hands-off hotspot after a reboot, then B20–B24 for the 2026-11-13 fault recovery: **Restart KStars**,
"STOP not confirmed", the mount "not connected" states and the Reconnect message that names the E4,
the refusal of a sequence longer than the travel left, and tracking still On after more than 6 hours,
then B25 for the 2026-11-15 dead USB controller and a hung SSD, B26 the live-view video stream and
B27 the 2026-11-17 GPS/night site, and B28–B30 the 2026-11-18 night-start: the Tonight checklist on a
real night, **Reset mount position** on the real E4 and the HA-based travel check),
in [`docs/specs/09-webapp-design.md` §9.2](docs/specs/09-webapp-design.md). Run the `V` checks first
(they prove the hardware the app drives), then B1–B30 in the order and with the commands in
[`BENCH_SESSION.md` Appendix B](BENCH_SESSION.md#appendix-b--web-app-bench-pass-b1b30).

Home, all hardware attached.

- [ ] **V1 image sha256.** The flashed image's sha256 matches the published value from
      `https://releases.astroarch.me/latest`. Pass: `shasum -a 256 <img>` equals the published value.
- [ ] **V2 preflight.** Run `dragon-preflight` in Konsole. Pass: every line is `PASS` (including
      `platesolve` and `rootfs`) and exit status 0; expected WARNs are `power` while the Pi is hot
      (`0x80000`), and `hotspot` ("default hotspot password") until provision step 12 has changed the
      hotspot password. In phase 1 there are no `rtc`/`gps` lines, and
      there is no `travel` line until the travel camera has been calibrated (check V20). `rootfs`
      PASSes at 3 GB or more free on `/`; below that it WARNs (never FAILs) with `sudo paccache -rk1,
      clear ~/.cache, or move to a 64 GB card` — expected on the temporary 16 GB microSD.
      `dragon-preflight --json` prints one `{"checks":[{"status","check","detail"}],"exit_code"}`
      object instead of the lines (the app parses that; the text lines and the exit status are the
      same), and `dragon-preflight --only clock,ssd,hotspot` runs just those checks in either mode.
      Exit status: 0 no FAIL, 1 at least one FAIL, 2 a bad argument (`--only` with an unknown name;
      `--help` lists every check name). The `usb` line (after `power`; added 2026-11-15 for H12,
      not yet run on the Pi) counts `/sys/bus/usb/devices` and reads this boot's kernel log
      (`journalctl -k`, else `dmesg`; "kernel log not readable" when neither works for this user):
      PASS "N USB devices on 2 root hubs …"; WARN on `error -71` / "device not accepting address"
      lines this boot (power the hub, or separate ports), on an earlier `HC died` with devices back,
      and on "no USB device besides the 2 root hubs" without kernel confirmation; FAIL only when no
      device is left besides the root hubs **and** the kernel logged `HC died` this boot (the USB
      controller died: reboot the Pi).
- [x] **V3 mount + pulse test.** Ekos connects `LX200 OnStep` on `/dev/onstep`. Then PHD2 Manual Guide
      2x East 5000 ms -> Ekos RA +5.0 s; 2x West -> -5.0 s. Pass: both agree. **Passed 2026-11-08:**
      +5.00 s / −5.00 s (±75.0″), net 0.00 s, with pulses sent through PHD2 → INDI → OnStep.
- [x] **V4 guide camera.** PHD2 Loop shows ASI120MM frames. Pass: frames arrive. **Passed
      2026-11-08:** PHD2 2.6.14 is `Looping` with `ZWO ASI120MM Mini` (1280x960) at 4.071″/px (190 mm,
      3.75 µm).
- [x] **V5 Ekos capture.** A 1 s Ekos capture writes a FITS of about 16.8 MB under
      `/Volumes/DragonSSD/Astrophotography/ekos/`. Pass: file present with that size. **Passed
      2026-11-08:** `ekos/Light/Light_001.fits`, 16 819 200 B (Ekos's default format adds the `Light/`
      subfolder). Note that Ekos **Preview** only displays a frame and never saves it; add a job with
      **+** and press **Start**.
- [x] **V6 AstroDMx hand-off.** After the hand-off, an AstroDMx 5x1 s timelapse writes
      `/Volumes/DragonSSD/Astrophotography/<today>/<object>/<HHhMMmSSs>/` with 5 `*__data.fits` and 1
      `*_log.txt`. Pass: file counts correct, and the log's `Platform` line names Linux. **Passed
      2026-11-08:** `2026-11-07/bench/21h26m09s/` holds 5 × 16 819 200 B frames and
      `bench-000005__21-26-13__log.txt` with `Platform = Linux (ARM64)` (AstroDMx 2.18.2). AstroDMx's
      "4 GB recommended, 3.5 GB detected" warning is harmless: `gpu_mem=256` hides 256 MB from Linux.
- [ ] **V7 Pi plate-solve replay (offline).**
      1. Remove the Pi's internet first: turn Internet Sharing off on the Mac (or take the Pi's
         Wi-Fi client connection down when it is a client on your home network) — the cable then falls
         back to link-local and the two checks below prove solving needs no network.
      2. Run:
         ```sh
         dragon-align /Volumes/DragonSSD/Astrophotography/2026-10-24/north-align --hint-ra 5.2917 --hint-dec 45.943 --label pi_replay_1024
         ```
      3. Pass: exit 0; `validation/2026-10-24_field_pi_replay_1024/` contains
         `scripts/solve_timelapse.py`, `solves/`, `solves.json`, `summary.json`, `console.txt`; 10/10
         frames solved with `raw_ok True`; median `pole_error_deg` within 0.05 of 9.009 and
         `theta_deg` within 0.005 of 1.2068 (the looser tolerance allows for astap_cli 2026.09.19 vs
         the Mac's 2026.09.01). Record the per-frame `elapsed_s` from `solves.json` (see section 11
         for the slow-solve contingency).
      4. Re-running the same command must print "refused: ... exists" and exit 2.
- [ ] **V8 Pi CLI.**
      1. Run:
         ```sh
         dragon-solve --mode tracking --frame-a /Volumes/DragonSSD/Astrophotography/2026-10-24/north-align/00h25m41s/north-align__000001__00-25-42__data.fits --frame-b /Volumes/DragonSSD/Astrophotography/2026-10-24/north-align/00h30m46s/north-align__000006__00-30-46__data.fits --hint-ra 5.2917 --hint-dec 45.943 --solve --output /Volumes/DragonSSD/Astrophotography/validation/2026-10-24_pi_cli_check
         ```
      2. Pass: `results:` and `report:` lines are printed, and `results.json` records the solver
         `/usr/local/bin/astap_cli` and database `/usr/local/opt/astap`. Exit 0 or 1 according to the
         tool's own checks; the 5-minute interval may trip the tracking-interval warning, which is
         tool behaviour, not a setup failure.
- [ ] **V9 toolkit ingest + safe shutdown.**
      1. Run `mac/dragon-shutdown.sh`. With SSD files open it must refuse (exit 2) and list the
         processes; after closing them it must report "Powering off". `dragon-shutdown --check` (no
         root, nothing powered off) prints the same list as JSON: `{"mount","mounted","fstype",
         "holders":[{"pid","command"}],"exit_code"}`, exit 0 with no holders and 2 with them.
      2. On the Mac, `diskutil verifyVolume /Volumes/DragonSSD` must report OK.
      3. From `~/Documents/astrodragonpi/toolkit/stars/2026-10-06/analysis` (the capture data it reads
         stays on the SSD), run:
         ```sh
         PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-project --with numpy==2.5.3 python -c "from pathlib import Path; import tracking_capture as t; print(sorted(t.capture_manifest(Path('<V6 burst dir>'))))"
         ```
         Pass: it prints the manifest keys with no exception.
- [ ] **V10 manual time-sync fallback.**
      1. On the Pi: `sudo systemctl stop chronyd && sudo date -u -s '2020-01-01'` -> preflight `clock`
         FAIL (chrony is down, and the RTC differs from system time by years).
      2. `mac/dragon-timesync.sh` -> a large negative `offset_s`, with `after:` within 2 s of the
         Mac's `date -u` -> preflight `clock` PASS "manual sync".
      3. Repeat with the iPhone Shortcut. Pass: same result.
      4. `sudo systemctl start chronyd`.
- [ ] **V11 bad time argument.** `sudo dragon-settime garbage` -> exit 2, time unchanged. Pass: exit
      status 2 and `date -u` unchanged.
- [ ] **V12 power.** 30 min of the SV705C looping in AstroDMx plus PHD2 looping, on batteries. Pass:
      preflight `power` PASS.

**Phase 2 checks** (after `provision.sh --clock-gps` and the reboot; not part of the first
iteration):

- [ ] **V16 RTC holds time offline.**
      1. After the first RTC write, `sudo i2cdetect -y 1` shows `UU` at 0x68 and `/dev/rtc0` exists.
      2. Power off with `dragon-shutdown`, unplug the GPS dongle and the Ethernet cable, and wait
         10 min. Boot with only the hotspot (there is no home-Wi-Fi connection to fall back on since
         2026-11-11).
      3. Pass: `date -u` is within 2 s of the iPhone clock and preflight `clock` shows PASS "from
         DS3231".
- [ ] **V17 GPS time + location.**
      1. Dongle at a window or outdoors, Ethernet unplugged (no NTP). Within 15 min `cgps -s` shows
         a 3D fix.
      2. `chronyc sources` lists `NMEA`; `chronyc tracking` shows `Reference ID ... (NMEA)` and
         `Leap status : Normal`.
      3. `dragon-gps` prints `--site-lat 45.4... --site-lon -75.7.../-75.7... --site-height ...`.
      4. The app pushes the site to the mount by itself (no INDI GPSD driver is in the profile):
         `status.site.mount_match` is true shortly after the fix, and INDI Control Panel -> LX200
         OnStep -> Site Management shows the GPS coordinates within 0.01 deg of `cgps -s`. If it
         does not, the mount was not reachable when the site was set: tap **Reconnect mount** (the
         app re-pushes after it) or Start Ekos again.
      5. KStars' own location is **not** pushed (the app has no D-Bus introspection for
         `setGPSLocation`): the sky map keeps the site saved in KStars settings — set it once by
         hand for a new site if the map matters. The mount's Site Management (step 4) is what the
         app sets and what OnStep uses.
      6. After restarting Ekos, the profile still has no INDI GPSD driver, `chronyc tracking` still
         works, and `dragon-preflight --only clock` never shows the chrony-off WARN.
      7. **The app adopts the site by itself** (owner request, 2026-11-17): within ~5 s of the 3D fix
         (and with no tap) the Align **Site** row reads "GPS (auto) 45.4…° N, 75.7…° W, … m", one
         `info` alert "site set from GPS: …" appears, Tonight's GPS line adds "· site follows GPS
         automatically", and a slew/watch job's console/JOBS log shows the matching `--site-*`
         flags; **Use default** then blocks the automatic choice until the next boot (nothing
         changes on the row). Pass: all of the above.
- [ ] **V18 `--site-gps`.**
      1. With a fix:
         ```sh
         dragon-align /Volumes/DragonSSD/Astrophotography/2026-10-24/north-align --hint-ra 5.2917 --hint-dec 45.943 --site-gps --label pi_replay_gps
         ```
         Pass: exit 0; `summary.json` `inputs.site` has
         `source = "solve_timelapse.py --site-* arguments"` and the lat/lon printed by
         `dragon-gps`; `pole_error_deg` within 0.05 of the V7 value (home is within about 1 km
         of the balcony default).
      2. With the dongle unplugged, the same command with `--label pi_replay_gps2` exits 2 with "no
         GPS 3D fix" and creates no output directory.
      3. `--site-gps --site-lat 1 --site-lon 1 --site-height 1` exits 2 with "use either --site-gps or
         --site-*".
- [ ] **V19 slew direction + dry cycle (semi-automated alignment).**
      1. In the INDI Control Panel (LX200 OnStep) press West and hold about 10 s: the platform moves in
         the tracking direction (forward along its marks); press East about 10 s and it moves back.
         Pass: both directions are correct and OnStep cuts each press after 10 s (the controller's
         `GUIDE_TIME_LIMIT`; the script re-presses for a longer move).
      2. Indoors on the bench, run `dragon-slew <watch_dir>` with AstroDMx timelapsing into
         `<watch_dir>`. Each cycle must slew, stop and print a cycle line (an indoor solve is not
         required). Pass: the move/stop cycle is clean, and Ctrl-C always stops the mount.
      3. A cycle that prints "the mount did not move: tap Reconnect mount on the Mount screen ..."
         confirms the stale-INDI-session guard (see section 11).
- [ ] **V20 travel camera (alpha).** Everything below is untested on hardware; the rated part is the
      *acceptance*, and a FAIL here only means the travel camera stays off (`--no-travel-cam`).
      1. Print `pi/travel_markers.pdf` at 100 % and check the 50 mm scale bar with a ruler; mount the
         camera on the FIXED base 50-80 cm from the markers (see the travel camera subsection in
         section 7).
      2. `cam -l` (libcamera-tools) lists the `ov5647` camera with its `vc4` pipeline and an
         `ov5647.json` tuning. Pass: the OV5647 appears, so `cam` can be the capture backend.
      3. `dragon-travel led blink --count 5` -> the red LED on GPIO17 blinks five times and ends
         dark. Pass: blink, then dark.
      4. `dragon-travel check-camera --frames 20` -> 20 frames captured via `cam` (or `rpicam-still`
         if a build is installed), no timeout/garbled frame (this is also the check for the creased
         ribbon). Pass: 20 good frames and exit 0 (verified 2026-10-25 on this Pi with the camera
         already connected: 20/20 in 15 s). Exposure: `cam`'s auto exposure tops out near 66 ms; at
         night pass e.g. `--shutter-us 500000 --gain 8` (manual, through a `cam` capture script).
      5. `dragon-travel calibrate start`, move the platform to the far end, `dragon-travel calibrate
         end`, then `dragon-travel calibrate show` and `dragon-travel where`: `position_mm` near
         0 mm at the start and near 130 mm at the end.
      6. Move the platform to a ruler-measured position and compare `dragon-travel where` with it:
         within +/-2 mm, and `off_axis_mm` below 3 mm.
      7. `dragon-travel watch --interval 60`: one line per reading, and a desktop notification when
         the platform reaches an end (Ctrl-C stops it and turns the LED off).
      8. `dragon-preflight` now prints a `travel` line: `PASS at <X> mm (<Y> %), <Z> mm left` when
         the platform is mid-travel, `WARN` at the ends or when off-axis.
      9. `dragon-slew` prints `note: travel camera (alpha) check on: ...` and each cycle logs
         `travel_cam` (`before`/`after` mm and `observed_mm_per_deg`) in `cycles.ndjson`. Move the
         platform near the end of its marks and confirm the next cycle is refused with the reset
         message, then `--no-travel-cam` runs the same cycle on the estimate alone.
- [ ] **V21 direct Ethernet from the Mac (USB dongle + Internet Sharing).** Not yet run on hardware:
      the profile logic was validated in an Arch ARM container (see "Direct Ethernet from the Mac" in
      section 1), but the Mac's dongle, macOS bootpd and the real `end0` are unverified.
      1. **Sharing off.** Cable the dongle to the Pi's Ethernet port and leave Internet Sharing off.
         Within about a minute, `ssh astronaut@astrodragonpi.local 'nmcli -t dev status; ip -br addr
         show end0'` shows `end0` connected on `ADP-direct` with `169.254.x.x/16`. Pass: SSH works
         over the cable with no hotspot, no router and no Internet Sharing.
      2. **Sharing on.** System Settings -> General -> Sharing -> Internet Sharing: share the Mac's
         uplink to the USB LAN adapter. On the Pi, `nmcli con up "Wired connection 1"` ->
         `ip -br addr show end0` shows `192.168.2.x/24` and `ip route` a default via `192.168.2.1`.
         Pass: the Pi has a route off the cable.
      3. With sharing still on, within a minute `chronyc tracking` reports `Leap status : Normal` and
         a small `System time` offset, and `dragon-refresh` exits 0 (IERS table refreshed). Pass:
         both succeed — this is the field clock path.
      4. Switch sharing off with the cable still attached: the Pi keeps running and SSH still works
         (it stays on `ADP-direct` until the next activation). Pass: no manual work for the cable.
      5. Reboot the Pi with sharing on: `end0` comes back on `Wired connection 1` with `192.168.2.x`
         by itself (DHCP wins on priority). Pass: the Pi's IP is back without `nmcli con up`.
- [ ] **V22 SD-card buffer and `dragon-offload`.** (Step 2 runs without the SSD; the rest need it.)
      1. Unplug the SSD and run `dragon-preflight`: the `ssd` line is the WARN "SSD not attached:
         captures go to the SD-card buffer ..." (never FAIL). Plug the SSD back in with an empty
         buffer and it is `PASS ssd: exfat, <n> GB free` again; with files in the buffer it is the
         `run dragon-offload` WARN.
      2. Without the SSD, copy one AstroDMx object folder into `~/adp-buffer/Astrophotography/<date>/`
         and run `dragon-align` on it: the wrapper prints the one-line buffer notice and the output
         appears under `~/adp-buffer/Astrophotography/validation/`. `ADP_VALIDATION=/tmp/x` still wins.
      3. Attach the SSD. Put a few files (and a subdirectory) into
         `~/adp-buffer/Astrophotography/validation/`, then:
         - `dragon-offload --dry-run` lists `would copy ...` and changes nothing;
         - `dragon-offload` copies them to `/Volumes/DragonSSD/Astrophotography/validation/`, prints
           the `manifest: ...` line and removes the buffer copies (empty directories are pruned);
         - `cd /Volumes/DragonSSD/Astrophotography && sha256sum -c <buffer>/.offloaded/<stamp>.sha256`
           verifies every line;
         - a second `dragon-offload` prints `nothing to offload: no files in ...`;
         - `dragon-offload --keep` with one new buffer file copies and verifies it but keeps the
           buffer copy.
      4. Conflict: create the same relative path with different bytes in the buffer and on the SSD;
         the run prints `conflict: ... both copies kept`, exits 1 and changes neither copy.
      5. Detach the SSD and run `dragon-offload`: exit 1 with `error: SSD not attached ...`.
      Pass: every step as described; delete the test files from the SSD afterwards.

**First field night:**

- [ ] **V13** a full plate-solve alignment loop (section 9, field step 5) completes on the Pi with the
      Mac off. Pass: the loop produces a new `validation/<date>_field_<label>/summary.json`.
- [ ] **V14** start an Ekos sequence and disconnect VNC for 10 min. On reconnect, the frame count has
      advanced and PHD2 is still guiding.
- [ ] **V15 (Mac decision)** AstroDMx SER capture, 60 s at 1920x1080 RAW8; record the fps and dropped
      frames. If it is below the Mac at the same ROI, section 1 keeps full-resolution planetary on the
      Mac and marks Pi planetary as ROI-only.

### Before any update (`dragon-snapshot`)

`update-astroarch` / `pacman -Syu` is the one operation that can break the whole field setup, and the
pending Plasma 6.8 update does (section 9). Take a snapshot first: it is a few MB on the SD card and
holds everything needed to put the Pi back.

```sh
sudo dragon-snapshot pre-update     # -> /home/astronaut/adp-snapshots/<UTC>_pre-update/
dragon-snapshot --list              # what is there, with sizes (no sudo needed)
```

A snapshot contains `pacman -Q` (every package with its version) and `pacman -Qm`, a tar of `/etc`
(including `shadow`/`gshadow` and the ssh host keys), the `/boot` firmware config (`config.txt`,
`cmdline.txt`), `/usr/local/{bin,share/astrodragonpi}`, `/var/lib/astrodragonpi`, astronaut's
`.config/{kstars*,PHD2*,astrodragonpi,kwinrc}`, `.indi` and `.local/share/kstars` (astrometry index
files excluded — they are ~2.5 GB and an update never touches them), plus a `README.txt` with the
restore steps. The newest 5 are kept; older ones are pruned when a new one is taken. Snapshots are
`0750 root:astronaut`, so `astronaut` can list and read them but only root writes them (deliberately
not in the `NOPASSWD` list, so it stays password-sudo). This is not a system image: a full image
backup is AstroArch's `backup-astroarch` (it wants a 64 GB disk).

**Before any update:**

1. `sudo dragon-snapshot pre-update`. Pass: the snapshot path and size are printed, and the last line
   points at its `README.txt`.
2. Only once the hold in section 9 is lifted: run `update-astroarch` in Konsole (or `sudo pacman -Syu`),
   never in the field, and at least a day before a session.
3. Bench checks **V2-V6** above plus `dragon-preflight`. Pass: no FAIL, Ekos connects, captures and
   PHD2 guides.
4. If it went wrong, in this order: `astro-rollback-full` (INDI + KStars back to the pinned versions,
   needs internet), then a single package out of the pacman cache (`sudo pacman -U
   /var/cache/pacman/pkg/<package>-<old version>-aarch64.pkg.tar.zst`, so do not `paccache` before you
   are happy with the update), then the snapshot's own files following its `README.txt`, and finally
   `sudo bash ~/astrodragonpi/provision.sh`.

*Not yet run on the Pi: creating a snapshot needs sudo, so the script was exercised in an Arch ARM
container instead (fake `/etc`, `/boot` and home content, retention, `--list`); `--list` and the
"run with sudo" refusal were verified on the Pi itself.*

## 6. Ekos / PHD2 / AstroDMx setup

### Ekos profile `ADP Platform`

- Mode Local. Mount `LX200 OnStep`. Camera 1 `SVBONY CCD`. Guider `--`.
- Guiding `PHD2` (`localhost`, `4400`). Auto-connect on. INDI Web Manager off.

Pass: the profile starts and PHD2 connects.

### Never add the INDI `GPSD` driver to the profile (measured 2026-11-17)

The INDI `GPSD` driver (libindi 2.2.x) **disables NTP on every connect, before it loads its saved
config**: the journal order is "NTP is active; disabling for GPS time authority" → systemd-timedated
"Disabling unit chronyd.service" → chronyd exits → "Loading device configuration" → the saved
`System Time = Never` is applied too late. So "System Time = Never keeps chrony in charge" was
false; the driver must not be in the ADP Platform profile (it is not). If it ever was: remove it,
then run `sudo timedatectl set-ntp true`. `dragon-preflight --only clock` now WARNs "chrony is off
(…): sudo timedatectl set-ntp true" instead of a quiet PASS "from DS3231" when this happens, and the
app's clock detail says "from DS3231, but chrony is off: sudo timedatectl set-ntp true".

With no INDI GPSD, KStars/INDI no longer receive the location from INDI: the **app pushes the night
site to the mount** instead — INDI `LX200 OnStep.GEOGRAPHIC_COORD` (LAT/LONG/ELEV, LONG in 0–360
east, the same readback V17 step 4 checks) whenever the site is GPS and the mount is reachable:
after an automatic adoption, after **Use current location**, and after every **Start Ekos / Restart
KStars / Reconnect mount** (Ekos re-pushes KStars' own site on connect, so the app's push comes
after it; `status.site.pushed_at` / `mount_match` report the result). KStars' own sky-map location
is **not** pushed — the app's D-Bus path (a `dbus-send` wrapper) cannot introspect `setGPSLocation`
— so it keeps whatever was saved in KStars settings. **Not yet exercised on the Pi** (V17 steps
4/5).

### Mount (INDI Control Panel -> LX200 OnStep)

- Connection: Serial, port `/dev/onstep`, baud `115200` (Config.h `SERIAL_A_BAUD_DEFAULT 115200`).
- Options: "Use Pulse Cmd" On, then Options -> Save.
- Phase 1: KStars must send time and location **to the devices**, so the mount gets the selected
  KStars site. In KStars 3.8.4 the switch is **Ekos → Mount tab → Sources: Time = KStars, Location =
  KStars** (both ticked by default; verified 2026-11-08: the mount received `TIME_UTC` and the site on
  connect). This is required, not cosmetic: OnStepX (10.28w, measured 2026-11-07) **rejects pulse
  guides with error 20 (`CE_SLEW_ERR_OUTSIDE_LIMITS`) until it has been sent a date, time and site**,
  because its limits stay disabled until then. Manual W/E motion (what `dragon-slew` uses) works
  regardless. The E4 forgets the time at every power-up (it reads 2000-01-02), so the push must happen
  on each connect.
- Phase 2: leave the same Ekos Mount **Sources** box at Time = KStars, Location = KStars. Do not choose
  GPSD there: that needs the INDI `GPSD` driver, which turns NTP off (previous section). The app pushes
  the GPS site to the mount instead. After a GPS fix, check INDI Control Panel -> LX200 OnStep -> Site Management: latitude/longitude
  should match `cgps -s` within 0.01 deg. If they do not, type the GPS coordinates into that panel
  once per site and click Set (OnStep stores the site).

- **Hour-angle limits in the E4 firmware — fixed 2026-11-13 (`AXIS1_LIMIT_MIN -360`,
  `AXIS1_LIMIT_MAX 360`).** OnStep counts hour angle from power-on and knows nothing about rewinding
  the platform, so the original `AXIS1_LIMIT_MAX 90` stopped tracking after about **6 hours**
  (`Under Pole Limit Exceeded`, `Tracking` Idle, RA frozen; seen 2026-11-13 about 5.9 h after power-on,
  and neither Start Ekos nor Restart KStars cleared it). The E4 was reflashed with both limits widened
  (2026-11-11 `MIN -360`, 2026-11-13 `MAX 360`; sha256 in `toolkit/platform_controller/HISTORY.md`) and
  the six-hour acceptance passed: **719 of 719 samples (every ~30 s from 19:07:14 to 01:35:58 UTC, 6 h 29 min)
  showed OnStep `Tracking` with no error** (bench check B24). If tracking still stops, the app raises one error
  alert `tracking_lost`: "The mount stopped tracking: <OnStep's error>. Stars will trail. Rewind the
  platform, tap Reset mount position on the Mount screen, then tap Start Ekos (power-cycle the E4 only
  if that fails)" (for a limit error), and `status.mount.error` /
  `detail` show why. **Reset mount position** (Mount screen) clears OnStep's position count without a
  power cycle (bench check B29). Field rule: **after any mount or camera unplug or power blip, tap Restart KStars.**

Pass: the mount connects at 115200 and answers moves (V3).

### Main camera (SV705C: INDI control panel)

- **White balance 128 / 128 / 128, saved with Options -> Save — done 2026-11-14.** The SV705C driver
  multiplies the raw data by these three numbers (the default here was 193 / 128 / 270). Measured
  2026-11-13, same scene, gain 100: at 193/128/270 red and blue used only 66 % and 48 % of the levels and
  the channel ratios were skewed (R/G 2.03, B/G 0.92); at 128/128/128 every level is used. Set live on
  2026-11-14 05:09 UTC and saved into `~/.indi/SVBONY CCD SV705C_config.xml`; a 0.01 s test frame
  (`2026-11-14/wbcheck/00h18m45s`, gain 260) uses 100 % of the 12-bit levels in all four Bayer channels
  with black levels 43/44/41/43. A baked-in white balance costs real signal and cannot be undone in
  Siril. **Darks and flats taken before 2026-11-14 05:10 UTC do not match new lights — retake them.**
  The app's colour live view and preview do their own white balance and are not affected.
- **Gain 260, offset 10: keep them (measured on the Pi 2026-11-13, sensor in a dark room, 0.01 s, 12-bit
  units, green channel).** Read noise is 5.80 at gain 240 and 6.28 at 250, then 1.95 at 255, 2.00 at 260,
  2.27 at 270, 2.49 at 280, 3.09 at 300 and 3.70 at 320: the sensor's low-noise (high conversion gain) mode
  switches on between gain 250 and 255, so 260 is correct and **never go below 255**. Offset 10 gives a
  black level of 40 with no pixels at zero at gain 260. A 30 s dark at gain 260 has a mean of 152 (about
  3.7 units per second of dark signal on this uncooled sensor) and 2.5 % of pixels above 200, so take
  matching darks the same night.

Pass: after a restart of the INDI driver the panel still reads 128 / 128 / 128.

### Optical trains

- `Main`: mount LX200 OnStep, scope "200P" 203 mm / **1196 mm** (ASTAP-measured), reducer 1.0, camera
  SVBONY CCD.
- `Guide`: scope "SV106" 50/190 mm, no camera (PHD2 owns the ASI120MM).

Pass: a Main solve reports about 0.5001 arcsec/px.

### KStars sites

Enter home (your own latitude) and the park as fallbacks for when the GPS has no fix. Pass: both appear
in the site list.

### Ekos Capture

FITS, RAW16, directory `/Volumes/DragonSSD/Astrophotography/ekos` with the default placeholder
format. This keeps Ekos subs out of the AstroDMx `<date>/<object>/<HHhMMmSSs>` tree. Sequence blocks
of at most 60 min (the operating travel is about 71 min between resets). Pass: V5.

### Sequences

The 12 ready-made sequences live in the repo at `pi/sequences/*.esq` and are installed into
`~/adp-sequences/` by **provision step 20** (section 5). They are managed like configuration files:
a file you edit in Ekos is **kept** at the next provisioning run; one you never touched follows the
repo. To get the repo version of a file back, delete (or rename) it on the Pi and run provision
again. The installed sha256s are in `/var/lib/astrodragonpi/adp-sequences.sha256`. The app lists
`*.esq` files directly in `~/adp-sequences/` (plus any extra folder you add), never subfolders.

All 12 use **gain 260, offset 10, bin 1×1, full frame, FITS RAW16** and the file pattern
`/%t/%T/%t_%T_%e_%D`, so a frame lands at `ekos/<target>/<Type>/` as
`<target>_<Type>_<exposure>_<date>T<time>_<n>.fits` — for example
`nebula_Light_30_secs_2026-11-14T05-18-46_001.fits`. Exposure and date-time are in the name now, so
two nights of darks, or two different exposures, never mix in one numbered series. The target typed
in the app at start replaces the file's placeholder target.

| File | Target | Type | Exposure | Count | ≈ min |
|---|---|---|---|---|---|
| `template.esq` | `bench` | Light | 1 s | 3 | 0.2 |
| `test-5s.esq` | `test` | Light | 5 s | 10 | 1.4 |
| `bb-30s.esq` | `broadband` | Light | 30 s | 90 | 49.8 |
| `nb-30s.esq` | `nebula` | Light | 30 s | 90 | 49.8 |
| `nb-60s.esq` | `nebula` | Light | 60 s | 45 | 47.4 |
| `bright-hdr-10s.esq` | `bright-hdr` | Light | 10 s | 150 | 33.0 |
| `bright-hdr-2s.esq` | `bright-hdr` | Light | 2 s | 60 | 5.2 |
| `cal-darks-30s.esq` | `darks-30s` | Dark | 30 s | 30 | 16.6 |
| `cal-darks-60s.esq` | `darks-60s` | Dark | 60 s | 30 | 31.6 |
| `cal-darkflats.esq` | `darkflats` | Dark | 30 s | 30 | 16.6 |
| `cal-flats-uvir.esq` | `flat-uvir` | Flat | 1 s | 30 | 2.1 |
| `cal-flats-sv220.esq` | `flat-sv220` | Flat | 1 s | 30 | 2.1 |

The `≈ min` column is `count × (exposure + 3.2 s)` — the estimate the app shows and the one the
travel check uses (it does not add dither time, which is a few seconds per frame). Each Light file
stays under the 60-minute block rule. Dark, flat and bias jobs are never refused for travel: they do
not need the platform.

**First night:** run `test-5s` first and read the background level, then `bb-30s` or `nb-30s` for the
real target. **Skip 60 s subs and the flats** on night one (flats need an even light source and have
to be retaken after any camera change); take `cal-darks-30s` **capped** while packing up — matching
darks from the same night matter because the sensor is uncooled and reports no temperature. A "50 min"
Light file takes longer in practice: the estimate already counts 3.2 s per frame, but dither settles
add a few more seconds each, so start it early enough in the travel window.

### Ekos Align

- StellarSolver. At home, Options -> Index Files -> download every index Ekos marks as required for
  `Main` (32x18 arcmin; expected 4204-4208).
- Solver action "Nothing". It is used for framing only; polar alignment uses section 7 or PHD2.

Pass: a solve succeeds and reports ~1196 mm focal length.

### Ekos Guide (dithering)

- **Set on 2026-11-14: `DitherEnabled true`, 3 px every 5 frames, settle threshold 1.5 px, timeout
  45 s, "abort autoguide on failure" off.** KStars' default is off (measured 2026-11-13:
  `DitherEnabled false`, `DitherPixels 2`, `DitherFrames 1`, `DitherSettle 0`), so set it by hand in
  KStars (VNC): Ekos -> Guide -> Options -> Dither. The live KStars options now read
  `DitherEnabled true`, `DitherPixels 3`, `DitherFrames 5`, `DitherThreshold 1.5`, `DitherTimeout 45`,
  `DitherFailAbortsAutoGuide false`, and the four non-default keys are in `~/.config/kstarsrc`
  (`DitherSettle` stays 0: 1.5 px is the settle threshold). 3 guide pixels is about 12 arcsec, about
  24 px on the main camera. PHD2 is already set to dither RA only (section below).
- Test it: run a sequence of five or more frames with PHD2 guiding on a real star. The capture state
  must show "Dithering" after frame 5 and PHD2 must settle again. **No dither has been seen yet** — it
  needs a star, so this remains a first-night check.

### PHD2

- Export profile `ASI120 guide` on the Mac and import it on the Pi.
- Camera `ZWO ASI Camera`. Mount `INDI Mount` -> `localhost:7624`, device `LX200 OnStep`.
- Keep 190 mm, 3.75 um, guide speed 0.5, Dec Off.
- Advanced -> Global -> Dither "RA only" (`DitherRaOnly=1`, set 2026-11-12).
- **"Use Dec compensation" off** (`UseDecComp=0`, done 2026-11-14). It scales pulses by the Dec the
  mount reports, which is wrong until Where am I -> Sync Ekos.
- Rebuild the dark library indoors (0.5-6 s x10). **Built 2026-11-17** (capped, indoors):
  `~/.phd2/darks_defects/PHD2_dark_lib_2.fit`, ten exposures 1-6 s at 1280x960, `AutoLoadDarks=1`.
  Rebuild it if guide frames on a cold night look speckled with hot pixels (the ASI120MM is uncooled).

Pass: V3 and V4.

### AstroDMx (Pi)

- Capture root `/Volumes/DragonSSD/Astrophotography`, with the same folder and filename options as on
  the Mac (it must produce `<YYYY-MM-DD>/<object>/<HHhMMmSSs>/` with `*__data.fits` + `*_log.txt`).
- FITS 16-bit, RAW 16.
- Alignment preset (the 2026-10-24 values from the `north-align` log): exposure 1 s, gain 260, offset
  10, Timelapse = 5 frames per burst, 2 bursts, 1 every 5 m 0 s.
- The Pi camera (CSI ribbon) is **reserved for the travel camera** (section 7): never select it as an
  AstroDMx capture device or a second Ekos camera in a profile. AstroDMx here drives the SV705C over
  USB only, so the alpha travel camera can keep reading the platform while a timelapse runs.

AstroDMx's equipment settings on the Pi have focal length and aperture the wrong way round: its FITS
carry `FOCALLEN 203`, `APERTURE 1196`. Harmless for solving (the wrappers pass ASTAP `-fov`), but fix
both in AstroDMx's equipment dialog. For the alignment captures only, `dragon-capture` (section 7)
drives the SV705C through INDI and writes this same tree with no AstroDMx running.

Pass: V6.

### SV705C hand-off

- Ekos -> AstroDMx: stop the sequence, INDI Control Panel -> SVBONY CCD -> Disconnect, then connect
  in AstroDMx.
- AstroDMx -> Ekos: disconnect in AstroDMx, then Connect in the INDI panel.

Pass: the camera opens in both applications in turn.

### Without the DragonSSD (SD-card buffer)

The DragonSSD is the capture medium and the long-term store, but it is not needed to run a night:
the Pi keeps an SD-card buffer at `~/adp-buffer/Astrophotography/` with the same tree as the SSD
(`<YYYY-MM-DD>/<object>/<HHhMMmSSs>/` for AstroDMx, `ekos/` for Ekos subs, `validation/` for the
plate-solve outputs), and `dragon-offload` moves it onto the SSD when it is attached again.

**What works without the SSD:** INDI/Ekos, PHD2, AstroDMx, plate solving (the toolkit and the D80
database live on the Pi), the `dragon-*` alignment tools with their outputs in the buffer, the
travel camera, phone control, and `dragon-preflight`.

**What does not:**

- Ekos and AstroDMx keep the configured DragonSSD paths; without the SSD point them at the buffer
  and switch back when it returns:
  - AstroDMx capture root: `/home/astronaut/adp-buffer/Astrophotography` (same
    `<YYYY-MM-DD>/<object>/<HHhMMmSSs>/` layout).
  - Ekos Capture directory: `/home/astronaut/adp-buffer/Astrophotography/ekos`.
- No long-term storage: the buffer shares the SD card with the OS. Preflight's buffer-hours estimate
  (16.8 MB per SV705C 1 s RAW16 sub) shows two figures: one sub per minute (an Ekos sequence,
  ~1 GB/h) and one sub per second (the worst-case alignment-timelapse burst rate, ~60 GB/h).
  Offload and clear it promptly.
- Toolkit sync is Mac-only either way: `bash mac/dragon-sync.sh` on the Mac (same network as the Pi)
  pushes the repo's `toolkit/` and runs `dragon-sync` on the Pi. The SSD is never read by it.
- `dragon-shutdown` has nothing to unmount (it says "SSD not mounted; nothing to unmount.").

**Validation outputs.** `dragon-align`, `dragon-slew` and `dragon-watch` choose the validation root
themselves: `/Volumes/DragonSSD/Astrophotography/validation` when the SSD is an exfat mount with a
writable tree, otherwise `<buffer>/validation`. In the buffer case they say so in one line at start:

```
SSD not attached: writing to the SD-card buffer /home/astronaut/adp-buffer/Astrophotography/validation; run dragon-offload when the SSD is back
```

`dragon-solve` has no default output, so pass it a buffer path yourself
(`--output ~/adp-buffer/Astrophotography/validation/<name>`). `ADP_VALIDATION=<dir>` overrides the
choice for the three wrappers; raw-dir arguments are ordinary paths, e.g.
`dragon-align ~/adp-buffer/Astrophotography/<date>/north-align --hint-ra 5.29 --hint-dec 45.9`.

**What preflight says.** No SSD (WARN, never FAIL):

```
WARN  ssd: SSD not attached: captures go to the SD-card buffer /home/astronaut/adp-buffer/Astrophotography (98 GB free ≈ 100 h of SV705C 1 s subs at 1 sub/min, 1.7 h at 1 sub/s); Ekos/AstroDMx capture dirs must be set to the buffer path, no long-term storage, toolkit sync needs mac/dragon-sync.sh
```

With the SSD attached and files waiting it WARNs instead of PASSing:

```
WARN  ssd: exfat, 41 GB free; 12 files / 0.2 GB in the SD buffer: run dragon-offload
```

**`dragon-offload`** (Pi, with the SSD attached):

```sh
dragon-offload [--dry-run] [--keep]
```

It copies everything in the buffer to `<SSD>/Astrophotography` at the same relative paths, verifies
every copy by sha256, writes a manifest at `<buffer>/.offloaded/<UTC>.sha256`, and only then deletes
the buffer files whose SSD copy verified (empty directories are pruned; `.offloaded` is kept). Each
copy is written as `<file>.adp-partial.<pid>`, synced to the disk, verified and only then renamed to
its real name, so a power or USB drop cannot leave a truncated file that looks finished; the next run
removes such leftovers (2026-12-24). Only one run at a time can work on a buffer: a second one
exits 1 with "another dragon-offload is running". An
existing SSD file with different content is a conflict: it is reported, both copies are kept
untouched, and the run exits 1 for you to resolve. A buffer file modified in the last 10 s may
still be being written by a capture, so it is skipped (`skipped <path>: modified N s ago …`), left in
the buffer and counted in a final `skipped:` line; rerun when the capture has finished (exit status
unchanged). `--keep` verifies (and writes the manifest) but
deletes nothing; `--dry-run` prints the plan and changes nothing; a refusal (SSD absent or not
writable) exits 1 and usage errors exit 2. Verify a manifest later from the SSD with
`cd /Volumes/DragonSSD/Astrophotography && sha256sum -c <buffer>/.offloaded/<stamp>.sha256`.

## 7. Plate-solve alignment on the Pi

Both wrappers run the toolkit from a pinned local copy at
`/home/astronaut/astrodragonpi-toolkit/current/stars/2026-10-06/analysis`. The source of truth is
`toolkit/` in this repo, and the copy on the Pi changes only when the Mac pushes it with
`bash mac/dragon-sync.sh` (which rsyncs the toolkit to the Pi's `incoming/` and runs `dragon-sync`
there) — and only after the self-test passes. The SSD is never the sync source; validation outputs go
there whenever the SSD is attached (without it they go to the SD-card buffer, section 6).

Both run with `PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg` and
`uv run --offline --no-project --python 3.14 --managed-python --with numpy==2.5.3 --with astropy==8.0.1` (the
pins for `platesolve_alignment.py` in `docs/agents/toolkit/platesolve.md`). `_astropy()` sets `iers.conf.auto_download = False` and
`iers.conf.auto_max_age = None`, so solving works offline in the field on IERS predictions (see the
`platesolve` preflight check and section 9).

**`--site-gps` (both wrappers):**

- If the arguments contain `--site-gps`, it is removed, `dragon-gps` runs, and its stdout is
  appended to the arguments. If `dragon-gps` exits non-zero, the wrapper exits with its code.
- `--site-gps` together with any `--site-lat/--site-lon/--site-height` prints "use either --site-gps
  or --site-*" and exits 2.
- Without either option, the toolkit's balcony `SITE_DEFAULTS` applies as before.
- **From the phone**, a slew/watch/align (timelapse) job the app starts passes the night site set on
  the Align screen as explicit `--site-lat/--site-lon/--site-height` (watch: no height) — see section
  8. The app never runs `dragon-gps`: the server reads gpsd itself (a background probe) for the
  Site row and `status.gps`.

### `dragon-solve`

A pass-through to the supported CLI, so all of `platesolve_alignment.py`'s behaviour is the toolkit's
(new-output refusal with exit 2, solving copies, `results:`/`report:` lines, exit 0 if
`status == "ok"` else 1). If `$ANALYSIS/platesolve_alignment.py` is missing it prints "error: no Pi
toolkit at $ANALYSIS: run mac/dragon-sync.sh on the Mac" and exits 1. It does not `cd`, so relative
`--frame-*` paths resolve from your current directory.

Synopsis:

```sh
dragon-solve --mode {slew,tracking} --output <NEW_DIR> \
  (--frame-a "<A>.fits" --frame-b "<B>.fits" [--frame-c "<C>.fits"] | --wcs-a ... --wcs-b ... | --log-a ... --log-b ...) \
  [--hint-ra H --hint-dec D | --blind] [--solve [all|a|b|c|both]] [--plan] \
  [--site-gps | --site-lat X --site-lon Y --site-height Z] \
  [--astap-bin PATH] [--astap-db DIR] [--solve-timeout S] \
  [--l-az-mm MM --l-alt-mm MM --feet-adjustable yes|no|unknown [--geometry-update]] [--geometry-file PATH]
```

Every other `platesolve_alignment.py` flag (`--commanded-slew`, `--confirm-within-marks`,
`--marked-travel-deg`, `--observing-setup`, `--active-steps-per-degree`, `--active-source`,
`--sign-attested`, `--jump-check`, `--width`, `--height`, ...) passes through unchanged.

Three-frame check from the "Three-Frame Mode" example in `docs/agents/toolkit/platesolve.md`, Pi paths unchanged:

```sh
dragon-solve --mode tracking \
  --frame-a "<A original>.fits" --frame-b "<mid original>.fits" --frame-c "<C original>.fits" \
  --hint-ra 18.8953 --hint-dec 33.1678 --solve \
  --site-lat 45.45570000000000 --site-lon -71.15000000000000 --site-height 400 \
  --output /Volumes/DragonSSD/Astrophotography/validation/<new-name>
```

Use `--site-gps` instead of the three site flags when the GPS has a 3D fix. Pass: `results:` and
`report:` lines printed, exit 0 or 1 per the tool's own checks (V8).

### `dragon-align`

```sh
dragon-align <raw_object_dir> (--hint-ra H --hint-dec D | --blind) \
  [--site-gps | --site-lat X --site-lon Y --site-height Z] [--label NAME] \
  [--l-az-mm MM --l-alt-mm MM --feet-adjustable yes|no|unknown [--geometry-update]] [--geometry-file PATH]
```

1. `--label NAME` is pulled out of the arguments (default `basename <raw_object_dir>`), the
   `--site-gps` expansion runs, and everything else passes through unchanged.
2. `<raw_object_dir>` must be an existing directory; otherwise exit 2.
3. Date = the name of the raw dir's parent if it matches `^[0-9]{4}-[0-9]{2}-[0-9]{2}$` (AstroDMx
   layout `<date>/<object>/<HHhMMmSSs>`), else `date +%F`.
4. `OUT=/Volumes/DragonSSD/Astrophotography/validation/<date>_field_<label>`. If it exists it prints
   "refused: $OUT exists; pass --label <new name>" and exits 2, so an existing output is never
   overwritten.
5. It creates `$OUT/scripts`, copies a fresh `solve_timelapse.py` there, runs it with the passthrough
   arguments through `tee $OUT/console.txt`, and exits with the Python exit status. If
   `solve_timelapse.py` exits 2 (usage error / fewer than two bursts) before any solve output exists,
   the wrapper removes the fresh output directory so the same `--label` can be retried.
6. It prints `summary: $OUT/summary.json` (or "no summary written; see $OUT/console.txt" if the
   solver crashed).

Pass: exit 0 and 10/10 frames solved on the `north-align` replay (V7); the same command twice is
refused the second time.

### Headless burst capture: `dragon-capture` (no AstroDMx)

A third route for the alignment captures. `dragon-capture` drives the SV705C directly through INDI
(the INDI server Ekos already runs) and writes the frames into AstroDMx's own
`<date>/<object>/<HHhMMmSSs>/` tree with the same `*__data.fits` names, so `dragon-slew`,
`dragon-watch` and `dragon-align` read them unchanged. The Pi tool is `burst_capture.py` (installed by
`provision.sh`); `dragon-capture` is the thin wrapper.

```sh
dragon-capture <object> [--exposure 1] [--gain 260] [--offset 10] [--frames 3] [--interval 15] \
  [--bursts 0] [--camera "SVBONY CCD SV705C"] [--driver indi_svbony_ccd] [--host localhost] \
  [--port 7624] [--no-start-indi] [--json]
```

- **Presets** (the wrapper defaults already match the tools' shapes):
  - `dragon-slew` (fast path): the defaults — 3 × 1 s frames per burst, one burst every 15 s
    (`dragon-capture slewtest`).
  - `dragon-watch`: `--interval 240` (3 × 1 s every 4 min).
  - `dragon-align`: `--frames 5 --bursts 2 --interval 300` (the 2026-10-24 alignment preset).
  - `--bursts 0` (the default) runs until Ctrl-C — a dropped SSH session (SIGHUP) or SIGTERM stops it
    the same way; any other value stops after that many bursts.
- **Output.** Frames land in
  `<root>/<local YYYY-MM-DD>/<object>/<HHhMMmSSs>/<object>__NNNNNN__HH-MM-SS__data.fits`, one burst per
  folder, the six-digit index continuing across bursts and runs (it reads the highest index already in
  the object folder). Each frame is written to a hidden `.partial` file and renamed into place, and is
  validated with the toolkit's own `tp.frame_metadata` before it counts, so a reader never sees a
  half-written frame. The whole burst is built in `<date>/.dragon-capture-staging/<object>/<HHhMMmSSs>/`
  and renamed into `<object>/<HHhMMmSSs>/` only when it ends, because the alignment tools treat a burst
  folder as finished once its newest frame is 8 s (`BURST_QUIET_S`) old; a burst that got no frames is
  never published. The header carries the same facts as an AstroDMx frame (RAW16, BITPIX 16,
  `ROWORDER=TOP-DOWN`, `BZERO 32768`, UTC `DATE-OBS`). One JSON record per burst is appended to
  `<object>/capture.ndjson` (burst folder, the frames with their names and sizes, failures, and
  `"interrupted": true` for a burst cut short by Ctrl-C/SIGHUP/SIGTERM); `--json` also prints each
  record plus a final `summary` line (`"status": "interrupted"` for an interrupted run).
- **Capture root.** The same rule as the other tools: `/Volumes/DragonSSD/Astrophotography` when the
  DragonSSD is an exfat mount with a writable tree, otherwise `~/adp-buffer/Astrophotography` with a
  one-line stderr notice. `ADP_CAPTURE_ROOT` overrides it (used by the tests).
- **Camera sharing.** `dragon-capture` uses the INDI server already running (e.g. Ekos's) on
  `localhost:7624`; the SV705C may stay connected in Ekos. It must **not** be open in AstroDMx, and
  **no Ekos capture sequence may run at the same time** (the driver drops an exposure sent while it is
  still finishing the previous frame — measured 2026-11-08). With no server listening it starts
  `indiserver indi_svbony_ccd` for the run and stops it again; `--no-start-indi` refuses instead.
  Between frames it waits for `CCD_EXPOSURE` to return to Ok. A camera left Busy by an interrupted run
  is aborted (repeatedly, on exit and before the next first frame — the SV705C ignores an abort that
  arrives while it is still finishing a readout); if it stays Busy it stops with exit 1 and tells you
  to Disconnect/Connect `SVBONY CCD SV705C` in the INDI Control Panel.
- **Exit codes.** 0 done, 1 runtime failure (INDI/camera, a frame write error such as a full disk, or
  3 frame failures in a row), 2 usage, 130 Ctrl-C/SIGHUP/SIGTERM (an interrupted run still appends its
  burst record and prints the summary).
- **Two-terminal use with `dragon-slew`.** In one SSH session start the capture:
  ```sh
  dragon-capture slewtest
  ```
  and in a second session point the wrapper at the folder it printed (`watch dir: …`):
  ```sh
  dragon-slew /Volumes/DragonSSD/Astrophotography/<date>/slewtest --label slewtest
  ```
  (without the SSD: the same path under `~/adp-buffer/Astrophotography/`). The solver needs each burst
  in its own finished folder: a burst folder appears in `<watch_dir>` only after its last frame is
  written (the staging rename above), so a burst is never published half written.
- **Limitation.** `dragon-capture` writes **no** fake AstroDMx `*_log.txt`, so the toolkit's
  tracking-session analysis (`tracking_capture.capture_manifest`, which needs a log with
  `Application = AstroDMx Capture`) still needs real AstroDMx captures. Only the alignment tools
  (`dragon-slew`/`dragon-watch`/`dragon-align`) are covered here.

Verified on the Pi **2026-11-08**: 2 bursts × 3 frames through the real SV705C, all 16 819 200 B (the
AstroDMx size), and the toolkit found both bursts (`pw.discover_bursts`, 3 frames each, `frame_ready`
True, `tp.frame_metadata` OK). **Not yet verified:** an on-sky plate solve of `dragon-capture`'s own
frames (the 2026-11-08 run was on the bench).

### `dragon-whereami` (Where am I?)

One frame in, one pointing out (toolkit T10, the app's Where am I button). It solves **one** frame —
the FITS path on the command line, or a fresh 1 s frame captured through
`dragon-capture whereami --frames 1 --bursts 1 --json` when no path is given — with the toolkit's own
`tp.solve_frame` (copy-only, raw file and directory listing verified unchanged; no solver code lives
in the Pi tool) and writes the result to a new `validation/<today>_whereami_<label>/`.

```sh
dragon-whereami [<fits>] (--hint-ra H --hint-dec D [--radius-deg R] | --blind) \
  [--label NAME] [--json] [--name-check astrodmx|ekos]
```

- **Hints.** A hinted solve searches a **30° radius** by default; `--radius-deg` is the ASTAP `-r`
  search radius (the app's hint ladder uses 10° per attempt, so a wrong hint fails fast), and a
  hinted solve that fails exits **1** quickly. `--blind` (about 3 min on the Pi, hot) is the last
  resort only. Exactly one of hints/`--blind` is required; `--radius-deg` with `--blind` is exit 2.
- **Name check.** `<fits>` must be an original capture: an AstroDMx frame by default, or an **Ekos**
  frame (`Light_001.fits`, or a new-style `<target>_Light_…_001.fits` from `pi/sequences/`; pass
  `--name-check ekos`) so a running sequence's newest frame can be solved without touching the camera.
  `r_*` and `._*` are refused either way, and KStars's
  `/tmp/mcp_cache_*.fits` does not match either rule — the frame solved is always the original.
- **Output.** `OUT=/Volumes/DragonSSD/Astrophotography/validation/<today>_whereami_<label>/` (SSD, or
  the SD-card buffer with the usual one-line notice; `ADP_VALIDATION` overrides both). The date is
  the run date and the default label is the wall-clock time (**HHMMSS**), so two taps never collide;
  an existing `OUT` is refused (exit 2). `OUT` holds `whereami.json` (spec 09 section 5.11 fields
  `ra_h`, `dec_deg`, `rotation_deg`, `scale_arcsec_px`, `solve_s`, `hint_source`, `attempts`,
  `frame`, `frame_source`, `solved_at`, `nearest`, `target_offset`, plus `status`/`reason`/
  `prerequisites`/`limitations` and the toolkit's `measured`/`computed`/`assumptions` labels),
  `solves/` (the byte-verified copy + ASTAP's `.wcs`/`.ini`) and `scripts/where_am_i.py` +
  `console.txt`. `--json` prints the same JSON as the **last stdout line**.
- **Exit codes:** 0 solved; 1 runtime failure (capture or solve — a failed solve still writes
  `whereami.json` with `status: fail`); 2 usage/refusal (the fresh output dir is removed so the same
  label can be retried); 130 Ctrl-C.
- **Rotation** is the position angle of the image +x axis, degrees east of north, from the ASTAP CD
  matrix. The solve describes the pointing **until the Dob is moved by hand** on the platform;
  tracking, slews and nudges are followed by the app through the mount's RA (spec 09 section 3.7).
- Test-only env overrides: `ADP_ANALYSIS`, `ADP_TEMPLATE` (where_am_i.py copy source),
  `ADP_VALIDATION`/`ADP_SSD_ROOT`/`ADP_BUFFER` and `ADP_CAPTURE_CMD` (replaces `dragon-capture`;
  tests point it at a stub, never at the real camera).

Measured on the Pi **2026-11-08** (north-align fixture, `00h25m41s` frame 1, Pi 74→84 °C without a
heatsink): good hint **2.7–2.9 s** wall / 1.6 s solve; hint 10° off **8.9–9.0 s** / 7.8 s; hint 25°
off at the default 30° radius **35.0 s / 33.9 s** on the first run and **37.3 s / 36.1 s** on a
second run at 84 °C; hint 25° off with `--radius-deg 10` **fails in about 8 s** (exit 1, `-r 10` in
the recorded command). All solves agree on RA **5.29175 h**, Dec **+45.9430°** (rotation +61.22°,
scale 0.4998″/px). An Ekos-named copy of the same frame solved in 1.7 s with `--name-check ekos` and
was refused (exit 2) without it; re-running a used label is refused (exit 2); a stubbed capture run
solved the captured frame (`frame_source: capture`). The toolkit fixture replay with the T11 keywords
is unchanged (10/10, θ 1.2068°, pole error 9.0088°).

### Semi-automated alignment: `dragon-slew` (fast path)

AstroDMx keeps capturing into `<watch_dir>`; while it runs a timelapse of 1 s frames, **3 frames per
burst, one burst every 15 s** (tracking on; each burst lands in its own `<HHhMMmSSs>` folder, which the
solver needs: it refuses frames whose folder is still being written), this wrapper slews the mount with
INDI `MOTION_WEST`/`MOTION_EAST` presses and
then measures the before/after A–B pair. The analysis is `polar_watch.py`'s own slew-pair rules: the
before/after pair is treated as a platform rotation (the tracking-rate check is bypassed for a slew
pair), and the advice is the **one full heading + tilt move** — the mm and direction to move, not a
halved correction. **Apply ONE full move per cycle** (this is polar_watch's policy, not
`dragon-align`'s halving-over-2° rule). `dragon-capture` above writes exactly this burst shape into
`<watch_dir>` when you would rather not run AstroDMx (`dragon-capture <object>` in one session).

```sh
dragon-slew <watch_dir> [--label NAME] [--hint-ra H --hint-dec D] [--slew-deg 6] [--first west|east] \
  [--frames 3] [--settle-s 5] [--site-gps | --site-lat X --site-lon Y --site-height Z] \
  [--mount "LX200 OnStep"] [--rate-element 6] [--geometry-file PATH] [--travel-deg 17.8] \
  [--travel-cam | --no-travel-cam] [--mm-per-deg 7] [--app --control FILE [--events FILE]]
```

- `<watch_dir>` is the AstroDMx folder AstroDMx is writing into (any layout; `._` files ignored) and
  must exist. Date = the parent name when it matches `^[0-9]{4}-[0-9]{2}-[0-9]{2}$` (AstroDMx layout),
  else today; `--label` defaults to `basename <watch_dir>`.
- `OUT=/Volumes/DragonSSD/Astrophotography/validation/<date>_slew_<label>`; it refuses an existing
  output (exit 2). Outputs: `run.json`, `cycles.ndjson` (one record per cycle), `latest.json`,
  `solves/cycle-NN-A|B/` copies and `console.txt`.
- `--site-gps` expands via `dragon-gps`; without a fix pass `--site-lat/--site-lon/--site-height`.
- Preconditions (else exit 1): `indi_getprop`/`indi_setprop` on PATH, the mount reachable, and
  `TELESCOPE_TRACK_STATE.TRACK_ON` On. A single `y/N` prompt confirms the platform is reset to the
  **START (east) end** of its marks with AstroDMx running and tracking on.
- **App mode** (the web app drives the loop; terminal behaviour is unchanged without these flags):
  `--app` skips the `y/N` prompt (the app shows its own confirm sheet) and never reads stdin; it
  requires `--control FILE`, an ndjson file the app appends to — `{"cmd":"cycle"}` runs one cycle,
  `{"cmd":"quit"}` stops (the terminal's Enter/q). `--events FILE` appends one ndjson state event per
  step for the app, each `{"event": ..., "t": <UTC ISO>, "mono_s": <CLOCK_BOOTTIME>}` plus its own
  fields: `waiting_cycle` (`cycle`, `position_deg`), `waiting_frames` (`cycle`, `set` A|B, `count`,
  `timeout_s`), `slewing` (`cycle`, `direction`, `deg`), `settling` (`cycle`, `settle_s`), `solving`
  (`cycle`), `cycle_result` (`cycle`, the `cycles.ndjson` record under `record`) and `abort` (`cycle`,
  `reason`). `mono_s` keeps the order across a clock sync. The motion safety is identical: both
  motion elements are set Off in `finally`, on quit, on an abort and on Ctrl-C/SIGINT (exit 130).
- **Safety:** OnStep cuts every motion press after 10 s (`GUIDE_TIME_LIMIT`), so the script re-presses
  for a longer move and always sends `MOTION_WEST=Off`/`MOTION_EAST=Off` in a `finally` block (also on
  Ctrl-C). The direction alternates each cycle starting with `--first` (default west). The platform
  position is an **estimate** from the commanded moves plus the tracking drift; a cycle stops with a
  message if the position would leave the marks — reset the platform and restart. The first cycle
  abort also catches a stale INDI session after an E4 power cycle.
- **Travel camera (alpha) hook:** with `~/.config/astrodragonpi/travel_calibration.json` present (see the
  travel camera subsection in section 7) each
  cycle reads the real platform position with `dragon-travel where --json` before and after the
  slew: the slew is refused when the platform is `before_start`/`past_end`, or when the room left in
  the slew direction is under `slew_deg x mm_per_deg + 5 mm` (the estimate above stays as the
  fallback). After the slew the measured mm before/after and the **observed mm/deg** are appended to
  `cycles.ndjson` under `travel_cam` (also printed). Any camera failure only prints a warning: the
  cycle continues on the estimate, and alignment never blocks on the alpha camera. `--no-travel-cam`
  turns the hook off, `--travel-cam` forces it on without a calibration file, and `--mm-per-deg 7`
  (default) is an **inference from the C4 lever notes** (130 mm of travel over the ~17.8 deg marked
  travel), not a measurement — `travel_cam.observed_mm_per_deg` is where you get the real number.
- Press `q` at a prompt to quit (exit 0 after at least one reading).

### Semi-automated alignment: `dragon-watch`

A wrapper around the toolkit's `polar_watch.py`. AstroDMx runs a timelapse of short bursts (3 × 1 s
FITS every 3–5 min, platform tracking); each burst is solved on copies and one base move is printed.
Bursts are never paired across a base move: press Enter in the terminal after moving the base. The
advice is polar_watch's **one full heading + tilt move** (`aligned` ≤ 0.5°, no move below
`--move-threshold-deg`; a component under 2σ is left alone). `dragon-capture --interval 240` writes the
same bursts without AstroDMx.

```sh
dragon-watch <watch_dir> [--label NAME] [--site-gps | --site-lat X --site-lon Y] \
  [any other polar_watch.py flag]
```

- The wrapper supplies `--watch` and `--output` (rejecting user `--watch`/`--output`); every other
  argument passes through to `polar_watch.py` unchanged — e.g. `--once`, `--max-frames`,
  `--hint-ra/--hint-dec`, the re-analysis marks `--move-at`/`--slew-at`, `--geometry-file`,
  `--astap-bin/--astap-db` — so new toolkit flags work without a wrapper change.
- `OUT=/Volumes/DragonSSD/Astrophotography/validation/<date>_polarwatch_<label>` (date from the parent
  as above); it refuses an existing output (exit 2). Outputs: `run.json`, `readings.ndjson`,
  `latest.json`, `summary.md`, `solves/<burst>/` copies and `console.txt`. Ctrl-C stops and writes the
  summary.
- `--site-gps` expands via `dragon-gps` but **drops the height**: `polar_watch.py` has
  `--site-lat/--site-lon` and no `--site-height`, so passing `--site-height` is an error.
- **App mode:** `--marks-file FILE` (passed through to `polar_watch.py`) tails the file for the same
  marks as the terminal keys — a line `slew` (`s`) is "I slewed with Ekos", `move` (`m`) is "I moved
  the base", each optionally followed by an ISO UTC time (else the line is marked when read). Only
  complete lines are consumed, stdin keeps working alongside, and without the flag nothing changes;
  `--once` reads the file once instead of tailing it. The web app's `watch` job writes the file.
- Missing `$ANALYSIS/polar_watch.py` prints "error: no Pi toolkit at $ANALYSIS: run mac/dragon-sync.sh
  on the Mac" and exits 1.

The Ekos **Polar Alignment Assistant** is an untested alternative here: it reports an error in
arcminutes and gives no mm correction, so use it only as a rough first pass before the tools above.

### Reading the result and applying a correction

The solver prints one line per burst pair (also saved in `console.txt`; the numbers behind it are
stored under `pairs.<pair>.physical_correction` in `summary.json`):

```
correction <pair>: altitude: <toolkit altitude direction text>[ (halved: re-measure)]; azimuth: <toolkit azimuth direction text>[ (halved: re-measure)]; <toolkit feet note>
```

- Read the **median (first element)** of `pole_error_deg`, `alt_error_deg` and `az_error_sky_deg_west`
  for the pair in the printed summary; the second element is the spread.
- Read the `correction ...` line for the **mm and direction** to move. Example from the 2026-10-24
  `north-align` replay with a test geometry (L_az 600 mm, L_alt 900 mm, fixed feet): "altitude: axis is
  too low by 0.23 deg: RAISE the north end by 4 mm; azimuth: axis points 9.03 deg west of the pole:
  swing the north end of the base EAST by 66 mm about the south pivot (turn the base clockwise as seen
  from above) (halved: re-measure); feet are not adjustable: change the north support height with
  shims or a new shim stack, then re-measure".
- The toolkit halves any correction whose angle exceeds 2 deg and marks it "(halved: re-measure)".
  This halving is `dragon-align`/`dragon-solve` behaviour only: the semi-automated
  `dragon-slew` and `dragon-watch` use polar_watch's **one full move** policy (no
  halving) — see their sections above.
- If a pair's axis is more than 20 deg from the pole (the toolkit's sanity limit, usually a bumped
  base or a bad solve), no mm move is given: the line reads `correction <pair>: withheld: ...` and
  `summary.json` records `physical_correction_withheld`. Re-measure without touching the platform.
- **mm to move, degrees for reference:** the mm figure is what you apply; each move also says how
  many degrees it is. Timelapse example: "RAISE the north end by 10 mm (halved: re-measure)
  [inclinometer: tilt the north end UP 1.52 deg]" and "swing the north end of the base EAST by 10 mm
  ... (halved: re-measure) [turn: north end EAST 1.52 deg]" (halved moves show the halved angle).
  `dragon-slew` prints the full move: polar_watch's tilt text already gives the degrees, and
  the heading gets `[turn: north end EAST 3.10 deg]`.
- **Apply ONE correction, then re-run with the next object name** (`north-2`, `north-3`, ...) and
  measure again. Target total error **under 0.5 deg**.
- **Tape-mark the corrected foot positions on the floor** so the next session starts aligned.

### Base geometry (one-time)

Without stored geometry the run prints **angles only** and the line "no base geometry stored: run once
with --l-az-mm X --l-alt-mm Y --feet-adjustable yes|no|unknown (angles only this run)".

Supply the three geometry flags together on the first run (or through `dragon-solve`) and they
are stored on the Pi at `~/astrodragonpi-toolkit/platform_controller/platform_geometry.json`
(shared with `platesolve_alignment.py`; `--geometry-file PATH` overrides the path). Later runs reuse
it. Replacing an existing file requires `--geometry-update`. The Mac copy lives at
`toolkit/platform_controller/platform_geometry.json` in this repo; `mac/dragon-sync.sh` pushes it and
the Pi keeps its own copy unless you pass `dragon-sync --geometry-from-source`. Every installed toolkit
version links `versions/<stamp>/platform_controller` to that persisted directory, which is where the
toolkit looks (`tp.GEOMETRY_PATH`).

Toolkit definitions (from `tp.store_geometry`):

- **L_az** = "horizontal distance from the south pivot to the azimuth reference foot" (mm)
- **L_alt** = "north-south distance between the south support and the north feet line" (mm)
- **feet_adjustable**: are the platform feet adjustable (yes/no/unknown; "no" retargets the height
  change to shims on the north support)

Pass: the second run prints `correction ...` lines with mm figures instead of "no base geometry
stored".

### Travel camera (alpha) — platform position

**ALPHA: nothing in this subsection has been run on hardware.** The Pi camera (v1.3 / OV5647,
2592x1944, 1.4 um pixels, 3.6 mm f/2.9 fixed focus, ~54x41 deg FOV) watches two printed ArUco markers
— ID 0 on the FIXED base, ID 1 on the MOVING platform — lit by a red LED on GPIO17, and reports where
the platform is along its marked 130 mm travel. OpenCV ArUco geometry only, no ML. Every hardware
assumption here is unverified until bench check V20 passes; the numbers are overridable.

**Parts list (ordering on AliExpress):**

- red 10 mm LED indicator module with resistor, 3.3-5 V, x5 (one in use, four spares).
- dupont F-F jumpers, 30 cm.
- 2-pin dupont extension, ~1 m (LED out to the fixed base).
- male pin header strip.
- spare 15-pin 1.0 mm "same side" Pi camera cable, 1 m (the user's has shallow creases).
- v1.3 camera holder.
- mini ball head / tripod, 1/4".
- adhesive cable clips.
- optional: lens focus tool, retroreflective tape, matte sticker paper, CSI-to-HDMI extender (only if
  the 1 m ribbon proves unreliable).

**Wiring (Pi powered off only):**

- LED (a 3.3-5 V red LED module with its own series resistor, e.g. a 10 mm "LED indicator module";
  nothing else may drive GPIO17):
  - 3-pin module: `S` (signal/IN) -> physical pin 11 = **GPIO17**, `-`/GND -> physical pin 14 = GND,
    `+`/VCC (if present) -> physical pin 17 = **3.3 V** (not 5 V; pins 1-9 stay free for the DS3231).
  - 2-pin module: `+` -> pin 11, `-` -> pin 14.
  - Too bright for the markers: diffuse it with white tape or paper, or angle it away.
  - **Bare LED instead of a module:** add its own series resistor — 220 Ω at 3.3 V (≈6 mA for a
    typical 2.0 V red LED; 150 Ω for a brighter one) or 330-470 Ω at 5 V, ¼ W. `travel_cam.py` drives
    the line through `gpioset` as plain on/off (no PWM), so brightness is managed optically, not in
    software.
  - **Check what actually arrived before wiring.** Marketplace listings for "10 mm LED module sets" are
    unreliable (some describe a through-hole LED as "surface mount", or claim blue/white work at
    3.3 V). The pin count decides it: a 3-pin board (`S`/`+`/`-`) or a small PCB carrying a chip
    resistor already has one; two bare legs out of the LED dome mean you add the resistor above.
    Only the **red** LED is needed (lowest forward voltage, and marker detection only needs contrast
    between the white marker and the black cells).
  - **Not suitable: 3-channel "traffic light" modules.** They need three inputs (two unused here),
    their three lamps light the markers unevenly, and they are often 5 V common-anode — a 5 V common
    pin alongside GPIO17 would expose the pin to 5 V. Use the single red module (or a bare LED).
- Camera ribbon: contacts toward the **HDMI ports** on the Pi 4 (the official orientation). Power off,
  lift the latch, insert straight, close the latch.
- Route the ribbon away from the USB 3 cables and the SSD, with no sharp folds and no strain at the
  connector; clip it to the fixed base so the moving platform cannot tug it. The user's ribbon already
  has shallow creases: `check-camera` is the test for it.
- `pi/99-astrodragonpi.rules` gives the GPIO chip group `uucp` (step 5); `astronaut` is already in `uucp`.
  Enumerate the lines first with `gpioinfo -c gpiochip0` if the LED stays dark.

**Mounting:**

- Camera on the FIXED base, looking along the platform's travel, 50-80 cm away: the v1.3 module is
  focused at roughly 1 m to infinity, so closer than ~50 cm the markers go soft. If the geometry
  forces a shorter distance, refocus with the lens tool and re-check with `check-camera`.
- Marker 0 on the FIXED base, marker 1 on the MOVING platform, both flat, square to the camera and
  never occluded through the whole travel.
- Print `pi/travel_markers.pdf` at **100 %** (never "fit to page") and measure both before cutting it
  out: the 50 mm scale bar **and** a marker's outer black edge, which must be 30 mm. The bar catches a
  printer-scale error; the marker edge also catches a sheet generated with a different `--size-mm`
  (regenerate with `dragon-travel markers`, which defaults to 30). A wrong scale silently scales every
  millimetre the tool reports. The committed sheet measures 30.06 mm across the marker and 50.2 mm on
  the bar when rendered 1:1. The markers are DICT_4X4_50 with white quiet zones and come out at exactly
  `--size-mm` (default 30 mm).

**Commands** (`dragon-travel`, installed from `pi/dragon-travel` + `pi/travel_cam.py`; it runs the
installed script through `uv run --offline --no-project --python 3.14 --managed-python --with numpy==2.5.3 --with
opencv-python-headless==5.0.0.93 --with pillow==12.3.0`, so the Pi needs no system OpenCV):

```sh
dragon-travel led on|off|blink [--count N] [--gpio-chip gpiochip0] [--gpio-line 17]
dragon-travel snap [--out PATH]                     # LED on, one frame, LED off
dragon-travel check-camera [--frames 20]
dragon-travel calibrate start|end [--image PATH]    # then: calibrate show
dragon-travel where [--image PATH] [--json] [--margin-mm 10]
dragon-travel watch [--interval 60] [--warn-mm 10]
dragon-travel markers [--out PATH] [--size-mm 30]
```

- Exit codes: 0 ok, 1 runtime failure, 2 usage, 3 = the position is outside the marked range
  (`where` only).
- `where` prints `position_mm = travel_mm x ((v - v_start).u)/|v_end - v_start|` with `u` the unit
  start->end vector, plus `remaining_mm` and `off_axis_mm` (the perpendicular component scaled the
  same way, a quality check: above 3 mm it warns "camera or a marker moved: recalibrate"). `--json`
  adds one machine-readable line: `position_mm`, `percent`, `remaining_mm`, `travel_mm`, `off_axis_mm`,
  `status` (`ok`/`near_start`/`near_end`/`before_start`/`past_end`), `time_utc`, `image`, `markers_px`.
- Capture uses `rpicam-still` when present, else `libcamera-still`, else libcamera's **`cam`** — the
  working path on AstroArch, because the rpicam apps are not packaged for Arch Linux ARM (step 4)
  while `libcamera-tools` is. With the `cam` backend the exposure is **automatic**: `--shutter-us`
  and `--gain` are not applied (alpha). Frames are 1296x972 by default (half resolution: kinder to
  the 1 m ribbon); `--width/--height/--shutter-us/--gain` are the capture flags, `--no-led` skips the
  LED on the capture commands, and `ADP_CAPTURE_CMD` replaces the whole command. `libcamera`
  ships the Pi 4 OV5647 tuning file
  (`/usr/share/libcamera/ipa/rpi/vc4/ov5647.json`, verified in the Arch ARM `libcamera 0.7.2-4`), so
  the sensor is auto-detected with a real tuning — `cam -l` lists it (bench step V20.2). With none of
  the three on PATH, `snap`/`where` fail with a clear message and preflight reports it as a `travel`
  WARN. The LED is always driven off at the end, Ctrl-C and capture failures included.

**Calibration** (once, on the bench, both markers in view):

1. `dragon-travel calibrate start` with the platform at the START (east) end of its marks.
2. Move the platform by hand to the far end (or use the E4) and run `dragon-travel calibrate end`.
3. `dragon-travel calibrate show` prints the record: the moving-minus-fixed centre vector in pixels
   for each end, the marker sizes/corners, the image size, the capture settings and the time. Both
   markers must be detected or the command refuses.
4. Re-check with `dragon-travel where` at the start (about 0 mm) and at the end (about 130 mm, or
   whatever `--travel-mm` says; the default 130 mm is stored in the calibration).

The file lives at `${ADP_TRAVEL_CAL:-$HOME/.config/astrodragonpi/travel_calibration.json}` — delete it
to force a recalibration.

**Preflight:** `dragon-preflight` prints one extra `travel` line, and only when the calibration file
exists: `PASS at <X> mm (<Y> %), <Z> mm left` mid-travel, `WARN` near/before/past an end, `WARN` when
`off_axis_mm` is over 3 mm or when the camera errors. `travel` never FAILs, so the alpha camera
cannot block a night. Preflight is also where the new `rootfs` check lives (free space on `/`, WARN
below 3 GB, never FAIL).

**`toolkit` line:** `dragon-preflight` also prints a `toolkit` line, comparing what is installed with
the last push from the Mac: `PASS <stamp>` when there is no push on the Pi (nothing to compare),
`PASS <stamp>, matches the last push from the Mac` when the installed copy matches,
`WARN ... the last push from the Mac is not installed (<n> changed, <n> added, <n> removed: changed
<module>; added <module>; removed <module>): rerun mac/dragon-sync.sh and read its self-test` when it
differs — the modules that differ are named, and the order of the lines in the MANIFEST is not a
difference — and `WARN ... no Pi toolkit: run mac/dragon-sync.sh on the Mac` when there is no toolkit
at all. `toolkit` never FAILs.

**`dragon-slew` integration:** the hook in the align-slew subsection above reads `where`
before and after every slew, refuses a slew that would run past the end, and records the measured mm
before/after plus the observed mm/deg in `cycles.ndjson`. A camera failure only warns.

**Environment overrides** (all optional, for tests and for hardware that differs):
`ADP_TRAVEL_CAL` (calibration file), `ADP_TRAVEL_SCRIPT` (travel_cam.py path),
`ADP_CAPTURE_CMD` (whole capture command with `{out} {width} {height} {shutter_us} {gain}`),
`ADP_LED_CMD` (`{state}` = 1/0, plus `{chip}`/`{line}`), `ADP_LED_CHIP` (default `gpiochip0`),
`ADP_LED_LINE` (default 17).

### `dragon-sync` (pinned local toolkit)

The Pi keeps its toolkit in `/home/astronaut/astrodragonpi-toolkit/`. The source of truth is
`toolkit/` in this repo, and syncing is Mac-only:

- **From the Mac (the only push path):** `bash mac/dragon-sync.sh` runs on the Mac (same network as
  the Pi). It rsyncs the repo's `toolkit/stars/2026-10-06/analysis` (code only: no `test_*.py`,
  `results/` or `verification/`) plus `toolkit/platform_controller/platform_geometry.json` to the
  Pi's `~/astrodragonpi-toolkit/incoming/`, copies the self-test fixture from
  `/Volumes/DragonSSD/Astrophotography/2026-10-24/north-align` (`ADP_FIXTURE` overrides) only when the
  Pi lacks it, then runs the Pi's `dragon-sync --from incoming/analysis` over SSH. Pass extra
  arguments (e.g. `--check`) through the script. The SSD is never read for the toolkit itself.
- **On the Pi:** `dragon-sync` (no arguments) installs the last push from
  `~/astrodragonpi-toolkit/incoming/analysis`: it writes a sha256 manifest, runs the self-test, and
  switches `current` only if the self-test passes. Without a push it errors "no toolkit pushed yet:
  run mac/dragon-sync.sh on the Mac (or pass --from DIR)". `--check` compares `current` with that push
  without changing anything — `same` (exit 0), `differs: <n> changed, <n> added, <n> removed: changed
  <module>; added <module>; removed <module>` (exit 10, naming the modules that differ; a MANIFEST
  whose lines are in another order, or that carries blank lines, is still `same`) or `no Pi toolkit
  yet` (exit 11). `--rollback` returns to the previous version, the fixture is
  copied once from the push, the geometry is kept unless you pass `--geometry-from-source`, and
  `--keep N` prunes old versions.

The routine: at home, the day before a session, run `bash mac/dragon-sync.sh` on the Mac and then
`dragon-refresh` on the Pi so the cached IERS table and the toolkit are both current. In the field the
Pi runs offline; the push needs the Mac on the same network as the Pi and the pinned uv cache.

If the self-test fails, `dragon-sync` keeps the old version active and prints the failing check — fix
it in `toolkit/` in this repo and push again. If the geometry differs, the Pi keeps its own copy and
prints both values; pass `--geometry-from-source` only when you mean to replace it.

## 8. Phone control

### The web app (v1)

The Pi serves the app itself, so there is nothing to install on the phone and no internet is needed.
It replaces most SSH/VNC work at the bench and in the field; VNC stays for editing Ekos profiles,
optical trains and sequences, Ekos Align framing, PHD2 calibration/brain settings, AstroDMx and
KStars target selection (spec 09, "Stays in VNC").

- [ ] Join the iPhone (or Mac) to the Pi's hotspot `AstroDragonPi`. The hotspot WPA2 password is the
      app's **only** lock, so provision step 12 must have changed it from the AstroArch default
      `<AstroArch default>`; preflight `hotspot` PASSes once `/var/lib/astrodragonpi/hotspot_psk_set` exists.
- [ ] In Safari open `http://10.42.0.1` -> Share -> **Add to Home Screen** -> launch from the icon.
      Pass (B1): it opens full-screen in the night-red theme with a live status strip; the address
      is `http://10.42.0.1`, not a home-LAN address. The first paint is black **before any script or
      stylesheet runs** — `<meta name="theme-color" content="#000000">` plus an inline
      `html,body{background:#000}` in `index.html` ahead of the stylesheet, a black
      `background_color`/`theme_color` in the manifest and a fully black launch image — so launching
      or re-launching the home-screen app never flashes white. `tests/webapp_ui/test_ui_e2e.py`
      blocks `app.js` and `app.css` and reads the computed background to keep it that way.

The tabs are **Tonight · Align · Focus · Image · More**. **STOP** floats on every screen where the
platform can move.

- **Tonight is the ordered checklist (2026-11-18, spec `docs/design/night-start-2026-11-18.md`):**
  one row per start-of-night step with a `Done`/`Next`/`To do`/`Attention`/`Optional` badge on its
  detail line, the server's one-line detail (`status.night`) and one action (Run preflight, Start
  Ekos, Reset mount position, Start live view — which opens Focus and starts the stream — Open
  Align, Platform is at START, Where am I, Start PHD2/Guide, Open Image). Usability pass 2026-11-19
  (`docs/design/usability-review-2026-11-19.md`): only the first open step says **Next**, has a
  bright border and the one filled button (every other button is outlined); the line at the top
  says **Ready to image** or **Next: <first todo>** with that step's sentence and scrolls to the row
  when tapped; a preflight without FAIL folds its WARN list; Restart KStars shows only once Ekos
  runs; a Sync Ekos started from the Position row returns to Tonight. The clock row is automatic (DS3231 at boot, GPS/NTP later; **Set from
  this phone** appears only while the clock is not set), the preflight row keeps the FAIL/WARN/PASS
  detail and "Run again", and the Ekos & PHD2 row keeps Start Ekos / Restart KStars and the mount
  reason. Until the clock check passes, alignment, motion, live view and imaging are locked (the
  alert reads "clock not set: Tonight → Set Pi clock"). The preflight row says **"run N min ago"**,
  or **"Not run yet tonight · last run <date>"** when the stored result came from an earlier boot
  (`stale` in `/api/preflight/last`), and shows "all clear" only when there is no WARN or FAIL. A
  one-line **GPS** status (fix type and satellites, e.g. "GPS 3D fix (7 satellites used)" or "No GPS
  fix yet (3 satellites seen): needs open sky") comes from `status.gps` (phase 2, section 10). The
  **focus** and **alignment** rows come from tonight's records only (`night.focus` = best HFR,
  `night.alignment` = pole error; both keyed to the boot, so a reboot clears them), and the
  **travel** row shows the minutes left from the platform's own hour angle (`travel.basis` `"mount"`:
  the mount's RA against the sidereal time — the driver's `TIME_LST` when it publishes one, else the
  LST computed from the night site and the clock; this E4's driver publishes none, measured 2026-11-18)
  — so turning tracking off costs no travel — or from the boot clock (`"time"`) while the mount does
  not answer. A Sync Ekos, a Reset mount position, a site or clock change or an E4 power cycle moves
  the mount's RA readback without moving the platform; the travel treats an hour-angle change the
  platform cannot make (more than sidereal, or backwards, by over 0.25°, with no press or app move)
  as such a jump and keeps its position (review 2026-11-18 F1; the record lists them in `rebases`).
- **Mount tracking and Reset mount position (2026-11-18):** the Mount screen has a **Tracking** row —
  the state plus **On** / **Off** (`POST /api/mount/tracking {"on": …}`; Off asks first and is
  refused while PHD2 guides or a sequence runs, with the reason on the greyed button; PHD2 counts as
  guiding while it calibrates or has lost the star too, because it moves the mount again by itself,
  2026-12-24) — and **Reset
  mount position** (`POST /api/mount/reset_position`: syncs the mount to the meridian at the Dec it
  reads — RA = the local sidereal time — and turns tracking on, clearing OnStepX's position count so
  `Under Pole Limit Exceeded` goes away without power-cycling the E4; refused while guiding or
  imaging). A reset is a position *reset*, not a pointing *sync*: the pointing is approximate until
  you set the target and tap **Where am I → Sync Ekos** again (the Tonight position row goes unsynced
  and says so). The cure is **not yet verified on the real E4** (owner bench B29). The app's own
  tracking change never raises the `tracking_lost` alert; an unexpected stop still does.
- **Guide settle and Recalibrate (2026-11-18):** the Guide screen shows `status.phd2.settle`
  ("settling…", "settled (0.6 px)", "settle failed: <reason>", also in the checklist's Guiding row)
  and a **Recalibrate** button (`POST /api/phd2/guide {"recalibrate": true}`, behind a confirm).
- **Framing target (2026-11-18):** when the selected sequence's target differs from the Where am I
  target, the Image screen says "Framing target is M42, the sequence target is M57" with **Use
  M57** (`POST /api/whereami/target {"name": …}`).
- **Travel prompt and auto-stop.** At 5 minutes left, if a sequence or guiding is running, the server
  opens a prompt — `status.travel.prompt`, also an SSE `status` event — and the app shows a sheet on
  every screen: **"Travel ends in m:ss. Keep imaging past the end?"** with **Keep going**
  (`POST /api/travel/continue {"confirm": true}`; the answer covers this run) and **Stop now** (the
  usual STOP path). If nobody answers, at zero the server calls the registered stop hooks (Ekos
  sequence first, then PHD2), records `travel.auto_stopped_at`/`travel.auto_stopped`, raises an
  `error` alert `travel_end`, and the app shows the persistent card **"Stopped at end of travel"**
  until **OK** is tapped. It says tracking and the motor were left alone (STOP remains the only
  motion control). The prompt survives an app restart (`state.json`); a new **Platform is at START**
  clears it. A plain `travel_5` alert appears instead when nothing is running.
- **The screen stays awake** (`navigator.wakeLock`) while a job, a sequence, live view or the travel
  prompt is active, and is re-acquired on `visibilitychange`. With the app open, alerts also arrive as
  a banner; **More** carries an unread dot and **Monitor** lists the alerts loaded from
  `/api/alerts` (past ones included), with "No alerts tonight" when there are none. Each row carries
  the local date and time (`Nov 12 22:14:05`) in the Pi's own zone (`status.clock.tz`). The order is
  by boot and by CLOCK_BOOTTIME (`mono_s`), not by those stamps: the Pi's clock is set from the phone
  after boot, so an alert raised before that sync keeps a wrong stamp (the September/power-on date)
  that must not displace it. This boot's alerts come first, newest first within the boot; an alert
  from an earlier boot (`mono_s` past the current uptime) sorts below them, by its stamp. Anything
  whose stamp is not tonight's is marked **earlier**. The strip's clock pill shows the same server
  time and date (`status.at`, ticking locally between the 5 s updates) and turns red/dashed when the
  clock is not set.
- **Restart KStars** (Tonight, under the Ekos & PHD2 card, behind a confirm) closes KStars, the INDI
  server and the camera and mount drivers and starts them fresh, then does what Start Ekos does
  (`POST /api/ekos/restart {"confirm": true}`; about a minute, the button says "Restarting KStars…").
  **Use it after the mount or the camera lost power or USB, when a sequence starts but no frame
  arrives, or when Start Ekos fails.** The app offers the button next to a Start Ekos error that
  ends with "tap Restart KStars" and next to the `indi_hung` and `sequence_no_frame` alerts. It refuses
  while the platform is moving or another capture holds the camera, and it never touches a KStars it
  did not start (close one started in VNC yourself). If a sequence is running or PHD2 is guiding it
  asks first: **Restart anyway** or **Cancel**. **Field rule: after any mount or camera unplug or power
  blip, do not trust the old KStars session.** A damaged session can look connected while exposures
  hang; a fresh KStars cured every case (20 of 20 captures). Tap Restart KStars before the next
  sequence. Installed as `19258eb` and verified on the Pi 2026-11-14: 200 in 17.2 s, mount reachable
  and tracking with `Error=None` on the next poll.
- **STOP not confirmed.** STOP always sends MOTION Off, but it now says whether the mount answered.
  `POST /api/stop` returns `confirmed` and `detail`; when the mount did not confirm (not connected, or
  INDI not answering) the motion values are `null` and the phone keeps a red box on every screen:
  "STOP not confirmed: the mount did not answer. If the platform is still moving, switch off the E4
  power." It clears on a later confirmed STOP or **Dismiss**. OnStep also cuts any press after 10 s by
  itself.
- **Mount not connected.** `status.mount.reachable` now means the mount driver is connected to the E4.
  Otherwise RA, Dec, tracking and motion are `null` (never the last values seen, which on 2026-11-12
  showed a dead mount as tracking for 20 minutes) and `status.mount.detail` says why: "INDI is not
  running: tap Start Ekos", "INDI has no mount driver loaded: tap Start Ekos", "mount driver is not
  connected: tap Reconnect mount", "INDI is not answering: tap Restart KStars" (the server is deaf) or
  "the mount driver is not answering: tap Restart KStars" (the driver is deaf and the server is still
  broadcasting). The Mount, Tonight and Align screens show **Mount not connected** with that reason, and
  Image warns "Mount not connected: frames will trail" while a sequence or PHD2 runs without a mount.
  Verified on the Pi 2026-11-14: with the E4's USB unplugged, `reachable:false`, RA and tracking `null`
  and the same words in `detail`.
- **"INDI is not answering" alert (`indi_hung`).** Every 10 s the app asks INDI for the mount device's own
  `CONNECTION` and requires that answer back; two unanswered pings (about 15 s of silence) raise one error
  alert `indi_hung` and mark the mount unreachable. Seen cause: `indiserver` stuck at 93–100 % CPU after the
  E4 lost power (libindi 2.2.4.2 bug, not ours). Reconnect mount cannot fix it: **tap Restart KStars**.
  Verified on the installed app 2026-11-14: the alert (message "INDI is not answering: tap Restart
  KStars") arrived 23 s after the E4's USB was pulled, `GET /api/mount` then read `reachable:false` with
  RA and tracking `null`, and Reconnect mount answered 503 `indi_hung` with the same words.
- **"USB stopped: reboot the Pi" (`usb_dead`, H12).** On 2026-11-15 the Pi's USB controller died
  (`xhci_hcd … HC died; cleaning up`): the SSD, both cameras and the E4 left the bus at once and only a
  reboot brought them back, while the app said "tap Restart KStars". The app now counts
  `/sys/bus/usb/devices` on every status tick (no subprocess) and reports `status.usb = {devices,
  root_hubs, dead, since, detail}`. `dead` means: root hubs present, **no device at all on two
  consecutive ticks**, and devices were seen earlier this boot (in this run, or by an earlier run under
  the same boot id, remembered in `state.json`) — so a Pi that never had anything plugged in stays quiet,
  and a healthy Pi 4 never shows zero devices anyway (the VL805's own USB 2 hub is always listed
  [INFERENCE]). It raises ONE error alert `usb_dead`: "Every USB device has dropped off the Pi: the
  cameras, the mount and the SSD are gone. The Pi's USB controller has stopped and only a reboot brings
  it back (Restart KStars cannot). Tap Shut down (pull the power if the Pi does not switch off), check
  that the USB hub has its own power, then power on and start again." In that state every "Mount not
  connected" reason reads "every USB device is gone (the Pi's USB controller stopped): reboot the Pi",
  an `indi_hung` alert opened then says "… reboot the Pi (Restart KStars cannot fix this)", Reconnect
  mount answers 503 `usb_dead` and Restart KStars 409 `usb_dead` (**Restart anyway** sends `force`, an
  escape hatch in case the reading is wrong). The phone shows a filled red **USB stopped: reboot the Pi**
  box at the top of every screen with **Shut down the Pi** (opens End of night) and offers neither Restart
  KStars nor Reconnect mount. The state ends by itself when any device returns. **Not yet exercised on the
  real Pi** (unit and UI tests only).
- **A hung SSD no longer stalls `/api/status` (H12).** During the crash `GET /api/status` answered slowly
  or not at all for about six minutes: every status request re-ran the Where am I frame plan, which walks
  the capture folders on `/Volumes/DragonSSD` (`is_dir`/`ismount` on the automount point and an `os.walk`
  of the Ekos folder) and blocked on the dead disk, with no limit on how many requests piled up behind
  it; the free-space probe blocked the status thread the same way. Both now run on their own thread, one
  at a time: a status call waits at most 0.5 s for a probe it started and never for one already running.
  `status.storage` gains `stale` (a free-space probe has been stuck 5 s or more; the values are the last
  ones measured) and `age_s`; the strip's storage chip then reads **disk?**. A stuck frame plan makes
  Where am I unavailable with "the capture folders are not answering (is the SSD hung or gone?): Where am
  I has to wait". **Not yet exercised on the real Pi.**
- **A sequence longer than the travel left is refused — now one item of the start-of-night
  preconditions (2026-11-18).** The length is estimated as
  `count x (exposure + 3.2 s)` over **every job** in the file (an `.esq` may hold several — Ekos
  appends them), shown beside the travel left ("about 59 min · 44 min of travel left"). Starting a
  Light sequence with any unmet precondition — mount unreachable or in error, tracking off, position
  not synced, platform not set at START, the run outlasting the travel, or (information only) no
  guiding / no alignment tonight — is refused with 409 `preconditions`; the phone shows the list and
  titles each item in plain words (the code stays in `data-code`) and offers **Fix on Tonight**
  (opens Tonight at the first row to fix), **Start anyway** (which re-sends the same body with
  `"accept_warnings"` set to the warning codes it listed) or **Cancel**; New sequence already lists
  the Tonight steps not done ("Not done tonight: …", Light sequences only); a warning that appeared after the sheet opened refuses again with
  a new sheet (2026-11-19, review F6). `accept_warnings: true` still accepts every warning for
  scripts (`accept_warnings` replaced the old single-purpose travel override; the old
  `sequence_exceeds_travel` is the `exceeds_travel` item). A
  sequence is exempt only when
  **every** job is Dark/Flat/Bias (those jobs need no platform); a file with any light job is
  checked, and the check runs to the end of the last light job (a dark job after it does not extend
  the check); an unknown or stale travel never refuses. Server side checked on the Pi (60 s x 100
  with 71 min left was refused); the phone sheet has not been tried on a phone.
- **Every button gives feedback and cannot double-fire.** A tap flashes immediately (a brightness drop in
  the night-red theme, never a white flash). Any action that waits on the server — Start Ekos/PHD2, Guide,
  Start/Stop live view, the watch marks, sequence start, Sync Ekos, preflight, timelapse solve, capture,
  the slew loop, travel reset, Reconnect mount — disables its button (and its twin on the other screen), labels it
  `Starting…` / `Guiding…` / `Syncing…` / `Reconnecting…` and ignores a repeat tap until the request ends; a failure shows
  the server's message. A watch mark carries a one-shot id, so a repeated tap can never record two marks.
  STOP, the hold buttons and the step buttons keep their own immediate paths.
- **Align:** the guided **slew loop** (`dragon-capture` bursts + `dragon-slew --app`, with **Run
  cycle**, a STOP-sized slewing state, and a result card carrying the mm move and the toolkit advice
  verbatim), the **watch** fallback with **I slewed** / **I moved the base**, and **timelapse** over
  an existing AstroDMx folder.
- **Site (Align, added 2026-11-17, phase 2):** the observing site the alignment jobs solve for. The
  row shows **Balcony (default)** — the toolkit's `SITE_DEFAULTS` — a stored fix ("GPS 46.12° N,
  74.90° W, 250 m · set 21:40") or an automatic one ("GPS (auto) …"): on the first **good** fix of
  the boot (3D, 4+ satellites used, finite non-(0,0) coordinates, height in -500..9000 m) the
  server adopts it by itself — no tap needed — with one `info` alert "site set from GPS: 46.12° N,
  74.90° W, 250 m", and it then stays put for the night (a lost fix does not move it, and later
  readings never move it). **Use current location** is enabled only with a 3D fix (otherwise the
  row says why, e.g. "No GPS fix yet (3 satellites seen): needs open sky"), takes a fresh fix
  (`POST /api/site {"source": "gps"}`; 409 `no_gps_fix` without one) and replaces the automatic
  one; **Use default** returns to the balcony for the rest of the boot and also stops automatic
  adoption (it stores an explicit choice for that boot). Every slew/watch/align (timelapse) job
  started from the app then gets `--site-lat/--site-lon` (and `--site-height` where the tool takes
  one) unless the request carried its own; a site from before a reboot is **stale** and not used
  (the rig may have moved), exactly like the preflight result, and the new boot adopts again. The
  CLI wrappers are unchanged: they pass `--site-gps` only when asked (the V7/V18 regression replays
  depend on the toolkit default). The server reads gpsd itself
  (`ADP_GPSD_HOST`/`ADP_GPSD_PORT`, default 127.0.0.1:2947) in the background, so a dead or silent
  dongle never stalls `/api/status`. **Not yet exercised on the Pi**: V17 (section 5) proves the GPS
  itself; the app routes are unit- and mock-tested only.
- **Focus:** live view from the SV705C. Tap a star for a 512x512 ROI; exposure (presets .1–5 s and
  −/+ along a ladder of useful values, 2026-11-19), gain and offset (−/+ that repeat while held, a
  "use 260" reminder below gain 255 and a one-tap 260/10 reset; every change is sent once, 0.7 s
  after the last tap), stretch, zoom and crosshair; HFR/FWHM of the brightest unsaturated star with a trend and
  best-so-far marker — a frame with no star clearly above the noise (a capped lens, a cloud, an
  empty field) reads **—** for HFR and FWHM instead of a made-up number (§11). Tonight's best HFR
  across sessions is `status.liveview.best_hfr_tonight_px`/`best_hfr_tonight_at` (idle and running),
  the same figure the checklist's Focus row shows. The camera's own
  video stream is used when the driver offers one
  (`CCD_VIDEO_STREAM`): about **4 fps** in the ROI at 0.1 s and about **2 fps** for the full-frame
  overview (binned 2×2 at the camera, so the overview JPEG and tap coordinates are unchanged; the
  default dropped from 3 fps on 2026-11-18 — see §11), shown
  as the achieved rate ("5 fps · one frame every 0.2 s"). The stream asks the driver for **8-bit**
  frames by default (16-bit with `ADP_LIVEVIEW_STREAM_16BIT=1`, §11; on 8-bit a small **8-bit** tag
  appears and the frame is shown in 16-bit-equivalent ADU — ×64, so **Peak** steps by 64 ADU and
  clips at 16 320 ADU, labelled **8-bit clip** — while HFR/focus is unaffected). Otherwise — a driver
  without stream support, an exposure above 2 s, `ADP_LIVEVIEW_STREAM=0` or a stream that failed —
  it falls back to single exposures (about one frame every 2–3 s at 0.5 s exposures) and says why in
  one small line. **Show colour** / **Show night red** (the label names the action) switches the stream to a white-balanced RGB view (live
  view only; HFR and star finding stay on the grey frame, captures stay raw) and resets to Night red
  on every start; the colour overview keeps single exposures. Only a **camera-facing** change — the
  view/box (ROI), exposure, gain, offset, `fps_max`, or Colour where it flips the capture path —
  stops the stream, applies the change and starts it again; the stretch, the zoom and the box
  view's Colour change only the rendered picture, so focusing does not cost a stream cycle (N1).
  **Stop Ekos** ends a running live view through its own stop path first, so a normal end of night
  cannot raise the "tap Restart KStars" alert (N3). The camera's previous ROI, binning,
  frame, stream settings, `LIMITS` and exposure settings are restored on stop — binning always back
  to 1×1, never the snapshot (the camera must not stay binned) — the stream is switched off on every
  exit path (stop, error, SIGTERM, a camera-facing settings change, fallback), a failed restore raises an error
  alert, and the live view stops when the page is still hidden after 25 s (2026-12-24: a short look at
  another app no longer ends it; a locked phone that cannot send the stop is covered by the server's
  own stop after 3 min without a client). A worker that cannot confirm the restore
  — including one SIGKILLed after a wedged driver (N7) — raises the same error alert with "the
  camera may be left streaming or binned; tap Restart KStars"; the stop answer (and Stop Ekos's
  `liveview` field) then carries `restored: false` next to `camera_free`.
- **Image:** when idle the screen leads with **New sequence** and **Stop sequence** is hidden; run a
  saved `.esq` or a quick form (target, exposure, count, gain, offset) that writes a new `.esq` into
  `~/adp-sequences/quick/` (the newest 10 are kept, older ones pruned) — those never appear in the
  saved list, which shows only the `.esq` files directly in `~/adp-sequences/`; each saved row shows
  the name over `<target> · <count> × <exposure> s`, and a file that holds several jobs (Ekos
  appends them) lists every one of them — `2 jobs · 150 × 10 s + 20 × 60 s` — in the row and in the
  travel estimate; frame
  n/N, PHD2 RMS, stop. It warns when the sequence outlasts the travel left, and an idle screen shows
  **"Last run: <target> · <n> of <N> frames · <ended_state> <time>"** from `ekos.sequence_last`. A
  started sequence with no frame after exposure + 15 s raises the `sequence_no_frame` warn alert.
  **Last frames** lists the newest capture-tree frames (`GET /api/preview/frames`, Ekos and
  AstroDMx/`dragon-capture`, newest first); tapping a row shows a JPEG preview
  (`GET /api/preview/frame?path=<url-encoded>&color=0|1`, whole frame binned 8x), with a
  **Show colour** / **Show night red** toggle and **Refresh**, and the list refreshes by itself when a new frame
  lands during a sequence (at most every 10 s). It is read-only and never takes the camera. The
  preview also shows the sky's green level and the share of saturated pixels, with "sky is bright"
  and "frame is overexposed" hints.
- **More:** **Mount** (RA/Dec, tracking, arm a 2-minute nudge window, W/E hold <= 9 s or stepped
  15″/1′/**≈5′**; below 2′ the step reports the amount commanded as `measured_arcsec: null` with
  `measured_reason: "too small to measure"` (the readback is 15″ quantized and lags up to ~1 s),
  while the ≈5′ press reports its measured move — "moved 3.5′" — because a 300″ command lands within
  about ±210″ on this rig; **Reconnect mount**); **Guide** (PHD2 state,
  RMS, star SNR); **Monitor** (temperature/throttle, free disk space in **GiB** — the unit of
  `df -BG` and so the same number the preflight `ssd` line prints as "GB" — travel, capture progress,
  alerts);
  **Jobs** (live console, exit status in words); **End** (stop the sequence and guiding, **Check SSD
  in use**, **Shut down Pi**, then the ACT-LED power-off order).
- **Where am I?** (Align, Focus and Mount): one 1 s frame -> plate solve -> RA/Dec, rotation, scale,
  nearest named objects, and the offset from the target; **Sync Ekos** (confirm, read-back checked)
  and **Use as alignment hint**. It reuses a fresh `dragon-capture` or Ekos frame when another job
  owns the camera, and refuses during motion. With no usable hint it offers rough areas that hold for
  tonight (2026-12-24): your target when one is set, Polaris, the zenith and the bright stars more than
  25° up, worked out from the night site and the Pi's clock.

**The 2026-11-11 routes** (full tables in `docs/ARCHITECTURE.md` §9.2 and spec 09 §5):

- `POST /api/mount/reconnect` — no body. INDI `CONNECTION` off/on (1.5 s pause, then up to 20 s to
  connect; the driver reopens the udev symlink `/dev/onstep`, so a re-enumerated `ttyUSB` is
  picked up), then a check that both `MOTION_*` are Off, then PHD2's own reconnect. 200 with
  `{device, pulse_ready, tracking, mount_error, phd2, detail}`; `detail` is the UI sentence ("mount
  reconnected", or "mount reconnected, but Ekos has not pushed time and site: tap Start Ekos again").
  409 `motion_busy`/`slew_running`/`phd2_guiding`/`indi_refused`/`clock_not_set`, 503
  `reconnect_failed`/`indi_unreachable`. Offer it when `GET /api/mount` reports `reachable:false`
  and when a step returns 409 `mount_stalled`/`mount_error` with no OnStep error. Since 2026-11-13 it
  also works from an already-disconnected driver (it skips the Disconnect), and when the E4 is not on
  USB (`/dev/onstep` missing) it answers 503 `reconnect_failed` at once: "the E4 is not on USB
  (/dev/onstep is missing): check its 12 V power and the USB cable, then tap Reconnect mount again".
  While INDI is hung it answers 503 `indi_hung`; while every USB device is gone (`status.usb.dead`)
  it answers 503 `usb_dead` before any of these checks. An E4 that lost power comes back with another
  RA: since 2026-12-24 that jump is kept out of the travel estimate and moves the last Where am I solve
  with it, and `tracking_lost` is armed as soon as the reconnect reports tracking on (unverified on
  hardware).
- **Commands to INDI are bounded (2026-12-24):** when `indiserver` stops reading, a send gives up after
  the connection's timeout instead of blocking for good, that connection is dropped, and STOP and the
  release of a hold go out on a fresh one. Unverified on hardware.
- `POST /api/travel/continue` `{"confirm": true}` — answers the travel prompt; 200 returns the travel
  status with `prompt.answered:true` (idempotent). 400 `confirm_required`, 409 `no_prompt` /
  `travel_stopped`.
- `/api/liveview/start` and `/api/liveview/settings` take `"color": true|false` (default false),
  `GET /api/liveview/frame` returns `X-Color: 1|0`, and `/api/status` has `liveview.color`.
- **The 2026-11-15 stream fields:** `fps_max` goes up to 6 (the app asks 4 fps for the ROI and 2 for
  the overview since 2026-11-18 — §11 — and 3 before that; the API default is 4); the start/settings
  summary and `status.liveview` carry `capture`
  (`"stream"`/`"exposure"`), `stream_note`, `depth_bits` and `interval_ms`; `/api/liveview/frame`
  adds `X-Capture` and `X-Depth-Bits`. `ADP_LIVEVIEW_STREAM=0` disables the stream mode (single
  exposures, as before); the stream asks for 8-bit stream frames by default and
  `ADP_LIVEVIEW_STREAM_16BIT=1` asks for 16-bit instead (the R3 default until bench B26 step 5
  passes at 16-bit; 16-bit was measured on the bench: little-endian, 2 B/px; the service drop-in to
  set it for the worker is in §11). 8-bit stream values are scaled by 64 into 16-bit-equivalent ADU
  (N2, measured on a dark flat scene only) and only a camera-facing settings change restarts the
  stream (N1: the stretch and the region view's colour are render-only, and a settings body that
  changes nothing does not even reach the worker). `POST /api/ekos/stop` stops a running live view
  first and answers its stop result in `liveview` (or null) (N3). When the INDI server
  dies under a live session, the app raises the `indi_hung` alert ("tap Restart KStars") unless the
  INDI monitor already has that incident open. The stream path through the app is **not yet
  exercised on the Pi** (bench B26); the 16-bit byte order and the binned overview frame were
  measured on the bench (HANDOFF, 2026-11-15).
- **The 2026-11-17 GPS fields (phase 2):** `status.gps` and `GET /api/gps` (a fresh read) report
  `{state: "absent"|"no_fix"|"2d"|"3d", lat, lon, height_m, satellites_used, satellites_seen,
  age_s, detail}` — the read runs off the `/api/status` path (`BackgroundProbe`). On the first
  good fix of the boot the server **adopts the site automatically, once** (`source:"gps"`,
  `auto:true`, one `info` alert), so no tap is needed; a later lost fix never moves it. `POST
  /api/site {"source": "gps"|"default"}` stores a fresh manual fix (replacing an automatic one) or
  an explicit default that also blocks automatic adoption for the boot (409 `no_gps_fix` without a
  3D fix, 400 for another source), and `status.site` reports `{source, auto, lat, lon, height_m,
  set_at}` (a site from an earlier boot is stale). Slew/watch/align jobs started from the app
  without explicit `site_*` get the night site as `--site-lat/--site-lon` (and `--site-height`
  where the tool takes one). The GPS hardware side is V17 (§5); the app routes are **unit- and
  mock-tested only**.
- `GET /api/preview/frames?limit=N` (1..50) and `GET /api/preview/frame?path=<abs>&color=0|1` — the
  Image screen's **Last frames** panel. Preview errors: 400 `bad_request`/`bad_path`, 404
  `not_found`, 503 `render_failed`, 504 `timeout`.
- `GET /api/preflight/last` now also returns `boot_id`, `stale` (true when the stored result was
  made under an earlier boot), and (2026-11-18) `fresh` (this boot **and** younger than 6 h — the
  Tonight checklist's rule) and `age_s`.
- **The 2026-11-13/14 routes and fields** (code `51951ef` + `0ffa137`, installed 2026-11-13; `19258eb`,
  installed 2026-11-14 — the installed app is `19258eb`): `POST /api/ekos/restart`
  `{"confirm": true[, "force": true]}` (409 `sequence_running`/`phd2_guiding` unless `force`; 409
  `motion_busy`/`camera_busy`/`kstars_foreign`/`kstars_starting` never overridden; 503
  `systemd_unavailable`); `POST /api/ekos/start` is 409 `kstars_restarting` while a restart runs;
  `POST /api/stop` answers `confirmed` and `detail`; `status.mount.detail` and `status.mount.error`
  (OnStep's own error), with the `tracking_lost` error alert when tracking drops unasked (verified on
  the Pi 2026-11-14) and the `indi_hung` alert when the server or the driver goes deaf (`19258eb`:
  liveness requires the mount's own `CONNECTION` answer — constants `INDI_PING_INTERVAL_S` 10 s,
  `INDI_PING_TIMEOUT_S` 5 s, `INDI_PING_MISSES` 2, `MOUNT_STATE_GRACE_S` 15 s — and both deaf cases
  answer "tap Restart KStars"; Reconnect mount answers 503 `indi_hung` in that state);
  `POST /api/ekos/sequence` 409 `sequence_exceeds_travel` from the old travel override — **replaced
  2026-11-18 by the 409 `preconditions` list of the start-of-night contract** (`error.detail` =
  `{"items": [{"code", "message", "severity"}], "estimate_min", "left_min"}`; codes
  `mount_unreachable`, `not_tracking`, `mount_error`, `position_not_synced`, `travel_not_reset`,
  `exceeds_travel` as warnings and `not_guiding` / `no_alignment_tonight` as info; **Start anyway**
  re-sends the body with `"accept_warnings": [the listed warn codes]` (`true` accepts all; a warn
  code outside the list refuses again with `detail.unaccepted`; anything else is 400 — 2026-11-19,
  review F6); info items come back in the 200 as `notes`;
  a Dark/Flat/Bias-only sequence skips every mount/travel/position/guiding check). **Since 2026-12-24
  two refusals come first, for every frame type, and `accept_warnings` never overrides them:** 409
  `ssd_unmounted` when the sequence saves to the SSD and the SSD is absent or not answering (it is never
  redirected to the SD card; `error.detail.ssd` = `"absent"`|`"stale"`), and 409 `sequence_running`
  while any sequence runs, one started in Ekos over VNC included, because a start clears Ekos' queue.
  The answer also has
  `sequence.estimate_min` in its answer; the travel auto-stop now also arms when the prompt opens late.
  A start whose target resolves also sets the Where am I framing target when none was set this boot
  or it predates the last START reset (`status.whereami.target_source` says who set it; otherwise
  the Image screen offers **Use <sequence target>**).
- **The 2026-11-18 start-of-night fields and routes** (`status.night`, `status.mount.position`,
  `travel.basis`, the mount tracking/reset routes — server-side unit/mock-tested; bench B28–B30
  **not yet run**): `status.night` is the Tonight checklist — every step
  `{"state": "done"|"todo"|"attention"|"skip", "detail", "at"}` plus `ready {state, missing}`
  (missing = the non-done, non-skip step keys, in the Part-1 order); `status.mount.position` =
  `{"synced", "synced_at", "reason"}` (a Sync Ekos counts only when it was made this boot, after the
  mount last reconnected, after the platform's START reset and after a **Reset mount position**);
  `status.travel.basis` = `"mount"` (the estimate is the platform's own hour angle: the driver's
  `TIME_LST`, else the LST computed from `status.site` and the clock — `status.travel.lst_source`
  `"driver"`/`"computed"` says which; tracking off uses no travel) or `"time"` (the clock estimate,
  `lst_source` null); `POST /api/mount/tracking {"on": true|false}` writes
  `TELESCOPE_TRACK_STATE` and answers `{tracking, error, detail}` (an On the controller refuses
  because its error is set is a 200 with `tracking:false`; off is refused 409 `phd2_guiding` /
  `sequence_running`); `POST /api/mount/reset_position` syncs the mount to RA = LST at the Dec it
  reads (clears "Under Pole Limit Exceeded" without a power cycle) and answers
  `{synced, ra_h, dec_deg, tracking, error, detail}` (since 2026-12-24 it takes 2–4 s longer: at Dec 90
  the E4 reads LST and then settles 12 h away, so the app waits for the settled value and moves the last
  Where am I solve to that one); `POST /api/phd2/guide` answers 200 with `state: "Calibrating"` when PHD2
  calibrates first, takes
  `{"recalibrate": bool}` and `status.phd2.settle` carries a derived
  `{state: settling/settled/failed, detail, rms_px}` for the Guide screen's settle line.
  **2026-11-18:** the sequence answers and `GET /api/ekos/sequences` carry `jobs: [...]` — **every**
  `<Job>` of the file (Ekos appends them) — and the estimate, `frames_planned` and the travel check
  cover all of them; a sequence is exempt only when every job is Dark/Flat/Bias. `GET
  /api/ekos/thumbnail` (the MCP passthrough that always failed on this KStars) was removed; the
  Image screen's preview is `/api/preview/*`. `status.storage.free_gb` is GiB (`df -BG`), the same
  unit and number the preflight `ssd` line prints.
  The preview renders one frame at a time.
- **While the SSD hangs (2026-12-24)** the alignment labels, folders, trend and job starts answer 503
  `storage_stale` ("the SSD is not answering …") at once instead of blocking; an SSD that is simply not
  there still means the SD-card buffer.
- **Sync Ekos near the pole (2026-12-24):** the read-back check measures the RA difference on the sky
  (× cos Dec), so a good sync near Dec 90 is no longer reported as failed; the RA reading itself must
  still be within 5°.
- Start Ekos retries an empty profile list inside its readiness budget (503 `kstars_unavailable`
  "KStars is still loading its profiles: tap Start Ekos again" only if it is still loading at the
  deadline), and a running PHD2 is reconnected by `/api/mount/reconnect` through
  `adp_ekos.phd2_reconnect`.

The server binds only `10.42.0.1` and `127.0.0.1` on port 80 (plain HTTP; not the home LAN). The
Pi does not join home Wi-Fi, so `http://10.42.0.1` is the app's address at home too; the Pi itself
(SSH, VNC, rsync, `dragon-sync`) is reached over Ethernet — `astrodragonpi.local` or the direct
cable — never over Wi-Fi.
Day-to-day commands:

```sh
systemctl status astrodragonpi-app
journalctl -u astrodragonpi-app -f          # one line per request and job state
sudo systemctl restart astrodragonpi-app
```

State lives in `~/.local/state/astrodragonpi-app/` (`state.json`, `jobs/<id>/` with `job.json`,
`console.txt` and `events.ndjson`, `alerts.ndjson`; jobs older than 14 days are pruned). For an
SSH-tunnelled bench test where the hotspot is absent:

```sh
ssh -N -L 8080:127.0.0.1:80 astronaut@astrodragonpi.local
# then on the Mac: http://127.0.0.1:8080
```

The unit is ordered after `NetworkManager-wait-online.service` because `adp_app.py` binds
`10.42.0.1` and `127.0.0.1` independently and does not retry an address that was not up: if the
hotspot starts later, the log says `cannot bind 10.42.0.1:80` and the app is reachable on
`127.0.0.1` only until `sudo systemctl restart astrodragonpi-app`.

Test/deployment overrides (mostly for the `tests/pi` suite): `ADP_APP_BIND` (comma-separated),
`ADP_APP_PORT`, `ADP_APP_STATIC`, `ADP_APP_STATE`, `ADP_BIN_DIR`, `ADP_INDI_HOST`, `ADP_INDI_PORT`,
`ADP_APP_FEATURES`, `ADP_SUDO`, `ADP_SSD_ROOT`, `ADP_BUFFER`,
`ADP_MOUNT_PORT` (the mount's device path, default `/dev/onstep`, checked by Reconnect mount) and the
other names in `Config.from_env` in `pi/adp_app.py`. The bench pass is **B1–B30** (section 5 and
`BENCH_SESSION.md` Appendix B).

### Fallback: Shortcuts

The two Shortcuts still work when the app cannot be used (or while debugging the hotspot). Both use
"Run Script Over SSH": host `10.42.0.1`, port 22, user `astronaut`, SSH-key authentication.

- [ ] Generate the key in Shortcuts and append the public key to `/home/astronaut/.ssh/authorized_keys`.
      Pass: the script runs without a password prompt.
- [ ] **`ADP Time Sync`:** Current Date -> Format Date (ISO 8601, include time) -> script
      `sudo /usr/local/bin/dragon-settime "<Formatted Date>"` -> Show Result. Pass: the result shows
      `before:`/`after:` with the current UTC time.
- [ ] **`ADP Shutdown`:** script `sudo /usr/local/bin/dragon-shutdown` -> Show Result. Pass: the
      result shows "Powering off".

## 9. Night workflow

**Day before:**

- Charge the banks. Pass: all banks show full.
- **Do not run `update-astroarch` / `pacman -Syu` for now.** On 2026-10-25 the pending update moved
  KDE Plasma to 6.8, which drops the X11 session (`plasma-workspace` 6.8.1 conflicts with
  `plasma-x11-session`); AstroArch's VNC (`x0vncserver`) runs on that X11 desktop. pacman refused the
  transaction, nothing changed, and the Pi stays on AstroArch 2.0.10 as shipped (KStars 3.8.4,
  INDI 2.2.4, PHD2 2.6.14). Update only after AstroArch publishes a Plasma 6.8 path
  (github.com/devDucks/astroarch), at least one day before a session: `sudo dragon-snapshot
  pre-update` first (section 5, *Before any update*), then the update, then bench checks
  V2-V6. Never update in the field; `astro-rollback-full` undoes an update, and the snapshot covers
  everything it does not. Pass: preflight has no FAIL.
- **`dragon-refresh` at home with internet before a session (still recommended, no longer urgent).**
  Offline plate solving uses the cached Earth-rotation (IERS) table. The synced toolkit sets
  `iers.conf.auto_max_age = None`, so astropy accepts predictions past the table's last measured day
  instead of refusing recent frames with "interpolating from IERS_Auto using predictive values that
  are more than 30.0 days old". **There is no expiry date any more**: every field solve simply runs on
  predictions (UT1 error of a few ms, ~0.01-0.1 arcsec, far below the ~1 arcmin noise of these
  measurements), and each result records how old they are (`ut1.prediction_age_days`). The Pi's table
  is `astropy-iers-data 0.2026.10.19`, last measured **2026-10-08** (18 days old on 2026-10-26, where
  the old rule would have failed on 2026-11-08). Preflight PASSes with an info note under 60 days and
  WARNs above it — never FAILs; `dragon-refresh` prints the version, the last measured day and the age.
  Refreshing at home is about using measured values again and staying current. The Mac's offline
  toolkit runs use the same kind of cached table (and the same `auto_max_age = None`); refresh it with
  `uv run --no-project --with numpy==2.5.3 --with astropy==8.0.1 --upgrade-package astropy-iers-data
  python -c "import astropy_iers_data as d; print(d.__version__)"`.

**Field:**

1. Cable per section 3; power on Pi -> hub -> E4. Pass: preflight `e4`, `guide_cam`, `main_cam`,
   `main_cam_link` all PASS.
2. Join the iPhone or Mac to the Pi hotspot.
   - **Phase 1:** run `ADP Time Sync` (or `mac/dragon-timesync.sh`) every session.
   - **Phase 2:** run it only if preflight `clock` FAILs. A `gps` WARN "no fix yet" is normal for the
     first 5-15 minutes; the DS3231 covers time until then.
   Then VNC in and run `dragon-preflight` in Konsole. Pass: no FAIL lines.
3. Continue only with no FAIL. A `platesolve` WARN means use PHD2 drift alignment tonight — unless it
   is only the IERS predictions note (a >60-day-old table), which does not stop offline solving. A
   `travel` WARN means the alpha travel camera (section 7) needs attention: with `--no-travel-cam` (or
   no calibration file) `dragon-slew` just runs on the position estimate. An `ssd` WARN "SSD not
   attached" means tonight runs on the SD-card buffer: point the AstroDMx and Ekos capture
   directories at `~/adp-buffer/Astrophotography/...` (section 6) and run `dragon-offload` the next
   time the SSD is attached. A `rootfs` WARN only
   means the card is getting full (with the buffer in use, offload and clear it). Pass: the
   night plan accounts for it.
4. AstroDMx: connect the SV705C and focus with the Bahtinov mask. Pass: a sharp focus frame.
5. Polar alignment. **Fast path — semi-automated slew:** track on, center a field, set AstroDMx to its
   alignment timelapse (1 s frames, 3 per burst, one burst every 15 s) writing into an object folder —
   or write the same bursts with no AstroDMx, `dragon-capture <object>` (section 7) — then run
   `dragon-slew /Volumes/DragonSSD/Astrophotography/<date>/<object>` (without the SSD: the same path
   under `~/adp-buffer/Astrophotography/`); it slews, measures each
   cycle and prints one **full** move to make (no halving) — apply it, press Enter, repeat. With the
   travel camera calibrated (section 7) every cycle also prints the real platform position before and
   after the slew and refuses a slew that would run past the end of the marks; add `--no-travel-cam`
   if that alpha check misbehaves. **Fallback
   — the timelapse loop below**, or `dragon-watch` (3 × 1 s frames every 3–5 min) when you
   prefer to move the base by hand between bursts.
   1. Track on. Center a field: the `north-align` field at RA ~ 5.29 h, Dec ~ 45.9 deg (used
      2026-10-24), or any field with known coordinates. Pass: the field is centered and tracking.
   2. Run the AstroDMx alignment-preset timelapse with object name `north-align`. Do not touch the
      scope during the 5-minute gap. Pass: 2 bursts of 5 frames land in
      `<date>/north-align/`. (`dragon-capture north-align --frames 5 --bursts 2 --interval 300`,
      section 7, does the same without AstroDMx.)
   3. In Konsole:
      ```sh
      dragon-align /Volumes/DragonSSD/Astrophotography/<date>/north-align --hint-ra 5.29 --hint-dec 45.9
      ```
      - Phase 1: near home this uses the balcony default site; elsewhere add
        `--site-lat/--site-lon/--site-height`.
      - Phase 2 with a 3D fix: add `--site-gps` instead.
      - Use `--blind` instead of the hints if the field coordinates are unknown; blind solves on a
        Pi 4 can be slow and the toolkit timeout is 300 s.
      - Without the SSD, use `~/adp-buffer/Astrophotography/<date>/north-align` as the raw dir; the
        wrapper prints the one-line notice and writes its output to the buffer's `validation/`.
      Pass: exit 0 and `summary: .../summary.json` printed.
   4. Read the median (first element) `pole_error_deg`, `alt_error_deg` and `az_error_sky_deg_west`
      of the pair in the printed summary, and read the `correction <pair>: ...` line for the mm and
      direction to move. **Apply ONE correction** (the toolkit halves any correction over 2 deg and
      marks it "(halved: re-measure)"), tape-mark the corrected foot positions, then re-run with the
      next object name (`north-2`, `north-3`, ...). Target total error under 0.5 deg. Pass: the next
      run's median `pole_error_deg` is smaller.
   5. Repeat with object names `north-2`, `north-3`, ...; each gets its own folder and output.
   - For a commanded-slew three-frame check, use `dragon-solve` with the "Three-Frame Mode"
     example of `docs/agents/toolkit/platesolve.md` (section 7), Pi paths unchanged.
   - Without a GPS fix away from the home area, pass `--site-lat/--site-lon/--site-height`
     (for example, dark site: `45.45570000000000 -71.15000000000000 400`, per `docs/agents/toolkit/platesolve.md`).
   - The fallback method is PHD2 Polar Drift Alignment.
6. Disconnect the SV705C in AstroDMx. KStars -> Ekos -> `ADP Platform` -> Start. Pass: the
   profile starts cleanly.
7. PHD2: Connect -> Loop -> focus the guide scope (on SNR 20-60 stars) -> calibrate -> guide. Pass:
   guiding is on.
8. Ekos Align solve to check framing, then run the Ekos sequence (at most 60 min). Disconnect VNC; the
   Mac can sleep. Pass: V14 (frames advance while VNC is closed). **First night:** run `test-5s`
   first and read the background, then `bb-30s` or `nb-30s`; skip the 60 s subs and the flats; take
   `cal-darks-30s` capped while packing up (section 6, *Sequences*).

**Travel reset:** stop the sequence and guiding, reset by hand, re-center, re-calibrate if the
pointing changed a lot, start a new block. Pass: a new block runs.

**End of travel.** At 5 minutes left the app asks whether to keep imaging (sheet with **Keep going** /
**Stop now**). **Keep going** carries the sequence past the end of travel; if nobody answers, the Pi
stops the sequence and guiding itself at zero, raises the `travel_end` alert and shows "Stopped at end
of travel" (tracking and the motor untouched). Either way the platform must be rewound and **Platform
is at START** tapped before the next block. Pass: the card appears (B15) and the next block runs.

**Drift tests and planetary:** follow the hand-off rule and capture with AstroDMx.

**End of night:**

1. Close AstroDMx, KStars and any Konsole sitting in the SSD. Pass: `dragon-shutdown` does not list
   open processes.
2. Run `ADP Shutdown` (or `mac/dragon-shutdown.sh`). Pass: it prints "Powering off".
3. Once the ACT LED stops, remove power: Pi, then hub, then E4. Pass: the green ACT LED is dark.

**Morning:** move the SSD to the Mac. AstroDMx folders and `validation/<date>_field_*` alignment
outputs are where they would be if the Mac had run them. Ekos subs are under
`Astrophotography/ekos/`.

If the night ran on the SD-card buffer (preflight `ssd` WARN "SSD not attached"): the data is still
on the Pi. Power the Pi on with the SSD attached at home and run `dragon-offload` (section 6) — it
copies, verifies by sha256 and then clears the buffer — before moving the SSD to the Mac and before
reusing the card for another session.

## 10. Clock & GPS

**DS3231 wiring** is in section 3.

- [ ] After the provisioned reboot (phase 2), `sudo i2cdetect -y 1` shows `UU` at 0x68. Pass: `UU` at
      0x68 and `/dev/rtc0` exists.
- [ ] **First RTC write, at home:** after `chronyc tracking` shows `Leap status : Normal`, run
      `sudo hwclock --systohc && sudo touch /var/lib/astrodragonpi/rtc_written`. Pass: preflight `rtc`
      PASS. From then on, every `dragon-shutdown` refreshes the RTC whenever chrony is synchronized.
- [ ] **GPS check:** `cgps -s` shows a 3D fix. Pass: also `chronyc sources` lists the `NMEA`
      refclock.

**GPS in the app (added 2026-11-17; unit- and mock-tested, not yet exercised on the Pi).** The
server reads gpsd itself — stdlib socket to `ADP_GPSD_HOST`:`ADP_GPSD_PORT` (default
127.0.0.1:2947), `?WATCH={"enable":true,"json":true}`, TPV + SKY for a bounded time — on a
`BackgroundProbe`, so a dead or silent gpsd never stalls `/api/status`. `status.gps` and
`GET /api/gps` (a fresh read) report `{"state": "absent"|"no_fix"|"2d"|"3d", "lat", "lon",
"height_m", "satellites_used", "satellites_seen", "age_s", "detail"}`; `3d` uses the same test as
`dragon-gps` (TPV `mode==3` with numeric `lat`/`lon`; height from `altMSL` else `alt`). On the Align
screen the **Site** row shows **Balcony (default)**, a stored fix, or an automatic one
("GPS (auto) …"), with **Use current location** (enabled only with a 3D fix) and **Use default**;
Tonight shows the one-line GPS status (plus "· site follows GPS automatically" while the site is
automatic). The first **good** fix of the boot (3D, 4+ satellites used, finite non-(0,0)
coordinates, height in -500..9000 m) is adopted **by itself, once** — `source:"gps"`, `auto:true`,
one `info` alert "site set from GPS: 46.12° N, 74.90° W, 250 m" — and later readings never move it
(a lost fix keeps it). `POST /api/site {"source": "gps"}` takes a fresh manual fix (it replaces an
automatic one; 409 `no_gps_fix` without a 3D fix) and `{"source": "default"}` goes back to the
balcony **and blocks automatic adoption for the rest of the boot**; `status.site` reports
`{"source", "auto", "lat", "lon", "height_m", "set_at"}`. Every slew/watch/align (timelapse) job
started from the app gets the night site as `--site-lat/--site-lon` (and `--site-height` where the
tool takes one) unless the request carried its own `site_*`; a record from before a reboot is stale
and the new boot adopts again. The CLI wrappers are unchanged (`--site-gps` only when asked).
**V17 proves the GPS itself; the app's Site row still needs one bench run.**

**Time priority:** chrony (NTP at home, GPS NMEA in the field) > DS3231 at boot > manual iPhone/Mac
sync.

## 11. Troubleshooting

- **The app took about 2 minutes to answer after a boot without Ethernet** (fixed 2026-11-17):
  `astrodragonpi-app.service` was ordered after `network-online.target`, and on this Pi that target
  is held by `systemd-networkd-wait-online` for end0 until its 2-minute timeout (NetworkManager's own
  wait finished at 14 s). Step 20 now orders the app after `NetworkManager-wait-online.service`
  only; the server also retries a failed bind itself ("bind retry: now listening on
  http://10.42.0.1:80"), so even a missing hotspot address only costs the first retry. Re-run
  `sudo bash ~/astrodragonpi/provision.sh` to rewrite the unit. (`systemd-networkd` and
  NetworkManager both manage end0, which is why end0 holds two DHCP addresses; disabling networkd
  needs sudo and was left alone.)
- **"PHD2: Lost connection to camera" over and over** (bench 2026-11-17): the ASI120MM dropped every
  20-30 s, on a hub port and on a Pi socket alike, and PHD2 stopped looping by itself after about
  2 min. A reboot cured it on the same cable and socket (5 min loop, no losses). The alert now says
  so: stop guiding, reboot the Pi (End -> Shut down Pi, then power on); still dropping: another USB
  cable. The kernel's steady `usb 1-1.3: reset high-speed USB device` lines while PHD2 loops (about
  48/min) continued unchanged while it worked, so they are not the warning sign.
- **Start PHD2 answers "equipment failed to connect: mount"**: Ekos is not started. PHD2 reaches the
  mount through the INDI server Ekos runs; tap Start Ekos, then Start PHD2 again (the error now says
  this). The camera still connects, so Loop works without Ekos.
- **`dragon-sync` self-test failed:** the new version was not switched in; the Pi keeps the previous
  toolkit. Read the failing check in the output, fix the toolkit in `toolkit/` in this repo, and push
  again with `bash mac/dragon-sync.sh`.
- **Geometry differs after a sync:** the Pi keeps its own `platform_geometry.json` and prints both
  values. Pass `--geometry-from-source` to `dragon-sync` only when you mean to replace the Pi's copy
  with the Mac's (`toolkit/platform_controller/platform_geometry.json`).
- **E4 USB ID** — `1a86:7523` (CH340) is **verified on this Pi** (2026-11-07, `/dev/onstep` →
  `ttyUSB0`). If `lsusb` ever differs, put its vid:pid into `99-astrodragonpi.rules` and reload udev.
- **G72 USB ID** is unverified (expected u-blox `1546:01a7`/`01a8` on `/dev/ttyACM*`).
  - If `lsusb` shows a different vid:pid that does not collide with the E4, replace the IDs on the
    second rule line.
  - If it shows `1a86:7523` (the same CH340 as the E4), switch both lines to port-based matching:
    replace the `ATTRS{idVendor}...ATTRS{idProduct}...` part of each line with
    `ENV{ID_PATH}=="<value>"`, using the `ID_PATH=` value from
    `udevadm info -q property -n /dev/ttyUSBn` for each device. Keep the E4 on Pi black USB 2 #2 and
    the GPS on the hub, since port-based rules depend on fixed ports.
- **DS3231 is a ZS-042 and desoldering is not an option:** do not fit a CR2032. Buy the mini CR1220
  Raspberry Pi DS3231 module instead.
- **A GPS dongle plugged in after boot was not picked up** (fixed 2026-11-17): `/etc/default/gpsd`
  had `USBAUTO="false"` + `DEVICES="/dev/gps0"`, so udev's `gpsdctl` did nothing and the dongle
  stayed dead until `systemctl restart gpsd`. Step 17 now writes `USBAUTO="true"` with `DEVICES=""`
  (udev hotplug owns the receiver); re-run `sudo bash ~/astrodragonpi/provision.sh` — step 17
  reports `changed` and restarts gpsd — and a late plug or a hub re-enumeration is picked up within
  seconds (`cgps -s` shows the fix).
- **No GPS fix at the balcony** (partial sky): time is still correct from the DS3231 (V16),
  and the plate-solve site falls back to the balcony `SITE_DEFAULTS`, which is that location.
- **Camera USB IDs** — verified on this Pi 2026-11-07: SV705C = **`f266:9a0a`** (product string
  `SVBONY SV705C`), ASI120MM Mini = **`03c3:120c`**. `SVBONY_USB_MATCH` matches either the vid:pid or
  the product string (`svbony|f266:9a0a`), and `ZWO_USB_MATCH='03c3:'` matches the whole ZWO vendor,
  so both checks survive a move to another port or hub. If a camera ever reports other IDs, set the
  match constant to its `lsusb` vid:pid.
- **SV705C on a 480 Mb/s link** (preflight `WARN main_cam_link`): it must be on a USB 3 port with its
  USB 3 (SS) cable. The hubs present a USB 2 and a USB 3 half — use the blue 5 Gb/s ports; a 1 s
  16.8 MB frame leaves almost no headroom on USB 2. Check where it landed with
  `for d in /sys/bus/usb/devices/*/; do [ -f $d/idVendor ] || continue; [ "$(cat $d/idVendor):$(cat $d/idProduct)" = f266:9a0a ] && echo "$(basename $d) $(cat $d/speed) Mb/s"; done`
  (`2-…` is the Pi's USB 3 bus at 5000 Mb/s; any `1-1.x` address is the USB 2 bus at 480 Mb/s — on a
  Pi 4, `1-1` / `2109:3431` "VIA Labs Hub" is the **Pi's own built-in hub**, not an external one, and
  a USB 3 hub also shows a USB 2 twin there, e.g. `05e3:0610` beside `05e3:0626`). A hub's
  `MaxPower 0mA` is a fixed descriptor: it does **not** prove the hub's supply is actually connected.
- **HFR and FWHM read "—"** (the Focus screen's readout and its trend): the frame holds no star the
  finder accepts. It reports a star only when a source stands clearly above the noise — its peak at
  least 8 robust sigmas over the sky, at least 4 connected pixels above the noise (a hot pixel is
  1–2), and a half-flux radius inside 3 display pixels (6 camera pixels in the 512 px region view)
  — so a **capped lens, a closed dome, a cloud or a frame of hot pixels** shows the
  dash instead of a number (bench 2026-11-09: a capped SV705C at gain 260, 0.5 s reported "6 stars,
  HFR 8.47 px" on such a frame; it now reports none). A **saturated** frame is the same story:
  every star is clipped, so there is nothing to measure. Nothing else changes — the stretch, the
  stream and the captures are untouched, and a real star field reads HFR/FWHM as before. The
  **best** line of the HFR trend card says **"no star yet"** in that state (frames do arrive), and
  **"no frame yet"** only before the session's first frame — 7adcc3b made the finder report no star
  on a starless frame, so the old wording claimed there was no frame.
- **The live view says "single exposures: …"** (one small line on the Focus screen): the camera's
  video stream is not in use and the app fell back to single exposures. The line names the reason —
  an exposure above 2 s, a driver without `CCD_VIDEO_STREAM`, `ADP_LIVEVIEW_STREAM=0`, a driver that
  refused the 2×2 binning for the overview, or a stream that gave no frame (the stream is switched
  off and the session keeps single exposures). An **8-bit** tag means the driver sent 8-bit stream
  frames — the default since 2026-11-15 (the driver wedged during focusing at 16-bit; bench B26
  step 5 must pass at 16-bit before it can become the default). `ADP_LIVEVIEW_STREAM_16BIT=1` asks
  for 16-bit by hand; it must reach the **worker**, which inherits the app unit's environment, so
  set it on the service: `sudo systemctl edit astrodragonpi-app` → an `[Service]` section with
  `Environment=ADP_LIVEVIEW_STREAM_16BIT=1`, then `sudo systemctl restart astrodragonpi-app`
  (the editor writes `/etc/systemd/system/astrodragonpi-app.service.d/override.conf`), and remove
  it afterwards with `sudo systemctl revert astrodragonpi-app` — `revert` deletes every drop-in for
  this unit — plus a restart. `provision.sh` step 20 writes only the unit file itself and restarts
  the service; it never touches the `.service.d/` drop-ins, so the override survives a provision
  re-run. HFR/focus is unaffected either way: an 8-bit frame is shown in 16-bit-equivalent ADU
  (×64, N2), so **Peak** stays on a normal frame's scale in 64-ADU steps and clips at 16 320 ADU,
  and the app labels that **8-bit clip** instead of a saturation warning. Start live view again to
  retry the stream. A stream that leaves the camera binned would be
  a bug: the worker switches `CCD_VIDEO_STREAM` off and restores `CCD_BINNING` 1×1 (always 1×1,
  never the previous value), `CCD_FRAME`/`CCD_STREAM_FRAME` full frame, `LIMITS`, `STREAM_FULL_DEPTH`,
  `CCD_STREAM_ENCODER` and `STREAMING_EXPOSURE` on every exit path, and raises an error alert when a
  restore fails (bench B26 checks this). Since 2026-12-25 that includes a `CCD_BINNING`, `CCD_FRAME`
  or `CCD_STREAM_FRAME` that does not read back as restored within 1.5 s; before, a driver that
  stayed silent only gave a warning. With a **wedged driver** the worker can be SIGKILLed about
  20 s into a stop: the restore is then unconfirmed, so the app raises the error alert "… the camera
  may be left streaming or binned; tap Restart KStars" and the stop answer (also Stop Ekos's
  `liveview` field) reports `restored: false` (N7). The next session's Start forces binning back to
  1×1, so a binned camera does not persist (R5).
- **The live-view picture collapsed and painted over the Focus screen** (owner, 2026-11-18): the
  `<div class="live-view">` opening tag was dropped by the HTML parser because a stray `…` character
  sat just before it in the Focus template, so the 250 px box (and the frame image inside it) did
  not exist at all: the HFR row moved up under the frame-rate row, **Auto stretch** floated at the
  very top of the screen (`position:absolute` with no box left to sit in) and the grey frame painted
  over the metrics and the step controls without moving on a scroll. Fixed by deleting the stray
  character and pinning the box with `.live-view{flex:none}` (it is a flex item of the scrolling
  Focus screen, so it must never shrink). `tests/webapp_ui/test_ui_e2e.py` now measures it in WebKit:
  250 ± 2 px at 1× and 2×, the frame image and Auto stretch inside the box, the metrics below it,
  and the box and its image moving together when the screen scrolls 200 px.
- **"single exposures: …" stayed on screen while the stream was running** (owner, 2026-11-18): the
  note was rendered from the last reported `stream_note` alone, so the colour overview's note ("the
  colour overview uses single exposures until the binned mosaic is known to be GRBG") survived the
  switch to Star 1:1 streaming. The note now follows the current frame's own capture path (the
  frame's `X-Capture` header, the start/settings answer, or `status.liveview.capture`): a streaming
  frame never shows it, a single-exposure frame shows the worker's reason, and a view switch or a
  new session clears it.
- **The region view never streams — the live-view line says `… rejected CCD_STREAM_FRAME: Error:
  Invalid range for Left (X). Valid range is from 0 to 511. Requested value is 1672`** (fixed
  2026-11-18, in the worker, not yet on the Pi until the next install): the driver's
  `CCD_STREAM_FRAME` range check follows the *current* `CCD_FRAME` — with the 512 px region
  applied, X was valid only up to `CCD_FRAME WIDTH - 1 = 511` — so the centred 512 px stream
  window at X=1672 was refused and the session fell back to single exposures (a full-frame
  overview then costs about 2.9 s a frame). The worker now puts `CCD_FRAME` back to the full
  sensor before it writes `CCD_STREAM_FRAME`, and the region stream takes X/Y from the ROI's own
  offset; a settings change back to exposures puts the region back on `CCD_FRAME`. A driver that
  still refuses the frame keeps the fallback and the driver's message in `stream_note`.
- **The overview never streams — the live-view line says `… five malformed stream frames in a row
  (stream frame is 522240 B; expected 2101520 B …)`** (fixed 2026-11-18, in the worker, not yet on
  the Pi until the next install): the overview wrote `CCD_FRAME` **1928×1090 under 2×2**, i.e. in
  binned units, but the driver reads both frame properties in **unbinned sensor units**. It took
  that as a 1928×1090 window and streamed the top-left 960×544 (its own "Incompatible frame width
  964px. Reducing by 4px") while the worker expected 1928×1090 — five malformed frames, then
  single exposures, and the session stayed there through later view switches. The overview now
  sets `CCD_FRAME` 0,0,3856,2180 and requests the same unbinned `CCD_STREAM_FRAME`; the driver
  converts to its 1928×1090, and **the size it really sends comes from its own echo or the first
  frame**, never from `width // 2` (its own rounding: 964 → 960, 545 → 544).
  `CCD_STREAM_FRAME`'s readback can also lag (measured: `0,0,3856,2180` while the frames were
  already 512×512), so an exact readback match is no longer a fallback condition. A **view**
  geometry fallback (the binning, or the stream frame the driver refuses) now blocks only the
  view that failed: the next change to another view (region ↔ overview) tries the stream once
  more, and a driver that refuses the frame still falls back with its own message in
  `stream_note`.
- **The overview falls back to single exposures right after Start, the Star 1:1 view says "the
  driver does not accept a hardware ROI", or Stop reports `restored: false`** (soak 2 and the
  2026-11-18 post-install check, fixed in the worker, not yet on the Pi until the next install):
  the SV705C sends its property definitions in a **burst** when the worker connects — the stream
  properties (`CCD_VIDEO_STREAM`/`CCD_STREAM_FRAME`/`STREAMING_EXPOSURE`) arrive last, ~15 ms
  behind the core set, and the stream set is defined twice — and the worker used to decide from
  presence before the burst was in: 9 of 10 fresh overview sessions fell back with "the driver has
  no CCD_VIDEO_STREAM/CCD_STREAM_FRAME/STREAMING_EXPOSURE" (soak 2: 21 of 30), the mid-session
  overview → region switch lost its hardware ROI (software ROI, single exposures), and the restore
  of a binned session ended `restored: false`. The 2026-11-18 diagnosis — that the driver
  **deletes** those properties while it applies a `CCD_BINNING` change — was wrong: measured
  2026-11-19 with a read-only watcher, the driver never sends `delProperty` at any point, and a
  binning write only makes it re-send its `def*Vectors` ~35 ms later (which can pass for the echo
  of the worker's next write). The worker now waits (bounded 3 s) for the driver's definitions to
  have been quiet for 0.3 s before it decides from presence — at session start, before the
  leftover-stream check, the camera snapshot and the capture plan — and, after every
  `CCD_BINNING` write (the stream setup, the exposure overview and the restore), before it writes
  the next property; the capture plan itself waits too, so a mid-session re-definition cannot
  read as "no stream".
- **The same fallback note, or a camera left at the region size or still streaming after Stop, when
  the CPU is busy at Start** (found in the tests, fixed 2026-12-25 in the worker, not yet on the Pi
  until the next install, unverified on hardware): the start's wait above ended after 0.3 s of quiet
  even when the stream properties were still missing. If they then came late, the session either
  stayed on single exposures or streamed without having recorded them, and Stop skipped their
  restore with no error. The start now waits until they are there **and** the definitions have been
  quiet for 0.3 s, still bounded at 3 s; a driver that genuinely lacks them falls back to single
  exposures with the same note after those 3 s, once per start. A property defined later still is
  recorded before the worker first writes it (the two frame properties as the full sensor), so the
  restore covers it. A stream the session switched on always gets `STREAM_OFF`, whatever the
  readback says, and the exit checks the stream once more, also after a fallback.
- **The region view falls back to single exposures after the colour overview** (`stream_note`: "five
  malformed stream frames in a row … 8406080 B"; seen on the Pi 2026-12-25, fixed in the worker, not
  yet on the Pi until the next install, unverified on hardware): the camera sent full-sensor stream
  frames although `CCD_STREAM_FRAME` still read back as the region, so the worker had skipped writing
  it. Every stream start now writes `CCD_STREAM_FRAME`, whatever it reads. On an older version, stop
  and start the live view.
- **The live view stops mid-session with "timed out after 10 s waiting for the camera to be idle"**
  (soak 2, 2026-11-18, fixed in the worker, not yet on the Pi until the next install): a readout
  stalled mid-session in exposure mode and left `CCD_EXPOSURE` Busy; the start hardening of
  2026-11-18 only covered the session start, so every following exposure waited its 10 s for idle
  and five in a row ended the session (worker exit 1, the app restarted it). The exposure path now
  aborts and settles the camera the same way the start does (`clear_stuck_exposure`) on the first
  idle timeout and retries the wait once; only a second timeout counts as a frame error. A camera
  that never idles — aborts ignored — ends the session at once with "… still Busy after
  CCD_ABORT_EXPOSURE …" and the app's error alert.
- **The overview stream's default drops from 3 to 2 fps** (soak 2, 2026-11-18): the full-frame
  overview at 3 fps averaged 77.6 °C (the soft limit flagged most of the time) against 73.0 °C for
  the region stream at 4 fps, and KStars receives every stream frame anyway (73–81 % of a core
  with full-size exposure frames against 27 % with the region stream). The Focus screen's overview
  now asks for 2 fps by default — `fps_max` still caps it and the API allows up to 6, the region
  stays at 4 — so the overview sends about two thirds of the frames and runs cooler.
- **The live view stops right after Start with "timed out after 10 s waiting for the camera to be
  idle"** (soak 2026-11-18, fixed in the worker): the previous session had left an exposure
  running. A single `CCD_ABORT_EXPOSURE` read Idle at first, and the SV705C flipped back to Busy
  ~2 s later, for good (measured 2026-11-08), so every exposure attempt waited its 10 s for idle
  and five in a row ended the session. The start now aborts the way the exit path does (`settle`:
  keep aborting until `CCD_EXPOSURE` has stayed quiet) and confirms `STREAM_OFF` first when a
  hard-killed session left the stream on. A camera that stays Busy — aborts ignored — ends the
  start with "… still Busy after CCD_ABORT_EXPOSURE …", exit 1 and the app's error alert; the
  `indi_hung` "tap Restart KStars" advice still appears when INDI itself is gone.
- **The live view stops with "INDI is not answering: tap Restart KStars"** (an error alert while the
  Focus screen says the session stopped): the INDI server vanished under the stream — the known
  2026-11-15 wedge ends with `indiserver` exiting, taking the mount driver and PHD2's INDI link with
  it. KStars itself is still running, so **Restart KStars** (the button on the alert) is the cure;
  the live view does not need a separate restart. A server that is merely *deaf* (still listening,
  answering nothing) raises the same alert from the INDI monitor about 15–25 s later; if INDI was
  simply never started, the status line still says "tap Start Ekos" instead.
- **`dragon-shutdown` exit codes and modes.** 0 powered off, 1 started without `sudo` (and without
  `--check`), 2 usage or refusal — a process holds the SSD, so it prints the list plus "close these
  apps (AstroDMx, KStars, file manager, Konsole cd'd into the SSD) first" on stderr and powers nothing
  off — and 3 the unmount failed ("failed to unmount /Volumes/DragonSSD; not powering off"), which
  means the exfat volume may be dirty; check it with `diskutil verifyVolume /Volumes/DragonSSD` on the
  Mac. `dragon-shutdown --check` runs as any user, lists the SSD's holders as JSON and never powers
  anything off (`{"mount","mounted","fstype","holders":[{"pid","command"}],"exit_code"}`, exit 0 with
  no holders, 2 with them; `mounted:false`/`fstype:"autofs"` means the SSD is attached but idle), and
  `dragon-shutdown --json` prints that object for a real shutdown instead of the progress lines (they
  move to stderr).
- **Forgotten login/sudo password** (`sudo` says "Sorry, try again"; SSH still works with the key):
  you need a keyboard and an HDMI monitor on the Pi, because the console is `tty1`.
  1. Shut down: `bash mac/dragon-shutdown.sh` (NOPASSWD), or `sudo -n dragon-shutdown` on the Pi.
  2. Put the microSD in the Mac. On the `ALARM_BOOT` volume, back up `cmdline.txt`, then append
     ` init=/bin/sh` to its single line. It must stay one line.
  3. Boot the Pi with the monitor and keyboard attached. At the `#` prompt (root is already mounted
     `rw` by the cmdline):
     ```sh
     passwd astronaut
     sync
     ```
  4. Power off (unplug), restore the original `cmdline.txt` on the Mac, and boot normally.
  Verified on hardware: not yet. The cmdline (`root=PARTUUID=00000000-02 rw rootwait console=tty1 …`)
  was read from this Pi on 2026-11-08.
- **Unmount the SSD without sudo** (to unplug it or check it on the Mac): `sync; udisksctl unmount -b
  /dev/sda2` works for the `astronaut` login via polkit (verified 2026-11-08). The automount re-arms,
  so unplug before anything touches `/Volumes/DragonSSD` again.
- **USB over-current on every port at once** (`over-current change` for `usb2-port1…4` in
  `journalctl -k`, devices dropping or reconnecting every few seconds, the SSD showing 0 bytes): the Pi
  4's four ports share one ~1.2 A power switch, and something is pulling more than that through it.
  `throttled` stays `0x0` because the Pi's own supply is fine. Usual causes are a "powered" hub whose bank
  has switched itself off (it then runs off the Pi), or the NVMe enclosure plugged straight into the
  Pi. Unplug everything but the E4, then add one device at a time, watching
  `journalctl -kf | grep -iE 'over-current|disconnect'`. After a trip the ports can stay latched until a
  reboot. Seen 2026-11-07 (bench log).
- **INDI disconnect may not release the SV705C.** If AstroDMx cannot see it, create a second Ekos
  profile `ADP Platform DMX` without Camera 1. Switch to it with PHD2 equipment disconnected, then
  reconnect PHD2.
- **`astap_cli` download URL breaks** (sourceforge renames happen): download the "Linux 64 bit arm
  (aarch64)" command-line zip by hand from `https://www.hnsky.org/astap.htm` and copy `astap_cli` to
  `/usr/local/bin/`. That page's table mislabels the aarch64/armhf links; the file must be named
  `...Linux_aarch64.zip` and `file` must report `aarch64`.
- **Pi plate solves too slow** (V7 per-frame `elapsed_s` above about 60 s, or blind solves hitting the
  300 s timeout): always pass `--hint-ra/--hint-dec` (from KStars target coordinates). If hinted
  solves are still too slow, use PHD2 drift alignment in the field and run `dragon-align`'s
  inputs on the Mac the next day with the original `solve_timelapse.py` workflow.
- **Tonight's preflight card says "Not run yet tonight · last run <date>":** the stored result was
  made under an earlier boot (`stale: true` in `/api/preflight/last`), so it is not tonight's — tap
  **Run preflight**. The card also drops "all clear" whenever any WARN or FAIL is present. Note that
  the service's old half-core CPU quota is gone (raised to 200 % on 2026-11-11, so jobs, solves and
  the live-view/preview workers are no longer throttled); a solve through the app still shows in `journalctl` as a job, and the throttle counter
  should no longer climb during one.
- **Preflight `platesolve` WARN "IERS predictions are N days old":** harmless. The synced toolkit
  accepts IERS predictions of any age (`iers.conf.auto_max_age = None`), so offline solving continues;
  the UT1 error stays at ~0.01-0.1 arcsec. Run `dragon-refresh` at home when convenient to go back to
  measured values. The older wording "IERS table ... expired <date>" means the *toolkit* is an older
  version that still enforces the 30-day rule: push the current toolkit from the Mac
  (`bash mac/dragon-sync.sh`), then `dragon-refresh`. A `platesolve` WARN that also names `astap_cli`, the D80 database or the uv offline
  cache is the real one — fix that before the session.
- **`dragon-refresh` prints "offline plate solving continues on IERS predictions (last measured day
  …)":** expected since 2026-10-26. The refresh worked; the newest `astropy-iers-data` simply has no
  measured day near today, so field solves run on its predictions. Nothing to do.
- **Under-voltage on the INIU** (preflight `power` FAIL): put the Pi on the Charmast and the hub on the
  INIU. If both fail, buy a 12 V -> 5 V/3 A USB-C step-down powered from the TalentCell.
- **Hub back-powers the Pi** (the Pi stays lit after its own supply is pulled): keep the power-on
  order. If it persists, replace the hub with one that has no upstream back-feed.
- **Wi-Fi drops near USB 3 cables:** move the hub/SSD away from the Pi, or switch the hotspot to 5 GHz
  per AstroArch's 5 GHz guide.
- **The app will not load at home:** there is no home-Wi-Fi path since 2026-11-11 — the Pi's `wlan0`
  runs the hotspot at home too, so join `AstroDragonPi` (its password, not the home network's) and open
  `http://10.42.0.1`, exactly as in the field. For the Pi itself (SSH, VNC) use Ethernet:
  `ssh astronaut@astrodragonpi.local`.
- **No `astrodragonpi.local` over the direct Ethernet cable:** the port falls back to
  `ADP-direct`/`169.254.x.x` when no DHCP server answers, so SSH works with Internet Sharing off. Check
  the Pi first: `nmcli -t dev status` and `ip -br addr show end0`. NetworkManager never re-tries DHCP
  while a profile is active, so after switching Internet Sharing on run
  `nmcli con up "Wired connection 1"` (or unplug/replug the dongle); with no address at all, re-run
  provisioning — step 12b creates both profiles (section 1, "Direct Ethernet from the Mac").
- **AstroDMx missing on the image:** it ships as the package `astro_dmx`. Run
  `sudo pacman -S astro_dmx`; if that is not available, `paru -S astrodmx-capture` as `astronaut`
  (AUR 2.18.2, the same version as the Mac).
- **VNC password (setup):** `provision.sh` writes
  `/etc/systemd/system/x0vncserver.service.d/astrodragonpi-auth.conf` with
  `-AlwaysShared -CompareFB 0 -display :0 -SecurityTypes VncAuth -rfbauth /root/.vnc/passwd`. The Mac
  and iPhone can connect at the same time; the noVNC page asks for the same password. If VNC starts
  asking for a password you did not set, re-run `vncpasswd /root/.vnc/passwd`.
- **macOS Screen Sharing says "incompatible with this version of Screen Sharing":** that is how it
  reports a **wrong VNC password** to this server (verified 2026-10-26: with the right password
  Screen Sharing, TigerVNC Viewer and the browser page `:8080/vnc.html` all connect). Remember only 8
  characters count. Repeated wrong passwords make x0vncserver log `Connections: Blacklisted: <Mac IP>`
  and refuse that address for a while (longer after each failure); wait a minute or two, then retry.
- **`dragon-align` refused the label:** if `solve_timelapse.py` exits 2 (usage error or
  fewer than two bursts) before any solve output exists, the wrapper deletes the fresh output
  directory, so retrying the same `--label` works. An output directory containing results is never
  removed; pass a new `--label` in that case.
- **Stale INDI session (ONSTEPX_REFERENCE.md):** after an E4 power cycle, reconnect `LX200 OnStep`
  before guiding. The old session is dead and will not accept pulse commands. Seen 2026-11-08 when the
  12 V battery ran flat:
  - The E4 rebooted and came back as `ttyUSB1`; udev moved `/dev/onstep` with it.
  - The running driver kept the dead port: properties vanished and the mount never moved.
  - Fix: **Reconnect mount** on the Mount screen (the app's `POST /api/mount/reconnect`: INDI
    `CONNECTION` off/on, so the driver reopens the udev symlink, then both `MOTION_*` confirmed Off
    and PHD2 reconnected when it runs). It reports `pulse_ready` and the tracking state; if it says
    "mount reconnected, but Ekos has not pushed time and site: tap Start Ekos again", do that.
    VNC equivalent: Ekos Disconnect → Connect (or Stop/Start), which also re-pushes time and site,
    then PHD2 Connect All. Bench check B16.
- **Reconnect mount fails** ("the mount did not reconnect: …", or 503 `indi_unreachable`): the mount
  did not answer the INDI `CONNECT` within 20 s, or it refused the disconnect. Check the E4's **12 V
  supply** and its USB cable (a dead or unlucky port can also need a replug), then tap **Reconnect
  mount** again. `no CONNECTION from 'LX200 OnStep'` means the driver is not loaded in INDI: start
  Ekos with the `ADP Platform` profile. 409 `motion_busy` means the platform is moving (or a hold
  press is in flight); 409 `phd2_guiding` means stop guiding first.
- **Mount answers but never moves** (status `Tracking`, `Error: None`, RA frozen, even manual W/E
  gives 0″): the E4's **12 V motor supply is off or flat**. The controller runs on USB power alone, so
  it still talks. Charge or switch on the TalentCell, then tap **Reconnect mount** (or reconnect as
  above).
- **Reconnect mount says "the E4 is not on USB (/dev/onstep is missing)":** the E4 is not enumerated at
  all, so there is nothing to reconnect. Check its 12 V supply first (on 2026-11-12 the E4 lost 12 V for
  20 minutes and the Pi saw nothing wrong), then its USB cable and port, wait for `/dev/onstep` to
  appear (`ls -l /dev/onstep`), then tap **Reconnect mount**. Verified on the installed app 2026-11-14:
  with the owner's USB pull, Reconnect mount answered 503 `reconnect_failed` with exactly that message
  in 4 ms, no 20 s wait.
- **The Mount screen says "Mount not connected" with a reason** (no position, no tracking state):
  "INDI is not running" or "INDI has no mount driver loaded" means tap **Start Ekos**; "mount driver
  is not connected" means check the E4's 12 V and USB, then **Reconnect mount**; "INDI is not
  answering" means the INDI server hung (next entry). The app no longer shows the last values it saw.
- **Alert "INDI is not answering: tap Restart KStars" (`indi_hung`):** `indiserver` stopped answering,
  seen after the E4 lost power (it spun at 93–100 % CPU; libindi 2.2.4.2 bug, not ours). Frames stop and
  new INDI clients time out. **Tap Restart KStars** — Reconnect mount cannot help. (The other deaf case,
  "the mount driver is not answering: tap Restart KStars", means the server is still broadcasting but the
  mount driver no longer answers; the same cure.) Verified on the installed app 2026-11-14, 23 s after
  the E4's USB was pulled.
- **"USB stopped: reboot the Pi" (alert `usb_dead`), or the cameras, the E4 and the SSD all vanish at
  once:** the Pi's USB controller died (2026-11-15, H12: `xhci_hcd 0000:01:00.0: WARNING: Host System
  Error … HC died; cleaning up` in `journalctl -k`, preceded by `device not accepting address …, error
  -71` from the SV705C; `lsusb` lists only the two root hubs `1d6b:0002`/`1d6b:0003`, `/dev/onstep` is
  gone and `/Volumes/DragonSSD` answers "No such device"). Restart KStars, Reconnect mount and replugging
  cannot cure it: **reboot the Pi** (Shut down from the app, or pull the power if it does not switch
  off). Likely cause on that night: the SV705C and the SSD sharing one **unpowered** hub on one Pi port
  [INFERENCE; the same load with the hub powered passed]. Give the hub its own power, or put the camera
  and the SSD on separate Pi USB 3 ports. After the reboot run `diskutil verifyVolume` on the Mac (the
  exFAT volume was not cleanly unmounted) and expect the frame that was being written to be cut short.
  `dragon-preflight`'s `usb` line FAILs in this state when this boot's kernel log shows `HC died`, and
  WARNs "no USB device besides the 2 root hubs" when the log cannot be read; it also WARNs on `error -71`
  enumeration errors earlier in the boot. **App and preflight behaviour not yet exercised on the real Pi.**
- **`/api/status` slow or the storage chip says `disk?`:** the SSD is not answering (hung or gone). The app
  keeps answering with the last free-space reading (`status.storage.stale: true`); Where am I waits.
  Check the SSD and the USB state above.
- **A sequence starts but no frame arrives (alert `sequence_no_frame`), or Start Ekos fails with
  "connectDevices timed out", or exposures hang with the camera Idle:** the KStars/INDI session was
  damaged by a power or USB fault (2026-11-13: the SV705C re-enumerated, its driver crashed, KStars
  aborted on a libindi assertion). Tap **Restart KStars** (Tonight). Field rule: after the mount or
  camera loses power or USB, do not trust the old KStars session.
- **"STOP not confirmed: the mount did not answer" (red box on every screen):** STOP was sent but
  nothing confirmed that the motor is off. Look at the platform; if it is moving, switch off the E4's
  12 V. OnStep cuts a press after 10 s by itself. Tap STOP again once the mount is back; a confirmed
  STOP clears the box.
- **A Light sequence is refused with the start-of-night preconditions (409 `preconditions`,
  2026-11-18):** the phone lists every unmet item as a `{code, message, severity}` plus the
  estimate and the travel left. The **warnings** — `mount_unreachable`, `not_tracking`,
  `mount_error`, `position_not_synced`, `travel_not_reset` and `exceeds_travel` ("the sequence needs
  about 105.3 min but the platform has about 71 min of travel left") — refuse it unless the body
  carries `"accept_warnings"` covering them (`true`, or the list of codes reviewed); the
  **information** items `not_guiding` and `no_alignment_tonight` never refuse and come back as
  `notes` after the start. The phone shows the list with **Start anyway** (re-sends the body with
  the codes it listed) and **Cancel**; if it comes straight back with a new item, something changed
  while the sheet was open (the mount dropped out, a limit): read the new list.
  Shorten the sequence, rewind and tap **Platform is at START**, Sync Ekos, or Start anyway to run
  past the end of travel. A Dark/Flat/Bias-only sequence skips every one of these checks.
- **A sequence is refused with "the SSD is not mounted …" or "the SSD is not answering …"
  (409 `ssd_unmounted`, 2026-12-24):** the sequence saves to the SSD, and Ekos would lose every frame.
  Check the SSD's USB cable and start again; if it is not answering for more than a minute, reboot the Pi.
  There is no **Start anyway**. To image without the SSD, start a sequence whose folder is on the SD-card
  buffer (section 6, *Without the DragonSSD*).
- **The Mount screen's Tracking Off is greyed, or Reset mount position is refused (2026-11-18):**
  `POST /api/mount/tracking {"on": false}` and `POST /api/mount/reset_position` both answer 409
  `phd2_guiding` ("stop guiding first") or 409 `sequence_running` ("stop the sequence first"); stop
  PHD2 or the sequence (or **Restart anyway**) first. `phd2_guiding` also covers PHD2 calibrating and
  "LostLock" (star lost), as it does for nudges, holds, Sync Ekos and Reconnect mount (2026-12-24). Tracking Off is also refused 409 `slew_running`
  while a slew cycle runs. With INDI not running, the driver not connected or deaf, the route answers
  503 `indi_unreachable` (same cures as elsewhere: Start Ekos, Reconnect mount, or Restart KStars);
  tracking On that the controller itself refuses because its error is set answers **200** with
  `tracking:false` and OnStep's error passed through — the fix is **Reset mount position**. A reset
  that cannot read the local sidereal time is 503 `time_unavailable` (Start Ekos to push time/site);
  one whose RA read-back never reaches LST is 500 `reset_failed` — try again, and power-cycle the E4
  (12 V and USB) only if it keeps failing.
- **Tracking Off answers 503 `tracking_failed`: "invalid state switch for property Tracking
  (TELESCOPE_TRACK_STATE). No switch is on." (fixed 2026-11-18):** `TELESCOPE_TRACK_STATE` is an
  INDI one-of-many switch vector and libindi counts the switches the message names, so the old
  write of `TRACK_ON=Off` alone carried no switch On and the driver refused it 3/3 on the E4
  (soak 2) — `TRACK_ON=On` alone had been accepted, which is why only Off failed. The route now
  writes the whole vector (`TRACK_ON=Off` + `TRACK_OFF=On`, and the reverse for On); Reset mount
  position likewise writes the whole `ON_COORD_SET` vector (`SYNC=On`, `TRACK`/`SLEW` Off). If this
  text appears again, the write is partial — a regression, not a mount fault.
- **Tonight's Position row says "not synced …" (2026-11-18):** `status.mount.position` reports
  `synced:false` with a `reason` whenever a Sync Ekos no longer counts — "not synced since the mount
  connected at HH:MM" (a reconnect or a fresh Start Ekos), "the platform was rewound since the sync"
  (a later **Platform is at START**), "the mount position was reset since the sync" (a **Reset mount
  position**), or "the Pi rebooted since the sync". The fix is always the same: point at the target
  and tap **Where am I → Sync Ekos** again. Starting a Light sequence with it unsynced is just one
  item of the 409 `preconditions` list above (**Start anyway** overrides it, at your own risk).
- **A sequence you edited in Ekos was not updated by provisioning, or you want the repo version
  back:** provision never overwrites a sequence you edited on the Pi — it keeps it and only updates
  files still byte-identical to what it installed (sha256s in
  `/var/lib/astrodragonpi/adp-sequences.sha256`). To get `pi/sequences/<name>.esq` back, **delete (or
  rename) that file in `~/adp-sequences/`** and run `provision.sh` again; it reinstalls the repo file.
  Editing in Ekos is the way to keep a personal change. The app's own quick sequences sit in
  `~/adp-sequences/quick/` (the newest 10 are kept; they never appear in the Saved list) and are safe
  to delete.
- **Tracking stops by itself (`Under Pole Limit Exceeded`, `Tracking` Idle, RA frozen):** the E4's
  hour-angle limit (or its power-on position count). **Fixed 2026-11-13** with `AXIS1_LIMIT_MIN -360` /
  `AXIS1_LIMIT_MAX 360` (section 6); the old firmware stopped after about 6 h from power-on
  (measured 5.9 h) and neither Start Ekos nor Restart KStars cleared it. If it still happens: rewind,
  tap **Platform is at START**, then **Reset mount position** on the Mount screen (2026-11-18: syncs
  the mount to the local sidereal time and turns tracking on — bench check B29); power-cycle the E4
  (12 V and USB) only if that fails, then tap Start Ekos. The app raises one error alert
  `tracking_lost` ("The mount stopped tracking: Under Pole Limit Exceeded. Stars will trail. Rewind
  the platform, tap Reset mount position on the Mount screen, then tap Start Ekos (power-cycle the E4
  only if that fails)") and `status.mount.error`/`detail` show why (verified on the Pi 2026-11-14).
- **PHD2 calibration fails ("star did not move enough") or Manual Guide pulses do nothing, while
  INDI W/E motion works:** OnStepX has no date/time/site yet and refuses every pulse guide (error 20).
  Make sure KStars pushes time and location to the mount (§6 Ekos, "Phase 1"), or set them in INDI
  Control Panel -> LX200 OnStep -> Site Management, then retry. Verified headlessly 2026-11-07:
  `:Mgw` → `:GE#` = 20 before; after setting `TIME_UTC` + `GEOGRAPHIC_COORD`, 6 s pulses moved RA
  -45″/+45″, the exact 0.5x figure.
- **`dragon-slew` says "the mount did not move: tap Reconnect mount on the Mount screen (or reconnect
  LX200 OnStep in the INDI panel) -- a stale session after an E4 power cycle?":** the INDI motion
  presses are being dropped by that same stale `LX200 OnStep` session. Tap **Reconnect mount** in the
  app (INDI panel over VNC as the fallback) and rerun; the wrapper always stops both `MOTION_*`
  elements, so the platform is safe meanwhile.
- **The app's 5′ step is refused or reads short:** a 300″ command lands within about ±210″ on this
  rig (the driver's RA readback lags and the press stops predictively), so the button says **≈5′** and
  the result card shows the measured move; near the west limit it is refused with 409 `mount_error`
  instead — nudge east, then **Start Ekos**.
- **`dragon-slew` tells you to reset the platform:** its position estimate (commanded moves plus
  tracking drift) would leave the marks (default `--travel-deg 17.8`). Reset the platform to the START
  (east) end, restart the AstroDMx timelapse, and rerun.
- **`dragon-slew` exits 1 before the prompt:** it needs `indi_getprop` and `indi_setprop`
  (libindi CLI tools) on PATH and the mount reachable; install them on the Pi and connect `LX200 OnStep`.
- **`dragon-watch` refused the label:** `polar_watch.py`'s output directory must be new; pass a
  different `--label`. An existing output is never overwritten.
- **`dragon-watch` and `--site-height`:** `polar_watch.py` takes no height, so the wrapper
  rejects `--site-height` and `--site-gps` drops the GPS height. Use the alignment timelapse wrappers
  when the height matters.
- **Travel camera (alpha) entries** — all unverified until V20:
  - **`snap`/`where` fail at once, or preflight/step 4 WARN "no camera capture tool":** none of
    `rpicam-still`, `libcamera-still` or `cam` is on PATH. `sudo pacman -S libcamera libcamera-tools`
    (both in `extra`, step 4 installs them when the repo has them), or point `ADP_CAPTURE_CMD` at
    a command template containing `{out}`. `rpicam-apps` is not packaged for Arch Linux ARM, so
    `paru -S rpicam-apps` is only worth it if `cam` proves unusable.
  - **`cam -l` lists no camera, or frames are black/garbled:** `cam` needs the libcamera stack
    (`libcamera`, `libcamera-tools`) and a working CSI ribbon; the OV5647 pipeline is `vc4` and its
    tuning is `/usr/share/libcamera/ipa/rpi/vc4/ov5647.json`. Re-seat the ribbon (power off) and check
    `dmesg` for the sensor probe.
  - **Markers too dark/bright with the `cam` backend:** auto exposure caps near 66 ms (15 fps). Pass
    `--shutter-us` and/or `--gain` to `snap`/`calibrate`/`where`/`watch`: `dragon-travel` then writes a
    `cam` capture script (`AeEnable: false`, `ExposureTime`, `AnalogueGain`, and `FrameDurationLimits`
    for exposures over one frame). Verified on this Pi: 500000 us at gain 8 is 15x brighter than auto
    in a dark room. Use the same exposure flags for calibration and later readings.
  - **`cam -l` as `astronaut` says "Could not open any dma-buf provider" / "Failed to register camera
    ov5647: -12":** `/dev/dma_heap/*` is root-only on stock AstroArch. Provision step 5 installs the
    `SUBSYSTEM=="dma_heap", GROUP="video", MODE="0660"` rule; run `sudo udevadm trigger` or reboot.
  - **`dragon-travel: could not import cv2` on the Pi:** step 15's travel cache warm-up was skipped
    or only warned. Run it once at home with internet:
    `uv run --no-project --python 3.14 --managed-python --with numpy==2.5.3 --with opencv-python-headless==5.0.0.93
    --with pillow==12.3.0 python -c "import cv2"` as `astronaut`.
  - **The LED stays dark:** `gpioinfo -c gpiochip0` should list the line after
    `sudo udevadm control --reload-rules && sudo udevadm trigger` (or a reboot); check the module's
    `S` (or `+` on a 2-pin module) on pin 11, `-` on pin 14 and, if present, `VCC` on pin 17 (3.3 V).
    libgpiod v1 and v2 take different `gpioset` forms and
    `dragon-travel` picks one automatically; `ADP_LED_CMD` overrides it.
  - **`where` warns "camera or a marker moved: recalibrate":** `off_axis_mm` is over 3 mm. A marker
    shifted, the camera moved, or the sheet was printed at the wrong scale (check the 50 mm bar);
    re-mount and redo `calibrate start`/`calibrate end`. The 1 m ribbon is the first suspect.
  - **`where` returns `before_start`/`past_end` while the platform is inside its marks:** the stored
    `travel_mm` or the recorded endpoints are wrong (markers printed at a different scale, or start/end
    recorded at the wrong platform positions). `calibrate show` prints the record; delete
    `$HOME/.config/astrodragonpi/travel_calibration.json` and calibrate again.
  - **`dragon-slew` prints `travel camera: ... using the position estimate`:** the alpha camera
    failed (no calibration file, no capture tool, a marker out of view, or a hung Pi camera). By design
    the cycle continues on the estimate; fix the camera or pass `--no-travel-cam` to silence it.
  - **`travel_cam.observed_mm_per_deg` is far from 7:** the default `--mm-per-deg 7` is only an
    inference from the C4 lever notes. The observed value in `cycles.ndjson` is the measurement — pass
    it to `--mm-per-deg` for a tighter room check, and investigate if it is wildly off (a NaN or a
    stalled platform would show up here too).
- **`dragon-snapshot` refuses the label or the directory:** labels take letters, digits, dot, dash and
  underscore (max 40), and the directory is `<UTC>_<label>`, so a second snapshot in the same second
  with the same label exits 2 — pass another label.
- **`dragon-snapshot` says "run with sudo":** snapshotting reads `/etc` (`shadow`, the ssh host keys),
  `/boot` and root-owned state, so it stays password-sudo and is not in the NOPASSWD list.
  `dragon-snapshot --list` works without sudo.
- **`dragon-snapshot` warns "nothing to archive for ..." or "no config.txt":** that tree does not exist
  on this Pi (for example `/usr/local/share/astrodragonpi` before provisioning, or no KStars/PHD2 config
  yet). The snapshot is still valid; that artifact is simply missing.
- **Restoring from a snapshot:** read the `README.txt` inside the snapshot directory — packages first
  (`astro-rollback-full`, then a single package from `/var/cache/pacman/pkg`), then its tars, extracted
  as root from inside that directory. `/boot` changes only apply after a reboot, and a restored `/etc`
  is worth a `sudo visudo -c` plus an ssh check.
- **Snapshots piling up:** the newest 5 are kept and `dragon-snapshot --list` shows each size (a few MB
  — `/etc` compresses to ~4 MB and the astrometry indexes are not in it); remove old ones with
  `sudo rm -rf /home/astronaut/adp-snapshots/<name>`.
- **Preflight `ssd` WARN "SSD not attached: captures go to the SD-card buffer ...":** expected without
  the DragonSSD, never a FAIL. Point AstroDMx and Ekos at `~/adp-buffer/Astrophotography/...` for the
  night (section 6, *Without the DragonSSD*) and offload soon: the buffer shares the SD card with the
  OS, it is not storage.
- **Preflight `ssd` WARN "... files / ... GB in the SD buffer: run dragon-offload":** the SSD is fine;
  the buffer still holds captures. Run `dragon-offload --dry-run` then `dragon-offload` (section 6).
  The WARN clears once the buffer has no files (the `.offloaded` manifests do not count).
- **A `dragon-*` wrapper prints "SSD not attached: writing to the SD-card buffer ...":** expected
  without the SSD; the output lands under `<buffer>/validation/` instead of the SSD and
  `dragon-offload` moves it later. `ADP_VALIDATION=<dir>` forces a different validation root.
- **`dragon-offload` prints "conflict: ... both copies kept" and exits 1:** the same relative path
  exists in the buffer and on the SSD with different bytes; nothing was overwritten or deleted. Look
  at both copies (a stale or partial copy, or a same-named recapture), keep one, rename or delete the
  other, then rerun. A smaller SSD copy is probably a truncated one from before 2026-12-24, when a
  power or USB drop during an offload could leave one: the buffer copy is then the good one.
- **`dragon-offload` prints "the buffer file changed while it was compared with the SSD copy":** a
  capture is still writing that file. Both copies are kept; rerun when it has finished.
- **`dragon-offload` prints "another dragon-offload is running on ...":** wait for the other run (a
  second SSH session or a Shortcut). The lock ends with that process, so nothing has to be cleaned up.
- **`dragon-offload` refuses ("not attached" / "not writable"):** the SSD must be an exfat mount at
  `/Volumes/DragonSSD` whose `Astrophotography` tree accepts a write. "not attached" = unplugged or
  the automount did not fire (a plain `ls /Volumes/DragonSSD` triggers it); "not writable" = uid/gid
  mount options or a dirty exfat filesystem (it remounts read-only; repair it on the Mac with
  `diskutil repairVolume /Volumes/DragonSSD`).
- **`dragon-offload` prints "sha256 mismatch or the file changed during the copy":** the file was
  very likely still being written while it was copied. The partial SSD copy was removed and the buffer copy kept; stop the
  capture and rerun.
- **Root filesystem not ext4:** swap is skipped; watch `free -h` during V12.
- **Root filesystem nearly full (preflight `rootfs` WARN, never FAIL):** under 3 GB free on `/`, which
  is expected on the temporary 16 GB microSD. `sudo paccache -rk1`, clear `~/.cache`, run
  `dragon-offload` with the SSD attached to clear the SD-card capture buffer, or move to the 64 GB
  card. Keep the cache until you are happy with an update: it is the single-package rollback path
  (section 5, *Before any update*).
