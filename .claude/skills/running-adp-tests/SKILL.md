---
name: running-adp-tests
description: Use when running or choosing tests for AstroDragonPi, when a suite is slow, when tests are skipped, or before claiming a change under pi/, mac/, tests/ or toolkit/ works.
---

# Running ADP tests

| Changed | Run |
|---|---|
| any bash | `bash -n` and shellcheck (`docs/agents/commands.md`) |
| `pi/`, `mac/`, `tests/pi/` | `bash tools/test-parallel.sh pi` |
| `toolkit/` | `bash tools/test-parallel.sh toolkit` |
| `pi/app/` | also `uv run --with playwright python3 tests/webapp_ui/test_ui_e2e.py`; no Python test runs `app.js` |
| docs, skills, this guide | `python3 tools/check_agent_docs.py` |

`tools/test-parallel.sh` runs each test module in its own process, 4 at a time (second argument
changes that), and prints totals plus every failing module. Logs go to a temp folder it names.

Read the totals, not only the exit code:

- `pi` and `toolkit`: 1 skipped each on the Mac. Over 100 skipped means the numpy or pillow pin is missing
  and the live-view and preview tests never ran, even though the suite says OK.
- UI: `N/N checks passed`. It needs the Playwright WebKit build that `test_ui_e2e.py` names.
- For the last recorded totals, search `HANDOFF.md` for `test-parallel`, newest last. A lower total means
  tests were lost.

A failure that appears only in parallel is a timing clash. Rerun that module alone before calling it a
regression:

```bash
PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-project --python 3.14 --managed-python --with numpy==2.5.3 --with pillow==12.3.0 python -m unittest tests.pi.<module>
```

Green tests prove logic, not hardware. To find the bench check for a change, search the headings of
`BENCH_SESSION.md` (`grep -n '^###' BENCH_SESSION.md`) and `README.md` §5 for V checks. Known gaps are in
`docs/agents/testing.md`.
