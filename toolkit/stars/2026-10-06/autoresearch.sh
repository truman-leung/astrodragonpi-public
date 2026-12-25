#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
export MPLBACKEND=Agg
export PYTHONDONTWRITEBYTECODE=1
# Pinned cached dependencies: no live network during a benchmark run.
uv run --offline --with numpy==2.5.3 --with scipy==1.18.1 --with astropy==8.0.1 --with matplotlib==3.11.2 \
  python analysis/vega_tracking.py --root . --output analysis/results
uv run --offline --with numpy==2.5.3 python analysis/verify_vega.py
uv run --offline --with numpy==2.5.3 python analysis/vega_metrics.py
