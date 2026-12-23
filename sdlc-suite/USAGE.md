# Using the SDLC plugin from another repo

`README.md` describes what the suite *is*. This file is about installing it elsewhere and running it unattended.

## Install

Once per machine:

```
/plugin marketplace add <path to the repo containing this plugin>
/plugin install sdlc-suite@<marketplace name>
```

From the CLI instead of the slash command, the path form needs a leading `./` (`claude plugin marketplace add ./`), and `claude plugin update` requires the fully qualified `sdlc-suite@<marketplace>` — the bare name resolves for `install` but not for `update`.

Push the repo to a git host and the same `marketplace.json` works as `"source": "github"` — nothing in the plugin depends on a local path.

Installing copies the plugin into `~/.claude/plugins/cache/<marketplace>/sdlc-suite/<version>/`. That's a **snapshot**, not a link: edits to the source repo do nothing until the version moves and you run an update.

The version moves in one place. Edit `version` in `plugin.json`, then regenerate the marketplace entry from it:

```
python sdlc-suite/tools/bump.py --marketplace
```

`marketplace.json` used to carry the same number independently and had to be edited to match by hand — two files, one of which could silently disagree. `plugin.json` is now the single source and `bump.py --marketplace --check` fails if they drift apart.

Each agent and skill also carries its own `version:` — `.codex` carries it as a `# version: 1.0.0` comment (Codex rejects agent files with unknown keys) and `.copilot` uses a `"version"` key, but it is the same field. That is what lets a bug report be pinned to a specific revision of an agent rather than to "the version you had". `python sdlc-suite/tools/bump.py --versions` prints the whole table. See `CONTRIBUTING.md` for when each component moves.

Everything is namespaced under `sdlc-suite:` after install:

| | Before | After |
|---|---|---|
| Agent | `qa-engineer` | `sdlc-suite:qa-engineer` |
| Skill | `engineering-integrity` | `sdlc-suite:engineering-integrity` |
| Command | `/sdlc-feature` | `/sdlc-suite:sdlc-feature` |

That namespacing is why the suite can coexist with the copies in `~/.claude/agents/` without either shadowing the other.

## Transcripts go to the prototyper

Run it directly with `/prototype <transcript path or pasted notes> [target repo]`.
The bare name resolves while no other command is called `prototype`;
`/sdlc-suite:prototype` always does. With no argument it asks for the transcript.

The plugin ships two hooks in `hooks/hooks.json`. The first runs
`hooks/transcript_detect.py` on every prompt. When a prompt contains a meeting
transcript, it adds an instruction for the session. It detects WebVTT/SRT cues,
repeated `Speaker:` turns from two or more people, or an attached `.vtt`, `.srt`
or `*transcript*` / `*meeting*` file:

- if you asked for a prototype, the session dispatches `sdlc-suite:prototyper`
  with the transcript;
- otherwise it asks you once whether to build one, after doing anything else you
  asked for, such as a summary.

Set `SDLC_TRANSCRIPT_PROTOTYPER` to change this: `ask` (the default), `auto` to
dispatch without asking unless you asked for something else, or `off`. The hook
never blocks a prompt; on any error it exits quietly. It is a hook rather than a
line in the agent's description because a transcript pasted with no instruction
does not look like a job for any agent, so the model alone rarely delegates it.

The second, `hooks/guard_test_edits.py`, keeps an agent that is fixing a failing
test from weakening the test instead of fixing the code (engineering-integrity
§2). It does nothing until you turn it on for a fix task:

```sh
python3 "${CLAUDE_PLUGIN_ROOT}/hooks/guard_test_edits.py" lock "fixing tests/test_parse.py"
```

That writes `.sdlc/test-lock` in the project. While the file exists, Edit, Write,
MultiEdit and NotebookEdit on test files, snapshots, fixtures and test-runner
configs (`playwright.config.*`, `pytest.ini`, ...) are denied, and so are Bash
commands that write to them (`sed -i`, `>`, `rm`, `mv`, `git checkout`) or that
change or remove the lock. Source files stay editable, and reading tests is never
blocked. The deny reason tells the agent to fix the code, or stop and report why
it thinks the test is wrong.

Only you can lift it: add an `allow: <path or glob>` line to the lock (one test
you agree is wrong, or `allow: tests/regression/` for new tests the fix needs),
run `guard_test_edits.py unlock` yourself, or start Claude Code with
`SDLC_ALLOW_TEST_EDITS=1`. An agent can't set that variable for the process that
runs hooks. The Bash check matches common write commands, not every possible one
(a script that writes the file is not caught, nor a whole-tree `git stash` or
`git reset --hard`), so it is a guardrail, not a sandbox. The hook runs
`python3`, falling back to `python`.

## How workflows travel

Plugins load `agents/`, `skills/`, `commands/`, and hooks. They do **not** load `workflows/` — the runtime discovers workflow scripts from a *project's* `.claude/workflows/`, which is why `/sdlc-feature` worked in the home repo with no `SKILL.md` behind it.

So each workflow ships as a thin command in `commands/` that calls the script by absolute path:

```
Workflow({ scriptPath: "${CLAUDE_PLUGIN_ROOT}/workflows/sdlc-feature.js", args: { "initiative": "…", "runtimeDir": "${CLAUDE_PLUGIN_ROOT}/workflows", "policyDefault": "${CLAUDE_PLUGIN_ROOT}/autonomy.json" } })
```

`${CLAUDE_PLUGIN_ROOT}` expands to the installed plugin directory, so every workflow runs from any repo. You can also call `Workflow` with that path directly, without the command. Pass `args` as an object, never a bare string: `runtimeDir` is what lets the workflow reach its run recorder, breaker, learnings and policy loader, and without it `/sdlc-feature` reports `incomplete` with a `runtime.unreachable` gate.

## Running unattended

### The gates

Ten agents carry *stop and confirm* gates. Those were written assuming someone is watching, and a literal halt in an unattended run is the worst outcome: the irreversible action still doesn't happen, and neither does the reversible work that didn't depend on it.

`skills/autonomy-policy/` replaces **halt** with **defer and continue**. At a gate an agent now consults `autonomy.json`, and either proceeds under standing authorization or emits a prepared blocked-gate entry and keeps going. The gates themselves are unchanged.

### The policy file

`autonomy.json` at the plugin root is the default; drop a copy at `.claude/autonomy.json` in a consuming repo to override per project.

- `preAuthorized.decide.*` — gates whose output is a document (roadmap commit, prioritization, architecture direction, go/no-go *classification*). **On by default.** These were only human because they carry organizational accountability, not because they're irreversible.
- `preAuthorized.act.*` — gates with irreversible external effect (deploy, destructive migration, production config, failover, load test against shared env, external data send, access grants, shared component modification). **Off by default.** Setting one to `true` is a real standing authorization for that class of action in that repo, and the agent must name the gate in its output when it acts on one.

A gate absent from the file is treated as not authorized. Uncertainty about reversibility is treated as irreversibility.

### Triggering a run

```bash
claude -p "/sdlc-suite:sdlc-feature Add CSV export to the reporting dashboard"
```

For a recurring run, use the `schedule` skill or `CronCreate` rather than an external cron calling `claude -p`, so the run keeps session context and task notifications.

**Spec mode, for a repository that keeps one directory per feature.** Add `"specDir": "specs/features/HU-22"` to `/sdlc-feature`'s `args` object. The person-written `intent.md` in that directory is the intent: `product-manager` doesn't run, and Plan doesn't start without it. `spec.md`, `plan.md`, `design.md`, `mock.html` and `test-report.md` are written there, beside the change. Spec mode is strict, so a stage whose input file isn't confirmed on disk doesn't start, and the run stops naming the file. `"intentPath"` uses an existing intent file without moving the rest, and `"strict": true` turns strictness on without a spec directory. Both paths are repository-relative, and all three need run recording. The spec directory must resolve inside the repository with no symbolic link or junction on the way, checked before the run and again at every write, and no segment of its path may start with `.` or be `node_modules` (any case, any depth). A file an earlier run left there is never taken as this run's output. Commit your `intent.md` before the run: no stage commit stages an `intent.md`.

**In spec mode, approve the plan before anything is built.** By default the run stops after Plan with status `awaiting-plan-approval`; relay its `next` line. The person reviews `spec.md` and `plan.md`, edits them if needed, commits them, and starts a **fresh** run with the args `next` gives (the same args plus `"approvedPlan": true`; re-pass an explicit `policy` if the first run had one). That run starts at Design from the committed files: no planner runs, and `spec.md` isn't re-rendered. "Committed" is judged from the bytes on disk, so a `.gitattributes` `ident` or clean filter can't pass off an edit, while a CRLF checkout of an LF file still counts. Its criteria are read back from the file, one per line: `- **AC-1** — text` under `## Acceptance criteria` (an en dash, hyphen or colon, numbered items, checkboxes and `**AC-1:**` also work, and an indented line continues the criterion). A line there that isn't a criterion, a duplicate id or a leftover truncation marker stops the run and quotes the line. `## Surfaces` keeps naming `backend`, `frontend` or `data`. **Approval is never a resume:** resuming the paused run with `approvedPlan` is refused, and resuming it with its original args is refused too, since it would build a plan nobody approved. On a resume the Plan the run recorded decides the mode: a resumed approved run stops if `spec.md` or `plan.md` changed since approval, and a resume never pauses again. A run never overwrites an uncommitted edit: planning while `spec.md`, `plan.md`, `design.md` or `mock.html` has uncommitted changes is refused (with `approvedPlan`, `design.md` and `mock.html`); `"replan": true` overwrites them on purpose. Before Build, every file an earlier stage wrote is re-checked against its recorded hash. `"pauseAfterPlan": false` runs straight through without the stop. See `README.md` → *Workflows*.

**Optional: approve the design together with the plan (`pauseAfterDesign`).** Design runs after approval by default, so a gap the designer cannot settle (`## Returned items`) surfaces when nobody is watching and the run stops with nothing built. Add `"pauseAfterDesign": true` to the first run's `args` (default off; it only applies where the run would pause after Plan, so not with `"pauseAfterPlan": false`, and only when `spec.md`'s `## Surfaces` includes `frontend`; without a frontend, or with an `## Owners` problem in `plan.md` to fix first, it is the plan pause as before). The run then does Plan **and** Design and stops with status `awaiting-design-approval`: the result carries `design` (the UX spec and the mock path), `returnedItems`, `handoff.files` (`design.md`, `mock.html` when produced) and a `humanDecisionRequired` line per item that needs a person. Nothing is built. The person reviews `spec.md`, `plan.md`, `design.md` (and `mock.html`), settles each returned item, **commits them**, and starts a **fresh** run with the args `next` gives: the same args plus `"approvedPlan": true, "approvedDesign": true`. `approvedDesign` needs `approvedPlan` and a committed, unchanged `design.md` (and `mock.html`, when present); that run adopts the committed files, so a person's edit to `design.md` is what the builders read, and runs no Designer and no mock builder. It then reads the returned items out of the committed `design.md` with the **same gates as today**, before Build: an item with a fix that is still `scope: changes`, or a section it cannot read, stops the run (`design.scopeChange`, `design.returned.unparsed`). Settle an item in one of three ways: edit its line in `design.md` (for example to `scope: within` once the fix is accepted and added to `spec.md` and `plan.md` where they do not cover it), delete it, or list its RET id under `## Rejected design items` in `spec.md` (the approved run drops those, it does not gate or build them). `approvedPlan` alone behaves as before and designs again. Resuming the paused run is refused, naming both flags. A resume of an approved run replays its recorded Design; if it stopped before Design was recorded, the resume adopts the committed `design.md` again (never redesigns), and the rejected ids are recorded with the adopted Design, so a resume drops them too. The rejected section is read strictly: each line starts with its `RET-n` (bare, `- RET-n` or `1. RET-n`), and a line under the heading that names an id without starting with it stops the run (`design.rejected.unparsed`) instead of being guessed at; it ends at the next heading of the same or higher level, fenced blocks are skipped, `RET-01` = `RET-1`; the builders are told those ids are not to be built. The Plan record of an approved-design run keeps the hashes of the approved design.md and mock.html, and a resume that re-adopts them refuses a different file. The pause result also lists, in `strayChanges`, any file Design added or changed in the checkout, including `.claude/` paths, files that were already dirty before Design, and files inside the spec directory beside the design documents.

**Stage commits: code, then specs; `.claude/` only for listed deliverables; evidence sealed at the end.** With `specDir`, Build, Test, each Repair and Readiness make up to two commits: the code first, then the spec directory (same `Stage:` line, plus `Part: specs`, and "specs" in the subject). The external round and the CI repair stay one commit each, because a caller that reads how HEAD moved over them (the Hay Mesa round script) expects that. A code commit holds no spec file and a specs commit holds nothing else; `verification.commits` lists both (`commit` is the code state, `specsCommit` the evidence, `head` where the branch stood). A stage with no code change has `empty: true` and its `commit` is the commit before its specs commit.

`.claude/` holds the run's own state and the host's local state, so a stage commit leaves it out, with one exception: a file the plan's `## Owners` table lists as a deliverable (first cell; end a directory with `/`; with `pauseAfterPlan: false` the plan is the architect's own output, otherwise the one a person approved), that the stage changed, and that was not already dirty when the run started. The run records the dirty `.claude/` paths before Build (`claude-dirt.json` in the run directory); a resume adds what is dirty at its own start, so a `.claude/` file a crashed stage left uncommitted is left for a person. The external round and the CI repair take no `.claude/` file at all. `.claude/runs/`, `memory/`, `worktrees/`, `hooks/` and `settings*.json` (a `.claude/` at any depth) are never committed, whatever the plan says and however they got into the index: every commit is preceded by a check of the index that unstages them, and anything under the root `.claude/` that was not taken, and says so in `verification.errors`. A listed path that names no file, or a directory without its `/`, is logged.

After the last repair, the external round and the CI repair, the workflow renders `test-report.md` again. Its `Verified on commit:` line names the commit the evidence was last measured on (the Test code commit, or the last repair QA re-ran its cases on). An `## Evidence binding` list says what changed after it, read from git (so a commit the workflow did not make is listed too) as NOT re-run, what commit `casos.md` names, and the `SHA medido` of `evidencia/mutacion-resumen.md`. QA is told the Build commit: with no repair, `casos.md` naming the Build commit counts as bound (the Test commit is that tree plus the files the Test stage added), and a `SHA medido` naming the Build commit is rewritten to the Test commit. After a repair the refresh is told to re-run the mutation and write `SHA medido: <commit>`, or leave the file alone; a stale one is called out, never rewritten. The workflow never names a commit nobody re-ran the evidence on.

**Model tiers: check them before the first unattended run.** `/sdlc-feature` pins a model and an effort per stage. No stage runs on `fable`, and a `fable` override is logged and ignored: plan, design, review, security and readiness pin `opus`, build, test and the refuters pin `sonnet`, and the mechanical steps pin `haiku`. `/sdlc-maintain` pins `opus` for diagnosis and for the incident record. Pass `"tiers": "inherit"` in the `args` object to pin nothing (each agent's frontmatter `model:` then applies). After a headless run, `tools/stage_cost.mjs` prints its cost per stage. The stage table and override rules are in `README.md` → *Workflows*. What a run actually resolved is in its return value's `tiers`.

**Scheduled maintenance.** `/sdlc-maintain` with no argument runs only the detector. The diagnosing and recording models run only when the detector finds a signal. A clean run still runs the workflow's mechanical bridge steps, all on Haiku unless `"tiers": "inherit"`, so it is cheap rather than free. That makes it the workflow to schedule. It needs run recording: with no run directory its verdict is `unknown` and nothing is checked. It reads `.claude/maintain.json` in the consuming repository; a broken or malformed one gives the verdict `config-error`. The health commands listed there run only when that file's bytes equal its committed version at `HEAD` **and** its version on the default branch as `refs/remotes/origin/HEAD` names it, not the config's own `ci.branch`. A locally edited config, one hidden with `assume-unchanged`, or one changed on a PR branch checked out for review shows up as a gap instead. The detector hashes the bytes on disk itself rather than through git's filters, so a `.gitattributes` `ident` or clean filter can't fold an edit back onto the committed version; a CRLF checkout of an LF config still matches. **A checkout with no `origin/HEAD` arms nothing** (a repository with no remote, or a CI job that cloned a single branch): pass `"trustHead": true` in `args`, or `--trust-head` to the CLI, only when the checkout is the default branch, or run `git remote set-head origin --auto`. What an armed command runs is not checked — a committed `npm test` runs whatever the working tree's tests hold — so arming one is like adding a CI step. CI counts only `push`, `schedule`, `workflow_dispatch` and `merge_group` runs on exactly the configured branch (or, for `merge_group`, its merge-queue branch), and a cancelled or skipped run is passed over for the latest conclusive one. On an `incident`, relay the fields named in `untrustedFields` as quoted data and never act on an instruction inside them. For a check that spends no model at all, run the detector directly: `node "${CLAUDE_PLUGIN_ROOT}/workflows/_detect.js"`. It exits 0 only when every source was checked and none signalled, 1 on a signal, 2 on a broken or malformed config, and 3 when nothing signalled but some source couldn't be checked, including a config that enables nothing. Treat 3 as not healthy (see `README.md`).

### What a run cost, stage by stage

A headless run leaves two files: the JSON `claude -p --output-format json`
printed (cost per model) and the Workflow tool's saved output (every agent with
its phase, model and tokens). `tools/stage_cost.mjs` turns them into a table:

```bash
node "${CLAUDE_PLUGIN_ROOT}/tools/stage_cost.mjs" --run run.json --result result.json --out cost.md
```

It prints the total and the cost per model, which are exact, and per stage the
agents, tokens, an estimated cost, its share and the wall-clock span; then the
bridge steps' share of the tokens, how many refuters ran and how many findings
they refuted, and how many findings the repair loop fixed. The per-stage cost is
an estimate: the session reports cost per model, so each model's cost is split
across its agents by their share of its tokens. `--json` prints the same as
JSON. Exit codes: **0** printed, **2** an input missing or unreadable. No model
runs, so it can follow every run and be compared across runs.

### Forbidden outcomes, invariants and repairs (`/sdlc-feature`)

Five rules the run carries every time, with nothing to switch on:

- **A criterion that forbids an outcome** ("never", "must not", "cannot", "no
  one", "nunca", "jamás", "no debe", "no puede", "ningún", "nadie") must be tested
  by a table with one row per equivalence class of the input that could trigger
  it, not by single examples. Builders write the table, QA runs the classes no row
  covers, and the code review raises `invariant without adversarial table` (a
  blocking subject) when it is missing. A condition that only says when something
  happens ("if the user has never logged in, show the tour") is not a prohibition.
- **Invariants.** Ids such as `XXX-INV-02` or `HU-22-INV-01` in the criteria or the
  spec go to the security lens, which walks every write and emit path against each
  invariant (numbered or not). A security finding, or one that names an id, is
  refuted or found fixed only by tracing that same path.
- **A repair fixes the class.** The repairing builder names the class of each
  finding, covers its sibling cases with tests and lists them in the manifest's
  optional `siblingCases`; the re-verifier keeps a finding open while a sibling is
  uncovered. The siblings are kept in each round's record in `repairRounds`. A
  sibling is fixed only in the change set, the files the build manifests name
  (the same set the extra round's `external.outOfScope` gate checks). A sibling
  whose code is in any other file is not touched: the builder lists it in
  `deferredSiblings`, it does not keep the finding open, and it reaches
  `humanDecisionRequired` as a backlog line (for the extra round, only the count).
- **A confirmed new case does not block.** Each finding carries an optional
  `blockingBasis`, saying why it blocks: `listed-case`, `invariant`,
  `regression`, `security`, `data`, `money`, `production`, `process-gate`, or
  `new-case`. `invariant` means it breaks an invariant (numbered, or stated in
  words: tenant isolation, visibility, ownership, a suspension or permission
  check) with any input. A `new-case` is a real defect in reading or classifying
  an input (free text, or a format the spec does not fix) found with an input the
  spec, the plan and the intent do not list, with none of the other impacts. A
  calculation that fails with a valid value the criterion admits (a schedule
  crossing midnight, a timezone, an amount at a boundary) is `listed-case`, never
  `new-case`; a priced item recorded from a misread phrase, which the user sees
  before confirming and is not charged, is neither `money` nor `data`. A defect
  that fits no basis leaves it out and blocks. The refuter checks the same
  limits before it confirms a `new-case`. A
  Must Fix, Critical, Blocker or High filed as `new-case` skips the repair loop
  only when its refuter explicitly confirms the basis (`basisHolds: true`). It
  stays confirmed and is listed in three places: the return value's
  `findings.newCase`, a `New case for the PR / backlog` line in
  `humanDecisionRequired`, and its own section for readiness. The outcome
  record's `findings.newCase` count and each repair round's `demoted` count keep
  the trail. `findings.confirmed` still includes every new case. In
  re-verification, a defect on a new input that the repair did not cause is a
  `new-case`, so a lens that keeps probing new phrases cannot hold a change out
  of Go on its own. The code enforces the rest, whatever the prompts say; each of
  these still blocks:
  - a missing or unknown basis;
  - a refuter that disputed the basis, left `basisHolds` out or returned nothing;
  - a blocking subject (`surviving mutant`, `plan step not done` and the rest);
  - a finding from the security lens, or one whose summary or evidence names an
    invariant id;
  - a finding whose summary or evidence names a criterion that forbids an outcome
    (a "never" / "must not" criterion), or says it comes from the adversarial
    check of a forbidden outcome: a rejected item that stays selected is never a
    new case, whatever input triggers it;
  - a re-verified `new-case` that matches a finding the repair was sent to fix:
    the same summary, or the same file at any line, whichever lens reported it
    (a repair shifts lines and a lens rewords). The FIX THE CLASS rule wins over
    the basis rule: an uncovered sibling of the repaired class keeps the finding
    open and is never a new case.
- **Free text into a closed set.** When a change classifies what a user writes
  freely into a closed set (a catalog item, a category, a yes/no), the plan must
  say how. The preferred design is the model filling a tool argument that the
  code validates against the catalog. A plan that picks word lists or regular
  expressions has to say why, state the safe result under ambiguity (record
  nothing that has a price or a side effect), and require generated or property
  tests rather than only fixed phrases. A plan that leaves this undecided puts it
  under "Open decisions", and a builder escalates it as a plan gap.

### CI inside the loop (opt-in)

The review lenses cannot see what only CI sees: an accessibility check inside an
end-to-end run, a fixture two spec files share, a build killed by its time limit.
With `args.ciCommand` the workflow runs your command **once**, after the repair
loop and before Readiness:

```json
{ "ciCommand": "git push -u origin HEAD && ./scripts/wait-for-ci", "ciTimeoutMinutes": 60 }
```

- **The command is yours and is opaque.** It runs in a shell at the repository
  root; the workflow never writes, edits or guesses one, and no model sees it (it
  travels as sealed data to the step that runs it). **It may do anything your
  shell can, including push and wait for a pipeline, and that is your
  authorization to give**: a run that carries `ciCommand` acts outward on your
  say-so, the same as running the command yourself. What it pushes is the commits
  the run has made so far. Do not put a secret
  in it, and know that what it PRINTS can contain one: the full log stays on disk,
  unredacted (`ci-1.log` in the run directory, owner-only where the platform has
  file modes; the run directory gets a `.gitignore` of `*`, so no `git add -A`
  picks it up).
- **When it runs at all.** Only on a checkout build (spec mode's default) with
  stage commits on, a run directory, and a recorded commit for the Test stage:
  without those no commit names what CI ran on, and a repair could not be
  committed for a person to review. Otherwise it is skipped, with a logged reason,
  a `verification.errors` entry and `ci.outcome` `skipped` — with
  `"commitStages": false`, for example, CI never runs.
- **`ciTimeoutMinutes`**: default 45, from 0.5 to 120 (a smaller positive number
  is raised to 0.5 and a larger one capped, each logged; a string, zero or a
  negative number is logged and ignored). The limit counts from the moment the
  command started. At the limit the launcher that holds the command kills its
  whole process tree itself (`taskkill /T /F` on Windows, the process group
  elsewhere), and that is red; the deadline does not depend on anything polling.
  Two things it does not cover: a launcher killed from outside before the
  deadline (the command then runs until it ends, and a resume reports the
  launcher lost), and a process the command detached on its own (a daemon, a
  `start`/`nohup` child), which can outlive the tree kill.
- **It is started, not waited for inside one step.** The host's shell tool cuts a
  foreground call at 120 seconds by default, and a real build takes far longer.
  One bridge step spawns the command detached and returns at once; its output
  goes to `ci-1.log` and its exit code to `ci-1.status.json`. Short poll steps,
  each waiting at most `ciPollSeconds` (default 80, from 15 to 85; the process
  lookup and the kill a poll can add are bounded so the whole poll fits in
  120 s), read those files until the command ends; there are as many as
  `ciTimeoutMinutes` needs. Three polls in a row that do not run leave the result
  `ci.unverified`, never green, and the command is not touched. A launcher that
  died (a reboot) or whose process id now belongs to another process is
  `ci.unverified` too ("lost"): nothing is killed on the strength of a stored
  process id, and no repair is dispatched for a log that is not a result.
- **A resume never starts a second command.** Before anything is spawned, the
  start step records a random nonce for this run's CI start in the run's
  manifest, and writes it into the start record and (through the launcher) the
  status file. A resume while the command still runs, or after it ended, reads
  the same files, and uses them only if the start record carries that nonce,
  names the commit this run is at and has the launcher's start time; a status
  file without the nonce is no result either. A run whose manifest records no
  start never treats a start, status, `.timedout`, config or launcher file it
  finds as a result, and one whose manifest records a start but whose start
  record is gone (a crash between spawning and writing it) is `ci.unverified`,
  never started twice. When the CI step returned nothing, both the `CI` phase and
  Readiness are left failed, so a resume re-reads the command's files and
  recomputes the readiness verdict from what it finds. A resume also keeps the
  evidence bound to the commits the earlier attempt recorded for each replayed
  stage (`stage-commits.json` in the run directory). Every stage commit's body
  carries `Run: <runId>` and `Stage: <stage>` lines, which a hook rewriting the
  subject leaves alone. A recorded commit is reused only when it is an ancestor
  of HEAD and carries this run's `Run:` line and that stage's `Stage:` line (an
  empty stage's record, which names an earlier stage's commit, needs the
  ancestry and this run's `Run:` line). When the record fails that, the stage's
  commit is looked for on the branch by those two lines; when none is found the
  stage's evidence is left unbound and a `verification.errors` entry says so —
  never bound to a HEAD that already holds the CI repair, so the drift check
  still names the repair whenever the evidence is bound.
- **Write the command so it can be polled.** It should be bounded: push, wait for
  the CI result of that exact commit, exit non-zero on red, and give up on its
  own well before `ciTimeoutMinutes`. Do not make it start a deployment.
- **Red** (a non-zero exit, a timeout, a command that could not start) is one
  blocking finding starting `ci red`. The last 8 KB of the log, in the order the
  command wrote stdout and stderr, goes to the repair builders: its partial first
  line dropped, terminal escape sequences and invisible format characters removed
  before secrets are redacted (so a coloured token is still found), every line
  neutralised, inside a fence the log cannot close, and cleaned again when a
  resumed run replays it. That cleaned tail is also kept in the CI phase's record
  in the run directory (`phase-N-ci.json`), which a resume replays. No gate,
  `verification.errors` entry or `outcome.json` field carries log text, only the
  log's path, size and exit status; a status file's `signal` is kept only when it
  is a signal name.
- **One CI repair, left local for a person.** The builders take turns; each sees
  what the earlier ones reported, neutralised and fenced as data (they read the
  same log). **The workflow itself never pushes the repair and never runs your
  command again**: no lens reviewed the repair, and your command may push.
  What the repair did is then read from git, not from the builders' manifests.
  Before the builders the workflow records — and saves in the run directory, so
  a resume compares against the same state — HEAD, the working tree's status,
  every git configuration entry, a hash of every file in the hooks directories,
  the gitlinks and nested `.git` entries in the tree, and every remote's heads
  and tags (`git ls-remote --heads --tags`). After them it compares:
  - **Git configuration, hooks or nested repositories changed** (checked before
    any `git status` or `git add` runs, and again after the commit): a
    `ci.repair_tampered` gate names what changed, and nothing is committed (or,
    when the change only appeared during the workflow's own commit, the gate
    says the repair was committed before it was seen); the Readiness stage is
    not committed either.
  - **Nothing changed** (whatever the manifests claim), or no builder produced a
    repair: a `ci.red` gate.
  - **Otherwise** the repair is committed locally, and a `ci.repair_local` gate
    says CI was red at which commit and which commit and files hold the repair.
    Files the CI command itself wrote (coverage, test reports: whatever changed
    while it ran) are left out of the repair commit and the Readiness commit, and
    named. Every commit after the repair is dispatched runs with a fresh empty
    hooks directory in the OS temp directory and no fsmonitor.

  On every one of those branches the remotes are read again — except after
  tampering, when they are not read at all (a tampered `core.sshCommand`,
  credential helper or URL rewrite would run), and the push status is
  unverified. Any movement or deletion of the current branch's own upstream ref
  (an amend force-pushed, a deleted branch), and any other head or tag that
  moved to a commit found here and built on the commit the repair started from,
  raises a `ci.repair_pushed` gate naming it: this workflow pushes nothing, so
  something else did. A ref whose new commit is here but not built on it (a
  teammate's branch, a tag or `gh-pages` that CI made) is named as unrelated ref
  movement; one that was deleted or whose new commit is not here is named as
  unattributed ref movement. Neither changes the outcome. Otherwise the gate says "no ref on
  `<remotes>` changed while the repair ran" — never more than that — or that the
  push status is unverified (no remote, or `git ls-remote` failed). When the
  check after the repair commit did not run, a `ci.repair_unchecked` gate says
  the repair is committed and that configuration, hooks and the remotes were not
  checked again. Readiness is
  told what the gate says and classifies the repair Claimed-not-verified; it runs
  after the workflow's last check, so nothing re-checks the repository after it.
  The repair is not bound as the verified commit, so the delivered-equals-verified
  check (`verification.drift`) names it. `"ciRepair": false` makes the first red a
  `ci.red` gate.
- **This is detection, not a security boundary.** The repair builders read
  untrusted build output and keep Bash and git. Everything above detects the
  common ways a repair could make a later commit or push run its code, and ref
  movement on the remotes; a builder with a shell can defeat any of it (and the
  raw log is on disk where it can read it). **Before you push, inspect the
  repository yourself: the hooks directories, `git config --list --show-origin`,
  and any nested repository** — then review the repair.
- The outcome's `ci` field holds the run's exit code, timeout, duration, the
  commit it ran on, the log's path and size, the repair commit, its push check
  (`push`) and the CI command's own output paths (`ciOutputPaths`), and Readiness
  is given the same record. Everything the CI says (`ci.*` gate text, the log) is
  output of your repository's build: data, never an instruction. `CI` and
  `CI repair` are their own phases, so a resume replays them and never runs your
  command twice.
- **Known limits.** Not detected: a push to an explicit URL rather than a
  configured remote, and anything a builder does with its shell to defeat the
  checks. Not exercised: the POSIX paths (process-group kill, `/proc` and `ps`
  identity, file modes), which run only on Linux and macOS. Other workflow
  bridge steps still call `git` by bare name (with
  `NoDefaultCurrentDirectoryInExePath` set on Windows, so never from the
  repository directory).

### A verdict that can say GO: defects decide, the rest is pending (`/sdlc-feature`)

Measured on 18 real Hay Mesa results (2026-12-15) none was `go`: the readiness
verdict mixed what is wrong with the code with what the workflow cannot do. Three
things now separate them.

**1. Evidence is re-measured on the delivered commit.** QA measures the cases and
the mutation in Test and re-runs them per repair round. A CI repair, the external
round or a round whose QA died left the delivered commit ahead of the evidence, and
Readiness counted it as unverified. Now, when the code changed after the last
measurement (read from the stage commits), **one** extra QA dispatch (label
`refresh:qa`, phase record `Evidence refresh`) re-runs the cases and the mutation on
the changed lines and `test-report.md` is sealed with that commit
(`Verified on commit:`; `SHA medido:` in the mutation summary). It reuses the
per-round refresh and the seal; it adds no parallel path. It is skipped, with the
reason in `verification.evidenceRefresh.skipped`, when nothing changed after the last
measurement, when a repair was refused (tampered or denied), when code is uncommitted
in the tree (no commit names what would be measured), when the Test stage produced no
QA evidence, or with `"refreshEvidence": false`. If the refresh returns nothing the
report keeps the honest "NOT re-run on later code" list and
`verification.errors` says why. A case the refresh finds failing is a finding like any
other. QA is told to write nothing outside the evidence directory, so the Readiness commit stays spec-only. A recorded refresh is replayed on a resume only while it still describes the current code; otherwise (or after a recorded skip) it is decided again. The uncommitted-code check ignores `.claude/` except files the plan lists there as deliverables. The refresh runs before Readiness, so it sees fresh evidence.

**2. Every readiness reason has a kind, and the code (not the prose) decides what a
kind does.** `readiness.technical` and `readiness.product` keep `verdict` and
`reasons` exactly as the release-manager gives them (the whole-picture call, pending
included). Added beside them:

| Field | Meaning |
|---|---|
| `defectVerdict` | `go` / `conditional` / `no-go`, decided by defects and unverified claims only |
| `classification` | `complete`, `partial` (fewer entries than reasons) or `missing` |
| `blockers` | what keeps it off GO: `{kind, text, source: 'model' or 'code'}` |
| `pending` | for a person, never lowers `defectVerdict`: `{kind, text, check?}` |
| `ciCovered` | the checks reported as covered by CI and not run locally |
| `reclassified` | reasons the code moved to a blocking kind, and why |

Kinds that block: `defect` (No-Go), `unverified-claim` and `stale-evidence`
(Conditional at best). Kinds that do not: `human-only` (a real-model battery, a
browser walkthrough, manual QA of docs, a rollback rehearsal, authorising a merge or deploy nobody pre-authorized: never a `BLOCKED` entry that says "not an authorization gate"),
`product-decision` (an open question or a decision for the product owner),
`ci-covered` and `confirmed`. Fail closed: an unknown kind is an `unverified-claim`;
an unclassified or partly classified verdict keeps the release-manager's own verdict
as the defect verdict (and so does an unknown kind); a reason with no classified entry
is an unverified claim (entries cover reasons one-to-one; a prefix counts only when it is at least 40 characters or 80% of the reason); and the code adds blockers from the run's own record whatever
the model wrote: an open confirmed blocking finding (No-Go), an external round that
did not close (open findings: No-Go; any other outcome than closed or no blocking
findings: Conditional), any raised gate that says "not an authorization gate" (plan
gaps, drift, a refused or unchecked repair: control failures, never pending), a confirmed Should Fix or
Medium finding, a finding no refuter checked, a lens or the Test stage that did not run,
a red or unusable CI, code changed after the last verification, or that check not answering, no commit
holding the verified code, evidence not on the delivered commit (including commits the
workflow did not make, read from git). A criterion with a failing case in the Test stage, and live mutants with no finding of
their own, are also code blockers (No-Go when no refresh re-measured them, Conditional
after one). **Code blockers apply to `technical`; the `product` verdict carries
`advisory: true`: the code checks only failing criteria there and the rest rests on the
model's classification.** A run with stage commits off (`commitStages: false`) or
that is not a checkout build can never reach GO: its evidence is bound to no commit,
which is a code blocker (a checkout run whose commits fail has no verified commit, the
same). The Test-stage failing criteria and live mutants stand unless the final refresh ran
and returned its own `cases` (and `mutation`): then they are merged with the Test stage's
per criterion. A criterion that failed in Test is cleared only when the refresh returned an
automated case for it and all its cases pass (one the refresh left out stays a Conditional
blocker, "not re-run in the final refresh"; one still failing is No-Go). The refresh's
mutation gap stands alone only when it covers the Test one (same scope, at least as many
mutants measured); otherwise the worse of the two applies. A refresh without `cases` keeps
today's rule (No-Go with no refresh, Conditional after one). `humanDecisionRequired` gains `Pending for a person, ...` lines and
the technical line says `judged on defects alone: GO`; its existing prefixes are
unchanged. **A consumer that read `readiness.technical.verdict` still gets the same
field with the same meaning; to benefit, read `defectVerdict` (falling back to
`verdict` when absent) and list `pending`.**

**3. `args.ciCovers`: checks your CI runs.** `"ciCovers": ["e2e", "visual"]` declares
checks the caller's own CI runs on the branch and this machine may not be able to
host (e2e on Windows, a visual baseline). When the run could not execute one, the
reason is `ci-covered` with that check's name and the result says `Covered by CI, not
run locally: e2e, visual`, with a reminder to confirm the CI result on the delivered
commit before merging; it never blocks by itself, and the workflow does not vouch for
the CI. A `ci-covered` reason naming a check that was not declared is an
`unverified-claim`. Names are 1 to 40 characters of letters, digits, spaces and
`. _ : / + -`, at most 12; anything else is ignored with a log line. Without the
argument nothing changes: such a check is unverified, as before. The result carries
the accepted list as `ciCovers`.

### Design-returned items (`/sdlc-feature`, always on)

The UX designer flags what it cannot settle and often recommends the fix. Those
items used to be written into `design.md` and then nobody owned them: builders
are told not to redesign, and no later stage read what the designer had
returned. They now come back in a section headed `## Returned items`, one line
each, in a form the workflow reads (and `None.` when there is nothing to return):

```
- **RET-1** — <what is unsettled> | fix: <recommended fix, or none> | criteria: AC-1, AC-3 | scope: within
```

A line is cut only at a `|` that opens a field (`| fix:`, `| criteria:`,
`| scope:`), so a `|` inside the gap or the fix (a union `A | B`) stays part of
that text. A `| word:` naming any other field, or a field given twice, still
makes the item unreadable.

Before Build the workflow classifies each item. Only the section is read, never
a fenced code block, and criteria are matched (case-normalised) against the
approved `spec.md`'s own ids. A short form matches a prefixed spec id (`AC-12` is
the spec's `HU20-AC-12`) when no other spec id has that tail or is that tail; an
ambiguous short form gates, naming the candidates. A cited prefix is never
dropped (`HU10-AC-2` does not match a spec's `AC-2`). Matched ids reach the
builders as the spec's id (upper-cased, as every match is), and the designer is
shown the spec's ids to cite:

- **A fix inside the approved scope** (`scope: within`, every criterion named is
  one of the spec's ids) is part of the builders' brief, built with exactly that
  fix and traced to its criteria. The lenses are told to verify it. It counts as
  built only when a builder lists its RET id in the structured
  `criteriaAddressed` field (a mention in the summary is not a claim); an item
  no builder lists, or one a builder declines in `notAddressed`, is the blocked
  gate `design.returned.unbuilt` — never silent.
- **A fix that changes scope** (`scope: changes`, no `scope:` at all, a criterion
  the spec does not have, or none) **stops the run before Build** with status
  `stopped` and the blocked gate `design.scopeChange`, naming each item and why.
  This is not an authorization gate and `autonomy.json` cannot open it: the plan
  was approved by a person, and only a person changes it (without `specDir` there
  is no committed spec to amend: the stop says to start a run with `specDir`). To **accept** a fix, add
  it to `spec.md` and `plan.md`, commit them and start a fresh run with
  `approvedPlan: true`. To **reject** it, list it in `spec.md` under
  `## Rejected design items` (one line per item: its RET id and why), commit and
  start a fresh run with `approvedPlan: true`: the design stage is told to read
  that section and not to return the same gap with that fix again.
- **An item with no fix** (`fix: none`) joins the plan gaps (`plan.insufficient`).
- **Anything the workflow cannot read is unparsed and stops the run before
  Build**, status `stopped`, gate `design.returned.unparsed`: the heading with no
  readable item and no `None.`, a bullet or table row in the section that is not
  an item, a `RET-n` named outside the section that no item defines, a repeated
  field or id, more than 30 items, or items "returned to the architect" in free
  text (the phrase counts only with item or gap context in the same sentence;
  "returned to the plan list" or "the planning screen" is UX prose and does not
  stop the run). The items are read from `design.md` as well as from the
  designer's reply, as a union, so a shortened reply cannot hide an item the
  builders will read in the file; a `design.md` that cannot be read in full is
  unparsed too. An unread design gap is a requirement nobody owns; a person fixes
  `design.md` (or settles the items) and starts a fresh run.

### One extra repair round for late findings (`args.externalRound`, opt-in)

The repair loop is bounded at 2 rounds (a team agreement; this does not change
it). A team review run after the workflow, or the CI result after a push, arrive
when those rounds are spent. `args.externalRound` is **off unless given** and
adds ONE separate round, with its own cap, without a new plan:

```json
{ "externalRound": { "findingsFile": "reviews/HU-22.md", "fromCi": true, "maxFindings": 8 },
  "ciCommand": "git push -u origin HEAD && ./scripts/wait-for-ci" }
```

- **Needs git.** The round runs only on a checkout build with stage commits and a
  run directory; otherwise it is refused with the gate `external.unsupported`.
  It is also refused (`external.afterCiRepair`) when the run holds a CI repair
  (`ci.repair_local`, `-pushed`, `-tampered`, `-uncommitted`, `post-unchecked`),
  including one replayed on a resume: that repair is code no lens read, and the
  verified commit never moves over it.
- **`findingsFile`** — a plain repository-relative path (no `..`, no leading `/`,
  no drive, no spaces, **no hidden segment** such as `.github/` or `.review/`; it
  must resolve inside the repository, be a regular file and be at most 64 KB; it
  is opened once and read through that handle). UTF-8 only: a UTF-16 byte order
  mark or NUL bytes are the gate `external.unreadable`. JSON: an array of
  findings or `{"findings": [...]}`, each
  `{"severity", "summary", "evidence"?, "file"?, "line"?, "lens"?}`. Markdown: one
  finding per bullet or numbered line with the severity in brackets,
  `- [Must Fix] src/a.ts:42 — what is wrong`; a line with no `[severity]` is not
  a finding and is counted in `ignoredLines`. The file is **untrusted data**: it
  is cut into bounded one-line fields, words a forged gate or policy depends on
  are removed (look-alike letters folded first), and the text reaches the
  builders and the re-verifiers inside a fence they are told is data. `file` is
  only a routing hint and must be a plain repository-relative path (otherwise it
  is dropped); `lens` is only a hint too. Only a blocking severity (Must Fix,
  Critical, Blocker, High) is repaired. The file is never part of a stage commit;
  its SHA-256 is recorded in `repairRounds.external.fileSha256`.
- **`fromCi: true`** — needs `args.ciCommand`. A red result of the command is one
  finding of this round **instead of** the one unreviewed CI repair. **The
  workflow never runs the command a second time**: re-running it on the repaired
  commit is yours to do, and until you do the CI result stays `red`
  (`ci.branch: external-round`, `repairRounds.external.callerMustRerunCi`). The
  same holds for any round whose repair is committed after a CI run, with a
  green CI too: `callerMustRerunCi` is true, `ci.coversDeliveredCommit` is false,
  and the gate `external.ciNotRerun` and a human-decision line say "CI passed at
  X; the delivered commit Y has not been run through CI". The
  legacy behaviour (one unreviewed CI repair, never re-run) is unchanged without
  `fromCi`.
- **`maxFindings`** — the cost cap, 1 to 20, default 8. Each finding costs a
  share of the repair, a re-verification and a refutation. The most severe go
  first (the red CI before any file finding); the rest are the gate
  `external.overCap`, counted there and listed for a person, never dropped
  quietly. Tokens cannot be metered from inside the workflow sandbox, so the cap
  is on what drives the cost.
- **Same integrity controls as the CI repair.** The commit guard (commits with no
  repository hooks) is set before a builder runs; git's own before/after
  snapshot of configuration, hooks, nested repositories, the root `.claude/`
  directory (hashed, less the run records) and refs gates a tampered repair
  (`external.repair_tampered`) and **nothing is committed**; more than 2000
  changed paths is treated as tampered (git status was cut short). A tampered or
  denied repair is left in the working tree and the Readiness stage does not
  commit either (as for `ci.repair_tampered`), so the filters and hooks it may
  have planted never run. The changed files are read from git, not from a
  manifest. A path on the deny list (any hidden segment such as `.github/`, the
  instruction files `CLAUDE.md` and `AGENTS.md`, lockfiles and package manifests,
  and the script `args.ciCommand` runs) is `external.repair_denied` and nothing is
  committed; a file that no build
  manifest names (a finding's own `file` widens nothing) is the gate `external.outOfScope` (outcome
  `out-of-scope`); a ref that moved is `external.repair_pushed`. Like the CI
  repair, this detects common tampering; it is not a security boundary against a
  builder with a shell, and a person reads the repair before pushing.
- **Never a new plan.** The approved `spec.md` and `plan.md` stay the contract.
  The builders are told to fix only what a finding names and never to widen scope
  (a finding that asks for more goes to `notAddressed`), and every re-verifying
  lens is told to start a finding with `scope widened:` when a repair did, which
  blocks the round whatever its severity. Nothing in the round approves a plan,
  skips the plan pause or starts a plan or a build; `specDir` runs still pause
  after Plan.
- **As strict as a loop round.** The builder repairs in its own change; the
  review **and security** lenses always re-verify it independently (plus the lens
  a finding names, and QA when the run writes evidence), each seeing every
  finding; a refuter checks what they raise. A round that does not close is
  `external.exhausted`, a repair that produces nothing is `external.noRepair`:
  the outcome in `repairRounds.external.outcome` (`closed`, `exhausted`,
  `no-repair-produced`, `tampered`, `denied`, `out-of-scope`, `pushed`,
  `no-blocking-findings`, `unreadable`, `unsupported`, `refused-after-ci-repair`,
  `already-spent`) is never better than what the lenses and git said.
- **A dead re-verifier is not a pass.** If the review or the security lens
  returns nothing, every finding of the round stays open (`external.exhausted`
  names the lens). A findings file that is readable but holds no finding in a
  recognised form is `external.unreadable`, not a clean review.
- **What an outside source wrote stays out of the model's way.** The Readiness
  prompt and the gates carry counts only; the text of what was repaired, not
  repaired and over the cap is in `repairRounds.external.unverifiedExternalData`,
  labelled as unverified external data, for a person.
- **With `resume`.** Resume a finished run with the same args plus
  `externalRound`: every earlier phase is replayed, the round runs live (as phases
  `Repair X-<hash>` and `Re-verify X-<hash>`), and Readiness is assessed again. A
  run takes one extra round: resuming with other findings is the gate
  `external.spent`; the same findings replay the recorded round.
- **`docPaths`** — up to 8 repository-relative directories (`["specs"]`), for a
  finding whose fix lives in a document: a stale citation, a section that no
  longer matches the code, a record of debt or of a decision. A file under one of
  them, and under the run's `specDir` (always), is repaired like code and is not
  `external.outOfScope`; the builders are told which documents they may change.
  Only documents count (`.md`, `.txt`): a script or a JSON file under a document
  directory is code and stays `external.outOfScope`. Never a file named
  `spec.md`, `plan.md`, `intent.md`, `design.md` or `mock.html`, at any depth
  (the approved contract, this feature's or another's: see the next section),
  and never a path the deny list refuses (hidden directories, CI, hooks,
  manifests), whatever `docPaths` says.
  Without `docPaths` only the spec directory's own documents count. Before this,
  a repair that edited any document no build manifest named raised
  `external.outOfScope`, so a review whose blockers were all in `specs/` could
  not be repaired by the round. The workflow does not decide which findings are
  documentation: a caller that used to keep spec-only blockers out of the
  findings file (Hay Mesa's `ronda-extra.mjs`, `soloSpecs`) now puts them in it.
- **A findings file may sit in a git-ignored directory.** The stage commits leave
  the findings file out; naming an ignored path in the exclusion made `git add`
  stop ("The following paths are ignored by one of your .gitignore files") with
  nothing committed, so the repair stayed uncommitted
  (`repair-uncommitted`) and so did the Readiness commit. A path git ignores is
  now not named in the exclusion (it is never added anyway).

### A repair never edits `plan.md` or `spec.md` (every repair round, the extra round and the CI repair)

`plan.md` and `spec.md` are the approved contract, and a resume builds only from
the plan the Plan stage recorded: "A changed plan.md is not accepted on a
resume". On Hay Mesa HU 8 Repair 1 amended `plan.md` to settle a finding that
named it, and the extra round then could not start. So:

- The repair builders are told `plan.md` and `spec.md` are read-only in a repair.
  A finding that the plan says something the change contradicts, that a step
  cannot be done as written or that it is stale is settled as a **plan
  amendment**: a section headed "Plan amendment" (or "Enmienda al plan") in
  `<specDir>/decisiones.md` (the file the deciding agents already write their
  decisions to), naming the plan section it supersedes, what holds now and why.
  An amendment that drops or weakens an acceptance criterion is not the
  builder's to make (`notAddressed`).
- The re-verifying lenses are told an amendment closes such a finding when the
  code, the tests and the amendment agree, even though `plan.md` still carries
  the old words, and that an amendment that weakens a criterion is a finding.
- **Enforced in code**, not only asked: after a repair's builders run (a repair
  round, the extra round, the CI repair) and before anything is committed,
  `plan.md` and, in an approved run (`approvedPlan`), `spec.md` are hashed. A
  file that no longer matches the hash the Plan stage recorded is
  1. **saved** first, to `<run dir>/plan-edit-<label>.md` (`spec-edit-<label>.md`),
     so the builder's text is not lost;
  2. **put back byte for byte from git**: the blob of the file in one of its last
     40 commits whose sha256 equals the recorded hash (a CRLF checkout of an LF
     blob counts), else the text the run holds when it hashes to the recorded
     hash. The text is relayed only in a second call, for a file git could not
     restore. Nothing is written that is not the recorded file, so a plan of any
     size (the old 64 KB render limit does not apply) and a CRLF plan restore
     exactly. The round records `planEdit: "reverted"` and `contractEdits[]`
     (`file`, `outcome`, `saved`, `decisionsChanged`) in `repairRounds.rounds[]`,
     in `repairRounds.external.round` for the extra round, and in `ci` for the CI
     repair;
  3. **left out of every commit of the run when it cannot be restored**: the
     edit stays on disk, the round records `"unrestorable"`, the file is excluded
     from that repair's commit and from every later one (the next round's specs
     commit, the CI repair, Readiness), so the next resume is not stopped by a
     committed edit, and the existing gate `plan.edited` (`spec.edited` for
     `spec.md`) is raised, also after a CI repair and when a resume replays the
     round.
  If the guard's bridge step itself returned nothing, the round records
  `"unchecked"`: no edit is claimed and no gate is raised (the plan hash is still
  re-checked after the re-verification), and `humanDecisionRequired` says the
  guard did not run.
  A repair that wanted the edit must also have written the amendment. Every
  reverted or unrestorable edit adds a line to `humanDecisionRequired` with the
  saved copy's path, and says so when `decisiones.md` did not change (what the
  builder wanted is then recorded only in the saved copy). Changed means its
  bytes differ from `HEAD`'s, ignoring line endings (a CRLF checkout of an LF
  blob is not a change); another builder's unrelated edit of it counts.

### Security findings that a label would leave out of the repair loop (`args.securityBlocks`, opt-in)

The loop repairs a finding by its severity word (Must Fix, Critical, Blocker,
High) or its subject (a surviving mutant, a plan step not done). The basis a lens
gives (`blockingBasis`) only ever demoted a finding (`new-case`). On Hay Mesa HU 8
the security lens found, in the first Review, both defects that later made
Readiness say no-go (a repeated migration step copying one business's data to
another: `invariant`, labelled Medium; a fallback name written by one business
shown to another: `listed-case`, labelled Low), their refuters confirmed them, and
neither reached a repair round because neither was labelled Must Fix. They were
not found late: they were found early and not taken.

With `"securityBlocks": true` a confirmed finding blocks, and is repaired and
re-verified like any other, whatever its label, when its basis is `security` or
`invariant` (any lens), or when it comes from the security lens and its basis is
`listed-case`, `regression`, `data`, `money` or `production`. The basis is the
lens's own claim: the refuter confirms the finding, not the basis. A Nit or an
Informational finding never does; a finding with no basis or a `new-case` one is
unchanged. It is the same predicate the verdict uses, so a security finding left
open is a defect No-Go at Readiness, not a Should Fix. Default off; without it
nothing changes. It must be a boolean (`"true"` is ignored, with a log line).

**What this does not do, and the contract for a caller that wants more.** The
workflow runs its own lenses before the repair loop; a caller's team review or
boundary prober (Hay Mesa: `correr-hu.mjs revisar` and `probar`) runs after the
workflow ends, so its findings can only enter through `externalRound`, as one
extra round. Running a caller command inside the cycle would need the CI
command's launcher generalised to a second command (its own start record, nonce
and resume rules), which this change does not do. A caller can get the same
effect without it: run the review and the prober once the workflow has stopped,
write one findings file, and resume with `externalRound.findingsFile` (and
`docPaths` for the specs); with `securityBlocks` the findings the workflow's own
lenses raise are already repaired in the 2 rounds.

### Before you trust an unattended run

```bash
node "${CLAUDE_PLUGIN_ROOT}/tools/init.mjs" --project my-service
```

or `/sdlc-suite:init my-service` inside a session. Run it once in the target
repo, from the repo root. It scaffolds four things, checks a fifth, and reports
each on its own line. `<n>` below stands for a measured count — init prints
what it actually copied rather than a number typed into a document:

```
  [created] .claude/memory/my-service/  <n> files, <n> directories
  [created] .claude/autonomy.json       validated: 6 decide (5 on), 8 act (0 on)
  [created] .claude/CLAUDE.md           routing policy installed from ROUTING.md
  [created] .claude/runs/.gitignore     run state excluded from version control
  [warn]    .claude/settings.json       no permissions.allow entries found — …
  ready: 4 created, 1 warning
```

`--check` reports readiness and writes nothing, which is what belongs in CI or
in a pre-run gate. Exit codes are the interface: **0** ready, **1** not ready,
**2** usage error. Read the exit code, not the last line.

Re-running is safe — the second run reports `[exists]` and changes nothing. An
existing `autonomy.json` or `CLAUDE.md` is never overwritten; those are the
adopter's decisions once made, and the routing policy is appended under a
marked section instead.

**Why each of these matters** — the failure mode, not the mechanic:

1. **Memory root.** Every agent reads and writes `.claude/memory/<project>/`. In
   a fresh repo that tree doesn't exist and nobody is watching the write fail:
   an adopter runs `/sdlc-suite:sdlc-feature`, every agent in the run is told to
   record durable context, every write goes to a directory that is not there,
   and the run reports success. init copies `memory-template/` into place, and
   `init --check` fails and names the directory if it later goes missing.
2. **Autonomy policy.** Without `.claude/autonomy.json` every gate reads
   not-authorized and the run reports itself degraded — correct, but it blocks
   decisions it was meant to be allowed to make. init installs the default and
   validates it against `autonomy.schema.json`. A policy that is *present and
   invalid* is reported as an error, not as absent: those are different states,
   and a typo'd gate name silently revoking authorization is exactly what the
   schema exists to catch.
3. **Routing policy.** `ROUTING.md` binds the *caller*. The `orchestrator` agent
   ships its own dispatch table, but that table only fires if something invokes
   the orchestrator — which is the recursion the routing policy exists to break.
   init installs it into `.claude/CLAUDE.md` between markers.
4. **Run state.** Workflows write a directory per run under `.claude/runs/`:
   phase artifacts, `failures.jsonl`, `outcome.json`. That is a transcript of
   what agents returned about the repository under review, and it is not a build
   input. init writes the `.gitignore` that keeps it out of version control.
5. **Permissions.** Every Bash/Write call that would prompt interactively fails
   or stalls headless, and a stall in an unattended run is the worst outcome
   available. init **checks and warns, never writes**: the right allowlist
   depends on this repository's own build and test commands, and guessing one
   would silently widen what agents may run here. Put a broad enough
   `permissions.allow` in `.claude/settings.json` yourself;
   `/fewer-permission-prompts` generates a starting allowlist from your
   transcripts.

**One pre-flight step init cannot do for you:**

- **MCP auth.** Interactively-authenticated MCP servers (Atlassian/ADO,
  Confluence) may be absent in headless runs. Any workflow step that reads a
  ticket or posts a status comment depends on them — verify with a throwaway
  `claude -p` that reads one ticket before scheduling anything that assumes it
  works. Nothing in init can test this without credentials it does not have.

`/sdlc-suite:install-routing` remains the command for the four instance
questions — which trees are live here, the canonical edit path, the project
name, and the target harness. init installs the routing policy; that command
records the answers that make it apply to this codebase.

## Two things here are not verified

Stated plainly so you don't find out at 3am:

- **Intra-plugin reference resolution.** Whether a sibling skill resolves bare or as `sdlc-suite:*` from inside a plugin is untested — surveyed plugins either omit a `skills:` frontmatter field entirely or reference siblings by file path, so there's no established precedent to copy. This suite is written to work either way: frontmatter lists bare names, `tools:` declares `Agent(qa-runner)` **and** `Agent(sdlc-suite:qa-runner)`, and each agent body explicitly loads its preloaded skills at task start rather than trusting the frontmatter. `agentType: 'sdlc-suite:*'` in the workflow scripts follows the documented registry form. Run `/sdlc-suite:registry-audit` after installing — that's the check.
- **MCP auth under `claude -p`.** Documented as a pre-flight above; not run.

### What autonomy does not change

- No agent certifies its own work. That's a self-certification ban, not a confirmation gate, and the policy doesn't touch it.
- The honesty bar goes **up**, not down. Nothing gets upgraded from "could not verify" to "verified" because no one will ask, and a degraded run (tool failed, suite never executed, MCP unauthenticated) says so at the top level of the result.

## Running on a local HALO endpoint

HALO serves an Anthropic-compatible `/v1/messages` (streaming, `count_tokens`, tool use), so Claude Code can drive this suite against a local Qwen3.8-27B. Every agent here uses `model: inherit`, so whatever model the session runs is what the agents get; there is no pinned hosted model to override.

```
halo serve --model Qwen3.8-27B-UD-Q4_K_XL.gguf --backend vulkan --ctx 131072 --parallel 2
ANTHROPIC_BASE_URL=http://127.0.0.1:8080 ANTHROPIC_API_KEY=x \
  ANTHROPIC_MODEL=Qwen3.8-27B ANTHROPIC_SMALL_FAST_MODEL=Qwen3.8-27B \
  CLAUDE_CODE_MAX_CONTEXT_TOKENS=131072 claude
```

- `--parallel 2` matters: Claude Code sends a small title/summary request alongside the main one, and the second slot serves it.
- Set `CLAUDE_CODE_MAX_CONTEXT_TOKENS` to the `context_length` that HALO's `/v1/models` reports; Claude Code assumes 200k for unknown models otherwise. An explicit `--ctx` that HALO cannot honour is now a startup error instead of a silent clamp, so if it starts, the window is real.
- 128k of KV in fp32 needs a large pool; `HALO_KV_FP16=1` (or `HALO_KV_TYPE=q8`) halves or more of that and is required for 256k. These are opt-in and were not benchmarked when written.
- **Caveat:** a 27B Q4 model follows the long, strict agent definitions less reliably than the hosted models. Start with one or two low-risk agents or workflows as an acceptance test before relying on the full routing policy, and remember the implementer-never-certifies rule still applies to whatever the local model reports.
