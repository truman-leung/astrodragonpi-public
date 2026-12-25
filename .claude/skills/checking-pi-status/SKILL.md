---
name: checking-pi-status
description: Use when asked about the status, health or updates of AstroDragonPi, when the Pi cannot be reached over SSH, when astrodragonpi.local does not resolve, or when preflight reports a WARN or FAIL.
---

# Checking Pi status

Read-only. Change nothing, start nothing, move nothing.

## 1. Reach it

`mac/lib-host.sh` tries `ADP_HOST`, `astrodragonpi.local`, `astroarch.local`, `10.42.0.1`. If all fail, in
this order:

1. Ask whether Ethernet is connected. The Pi joins no home Wi-Fi, so without a cable it is healthy but
   invisible from the LAN.
2. Try its last LAN address (`grep -n 'home Ethernet to the router' HANDOFF.md`; it can have changed, the
   router's client list is current). `~/.ssh/config` covers only the names above, so give the key, and
   accept only the real Pi:
   ```bash
   ssh -i ~/.ssh/id_ed25519_astrodragonpi -o ConnectTimeout=5 -o HostKeyAlias=astrodragonpi.local -o StrictHostKeyChecking=yes astronaut@<address> uptime
   ```
3. Have the user join the `AstroDragonPi` Wi-Fi on a phone and open `http://10.42.0.1`. If it loads, the Pi
   is fine and can run the night from there. A Mac that joins loses internet.
4. No cable link and no hotspot: check the power supply and lights. Power-cycle last, as it can cut off a
   frame being written, then allow 2 minutes.

## 2. Collect

The login shell is zsh, so send scripts to `bash -s`:

```bash
ssh astronaut@astrodragonpi.local 'bash -s' <<'EOF'
dragon-preflight; echo "exit $?"
curl -s -m 10 http://127.0.0.1/api/status | python3 -m json.tool
systemctl show astrodragonpi-app -p ActiveState -p NRestarts
journalctl -k -b --no-pager | grep -iE 'HC died|error -71|voltage|I/O error|exfat' | tail
tail -n 20 ~/.local/state/astrodragonpi-app/alerts.ndjson
EOF
```

Preflight does not cover last-session alerts or an SSD that was not cleanly unmounted. Check both.

## 3. Installed against repo

Compare `~/astrodragonpi/` with `/usr/local/bin/dragon-*` and `/usr/local/share/astrodragonpi/`, and the
repo's `pi/` hashes with `~/astrodragonpi/`. Pending system packages are expected and stay on hold.

## Normal, not faults

| Seen | Meaning |
|---|---|
| `gps` WARN `no fix yet` indoors | needs open sky, 5-15 min. `GPS dongle not detected` and `gpsd is not active` are real faults |
| Ekos stopped, travel unknown after boot | the user starts them each night |
| `astrodragonpi-iers-refresh` failed | booted without internet; `dragon-refresh` fixes it |
| Alerts dated before this boot | history; report the date |
