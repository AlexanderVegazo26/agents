# ADR-0002 — Harvest P0+P1: split stdlib modules, mask-then-verify redaction, parent-session identity, shape-only clusters

**Status:** accepted for build (2026-11-30), under standing authorization
`decide.architectureDirectionChange` (unattended sdlc-feature run
20261130T231020Z-sdlc-feature-3082). Supersedes ADR-0001, which was proposed and
never shipped (its code lives only in the stopped run's worktrees). Supersede,
never edit.

## Context

Requirements KH-IN-01..25, KH-RD-01..06, KH-ST-01..03, KH-DT-01..14, KH-RC-01..05,
KH-RP-01..06 (plan: `.claude/runs/20261130T231020Z-sdlc-feature-3082/handoff/plan.md`).
Measured 2026-11-30 on this machine, types and counts only:

- 3 profiles, 755 `*.jsonl` under `<profile>/projects/` (251 / 178 / 326), 2.09 GB,
  353,267 lines; raw `json.loads` of every line 13.5 s; largest file 66 MB; 0 symlinks;
  0 unparseable lines.
- Path shapes: 105 `<proj>/<session>.jsonl`, 579 `<proj>/<session>/subagents/agent-*.jsonl`,
  67 `.../subagents/workflows/<id>/agent-*.jsonl`, 4 `.../subagents/workflows/<id>/journal.jsonl`
  (journal record types `started`, `result`, `launched` only).
- 28 record types outside journals: `user`, `assistant` carry conversation; 23 others
  (list in the plan) do not. Every `user`/`assistant` record carries `cwd`; 22 of the 23
  others never do.
- 28 `version` values, 2.1.295..2.1.333.
- Content blocks: assistant `tool_use`, `thinking`, `text`, `server_tool_use`,
  `advisor_tool_result`; user `tool_result`, `text`, plain string. Inside `tool_result`:
  `text`, `image`, `tool_reference`, or a plain string.
- 43,350 message ids, 31,976 repeated on >1 record; repeats carry identical usage 42,345
  times and differing usage 914 times.
- No structured exit code; 1,116 of 1,504 Bash/PowerShell error results start with
  `Exit code N`.
- `sessionId` of every subagent record equals its parent session directory; record
  uuids are unique corpus-wide (0 duplicates in 139,386).
- **Allowlisted corpus: 59 files, 1 parent session, 1,937 records, all dated
  2026-11-30. 0 allowlisted records before the 2026-11-30T00:00Z contamination cutoff.**
  The earliest retained record of any project is 2026-10-14.

## Decision

1. Seven stdlib modules under `sdlc-suite/tools/harvest/`, with one-way dependencies:
   `hv_registry` (declarations) <- `hv_schema` (shapes, validator) <- `hv_normalise`
   <- `hv_scrub` (wraps `redact.py` read-only) <- `hv_store` <- `ingest.py`;
   `detect.py` depends only on `hv_schema`/`hv_store`. `audit.py` and `recall.py` are
   measurement oracles that no detector imports.
2. The privacy line is per record. A record's `type` is classified before anything
   else. Only `user`/`assistant` records are read past `type`, and only when their
   `cwd` matches the allowlist. `cwd` itself is never stored, only the project label.
3. Redaction: tier-1 denylist runs on the raw source text of each event, and a hit
   withholds the whole event, counted by entry index. Tier-2 masks every match of
   `redact.CLASSES` in stored derived strings with `<redacted:CLASS>`, then
   `redact.redact()` must return `published`, or the field is nulled. `redact.py` is
   not modified.
4. Identity: `session` is always the parent session id, so sidechains fold into it.
   Event `uuid` = record uuid + `#` + block index. High-entropy identifiers
   (`tool_use_id`, `message.id`, `agentId`) are stored only as 12-hex SHA-256 prefixes.
   Profile and file labels are HMAC-SHA256 under a local salt.
5. Store: plain JSONL plus one atomic `state.json`, keyed by file pseudonym, so it
   holds no paths. The ADR-0001 size-watermark commit protocol is kept (its H1 was
   not falsified). Reset (truncate or replace) rewrites the events without that file's
   events.
6. Event schema 1 includes the D3 shape hash and the D4 error signature, closing
   ADR-0001's H3 gap.
7. Usage is stored raw on each event and deduplicated in exactly one function,
   `hv_schema.request_usage()`: max per field per (session, request).

## Alternatives considered

- **Keep ADR-0001's single `ingest.py`.** Rejected. P1 adds detectors, a validator and
  two oracles that need the same shapes and registry, and copying them across files
  is how they drift. The oracles must stay independent, so they get their own files.
- **Drop the field or event on any tier-2 hit (no masking).** Rejected. Measured on
  the prior run: `ticket_id` and `high_entropy` fire on ordinary tool output (6 + 6 of
  1,054 events), so dropping would bias the corpus against exactly the commands that
  mention versions or hashes. Masking and then verifying with `redact()` keeps
  KH-RD-02's 100% `published` measurable.
- **Change `redact.py` to add masking.** Rejected: gated by
  `act.sharedComponentModification`, which is not pre-authorized, and not needed.
- **SQLite store.** Rejected again, for ADR-0001's reasons. Byte-level canary scans
  and `eol_check` need plain files.
- **Session = sidechain's own id.** Rejected. The floors count human sessions
  (Assumption #2), and the transcript already records the parent id on every
  sidechain record.

## Consequences

- Easier: every "declared in one place" requirement has one module; the validator
  (`hv_schema.py` CLI) is reusable by P2+.
- Harder: seven files for a cheaper builder to keep consistent; a registry bump each
  time Claude Code passes 2.1.333.
- Forecloses: storing any prose. P2's D6 (user corrections) needs a D-b decision and a
  schema bump.
- **Known now:** with 1 allowlisted parent session in the retained corpus, every
  detector floor makes 0 real clusters certain, and the uncontaminated recall split is
  empty. The P1 recall gate will report `not-evaluable`. Because MEMORY.md names the
  traps and loads into every session here, no future session can be uncontaminated
  for these five traps. The recall test as specified cannot falsify the plan's H1 on
  this machine (plan Open decision OD-1).

## Hypotheses to track (outcome to be appended here, dated)

- H-A: Literal and path normalisation makes D1/D3 recur across >=3 parent sessions once
  >=10 allowlisted parent sessions exist. Falsified if, at >=10 sessions, D1 and D3
  both emit 0 clusters while a human finds a repeated command in >=3 sessions.
- H-B (carries ADR-0001 H2): the closed version range needs a bump at most weekly.
- H-C (carries ADR-0001 H1): the watermark protocol produces 0 duplicate
  (session, uuid) pairs across live runs.
- H-D: masking plus `redact()` verification never leaves a non-published derived
  string. Falsified by any `not_published` count > 0 from
  `hv_schema.py --redact-sweep` on the real store.

### Outcomes (appended 2026-11-30 by the build; measured on this machine, real store)

- H-A: not testable. The allowlisted corpus is a single parent session (the build's own),
  so every detector floor guarantees 0 real clusters. The fixtures show D1/D3 emit when
  the floors are met. Re-test at >=10 allowlisted parent sessions.
- H-B: not testable from one point in time. The census found no version above the
  declared upper bound (2.1.333); the range needed no bump.
- H-C: 0 duplicate (session, uuid) pairs across two consecutive real runs (the second run
  read only the lines appended to two live files). One data point, not a trend.
- H-D: held on the first real run: every derived string was `published` (masked: one
  high_entropy and one ticket_id match; 0 unmaskable). Re-check on every run.
