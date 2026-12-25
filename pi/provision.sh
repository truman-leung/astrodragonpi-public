#!/usr/bin/env bash
# AstroDragonPi (ADP) provisioning for the Raspberry Pi 4 (4 GB) field computer running AstroArch.
#
# Run at home, with the Pi online and the DragonSSD attached to the Pi:
#   rsync -a --delete --exclude '._*' ~/Documents/astrodragonpi/pi/ astronaut@astroarch.local:astrodragonpi/
#   rsync -a --progress /usr/local/opt/astap/ astronaut@astroarch.local:astap-d80/
#   ssh -t astronaut@astroarch.local 'sudo bash ~/astrodragonpi/provision.sh'
# The three commands above are for the freshly flashed card, before step 1's rename takes effect; the
# copy is ~/astrodragonpi either way. Re-runs on a provisioned Pi use astronaut@astrodragonpi.local.
# Phase 2 (DS3231 RTC + G72 GNSS installed): append --clock-gps once; later runs remember it (marker
# /var/lib/astrodragonpi/clock_gps_enabled, written by step 18), so a plain re-run keeps steps 16-18.
#
# Idempotent: every step prints "[NN name] ok|changed|skipped <reason>".
set -euo pipefail

CLOCK_GPS=0
for arg in "$@"; do
  case $arg in
    --clock-gps) CLOCK_GPS=1 ;;
    *)
      printf 'usage: sudo bash %s [--clock-gps]\n' "${BASH_SOURCE[0]}" >&2
      exit 2
      ;;
  esac
done

# Directory this script lives in: all installed files are taken from there.
SRC=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)

# Root-only state (created by step 9): time/clock/hotspot markers and the sequence manifest.
STATE_DIR=/var/lib/astrodragonpi
# Phase 2 is remembered: a re-run without --clock-gps must not skip steps 16-18 (bench 2026-11-17:
# the owner's plain re-run printed "[16 clockgps] skipped" and left the gpsd fix uninstalled).
if [[ -e $STATE_DIR/clock_gps_enabled ]]; then
  CLOCK_GPS=1
fi

# Travel camera (alpha) Python pins; keep in step with the pin string in pi/dragon-travel.
# Pinned because aarch64 gets an abi3 manylinux wheel for exactly these releases (see README 7.9).
TRAVEL_OPENCV_PIN=5.0.0.93

# Web app modules. They live in SHARE_PY (installed 0644 beside the tools); step 20 compares the
# installed copies and restarts the service when any of them changed. Keep in step with
# pi/adp_app.py's FEATURE_MODULES (plus the two workers, liveview.py and adp_preview_worker.py).
APP_MODULES=(adp_app.py adp_indi.py liveview.py adp_mount.py adp_liveview_api.py adp_ekos.py
             adp_whereami.py adp_align.py adp_preview.py adp_gps.py adp_preview_worker.py)
APP_FILES_CHANGED=0

STEP_NO=0
STEP_LABEL=""
step()    { STEP_NO=$1; STEP_LABEL=$2; }
ok()      { printf '[%02d %s] ok\n' "$STEP_NO" "$STEP_LABEL"; }
changed() { printf '[%02d %s] changed%s\n' "$STEP_NO" "$STEP_LABEL" "${1:+ $1}"; }
skipped() { printf '[%02d %s] skipped %s\n' "$STEP_NO" "$STEP_LABEL" "$1"; }
warn()    { printf '[%02d %s] WARN %s\n' "$STEP_NO" "$STEP_LABEL" "$1"; }
die()     { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------- preconditions
[[ $EUID -eq 0 ]] || die "run with sudo"
[[ -r /etc/os-release ]] || die "/etc/os-release not found"
OS_ID=$(. /etc/os-release && printf '%s' "${ID:-}")
case $OS_ID in
  archarm|arch) ;;
  *) die "unsupported OS: ID=${OS_ID:-<empty>} (expected archarm or arch)" ;;
esac
ASTRO_UID=$(id -u astronaut 2>/dev/null || true)
[[ -n $ASTRO_UID ]] || die "user astronaut does not exist"
ASTRO_GID=$(id -g astronaut)
REQUIRED_FILES=(99-astrodragonpi.rules dragon-settime dragon-preflight dragon-shutdown dragon-solve
                dragon-align dragon-slew dragon-watch dragon-capture dragon-whereami dragon-gps dragon-refresh
                solve_timelapse.py align_slew.py travel_cam.py iers_expiry.py burst_capture.py
                adp_indi.py adp_app.py liveview.py adp_mount.py adp_liveview_api.py adp_ekos.py
                adp_whereami.py adp_align.py adp_preview.py adp_gps.py adp_preview_worker.py adp_catalog.json
                app/index.html app/app.js app/app.css app/help.md app/manifest.webmanifest app/icon.svg app/apple-touch-icon.png app/startup-1206x2622.png
                where_am_i.py
                dragon-travel
                dragon-sync toolkit_selftest.py dragon-snapshot dragon-offload
                sequences/bb-30s.esq sequences/bright-hdr-10s.esq sequences/bright-hdr-2s.esq
                sequences/cal-darkflats.esq sequences/cal-darks-30s.esq sequences/cal-darks-60s.esq
                sequences/cal-flats-sv220.esq sequences/cal-flats-uvir.esq sequences/nb-30s.esq
                sequences/nb-60s.esq sequences/template.esq sequences/test-5s.esq)
for req in "${REQUIRED_FILES[@]}"; do
  [[ -f $SRC/$req ]] || die "missing $SRC/$req: deploy the whole pi/ directory before provisioning"
done

# ============================================================== 1. timezone + hostname
step 1 identity
identity_state=ok
cur_tz=$(timedatectl show -p Timezone --value 2>/dev/null || true)
if [[ $cur_tz != America/Toronto ]]; then
  timedatectl set-timezone America/Toronto || die "timedatectl set-timezone failed"
  identity_state=changed
fi
# The Pi answers as astrodragonpi.local after the reboot (the hotspot IP stays 10.42.0.1).
cur_host=$(hostnamectl --static 2>/dev/null || cat /etc/hostname 2>/dev/null || true)
if [[ $cur_host != astrodragonpi ]]; then
  hostnamectl set-hostname astrodragonpi || die "hostnamectl set-hostname failed"
  identity_state=changed
fi
if [[ $identity_state == changed ]]; then changed; else ok; fi

# ============================================================== 2. groups
step 2 groups
if [[ " $(id -nG astronaut) " == *" uucp "* ]]; then
  ok
else
  usermod -aG uucp astronaut || die "usermod -aG uucp astronaut failed"
  changed
fi

# ============================================================== 3. ModemManager
step 3 modemmanager
mm_units=$(systemctl list-unit-files ModemManager.service 2>/dev/null || true)
if [[ $mm_units != *ModemManager.service* ]]; then
  skipped "ModemManager not installed"
else
  mm_state=$(systemctl is-active ModemManager 2>/dev/null || true)
  mm_enabled=$(systemctl is-enabled ModemManager 2>/dev/null || true)
  if [[ $mm_state == inactive && ( $mm_enabled == disabled || $mm_enabled == masked ) ]]; then
    ok
  elif systemctl disable --now ModemManager >/dev/null 2>&1; then
    changed
  else
    warn "systemctl disable --now ModemManager failed; disable it manually"
  fi
fi

# ============================================================== 4. packages
step 4 packages
# diffutils provides cmp, used below for ok/changed detection. libgpiod (extra, 2.x) carries the
# gpioset CLI the travel camera drives the LED with; libcamera/libcamera-tools (extra) are the camera
# userspace: libcamera-tools ships `cam`, which is the travel camera's capture path here (the rpicam
# apps are AUR-only; checked in a menci/archlinuxarm container: rpicam-apps and libcamera-apps are in
# no repo). libcamera 0.7.2 also ships the Pi 4 OV5647 tuning,
# /usr/share/libcamera/ipa/rpi/vc4/ov5647.json. A missing capture tool is only warned about.
# raspberrypi-utils provides vcgencmd, the preflight `power` source (AstroArch 2.0.10 ships neither it
# nor a get_throttled sysfs file).
WANT_PKGS=(exfatprogs psmisc usbutils unzip file jq i2c-tools gpsd chrony uv diffutils libgpiod raspberrypi-utils)
for pkg in libcamera libcamera-tools; do
  if pacman -Si "$pkg" >/dev/null 2>&1; then
    WANT_PKGS+=("$pkg")
  fi
done
NEED_UV_SCRIPT=0
UV_IN_REPO=0
if pacman -Si uv >/dev/null 2>&1; then
  UV_IN_REPO=1
fi
missing_pkgs=$(pacman -T "${WANT_PKGS[@]}" 2>/dev/null || true)
to_install=()
while IFS= read -r pkg; do
  [[ -n $pkg ]] || continue
  if [[ $pkg == uv && $UV_IN_REPO -eq 0 ]]; then
    # No uv package: step 15 installs it with the upstream installer script.
    NEED_UV_SCRIPT=1
    continue
  fi
  to_install+=("$pkg")
done <<< "$missing_pkgs"
if [[ ${#to_install[@]} -eq 0 ]]; then
  ok
elif pacman -S --needed --noconfirm "${to_install[@]}"; then
  changed
else
  die "needs internet: run at home (after update-astroarch) - pacman failed for: ${to_install[*]}"
fi
# The travel camera captures with rpicam-still when present, else libcamera-still, else libcamera's
# `cam` (libcamera-tools, installed above when the repo has it). rpicam-apps is not packaged for Arch
# Linux ARM, so a missing capture tool is a warning only.
if ! command -v rpicam-still >/dev/null 2>&1 \
  && ! command -v libcamera-still >/dev/null 2>&1 \
  && ! command -v cam >/dev/null 2>&1; then
  warn "travel camera (alpha): no camera capture tool: install libcamera-tools"
fi

# ============================================================== 5. udev rules
step 5 udev
RULES_SRC=$SRC/99-astrodragonpi.rules
RULES_DST=/etc/udev/rules.d/99-astrodragonpi.rules
[[ -f $RULES_SRC ]] || die "missing $RULES_SRC (deploy the whole pi/ directory)"
if [[ -f $RULES_DST ]] && cmp -s "$RULES_SRC" "$RULES_DST"; then
  ok
else
  install -o root -g root -m 0644 "$RULES_SRC" "$RULES_DST" || die "installing $RULES_DST failed"
  udevadm control --reload-rules || die "udevadm control --reload-rules failed"
  udevadm trigger || die "udevadm trigger failed"
  changed
fi

# ============================================================== 6. DragonSSD mount
step 6 dragonssd
SSD_PARTUUID=00000000-0000-0000-0000-000000000000
SSD_MOUNT=/Volumes/DragonSSD
FSTAB=/etc/fstab
# >>> dragonssd step (tests/pi/test_provision_lists.py extracts this block verbatim; the harness
# supplies SSD_PARTUUID/SSD_MOUNT/FSTAB, the step functions and blkid/findmnt/systemctl stubs)
ssd_note=""
ssd_unusable=""
if ! mkdir -p "$SSD_MOUNT" 2>/dev/null; then
  # A stale autofs/dead mount makes mkdir fail ("No such device"): the mount point is unusable this
  # run. Whether the SSD device itself is attached is decided below, so the WARN is worded by case
  # (N5, 2026-11-16 review); the fstab entry is written either way.
  ssd_unusable="the mount point $SSD_MOUNT is unusable (stale autofs mount?): unmount it in Dolphin and reboot (or rerun this script)"
fi
ssd_dev=$(blkid -l -t "PARTUUID=$SSD_PARTUUID" -o device 2>/dev/null || true)
if [[ -n $ssd_dev ]]; then
  ssd_type=$(blkid -o value -s TYPE "$ssd_dev" 2>/dev/null || true)
  ssd_label=$(blkid -o value -s LABEL "$ssd_dev" 2>/dev/null || true)
  [[ $ssd_type == exfat ]] || die "PARTUUID=$SSD_PARTUUID is on $ssd_dev but TYPE=$ssd_type (expected exfat)"
  [[ $ssd_label == DragonSSD ]] || die "PARTUUID=$SSD_PARTUUID is on $ssd_dev but LABEL=$ssd_label (expected DragonSSD)"
  ssd_elsewhere=$(findmnt -S "$ssd_dev" -n -o TARGET 2>/dev/null || true)
  if [[ -n $ssd_elsewhere && $ssd_elsewhere != "$SSD_MOUNT" ]]; then
    warn "SSD is mounted at $ssd_elsewhere: unmount it in Dolphin and reboot (or rerun this script)"
  fi
  if [[ -n $ssd_unusable ]]; then
    ssd_note="$ssd_unusable (the SSD device $ssd_dev is attached)"
  fi
elif [[ -n $ssd_unusable ]]; then
  ssd_note="$ssd_unusable; the SSD is not attached either"
else
  ssd_note="SSD not attached; fstab entry written anyway"
fi
SSD_FSTAB_LINE="PARTUUID=$SSD_PARTUUID $SSD_MOUNT exfat uid=$ASTRO_UID,gid=$ASTRO_GID,umask=0022,noatime,nofail,x-systemd.automount,x-systemd.device-timeout=10s,errors=remount-ro 0 0"
ssd_state=ok
if ! grep -q '^# astrodragonpi DragonSSD$' "$FSTAB"; then
  if [[ -s $FSTAB && -n $(tail -c 1 "$FSTAB" || true) ]]; then
    printf '\n' >> "$FSTAB"
  fi
  printf '# astrodragonpi DragonSSD\n%s\n' "$SSD_FSTAB_LINE" >> "$FSTAB"
  ssd_state=changed
fi
if ! systemctl daemon-reload >/dev/null 2>&1 || ! systemctl start Volumes-DragonSSD.automount >/dev/null 2>&1; then
  warn "could not start Volumes-DragonSSD.automount; check the PARTUUID in $FSTAB"
fi
if [[ $ssd_state == changed ]]; then changed; else ok; fi
if [[ -n $ssd_note ]]; then warn "$ssd_note"; fi
# <<< dragonssd step

# ============================================================== 7. swap
step 7 swap
# 2 GB of swap is the right size for the 64 GB card; a 16 GB card (temporary) only has room for 1 GB.
root_fstype=$(findmnt -no FSTYPE / 2>/dev/null || true)
root_bytes=$(findmnt -bno SIZE / 2>/dev/null || true)
swap_size=2G
if [[ $root_bytes =~ ^[0-9]+$ ]] && (( root_bytes < 34359738368 )); then
  swap_size=1G
fi
if [[ $root_fstype != ext4 ]]; then
  warn "root filesystem is $root_fstype, not ext4: swap skipped"
elif [[ -e /swapfile ]]; then
  # A re-run finds our own swapfile: active, with the fstab marker -> ok. Anything else is left alone.
  active_swaps=$(swapon --show=NAME --noheadings 2>/dev/null || true)
  if [[ $'\n'$active_swaps$'\n' == *$'\n/swapfile\n'* ]] && grep -q '^# astrodragonpi swap$' "$FSTAB"; then
    ok
  else
    warn "/swapfile exists but is not the active astrodragonpi swap: swap skipped"
  fi
else
  fallocate -l "$swap_size" /swapfile || die "fallocate /swapfile failed"
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null || die "mkswap /swapfile failed"
  swapon /swapfile || die "swapon /swapfile failed"
  if ! grep -q '^# astrodragonpi swap$' "$FSTAB"; then
    if [[ -s $FSTAB && -n $(tail -c 1 "$FSTAB" || true) ]]; then
      printf '\n' >> "$FSTAB"
    fi
    printf '# astrodragonpi swap\n/swapfile none swap sw 0 0\n' >> "$FSTAB"
  fi
  printf 'vm.swappiness = 10\n' > /etc/sysctl.d/99-swappiness.conf
  changed "swapfile $swap_size"
fi

# ============================================================== 8. compositor off
step 8 compositor
KWINRC=/home/astronaut/.config/kwinrc
KREAD=$(command -v kreadconfig6 || true)
[[ -n $KREAD ]] || KREAD=$(command -v kreadconfig5 || true)
KWRITE=$(command -v kwriteconfig6 || true)
[[ -n $KWRITE ]] || KWRITE=$(command -v kwriteconfig5 || true)

compositor_rewrite_kwinrc() {
  mkdir -p /home/astronaut/.config
  [[ -e $KWINRC ]] || : > "$KWINRC"
  local tmp
  tmp=$(mktemp)
  awk '
    function flush() { if (insec && !done) { print "Enabled=false"; done=1 } }
    /^\[Compositing\]/ { insec=1; seen=1; print; next }
    /^\[/ { flush(); insec=0; print; next }
    insec && $0 ~ /^[[:space:]]*Enabled[[:space:]]*=/ { if (!done) { print "Enabled=false"; done=1 }; next }
    { print }
    END { flush(); if (!seen) { print "[Compositing]"; print "Enabled=false" } }
  ' "$KWINRC" > "$tmp"
  if cmp -s "$tmp" "$KWINRC"; then
    rm -f "$tmp"
    return 1
  fi
  install -o "$ASTRO_UID" -g "$ASTRO_GID" -m 0644 "$tmp" "$KWINRC"
  rm -f "$tmp"
  return 0
}

comp_cur=""
if [[ -n $KREAD ]]; then
  comp_cur=$(sudo -u astronaut -H "$KREAD" --file kwinrc --group Compositing --key Enabled 2>/dev/null || true)
elif [[ -e $KWINRC ]]; then
  comp_cur=$(awk -F= '/^\[Compositing\]/{s=1;next} /^\[/{s=0} s && $1=="Enabled"{v=$2} END{if (v != "") print v}' "$KWINRC" 2>/dev/null || true)
fi
comp_cur=${comp_cur//[[:space:]]/}
if [[ ${comp_cur,,} == false ]]; then
  ok
elif [[ -n $KWRITE ]]; then
  if sudo -u astronaut -H "$KWRITE" --file kwinrc --group Compositing --key Enabled false; then
    changed
  else
    warn "$KWRITE failed; set [Compositing] Enabled=false in $KWINRC by hand"
  fi
else
  if compositor_rewrite_kwinrc; then changed; else ok; fi
fi

# ============================================================== 9. install helper scripts
step 9 install
mkdir -p /usr/local/bin /usr/local/share/astrodragonpi
install_changes=0
if [[ ! -d $STATE_DIR ]]; then
  install -d -o root -g root -m 0755 "$STATE_DIR"
  install_changes=$((install_changes + 1))
else
  chmod 0755 "$STATE_DIR"
fi
BIN_SCRIPTS=(dragon-settime dragon-preflight dragon-shutdown dragon-solve dragon-align dragon-slew dragon-watch dragon-capture dragon-whereami dragon-gps dragon-travel dragon-refresh dragon-sync dragon-snapshot dragon-offload)
for name in "${BIN_SCRIPTS[@]}"; do
  src=$SRC/$name
  [[ -f $src ]] || die "missing $src (deploy the whole pi/ directory)"
  dst=/usr/local/bin/$name
  if [[ -f $dst ]] && cmp -s "$src" "$dst" && [[ $(stat -c '%a' "$dst") == 755 ]]; then
    continue
  fi
  install -o root -g root -m 0755 "$src" "$dst" || die "installing $dst failed"
  install_changes=$((install_changes + 1))
done
SHARE_PY=(solve_timelapse.py align_slew.py travel_cam.py iers_expiry.py burst_capture.py adp_indi.py
          where_am_i.py toolkit_selftest.py adp_app.py liveview.py adp_mount.py adp_liveview_api.py
          adp_ekos.py adp_whereami.py adp_align.py adp_preview.py adp_gps.py adp_preview_worker.py)
for name in "${SHARE_PY[@]}"; do
  src=$SRC/$name
  dst=/usr/local/share/astrodragonpi/$name
  [[ -f $src ]] || die "missing $src (deploy the whole pi/ directory)"
  if [[ -f $dst ]] && cmp -s "$src" "$dst" && [[ $(stat -c '%a' "$dst") == 644 ]]; then
    continue
  fi
  install -o root -g root -m 0644 "$src" "$dst" || die "installing $dst failed"
  install_changes=$((install_changes + 1))
  case $name in
    adp_app.py|adp_indi.py|liveview.py|adp_mount.py|adp_liveview_api.py|adp_ekos.py|adp_whereami.py|adp_align.py|adp_preview.py|adp_gps.py|adp_preview_worker.py)
      APP_FILES_CHANGED=1 ;;
  esac
done
if [[ $install_changes -gt 0 ]]; then changed; else ok; fi

# ============================================================== 10. sudoers
step 10 sudoers
SUDOERS=/etc/sudoers.d/astrodragonpi
SUDOERS_LINE='astronaut ALL=(root) NOPASSWD: /usr/local/bin/dragon-settime, /usr/local/bin/dragon-shutdown'
if [[ -f $SUDOERS ]] && [[ $(cat "$SUDOERS") == "$SUDOERS_LINE" ]] && [[ $(stat -c '%a' "$SUDOERS") == 440 ]]; then
  ok
else
  printf '%s\n' "$SUDOERS_LINE" > "$SUDOERS"
  chown root:root "$SUDOERS"
  chmod 0440 "$SUDOERS"
  if visudo -cf "$SUDOERS" >/dev/null 2>&1; then
    changed
  else
    rm -f "$SUDOERS"
    die "sudoers validation failed; $SUDOERS removed"
  fi
fi

# ============================================================== 11. VNC password
step 11 vnc
if [[ ! -t 0 ]]; then
  skipped "no terminal"
else
  printf 'Set a VNC password? [Y/n] '
  read -r vnc_answer || true
  case ${vnc_answer:-Y} in
    [Yy]*)
      X0VNC=$(command -v x0vncserver || true)
      VNCPASSWD=$(command -v vncpasswd || true)
      if [[ -z $X0VNC || -z $VNCPASSWD ]]; then
        warn "x0vncserver or vncpasswd not found; VNC password not set"
      else
        mkdir -p /root/.vnc
        vnc_had_passwd=0
        if [[ -f /root/.vnc/passwd ]]; then vnc_had_passwd=1; fi
        "$VNCPASSWD" /root/.vnc/passwd || die "vncpasswd failed"
        DROPIN=/etc/systemd/system/x0vncserver.service.d/astrodragonpi-auth.conf
        mkdir -p "$(dirname "$DROPIN")"
        tmp_dropin=$(mktemp)
        printf '[Service]\nExecStart=\nExecStart=%s -AlwaysShared -CompareFB 0 -display :0 -SecurityTypes VncAuth -rfbauth /root/.vnc/passwd\n' \
          "$X0VNC" > "$tmp_dropin"
        if [[ -f $DROPIN ]] && cmp -s "$tmp_dropin" "$DROPIN"; then
          rm -f "$tmp_dropin"
          if [[ $vnc_had_passwd -eq 1 ]]; then ok; else changed "VNC password set"; fi
        else
          install -o root -g root -m 0644 "$tmp_dropin" "$DROPIN"
          rm -f "$tmp_dropin"
          systemctl daemon-reload || die "systemctl daemon-reload failed"
          changed
        fi
      fi
      ;;
    *)
      skipped "declined"
      ;;
  esac
fi

# ============================================================== 12. hotspot SSID + password
step 12 hotspot
HOTSPOT_SSID=AstroDragonPi
ap_name=""
while IFS= read -r con_name; do
  [[ -n $con_name ]] || continue
  con_mode=$(nmcli -g 802-11-wireless.mode con show "$con_name" 2>/dev/null || true)
  if [[ $con_mode == ap ]]; then
    ap_name=$con_name
    break
  fi
done <<< "$(nmcli -t -g NAME con show 2>/dev/null || true)"

if [[ -z $ap_name ]]; then
  warn "no NetworkManager AP connection found; hotspot SSID and password not changed"
else
  ssid_changed=0
  password_changed=0
  cur_ssid=$(nmcli -g 802-11-wireless.ssid con show "$ap_name" 2>/dev/null || true)
  if [[ $cur_ssid != "$HOTSPOT_SSID" ]]; then
    if nmcli con modify "$ap_name" 802-11-wireless.ssid "$HOTSPOT_SSID" >/dev/null; then
      ssid_changed=1
    else
      warn "nmcli con modify '$ap_name' 802-11-wireless.ssid failed; hotspot SSID stays '$cur_ssid'"
    fi
  fi
  hotspot_pw=""
  if [[ -t 0 ]]; then
    printf 'New hotspot (AP) Wi-Fi password (blank keeps current): '
    read -r -s hotspot_pw || true
    printf '\n'
    if [[ -n $hotspot_pw && ${#hotspot_pw} -lt 8 ]]; then
      warn "password shorter than 8 characters; password not changed"
      hotspot_pw=""
    fi
  fi
  if [[ -n $hotspot_pw ]]; then
    if nmcli con modify "$ap_name" wifi-sec.psk "$hotspot_pw" >/dev/null; then
      password_changed=1
      # Record that the published AstroArch password is gone: the hotspot WPA2 password is the app's
      # only lock (decision 1 #1), and preflight's "hotspot" line PASSes once this marker exists.
      # Idempotent: written only when the password actually changes.
      if [[ ! -e /var/lib/astrodragonpi/hotspot_psk_set ]]; then
        install -o root -g root -m 0644 /dev/null /var/lib/astrodragonpi/hotspot_psk_set
      fi
    else
      warn "nmcli con modify '$ap_name' wifi-sec.psk failed; hotspot password not changed"
    fi
  fi
  if (( ssid_changed && password_changed )); then
    changed "SSID $HOTSPOT_SSID and password (applies after reboot)"
  elif (( ssid_changed )); then
    changed "SSID $HOTSPOT_SSID (applies after reboot)"
  elif (( password_changed )); then
    changed "password on '$ap_name' (applies after reboot)"
  elif [[ ! -t 0 ]]; then
    skipped "no terminal"
  else
    skipped "SSID and password unchanged"
  fi
fi

# ======================================= 12b. direct Ethernet (Mac cable) fallback
# The Mac's USB Ethernet dongle plugs straight into the Pi's Ethernet port (README section 1,
# "Direct Ethernet from the Mac"). 'Wired connection 1' keeps DHCP: the home router at home, and the
# Mac's Internet Sharing server (192.168.2.x) in the field. When DHCP hands out no address, the Pi
# must still be reachable on the cable, so NetworkManager falls back to a second profile (ADP-direct)
# that brings the port up with a link-local address (169.254.x.x) and mDNS keeps resolving
# `astrodragonpi.local` from the Mac.
# Two properties make that fallback actually happen (both verified in an Arch ARM container with
# NetworkManager 1.58.1-2; the Pi runs 1.58.1-1): 'Wired connection 1' needs ipv4.may-fail no — with
# the stock `yes` NetworkManager reports the profile "connected" with no IPv4 address and never tries
# the next profile — and it needs an autoconnect priority above ADP-direct's, because the stock value
# -999 is the lowest allowed. dhcp-timeout 10 s keeps the whole fallback (4 default retries) under a
# minute; a working DHCP server answers in well under a second.
step 12 ethernet
DIRECT_CON='ADP-direct'
WIRED_CON=''
con_names=$(nmcli -t -g NAME con show 2>/dev/null || true)
while IFS= read -r con_name; do
  if [[ $con_name == 'Wired connection 1' ]]; then WIRED_CON=$con_name; fi
done <<< "$con_names"
if [[ -z $WIRED_CON ]]; then
  # A renamed stock profile: the first wired profile that is not ADP-direct itself.
  while IFS= read -r con_name; do
    [[ -n $con_name ]] || continue
    con_type=$(nmcli -g connection.type con show "$con_name" 2>/dev/null || true)
    if [[ $con_type == 802-3-ethernet && $con_name != "$DIRECT_CON" ]]; then WIRED_CON=$con_name; break; fi
  done <<< "$con_names"
fi
ETH_DEV=''
if [[ -n $WIRED_CON ]]; then
  ETH_DEV=$(nmcli -g connection.interface-name con show "$WIRED_CON" 2>/dev/null || true)
fi
if [[ -z $ETH_DEV ]]; then
  while IFS=: read -r dev dev_type _rest; do
    if [[ $dev_type == ethernet ]]; then ETH_DEV=$dev; break; fi
  done <<< "$(nmcli -t -f DEVICE,TYPE,STATE,CONNECTION dev status 2>/dev/null || true)"
fi
have_direct=0
while IFS= read -r con_name; do
  if [[ $con_name == "$DIRECT_CON" ]]; then have_direct=1; fi
done <<< "$con_names"

ethernet_changes=0
ethernet_ok=1
if [[ -z $ETH_DEV ]]; then
  warn "no Ethernet device found; the direct-cable link-local fallback was not configured"
  ethernet_ok=0
else
  if (( have_direct == 0 )); then
    if nmcli con add type ethernet con-name "$DIRECT_CON" ifname "$ETH_DEV" \
         ipv4.method link-local ipv6.method link-local \
         connection.autoconnect yes connection.autoconnect-priority -10 \
         connection.autoconnect-retries 0 >/dev/null; then
      ethernet_changes=1
    else
      warn "nmcli con add '$DIRECT_CON' failed; no link-local fallback on the Ethernet port"
      ethernet_ok=0
    fi
  else
    direct_cur=$(nmcli -t -g connection.interface-name,ipv4.method,ipv6.method,connection.autoconnect,connection.autoconnect-priority,connection.autoconnect-retries \
      con show "$DIRECT_CON" 2>/dev/null | tr '\n' ':' || true)
    if [[ $direct_cur != "$ETH_DEV:link-local:link-local:yes:-10:0:" ]]; then
      if nmcli con modify "$DIRECT_CON" ifname "$ETH_DEV" \
           ipv4.method link-local ipv6.method link-local \
           connection.autoconnect yes connection.autoconnect-priority -10 \
           connection.autoconnect-retries 0 >/dev/null; then
        ethernet_changes=1
      else
        warn "nmcli con modify '$DIRECT_CON' failed; the link-local fallback stays as it was"
        ethernet_ok=0
      fi
    fi
  fi
  if [[ -n $WIRED_CON ]]; then
    wired_cur=$(nmcli -t -g ipv4.may-fail,ipv4.dhcp-timeout,connection.autoconnect-priority \
      con show "$WIRED_CON" 2>/dev/null | tr '\n' ':' || true)
    if [[ $wired_cur != 'no:10:10:' ]]; then
      if nmcli con modify "$WIRED_CON" ipv4.may-fail no ipv4.dhcp-timeout 10 \
           connection.autoconnect-priority 10 >/dev/null; then
        ethernet_changes=1
      else
        warn "nmcli con modify '$WIRED_CON' failed; DHCP stays the only wired profile (no link-local fallback)"
        ethernet_ok=0
      fi
    fi
  else
    warn "no wired NetworkManager profile found; the direct-cable DHCP-first order was not set"
    ethernet_ok=0
  fi
fi
if (( ethernet_ok == 0 )); then
  :
elif (( ethernet_changes )); then
  changed
else
  ok
fi

# ============================================================== 13. AstroDMx presence
step 13 astrodmx
if command -v AstroDMx-Capture >/dev/null 2>&1 \
  || [[ -x /opt/AstroDMx-Capture/bin/AstroDMx-Capture ]] \
  || [[ -x /usr/local/AstroDMx_Capture/bin/AstroDMx-Capture ]] \
  || pacman -Q astro_dmx >/dev/null 2>&1; then
  ok
else
  warn "AstroDMx not found: install with 'sudo pacman -S astro_dmx', else 'paru -S astrodmx-capture' (as astronaut)"
fi

# ============================================================== 14. ASTAP CLI + D80
step 14 astap
ASTAP_CLI=/usr/local/bin/astap_cli
ASTAP_DB=/usr/local/opt/astap
astap_state=ok
if [[ ! -x $ASTAP_CLI ]]; then
  curl -fL -o /tmp/astap_cli.zip \
    'https://sourceforge.net/projects/astap-program/files/linux_installer/astap_command-line_version_Linux_aarch64.zip/download' \
    || die "astap_cli download failed: download it manually from hnsky.org (Linux aarch64 command-line version)"
  rm -rf /tmp/astap_cli_x
  mkdir -p /tmp/astap_cli_x
  if ! unzip -oq /tmp/astap_cli.zip -d /tmp/astap_cli_x; then
    rm -rf /tmp/astap_cli_x /tmp/astap_cli.zip
    die "unzip of the astap_cli download failed: download it manually from hnsky.org"
  fi
  extracted=$(find /tmp/astap_cli_x -type f -name astap_cli -print -quit || true)
  if [[ -z $extracted ]]; then
    rm -rf /tmp/astap_cli_x /tmp/astap_cli.zip
    die "no astap_cli in the downloaded archive: download it manually from hnsky.org"
  fi
  install -o root -g root -m 0755 "$extracted" "$ASTAP_CLI" || die "installing $ASTAP_CLI failed"
  rm -rf /tmp/astap_cli_x /tmp/astap_cli.zip
  astap_state=changed
fi
astap_filetype=$(file -b "$ASTAP_CLI" 2>/dev/null || true)
[[ $astap_filetype == *aarch64* ]] \
  || die "astap_cli install failed: $ASTAP_CLI is not aarch64 ($astap_filetype); download it manually from hnsky.org (Linux aarch64 command-line version)"
astap_help=$(/usr/local/bin/astap_cli -h 2>&1 || true)
astap_first=${astap_help%%$'\n'*}
[[ $astap_first == *'ASTAP astrometric solver'* ]] \
  || die "astap_cli install failed: 'astap_cli -h' did not report the solver; download it manually from hnsky.org (Linux aarch64 command-line version)"
mkdir -p "$ASTAP_DB"
if [[ -d /home/astronaut/astap-d80 ]]; then
  find /home/astronaut/astap-d80 -mindepth 1 -maxdepth 1 -exec mv -f -t "$ASTAP_DB" {} + \
    || die "moving the D80 database into $ASTAP_DB failed"
  astap_state=changed
  if ! rmdir /home/astronaut/astap-d80 2>/dev/null; then
    warn "leftover entries in /home/astronaut/astap-d80; remove the directory when done"
  fi
fi
chown -R root:root "$ASTAP_DB"
chmod -R a+rX "$ASTAP_DB"
shopt -s nullglob
d80_files=("$ASTAP_DB"/d80_*.1476)
shopt -u nullglob
d80_count=${#d80_files[@]}
if [[ $d80_count -ne 1476 ]]; then
  die "D80 incomplete: re-run the rsync from the Mac (found $d80_count d80_*.1476 files in $ASTAP_DB, expected 1476)"
fi
if [[ $astap_state == changed ]]; then changed; else ok; fi

# =========================== 15. Python for the plate-solve scripts + the travel camera (alpha)
# >>> python step (tests/pi/test_provision_lists.py extracts this block verbatim; the harness stubs
# sudo and uv)
step 15 python
UV=$(command -v uv || echo /home/astronaut/.local/bin/uv)
uv_state=ok
if [[ $NEED_UV_SCRIPT -eq 1 && ! -x $UV ]]; then
  sudo -u astronaut -H sh -c 'curl -LsSf https://astral.sh/uv/install.sh | sh' \
    || die "uv install failed (needs internet: run at home)"
  UV=/home/astronaut/.local/bin/uv
  uv_state=changed
fi
[[ -x $UV ]] || die "uv not found (looked for $UV)"
# --managed-python: uv's own CPython, never AstroArch's system python3.14, whose site-packages carry
# astrometry.net's astropy/numpy and an old IERS table (seen 2026-10-25: system astropy shadowed the pins).
uv_out=$(sudo -u astronaut -H "$UV" run --no-project --python 3.14 --managed-python \
  --with numpy==2.5.3 --with astropy==8.0.1 \
  python -c "import numpy, astropy; print(numpy.__version__, astropy.__version__)" 2>&1 || true)
uv_last=${uv_out##*$'\n'}
if [[ $uv_last != '2.5.3 8.0.1' ]]; then
  printf '%s\n' "$uv_out" >&2
  die "uv offline cache warm-up failed (expected '2.5.3 8.0.1'): run at home with internet"
fi
# The live-view and preview workers' own set, separate from the travel camera's: a missing or broken
# opencv wheel must not leave pillow uncached and stop step 20. Warning only: a re-run without
# internet may still find the pins in the cache, and step 20 checks exactly that before it goes on.
image_out=$(sudo -u astronaut -H "$UV" run --no-project --python 3.14 --managed-python \
  --with numpy==2.5.3 --with pillow==12.3.0 \
  python -c "import numpy, PIL; print('image-pins-ok', numpy.__version__, PIL.__version__)" 2>&1 || true)
image_last=${image_out##*$'\n'}
if [[ $image_last != 'image-pins-ok 2.5.3 12.3.0' ]]; then
  printf '%s\n' "$image_out" >&2
  image_state=failed
else
  image_state=warmed
fi
# The travel camera (alpha) has its own environment: a separate run so a failure here cannot take
# down the plate-solve stack. Warning only, as in step 4.
travel_out=$(sudo -u astronaut -H "$UV" run --no-project --python 3.14 --managed-python \
  --with numpy==2.5.3 --with "opencv-python-headless==$TRAVEL_OPENCV_PIN" --with pillow==12.3.0 \
  python -c "import cv2, numpy, PIL; print('travel-cv-ok', numpy.__version__, cv2.__version__)" 2>&1 || true)
travel_last=${travel_out##*$'\n'}
if [[ $travel_last != 'travel-cv-ok 2.5.3 '* ]]; then
  printf '%s\n' "$travel_out" >&2
  travel_state=failed
else
  travel_state=warmed
fi
if [[ $uv_state == changed ]]; then
  changed "uv installed via astral.sh, cache warmed"
else
  ok
fi
if [[ $image_state == failed ]]; then
  warn "live view and previews: could not warm numpy==2.5.3 + pillow==12.3.0; rerun step 15 at home with internet"
fi
if [[ $travel_state == failed ]]; then
  warn "travel camera (alpha): could not warm opencv-python-headless==$TRAVEL_OPENCV_PIN; rerun step 15 at home with internet (uv run --no-project --python 3.14 --managed-python --with numpy==2.5.3 --with opencv-python-headless==$TRAVEL_OPENCV_PIN --with pillow==12.3.0 python -c 'import cv2')"
fi
# <<< python step

# If there is no current toolkit but the Mac has already pushed one (mac/dragon-sync.sh), install it now.
if [[ ! -L /home/astronaut/astrodragonpi-toolkit/current ]] && [[ -d /home/astronaut/astrodragonpi-toolkit/incoming/analysis ]]; then
  if sudo -u astronaut -H dragon-sync; then
    printf '[%02d %s] installed the toolkit pushed from the Mac\n' "$STEP_NO" "$STEP_LABEL"
  else
    warn "dragon-sync failed; rerun mac/dragon-sync.sh on the Mac"
  fi
elif [[ ! -L /home/astronaut/astrodragonpi-toolkit/current ]]; then
  echo "skipped: no toolkit yet; run mac/dragon-sync.sh on the Mac"
fi

# Automatic IERS refresh: dragon-refresh 5 min after every boot and daily while up. At home it pulls
# a fresh astropy-iers-data; in the field (no internet) it fails harmlessly and the cached table keeps
# working. The toolkit accepts predictions of any age (auto_max_age = None), so this is a nicety, not a
# deadline; dragon-preflight notes the prediction age and only WARNs above 60 days.
IERS_SERVICE=/etc/systemd/system/astrodragonpi-iers-refresh.service
IERS_TIMER=/etc/systemd/system/astrodragonpi-iers-refresh.timer
iers_service_text='[Unit]
Description=AstroDragonPi: refresh the cached IERS table for offline plate solving (needs internet)
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
User=astronaut
ExecStart=/usr/local/bin/dragon-refresh
TimeoutStartSec=5min
Nice=10
'
iers_timer_text='[Unit]
Description=AstroDragonPi: IERS table refresh after boot and daily

[Timer]
OnBootSec=5min
OnUnitActiveSec=1d
RandomizedDelaySec=10min

[Install]
WantedBy=timers.target
'
iers_changed=0
if [[ $(cat "$IERS_SERVICE" 2>/dev/null) != "${iers_service_text%$'\n'}" ]]; then
  printf '%s' "$iers_service_text" > "$IERS_SERVICE"; iers_changed=1
fi
if [[ $(cat "$IERS_TIMER" 2>/dev/null) != "${iers_timer_text%$'\n'}" ]]; then
  printf '%s' "$iers_timer_text" > "$IERS_TIMER"; iers_changed=1
fi
if (( iers_changed )); then
  systemctl daemon-reload || warn "systemctl daemon-reload failed"
fi
if ! systemctl is-enabled --quiet astrodragonpi-iers-refresh.timer 2>/dev/null \
  || ! systemctl is-active --quiet astrodragonpi-iers-refresh.timer 2>/dev/null; then
  iers_changed=1
  systemctl enable --now astrodragonpi-iers-refresh.timer >/dev/null 2>&1 \
    || warn "could not enable astrodragonpi-iers-refresh.timer (refresh by hand: dragon-refresh)"
fi
if (( iers_changed )); then
  printf '[%02d %s] changed IERS auto-refresh timer (after boot + daily)\n' "$STEP_NO" "$STEP_LABEL"
fi

# ====================================================== 16-18. phase 2: clock & GPS
PHASE2_SKIP='clock/gps (phase 2: rerun with --clock-gps once DS3231 + G72 are installed)'
if [[ $CLOCK_GPS -eq 0 ]]; then
  step 16 clockgps
  skipped "$PHASE2_SKIP"
else
  # ------------------------------------------------------------ 16. DS3231 RTC overlay
  step 16 rtc
  BOOT_CFG=/boot/config.txt
  [[ -f $BOOT_CFG ]] || BOOT_CFG=/boot/firmware/config.txt
  [[ -f $BOOT_CFG ]] || die "neither /boot/config.txt nor /boot/firmware/config.txt exists"
  if grep -qE '^dtoverlay=i2c-rtc[[:space:]]*,[[:space:]]*ds3231' "$BOOT_CFG"; then
    ok
  elif grep -q '^dtoverlay=i2c-rtc[[:space:]]*$' "$BOOT_CFG"; then
    sed -E -i 's/^dtoverlay=i2c-rtc[[:space:]]*$/dtoverlay=i2c-rtc,ds3231/' "$BOOT_CFG" \
      || die "editing $BOOT_CFG failed"
    changed
  else
    # The file ends in a [pi5] section, so a bare append would not apply to a Pi 4.
    printf '\n[all]\ndtoverlay=i2c-rtc,ds3231\n' >> "$BOOT_CFG"
    changed
  fi

  # ------------------------------------------------------------ 17. gpsd
  step 17 gpsd
  GPSD_DEFAULT=/etc/default/gpsd
  gpsd_tmp=$(mktemp)
  # gpsd owns the dongle through udev hotplug: the stock 25-gpsd-usb.rules fires its gpsdctl@ttyACMn
  # unit for the u-blox 1546:01a7, and gpsdctl@.service does nothing unless USBAUTO is true. With
  # DEVICES empty and USBAUTO="true" gpsd learns the receiver from gpsdctl in every plug order
  # (coldplug at boot, a late plug, a hub re-enumeration) and never opens /dev/gps0 and /dev/ttyACM0
  # as two receivers. Measured on the Pi 2026-11-17: USBAUTO="false" + DEVICES="/dev/gps0" left a
  # dongle plugged after boot dead until a manual `systemctl restart gpsd`.
  printf '# astrodragonpi: generated by provision.sh\nUSBAUTO="true"\nSTART_DAEMON="true"\nGPSD_OPTIONS="-n"\nDEVICES=""\n' > "$gpsd_tmp"
  if [[ -f $GPSD_DEFAULT ]] && cmp -s "$gpsd_tmp" "$GPSD_DEFAULT"; then
    gpsd_state=ok
  else
    install -o root -g root -m 0644 "$gpsd_tmp" "$GPSD_DEFAULT" || die "installing $GPSD_DEFAULT failed"
    gpsd_state=changed
  fi
  rm -f "$gpsd_tmp"
  if ! systemctl enable --now gpsd.service >/dev/null 2>&1; then
    warn "systemctl enable --now gpsd.service failed; check the GPS dongle"
  fi
  if [[ $gpsd_state == changed ]] && ! systemctl restart gpsd.service >/dev/null 2>&1; then
    warn "systemctl restart gpsd.service failed; check the GPS dongle"
  fi
  if [[ $gpsd_state == changed ]]; then changed; else ok; fi

  # ------------------------------------------------------------ 18. chrony
  step 18 chrony
  CHRONY_CONF=/etc/chrony.conf
  [[ -f $CHRONY_CONF ]] || die "$CHRONY_CONF not found"
  chrony_state=ok
  if [[ $(systemctl is-enabled chronyd 2>/dev/null || true) != enabled ]]; then
    systemctl enable --now chronyd || die "systemctl enable --now chronyd failed"
    systemctl mask systemd-timesyncd >/dev/null 2>&1 || true
    chrony_state=changed
  fi
  if ! grep -q '^refclock SHM 0' "$CHRONY_CONF"; then
    printf 'refclock SHM 0 offset 0.5 delay 0.2 refid NMEA\n' >> "$CHRONY_CONF"
    chrony_state=changed
  fi
  if ! grep -q '^makestep' "$CHRONY_CONF"; then
    printf 'makestep 1.0 3\n' >> "$CHRONY_CONF"
    chrony_state=changed
  fi
  if ! systemctl restart chronyd >/dev/null 2>&1; then
    warn "systemctl restart chronyd failed; check chronyc tracking"
  fi
  if [[ $chrony_state == changed ]]; then changed; else ok; fi
  touch /var/lib/astrodragonpi/clock_gps_enabled
fi

# ============================================================== 19. done
step 19 finish
ok

# ============================================================== 20. web app
# The server modules are installed by step 9 (SHARE_PY, 0644). This step adds adp_catalog.json, mirrors
# the static front end, installs the 12 adp-sequences conffiles (I3), installs the systemd unit and
# checks that the pinned uv cache can import the server offline. Step 20 is the last action; the reboot
# advice is printed after it.
#
# The unit orders itself after NetworkManager-wait-online, NOT network-online.target: on this Pi the
# target is held by systemd-networkd-wait-online for end0 until its 2-minute timeout, which delayed
# the app 2 min after a boot without Ethernet (measured 2026-11-17; NetworkManager-wait-online itself
# finished at 14 s). adp_app.py binds each configured address independently and retries a failed bind
# every ADP_BIND_RETRY seconds ("bind retry: now listening on http://10.42.0.1:80"), so the wait is a
# nicety (the hotspot address usually exists before the first bind), not a requirement: with
# 10.42.0.1 absent the app serves 127.0.0.1 and picks the hotspot address up on a later retry.
step 20 app
APP_SHARE=/usr/local/share/astrodragonpi
APP_STATIC=$APP_SHARE/app
APP_CATALOG=$APP_SHARE/adp_catalog.json
APP_SERVICE=/etc/systemd/system/astrodragonpi-app.service
app_state=ok
mkdir -p "$APP_SHARE"

# Defensive install of the server modules. Step 9 normally already did it (and set
# APP_FILES_CHANGED); this loop keeps step 20 self-contained if SHARE_PY is edited later.
for app_name in "${APP_MODULES[@]}"; do
  app_src=$SRC/$app_name
  app_dst=$APP_SHARE/$app_name
  [[ -f $app_src ]] || die "missing $app_src (deploy the whole pi/ directory)"
  if [[ -f $app_dst ]] && cmp -s "$app_src" "$app_dst" && [[ $(stat -c '%a' "$app_dst") == 644 ]]; then
    continue
  fi
  install -o root -g root -m 0644 "$app_src" "$app_dst" || die "installing $app_dst failed"
  app_state=changed
done

# Offline "nearest named object" list for Where am I (a few KB, no network).
if [[ -f $APP_CATALOG ]] && cmp -s "$SRC/adp_catalog.json" "$APP_CATALOG" \
  && [[ $(stat -c '%a' "$APP_CATALOG") == 644 ]]; then
  :
else
  install -o root -g root -m 0644 "$SRC/adp_catalog.json" "$APP_CATALOG" \
    || die "installing $APP_CATALOG failed"
  app_state=changed
fi

# Static front end: files 0644, directories 0755. Compare before writing; remove only files that no
# longer exist in pi/app/ (inside APP_STATIC, never anywhere else).
mkdir -p "$APP_STATIC"
while IFS= read -r -d '' app_src; do
  app_rel=${app_src#"$SRC/app"/}
  app_dst=$APP_STATIC/$app_rel
  if [[ -d $app_src ]]; then
    if [[ ! -d $app_dst ]] || [[ $(stat -c '%a' "$app_dst") != 755 ]]; then
      install -d -o root -g root -m 0755 "$app_dst" || die "installing $app_dst failed"
      app_state=changed
    fi
  elif [[ -f $app_dst ]] && cmp -s "$app_src" "$app_dst" \
    && [[ $(stat -c '%a' "$app_dst") == 644 ]]; then
    continue
  else
    install -d -o root -g root -m 0755 "$(dirname "$app_dst")" \
      || die "installing $(dirname "$app_dst") failed"
    install -o root -g root -m 0644 "$app_src" "$app_dst" || die "installing $app_dst failed"
    app_state=changed
  fi
done < <(find "$SRC/app" -mindepth 1 \( -type d -o -type f \) -print0)
while IFS= read -r -d '' app_dst; do
  app_rel=${app_dst#"$APP_STATIC"/}
  [[ -e $SRC/app/$app_rel ]] && continue
  rm -f "$app_dst" || die "removing stale $app_dst failed"
  app_state=changed
done < <(find "$APP_STATIC" -type f -print0)
while IFS= read -r -d '' app_dst; do
  app_rel=${app_dst#"$APP_STATIC"/}
  [[ -d $SRC/app/$app_rel ]] && continue
  if rmdir "$app_dst" 2>/dev/null; then app_state=changed; fi
done < <(find "$APP_STATIC" -mindepth 1 -depth -type d -print0)

# >>> sequence installer (the /tmp conffile harness extracts this block verbatim)
# The 12 sequences are conffile-managed: install once and record the sha256 in
# $STATE_DIR/adp-sequences.sha256. A Pi file that differs from the repo but still matches the
# recorded sha was never edited there and is updated; a file that differs from the record (edited on
# the Pi, or not installed by provision at all) is kept, never overwritten, and a WARN names each
# kept file so an outdated sequence cannot stay invisible (R11, 2026-11-15 review).
SEQUENCE_FILES=(bb-30s.esq bright-hdr-10s.esq bright-hdr-2s.esq cal-darkflats.esq cal-darks-30s.esq
                cal-darks-60s.esq cal-flats-sv220.esq cal-flats-uvir.esq nb-30s.esq nb-60s.esq
                template.esq test-5s.esq)

seq_recorded_sha() {
  # the sha256 recorded for the basename $1 in the manifest; empty when absent
  local name=$1 line prefix
  [[ -f $SEQ_MANIFEST ]] || return 0
  while IFS= read -r line; do
    if [[ $line == *"  $name" ]]; then
      prefix=${line%"  $name"}
      if [[ $prefix =~ ^[0-9a-f]{64}$ ]]; then
        printf '%s' "$prefix"
        return 0
      fi
    fi
  done < "$SEQ_MANIFEST"
  return 0
}

seq_manifest_set() {
  # replace the recorded sha for $1 in place, append when absent; other lines keep their order
  local name=$1 sha=$2 line found=0 tmp
  tmp=$(mktemp)
  if [[ -f $SEQ_MANIFEST ]]; then
    while IFS= read -r line; do
      if [[ $line == *"  $name" && ${line%"  $name"} =~ ^[0-9a-f]{64}$ ]]; then
        printf '%s  %s\n' "$sha" "$name"
        found=1
      else
        printf '%s\n' "$line"
      fi
    done < "$SEQ_MANIFEST" > "$tmp"
  fi
  if (( found == 0 )); then
    printf '%s  %s\n' "$sha" "$name" >> "$tmp"
  fi
  if cmp -s "$tmp" "$SEQ_MANIFEST"; then
    rm -f "$tmp"
  else
    install -o root -g root -m 0644 "$tmp" "$SEQ_MANIFEST" || die "writing $SEQ_MANIFEST failed"
    rm -f "$tmp"
  fi
}

install_sequences() {
  # install the repo sequences into $1 (default $SEQ_DIR); sets SEQ_CHANGED=1 when one was installed
  local dir=${1:-$SEQ_DIR} name src dst repo_sha dst_sha recorded
  SEQ_CHANGED=0
  install -d -o "$ASTRO_UID" -g "$ASTRO_GID" -m 0755 "$dir" "$dir/quick"
  for name in "${SEQUENCE_FILES[@]}"; do
    src=$SRC/sequences/$name
    dst=$dir/$name
    [[ -f $src ]] || die "missing $src (deploy the whole pi/ directory)"
    repo_sha=$(sha256sum "$src" || true)
    repo_sha=${repo_sha%% *}
    [[ -n $repo_sha ]] || die "sha256sum failed for $src"
    if [[ ! -e $dst ]]; then
      install -o "$ASTRO_UID" -g "$ASTRO_GID" -m 0644 "$src" "$dst" || die "installing $dst failed"
      seq_manifest_set "$name" "$repo_sha"
      SEQ_CHANGED=1
      continue
    fi
    dst_sha=$(sha256sum "$dst" || true)
    dst_sha=${dst_sha%% *}
    [[ -n $dst_sha ]] || die "sha256sum failed for $dst"
    if [[ $dst_sha == "$repo_sha" ]]; then
      # identical to the repo: record the sha if it is missing, change nothing
      if [[ $(seq_recorded_sha "$name") != "$repo_sha" ]]; then
        seq_manifest_set "$name" "$repo_sha"
      fi
      continue
    fi
    recorded=$(seq_recorded_sha "$name")
    if [[ -n $recorded && $recorded == "$dst_sha" ]]; then
      # the Pi copy is exactly what was installed last time: the repo moved on, so update it
      install -o "$ASTRO_UID" -g "$ASTRO_GID" -m 0644 "$src" "$dst" || die "installing $dst failed"
      seq_manifest_set "$name" "$repo_sha"
      SEQ_CHANGED=1
    else
      # edited on the Pi, or never installed by provision: keep it untouched, but say so (R11)
      warn "kept $name: edited on the Pi (differs from the repo, not installed by provision)"
    fi
  done
}
# <<< sequence installer

SEQ_DIR=/home/astronaut/adp-sequences
SEQ_MANIFEST=$STATE_DIR/adp-sequences.sha256
install_sequences
if (( SEQ_CHANGED )); then app_state=changed; fi

# Unit essentials from docs/specs/09-webapp-design.md section 4.2. No XAUTHORITY here: SDDM writes a
# fresh /tmp/xauth_XXXXXX per login, so adp_ekos reads DISPLAY/XAUTHORITY from `systemctl --user
# show-environment` at launch (bench B2, 2026-11-08); XDG_RUNTIME_DIR lets it reach the user manager.
# The live-view worker shares this cgroup: 200% leaves a core for the frame work beside the server.
# No MemoryMax: the kernel boots with cgroup_disable=memory, so a cap there is never enforced.
app_unit_text=$(cat <<EOF
[Unit]
Description=AstroDragonPi web app (adp-app)
Wants=NetworkManager-wait-online.service
After=NetworkManager-wait-online.service

[Service]
Type=simple
User=astronaut
Group=astronaut
WorkingDirectory=/home/astronaut
Environment=DISPLAY=:0
Environment=XDG_RUNTIME_DIR=/run/user/$ASTRO_UID
Environment=DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$ASTRO_UID/bus
Environment=ADP_APP_STATIC=$APP_STATIC
ExecStart=$UV run --offline --no-project --python 3.14 --managed-python $APP_SHARE/adp_app.py
Restart=on-failure
RestartSec=5
Nice=5
CPUQuota=200%
AmbientCapabilities=CAP_NET_BIND_SERVICE

[Install]
WantedBy=multi-user.target
EOF
)
app_unit_changed=0
if [[ $(cat "$APP_SERVICE" 2>/dev/null) != "$app_unit_text" ]]; then
  printf '%s\n' "$app_unit_text" > "$APP_SERVICE" || die "writing $APP_SERVICE failed"
  app_unit_changed=1
  app_state=changed
fi
if (( app_unit_changed )); then
  systemctl daemon-reload || warn "systemctl daemon-reload failed"
fi

# Offline import of the installed server, from the share dir (as astronaut, whose uv cache step 15
# warmed). The live-view and preview workers' pins are warmed there too, on their own.
app_import_out=$(cd "$APP_SHARE" && sudo -u astronaut -H "$UV" run --offline --no-project \
  --python 3.14 --managed-python python -c 'import adp_app; print("app-import-ok")' 2>&1 || true)
app_import_last=${app_import_out##*$'\n'}
if [[ $app_import_last != 'app-import-ok' ]]; then
  [[ -z $app_import_out ]] || printf '%s\n' "$app_import_out" >&2
  die "offline import of adp_app failed: rerun provision step 15 at home with internet"
fi
liveview_out=$(cd "$APP_SHARE" && sudo -u astronaut -H "$UV" run --offline --no-project \
  --python 3.14 --managed-python --with numpy==2.5.3 --with pillow==12.3.0 \
  python -c 'import numpy, PIL; print("liveview-pins-ok")' 2>&1 || true)
liveview_last=${liveview_out##*$'\n'}
if [[ $liveview_last != 'liveview-pins-ok' ]]; then
  [[ -z $liveview_out ]] || printf '%s\n' "$liveview_out" >&2
  die "offline numpy/pillow pins for liveview failed: rerun provision step 15 at home with internet"
fi

# enable --now starts a stopped service and only enables an already-running one; a file change
# restarts it so the running server matches what just landed on disk.
if [[ $app_state == changed ]] || (( APP_FILES_CHANGED )); then
  systemctl enable astrodragonpi-app.service >/dev/null 2>&1 \
    || warn "could not enable astrodragonpi-app.service"
  systemctl restart astrodragonpi-app.service >/dev/null 2>&1 \
    || warn "could not restart astrodragonpi-app.service (check: journalctl -u astrodragonpi-app)"
else
  systemctl enable --now astrodragonpi-app.service >/dev/null 2>&1 \
    || warn "could not enable/start astrodragonpi-app.service (start by hand: systemctl start astrodragonpi-app)"
fi
if [[ $app_state == changed ]] || (( APP_FILES_CHANGED )); then changed; else ok; fi

# >>> reboot advice (tests/pi/test_provision_lists.py extracts this block verbatim; the harness
# sets STATE_DIR and CLOCK_GPS)
printf 'Reboot now: sudo reboot\n'
# The RTC advice is for a Pi whose DS3231 has never been set: $STATE_DIR/rtc_written appears the
# first time something runs `hwclock --systohc` (the owner's one-time command, dragon-settime or
# dragon-shutdown), and from then on the advice is stale -- a phase-2 re-run used to repeat it
# (bench 2026-11-18; the RTC was set 2026-11-17).
if [[ $CLOCK_GPS -eq 1 && ! -e $STATE_DIR/rtc_written ]]; then
  printf 'After reboot, at home with internet: confirm `chronyc tracking` shows `Leap status : Normal`,\n'
  printf 'then run `sudo hwclock --systohc && sudo touch /var/lib/astrodragonpi/rtc_written` once to set the DS3231.\n'
fi
# <<< reboot advice
