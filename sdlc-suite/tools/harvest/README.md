# Knowledge harvest: ingest and detectors

A local, stdlib-only pipeline that reads Claude Code transcripts, keeps only the
records that belong to this repository, normalises them to shape-only events, and
finds recurring patterns (candidates for a skill or a script) with deterministic
detectors. No model is called. Nothing leaves the machine: the sources import no
network module and execute nothing that comes from a transcript.

This is the P0/P1 slice. It proposes nothing and writes no skill, hook, command or
artifact.

## What it reads

For each profile root, every `*.jsonl` under `<profile>/projects/`, recursively,
including `<session>/subagents/**` sidechain files. Default profile roots are
`~/.claude` and every directory under `~/.claude-swap-backup/sessions/`. Override
with `--profile-root` (repeatable; it replaces the default set).

A `*.jsonl` that is not a session transcript is recognised by a declared rule in
`hv_registry.py` (`NONTRANSCRIPT_RULES`, today the workflow journal), counted, and
never opened. A file that matches neither a rule nor a transcript shape fails
loudly.

## The privacy line

A record is kept only if its own `cwd` equals an allowlist entry or sits below one.
Default allowlist: the repository root (resolved at runtime; in a git worktree it
is the main checkout, read from the `.git` file), plus `<root>/nawi` and
`<root>/prototypes`. Override with `--allow PATH[=LABEL]`. `cwd` is compared after
resolving `.` and `..`, unifying separators and, on Windows, folding case. The
event's `project` is the label of the most specific entry that matched.

The check is per record, at the adapter, and it comes before any other key of the
record is read (`ingest.py`, `process_record`). An event-bearing record with no
`cwd` is outside. `audit.py` re-implements the line independently and is the oracle
for the coverage and privacy numbers.

Profile directory names can hold an email address, so profiles are reported by a
pseudonymous label (`p` plus eight hex characters, an HMAC keyed by the store's
salt) and files by a pseudonym (`f` plus twelve hex characters). Nothing the tool
prints names a transcript path. `ingest.py --locate PSEUDONYM` is the only command
that prints a real path; use it on your own machine to find a failing file.

## What is stored

`events.jsonl`, one LF-terminated JSON object per event (schema in `hv_schema.py`).
No prose is stored: user and assistant text become a length. The text-derived
fields are `normalized_cmd`, `args_shape`, `path_class`, an error signature, and
shape hashes of inline scripts, each built from normalised, masked text. The repo
root, scratch and temp directories and the home directory become `<repo>`,
`<scratch>` and `<home>`; the account name becomes `<user>`.

Redaction: `redact.py` (shared, not modified here) runs as a self-test gate before
anything is read; tier 2 matches are masked and the result must come back
`published`; a tier 1 denylist hit withholds the whole record and is counted by
index only. No quarantine is written. The residual risk is that a 160-character
error signature of masked text may still carry client wording.

Tier 1 is inert until `redaction/denylist.txt` exists; ingest says so on stderr.
Populate it with client and employer names before ingesting a work profile.

What the command normaliser keeps verbatim, and what it masks:

- Option names are kept (`--jobs`, `-v`, `-rf`, `-NoProfile`). A value attached to
  a short flag is masked (`-pSecret` becomes `-p<v>`), as is any `=value`.
- A program's first word is kept as a subcommand only when it has no digit
  (`toolx build`), or the program is a known subcommand CLI (`git`, `npm`...). It is
  always masked after a program whose first argument is a value (`echo`,
  `export`, `mysql`...). The lists are in `hv_registry.py`.
- A path that climbs out of the repo (`../x/run.py`) is never kept; it becomes
  `<path:up:EXT>`.
- Error signatures also mask the value after a credential keyword and a `:` or
  `=`, and any word mixing letters and digits. D4 keeps the masked signature in its
  cluster key, so a reviewer can read it (decision OD-4: keep, masked harder).
- A profile root named like a dot-directory (`.claude`) is not an identity token;
  an account-named root (`1-name_domain`) is.

## Store layout

Default `<repo>/.claude/harvest/` (gitignored): `events.jsonl`, `state.json`
(per-file cursors, keyed by pseudonym, no paths), `last-run.json`, `salt`,
`ingest.lock`, `clusters.jsonl`, `clusters.before-<cutoff>.jsonl`,
`detect-last-run.json`. All files are LF. Ingest and detectors write nowhere else.

Without `--store`, ingest refuses to run (exit 2) unless `<repo>/.gitignore` has
the `.claude/harvest/` rule. From an unmerged worktree the default store resolves
into the main checkout, and the store, salt included, must never be committable.

## Commands and exit codes

```
python sdlc-suite/tools/harvest/ingest.py [--profile-root DIR]... [--allow PATH[=LABEL]]...
    [--repo-root DIR] [--store DIR] [--denylist FILE] [--home DIR] [--scratch DIR]...
    [--identity TOKEN]... [--rebuild] [--locate PSEUDONYM]
python sdlc-suite/tools/harvest/detect.py [--store DIR] [--before ISO8601Z]
    [--min-sessions N] [--d1-min-sessions N] [--d5-threshold F] [--d5-min-sessions N] [--d5-rules FILE]
python sdlc-suite/tools/harvest/hv_schema.py --events FILE [--clusters FILE] [--redact-sweep]
python sdlc-suite/tools/harvest/audit.py --events FILE [--born-before EPOCH]
python sdlc-suite/tools/harvest/recall.py [--store DIR] [--cutoff ISO8601Z] [--json]
```

| ingest | Meaning |
|---|---|
| 0 | success (shape rejects and withheld events are warned and counted) |
| 1 | one or more files failed format checks; every other file was committed |
| 2 | usage or configuration error, lock held, or store schema mismatch |
| 3 | redactor self-test failed; nothing was created |
| 4 | `events.jsonl` is shorter than the committed size; rerun with `--rebuild` |

`detect.py`: 0 success (including zero clusters), 1 a cluster string failed the
redact verification, 2 input missing or malformed, 3 redactor self-test failed.
`hv_schema.py`: 0 only when every violation count is zero.

Ingest is incremental. Each file has a cursor (offset, size, hash of its first
bytes). Unchanged files are not read; appended complete lines are read once; a
trailing line without a newline is left for the next run; a truncated or replaced
file is reset and re-ingested without duplicates.

Deviation from plan §6.2 and KH-IN-25, on purpose: a file that failed last run is
re-read even when its size is unchanged, so a fixed registry picks it up. An
unchanged re-run reads 0 lines only when no file is in a failed state.

## When the format drifts

The record types, content-block types, supported `version` range, path shapes and
rewrite prefixes are each declared once, in `hv_registry.py`. A record or block of an
undeclared type, a missing required field, an unparseable line or a version outside
the range fails the whole file: it is not committed, the run exits 1, and stderr names
the file by pseudonym, the line number and the type or version (only if it is a
short, shape-valid token).

To adapt, run a census that prints only types, versions and counts, then apply the
rule written at the top of `hv_registry.py`:

- A version above the upper bound: raise the bound to the highest version seen, only
  if every record and block type in it is already declared.
- A new record type may join `SKIP_RECORD_TYPES` only if none of its records carries a
  `message` key. Otherwise stop and escalate.
- An unknown content-block type always means stop and escalate.

To find a failing file: take the pseudonym from the stderr line and run
`ingest.py --locate <pseudonym>`.

## Detectors

D1 repeated sequences, D2 no branching, D3 inline scripts, D4 error-to-fix loops,
D5 forgotten checks. A distinct session is the parent session id; sidechains fold
into it. No cluster is emitted below two sessions, and no D1 cluster below three.
Zero clusters is a valid result. `est_tokens` is the sum of recorded usage of the
distinct API requests behind a cluster's evidence (see `detect.py`). D5 defaults
(threshold 0.75, minimum 4 sessions) are proposed, not confirmed (OD-2).

A pattern longer than eight calls is reported once: overlapping 8-grams with the
same session set are merged into one D1 cluster whose `ngram` is the full sequence.

The evidence list is not capped. `hv_schema.py --clusters` recomputes every count
from it and `recall.py` intersects it with trap hits, so a capped list would make
both wrong. Measured worst case: 17.9 MB of clusters at 100k events.

## Recall

`recall.py` states, for each of five known traps, whether it is in the corpus (a
presence query written out in the output and implemented outside the detectors) and
whether a cluster found it, over all records and over records before the cutoff. The
gate it prints is proposed, not confirmed, and `not-evaluable` is never `pass`.

First measured result (2026-11-30): 0 clusters, 0 of 3 in-corpus traps found. This
is a data gap, not a verdict on the detectors: only one top-level session from this
repository was still on disk (Claude Code had cleaned up older transcripts), and no
detector can see a pattern across two sessions in one. Recall becomes testable
once transcripts accrue (raise `cleanupPeriodDays`) or with prospective scoring:
freeze today's memory list and count a later memory as found only if a cluster for
it existed before it was written (OD-1).

## Tests

`sdlc-suite/tools/test_harvest_*.py`, registered in `scripts/test-agent`. Synthetic
fixtures only, built in temp dirs; planted secrets are assembled at runtime.
