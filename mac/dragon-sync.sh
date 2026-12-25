#!/usr/bin/env bash
# Push the repo's toolkit (toolkit/) to the Pi and run dragon-sync there.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib-host.sh
source "$SCRIPT_DIR/lib-host.sh"

HOST=$(dragon_host) || exit 1
TOOLKIT="$(cd "$SCRIPT_DIR/../toolkit" && pwd)"
# The self-test fixture is capture data, so it stays on the DragonSSD; only needed when the Pi lacks it.
FIXTURE="${ADP_FIXTURE:-/Volumes/DragonSSD/Astrophotography/2026-10-24/north-align}"
REMOTE_ROOT="astrodragonpi-toolkit"
SSH=(ssh -o BatchMode=yes "astronaut@$HOST")

# Clear incoming and prepare
"${SSH[@]}" "rm -rf ~/$REMOTE_ROOT/incoming && mkdir -p ~/$REMOTE_ROOT/incoming/analysis ~/$REMOTE_ROOT/incoming/platform_controller ~/$REMOTE_ROOT/incoming/selftest/north-align"

# rsync analysis (code only: tests and generated outputs stay on the Mac)
rsync -av --exclude 'test_*.py' --exclude '._*' --exclude '__pycache__/' \
  --exclude 'results/' --exclude 'verification/' \
  "$TOOLKIT/stars/2026-10-06/analysis/" \
  "astronaut@$HOST:$REMOTE_ROOT/incoming/analysis/"

# rsync geometry
rsync -av "$TOOLKIT/platform_controller/platform_geometry.json" \
  "astronaut@$HOST:$REMOTE_ROOT/incoming/platform_controller/"

# Fixture if Pi lacks it
if ! "${SSH[@]}" "test -d ~/$REMOTE_ROOT/selftest/north-align"; then
  if [[ ! -d "$FIXTURE" ]]; then
    echo "error: the Pi has no self-test fixture and $FIXTURE is missing (attach the DragonSSD or set ADP_FIXTURE)" >&2
    exit 1
  fi
  echo "Copying fixture to Pi..."
  rsync -av --exclude '._*' \
    "$FIXTURE/" \
    "astronaut@$HOST:$REMOTE_ROOT/incoming/selftest/north-align/"
fi

# Run dragon-sync on Pi
REMOTE_ARGS=""
for arg in "$@"; do
  REMOTE_ARGS="$REMOTE_ARGS $(printf '%q' "$arg")"
done
SELFTEST_ENV=""
if [[ -n "${ADP_SELFTEST:-}" ]]; then
  SELFTEST_ENV="ADP_SELFTEST=$(printf '%q' "$ADP_SELFTEST") "
fi
# A terminal on the Pi only when there is one here (ssh warns otherwise).
if [[ -t 0 ]]; then SSH+=(-t); fi
"${SSH[@]}" "if command -v dragon-sync >/dev/null 2>&1; then ${SELFTEST_ENV}dragon-sync --from ~/$REMOTE_ROOT/incoming/analysis $REMOTE_ARGS; else ${SELFTEST_ENV}~/astrodragonpi/dragon-sync --from ~/$REMOTE_ROOT/incoming/analysis $REMOTE_ARGS; fi"
