---
name: verify
description: Check a change in this repository - regenerate the trees, run the checks it can break, and see the edited agent, skill or workflow actually behave. Use after editing anything in sdlc-suite, the ports, plugins or tools, before saying it is done, and when asked to "verify" or "does it work?".
---

# Verify a change

The checks prove the files are consistent, not that an agent behaves. Do both.

## 1. Regenerate and check consistency

```bash
python sdlc-suite/tools/generate_trees.py          # after any change in sdlc-suite/
python sdlc-suite/tools/eol_check.py --check       # CRLF silently unregisters an agent
python scripts/test-agent --list                   # the check names
python scripts/test-agent -k <name>                # the ones your change can break
```

A workflow change is made three times (`sdlc-suite/workflows`, `commandcode-suite/workflows`, `.kimi-code/workflows`): run
`wiring-sdlc-suite`, `wiring-claude`, `_runner.test.js` and `kimi-structure`.

## 2. See it behave

Write down in one line what should be different.

- **An agent or skill:** definitions are read on each invocation, so invoke it on a small real task, once with a request
  that should trigger it and once with one that should not. `node sdlc-suite/evals/routing.test.js --live --case <id>`
  checks routing for real, but spends the user's usage: ask first.
- **A workflow:** run it on a throwaway repository, never on a real one.
- **A tool or hook:** run it on a deliberately broken input and see it fail. A gate that cannot fail is worse than none.

## 3. Run everything

```bash
python scripts/test-agent      # .test-report/summary.md lists each failure with its rerun command
```

It takes more than 10 minutes on 2 cores: the last checks run alone. It is slow, not stuck, and each check has its own
timeout.

## Report

Say what you saw work and how, what failed and whether it already failed on the default branch, and what you
could not verify and why. A skipped check is not a pass. If a step here was missing or wrong, fix this skill in
the same change.
