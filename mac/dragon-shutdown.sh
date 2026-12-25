#!/usr/bin/env bash
set -euo pipefail

# shellcheck source=lib-host.sh
. "$(dirname "$0")/lib-host.sh"

h=$(dragon_host) || exit 1

# The Pi powers off mid-session, so ssh ends with 255 or a broken pipe; judge by the output.
set +e
out=$(ssh -o ConnectTimeout=5 -o BatchMode=yes "astronaut@$h" "sudo -n /usr/local/bin/dragon-shutdown" 2>&1)
rc=$?
set -e

printf '%s\n' "$out"

if [[ $out == *"Powering off"* ]]; then
  exit 0
fi

exit "$rc"