# ADR-0001 — Harvest P0 ingest: one local script, an append-only event file, a single atomic cursor

**Status:** proposed (2026-11-30). Not accepted until the PO settles the open
decisions in the P0 plan (D-1 hit policy, version-pin semantics). Supersede, never
edit.

## Context

The knowledge-harvest plan (`docs/plans/knowledge-harvest-2026-11-30.md`) needs
Claude Code transcripts from several local profiles turned into normalised,
redacted events that later detectors (P1-P5) read. Constraints at decision time:

- Known constraint: transcripts are untrusted input, and some profiles hold content
  from projects outside the agreed allowlist. Those records must be discarded before
  redaction, normalisation or storage (agreed decision 7.1).
- Known constraint: stdlib only, no network, no model (P0-AC-28). `redact.py` is
  reused unchanged (P0-AC-30).
- Known constraint: one live transcript is being appended while ingest runs.
- Measured 2026-11-30: 682 transcript files across 3 profiles, 577 of them under
  `<session>/subagents/`; 28 distinct `version` values (2.1.295 to 2.1.333); 29
  top-level record types, 15 of them absent from the requirements' known-skipped
  list; usage repeated on 97.8% of follow-up records that share a `message.id`;
  38 user records carrying two `tool_result` blocks.
- There is no consumer of the event schema yet. P1 is the first.

## Decision

1. A single stdlib script, `sdlc-suite/tools/harvest/ingest.py`, with masking code
   inside it (not in `redact.py`, not in a sibling module).
2. Store: `.claude/harvest/` (gitignored) holding `events.jsonl` (append-only,
   one LF-terminated JSON object per event), `state.json` (all cursors in one file,
   replaced atomically), `salt` (local HMAC key for opaque labels), `ingest.lock`.
3. Exactly-once is achieved by a commit protocol, not by a dedupe index: per file,
   append events and fsync, then atomically replace `state.json`, which records the
   committed `events.jsonl` size. On start, a longer `events.jsonl` is truncated
   back to that size. A dedupe scan runs only when a file is detected as truncated
   or replaced.
4. Out-of-allowlist records are classified from `type` and `cwd` alone and
   discarded; they never reach normalisation or masking.
5. Format drift fails loudly per file (record-type registry, content-block registry,
   required-field check, closed version range). Other files still commit.
6. Event schema changes are handled by rebuilding the store: `state.json` carries a
   `schema` integer, and a mismatch exits 2 with a rebuild instruction. Rebuild cost
   on the 2026-11-30 corpus is believed to be minutes. That cost is the NFR, and
   it has not been measured yet.

## Alternatives considered

- **SQLite store** (stdlib `sqlite3`): transactional exactly-once for free and
  indexed dedupe. Rejected for P0. Detectors and humans grep JSONL, `eol_check`
  and byte-level canary searches work on plain files, and a binary DB can't be
  covered by the P0-AC-05/18 byte searches in its raw, JSON-escaped and lowercased
  forms without decoding pages. Worth revisiting if P1 needs indexed queries.
- **One cursor file per transcript**: makes atomicity per file trivial but
  multiplies 682 files of state and spreads the "no raw path" surface. Rejected.
  A single atomically replaced file is simpler to audit.
- **Dedupe by scanning `events.jsonl` every run**: correct, but it reads the
  whole store on every no-change re-run. Rejected in favour of the size-watermark
  commit protocol. The dedupe scan is kept only for the rare truncate or replace case.
- **Masking in `redact.py`**: forbidden by P0-AC-30.

## Consequences

- Easier: exactly-once without an index; a no-change re-run stats files and reads
  a 4 KiB head per file; the store is disposable and rebuildable.
- Harder: every Claude Code update past the pinned version makes ingest exit 1
  until the pin is bumped (deliberate, per the plan's "fail loudly" rule).
- Forecloses for now: storing any free text. P1's D3 (inline-script shape hash) and
  D4 (error signature) have no field in the P0 schema. They need a schema change
  plus a store rebuild.

## Hypotheses to track (outcome to be recorded here, dated)

- H1: The size-watermark protocol never produces a duplicate `(session, uuid)` on
  the real corpus across repeated runs, including runs during a live session.
  Falsified by any duplicate found by the P0-AC-22 scan on the real store.
- H2: A closed version range costs fewer than one bump per week of normal use.
  Falsified if bumps are needed more often than weekly.
- H3: The P0 schema is enough for P1's D1, D2 and D5 without change. D3 and D4 are
  already known not to be covered.
- H1 outcome, 2026-11-30: not falsified. On the real corpus (3 profiles, 730 files scanned, 40 allowlisted files fully ingested, 0 failed) two consecutive runs produced 1054 events with 0 duplicate (session, uuid) pairs. The second run read 68 lines in 5 live transcript files, including this session's own, and wrote 0 events. Conditions: allowlist set with --allow to the main checkout root, <root>/nawi and <root>/prototypes; default store; 2 runs only, so the weekly-live-use horizon of H1 is still open.

**Superseded 2026-11-30 by ADR-0002** (`ADR-0002-harvest-p0p1-pipeline.md`): P0+P1 pipeline, module split, mask-then-verify redaction, parent-session identity. This record is otherwise unchanged.
