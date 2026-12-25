#!/usr/bin/env bash
# Run the hardware-free test suites one module per process, several at a time.
# usage: bash tools/test-parallel.sh [pi|toolkit|all] [jobs]      (default: all 4)
set -uo pipefail
what=${1:-all}; jobs=${2:-4}
case $what in pi|toolkit|all) ;; *) echo "usage: test-parallel.sh [pi|toolkit|all] [jobs]" >&2; exit 2;; esac
command -v uv >/dev/null 2>&1 || { echo "error: uv is not on PATH: the tests run through it (https://docs.astral.sh/uv/)" >&2; exit 2; }
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd) || exit 1
OUT=$(mktemp -d "${TMPDIR:-/tmp}/adp-tests.XXXXXX") || exit 1
export OUT PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg
cd "$root" || exit 1
one() {
  local kind=${1%%:*} mod=${1#*:} rc
  if [[ $kind == pi ]]; then
    uv run --offline --no-project --python 3.14 --managed-python --with numpy==2.5.3 --with pillow==12.3.0 \
      python -m unittest "tests.pi.$mod" >"$OUT/pi_$mod.log" 2>&1
  else
    cd toolkit/stars/2026-10-06/analysis && uv run --offline --no-project --with numpy==2.5.3 \
      --with pillow==12.3.0 --with scipy==1.18.1 --with astropy==8.0.1 \
      python -m unittest "$mod" >"$OUT/toolkit_$mod.log" 2>&1
  fi
  rc=$?
  echo "$rc $1" >>"$OUT/rc"
}
export -f one
# The longest modules start first, so the run does not end waiting for one of them.
slow=" test_adp_ekos test_liveview test_adp_mount test_adp_app_indi_monitor "
{
  if [[ $what != toolkit ]]; then
    for mod in $slow; do if [[ -f tests/pi/$mod.py ]]; then echo "pi:$mod"; fi; done
    for f in tests/pi/test_*.py; do
      mod=$(basename "$f" .py)
      if [[ $slow != *" $mod "* ]]; then echo "pi:$mod"; fi
    done
  fi
  if [[ $what != pi ]]; then
    for f in toolkit/stars/2026-10-06/analysis/test_*.py; do echo "toolkit:$(basename "$f" .py)"; done
  fi
} >"$OUT/modules"
xargs -P "$jobs" -I{} bash -c 'one {}' <"$OUT/modules"
touch "$OUT/rc"
# Every module that did not exit 0, also one that was killed before it could write its exit code.
# Exit 5 (Python 3.12+: no test ran at all) stays a failure: an empty module checks nothing.
awk 'FILENAME == ARGV[1] {rc[$2] = $1; next} !($0 in rc) || rc[$0] != 0' "$OUT/rc" "$OUT/modules" >"$OUT/failed"
for kind in pi toolkit; do
  if [[ $what != all && $what != "$kind" ]]; then continue; fi
  # A module that failed without naming a test (it crashed, or never started) counts as one failure.
  crashed=0
  while IFS= read -r name; do
    if [[ $name != "$kind":* ]]; then continue; fi
    grep -qE '^(FAIL|ERROR): ' "$OUT/${kind}_${name#*:}.log" 2>/dev/null || crashed=$((crashed + 1))
  done <"$OUT/failed"
  cat "$OUT/${kind}"_*.log | awk -v k="$kind" -v bad="$crashed" '
    /^Ran [0-9]+ test/ {ran += $2}
    match($0, /skipped=[0-9]+/) {skip += substr($0, RSTART + 8, RLENGTH - 8)}
    /^(FAIL|ERROR): / {bad++}
    END {printf "%s: ran %d, skipped %d, failed %d\n", k, ran, skip, bad}'
done
echo "logs: $OUT"
if [[ -s $OUT/failed ]]; then sed 's/^/FAILED /' "$OUT/failed"; exit 1; fi
