#!/usr/bin/env bash
set -euo pipefail

# shellcheck source=lib-host.sh
. "$(dirname "$0")/lib-host.sh"

h=$(dragon_host) || exit 1

mac_epoch=$(date -u +%s)
pi_epoch=$(ssh -o ConnectTimeout=5 -o BatchMode=yes "astronaut@$h" date -u +%s 2>/dev/null || true)

if [[ ! $pi_epoch =~ ^[0-9]+$ ]]; then
  echo "error: could not read the clock from astronaut@$h" >&2
  exit 1
fi

echo "offset_s=$(( pi_epoch - mac_epoch ))"

set +e
out=$(ssh -o ConnectTimeout=5 -o BatchMode=yes "astronaut@$h" "sudo -n /usr/local/bin/dragon-settime $(date -u +%s)" 2>&1)
rc=$?
set -e

printf '%s\n' "$out"
exit "$rc"