# shellcheck shell=bash
# Sourced by the mac/ helpers. Defines dragon_host, which prints the reachable Pi host.
# Returns 1 (with a message on stderr) when no Pi can be reached.

dragon_host() {
  if [[ -n ${ADP_HOST:-} ]]; then
    printf '%s\n' "$ADP_HOST"
    return 0
  fi

  local h
  for h in astrodragonpi.local astroarch.local 10.42.0.1; do
    if ssh -o ConnectTimeout=3 -o BatchMode=yes -o StrictHostKeyChecking=accept-new "astronaut@$h" true 2>/dev/null; then
      printf '%s\n' "$h"
      return 0
    fi
  done

  printf '%s\n' "cannot reach the Pi as astronaut@astrodragonpi.local, astronaut@astroarch.local or astronaut@10.42.0.1 (join the Pi hotspot or set ADP_HOST)" >&2
  return 1
}