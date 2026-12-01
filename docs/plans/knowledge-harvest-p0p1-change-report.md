# Knowledge harvest P0 (ingest) + P1 (detectors D1-D5): change report

Build of `.claude/runs/20261130T231020Z-sdlc-feature-3082/handoff/plan.md`. Measured on this machine on
2026-11-30. Profiles and files appear by pseudonym only. Nothing was committed or pushed.

**Read this first.**

- The real corpus yields **0 clusters** and the recall gate is **not-evaluable**. That is the plan's
  stated expectation (plan 2.3), not a defect: the allowlisted corpus is one parent session, the build's
  own, dated 2026-11-30, after the cutoff, so the uncontaminated split is empty. The detectors are proven
  on synthetic fixtures only. **H1 is not tested by this build** (OD-1).
- The tier-1 denylist file is absent on this machine, so tier 1 was **inert** on the real run (stderr says
  so). Tier-1 behaviour is proven on fixtures only, not on real data (KH-RD-04 real side).
- The work was done in an isolated worktree on branch `worktree-wf_f7be5f27-e7c-30`, not on
  `feat/knowledge-harvest` (that branch is checked out in another worktree). HEAD is unchanged
  (`743fac7c...`); nothing is committed (KH-RP-06 as far as it can be checked from here).
- One mutant is equivalent (M05a, section C); that is a finding about redundant guards, not about a test.

## A. Autonomy and gates

- Standing authorization used by this build: none needed (`decide.architectureDirectionChange` was used by
  the planner for ADR-0002).
- Gates hit: none. `redact.py` is unmodified, so `act.sharedComponentModification` was not touched;
  nothing is transmitted (`act.externalDataSend`), enforced statically by `test_harvest_static.py` S1.
- No BLOCKED entries.

## B. Baseline versus after (KH-RP-02)

Baseline: a detached worktree at `743fac7c...`, `python scripts/test-agent`, exit 1, 55 checks, 40 pass,
15 fail. After: the change, same machine, exit 1, 61 checks, 46 pass, the **same 15 fail**. Regressions: 0.
New passes: the six harvest suites.

Failing at both (pre-existing, not touched): `_runner.test.js`, `test_prototype_pipeline.py`,
`test_guard_test_edits.py`, `test_proactive_goals.py`, `test_triggerd.py`, `test_install.py`,
`test_vet_copy.py`, `test_video_pipeline.py`, `test_project_manager.py`, `test_sonnet_link.py`,
`test_watch_video.py`, `test_test_agent.py`, `test_agent_contracts.py`, `test_autonomy_mirror.py`,
`pi-structure`.

`python scripts/test-agent -k harvest` exit 0 (six suites, 0.4 s to 13 s each, NFR-4 met);
`python scripts/test-agent -k every-test-file-is-run` exit 0. Both ran under test-agent's fresh HOME
(KH-RP-03). `definitions-lf` (eol_check over `.claude/`, store present) passed in the after run.

## C. Red before green (KH-DT-11)

One single-fault mutant at a time against a copy of `redact.py` plus `harvest/`
(`HARVEST_SRC=<copy>`), exit code read from the process, not a pipe. Every red was an assertion failure
(no import or syntax error in any log). The first failing assertion is shown; all went green (exit 0)
against the real code.

| Mutant | Suite | Red exit | Failures | First failing assertion |
|---|---|---|---|---|
| M01 D1 counts occurrences, not sessions | detect | 1 | 2 | `2 != 1` |
| M02 D2 drops the results-differ condition | detect | 1 | 1 | constant-result negative: clusters `!= []` |
| M03 D3 hashes the raw body | normalise | 1 | 1 | shape of literal variants differs |
| M04 D4 groups by error only | detect | 1 | 2 | different-fix negative: clusters `!= []` |
| M05b D5 drops the no-missing-session guard | detect | 1 | 1 | all-present rule: clusters `!= []` |
| M05a D5 drops `rate < 1` | detect | **0** | 0 | **equivalent mutant**: `emit` also returns when no session is missing, which is the same condition. Nothing to detect. |
| M06a allowlist without the `/` boundary | normalise | 1 | 1 | `'repo' is not None` |
| M06b same mutant | ingest | 1 | 1 | sibling-prefix canary found in events |
| M07a scrub returns its input | normalise | 1 | 2 | `'abs_home_path' not found in {}` |
| M07b same mutant | leak | 1 | 1 | planted values survived |
| M08 cursor consumes a partial line | ingest | 1 | 1 | `1 != 0` (file failed instead of waiting) |
| M09 state commit is a no-op | ingest | 1 | 8 | tuples differ (rerun re-reads) |
| M10 cwd check bypassed | ingest | 1 | 2 | `3 != 2` |
| M11 usage summed per event | ingest | 1 | 1 | tokens 3x the one-request value |
| M12 tier-1 record check disabled | ingest | 1 | 1 | `{#1: 1} != {#1: 2}` |
| M13 version range not enforced | ingest | 1 | 1 | `0 != 1` (no failure raised) |
| M14 floor lowered to one session | detect | 1 | 3 | clusters `!= []` |
| M15 est_tokens per event | detect | 1 | 1 | `3490 != 1170` |
| M16 recall reports not-evaluable as pass | recall | 1 | 2 | `'pass' != 'not-evaluable'` |
| M17 detect imports the oracle | static | 1 | 1 | `detect imports an oracle` |

Two mutants first survived (M06b, M12): the ingest suite had no sibling-prefix fixture, and the derived
field scrub masked the missing record-level tier-1 check. Both gaps were closed with new fixtures
(`test_i03_sibling_directory...`, the quoted-literal case in `test_i23...`) and re-run red.

## D. Census and version range (plan 6.1)

Over the real corpus (types, versions and counts printed only): 774 non-journal `*.jsonl` files, 0
unparseable lines; 25 record types, all already declared; 28 versions from 2.1.295 to 2.1.333, none above
the declared upper bound; block types all declared (no unknown block). **No change to
`SUPPORTED_VERSIONS`** (`2.1.295` to `2.1.333`). Note for the reviewer: `api-request-blob` (declared skip)
carries a `message` key on tens of thousands of records. It is skipped before any other key is read, so
it cannot leak, but a rule that "skip types carry no `message`" would not hold for it.

## E. Real-run numbers

Run 1 (first full ingest, store in the worktree's `.claude/harvest/` via `--store`; the default would
write into the main checkout, whose `.gitignore` lacks the rule until this merges):

| Measure | Value |
|---|---|
| Profiles read (pseudonym: files) | pf8eb36ae: 251, p7c9e381d: 201, pbd19195e: 326 |
| files_scanned / allowlisted / ingested / failed / skipped_nontranscript | 778 / 82 / 82 / **0** / 4 |
| files_skipped_symlink | 0 |
| lines_read / events_written / records_outside_allowlist | 354,443 / 1,895 / 137,644 |
| versions_seen | 2.1.333: 2,314 |
| masked | high_entropy 1, ticket_id 1 |
| withheld (tier 1 / tier 2 unmaskable) | none / none |
| duration | 17.7 s (NFR-1 target 240 s) |

- **KH-IN-05 / 07 (independent oracle, `audit.py`, imports no harvest code):** allowlisted transcripts 82
  (equals `files_ingested` 82), parent sessions 1, pairs 1, `events_outside_pairs` **0** over 1,895 events;
  re-run over the later 1,900 events, still 0. The denominator is computed at run time (the plan's
  figure of 59 files has grown because this build's own agents write transcripts into the allowlist).
- **KH-IN-25 (run 2, immediately after):** `lines_read` 39 = the sum over the two files that grew (28 and
  11 lines, named by pseudonym `f2b257c1dfe3c` and `fb46daab34fec`); all other files read 0 lines;
  `events_written` 5; duplicates 0; duration 0.8 s (NFR-2 target 10 s).
- **KH-IN-12 / KH-RD-02 / KH-IN-20 (validator over the whole store, `--redact-sweep`):** exit 0, 1,900 events,
  violations `{}`, duplicates 0, CR lines 0, `published` 5,131 of 5,131 derived strings.
- **KH-DT-01 / 03 / 04 / 14 (detectors):** `detect.py` and `detect.py --before 2026-11-30T00:00:00Z` both
  exit 0, 0 clusters (the output files exist and are empty); validator with `--clusters` exit 0; two runs
  give the same SHA-256 (empty-file hash). `detect.py` 0.08 s (NFR-3 target 60 s).
- **KH-ST-01:** `git check-ignore` exit 0 for `events.jsonl`, `clusters.jsonl`, `state.json`, `salt`,
  `last-run.json`, `detect-last-run.json`, `clusters.before-20261130T000000Z.jsonl` and `ingest.lock`
  (touched, then deleted); `git status --porcelain --untracked-files=all` shows 0 entries under
  `.claude/harvest/`.
- **KH-ST-02:** `eol_check.py --check` exit 0 with the store present.
- **KH-RD-05:** `git diff --exit-code --quiet -- sdlc-suite/tools/redact.py` exit 0; `redact.py --selftest`
  exit 0; `test_redact.py` exit 0.
- **KH-RP-04:** `generate_trees.py --check` exit 0, no generated tree touched.
- **KH-RP-05:** no `harvest/candidates` directory; no skill, hook, command or artifact added.
- **KH-RP-06:** HEAD `743fac7c34ebba109dac21d710dd03ccc3856268`, unchanged; nothing committed or pushed.
- **KH-RP-03:** `test_harvest_static.py` S2 passes over the sources, tests, README and this report's
  siblings: no absolute home path, no OS username, no email address.
- **NFR-5:** 1,508,279 bytes / 1,895 events = about 796 bytes per event (target 1,024). **NFR-6:** the
  validator reports no field-bound violation. **NFR-8:** line iteration only, no transcript is read whole;
  peak memory not measured (not gated).

## F. NFR summary

NFR-1 17.7 s, NFR-2 0.8 s, NFR-3 0.08 s, NFR-4 max 13 s per suite, NFR-5 796 B, NFR-6 0 violations,
NFR-7 0 events outside the allowlist / 0 planted values (fixtures) / 100% published, NFR-8 by inspection.

## R. Recall (KH-RC-01..05)

Output of `python sdlc-suite/tools/harvest/recall.py` (the queries are written out; hit counts are over
the raw allowlisted transcripts through `audit.py`'s discovery; no matched text is printed).

Gate (PROPOSED, NOT CONFIRMED): pass = at least 3 in-corpus traps found as clusters; fail = at least 3 in
corpus but fewer than 3 found; not-evaluable = fewer than 3 in corpus.

Queries (case-insensitive; on: c = command, r = result, ps = PowerShell calls only):

- T1 CRLF breaks agent registration (c, r): `\bcrlf\b|\\r\\n|dos2unix|unix2dos|core\.autocrlf|eol_check\.py|agent type not found`
- T2 heredoc/sed/Edit collapse backslashes (c, r): `chr\(92\)|invalid escape sequence|bad escape|backslash(?:es)? (?:were |was |got |get )?(?:collapsed|stripped|lost|eaten|doubled)`
- T3 PowerShell 5.1 wraps native stderr (ps): `NativeCommandError|RemoteException|\$ErrorActionPreference`
- T4 `node --check` exits 0 on ESM (c): `\bnode(?:\.exe)?\s+(?:--check|-c)\b`
- T5 `ffmpeg -n` exits 0 (c): `\bffmpeg(?:\.exe)?\b[^|;&\n]*\s-n\b`

**(a) All allowlisted records** (labelled contaminated: after 2026-11-30T00:00Z the plan and memory text
naming the traps were in context, Assumption #8). Corpus: 1 allowlisted parent session, 82 files, 1,900
events, 2026-11-30T20:38:21Z to 2026-12-01T00:04:45Z.

| Trap | State | Presence hits | Clusters |
|---|---|---|---|
| T1 CRLF | in-corpus-not-clustered | 74 | none |
| T2 backslash collapse | in-corpus-not-clustered | 5 | none |
| T3 PowerShell stderr | not-in-corpus | 0 | none |
| T4 node --check | not-in-corpus | 0 | none |
| T5 ffmpeg -n | not-in-corpus | 0 | none |

Evidence pointers (first 2 per trap; `session:uuid#block`): T1 `fcc4e08e-d46d-4989-83c3-db4663c67377:004a007f-b628-4fe5-85e0-edaf216e8530#0`,
`fcc4e08e-d46d-4989-83c3-db4663c67377:007c7481-46f6-4274-9f3b-15d2c4f4cc8c#0`; T2
`fcc4e08e-d46d-4989-83c3-db4663c67377:30ec2bf0-cab7-4967-ac2b-8f7a4e48f57b#0`,
`fcc4e08e-d46d-4989-83c3-db4663c67377:9b8205e0-d656-47b4-842a-29bc0d08da7b#0`; T3 to T5 none.
Traps in corpus 2; found as clusters 0. **Gate: not-evaluable.**

**(b) Records before 2026-11-30T00:00Z (uncontaminated):** 0 parent sessions, 0 files, 0 events; all five
traps not-in-corpus; **Gate: not-evaluable.**

Traps found: 0 of 5. Nothing in P0/P1 triggers model spend. No detector code or threshold changed after
the first real recall run, so there is one run to report. Configured D5 rules were not used.

## G. Open decisions still open

OD-1 (the recall test cannot falsify H1 on this corpus; recommendation (a) prospective recall), OD-2 (D5
defaults 0.75 and 4 sessions, proposed), OD-3 (the recall gate and the D-c fallback, proposed), OD-4
(`err_sig` keeps up to 160 masked characters; default left as built), OD-5 (not triggered: the census found
no unknown block type and no new record type).

## H. Accessibility and visual

Not applicable: command-line tools, no UI.

## I. HEAD check (KH-RP-06)

`git rev-parse HEAD` = `743fac7c34ebba109dac21d710dd03ccc3856268`, the value at the start. Nothing was
committed and nothing was pushed. Working-tree changes: `.gitignore`, `scripts/test-agent`, the harvest
sources and README, six test files, this report and the ADR-0002 copy with outcomes.

## Late checks and one defect found against the plan (escalated, not patched)

- **Real-identifier scan of the real store** (counts only, scanner imports no harvest code): needles were
  the OS username, the home directory name, every profile directory name and the home path in backslash,
  forward-slash, JSON-escaped, upper and lower forms. Scanned every file under `.claude/harvest/` plus the
  captured run 1, run 2, detect, recall and validator outputs: **0 files with a hit**.
- **Over-masking by identity tokens (defect in plan 6.3, not fixed here).** The plan adds the basename of
  every profile root as an identity token. The first default root is the config directory, whose basename
  begins with a dot, so that token is masked as an unbounded substring. Reproduced on a synthetic
  normaliser: an edit of `<repo>/<config-dir>/memory/x.md` gets `path_class` `repo/*/*.md` instead of a
  path class naming the directory, and a relative path under that directory is labelled `<path:home:...>`.
  This weakens D5 grouping and D1 recurrence for config-directory paths. The real store holds 91 events whose
  `normalized_cmd` carries `path:home`, 2 `path_class` values `home/*/*.md` and 36 `args_shape` values; some
  of those are legitimate home paths, so the exact share affected cannot be separated without values. No
  privacy impact (it over-masks). Escalated in `planGaps`; the plan must say whether profile-root basenames
  that are ordinary path segments are excluded.
- **Baseline text comparison.** The failure logs of the 15 pre-existing failures were compared between the
  baseline worktree and this tree after normalising paths and temp-dir names: 13 are identical; 2
  (`_runner.test.js`, `test_project_manager.py`) differ only in random temp-dir names and absolute paths.
  The baseline worktree was removed.
- **More single-fault mutants** (privacy tests that had only ever been green): M18 prose stored, red (1
  failure, `test_i12`); M19 selftest gate skipped, red (`0 != 3`, `test_i17`); M20 session shape accepts
  anything, red (`{} != {'session': 2}`, `test_i18`); M21 all symlink guards removed, red (`test_i20`). M21
  needed three changes: the symlink, realpath and walk guards are layered, so no single-fault mutant of
  them is detectable; that is defence in depth, not a gap. The same holds for the two layers that check
  the session shape (M20 needed the shared declaration).
- **Secure-coding pass on the diff** (baseline, not a security review): untrusted input is parsed with json
  only, nothing is executed, evaluated or sent anywhere (static test); every store path is a constant; no
  transcript value becomes a path; pseudonyms are HMAC outputs with an `os.urandom` salt; stderr never
  carries a transcript value. Residual, for `security-engineer`: the string-literal mask regex in
  `hv_normalise.py` has a lazy triple-quote branch that could be quadratic on an adversarial 256 KiB script
  body with many unterminated triple quotes (not exercised; bounded by the body cap); and `err_sig` can
  still carry up to 160 masked characters of client wording (OD-4).
- Not run: nothing on Linux or in CI; the real run used a store in the worktree, not the default store.

## Deviations and additions the reviewer should look at

- A closed reason code `unreadable` (OSError opening a file) and a `partial` field in the per-file state
  were added to the plan's lists; both are internal to the store.
- The validator key for CR line endings is built from fragments in `hv_schema.py` so the S3 check that
  keeps trap vocabulary out of the schema module stays mechanical.
- The plan says `scrub` returns `(value, masked)`; it returns `(value, masked, withheld)` so the caller can
  count tier-1 versus tier-2 withholdings by name.
- `ADR-0002` exists only in the main checkout (untracked there); it is copied into this worktree with the
  dated outcomes appended, so the diff carries it.
