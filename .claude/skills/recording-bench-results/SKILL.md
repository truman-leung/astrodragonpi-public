---
name: recording-bench-results
description: Use when a hardware check on AstroDragonPi has a result, when running bench checks V1-V22 or B1-B30, after an install, or when the user makes a decision future sessions need.
---

# Recording bench results

Add one entry as the last item of `## Bench log` in `HANDOFF.md`, just above `## Other chats / mesh`. Some
entries of 2026-11 and 2026-12-25 stand at the end of the file instead: read both places, write only here.

```
- YYYY-MM-DD HH:MM TZ: **What was tested on which commit: PASS, PARTIAL or FAIL.** Conditions. Measured numbers.
  Cause, or "[INFERENCE]" before anything not measured. **Owed:** what is still untested.
```

- **PARTIAL** when any step of the check was not run. List what was not tried, and separately what was not
  reported; never fill in a step the user did not mention. Ask what a number was measured from.
- Real numbers and exact messages, including failures. No coordinates: a public copy is made from this repo.
- Never rewrite an old entry. Correct it with a bracketed, dated note.
- If the installed version changed, update "Pi state right now" too.
- Whatever the outcome, update the check's status in `BENCH_SESSION.md`, then in every current document that
  repeats it: `git grep -n '\bB27\b' -- README.md docs/PRD.md docs/agents docs/specs/09-webapp-design.md`
  (use the real number), and search for "not yet exercised" near the feature.
- Close finished items in the open list by striking them through with the date.
