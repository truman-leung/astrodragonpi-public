---
name: deploying-to-the-pi
description: Use when copying AstroDragonPi code to the Pi, installing or rolling back a version, pushing the toolkit, or checking that the installed version matches the repo.
---

# Deploying to the Pi

Copying is not installing. `rsync` updates `~/astrodragonpi/`; only `provision.sh` updates what runs. Say
"copied, not installed" until step 6 passes.

1. **Clean `main` checkout,** committed, tests pass (`running-adp-tests`). `rsync` copies the working tree,
   not the commit, so do not deploy from a worktree.
2. **Nothing is running:** no job, sequence, guiding or live view (`/api/status`). Changed app files make
   provisioning restart the app. Check again right before steps 4 and 5.
3. **Copy** (agent may do this when the user asked to deploy). Preview first; stop if it lists anything
   unexpected, above all a `*deleting` line:
   ```bash
   rsync -anic --delete --exclude '._*' pi/ astronaut@astrodragonpi.local:astrodragonpi/
   ```
   ```bash
   rsync -a --delete --exclude '._*' pi/ astronaut@astrodragonpi.local:astrodragonpi/
   ```
4. **Install** (**the user runs this**; it needs sudo and a terminal):
   ```bash
   ssh -t astronaut@astrodragonpi.local 'sudo bash ~/astrodragonpi/provision.sh'
   ```
   Tell them first: it asks for the `astronaut` password; answer `n` to the VNC password (Enter means yes, and an empty or too short one stops the run at step 11;
   then run it again), and leave the hotspot password blank to keep it. "Reboot now" is always printed.
5. **Toolkit** changes go separately, without sudo. `--check` copies to a staging folder and compares: exit
   10 lists the differences, exit 0 means `same`.
   ```bash
   bash mac/dragon-sync.sh --check
   ```
   ```bash
   bash mac/dragon-sync.sh
   ```
   It self-tests before switching. The self-test replays a timelapse; for polar watch it checks only that
   the module imports with the expected names.
6. **Check:**
   ```bash
   shasum -a 256 pi/dragon-* pi/*.py
   ssh astronaut@astrodragonpi.local 'bash -s' <<'EOF'
   sha256sum /usr/local/bin/dragon-* /usr/local/share/astrodragonpi/*.py
   dragon-sync --check
   dragon-preflight; echo "exit $?"
   systemctl show astrodragonpi-app -p ActiveState -p NRestarts
   EOF
   ```
   Hashes match, `same`, no FAIL, app active. Then `recording-bench-results`.

## Undo

1. **Find what to undo.** Match the bad change to a commit and to its install entry in `HANDOFF.md`. On the
   Pi, `readlink ~/astrodragonpi-toolkit/current` and `ls ~/astrodragonpi-toolkit/versions` show the toolkit.
   If the bad version was never installed, stop.
2. **`git revert`** each bad commit, test, push. There is no rollback command for `pi/`.
3. **Toolkit:** `ssh astronaut@astrodragonpi.local 'dragon-sync --rollback'`, once: each run goes back one
   more version. It runs no self-test and leaves `platform_geometry.json` as it is. Then
   `bash mac/dragon-sync.sh --check` must say `same`; on the Pi alone, `--check` still compares with the bad push.
4. **`pi/`:** steps 1-4 and 6 above.

Installing `main` also installs everything else not yet on the Pi. List it with
`git log --oneline <installed commit>.. -- pi/` and ask the user before step 4.
