---
title: "Original plan"
status: historical
summary: "Original intent and fixed choices for the Pi field computer."
read_when: "Only for original intent; code and README win."
---

> Historical design spec from the first ADP session (names may predate the AstroDragonPi rename: astropi -> astrodragonpi, astropi-* -> dragon-*, ASTROPI_* -> ADP_*). The code and README are authoritative.

# AstroPi: Raspberry Pi 4 (4 GB) as the all-in-one field computer

## Context

The user wants the Raspberry Pi 4 (4 GB) to run the whole night: the FYSETC E4/OnStepX platform controller, the guide setup (SVBONY 50 mm/190 mm guide scope + ZWO ASI120MM), the SVBONY SV705C main camera, and the DragonSSD as capture storage. They also want the plate-solve polar-alignment scripts they already use (the toolkit's `platesolve_alignment.py` and the per-session `solve_timelapse.py` burst solver) to run on the Pi. They are adding a G72 G-Mouse USB GNSS dongle and a DS3231 RTC module so the Pi knows the time and location offline. The goals are a smoother workflow and less dependence on the Mac.

End state: the Pi (AstroArch) runs INDI, KStars/Ekos, PHD2, AstroDMx, and the plate-solve alignment (ASTAP CLI + D80 + pinned `uv` Python) locally. The Mac or iPhone is only a VNC/SSH screen in the field. The Mac stays in the workflow for:
- processing;
- the full analysis toolkit (`tracking_session.py` drift analysis);
- flashing E4 firmware (Arduino IDE);
- possibly full-resolution high-frame-rate planetary video (decided by Verification V15).

User choices (fixed):
- OS: **AstroArch**.
- Capture: **hybrid**. Ekos captures deep-sky subs. AstroDMx on the Pi captures drift tests, planetary video and plate-solve alignment frames, because `tracking_capture.py` and `tracking_platesolve.py` only accept AstroDMx originals.
- Storage: **DragonSSD plugged into the Pi**.
- Clock and location, in two phases:
  - **Phase 1 (this iteration):** no GPS or RTC. The time is set every session with the manual iPhone/Mac sync (`astropi-settime`). The plate-solve site comes from the balcony default or explicit `--site-*` flags.
  - **Phase 2 (when the hardware arrives):** a **DS3231 RTC** (time at boot) and a **G72 USB GNSS** dongle (disciplines time through AstroArch's existing gpsd → chrony path, and supplies location to KStars and `--site-gps`). It is enabled with `sudo bash ~/astropi-pi/provision.sh --clock-gps`.
  - All phase-2 pieces are written now but stay inert until that flag is used. The manual sync remains the fallback in phase 2.

Equipment facts come from the authoritative inventory `/Volumes/DragonSSD/Astrophotography/stars/2026-10-06/analysis/observing_setup.json` (`equipment_status`, updated 2026-10-24). The older `stars/analysis/observing_setup.json` copy lacks `equipment_status`; ignore it.

All deliverable files go in `/Volumes/DragonSSD/astropi/` (currently empty). The implementer writes the scripts and guide on the Mac. Physical steps go into `README.md` for the user, each with a pass check.

**Mount point decision:** on the Pi the DragonSSD mounts at **`/Volumes/DragonSSD`**, the same path as on the Mac. The existing field scripts hard-code `/Volumes/DragonSSD/...` (e.g. `validation/2026-10-24_field_north3/scripts/solve_timelapse.py:15,18`), and all the AGENTS.md commands use that path. With the same mount point, every path works unchanged on both machines.

## Approach

### 1. Fixed hardware layout (README "Wiring & power")

| Pi port | Device | Reason |
|---|---|---|
| Blue USB 3 #1 | SV705C (short USB 3 cable, direct) | Needs a 5 Gb/s link; preflight checks it |
| Blue USB 3 #2 | Atolla 4-port powered hub → DragonSSD (Lexar E300 NVMe) | The NVMe enclosure needs hub power; the Pi's total USB budget is ~1.2 A |
| Black USB 2 #1 | ASI120MM | USB 2 camera; avoid USB 3 ports and hubs |
| Black USB 2 #2 | FYSETC E4 (CH340 USB serial) | Shows up as `/dev/ttyUSB*`; a udev rule names it `/dev/onstep` |
| Atolla hub port (phase 2) | G72 G-Mouse GNSS dongle | USB 2, ~50 mA. A udev rule names it `/dev/gps0`. Put the puck on top of the scope/platform with open sky, as far as its cable allows from the SSD and the USB 3 cables (AstroArch notes USB 3 noise degrades GPS) |

Power:
- E4 + motor: TalentCell 12 V.
- Pi: INIU 20 W PD bank → USB-C to USB-C (5 V/3 A).
- Hub: Charmast 20,800 mAh via the chosen USB-A-to-barrel cable.
- USB dew strip: Anker bank. Never power it from the Pi or the hub.

DS3231 on the GPIO header (phase 2; identify the module when it arrives):
- **Mini "for Raspberry Pi" module** (5-hole socket, CR1220 cell, no charging circuit): plug it onto physical pins 1, 3, 5, 7, 9 (3.3 V, SDA/GPIO2, SCL/GPIO3, GPIO4 unused, GND), with its pin marked 3.3V/VCC on physical pin 1 (the corner pin nearest the microSD end of the header).
- **ZS-042 breakout** (CR2032/LIR2032 holder, AT24C32 EEPROM, 6-pin header 32K/SQW/SCL/SDA/VCC/GND): wire VCC → pin 1 (3.3 V, **never 5 V**: its I²C pull-ups go to VCC and 5 V would damage the Pi's GPIO), GND → pin 9, SDA → pin 3, SCL → pin 5. Before using a non-rechargeable CR2032, desolder the 200 Ω resistor marked `201` next to the cell holder, which disables the charging path.
- Address 0x68 is the RTC; the ZS-042 also shows 0x57 (EEPROM).

Power-on order (AstroArch warns about back-powering): Pi, then hub, then E4. Shutdown order is in step 8.

### 2. Flash and first boot (README "Install AstroArch", user steps)

1. Download `https://releases.astroarch.me/latest` and its sha256. Verify with `shasum -a 256 <img>` on the Mac.
2. Flash to a 64 GB+ A2 microSD (balenaEtcher, or Raspberry Pi Imager → "Use custom"). The microSD is the boot drive; the DragonSSD stays a data drive.
3. Boot with only power attached. Join the Mac to Wi-Fi `AstroArch-XXXXXXX` (password `<AstroArch default>`). Connect TigerVNC Viewer to `10.42.0.1:5900`; the fallback is `http://10.42.0.1:8080/vnc.html`.
4. Finish onboarding (locale en_CA).
5. Add home Wi-Fi in the KDE network applet.
6. Run `update-astroarch`, then reboot.
7. Run `passwd` to change the default password.
8. On the Mac: `ssh-copy-id astronaut@astroarch.local`.

### 3. Pi provisioning script `pi/provision.sh` (new; nothing equivalent exists)

Run on the Mac, at home with the Pi online and the DragonSSD attached to the Pi:
```
rsync -a --progress /usr/local/opt/astap/ astronaut@astroarch.local:astap-d80/
scp -r /Volumes/DragonSSD/astropi/pi astronaut@astroarch.local:~/astropi-pi
ssh -t astronaut@astroarch.local 'sudo bash ~/astropi-pi/provision.sh'
```
The rsync copies the exact D80 database the Mac solves with: 1476 `d80_*.1476` files, 1.4 GB.

Script requirements:
- Bash, `set -euo pipefail`, idempotent. Each step prints `ok`/`changed`/`skipped <reason>`.
- Abort unless running as root, `/etc/os-release` has `ID=archarm` or `ID=arch`, and user `astronaut` exists.
- Get the IDs from `id -u astronaut` and `id -g astronaut`.

Steps, in order:
1. `timedatectl set-timezone America/Toronto`. AstroDMx date folders use local date, so this matches the Mac's folder names.
2. `usermod -aG uucp astronaut`.
3. If `systemctl list-unit-files ModemManager.service` lists it, `systemctl disable --now ModemManager`.
4. `pacman -S --needed --noconfirm exfatprogs psmisc usbutils unzip file jq i2c-tools gpsd chrony uv`. AstroArch ships `gpsd`, `chrony` and `i2c-tools` already, so `--needed` skips them. On failure, print "needs internet: run at home" and exit 1. If only `uv` is unavailable from pacman, install the other packages and set a flag for step 15.
5. Install `pi/99-astropi.rules` → `/etc/udev/rules.d/99-astropi.rules`, content exactly:
   ```
   SUBSYSTEM=="tty", ATTRS{idVendor}=="1a86", ATTRS{idProduct}=="7523", SYMLINK+="onstep", GROUP="uucp", MODE="0660"
   SUBSYSTEM=="tty", ATTRS{idVendor}=="1546", ATTRS{idProduct}=="01a[78]", SYMLINK+="gps0", GROUP="uucp", MODE="0660"
   ```
   The second line covers u-blox 7 (`1546:01a7`) and u-blox 8 (`1546:01a8`), the usual G72/VK-172 chips. The G72's real ID is unverified; the contingency is in Assumptions. Then run `udevadm control --reload-rules && udevadm trigger`.
6. DragonSSD mount:
   - `mkdir -p /Volumes/DragonSSD`.
   - If `blkid -t PARTUUID=00000000-0000-0000-0000-000000000000` finds it (Mac: Disk/Partition UUID `00000000-0000-0000-0000-000000000000`, ExFAT, label `DragonSSD`), require `TYPE="exfat"` and `LABEL="DragonSSD"`, otherwise abort. If it isn't found, print "SSD not attached; fstab entry written anyway".
   - Append to `/etc/fstab`, if the marker `# astropi DragonSSD` is absent, the marker plus:
     `PARTUUID=00000000-0000-0000-0000-000000000000 /Volumes/DragonSSD exfat uid=<uid>,gid=<gid>,umask=0022,noatime,nofail,x-systemd.automount,x-systemd.device-timeout=10s,errors=remount-ro 0 0`
   - Then `systemctl daemon-reload && systemctl start Volumes-DragonSSD.automount`.
7. Swap:
   - Skip with a WARN if `findmnt -no FSTYPE /` is not `ext4`, or if `/swapfile` exists.
   - Otherwise: `fallocate -l 2G /swapfile`, `chmod 600`, `mkswap`, `swapon`.
   - fstab line `/swapfile none swap sw 0 0` under marker `# astropi swap`.
   - `/etc/sysctl.d/99-swappiness.conf` = `vm.swappiness = 10`.
8. Compositor off: as `astronaut`, run `kwriteconfig6 --file kwinrc --group Compositing --key Enabled false`, falling back to `kwriteconfig5`. If neither exists, ensure `/home/astronaut/.config/kwinrc` has `[Compositing]` / `Enabled=false`.
9. Install to `/usr/local/bin/` (root-owned, 0755): `pi/astropi-settime`, `pi/astropi-preflight`, `pi/astropi-shutdown`, `pi/astropi-platesolve`, `pi/astropi-align-timelapse`, `pi/astropi-gps-site`. Install `pi/solve_timelapse.py` → `/usr/local/share/astropi/solve_timelapse.py` (0644). Create `/var/lib/astropi` (0755).
10. `/etc/sudoers.d/astropi` (0440):
    `astronaut ALL=(root) NOPASSWD: /usr/local/bin/astropi-settime, /usr/local/bin/astropi-shutdown`
    Validate with `visudo -cf`; on failure, delete the file and abort.
11. VNC password: prompt `Set a VNC password? [Y/n]`. On yes:
    - Run `vncpasswd /root/.vnc/passwd`.
    - Write `/etc/systemd/system/x0vncserver.service.d/astropi-auth.conf`:
      ```
      [Service]
      ExecStart=
      ExecStart=<command -v x0vncserver> -display :0 -rfbauth /root/.vnc/passwd
      ```
    - Then `systemctl daemon-reload`.
12. Hotspot password: prompt silently (blank = keep). Find the NetworkManager connection where `nmcli -g 802-11-wireless.mode con show <name>` is `ap`, then `nmcli con modify <name> wifi-sec.psk <pw>`. If there is no AP connection, WARN and continue.
13. AstroDMx check: if neither `command -v AstroDMx-Capture` nor `/usr/local/AstroDMx_Capture/bin/AstroDMx-Capture` exists, print "run as astronaut: paru -S astrodmx-capture".
14. ASTAP for the plate-solve scripts:
    - **CLI:** if `/usr/local/bin/astap_cli` is missing, download `https://sourceforge.net/projects/astap-program/files/linux_installer/astap_command-line_version_Linux_aarch64.zip/download` with `curl -fL -o /tmp/astap_cli.zip`. Unzip it to `/tmp/astap_cli_x`, then `install -m 0755 <extracted astap_cli> /usr/local/bin/astap_cli`. Require that `file /usr/local/bin/astap_cli` contains `aarch64` and that the first line of `astap_cli -h` contains `ASTAP astrometric solver`; otherwise abort with "astap_cli install failed: download it manually from hnsky.org (Linux aarch64 command-line version)". This is the toolkit's preferred location: `tracking_platesolve.ASTAP_CLI_CANDIDATES` includes `/usr/local/bin/astap_cli`, so no `--astap-bin` flag is needed.
    - **D80 database:** `mkdir -p /usr/local/opt/astap`. If `/home/astronaut/astap-d80` exists, `mv` its contents into `/usr/local/opt/astap/`, then remove the empty dir. Require exactly 1476 `d80_*.1476` files in `/usr/local/opt/astap`; otherwise abort with "D80 incomplete: re-run the rsync from the Mac". `/usr/local/opt/astap` is the toolkit default `ASTAP_DATABASE_DIR`, so no `--astap-db` flag is needed.
15. Python for the plate-solve scripts:
    - If the step-4 flag says pacman had no `uv`, install it as `astronaut`: `sudo -u astronaut -H sh -c 'curl -LsSf https://astral.sh/uv/install.sh | sh'` (installs `/home/astronaut/.local/bin/uv`).
    - Warm the offline cache as `astronaut`, online:
      `sudo -u astronaut -H <uv> run --no-project --python 3.14 --with numpy==2.5.3 --with astropy==8.0.1 python -c "import numpy, astropy; print(numpy.__version__, astropy.__version__)"`
      It must print `2.5.3 8.0.1`. PyPI has the matching wheels: `numpy-2.5.3-cp314-cp314-manylinux_2_27_aarch64…whl` and `astropy-8.0.1-cp311-abi3-manylinux2014_aarch64…whl`.
**Steps 16–18 are phase 2.** They run only when `provision.sh` gets `--clock-gps`. Without the flag, print `skipped clock/gps (phase 2: rerun with --clock-gps once DS3231 + G72 are installed)` and go to step 19. With the flag, also `touch /var/lib/astropi/clock_gps_enabled` after step 18.

16. DS3231 overlay:
    - Config file = `/boot/config.txt`, or `/boot/firmware/config.txt` if the first doesn't exist.
    - If a line exactly `dtoverlay=i2c-rtc` exists, replace it with `dtoverlay=i2c-rtc,ds3231`. AstroArch's stock config has that bare line in its `[all]` section next to `dtparam=i2c_arm=on`.
    - If `dtoverlay=i2c-rtc,ds3231` is already present → `ok`.
    - If there's no `dtoverlay=i2c-rtc` line at all, append `\n[all]\ndtoverlay=i2c-rtc,ds3231\n` at the end of the file. The file ends in a `[pi5]` section, so a bare append would not apply to a Pi 4.
    - AstroArch already loads the RTC module and sets system time from it at boot when the overlay is active (AstroArch README "How to add a RTC").
17. gpsd: write `/etc/default/gpsd` exactly as AstroArch's `gps_on` helper does, but with the stable symlink:
    ```
    # astropi: generated by provision.sh
    USBAUTO="false"
    START_DAEMON="true"
    GPSD_OPTIONS="-n"
    DEVICES="/dev/gps0"
    ```
    Then `systemctl enable --now gpsd.service`. `-n` makes gpsd poll the device without a client, so chrony gets time even when Ekos isn't running.
18. chrony (AstroArch replaced systemd-timesyncd with chronyd and added a gpsd NMEA refclock):
    - Require `systemctl is-enabled chronyd` = `enabled`; otherwise `systemctl enable --now chronyd` and `systemctl mask systemd-timesyncd`.
    - If `/etc/chrony.conf` has no line starting `refclock SHM 0`, append `refclock SHM 0 offset 0.5 delay 0.2 refid NMEA` (the AstroArch build line).
    - If it has no line starting `makestep`, append `makestep 1.0 3`. This steps the clock only during the first three updates after start, so imaging later in the night never sees a clock jump.
    - `systemctl restart chronyd`.
19. Print "Reboot now: sudo reboot". With `--clock-gps`, also print "After reboot, at home with internet: confirm `chronyc tracking` shows `Leap status : Normal`, then run `sudo hwclock --systohc && sudo touch /var/lib/astropi/rtc_written` once to set the DS3231."

### 4. Field helper scripts (new; nothing like them exists)

`<uv>` in every Pi script below means `$(command -v uv || echo /home/astronaut/.local/bin/uv)`.

**`pi/astropi-settime`** (root via sudo):
- One argument: Unix epoch seconds (`^[0-9]+$`) or a GNU-`date -d`-parseable string (the iPhone sends ISO 8601, e.g. `2026-10-24T21:30:05-04:00`).
- Parse to epoch with `date -u -d "@$1" +%s` (digits) or `date -u -d "$1" +%s`. A failed parse or a result below `1767225600` → exit 2.
- Print `before: <UTC ISO>`, run `date -u -s "@<epoch>"`, print `after: <UTC ISO>`.
- If `/dev/rtc0` exists, run `hwclock --systohc`, then `touch /var/lib/astropi/rtc_written`.
- Write `/var/lib/astropi/timesync` with `boot_id=<cat /proc/sys/kernel/random/boot_id>`, `epoch=`, `set_at=`.

**`pi/astropi-preflight`** (astronaut):
- Output lines `PASS|WARN|FAIL  <check>: <detail>`. Exit 0 if there is no FAIL, otherwise 1.
- Variables: `SVBONY_USB_MATCH='svbony'`, `ZWO_USB_MATCH='03c3:'`, `MIN_FREE_GB=50`.

Checks:
1. `clock`, first match wins:
   - `chronyc -n tracking` contains `Leap status     : Normal` → PASS "synchronized, <Reference ID line>". A refid of `NMEA` means GPS; an IP means NTP.
   - else `/dev/rtc0` exists, `/var/lib/astropi/rtc_written` exists, and `|$(cat /sys/class/rtc/rtc0/since_epoch) − $(date +%s)| ≤ 2` → PASS "from DS3231; GPS/NTP not synchronized yet".
   - else the `/var/lib/astropi/timesync` `boot_id` equals the current boot_id → PASS "manual sync at <set_at>".
   - else FAIL "run time sync (iPhone Shortcut or mac/astropi-timesync.sh)".
2. `power`: read `vcgencmd get_throttled`, else `/sys/devices/platform/soc/soc:firmware/get_throttled`. 0 → PASS; nonzero → FAIL with the hex value and "under-voltage/throttling: check Pi power bank/cable"; neither available → WARN.
3. `e4`: `/dev/onstep` → PASS; else any `/dev/ttyUSB*` → WARN "udev rule did not match; update 99-astropi.rules IDs from lsusb"; else FAIL.
4. `guide_cam`: `lsusb | grep -q "$ZWO_USB_MATCH"` → PASS, else FAIL.
5. `main_cam`: `lsusb | grep -iE "$SVBONY_USB_MATCH"` → PASS, else FAIL "if plugged in, set SVBONY_USB_MATCH to its vid:pid from lsusb".
6. `main_cam_link`: find the `/sys/bus/usb/devices/*` entry whose `manufacturer`, `product` or `<idVendor>:<idProduct>` matches `SVBONY_USB_MATCH` (case-insensitive) and read `speed`. ≥5000 → PASS; 480 → WARN "SV705C on a USB 2 link: blue port + USB 3 cable"; not found → WARN.
7. `ssd`:
   - `ls /Volumes/DragonSSD/Astrophotography` (triggers the automount).
   - `findmnt -n -o FSTYPE /Volumes/DragonSSD` must be `exfat`.
   - Create and delete `/Volumes/DragonSSD/Astrophotography/.astropi-write-test`.
   - Free space from `df -BG --output=avail` ≥ `MIN_FREE_GB` → PASS; below it → WARN. Not mounted or not writable → FAIL.
8. `swap`: `swapon --show` has output → PASS, else WARN.
9. `platesolve` (WARN, never FAIL; imaging doesn't depend on it). PASS only if all three hold:
   - the first line of `/usr/local/bin/astap_cli -h` contains `ASTAP astrometric solver`;
   - `/usr/local/opt/astap` has 1476 `d80_*.1476` files;
   - `<uv> run --offline --no-project --python 3.14 --with numpy==2.5.3 --with astropy==8.0.1 python -c "import numpy, astropy"` exits 0.
   The detail line names whichever part failed.
10. `rtc`: runs only if `/var/lib/astropi/clock_gps_enabled` exists; otherwise the line is omitted. WARN, never FAIL:
    - `/dev/rtc0` and `/var/lib/astropi/rtc_written` both exist → PASS.
    - `/dev/rtc0` only → WARN "RTC never set: at home run sudo hwclock --systohc && sudo touch /var/lib/astropi/rtc_written".
    - No `/dev/rtc0` → WARN "DS3231 not detected (sudo i2cdetect -y 1 should show UU at 0x68)".
11. `gps`: runs only if `/var/lib/astropi/clock_gps_enabled` exists; otherwise the line is omitted. WARN, never FAIL:
    - `/dev/gps0` missing → WARN "GPS dongle not detected".
    - `systemctl is-active gpsd` not `active` → WARN.
    - Otherwise take the highest TPV mode from `timeout 5 gpspipe -w -n 15 | jq -r 'select(.class=="TPV") | .mode'`. 3 → PASS "3D fix <lat> <lon>"; 2 → PASS "2D fix"; anything else → WARN "no fix yet: needs open sky; cold start can take 5–15 min".

**`pi/astropi-shutdown`** (root via sudo):
1. If `/Volumes/DragonSSD` is an exfat mount, collect `fuser -m /Volumes/DragonSSD` pids. If there are any, print `ps -o pid,comm -p <pids>` and "close these apps (AstroDMx, KStars, file manager, Konsole cd'd into the SSD) first", then exit 2.
2. `sync`.
3. RTC refresh, which keeps the DS3231 accurate without depending on kernel RTC sync:
   - If `/dev/rtc0` exists and `chronyc -n tracking` contains `Leap status     : Normal`, run `hwclock --systohc`, `touch /var/lib/astropi/rtc_written`, and print "RTC updated from <Reference ID>".
   - Otherwise print "RTC left unchanged (clock not synchronized)".
   - A `hwclock` failure prints a warning and continues.
4. `umount /Volumes/DragonSSD`; on failure exit 3.
5. Print "SSD unmounted. Powering off. Wait for the green ACT LED to stop flashing before removing power or the SSD.", then `systemctl poweroff`.

**`mac/lib-host.sh`** (sourced; defines `astropi_host`): if `$ASTROPI_HOST` is set, echo it. Otherwise try `astroarch.local`, then `10.42.0.1`, each with `ssh -o ConnectTimeout=3 -o BatchMode=yes astronaut@<h> true`. Echo the first that works; if neither does, print to stderr and exit 1.

**`mac/astropi-timesync.sh`**: source `lib-host.sh`; print `offset_s=<pi epoch − mac epoch>`; run `ssh astronaut@<h> "sudo -n /usr/local/bin/astropi-settime $(date -u +%s)"`; print its output.

**`mac/astropi-shutdown.sh`**: source `lib-host.sh`; run `ssh astronaut@<h> "sudo -n /usr/local/bin/astropi-shutdown"`; print the output. Exit 0 if it contains `Powering off` (ssh exit 255 at poweroff is expected); otherwise pass through the remote exit code.

**`pi/astropi-gps-site`** (astronaut): prints the plate-solve site flags from the current GPS fix.
- Run `timeout 10 gpspipe -w -n 30 | jq -r 'select(.class=="TPV" and .mode==3) | "\(.lat) \(.lon) \(.altMSL // .alt)"' | head -n 1`. A timeout (exit 124), gpsd not running, or no output all count as "no fix".
- With a fix: print `--site-lat <lat> --site-lon <lon> --site-height <h>` to stdout and `GPS 3D fix: <lat> <lon> <h> m` to stderr. Exit 0.
- With no fix: print to stderr "no GPS 3D fix (check cgps -s); pass --site-lat/--site-lon/--site-height, or omit them for the balcony default", and exit 2.

All scripts: `#!/usr/bin/env bash`, `set -euo pipefail`, mode 0755.

### 5. Plate-solve alignment on the Pi (reuses the toolkit; no toolkit file is modified)

Both wrappers run the toolkit straight from the SSD at `/Volumes/DragonSSD/Astrophotography/stars/2026-10-06/analysis`. There are no copies of toolkit code, so Mac-side toolkit changes take effect on the Pi automatically.

Environment for both: `PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg` with `<uv> run --offline --no-project --python 3.14 --with numpy==2.5.3 --with astropy==8.0.1`. These are the AGENTS.md pins for `platesolve_alignment.py`. `tracking_platesolve._astropy()` already sets `iers.conf.auto_download = False`, so solving works offline in the field.

**`--site-gps` (both wrappers):**
- If the arguments contain `--site-gps`, remove it, run `astropi-gps-site`, and append its stdout to the arguments.
- If `astropi-gps-site` exits non-zero, exit with its code.
- `--site-gps` together with any `--site-lat/--site-lon/--site-height` → print "use either --site-gps or --site-*" and exit 2.
- This replaces typing coordinates in the field. Without either option, the toolkit's balcony `SITE_DEFAULTS` applies as before.

**`pi/astropi-platesolve`**: a pass-through to the supported CLI.
- If `$ANALYSIS/platesolve_alignment.py` is missing, print "error: toolkit not found at $ANALYSIS (DragonSSD mounted?)" and exit 1.
- Otherwise, after the `--site-gps` expansion, `exec <env> <uv> run … python "$ANALYSIS/platesolve_alignment.py" "$@"`.
- It doesn't `cd`, so relative `--frame-*` paths resolve from the user's cwd.
- All CLI behaviour (new-output refusal, solving copies, `results:`/`report:` lines, exit 0 if `status == "ok"` else 1) is the toolkit's.

**`pi/solve_timelapse.py`** (template; installed to `/usr/local/share/astropi/`). Start from a verbatim copy of `/Volumes/DragonSSD/Astrophotography/validation/2026-10-24_field_north3/scripts/solve_timelapse.py`, the latest field version (identical to `2026-10-24_field_north2` except `HINT`). Make only these changes:
1. Toolkit path: `sys.path.insert(0, os.environ.get('ASTROPI_ANALYSIS', '/Volumes/DragonSSD/Astrophotography/stars/2026-10-06/analysis'))`.
2. Replace the hard-coded `RAW` and `HINT` with argparse:
   - positional `raw` (Path);
   - `--hint-ra` (hours, float) and `--hint-dec` (degrees, float), both or neither;
   - `--blind` (mutually exclusive with the hints; exactly one of hints/`--blind` is required);
   - `--site-lat`, `--site-lon`, `--site-height`, all three or none.
   Usage errors exit 2.
3. Site: `site = dict(tp.SITE_DEFAULTS)` (the balcony default, unchanged). If the `--site-*` flags are given, set `lat_deg`, `lon_deg`, `height_m` and `source="solve_timelapse.py --site-* arguments"`.
4. Burst discovery is unchanged (sorted non-`._` subdirectories, `*__data.fits` frames). If fewer than 2 bursts contain frames, print "need at least two timelapse bursts in <raw>" and exit 2.
5. With `--blind`: before the loop, run `tp.solve_frame(tp.frame_metadata(<first frame of first burst>), OUT / 'blind', blind=True, label='b')` (this reproduces the `blind/b_…` artifacts of `2026-10-24_field_northalign`). Use its `crval` as the starting hint (`ra/15`, `dec`). If it raises, print the error and exit 1.
6. Add `summary['inputs'] = {'raw': str(raw), 'hint': [ra_h, dec], 'hint_source': 'arguments' | 'blind solve of <frame name>', 'site': site}` before writing `summary.json`.
7. Exit 0 if `summary['pairs']` is non-empty, else 1.
8. Rewrite the docstring as a generic description. Everything else stays byte-for-byte: the hint chaining, solved-frame printout, warning filter (frames with an ASTAP warning are excluded), burst drift fit, `rotation_and_axis` pair medians/std, `solves.json`, `summary.json`, `OUT = Path(__file__).resolve().parents[1]`. No new scientific gates, so results stay comparable with the 2026-10-18/24 runs.

**`pi/astropi-align-timelapse`**: run as
`astropi-align-timelapse <raw_object_dir> (--hint-ra H --hint-dec D | --blind) [--site-gps | --site-lat X --site-lon Y --site-height Z] [--label NAME]`
1. Pull `--label NAME` out of the arguments and apply the `--site-gps` expansion; pass everything else through unchanged. Default label = `basename <raw_object_dir>`.
2. `<raw_object_dir>` must be an existing directory; otherwise exit 2.
3. Date = the name of the raw dir's parent if it matches `^[0-9]{4}-[0-9]{2}-[0-9]{2}$` (AstroDMx layout `<date>/<object>/<HHhMMmSSs>`), else `date +%F`.
4. `OUT=/Volumes/DragonSSD/Astrophotography/validation/<date>_field_<label>`. If it exists, print "refused: $OUT exists; pass --label <new name>" and exit 2. This follows the existing `validation/2026-10-24_field_north2` naming and never overwrites.
5. `mkdir -p "$OUT/scripts"`, then `cp /usr/local/share/astropi/solve_timelapse.py "$OUT/scripts/"`. Each output keeps its own script copy, as today.
6. Run `<env> <uv> run … python "$OUT/scripts/solve_timelapse.py" "<raw>" <passthrough args>`, piped through `tee "$OUT/console.txt"`. Exit with the Python exit status (`PIPESTATUS[0]`).
7. Print `summary: $OUT/summary.json`.

### 6. Software configuration on the Pi (README "Ekos / PHD2 / AstroDMx setup", user GUI steps)

**Ekos profile `AstroPi Platform`:**
- Mode Local. Mount `LX200 OnStep`. Camera 1 `SVBONY CCD`. Guider `--`. Phase 2 only: Aux 1 `GPSD`.
- Guiding `PHD2` (`localhost`, `4400`). Auto-connect on. INDI Web Manager off.

**GPSD (phase 2; INDI Control Panel → GPSD → Options):**
- System Time = **Never**, then Options → Save.
- libindi's GPS interface defaults to "On Startup". In that mode it disables NTP via timedate1 and sets the clock itself (`libs/indibase/indigpsinterface.cpp`; AstroArch `configs/50-timedate.rules`). With "Never", chrony (gpsd NMEA refclock + NTP) remains the only clock authority.
- INDI GPSD still publishes location.

**Mount (INDI Control Panel → LX200 OnStep):**
- Connection: Serial, port `/dev/onstep`, baud `115200` (Config.h `SERIAL_A_BAUD_DEFAULT 115200`).
- Options: "Use Pulse Cmd" On, then Options → Save.
- Phase 1: KStars Settings → INDI keeps time and location going **from KStars to the devices**, so the mount gets the selected KStars site.
- Phase 2: KStars Settings → INDI → Time & Location Updates: location comes **from the `GPSD` device**; time stays the system clock. The exact KStars labels are unverified; confirm in V17. After a GPS fix, check INDI Control Panel → LX200 OnStep → Site Management: latitude/longitude should match `cgps -s` within 0.01°. If they don't, type the GPS coordinates into that panel once per site and click Set (OnStep stores the site).

**Optical trains:**
- `Main`: mount LX200 OnStep, scope "200P" 203 mm / **1196 mm** (ASTAP-measured), reducer 1.0, camera SVBONY CCD.
- `Guide`: scope "SV106" 50/190 mm, no camera (PHD2 owns the ASI120MM).

**KStars sites:** enter home (your own latitude) and the park as fallbacks for when the GPS has no fix.

**Ekos Capture:** FITS, RAW16, directory `/Volumes/DragonSSD/Astrophotography/ekos` with the default placeholder format. This keeps Ekos subs out of the AstroDMx `<date>/<object>/<HHhMMmSSs>` tree. Sequence blocks of at most 60 min (the operating travel is about 71 min between resets).

**Ekos Align:**
- StellarSolver. At home, Options → Index Files → download every index Ekos marks as required for `Main` (32×18 arcmin; expected 4204–4208).
- Solver action "Nothing". It is used for framing only; polar alignment uses step 5 or PHD2.

**PHD2:**
- Export profile `ASI120 guide` on the Mac and import it on the Pi.
- Camera `ZWO ASI Camera`. Mount `INDI Mount` → `localhost:7624`, device `LX200 OnStep`.
- Keep 190 mm, 3.75 µm, guide speed 0.5, Dec Off.
- Advanced → Global → Dither "RA only".
- Rebuild the dark library indoors (0.5–6 s ×10).

**AstroDMx (Pi):**
- Capture root `/Volumes/DragonSSD/Astrophotography`, with the same folder and filename options as on the Mac (it must produce `<YYYY-MM-DD>/<object>/<HHhMMmSSs>/` with `*__data.fits` + `*_log.txt`).
- FITS 16-bit, RAW 16.
- Alignment preset (the 2026-10-24 values from `north-align` log): exposure 1 s, gain 260, offset 10, Timelapse = 5 frames per burst, 2 bursts, 1 every 5 m 0 s.

**SV705C hand-off:**
- Ekos → AstroDMx: stop the sequence, INDI Control Panel → SVBONY CCD → Disconnect, then connect in AstroDMx.
- AstroDMx → Ekos: disconnect in AstroDMx, then Connect in the INDI panel.

### 7. iPhone Shortcuts (README "Phone control")

Both use "Run Script Over SSH": host `10.42.0.1`, port 22, user `astronaut`, SSH-key authentication. Generate the key in Shortcuts and append the public key to `/home/astronaut/.ssh/authorized_keys`.
- **`AstroPi Time Sync`:** Current Date → Format Date (ISO 8601, include time) → script `sudo /usr/local/bin/astropi-settime "<Formatted Date>"` → Show Result.
- **`AstroPi Shutdown`:** script `sudo /usr/local/bin/astropi-shutdown` → Show Result.

### 8. Night runbook (README "Night workflow")

Day before:
- Charge the banks.
- Run any `update-astroarch` at least one day before a session, followed by bench checks V2–V6. Never update in the field; `astro-rollback-full` undoes an update.

Field:
1. Cable per step 1; power on Pi → hub → E4.
2. Join the iPhone or Mac to the Pi hotspot.
   - **Phase 1:** run `AstroPi Time Sync` (or `mac/astropi-timesync.sh`) every session.
   - **Phase 2:** run it only if preflight `clock` FAILs. A `gps` WARN "no fix yet" is normal for the first 5–15 minutes; the DS3231 covers time until then.
   Then VNC in and run `astropi-preflight` in Konsole.
3. Continue only with no FAIL. A `platesolve` WARN means use PHD2 drift alignment tonight.
4. AstroDMx: connect the SV705C and focus with the Bahtinov mask.
5. Plate-solve polar alignment loop:
   1. Track on. Center a field: the `north-align` field at RA ≈ 5.29 h, Dec ≈ 45.9° (used 2026-10-24), or any field with known coordinates.
   2. Run the AstroDMx alignment-preset timelapse with object name `north-align`. Don't touch the scope during the 5-minute gap.
   3. In Konsole: `astropi-align-timelapse /Volumes/DragonSSD/Astrophotography/<date>/north-align --hint-ra 5.29 --hint-dec 45.9`.
      - Phase 1: near home this uses the balcony default site; elsewhere add `--site-lat/--site-lon/--site-height`.
      - Phase 2 with a 3D fix: add `--site-gps` instead.
      - Use `--blind` instead of the hints if the field coordinates are unknown; blind solves on a Pi 4 can be slow and the toolkit timeout is 300 s.
   4. Read the median (first element) `pole_error_deg`, `alt_error_deg` and `az_error_sky_deg_west` of the pair in the printed summary. Adjust the platform.
   5. Repeat with object names `north-2`, `north-3`, …; each gets its own folder and output.
   - For a commanded-slew three-frame check, use `astropi-platesolve` with the AGENTS.md "Three-Frame Mode" example, Pi paths unchanged.
   - Without a GPS fix away from the home area, pass `--site-lat/--site-lon/--site-height` (for example, dark site: `45.45570000000000 -71.15000000000000 400`, per AGENTS.md).
   - The fallback method is PHD2 Polar Drift Alignment.
6. Disconnect the SV705C in AstroDMx. KStars → Ekos → `AstroPi Platform` → Start.
7. PHD2: Connect → Loop → focus the guide scope (on SNR 20–60 stars) → calibrate → guide.
8. Ekos Align solve to check framing, then run the Ekos sequence (≤60 min). Disconnect VNC; the Mac can sleep.

Travel reset: stop the sequence and guiding, reset by hand, re-center, re-calibrate if the pointing changed a lot, start a new block.

Drift tests and planetary: follow the hand-off rule and capture with AstroDMx.

End of night:
1. Close AstroDMx, KStars and any Konsole sitting in the SSD.
2. Run `AstroPi Shutdown` (or `mac/astropi-shutdown.sh`).
3. Once the ACT LED stops, remove power: Pi, then hub, then E4.

Morning: move the SSD to the Mac. AstroDMx folders and `validation/<date>_field_*` alignment outputs are where they would be if the Mac had run them. Ekos subs are under `Astrophotography/ekos/`.

### 9. README sections (`/Volumes/DragonSSD/astropi/README.md`)

In this order:
1. What runs where (Pi in the field, including plate-solve alignment; Mac for processing, drift analysis, firmware, full-resolution planetary). Then a "How you control it" table:

   | Device | Connects via | Used for |
   |---|---|---|
   | Mac | Wi-Fi `AstroArch-XXXXXXX` → TigerVNC Viewer `10.42.0.1:5900` (fallback: browser `http://10.42.0.1:8080/vnc.html`); Terminal `ssh astronaut@10.42.0.1`; `mac/astropi-timesync.sh`, `mac/astropi-shutdown.sh` | Full Pi desktop: setup, focus, polar alignment, starting sequences |
   | iPhone | Same hotspot → RealVNC Viewer `10.42.0.1:5900`; Shortcuts `AstroPi Time Sync` / `AstroPi Shutdown` | Checking progress, small changes, nightly time sync and safe shutdown |
   | iPhone (backup) | The E4's own Wi-Fi access point → OnStep app | Manual platform moves/tracking if the Pi is down. Don't press move buttons while PHD2 is guiding |
   | At home | Home Wi-Fi → `astroarch.local` instead of `10.42.0.1` | Updates, bench tests |

   Closing the viewer never stops anything: KStars, PHD2 and AstroDMx keep running on the Pi.
2. Prerequisites: microSD, hub + cable, short USB 3 cable, TigerVNC Viewer (Mac), RealVNC Viewer (iPhone), G72 G-Mouse GNSS dongle, DS3231 module + coin cell (CR1220 for the mini module; CR2032 for a ZS-042 with the `201` resistor removed).
3. Wiring & power.
4. Install AstroArch.
5. Provision (step 3 commands).
6. Ekos/PHD2/AstroDMx setup.
7. Plate-solve alignment on the Pi (step 5 usage, with both wrapper synopses).
8. Phone control.
9. Night workflow.
10. Clock & GPS:
    - DS3231 wiring (step 1), then `sudo i2cdetect -y 1` → `UU` at 0x68 after the provisioned reboot.
    - First RTC write at home: `sudo hwclock --systohc && sudo touch /var/lib/astropi/rtc_written` (after `chronyc tracking` shows `Leap status : Normal`). From then on, every `astropi-shutdown` refreshes the RTC whenever chrony is synchronized.
    - GPS check: `cgps -s` shows a 3D fix; `chronyc sources` lists the `NMEA` refclock.
    - Time priority: chrony (NTP at home, GPS NMEA in the field) > DS3231 at boot > manual iPhone/Mac sync.
11. Troubleshooting: the contingencies below; the ONSTEPX_REFERENCE.md stale-INDI-session rule (after an E4 power cycle, reconnect LX200 OnStep before guiding); Wi-Fi dropouts.

## Critical files & anchors

- `/Volumes/DragonSSD/Astrophotography/validation/2026-10-24_field_north3/scripts/solve_timelapse.py`: the source of `pi/solve_timelapse.py`. Lines 15, 18 and 20 (`sys.path`, `RAW`, `HINT`) are the only hard-coded inputs; everything else is reused unchanged.
- `/Volumes/DragonSSD/Astrophotography/stars/2026-10-06/analysis/tracking_platesolve.py:47-65,123-136,293-313`:
  - `ASTAP_CLI_CANDIDATES` includes `/usr/local/bin/astap_cli`;
  - `ASTAP_DATABASE_DIR = "/usr/local/opt/astap"`;
  - offline IERS in `_astropy()`;
  - `find_solver` probes `astap_cli -h`;
  - `SITE_DEFAULTS` is the balcony (45.394, −75.715, 100 m).
- `/Volumes/DragonSSD/Astrophotography/stars/2026-10-06/analysis/platesolve_alignment.py:220-393`: the CLI flags, the refusal of existing output (exit 2), and exit 0/1 by `results["status"]`.
- `https://raw.githubusercontent.com/devDucks/astroarch/main/astroarch_build.sh:125-134` and `plugins/gps/gps.plugin.zsh`: AstroArch already swaps timesyncd for chronyd and adds `refclock SHM 0 offset 0.5 delay 0.2 refid NMEA`. Its `gps_on` writes `/etc/default/gpsd` (`USBAUTO`, `START_DAEMON`, `GPSD_OPTIONS="-n"`, `DEVICES`). Provision steps 17–18 mirror these rather than inventing a second time setup.
- `/Volumes/DragonSSD/Astrophotography/platform_controller/ONSTEPX_REFERENCE.md:39`: INDI `LX200 OnStep` 115200, "Use Pulse Cmd" On, the bench pulse test (2×East 5000 ms = +5.0 s RA), and the stale-session rule.

## Verification

Before handing off (Mac, cwd `/Volumes/DragonSSD/astropi`):
- `bash -n pi/provision.sh pi/astropi-settime pi/astropi-preflight pi/astropi-shutdown pi/astropi-platesolve pi/astropi-align-timelapse pi/astropi-gps-site mac/*.sh`
- `shellcheck` on the same files, if installed.
- Template replay on the Mac, proving the template change is behaviour-neutral:
  1. `mkdir -p /tmp/astropi-tl/scripts && cp pi/solve_timelapse.py /tmp/astropi-tl/scripts/`
  2. `PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-project --with numpy==2.5.3 --with astropy==8.0.1 python /tmp/astropi-tl/scripts/solve_timelapse.py /Volumes/DragonSSD/Astrophotography/2026-10-24/north-align --hint-ra 5.2917 --hint-dec 45.943` (the Mac uses the AGENTS.md invocation with no `--python`, and the Mac's astap_cli CLI-2026.09.01 + D80, so results should match the original run).
  3. Expected: 10/10 frames solved. The pair `00h25m41s->00h30m46s` has median `theta_deg` within 0.001 of 1.20683 and `pole_error_deg` within 0.01 of 9.00879 (the values in `validation/2026-10-24_field_northalign/summary.json`). `summary.json` contains `inputs.hint_source = "arguments"`.
  4. Then `rm -rf /tmp/astropi-tl`. `/tmp` is outside the capture tree; the raw files are verified unchanged by `solve_frame`.

User bench checks (home, all hardware attached; results go in the README checklist):
- **V1:** the image sha256 matches.
- **V2:** `astropi-preflight` → all PASS, including `platesolve`; exit 0. In phase 1 there are no `rtc`/`gps` lines.
- **V3:** Ekos connects LX200 OnStep on `/dev/onstep`. PHD2 Manual Guide 2× East 5000 ms → Ekos RA +5.0 s; 2× West → −5.0 s.
- **V4:** PHD2 Loop shows ASI120MM frames.
- **V5:** a 1 s Ekos capture → a FITS of about 16.8 MB under `/Volumes/DragonSSD/Astrophotography/ekos/`.
- **V6:** after the hand-off, an AstroDMx 5×1 s timelapse → `/Volumes/DragonSSD/Astrophotography/<today>/<object>/<HHhMMmSSs>/` with 5 `*__data.fits` + 1 `*_log.txt`, whose `Platform` line names Linux.
- **V7 (Pi plate-solve replay, offline):**
  1. Turn off the Pi's Wi-Fi client connection (hotspot only).
  2. Run `astropi-align-timelapse /Volumes/DragonSSD/Astrophotography/2026-10-24/north-align --hint-ra 5.2917 --hint-dec 45.943 --label pi_replay_northalign`.
  3. Expected: exit 0 and output `validation/2026-10-24_field_pi_replay_northalign/` containing `scripts/solve_timelapse.py`, `solves/`, `solves.json`, `summary.json`, `console.txt`. 10/10 solved with `raw_ok True`. Median `pole_error_deg` within 0.05 of 9.009 and `theta_deg` within 0.005 of 1.2068; the looser tolerance allows for astap_cli 2026.09.19 vs the Mac's 2026.09.01. Record per-frame solve times from `solves.json` (`elapsed_s` inside each record).
  4. Re-running the same command must print "refused: … exists" and exit 2.
- **V8 (Pi CLI):**
  1. Run `astropi-platesolve --mode tracking --frame-a /Volumes/DragonSSD/Astrophotography/2026-10-24/north-align/00h25m41s/north-align__000001__00-25-42__data.fits --frame-b /Volumes/DragonSSD/Astrophotography/2026-10-24/north-align/00h30m46s/north-align__000006__00-30-46__data.fits --hint-ra 5.2917 --hint-dec 45.943 --solve --output /Volumes/DragonSSD/Astrophotography/validation/2026-10-24_pi_cli_check`
  2. Expected: `results:` and `report:` lines are printed, and `results.json` records the solver `/usr/local/bin/astap_cli` and database `/usr/local/opt/astap`. Exit 0 or 1 according to the tool's own checks; the 5-minute interval may trip the tracking-interval warning, which is tool behaviour, not a setup failure.
- **V9 (toolkit ingest + safe shutdown):**
  1. Run `mac/astropi-shutdown.sh`. With SSD files open, it must refuse (exit 2) and list the processes; after closing them it must report "Powering off".
  2. On the Mac, `diskutil verifyVolume /Volumes/DragonSSD` must report OK.
  3. From `/Volumes/DragonSSD/Astrophotography/stars/2026-10-06/analysis`, run:
     `PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-project --with numpy==2.5.3 python -c "from pathlib import Path; import tracking_capture as t; print(sorted(t.capture_manifest(Path('<V6 burst dir>'))))"`
     It must print the manifest keys with no exception.
- **V10 (manual time-sync fallback):**
  1. On the Pi: `sudo systemctl stop chronyd && sudo date -u -s '2020-01-01'` → preflight `clock` FAIL (chrony is down, and the RTC differs from system time by years).
  2. `mac/astropi-timesync.sh` → a large negative `offset_s`, with `after:` within 2 s of the Mac's `date -u` → preflight `clock` PASS "manual sync".
  3. Repeat with the iPhone Shortcut.
  4. `sudo systemctl start chronyd`.
- **V11:** `sudo astropi-settime garbage` → exit 2, time unchanged.
- **V12 (power):** 30 min of the SV705C looping in AstroDMx plus PHD2 looping, on batteries → preflight `power` PASS.

**Phase 2 checks (after `provision.sh --clock-gps` and the reboot; not part of the first iteration):**
- **V16 (RTC holds time offline):**
  1. After the first RTC write, `sudo i2cdetect -y 1` shows `UU` at 0x68 and `/dev/rtc0` exists.
  2. Power off with `astropi-shutdown`, unplug the GPS dongle, and remove home Wi-Fi from range (or `nmcli con down <home wifi>` before the shutdown). Wait 10 min and boot with only the hotspot.
  3. `date -u` on the Pi is within 2 s of the iPhone clock, and preflight `clock` shows PASS "from DS3231".
- **V17 (GPS time + location):**
  1. Dongle at a window or outdoors, home Wi-Fi down. Within 15 min `cgps -s` shows a 3D fix.
  2. `chronyc sources` lists `NMEA`; `chronyc tracking` shows `Reference ID … (NMEA)` and `Leap status : Normal`.
  3. `astropi-gps-site` prints `--site-lat 45.4… --site-lon -75.7…/-75.7… --site-height …`.
  4. In KStars the location shows the GPS coordinates.
  5. INDI LX200 OnStep → Site Management matches within 0.01°.
  6. After restarting Ekos, INDI GPSD → System Time still reads `Never` (saved config).
- **V18 (`--site-gps`):**
  1. With a fix: `astropi-align-timelapse /Volumes/DragonSSD/Astrophotography/2026-10-24/north-align --hint-ra 5.2917 --hint-dec 45.943 --site-gps --label pi_replay_gps` → exit 0. `summary.json` `inputs.site` has `source = "solve_timelapse.py --site-* arguments"` and the lat/lon printed by `astropi-gps-site`. `pole_error_deg` is within 0.05 of the V7 value (home is within about 1 km of the balcony default).
  2. With the dongle unplugged, the same command with `--label pi_replay_gps2` exits 2 with "no GPS 3D fix" and creates no output directory.
  3. `--site-gps --site-lat 1 --site-lon 1 --site-height 1` exits 2 with "use either --site-gps or --site-*".

First field night:
- **V13:** a full plate-solve alignment loop (runbook field step 5) completes on the Pi with the Mac off.
- **V14:** start an Ekos sequence and disconnect VNC for 10 min. On reconnect, the frame count has advanced and PHD2 is still guiding.
- **V15 (Mac decision):** AstroDMx SER capture, 60 s at 1920×1080 RAW8; record the fps and dropped frames. If it is below the Mac at the same ROI, README "What runs where" keeps full-resolution planetary on the Mac and marks Pi planetary as ROI-only.

## Assumptions & contingencies

- **E4 USB ID** (1a86:7523 CH340) is unverified on this board. If `lsusb` differs, put its vid:pid in `99-astropi.rules` and reload udev.
- **G72 USB ID** is unverified (expected u-blox `1546:01a7`/`01a8` on `/dev/ttyACM*`).
  - If `lsusb` shows a different vid:pid that doesn't collide with the E4, replace the IDs on the second rule line.
  - If it shows `1a86:7523` (the same CH340 as the E4), switch both lines to port-based matching: replace the `ATTRS{idVendor}…ATTRS{idProduct}…` part of each line with `ENV{ID_PATH}=="<value>"`, using the `ID_PATH=` value from `udevadm info -q property -n /dev/ttyUSBn` for each device. Keep the E4 on Pi black USB 2 #2 and the GPS on the hub, since port-based rules depend on fixed ports.
- **DS3231 is a ZS-042 and desoldering isn't an option:** don't fit a CR2032. Buy the mini CR1220 Raspberry Pi DS3231 module instead.
- **No GPS fix at the balcony** (partial sky): time is still correct from the DS3231 (V16), and plate-solve site falls back to the balcony `SITE_DEFAULTS`, which is that location.
- **SVBONY `lsusb` string** is unverified. If preflight `main_cam` fails while the camera is plugged in, set `SVBONY_USB_MATCH` to its vid:pid.
- **INDI disconnect may not release the SV705C.** If AstroDMx can't see it, create a second Ekos profile `AstroPi Platform DMX` without Camera 1. Switch to it with PHD2 equipment disconnected, then reconnect PHD2.
- **astap_cli download URL breaks** (sourceforge renames happen): download the "Linux 64 bit arm (aarch64)" command-line zip by hand from `https://www.hnsky.org/astap.htm` and copy `astap_cli` to `/usr/local/bin/`. That page's table mislabels the aarch64/armhf links; the file must be named `…Linux_aarch64.zip` and `file` must report `aarch64`.
- **Pi plate solves too slow** (V7 per-frame `elapsed_s` above about 60 s, or blind solves hitting the 300 s timeout): always pass `--hint-ra/--hint-dec` (from KStars target coordinates). If hinted solves are still too slow, use PHD2 drift alignment in the field and run `astropi-align-timelapse`'s inputs on the Mac the next day with the original `solve_timelapse.py` workflow.
- **Under-voltage on the INIU** (preflight `power` FAIL): put the Pi on the Charmast and the hub on the INIU. If both fail, buy a 12 V→5 V/3 A USB-C step-down powered from the TalentCell.
- **Hub back-powers the Pi** (Pi stays lit after its own supply is pulled): keep the power-on order. If it persists, replace the hub with one that has no upstream back-feed.
- **Wi-Fi drops near USB 3 cables:** move the hub/SSD away from the Pi, or switch the hotspot to 5 GHz per AstroArch's 5 GHz guide.
- **AstroDMx missing on the image:** `paru -S astrodmx-capture` as `astronaut` (AUR 2.18.2, the same version as the Mac).
- **Root filesystem not ext4:** swap is skipped; watch `free -h` during V12.
