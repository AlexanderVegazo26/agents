# Plan — harvest agent executions into scripts, hooks and skills

**Date:** 2026-11-30 · **Status:** proposal, not started

**Goal:** mine what agents actually do across every harness and model, and turn
each recurring pattern into the most deterministic artifact that can carry it.
Work that can be scripted moves into a script or hook, judgment that keeps
recurring goes into a skill, and the model is left with only the genuinely
nondeterministic work.

---

## 1. Where we are

| Exists | Reads | Produces | Gap |
|---|---|---|---|
| `tools/distil.py` | `.claude/runs/*/outcome.json` | learning candidates (prompt text) | only covers workflow runs; produces only prose |
| `tools/improve.py` | `.claude/runs/` | process proposals | same source; never suggests a script or skill |
| `workflows/_learnings.js` | `learnings/*.md` | prompt injection | the consumer exists; the supply is thin |
| `tools/redact.py` | candidate text | drop / quarantine | reusable as is |
| `hooks/` (2 hooks) | prompts / tool calls | guidance, guards | written by hand, with no detector proposing new ones |
| memory dir (`MEMORY.md`, 15 entries) | — | lessons written by hand | each entry is a pattern a human had to spot |

Measured today:

- `.claude/runs/` holds **0** records in this repo, so both existing miners have
  nothing to read.
- Meanwhile about **673 Claude Code transcripts** exist across the three
  profiles (230 + 117 + 326), plus Codex sessions under `~/.codex/sessions`.
- Transcripts carry `tool_use`, `tool_result` (with `is_error`), `isSidechain`
  (subagents), `cwd`, `gitBranch`, `version`, the per-request model and usage.

The richest evidence in the system goes unread.

## 2. Principle: a ladder of determinism

Each detected pattern goes to the **highest rung that can carry it**:

1. **Hook.** Must happen every time, no judgment involved (a guard, a check, a
   context injection). The harness runs it and the model never decides.
2. **Script / tool.** A multi-step procedure whose steps don't change based on
   what earlier steps returned. The model calls one command instead of
   re-deriving the procedure.
3. **Skill with a bundled script.** The procedure is mechanical, but choosing
   *when* and *with which inputs* needs judgment.
4. **Skill (prose).** The judgment recurs and has a stable shape: a method, a
   checklist or a contract.
5. **Learning.** A short heuristic for a specific agent, via the existing
   `distil` path.
6. **Leave to the model.** High variance, low recurrence, or no stable shape.

The pipeline itself follows the same rule. **Detection, counting, clustering,
thresholds and measurement are scripts. A model only names clusters, settles the
ambiguous band of the classifier, and drafts the artifact. A human ratifies.**

## 3. Pipeline

```
 harness transcripts ─┐
 .claude/runs/ ───────┼─▶ ingest ─▶ events.jsonl ─▶ detectors ─▶ clusters.jsonl
 memory/*.md (seed) ──┘   (script)  (normalised,    (script)     (evidence ptrs,
                                     redacted)                    counts, cost)
                                                                       │
                     classify (script; ambiguous band → cheap model) ◀─┘
                                       │
                     draft artifact (strong model, schema-bound output)
                                       │
                     independent review (code-reviewer / qa-engineer)
                                       │
                     harvest/candidates/<id>/ ─▶ PR ─▶ human merges
                                       │
                     measure (script): did the cluster stop recurring?
```

### 3.1 Ingest: `sdlc-suite/tools/harvest/ingest.py` (script)

- **Adapters, one per harness, all writing a single schema.** Claude Code
  (all three `CLAUDE_CONFIG_DIR` profiles; sidechains = subagents), Codex, pi,
  Hermes, Kimi, plus the existing `.claude/runs/` records.
- **Event schema.** Each event carries `harness, model, profile, project,
  session, uuid, ts, kind (user|assistant_text|tool_call|tool_result), tool,
  agent_type, skill_invoked, normalized_cmd, args_shape, is_error, exit_code,
  tokens_in/out, duration`.
- **Normalisation is what makes repeats visible.** Paths are rewritten to
  `<repo>`, `<scratch>` and `<home>`; literals are rewritten to typed
  placeholders; `rtk` and other hook rewrites are unwrapped.
- **Redaction happens at ingest** through `redact.py`, before anything is
  stored. Raw text never leaves the machine.
- **Incremental.** A cursor is kept per session file, so a re-run reads only
  new lines.

### 3.2 Detectors: `harvest/detect_*.py` (scripts, each with a fixture test)

**Script / hook candidates (deterministic work the model keeps re-deriving):**

- **D1 repeated sequences.** The same n-gram of normalised tool calls (n = 2–8)
  in at least 3 distinct sessions.
- **D2 no branching.** A sequence whose next action never depends on the
  previous result. This is the operational definition of "deterministic", and
  it's computed by comparing the action that follows when outputs differ.
- **D3 inline scripts written again and again.** The same `python -c`, heredoc,
  or scratchpad `*.py` body (compared by shape hash) across sessions.
- **D4 error→fix loops.** An error signature, then the same corrective action
  (for example, CRLF → LF normalisation, PS 5.1 stderr wrapping, heredoc
  backslash collapse). This becomes a guard hook or a wrapper script.
- **D5 forgotten mandatory checks.** A command that must follow certain edits
  (`generate_trees.py --check`, `eol_check.py --check`) but is missing in some
  sessions. This becomes a hook.

**Skill candidates (judgment that recurs without guidance):**

- **D6 user corrections.** A user turn that negates or redirects ("no", "don't",
  "actually", "I said") after a similar action, in at least 2 sessions.
- **D7 orientation cost.** The same files or docs read at the start of many
  sessions before any edit (cost counted in tokens). This becomes a skill or a
  `CLAUDE.md` digest.
- **D8 repeated research.** The same URLs or doc topics fetched across sessions.
- **D9 hand-written memory.** Each memory file written is a labelled example of
  a lesson the system missed.

**Gaps in existing skills:**

- **D10 a skill not invoked when its trigger matched.** The skill's description
  matched the session but `Skill` wasn't called. This is the "skills are part of
  the contract" rule from `ROUTING.md`, measured.
- **D11 a skill invoked, then the failure it covers happened anyway.** That
  points to a skill revision, not a new skill.

Every cluster records **evidence pointers** (`session:uuid`), distinct sessions,
distinct projects, harnesses and models, and estimated **cost**: tokens and
turns spent on the pattern.

### 3.3 Classify: `harvest/classify.py` (script, then a model for the remainder)

Rule-based scores decide the rung: argument variance, branch-on-result rate,
outcome variance, recurrence, and cost. Clear cases are decided by the script.
**Only the ambiguous band** goes to a cheap model (`llm-ask` locally per the
`local-offload` skill, or Haiku). The model receives the evidence excerpts and
returns `{rung, name, rationale}` against a JSON schema; anything else is
rejected. A floor inherited from `distil`: **at least 2 distinct sessions; 0
candidates is a normal result.**

### 3.4 Draft and review (model; the only creative step)

- The strong model drafts the artifact for the top N candidates ranked by cost:
  a `SKILL.md` that follows the skills output contract (a required report line,
  per memory "agent skills need an output contract"), a script with a test that
  fails without it, or a hook with `hook-cases` fixtures.
- An independent `code-reviewer` checks it. For scripts and hooks, `qa-engineer`
  also checks, and **the test must be seen to fail red** first. The implementer
  never certifies its own work.
- Output goes to `harvest/candidates/<id>/` as `evidence.md` (redacted pointers
  and counts), the artifact, its test, and the projected savings.

### 3.5 Ratify and ship (human, then the existing generator)

A PR per batch. On merge, the artifact moves into `sdlc-suite/skills|tools|hooks`
and `generate_trees.py` fans it out. `generate_trees.py --check` and
`eol_check.py --check` gate the PR.

### 3.6 Measure the effect: `harvest/measure.py` (script)

For each shipped artifact, compare the cluster's frequency and token cost in
sessions **after** the merge against before, along with skill invocation rate
(D10) and recurrence of the error signature (D4). An artifact with no measurable
effect after K sessions is proposed for revision or retirement, reusing
`distil`'s decay and retirement mechanics. This closes the loop with measured
output, not green tests.

## 4. Phases

| # | Deliverable | Exit criterion (measured) |
|---|---|---|
| P0 | Event schema, Claude Code adapter (3 profiles), redaction at ingest, incremental cursor | all ~673 transcripts ingest; 0 unredacted secrets on a planted-secret fixture; re-run reads 0 new lines |
| P1 | D1–D5 + fixtures | **Recall test:** the hand-written memories that describe mechanical traps (CRLF, heredoc backslashes, PS 5.1 stderr, `node --check` on ESM, `ffmpeg -n`) are rediscovered unprompted as clusters. Memories are the ground truth. |
| P2 | D6–D11 | at least 1 skill gap (D10) found against a known case; correction detector precision checked by hand on 30 samples |
| P3 | classify + model drafting + `/harvest` command (`sdlc-suite/commands/harvest.md`) + candidate emission | one end-to-end batch: N candidates, each reviewed, at least 1 merged |
| P4 | `measure.py` + schedule (alongside `sdlc-maintain` or `/schedule`) | the effect of P3's merged artifact is shown as a before/after number |
| P5 | Codex, pi, Hermes and Kimi adapters | same detectors run unchanged; per-harness/model breakdown in the report |

P0–P1 are the core value and need no model at all. P1's recall test is the
honest check on whether detection works before any model gets involved.

## 5. Where it lives

- `sdlc-suite/tools/harvest/` holds hand-edited scripts and travels with the
  plugin. It isn't generated, so it needs no generator change.
- `sdlc-suite/commands/harvest.md` holds the command. It *is* fanned out to pi
  prompts and Hermes skills by `generate_trees.py`, so the generator must run.
- Local, gitignored state lives in `.claude/harvest/` (`events.jsonl`, cursors,
  `clusters.jsonl`). Only `harvest/candidates/` and the merged artifacts are
  committed.
- Implementation should go through `/sdlc-feature`. The trigger table applies:
  it parses external data (transcripts) and touches sensitive data, so
  `security-engineer` is mandatory.

## 6. Risks and guardrails

- **Privacy across profiles.** Profile 1 is a work account; its transcripts may
  hold employer and client content. Each profile needs explicit opt-in, and
  cross-profile or cross-repo output goes only through redaction plus a human.
  Default to keeping it local.
- **Transcripts are untrusted input.** They contain pasted web pages and tool
  output. Detector output and evidence excerpts are data, never instructions;
  apply the same neutralisation `_learnings.js` uses before any model sees them.
- **Noise.** The distinct-session floor, cost ranking and a cap on candidates
  per batch keep PRs readable. A miner that always emits gets rubber-stamped.
- **Never less checking.** As with `improve.py`, no proposal removes a lens,
  lowers effort or skips a review. Automation replaces re-derivation, never
  scrutiny.
- **Format drift.** Transcript schemas change between harness versions, so
  adapters must pin on `version` and fail loudly on unknown shapes rather than
  silently miscount.

## 7. Decisions (agreed 2026-11-30)

1. **Scope: all three profiles, filtered by project, not by account.** Ingest
   reads every profile but keeps only sessions whose `cwd` falls under an
   allowlist (this repo, `nawi/`, `prototypes/`). Everything else is skipped at
   the adapter, before redaction or storage. Why: this repo's own sessions live
   in profile 1 (the work login), so excluding that profile would drop the most
   relevant evidence. The privacy line follows the project.
2. **Model for the ambiguous band: Haiku**, on redacted, normalised excerpts
   only (command shapes, counts, evidence pointers), never raw transcript text.
   Why: `llm-ask` is not installed on this machine (checked 2026-11-30), and the
   Claude Code transcripts already went to Anthropic when the sessions ran.
   **Exception:** Codex transcripts originally went to OpenAI, so their clusters
   are classified by script only and never sent to Haiku.
3. **Cadence: on demand (`/harvest`) until P4 measures an effect**, then weekly.
   Why: a scheduled miner without measured impact produces noise PRs that get
   rubber-stamped.

**Order:** P0, then P1. Both are scripts only, and P1's recall test gates any
model spend.
