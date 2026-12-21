# Change report: harvest P0 ingest (2026-11-30)

Autonomy policy: DEGRADED (loader unreachable; every gate treated as not pre-authorized; unresolved, not a lockdown).

Scope: `sdlc-suite/tools/harvest/ingest.py`, `sdlc-suite/tools/test_harvest_ingest.py`, the `.gitignore` rule
(worktree wf_9cb09886-867-4, build:data), `scripts/test-agent` entry and `sdlc-suite/tools/harvest/README.md`
(worktree wf_9cb09886-867-5, build:backend). Status words: verified = run and exit code read directly;
carried = taken from a build manifest, not re-run in this repair; believed = reasoned only.

## 1. Red then green (P0-AC-31)

Both exit codes captured with `cmd > log 2>&1; echo $?`, no pipe.

| Run | ingest.py | Exit | Result |
|---|---|---|---|
| Red | importable stub, no logic (a docstring only) | 1 | 38 tests, 19 failures + 17 errors = 36 red |
| Green | real ingest.py | 0 | 38 tests, all pass |

Positive-presence assertions that went red against the stub (not import errors):

- I02 (AC-05): `AssertionError: 0 not greater than or equal to 2 : positive: the allowlisted session was ingested`
- I14 (AC-18): `AssertionError: 0 not greater than or equal to 12 : positive: planted commands were ingested`
- I16 (AC-21): `AssertionError: 0 not greater than 0` on `events_written`

Note: a first stub that called `sys.exit(0)` made the suite exit 0 with no output, because the test imports
`ingest` at module level. That run is not evidence and was discarded; the stub above is the red run.
The 17 errors are unit tests calling functions the stub lacks; the 19 failures are the behavioural tests.

## 2. Ablation table (carried from build manifests; one change at a time, each exit 1)

| Ablation | Tests red |
|---|---|
| first-root `match_root` | U02 |
| identity `mask_field` | I12, I14, U07 |
| no-op `_commit_state` | I11, I16, I17, I18, I19 |
| no username rewrite | I06, U03 |
| no rtk unwrap | U03, U05 |
| known-skipped registry bypass | I09 and 8 more |

Not re-run in this repair.

## 3. Baseline and test-agent (S8, NFR-4)

Baseline measured at c04f08a in a clean detached worktree (not the shared tree):
`python scripts/test-agent` exit 1, 15 of 54 checks failed on this Windows machine:
_runner.test.js, test_prototype_pipeline.py, test_guard_test_edits.py, test_proactive_goals.py,
test_triggerd.py, test_install.py, test_vet_copy.py, test_video_pipeline.py, test_project_manager.py,
test_sonnet_link.py, test_watch_video.py, test_test_agent.py, test_agent_contracts.py,
test_autonomy_mirror.py, pi-structure. The three build:backend reported (_runner.test.js,
test_prototype_pipeline.py, test_guard_test_edits.py) are among them, so they predate this change.

With the change applied (ingest.py, test, .gitignore copied into the build:backend tree):
`test-agent -k harvest` exit 0 (test_harvest_ingest.py ok, 19.6 s); `-k every-test-file` exit 0.

NOT achieved: S8's literal check, `python scripts/test-agent` exit 0 for the whole run. It cannot be 0 on
this machine at the baseline, so it is not attributable to this change. A full with-change run was not
repeated (about 40 minutes, wiring suites dominate); the harvest check and the every-test-file check are the ones
this change touches. NFR-4 (passes under test-agent on Linux with an empty HOME) is therefore NOT demonstrated:
test-agent does run each check with an empty HOME and the harvest suite passed under it, but on Windows only.

## 4. Real store, default location (S10, E4, E5, AC-26, AC-27)

Run in the build:backend tree with the copies in place, store at the default `<repo>/.claude/harvest`,
real HOME and three real profiles. Allowlist set with `--allow` to the main checkout root, its `nawi` and
`prototypes` (the tree is a worktree, so the default root would be the worktree, not the checkout whose
sessions are being ingested). Store deleted afterwards (disposable).

| Gate | Result |
|---|---|
| ingest run 1 | exit 0; 730 files scanned, 40 fully ingested, 0 failed, 348665 lines, 1054 events, 0 resets |
| ingest run 2 | exit 0; 0 events written; 68 lines read in 5 live transcript files, named in `new_line_files` |
| `git check-ignore -q .claude/harvest/events.jsonl` | exit 0 |
| `git check-ignore -q .claude/harvest/state.json` | exit 0 |
| `git status --porcelain --untracked-files=all` entries under `.claude/harvest` | 0 |
| `python sdlc-suite/tools/eol_check.py --check` | exit 0 (default roots include `.claude/`, store present) |
| duplicate (session, uuid) pairs in events.jsonl | 0 across 1054 events |
| `redact.py --selftest`, `test_redact.py`, diff of `redact.py` vs HEAD | exit 0, exit 0, exit 0 |

E1 caveat: the earlier build manifest recorded 6 fully ingested files; this run's wider allowlist gives 40.
Both are builder counts. The AC-32 denominator is verifier-owned and was not computed here.

E2 (AC-21 on the real corpus): strict 0 lines on re-run is not demonstrable because the live transcripts grow
between runs; the 5 files that grew are reported explicitly, as the criterion allows. The fixture case I16 passes.

## 5. NFR and measurement results

- E3 / AC-09: all 1054 events (451 tool_call) scanned case-insensitively for the home directory, the OS
  username and the repo root, each in backslash, forward-slash and JSON-escaped spellings, by a script
  independent of redact.py: 0 hits each.
- Redaction on the real run: tier-1 hits 0; denylist file absent in this checkout (tier 1 inert, warned);
  7 fields masked by tier 2 (class hits: abs_home_path 1, high_entropy 6, ticket_id 6).
- Corpus sufficiency (AC-33, proposed): 1 session with tool calls; D1 threshold (>=3) false, classify floor (>=2) false.
- Version pin: 2.1.295..2.1.333 (D-2 default).

## 6. Open decisions

- D-1 (redaction-hit action): option A built, PO choice pending. AC-16 blocked on it.
- D-2 (version pin semantics): closed range built as default. AC-14 blocked on it.
- D-9 (corpus sufficiency, report-only): proposed, not confirmed.
- ADR-0001 H1: outcome appended 2026-11-30, not falsified (2 runs; the weekly-use horizon is still open).

## 7. Accessibility and visual

Not applicable: command-line tool, no UI.

## 8. Seam

The test-agent entry (build:backend tree) points at ingest.py and the test file (build:data tree). Neither tree
holds both. Joined only by a temporary copy for these runs; the merge closes it, and the every-test-file check
is what fails if the join is dropped.
