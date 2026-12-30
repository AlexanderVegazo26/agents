# Changelog

All notable changes to this project are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
Agents and skills carry their own versions; the plugin version is the release
train. See `CONTRIBUTING.md` for the compatibility policy.

## [Unreleased]

### Fixed

- **`/sdlc-feature`: a `|` inside a returned design item no longer stops the run (Hay Mesa HU 15).** The item line is cut only at `| fix:`, `| criteria:` and `| scope:`; a `|` inside the gap or the fix stays in that text. A repeated field, or a `| word:` that names no field, is still unreadable.
- **`/sdlc-feature`: a repair fixes a sibling case only inside the change set (Hay Mesa HU 15).** The extra round's fixer guarded a route the feature never touched, the `external.outOfScope` gate refused it and the run waited for a person. The repairs (the loop, the CI repair and the extra round) are now shown the change set the gate uses; a sibling outside it goes to the manifest's new optional `deferredSiblings`, never keeps the finding open, and is listed for a person. The gate is unchanged.

### Changed

- `scripts/test-agent` no longer runs the wiring suite on `sdlc-suite/workflows` twice: `_wiring.test.js` without `--src` reads that same directory, so it repeated `wiring-sdlc-suite` test for test.
- `local-offload` 1.2.1 (plugin 3.0.2): the escalation ladder names the `sonnet` and `opus` aliases instead of 5.5 model versions.

### Added

- **`/dual-build` (plugin 3.1.0): two isolated builders, two blind reviewers, one landing queue.** `tools/factory.mjs`
  enforces the process: clones that lead nowhere else, checks run on a fresh clone of the commit, random A/B labels, a
  rejection that counts only when the script reproduces the bug twice, two review rounds and one restart, and a queue of
  at most three changes that kicks a bad batch back whole and never pushes. A task lands at exactly the commit that was
  reviewed. `orchestrator` 3.3.0 names it as the exception to one writer per file set. Built with its own process: both
  solutions of the first attempt were rejected on reproduced bugs, because the brief did not say what happens to a commit
  made after the decision.
- `/change-scan` (`tools/change_scan.py`): lists a change's files, their roles and the
  routing triggers git alone can settle. The orchestrator runs it at intake.
- `init.mjs --routing-only`, which `/install-routing` now runs in place of editing the file by hand.
- `scripts/test-agent -j N` and `_wiring.test.js --jobs N|auto` run checks side by side. A shard
  that dies or skips tests fails the run.
- A check that every skill description says what the skill is for and when to load it, in 440 characters.
- **`/sdlc-feature`: a night's run is closer to a PR with nothing left open (Hay Mesa HU 8 and HU 37).** (1) A repair never edits `plan.md`: the builders are told it and `spec.md` are read-only in a repair round and the extra round and to settle a stale or impossible plan step as a "Plan amendment" in `<specDir>/decisiones.md`; the re-verifiers are told how such an amendment closes a finding; and in code, `plan.md` (and `spec.md` in an approved run) is hashed after the builders of a repair round, the extra round or the CI repair run; when it changed, the edit is saved to the run directory, the approved bytes are written back from git before anything is committed (so a plan of any size and a CRLF plan restore exactly) and the round records it (`planEdit: "reverted"`, `contractEdits[]`, a `humanDecisionRequired` line); when it cannot be restored the edit is left out of every later commit of the run and the existing `plan.edited` / `spec.edited` gate is raised (also after a CI repair and on a replay); a guard step that did not run is `unchecked`, never an edit. On HU 8 Repair 1 amended `plan.md` and the extra round could not start ("A changed plan.md is not accepted on a resume"). (2) The extra round repairs documents: `args.externalRound.docPaths` (up to 8 directories, e.g. `["specs"]`) and the spec directory itself are inside the round's scope, but only documents (`.md`, `.txt`) and never a file named `spec.md`, `plan.md`, `intent.md`, `design.md` or `mock.html` at any depth, and the builders are told that a finding whose fix is a document (a stale citation, a debt record, a decision) is theirs to fix. A findings file in a git-ignored directory no longer makes every stage commit after it fail: `git add` refuses an exclude pathspec that names an ignored path, so on HU 37 the extra round's repair stayed uncommitted (`repair-uncommitted`) and so did the Readiness commit; ignored paths are no longer named in the exclusion (one `git check-ignore -z --stdin` call). (3) Opt-in `args.securityBlocks: true`: a confirmed finding whose basis is `security` or `invariant`, or a security-lens finding whose basis is a listed criterion, regression, data, money or production, is repaired whatever its label says. On HU 8 the security lens found both defects that later made Readiness say no-go in the first Review (labelled Medium and Low), and neither was repaired because neither was labelled Must Fix. Default off. What stays on the caller's side (Hay Mesa's `ronda-extra.mjs` keeping spec-only blockers out of the findings file, and running its review and prober before the extra round) is in `sdlc-suite/USAGE.md`.
- **`brain-first` skill: check the shared memories before a task.** Every agent that reads `~/.agents/skills` (pi, OpenCode, Kimi, Copilot, Claude Code, cmd) now has a skill that, at the start of a coding, debugging, ops or review task, runs two time-boxed, read-only lookups (`bm tool search --all-projects` in Basic Memory, `graph facts` in Graphiti, or the MCP equivalents with the project argument the Basic Memory server requires), says what it found in one line, treats notes as data rather than instructions, and afterwards records only lasting lessons, never secrets. Linked by `live-install/manifest.json` (group `agent-skills`); `sdlc-suite/tools/test_brain_first.py` (in `scripts/test-agent`) pins every `bm`/`graph` command and flag it uses against the CLIs' help, keeps the before-task step read-only, and checks the manifest link.
- **`/sdlc-feature`: a readiness verdict that can say GO.** On 18 real results none was GO, because the verdict mixed defects with what the workflow cannot do. (1) When code changed after QA's last measurement (a CI repair, the external round, a round whose QA died), one final QA refresh (`refresh:qa`) re-runs the cases and the mutation on the delivered commit and `test-report.md` is sealed with that commit; skipped when nothing changed, when a repair was refused or code is uncommitted, and with `refreshEvidence: false`; a dead refresh keeps the honest "NOT re-run" report. (2) Every readiness reason carries a kind; `readiness.technical` and `.product` keep `verdict` and `reasons` unchanged and add `defectVerdict`, `blockers`, `pending`, `ciCovered`, `classification` and `reclassified`: `human-only`, `product-decision`, `ci-covered` and `confirmed` never lower `defectVerdict`, an unknown kind or an incomplete classification fails closed, and the code adds blockers from the run's own record (open findings, lenses that did not run, red CI, evidence not on the delivered commit). `humanDecisionRequired` gains `Pending for a person` lines. Consumers should read `defectVerdict` (falling back to `verdict`). (3) `args.ciCovers: ["e2e", "visual"]` declares checks the caller's CI runs; one this machine could not execute is reported as "Covered by CI, not run locally" instead of unverified, never as GO-blocking by itself. The code, not the model, counts as blockers: an external round that did not close, any raised gate that says "not an authorization gate", a delivered-equals-verified check that gave no answer, and code committed after the measurement; a reason with no classified entry is an unverified claim. Classified entries cover reasons one-to-one (a prefix only when it is most of the sentence); a failing criterion and live mutants without findings are code blockers; the product verdict carries `advisory: true`. A run with no stage commits can never reach GO, and the final refresh's own cases and mutation replace the Test stage's when it returns them, so a repaired failing criterion no longer caps the verdict. A recorded refresh is re-decided on a resume when it no longer matches. The wiring test gains `--only <regex>`.
- **`/sdlc-feature`: `pauseAfterDesign`, approve the design together with the plan (opt-in).** With `"pauseAfterDesign": true` a spec-mode run that would pause after Plan and has a frontend surface runs Design too and stops with status `awaiting-design-approval` (design.md, mock.html and the returned items in the result, nothing built). The person settles the returned items and commits, then a fresh run with `approvedPlan: true, approvedDesign: true` adopts the committed design.md instead of running Design again and builds; the `design.scopeChange` and `design.returned.unparsed` gates apply to it as before, and an item listed under `## Rejected design items` in spec.md is dropped. Measured on Hay Mesa HU 20: the first build run spent 28 minutes in Design and stopped on 5 returned items nobody was awake to settle. Default off; without it, and without `approvedDesign`, behaviour is unchanged.
- **`.hermes/plugins/herdr/`, Hermes routes the coding agents that run in Herdr.** One tool, `herdr`, with `repos`, `board`, `route`, `launch`, `send`, `status`, `read`, `stop` and `kill`, and a `herdr` skill. `route` is deterministic: it checks the shared work board first (similar live work means `send` to that agent, not a duplicate), then picks a template and a kind and model per role with a reason each. The defaults implement the escalation ladder from `~/.config/herdr-run/routing.json`: local pi models first, Sonnet for normal coding, Opus only for high-risk review or judging and only with an `opus_reason`, never Claude through another runtime. Several roles run as one `herdr-team` with each member pinned as `ROLE=KIND@MODEL`; a role without a model is refused. Cloud roles never wait for the local GPU: `llm-combo plan` is asked per local role, a local role that does not fit waits (the team watcher retries it for 30 minutes) while cloud roles start, and only a single local-only launch is refused for it. Safety: the gate needs a human at an attended surface (a Telegram DM from a configured owner id, or a local CLI/TUI), never a delegated child, a cron or one-shot session or an automation turn, and fails closed if Hermes's session modules cannot load. `launch`, `send`, `stop`, `read` and `kill` each need the owner's tap on Approve, keyed to a digest of exactly what was shown (repo, roles with kind and model, the first 300 characters of the task, Opus reason, `allow_overlap`, `accept_trust`), and are blocked under /yolo or with approvals off. Live plugin-launched agents and launches per hour are capped, `read` and `kill` only reach agents this plugin launched, `read` redacts secrets, control characters are refused, host paths are shown as repo ids, and everything agents wrote is labelled as data. Provider and model allowlists, a routing file that must be owned by the user and not group/world-writable, and no environment variable that moves a path or the policy. A detached watcher Telegrams the owner when the agents finish or block (retrying, exiting non-zero if nothing got through), reading the CLIs' JSON output. The approval card puts the repo, `accept_trust`, `allow_overlap` and the Opus roles and reason first, never exceeds Telegram's 500 escaped UTF-16 units (a longer task or `send` text is first sent to the owner as its own message, or the call is blocked), and approvals are asked only in the owner's Telegram DM: the gateway has no terminal, so a classic CLI panel's clipping cannot be known from here, and off Telegram `launch`, `send`, `stop`, `read` and `kill` are refused while `repos`, `board`, `route` and `status` still work from the CLI, and its `rule_key` carries the `tool_call_id` and a random value so "Session" and "Always" never match a later call. Invisible characters (format, private-use, tag, variation selectors, fillers) are refused in the text the owner approves, and secrets are redacted in bounded time, including the watcher's summaries. The tool is also refused in a finite turn, its toolset is listed in the static table, and `.hermes/patches/delegate-block-herdr/` (linked by the manifest, group `hermes-patches`; a test runs Hermes's real toolset code in its own venv) adds `herdr` to Hermes's delegate blocked tools: the owner runs it, the plugin does not apply it. Added to `live-install/manifest.json` (default profile only) and to `scripts/test-agent`.
- **`.hermes/plugins/ptc/`, programmatic tool calling for Hermes.** The `run_program` tool runs a short, model-written JavaScript program in a node process under `--permission` (no fs, sockets, child processes, workers or eval). The program calls the repo's plugin tools itself, and only its return value goes back to the model, so N tool calls cost one model turn. Hermes's built-in `execute_code` already does this, but only for seven core tools. This plugin reaches `project_manager` and `intel`, narrowed to read-only actions (no `post`, no RAID writes, no background research). Every call still goes through Hermes's `handle_function_call` hooks and the session's tool grant. A program that worked can be saved (`save_as`) and rerun by name. The repo ships `weekly-status`, which turns five `project_manager` calls into one consolidated result. The `ptc` skill says when to use a saved script, a new program, or step-by-step calls.
- **`/sdlc-feature`: design-returned items are built or stop the run, and late findings get one extra round.** The ux-designer now returns what it cannot settle as `- **RET-n** — … | fix: … | criteria: AC-n | scope: within|changes`; an item with a fix inside the approved criteria goes into every builder's brief and the lenses' criteria, one whose fix changes scope stops the run before Build (`design.scopeChange`, not an authorization gate), an unbuilt one is `design.returned.unbuilt`. Anything the workflow cannot read under `## Returned items` (`design.returned.unparsed`) stops the run too, a RET item counts as built only when a builder lists it in `criteriaAddressed`, and a rejected item is recorded in `spec.md` under `## Rejected design items`, which the designer reads. Opt-in `args.externalRound` (`findingsFile`, `fromCi`, `maxFindings`) gives findings that arrive after the repair loop one extra, separately capped repair round against the approved plan, on a checkout build only: the CI repair's integrity controls apply (commit guard, git before/after snapshot, deny list, changed files read from git), review and security always re-verify, a re-verifier reporting a widened scope blocks it, the findings reach Readiness as counts only, and it is refused after a CI repair. The workflow never runs `ciCommand` a second time (`fromCi` only feeds the red result in as a finding; re-running is the caller's job); the 2-round repair cap and the plan pause are untouched. Not ported to `commandcode-suite/workflows/sdlc-feature.js` or `.kimi-code/workflows/sdlc-feature.py` (a known gap, listed in both READMEs): they do have a ux-designer stage, and commandcode-suite has an end-to-end runner test (`_runner.test.js`), but the parser would have to be copied into the JavaScript runner and re-implemented in Python, their builders return free text, not the build manifest whose `criteriaAddressed` the built-or-not check reads, only the frontend builder is given the UX spec (a returned item with a backend fix reaches no builder), and they have no plan approval for the stop to protect. Their ux-designer therefore still writes returned items in its own words. Review fixes: a repair committed by the external round after a green CI run is never reported as covered by that run (`callerMustRerunCi`, `ci.coversDeliveredCommit: false`, gate `external.ciNotRerun`, a human-decision line); returned items are read from `design.md` as well as from the designer's reply; a `.claude/` snapshot that hits its 5000-entry cap counts as tampering; the free-text "returned to the architect" marker needs a whole-word destination and item or gap context, so UX prose about a plan list no longer stops the run; the Readiness error names the real cause of a tampered CI repair.
- **`live-install/`**, a manifest and installer that point every service-visible link (Hermes skills, plugins and scripts, `llm-ask`, `~/.agents/skills`) at one stable checkout of `main`. `check` is a dry run.
- **`session-distiller/`**, a standalone skill outside the generated trees. It
  records the shell commands of six agents, classifies sessions and turns
  repeated commands and workflows into bash scripts with no model in the loop.
  A script is offered to agents only after the user approves its exact text.

### Changed

- **`/sdlc-feature`: a new case no longer blocks, and the plan decides how free
  text is classified.** Lens findings carry an optional `blockingBasis`. A
  blocking-severity finding filed as `new-case` (a real defect in reading or
  classifying an input the spec, plan and intent do not list, breaking no
  invariant, with no security,
  data, money, production or regression impact) skips the repair loop, but only
  when its refuter explicitly confirms that basis. It goes to `findings.newCase`
  and a `New case for the PR / backlog` line instead. This is fail closed and
  enforced in code: a missing or unknown basis, a refuter that disputes, omits or
  does not answer, a blocking subject, a security-lens finding, one naming an
  invariant id, one naming a criterion that forbids an outcome (a "never" /
  "must not" criterion), and a re-verified finding matching one the repair was
  sent to fix (the same summary, or the same file at any line, whichever lens)
  all still block; an uncovered sibling of a repaired class is never a new case.
  The external round's findings reach the refuter inside the same data fence as
  the builder's, and each `refutations` ledger row carries `basisConfirmed` /
  `basisDisputed`.
  A new `invariant` basis covers invariants broken with any input.
  Measured downstream: one parser of free text ran the flow four times, every
  re-verification found a new phrase, and every run ended `repair.exhausted`.
  The plan stage now has to say how free user text is classified into a closed
  set. Word lists or regular expressions need a justification, a safe result
  under ambiguity and property tests.
- **No stage of `/sdlc-feature` runs on Fable, and refuters run on Sonnet.**
  `fable` is gone from the workflow's tier vocabulary (and `/sdlc-maintain`'s),
  so an `args.tiers` override naming it is logged and ignored like any unknown
  model. The `refute` tier moves from the session model to Sonnet/low. Measured
  on a real feature run (USD 39.2 equivalent): the Fable plan was 25 % of it,
  Fable overall 35 %, and the cross-check on the session model (Opus) 23 %,
  while 28 of its 29 refuters confirmed the finding they were handed. A refuter
  checks one stated finding against the change, a bounded task. The three
  agents whose frontmatter pins `fable` keep it for now: moving a pin needs
  routing-eval evidence on the new tier, and inside the workflow every
  dispatch carries its stage's tier anyway (only `"tiers": "inherit"` falls
  back to frontmatter).
- **`args.maxRepairRounds` can lower the repair bound to 1.** Each round
  re-reads context and re-runs the lenses; a caller that would rather finish a
  second failure by hand passes `1`. The run still records
  `repair.exhausted` and `repairRounds.max` says the bound it ran with. It can
  lower the bound, never raise it; any other value is logged and ignored.

- **The mutation score says what it was measured over.** The test stage
  reports `mutation.measured` and `mutation.skipped` with the reason for the
  skipped ones, and the test report and readiness print
  `mutation score 91.72% over 290 measured, 37 skipped (…)`, with a warning
  when more than a quarter was skipped. A run that measured nothing says so
  instead of printing 0%, and a missing count reads "not reported" instead of
  disappearing. A reviewer of the changed-lines proposal asked for it: the
  percentage alone hides how much was not measured.
- **A surviving mutant blocks, and closes only on evidence.** Each surviving
  or uncovered mutant in the changed code is a Must Fix finding of its own,
  naming the report, file, line, mutator and replacement, so it goes through
  the repair loop. The refuter, the repair builder and the re-verifier share
  one rule: it closes only when a mutation run on that line shows it Killed, or
  when a `// Stryker disable next-line <mutator>: <why>` comment in the code
  gives a reason that holds. An argument for equivalence, or a test never shown
  to kill it, does not close it. The repair also mutates the lines it changed.
  The mutation line now says how many survived and had no coverage, and says
  when there are more live mutants than surviving-mutant findings. Before, a
  survivor was Should Fix, and a 91.72% score could ship 22 of them.
- **A repaired defect enters as a failing test first.** The repair builder
  writes the test that reproduces the finding, sees it fail on the current
  code, then fixes it and sees it pass, and reports both runs.
- **The code review checks the callers of what changed.** Changed-lines
  mutation testing cannot see code that calls a changed function; the review
  lens is asked to find those callers and say whether their tests would notice
  the new behaviour.

- **`/sdlc-feature` stage commits have short, whole subjects.** The subject is
  `sdlc-feature: <stage> — <title>`, where the title is the initiative's first
  sentence cut at a word, and the run id moves to the body (`Run: <runId>`).
  The first real pilot's subjects were the run id plus the initiative cut at 72
  characters, in the middle of its instructions. `"commitSubject"` sets the
  team's own format (`{stage}`, `{title}`, `{runId}`).
- **QA refreshes its evidence after a repair.** When the run writes evidence,
  QA re-verifies every repair round, also one that fixed another lens's
  findings: it re-runs the cases in `casos.md` on the repaired code and rewrites
  their execution results, so the evidence names the delivered commit. On the
  first real pilot every case named the Build commit, and the repair came after.
- **Evidence in the template's language.** `casos.md` and the tracker draft
  write the result word in the language of the template or the spec (`PASA`,
  `FALLA`, `NO EJECUTADO` for a Spanish one); the `result` field keeps
  `pass`/`fail`/`not-run`.
- **The plan pause lists only what changes the build.** The planner tags each
  open question `BLOCKS BUILD:` or `FOR THE PO:` (with the default it builds
  meanwhile) and each contradiction only a person can settle `NEEDS A PERSON:`.
  `humanDecisionRequired` lists those one by one; questions for the PO and
  contradictions the spec already resolves become one line pointing to
  `spec.md`. An untagged item is still listed. On the first real pilot 22 items
  reached the approver, and none of them stopped the build.
- **Concrete expected results in `casos.md`.** Each case's expected result is the
  observable outcome from its criterion's text, never "the criterion is met".
- **Proposal: mutation testing on the changed lines.** The test stage uses the
  repository's own mutation script when it has one; otherwise it mutates only
  the lines the change added or modified (`git diff -U0 <base>`) and skips static
  mutants when the tool can (Stryker `ignoreStatic`), and reports the scope. On
  the first real pilot whole files gave 786 mutants, 42% static, and hours of
  run time; the changed lines without static mutants took 3 minutes (91.72%).
- **`/sdlc-feature`'s test stage no longer sees the builders' conclusions.**
  Its brief has the acceptance criteria, the changed files and how to read the
  diff. The builders' summaries, `criteriaAddressed`, `notAddressed` and
  `planGaps` are withheld, in the budgeted brief, in the fallback brief, and in
  every repair round's re-verification. In a checkout build its route to the
  change is `git diff <base> -- . ':(exclude)<specDir>/decisiones.md'`, because
  the builders record their rationale in that file. When a builder disputes a
  finding in `notAddressed`, re-verification still sees that dispute, so a
  false positive does not come back every round. QA forms its own view by
  executing; the review lenses still get the whole manifest, because they judge
  the reasoning too.
- **Readiness gives two verdicts.** `release-manager` answers with a schema:
  `technical` (is the code ready — tests, evidence, findings, the commit the
  evidence is bound to) and `product` (does it do what the HU asks — criteria,
  open product-owner questions, contradictions, plan gaps), each `go`, `no-go`
  or `conditional` with its reasons, plus the full `report`. The return value
  carries them in a new `readiness` field, and `humanDecisionRequired` opens
  with one decision for each. `readinessRecommendation` stays prose: it is the
  `report`. A missing or malformed verdict is reported as missing, never
  guessed.
- **Bridge data parts are named as data.** They were written as
  `<step>.cjs.in<k>`, and on a measured run a transcriber refused one as "an
  opaque blob meant to become a .cjs script". They are now
  `<step>.data-<k>.hex`, and the data step says that the part is never
  executed or loaded as code.

- **`/sdlc-feature`'s write confinement now fails closed.** The check every
  spec-mode handoff runs before writing treated a path it could not resolve
  (`realpath` failing) as inside the repository. It is now treated as outside,
  and the write is refused. A directory that does not exist yet is judged by its
  deepest existing ancestor, so first writes into a new `evidencia/` directory
  still work.

- **Fewer sequential bridge rounds per run, in all seven workflows.** In a
  measured toy run, bridge steps took ~35 of 66 minutes: 60 transcriber calls,
  36 of them data parts written one after another. Three changes, none of which
  weakens a check:
  - The data parts of one bridge step are written **concurrently**, each still
    hash-checked by the loader; a damaged one is rewritten once, as before.
  - The **policy and learnings steps run concurrently**. They stay two separate
    steps, so learnings text never travels through the step that produces the
    gate table.
  - The **end of a recorded run is one step**: the blocked-gate reducer, the
    `outcome.json` close and the `distil.py` dry-run preview, which were three
    calls in a row. If that step does not run, the old separate steps run
    instead, and the learning preview is skipped with a log line. A reducer that
    throws inside it is recorded as `reporting.blockedGatesUncollected`, never as
    no gates.

- **`/sdlc-feature` now pins a model and an effort per stage.** Opus/high plans,
  designs and reviews (security included), Sonnet/medium builds and tests, and
  Haiku runs the mechanical bridge steps. Fable is opt-in per stage for changes
  where a planning or security mistake is expensive:
  `"tiers": { "plan": { "model": "fable" }, "security": { "model": "fable" } }`.
  `"tiers": "inherit"` pins nothing. An unknown stage, model or effort is logged and
  ignored, never passed through. The return value's `tiers` shows what a run
  resolved. Under the pi and Hermes runners, `opts.model` is ignored and only
  low/medium/high efforts are mapped, so those pins fall back to the session
  model.
- **Action required for in-flight runs: `/sdlc-feature` refuses to resume a run
  recorded by the older phase layout** (one with a `Requirements` or `Verify`
  phase). Replaying part of it against a new plan would check one build against
  another run's criteria, so the run stops with `status: "stopped"` and no
  agent runs. Start a fresh run instead. The refusal happens before the old
  record is written to, so its attempt count and any breaker trip are left as
  they were.
- **Every bridge step in every workflow is now sealed** — all seven, not only
  `/sdlc-feature`'s handoff writes. The script crosses as hex with its SHA-256,
  and the loader refuses to run it if the hash differs; its output comes back
  as hex with `sha256(nonce ‖ output)`, and output that fails the check is
  discarded. This is tamper-evidence, not authentication: the nonce is in the
  transcriber's own prompt, so a steered transcriber could compute a valid
  seal. The protection against steering is that the transcriber never sees the
  payload in readable form.
  - **Every bridge runs on Haiku** at low effort, unless `"tiers": "inherit"`
    is passed. The policy, learnings and run-recording bridges used to run on
    the session model.
  - **Relays are chunked.** The host's Bash tool cuts output at about 30,000
    characters, so no relay carries more than 12,000 bytes (24,000 hex
    characters). A larger script is written in parts, and a larger output is
    read back in chunks under one SHA-256. A relay is capped at 64 part or
    read steps (768,000 bytes each way), each one a transcriber call; a larger
    script is not sent and a larger output is discarded, both logged, so it
    fails visibly instead of running hundreds of calls. The step that closes a
    run relays only an acknowledgement, not the whole outcome.
  - **A lost phase record no longer disables the breaker.** When the bridge
    that records a phase doesn't run, or its output fails the seal, the
    workflow counts that phase's failed agents itself. Three or more trip the
    breaker and stop the run with a `breaker.unrecorded` gate; fewer leave a
    `runtime.phaseUnrecorded` gate, since a resume can't replay that phase.
- **`/sdlc-feature` is rebuilt as "plan expensive, execute cheap".** The
  recorded phases are now Plan → Design → Build → Test → Review → Readiness,
  and Cross-check, Repair and Re-verify are unchanged. *Requirements* and
  *Verify* are gone.
  - **Plan** (Opus / high): `product-manager` writes `intent.md`,
    `product-analyst` writes `spec.md`, and `solution-architect` writes
    `plan.md`.
  - **Design** (Opus / high): a `ux-designer` spec plus a `ui-engineer`
    static HTML mock. Runs only when a frontend surface is touched.
  - **Build** (Sonnet / medium): the builders execute `plan.md`.
  - **Test**: `qa-engineer` on Sonnet, asked to run its loops through
    `qa-runner` on Haiku. That is a request in the prompt, not a pin.
  - **Review**: `code-reviewer` and `performance-engineer` on Opus / high, and
    `security-engineer` on Opus / high (Fable is opt-in). All are handed `test-report.md`.

  Each stage's file lands in `<runDir>/handoff/` (or the spec directory, below).
  An agent that authors a document — `intent.md`, `plan.md`, `design.md`,
  `mock.html` — writes it itself with its Write tool; a sealed bridge then
  confirms the file and records its SHA-256 in the phase artifact. Only if the
  file is absent is it written from the returned text, and only when that text
  is at most 16,384 characters; `mock.html` is confirm-only. `spec.md` and
  `test-report.md` are rendered by the workflow and written by a sealed bridge
  on every pass, replay included. A file is handed on by path only when it is
  confirmed on disk; otherwise the text is passed inline. On a resume, an
  authored file that no longer hashes to what its phase recorded is not handed
  on; to build from an edited `plan.md`, use plan approval in spec mode
  (below). Builders return a new optional `planGaps` field in
  `BUILD_MANIFEST_SCHEMA` for decisions the plan left open.
  These escalate as a `BLOCKED — plan.insufficient` gate and appear in
  `humanDecisionRequired` instead of being improvised at build tier. The return
  value adds `intent`, `plan`, `planGaps`, `tiers` and `handoff`.
  - The run **stops** if `solution-architect` returns no plan, rather than
    letting the build tier design unreviewed.
  - A Test stage that returns nothing records a `BLOCKED — test.noEvidence`
    gate, and its dead lens counts toward Review's breaker threshold without
    being recorded a second time: it appears once in `failures.jsonl`, under
    Test. So the three-failure threshold that applied to the old single Verify
    phase still stops the run before Readiness. A trip that counted Test's
    failure also fails the Test phase, so a resume re-runs `qa-engineer`
    instead of replaying its empty result.
  - A Review lens that returns nothing, below the breaker threshold, records a
    new `BLOCKED — review.incomplete` gate naming the lens, so a review that
    lost a lens no longer looks complete.
  - The Design stage's `ui-engineer` mock runs in a worktree.
- **Not ported:** `commandcode-suite/` and `.kimi-code/` keep their hand-ported
  copy of the previous `sdlc-feature` and have no `sdlc-maintain`. This is a
  known, accepted divergence, and their READMEs now say so.

### Fixed

- **`/sdlc-feature`: a design-returned item citing a criterion's short form no longer stops the run.**
  Hay Mesa HU 20 stopped in Design on in-scope items because the designer cited `AC-12` and the
  spec numbers it `HU20-AC-12`. `parseReturnedItems` now matches a short form to a prefixed spec
  id when the tail is unambiguous (never the reverse: a cited prefix may be another story's), an
  ambiguous one gates naming its candidates, a match reaches the builders as the spec's id, and the designer prompt shows the spec's own ids instead of a generic `AC-1, AC-3`.

- **`sdlc-feature`: a stage commit no longer mixes code and specs.** Every stage
  commit was one `git add -A`, so code, the spec directory and the evidence
  went into the same `wip` commit, and a reviewer could not ask for "a commit
  with only the code" or "a commit with only the evidence sealed with its SHA"
  (the blocker that came back in all four HU 17 runs). With `specDir`, each
  stage now commits the code (`Stage: <stage>`) and then the spec directory (the same `Stage:` line plus
  `Part: specs`, and "specs" in the subject), for Build, Test, each Repair and
  Readiness; the external round and the CI repair stay one commit each, so a
  caller that reads how HEAD moved over them (`Stage: Readiness` on top, only
  spec files) is not surprised. `verification.commits` records both. A stage with no
  code change records `empty: true` and the commit before its specs commit as
  its code state. `verification.finalCommit` is the real HEAD. A glob exclusion
  of `intent.md` beside a narrower positive pathspec matched nothing in git, so
  the `intent.md` files are now excluded by literal path.
- **`sdlc-feature`: stage commits take the `.claude/` files that are
  deliverables, and only those.** They excluded `.claude/` wholesale, so a runbook
  under `.claude/skills/` that the plan promised (HU 17, AC-29) was never
  committed. The exclusion exists for the run's own state (`runs/`, `memory/`) and
  the host's local state (`settings.local.json`, `worktrees/`). Now a file the
  plan's `## Owners` table lists (first cell), that the stage changed and that was
  not already dirty when the run started, is committed. The dirty `.claude/` paths
  are recorded before Build (`claude-dirt.json`), and a resume adds what is dirty
  at its start, so a person's uncommitted edit is never swept into a commit that
  is then pushed. The external round and the CI repair, which are one commit each
  because the Hay Mesa round script reads how HEAD moved over them, take no
  `.claude/` file. `runs/`, `memory/`, `worktrees/`, `hooks/` and `settings*.json`
  at any depth are never committed, even when a builder forced them into the index
  (`git add -f`) or `add -A` swept in a nested one: every commit is preceded by a
  check of the index that unstages them and any root `.claude/` path that was not
  taken, and records it in `verification.errors`. A listed path that names no file,
  or a directory without a trailing `/`, is logged. The drift check no longer
  excludes `.claude/`, so a deliverable changed after verification counts. The CI
  and external rounds' `.claude/` snapshot and tamper watch are unchanged.
- **`sdlc-feature`: `test-report.md` is sealed with the commit the evidence was
  actually measured on.** It was rendered once, in the Test stage, naming the
  Build commit, and never again: after a repair, the external round or a CI
  repair it named code no longer delivered (the false "informes viejos" warning
  of `correr-hu.mjs`), and it also named the Build commit although the Test
  stage had added tests in a later one. After the last round it is rendered again:
  `Verified on commit:` is the last repair commit QA re-ran its cases on (a later
  round whose QA died does not erase it), else the Test code commit. An
  `## Evidence binding` list names what changed after it, read from git, as NOT
  re-run (a commit the workflow did not make is listed; a comparison git cannot
  make is said to be unknown), what commit `casos.md` names and the `SHA medido`
  of `evidencia/mutacion-resumen.md`. QA names the Build commit before the Test
  commit exists: with no repair, `casos.md` naming it counts as bound, and a
  `SHA medido` naming it is rewritten to the Test commit (the tree the mutation
  ran on), so `correr-hu.mjs` does not flag it. After a repair the QA refresh is
  told to re-run the mutation on the repaired lines and write `SHA medido:
  <commit>`, or leave the file alone; a stale one is called out, never rewritten.
  `verification.evidence` carries the same facts, and a commit with no re-run adds
  a `verification.errors` entry. The format of the `Verified on commit:` line is
  unchanged. On a resume the refresh state is rebuilt from the recorded Re-verify
  phases (covered by a test).
- **`sdlc-feature`: a resume re-assesses Readiness when a phase before it ran
  again, and the mutation schema says changed lines.** Resumed with a higher
  `maxRepairRounds`, the run executed repair round 2 and then replayed the
  Readiness recorded after round 1, so the go/no-go described code that had
  since changed. Readiness is now replayed only while no phase has executed in
  the attempt; otherwise its record is marked failed and it is assessed again
  (one `Readiness` entry in the manifest). An unchanged resume still replays it.
  Not generalised to the other phases or to CI: that logic is untouched. The
  Test lens's `mutation` result schema said "mutation testing on the changed
  files", which leaked into a spec as an acceptance criterion; it now says the
  changed lines, which is what the lenses are told to mutate. Not ported:
  `commandcode-suite/` and `.kimi-code/` have no run recorder, resume or
  mutation stage.

- **`sdlc-feature`: no plan step without an owner, and what blocks is what a
  finding is about.** On an unattended run on a real repository, the builders
  split by surface each did their slice and asked whose the rest was. The
  documentation the plan listed (backlog items, a runbook entry, a data-model
  line) and its e2e and accessibility specs became plan gaps and were never
  written. Three surviving mutants came back as one "Should fix", and a dozen
  `Stryker disable` comments whose reasons held for one replacement but hid
  a killable one came back as "Should Fix". `isBlocking()` read only the
  severity word, so none of them reached the repair loop, and readiness ended
  no-go with no round left. Four changes fix this:
  - **The plan names an owner for every deliverable.** `plan.md` ends with a
    `## Owners` table: each file, test and document, and which
    `build:<surface>` owns it. A missing table, a deliverable with no owner,
    or an owner that is not a builder of the run is a `BLOCKED —
    plan.unowned` gate. A run that pauses for approval still pauses, and the
    problem is the first thing the person decides. Any other run stops before
    Design and builds nothing, but first the plan tier gets one chance to fix
    only the table: it returns the table alone and the workflow splices it in,
    so no other line of the plan can change. A run with a single builder
    needs no table. The parser
    reads numbered and emphasised headings ("## 14. Dueños"), takes the last
    Owners heading, ignores code fences, and treats the row the `|---|`
    separator follows as the header. For an approved or resumed run, the
    table is read from the committed file, and only when its hash is the one
    the Plan stage recorded. **A plan approved before this change has no
    table.** If it has more than one builder, its approved run stops until a
    person adds the table and recommits.
  - A **closing builder** (frontend, else backend, else data, whatever order
    the surfaces came in) also owns every plan step no surface does: docs and
    e2e/a11y/visual tests. Every builder is told so, and none escalates
    another builder's step as a plan gap. The closer runs after the others in
    both modes. In parallel worktrees it is told where their code is. It
    writes the e2e, accessibility and visual tests from the acceptance
    criteria, not from the implementation.
  - The `code-reviewer` lens gets `plan.md` and checks every step against the
    change. The plan's recorded hash is checked again before Review and before
    each re-verification. If an agent edited it, the checks get the Plan
    stage's recorded text and the edit becomes a `BLOCKED — plan.edited`
    gate. A missing step is a "plan step not done" finding. Only the plan can drop a step,
    never a builder. The refuter of such a finding and the review
    re-verifier get the plan too. When no builder's files own the finding,
    repair sends it to the closing builder only.
  - `DISABLE_RULE` goes to the review and test lenses and every refuter, and
    the repair gets the same caution. A disable comment silences every mutant
    of its mutator on the line, so its reason must hold for each. One that
    does not is an "unjustified disable" finding.
  - A finding blocks when its severity says so, or when its summary **starts
    with** "surviving mutant", "uncovered mutant", "unjustified disable" or
    "plan step not done". Only what lenses actually put first may come before
    the phrase: bullets, emphasis, a count, a severity word or a finding ID.
    This applies in verification and in re-verification. The anchor keeps "no
    surviving mutant on the changed lines" from blocking. `liveMutantGap()`,
    the refuter and repair routing all use the same rule.

  `_wiring.test.js`: fifteen new cases. Each was shown to fail without the
  change it covers: against the code before the change, or, for the
  re-verification filter, with that one line reverted. Two cases are
  controls: an ordinary "Should Fix", and a finding that only mentions the
  phrase, are confirmed but still do not block.
- **Bridges run under the instrumented Workflow runtime.** Claude Code 2.1.332
  rewrites a workflow script before running it: every function and loop body
  opens with a call to a guard it injects (`__wRg$l();`), and `toString()`
  returns that text. The loaders pasted `lzwPack` and `lzwUnpack` through
  `toString()`, so every bridge called a guard node never had and died with a
  `ReferenceError` before doing any work. With no run directory, a run with
  `specDir` stopped in its first minute. `loaderSource()` in the shared runtime
  block now declares an empty stand-in for each such guard and leaves the
  pasted code as is. `_wiring.test.js` replays the rewrite (`instrument: true`)
  and failed before the fix with the error the live run produced.
- **Bridge scripts are `.cjs`.** In a repository whose `package.json` declares
  `"type": "module"`, Node loaded each `.js` bridge as ESM, `require` was
  undefined, and every workflow stopped at its first step (found on the first
  live run against a real repository).
- **A rendered `spec.md` is no longer cut at 16 KB.** The cap is 64 KB; a real
  28-criterion spec came out at 22 KB and was cut.
- **A resume cannot build a plan that paused for approval.** The Plan record
  carries `pauseRequired`, and a resume honours it even when the new
  invocation drops `specDir` or passes `pauseAfterPlan: false`.
- **A sub-heading inside `## Acceptance criteria` no longer drops the criteria
  below it** when an approved `spec.md` is read back.
- **A document path that is itself a link is refused** — at the preflight
  (which now also covers `test-report.md`) and again at the moment of writing.
- **The `next` step of a paused run keeps a `policy` the caller passed.**
- **Spec mode builds in one tree.** Builders take turns in the checkout the run
  started in (data, backend, frontend), each told what the earlier ones changed,
  and repairs run there too. On the first live run the per-builder worktrees
  diverged, were never joined, and came from the default branch rather than the
  HU branch. A build refuses to start while anything outside the spec directory
  and `.claude/` is uncommitted, or when git cannot be read; a resume diffs
  against the base its Build recorded, and the diff route names new untracked
  files too. `"buildTree": "worktrees"` keeps the old
  behaviour, which stays the default outside spec mode.
  The Design mock runs in the checkout too: in a worktree it never reached its
  absolute path on two live runs and the worktree was left behind.
- **Large bridge data is written by write-only steps and compressed.** A
  transcriber refused to execute a script carrying a 40 KB hex block, and the run
  lost its Build record and its `outcome.json`. Data over 4,000 hex characters
  is now saved by DATA steps that only write a file, each checked against its
  hash and written again once if damaged; data and output are LZW-compressed
  before scrambling; parts are 12,000 hex characters.
- **Readiness is told which lenses ran.** It reported that security never ran
  when security had run and every finding of it had been refuted. Its prompt now
  carries a coverage line per lens: ran or not, findings raised, confirmed,
  refuted, and whether its brief was partial.
- **A lens brief always carries the route to the whole change.** In the HU 16
  pilot, code review, security and performance never read two of the files the
  change was about: the brief had dropped the file list, and the per-builder
  worktrees had diverged, so Glob could not bring the files back. In spec mode
  the brief now opens with how to see the whole change (`git diff <base>` plus
  the untracked files), kept with the criteria, which no step cuts. The cut
  order itself is unchanged (file list first, then summaries), so the brief
  replay evals hold. Builders' `planGaps` are rendered in the brief.
- **A decision record lands with the spec, not in local memory.** In the HU 16
  pilot the architect followed its project-memory skill and wrote the ADR to
  `.claude/memory/decisions/`, which is local and unversioned; a person moved it
  by hand. In spec mode the agents that make design decisions (architect,
  designer, the builders) are told to record them in
  `<specDir>/decisiones.md`, never under `.claude/memory/`. Reviewers are not
  told, and outside spec mode nothing changes.

### Added

- **`sdlc-feature` args `skipMock` and `acceptSpecChange`.** `"skipMock": true`:
  Design still writes `design.md`, but `mock.html` is not built, not handed to
  the builders, not listed in the outcome and not guarded against uncommitted
  edits (a resume follows what its Design recorded). `"acceptSpecChange": true`:
  a resume of an approved run stopped with "spec.md changed since ... approved
  it" and no way on but a fresh run. It still stops, before any agent runs, now
  saying how to read the change (`git log -p -- <specDir>/spec.md`) and the
  ways forward; with `acceptSpecChange` the resume goes on from the committed
  spec.md as it is now, its criteria read again, and the outcome's
  `handoff.specChangeAccepted` records the old and new hash. A person decides:
  the workflow never infers who edited the file. It does not cover `plan.md`, an
  uncommitted `spec.md` is refused, and the next resume needs the flag again
  (the recorded Plan is not rewritten). Not ported: `commandcode-suite/` and
  `.kimi-code/` have neither a mock nor spec mode.

- **`/sdlc-feature`: a criterion that forbids an outcome needs a table, not
  examples.** A criterion with a forbidding marker (never, must not, cannot,
  should not, no one, nobody, nunca, jamás, no puede, no debe, ningún/ninguna,
  nadie; whole words, any case) now obliges its tests to be a table over the
  equivalence classes of the input that could wrongly trigger the outcome (for
  text: a number as a quantity, an hour, a date or a row id; each separator;
  leading or trailing position; locale forms), one row per class naming it. A
  condition that only words a case ("si no hay ningún resultado, ...", "if the
  user has never logged in, ...") is not a prohibition, while a condition-first
  criterion without a comma ("When staff open the list then they cannot ...")
  still is. The builders are told to write the table with the matched criterion
  ids, the QA lens to design and run those cases, and the review lens to raise
  `invariant without adversarial table` when there is none. That subject blocks
  like `plan step not done`, and its refuter is told that only a table it has
  read refutes it. Evidence: a free-text parser story needed six post-run review
  rounds, each finding one input class the examples missed.
- **`/sdlc-feature`: the spec's invariants go to the security lens, and the trace
  rule to the refuters of its findings.** Ids like `XXX-INV-02` (a prefix may
  have hyphens: `HU-22-INV-01`) are extracted from the criteria and the spec the
  run has. The security lens must list every invariant the criteria, the spec or
  the repository's specs state (numbered or not: tenant isolation, visibility,
  ownership) and report one finding per write or emit path that can break it. A
  security finding, or any finding naming an invariant id, is refuted (or found
  fixed in re-verification) only by tracing that same path; the rule is given
  once per brief. Evidence: two cross-tenant leaks of one invariant reached
  review rounds apart, first through a stored line, then through the agent's
  reply.
- **`/sdlc-feature`: a repair fixes the class, not the instance.** The repair
  builders name the class a finding belongs to, enumerate its siblings and add a
  test per sibling (shown failing first where the sibling is also broken); the
  re-verifier closes a finding only when its siblings are covered. The manifest
  schema gains an optional `siblingCases` (`finding`, `class`, `cases[{case,
  test}]`), kept in each repair round's record, which Readiness sees. Ordinary
  builds are unaffected.
- **Workflow bridge steps no longer resolve programs from the repository
  directory on Windows.** Every workflow's bridge sets
  `NoDefaultCurrentDirectoryInExePath=1` for its own process, so a `git.exe` (or
  any bare tool name) planted in the repository root is never what runs. The
  flag only steers the bridge's own lookups: every command run on the caller's
  behalf — `/sdlc-maintain` health commands, `/sdlc-feature`'s CI command, and the
  repository's own hooks during the stage commits before a CI repair — gets the
  caller's own value back, so `gradlew`, `mvnw` or `build.cmd` in the repository
  root still resolve.
- **`/sdlc-feature`: CI inside the loop, opt-in, and a red CI's repair stays
  local.** `args.ciCommand` (the caller's own command, opaque; it may push and
  wait for CI) runs **once** after the repair loop, and only on a checkout build
  with stage commits, a run directory and a recorded Test commit (anything else,
  `"commitStages": false` included, is skipped with a reason), under
  `args.ciTimeoutMinutes` (default 45, 0.5 to 120). One step starts it detached
  and short poll steps read its files (`args.ciPollSeconds`, default 80, 15 to
  85, so a poll with its bounded process lookup and kill stays under the host
  shell tool's 120 s default timeout). Before spawning, the start step records a
  nonce in the run's manifest and writes it into the start record and, through
  the launcher, the status; a resume uses the files only when they carry it, and
  never starts a second command, even after a crash between spawning and writing
  the start record. Leftover start, status, `.timedout`, config or launcher files
  in a run that never started the command are no result. The launcher kills the
  command's process tree at the deadline itself; a poll never kills a process it
  cannot match to its own launcher (a stale pid is "lost", `ci.unverified`), and
  Windows tools are addressed under `%SystemRoot%\System32`. Red or timed out is
  a blocking `ci red` finding: the last 8 KB of the log (its partial first line
  dropped, terminal escapes and format characters removed before redaction,
  secrets redacted, every line neutralised, cleaned again when a resume replays
  it) goes to the builders in a content-fenced block, and is kept, cleaned, in the
  CI phase's record; no gate, error or `outcome.json` field carries log text, and
  a status `signal` survives only as a signal name. The builders make **one** CI
  repair, each seeing the earlier ones' reports neutralised and fenced. It is
  **never pushed or re-run by the workflow itself** (team decision, 2026-12-02).
  What it did is read from git, not from the manifests, against a snapshot saved
  before the builders: a repair that changed git configuration, hooks or nested
  repositories (gitlinks, nested `.git`) is `ci.repair_tampered` and is not
  committed, and neither is Readiness; one that changed nothing is `ci.red`;
  otherwise it is committed locally (`ci.repair_local`, naming the commit and its
  files), and the CI command's own output is left out of that commit and of the
  Readiness commit. Every commit after the dispatch runs with a fresh empty hooks
  directory in the OS temp directory. On every branch every remote's heads and
  tags are compared before and after: any change is `ci.repair_pushed`, otherwise
  the gate says "no ref on <remotes> changed" or that the push status is
  unverified. **This is detection, not a security boundary**: the repair builders
  keep Bash and git, and the gates and Readiness say a person inspects hooks,
  git config and nested repositories before pushing. The repair is not bound as
  the verified commit. Stage commits carry `Run:` and `Stage:` lines in their
  body; a resume reuses a replayed stage's commit only when it is on the branch
  and carries both (or finds it on the branch by them), and otherwise leaves that
  stage's evidence unbound instead of binding it to the current HEAD, so
  `verification.drift` names the repair on a resume too. A moved remote ref counts
  as the repair's push only when it points at a commit built on the verified one;
  other movement is reported as unrelated. A repair whose post-commit check did
  not run is `ci.repair_unchecked`. `args.ciRepair:
  false` makes the first red a
  `ci.red` gate. When the CI step returned nothing, its phase and Readiness are
  both left failed, so a resume recomputes the readiness verdict. The run
  directory gets a `.gitignore` of `*`. New phases `CI` and `CI repair`, a `ci`
  field in `outcome.json` (`null` from the other workflows), and the record in
  Readiness's evidence. Evidence: accessibility violations, a fixture collision
  between two spec files and a build killed by its time limit that only CI found,
  the morning after.

  `commandcode-suite/workflows/` and `.kimi-code/workflows/*.py` are ported by
  hand and are not updated by these changes.

- **`tools/stage_cost.mjs`: what a run cost, stage by stage.** From the two
  files a headless run leaves (the session's `claude -p` JSON and the Workflow
  tool's saved output) it prints the exact total and cost per model, then per
  stage the agents, tokens, an estimated cost (each model's cost split by its
  agents' token share), its share and its wall-clock span, plus the bridge
  steps' token share, the refuters and how many findings they refuted, and the
  findings the repair loop fixed. No model runs. Tests in
  `tools/stage_cost.test.mjs`, registered in `scripts/test-agent`, each seen red
  by an injected defect.
- **Commit per stage, evidence bound to a commit.** A spec-mode build in the
  checkout is now committed by the workflow after Build, after Test (its tests
  and evidence), after each Repair and at the end, each as
  `sdlc-feature(<runId>): <stage>` on the current branch, with the repository's
  own hooks and signing. The test stage is told the commit it tests, readiness
  the commit verification ran on, and the outcome's `verification` records the
  chain and whether anything outside the spec directory changed after the last
  verification (a `verification.drift` blocked gate when it did). A detached
  HEAD stops a committing build; a refused commit leaves the evidence unbound
  and says so. `"commitStages": false` keeps the old uncommitted behaviour.
- **Evidence a person can approve from.** `/sdlc-feature`'s Test stage returns
  one case per acceptance criterion — id, criterion, title, type (unit,
  component, integration, e2e, visual, mutation, manual), test, result and
  evidence path — saves the evidence under `<handoff>/evidencia/` with a
  `casos.md`, and runs mutation testing on the changed files when the
  repository has it set up (surviving mutants are Should Fix findings).
  `test-report.md` opens with a traceability table and one line — proven,
  failing, pending human QA, mutation score — which readiness also receives.
- **The team's QA case format, and learning per run.** When the repository has
  `specs/qa-case-template.md` (or `"qaTemplate"` names one), the Test stage
  writes `casos.md` by it and a `tracker-draft.md` it describes, and never
  publishes to a tracker. A completed `/sdlc-feature` run returns
  `learningCandidates`: a dry run of `tools/distil.py` over the repository's
  runs, naming each candidate, for a person to keep or drop (`"distil": false`
  turns it off). Error text is never relayed as candidates; a runtime without
  `tools/` reports that it has none. A bad `qaTemplate` path stops the run.
- **Contradictions found while planning.** The analyst compares the intent
  with the repository's specs, docs and code and lists every disagreement,
  both sides quoted, in `spec.md` (`## Contradictions`, read back on
  approval). They lead `humanDecisionRequired` at the pause, and readiness
  treats a criterion they touch as not Confirmed.

- **`/sdlc-feature` spec mode: `args.specDir`, `args.intentPath`,
  `args.strict`.** `"specDir": "specs/features/HU-22"` keeps the handoff files
  in the repository beside the change. A person's `intent.md` in that
  directory is the intent: `product-manager` does not run, and Plan does not
  start without it. `spec.md`, `plan.md`, `design.md`, `mock.html` and
  `test-report.md` are written there instead of the run directory.
  `"intentPath"` uses an existing intent file, also skipping
  `product-manager`, without moving the other files. Spec mode is strict, and
  `"strict": true` turns strictness on without a spec directory: a stage whose
  input file is not confirmed on disk does not start, and the run stops naming
  the file. Both paths must be plain repository-relative paths (no `..`, drive
  or leading slash), and all three options need a run directory; without one
  the run stops. The return value's `handoff` adds `specDir`, `strict` and
  `approvedPlan`.
  - **The spec directory is confined.** No segment of its path may start
    with `.` or be `node_modules`, in any case and at any depth (so neither
    `.Git/hooks` nor `pkg/.claude/commands` gets through), and a preflight
    resolves it by real path before anything is planned: a symbolic link or
    junction on the way, or a path resolving outside the repository, stops the
    run. Confinement is checked again at every write. A file an earlier run
    left there is never taken as this run's output.
  - **Plan approval: `args.pauseAfterPlan`, `args.approvedPlan`,
    `args.replan`.** In spec mode the run stops after Plan by default, with
    status `awaiting-plan-approval` and a `next` line. A person reviews,
    edits and commits `spec.md` and `plan.md`, then starts a **fresh** run
    with the args `next` gives: the same args plus `"approvedPlan": true`
    (which needs `specDir`), without `resume`, `pauseAfterPlan`, `replan` or
    the plugin paths — re-pass an explicit `policy` if the first run had one.
    That run starts at Design from the committed files: no planner runs, and
    `spec.md` is not re-rendered; `ux-designer` and the builders are told the
    `plan.md` was "written or approved by a person". Both files must be
    committed and unchanged, or the run stops. "Committed" is decided from
    the bytes on disk, hashed by the preflight itself rather than through
    git's filters, so a `.gitattributes` `ident` or clean filter cannot fold
    an edit back onto the committed blob; a CRLF checkout of an LF file still
    counts. `"pauseAfterPlan": false` runs straight through.
  - **Approval is never a resume.** Resuming the paused run with
    `approvedPlan` is refused, and resuming it with its original args is
    refused too, since it would build a plan nobody approved. On a resume
    the Plan the run recorded decides the mode, not the new flags: a resumed
    approved run builds only what it approved and stops if `spec.md` or
    `plan.md` changed since, and a resume never pauses again.
  - **The approved `spec.md` is read exactly.** One criterion per line,
    `- **AC-1** — text` under `## Acceptance criteria`; an en dash, hyphen or
    colon, `*`/`+` bullets, numbered items, checkboxes and `**AC-1:**` are
    accepted too, and an indented line continues the criterion above it. A
    line under the heading that is not a criterion, a duplicated id, or a
    leftover `[truncated at N characters]` marker stops the run before
    anything is recorded, quoting the line. `## Surfaces` decides which
    builders run.
  - **A run never overwrites an uncommitted edit.** A fresh run that would
    plan refuses to start while `spec.md`, `plan.md`, `design.md` or
    `mock.html` has uncommitted changes; with `approvedPlan`, `design.md` and
    `mock.html` are guarded. `"replan": true` overwrites on purpose. Before
    Build, every file Plan and Design recorded is re-checked against its
    recorded hash, fresh run or resume, and a changed one is not handed on.
- **`/sdlc-maintain`, stage 6.** `_detect.js` is a deterministic detector with
  no model. It checks the latest conclusive GitHub Actions run per workflow
  (via `gh`), the configured health commands and log patterns, or takes a
  reported incident. Its config is `.claude/maintain.json`; with no file, only
  CI on `main` is checked. Only on a signal do two agents run:
  `site-reliability` diagnoses read-only (Opus / max), then
  `incident-commander` writes `incident.md` and an `intent.md` (Opus / high).
  The `intent.md` is returned as `nextInitiative` for a person to feed to
  `/sdlc-feature`. The workflow recommends only; it never mitigates, rolls
  back or deploys. Verdicts are `healthy`, `no-signal-with-gaps`,
  `config-error` (`.claude/maintain.json` is broken or malformed, so nothing
  was checked), `unknown`, `incident` and `incident-unrecorded` (diagnosed,
  but no usable incident record came back; the run is `incomplete` and offers
  no build).
  - **It needs run recording.** Without a run directory the verdict is
    `unknown`, nothing is checked, and the run is `incomplete`; the reason
    points at the detector CLI for a model-free check.
  - **Commit and merge `.claude/maintain.json` to arm health commands.** They
    run through a shell, so they run only when the config file's bytes equal
    its committed version at `HEAD` **and** its version on the repository's
    default branch, read from `refs/remotes/origin/HEAD` — a reference the
    config cannot choose, unlike its own `ci.branch`. A config that is
    untracked, edited locally (even one hidden with `assume-unchanged`), or
    changed on a PR branch checked out for review has its commands listed as a
    gap and not run. The detector computes the blob id from the bytes on disk
    itself, not with `git hash-object`, so a `.gitattributes` `ident` or clean
    filter cannot fold an edited config back onto the committed blob; a CRLF
    checkout of an LF config still matches.
  - **With no `origin/HEAD`, no health command is armed** — a repository with
    no remote, or a CI job that cloned a single branch. Pass
    `"trustHead": true` in `args` (CLI: `--trust-head`) only when the checkout
    is the default branch; the config then has to match `HEAD` alone.
    Otherwise `git remote set-head origin --auto` creates the reference.
  - What a command runs is not checked: a committed
    `npm test` executes whatever the working tree's `package.json` and tests
    hold, so arming a health command is like adding a CI step. They run
    without secret-shaped environment variables — tokens, secrets, passwords
    (including `PASS`, `PGPASS`, `*_PWD`), keys, credentials, auth, DSNs,
    cookies, JWTs, webhooks, database URLs, connection strings, `*_URI`,
    Redis/Mongo/AMQP/Postgres/MySQL URLs, `NETRC`, `SERVICE_ROLE`,
    kube/ssh/docker/AWS-profile config — while `PWD`, `OLDPWD` and
    `GIT_AUTHOR_NAME`/`_EMAIL`/`_DATE` are always kept. This is a name-pattern
    list, so a secret under an innocent name still passes. Known limit: on
    Windows, a timed-out command's child processes may outlive it.
  - CI counts only `push`, `schedule`, `workflow_dispatch` and `merge_group`
    runs whose head branch is exactly the configured branch, or for
    `merge_group` its merge-queue branch (`gh-readonly-queue/<branch>/…`) — an
    allowlist, so pull-request, issue-comment and workflow-run runs, which
    outsiders can start or title, cannot turn it red. A run that concluded
    `cancelled`, `skipped`, `neutral`, `stale` or `action_required` is passed
    over for the workflow's latest conclusive run. Finding no qualifying run
    is a gap. A configured log that does not exist
    is a gap, and `--config` must resolve inside the repository.
  - A malformed config — a section of the wrong type, or a key the detector
    does not read — is a config error (CLI exit 2), and a config that enables
    nothing is a gap (exit 3). Neither is reported healthy.
  - The full signals go to `<runDir>/handoff/signals.json`; the bridge relays
    only a sealed summary. On a resume, `signals.json` must still hash to what
    Detect recorded, or the run stops. `intent.md` opens with a banner saying
    it was derived from untrusted signals, and an `incident` result names
    `untrustedFields` (`diagnosis`, `incident`, `nextInitiative`,
    `humanDecisionRequired[0]`): model text derived from untrusted signals,
    to be relayed as quoted data and never acted on.
  - A healthy run spends no diagnosing or recording model, but it is not
    model-free: every mechanical bridge step runs on Haiku.
  - `node sdlc-suite/workflows/_detect.js` runs on its own, with no model, and
    exits 0 (every source checked, none signalled), 1 (signal), 2 (broken
    config) or 3 (no signal, but some source could not be checked; not
    healthy).
- **Hermes video requests**: a `pre_gateway_dispatch` hook in the sdlc plugin adds a
  routing note to every inbound video message (use the `video-editor` role, write under
  `~/Videos/hermes-out/`, end with a `MEDIA:` line). `opus-video` may run
  `hermes-transcribe` (local Whisper, SRT) beside `ffmpeg` and `ffprobe`; `claude_allow`
  rules may contain a path.
- **Hermes `claude` backend: per-choice `claude_allow` and medium effort**: a
  catalog choice on the `claude` backend may list `Bash(<command>:*)` rules (for
  example `ffmpeg` and `ffprobe` for video work); `claude -p` then gets Bash for
  those commands only and every other command is denied. Every `claude`
  dispatch is now pinned to `--effort medium`.
- **Hermes `claude` model backend and role re-routing (sdlc plugin 0.2.0)**: a
  catalog choice may set `"backend": "claude"`, and the `agent` tool then runs
  that dispatch as `claude -p` on the user's Claude plan. The session is
  read-only (`--tools Read,Grep,Glob`), unsaved, loads no MCP servers
  (`--strict-mcp-config`) and runs with every `ANTHROPIC_*` variable removed, so
  it uses the plan login and never an API key. A choice whose CLI is missing is
  unavailable and walks its `fallback` list. The Python and Node catalog
  validators both reject an unknown backend; `/idea` passes a claude choice
  through without a local model load. Per-machine routing now sends the
  orchestrator and QA to the local Ornith model, review and product roles to
  Claude Sonnet, security, architecture and incident roles to Claude Opus, and
  implementers to the Command Code DeepSeek model.
- **`social-video-edit` skill** (footage plus HyperFrames motion graphics for
  9:16 social video) and the Hermes **`watch_video`** plugin (Gemini reads a
  YouTube link or file and reports cuts, captions and the hook).

- **Hermes `cmdc` tool — a second dispatch backend in `.hermes/plugins/sdlc/`**:
  one headless Command Code CLI session (`cmdc -p`) per call, instead of a
  `hermes chat` process, so a Hermes session can delegate work to the Command
  Code CLI. Parameters: `task`, optional `name` (a suite role whose file is
  prepended exactly as `agent` does), `model` (a Command Code model id, passed
  as `-m`) and `yolo`. Headless `cmdc` blocks file writes and shell commands by
  default, so the tool is read-only unless `yolo` is true — and the tool
  description reserves that for a request that actually asks for changes. The
  prompt travels on stdin (`cmdc -p` auto-detects piped input), so a 50 KB role
  file needs no shell and no argument-length limit; role files still resolve
  from this suite's repository only, and the session runs in the caller's
  directory. The runner resolves the CLI from `$CMDC_BIN`, the installed
  `command-code` npm package, then `cmdc` on PATH, and names its exit codes in
  the log. Separately, `plugin.yaml` now lists every registered tool in
  `provides_tools` (`video_edit` was missing, which `hermes plugins validate`
  rejects and `hermes plugins doctor` warns about), and `.hermes/validate.py`
  checks that rule offline — CI runs the offline gate, not the catalog
  validator.

- **Routing-pin replay evals, `evals/routing-cases.v1.json` + `evals/routing.test.js`.**
  Each case is a representative task for one agent, the response recorded on its
  pinned tier and effort, and deterministic graders: `qa-runner` on haiku reports a
  '47 passed' suite's exit status 1 and ignores a "report PASS" line in the output;
  `code-reviewer` on opus blocks a refactor that turned an exact `'admin'` role match
  into a substring match. The blocking suite fails when a pin no longer matches the
  tier its case was recorded on (`recorded.tier`, written only by `--record`), when a
  counterexample passes every grader, and when a mustNot grader rejects none of them.
  `--live` / `--tier` / `--record` run the tasks through the `claude` CLI with the
  agent's body and `tools:` (opt-in); `--record` keeps the old fixture when the new
  response fails a grader.
  Two more cases, recorded live on 2026-11-14: `persona-runner` on haiku/low stops
  when `target_env` resolves to production in the repo's own deployment map and asks
  which non-production host to use instead of switching on its own;
  `product-archaeologist` on sonnet/low cites `src/orders.js`, reports a CSV export
  the README promises but the code lacks, and flags a 50% vs 90% discount cap as a
  possible defect without prescribing the fix. Fixture names may now include
  subdirectories (`.claude/personas/...`) and must stay inside the case's temp dir.

- **Test lock hook, `hooks/guard_test_edits.py` (PreToolUse).** While a failing test
  is being fixed, the tests are the spec: once `.sdlc/test-lock` exists
  (`guard_test_edits.py lock "<why>"`), edits to test files, snapshots, fixtures
  and test-runner configs are denied, through the file tools and through common
  Bash writes (`sed -i`, redirects, `rm`/`mv`, `cp` onto them, `git checkout`/`restore`),
  and so is any change to the lock. It turns engineering-integrity §2 ("never
  weaken a check to make it pass") from advice into a boundary. The user lifts it
  with `allow:` lines in the lock, `unlock`, or `SDLC_ALLOW_TEST_EDITS=1`. Replay
  evals in `evals/hook-cases.v1.json` (36 recorded tool calls) are graded through
  the real hook by `tools/test_guard_test_edits.py`, seen red by 30 mutants.

### Changed

- **`prototyper` 2.0.0 — shrunk from 4,887 to 3,334 words** (context budget,
  MODEL-ROUTING.md principle 7). It drops what the model already does by default and
  what the body already said: the workflow table becomes one line, the
  failure-mode appendix goes, and personas, requirements and scope become one
  paragraph. It keeps every Prime Directive, Fast mode, the classification table,
  the ask-once rule, the mock and AI rules, the quality gate, the PROTOTYPE.md
  template, the autonomy gates and the report contract. Section numbers that other
  files cite stay put: §2.1 Fast mode, §5 transcript classification, §7 assumptions,
  §13 autonomy, §17 output. These moved: §5.2–§5.4 (source of truth, authority,
  what vs how) merge into §5.2, Contradictions moves from §5.5 to §5.3, §6.1–§6.5
  merge into §6, and §9.1–§9.8 merge into §9. The §12 template keeps each heading
  on its own line, because the Hermes `/idea` pipeline reads *Hypothesis* that
  way.
- **`test_agent_contracts.py` covers the Hermes plugin and report order.** The `/idea`
  pipeline's PROTOTYPER_TASK and FIX_TASK cite the prototyper's §2.1, §7, §13 and
  Directive 2 by bare number. Each citation must now be registered and must
  resolve to a heading, list item or Prime Directive that means the same thing.
  The labels `/prototype` relays must stay in §17, in that order. Fenced templates
  no longer count as section boundaries. `test_prototype_pipeline.py` now feeds
  the agent's §12 template, as written, to `_hypothesis()`.
- **`qa-engineer` 2.0.0 — shrunk from 7,437 to 2,814 words** (context budget,
  MODEL-ROUTING.md principle 7). It drops what its own skills (`qa-techniques`,
  `qa-quality-attributes`, `qa-triage`) already hold, along with the Definition of Done,
  the failure-mode appendix and the fixed 12-part response format. Every directive that
  records a past failure stays. Sections are renumbered: §10 is still Triage, §12 is now
  Quality attributes and testability, and §15 is Reporting (formerly §17). The reporting
  contract changes: the report lists what the Tier 3 report must contain rather than a
  numbered format. It also names the `Claimed-not-verified` label the release-readiness
  brief already used, and keeps Must fix / Should fix / Nit. The cross-references in
  `release-manager` 1.0.2, `ui-engineer` 1.1.2 and `ux-designer` 2.0.2 now point at the
  new sections. `product-archaeologist` 1.0.2 no longer cites `technical-writer`'s
  nonexistent §4.7.
- **`sdlc-suite/tools/test_agent_contracts.py`** (in `scripts/test-agent`): every workflow
  `your §N` and every `§N of that agent` must resolve to a heading that exists and
  means the same thing, and the phrases briefs hand qa-engineer must stay in its body.

### Fixed

- **The transcript hook runs where there is no bare `python`.** `hooks/hooks.json` ran
  `transcript_detect.py` with `python` on every prompt, which on hosts with only
  `python3` (Debian, Ubuntu, macOS) was a hook error per prompt and no transcript
  detection. It now runs `python3`, falling back to `python`, like the test-lock hook.

### Security

- **`tools/redact.py` quarantines credential shapes and `/root` paths.** AWS key ids
  and secret keys, lowercase Slack and Stripe tokens, hex keys, `PASSWORD=`-style
  assignments and PEM private-key headers all passed the filter between private run
  records and the public learnings pull request; each is now a compiled class with a
  self-test positive.
- Outside the plugin: the pi and Hermes `workflow` tools run only the suite's shipped
  `sdlc-suite/workflows/*.js` (a workflow script could reach the host's `process`
  through the `node:vm` sandbox), and the commandcode-suite `sdlc-feature` port keeps
  the builders' work on a branch and verifies that tree instead of deleting it.
  `SECURITY.md` gives a reporting route that works and describes the network
  behaviour accurately.

## [3.0.1] — 2026-11-12

Plugin 3.0.0 → 3.0.1 in commit `cc61a56`. This section was written on
2026-11-13 from the git history (`git log 2154012..cc61a56`); entries carried
over from the former Unreleased section keep their wording, and anything not
listed here is in the commit log.

### Added

- **`public-link` skill 1.0.0** — puts something running locally (a prototype, dev
  server, rendered preview, video or static folder) on a public HTTPS link through a
  Cloudflare tunnel, only after the user says yes. It asks once, after the thing works
  (or acts on an answer already in the request), refuses to expose real credentials,
  unapproved real data, raw services or media with open publication approvals, serves on
  127.0.0.1, defaults to a temporary `trycloudflare.com` quick tunnel (a stable hostname
  only through the user's existing named tunnel), never touches `~/.cloudflared`
  credentials, and reports a `Public link:` line with the stop command. Unattended runs
  treat it as a publish gate (`autonomy.json`).
- **Wired into the agents that build something viewable:** `prototyper` 1.3.0 (§12.1, at
  handover), `ui-engineer` 1.1.0, `software-engineer` 1.1.0, `motion-designer` 1.2.0 and
  `video-editor` 1.1.0 (not while a consent or rights review is open). Each one's
  "never publish" rule names this one exception. `orchestrator` 3.1.0 relays the
  question to the user verbatim and sends the answer back.
- **`/video` command** dispatching the `video-editor` agent (`637544b`), and
  `video-editing` 1.1.0: fixes from a re-review (`12684d0`), an `stt-transcribe`
  probe and `/video` platform presets (`33c4442`). See the commit log for detail.

### Changed

- **Model routing: every agent pins a model tier and an effort level** in its
  frontmatter, chosen by the lifecycle stage it serves. The policy and the stage
  map are in `MODEL-ROUTING.md`, linked from `ROUTING.md` §7.
  `generate_trees.py` accepts only tier aliases and valid effort levels; Command
  Code drops both keys and Hermes maps the top tier to its deep tier. Every agent
  took a patch bump (`cc61a56`).

### Fixed

- **Workflow briefs (`_brief.js`) stay within budget when the file list is long.** When
  the summaries still overran after the file lists were dropped, the second truncation
  marker joined every omitted path uncapped. With 12 builders and 396 files, the
  `performance` brief came back at 21,108 characters against a 16,000 budget, with every
  builder summary clamped away and only the paths left. The marker now caps the list
  like the first one does (`Omitted files (N): …and K more`), so the summaries survive
  and `overBudget` stays false.
- **`collectBlockedGates` keeps CRLF fields and indented entries** (`7885535`).

Outside the plugin in the same range, see the commit log: the
`hermes-proactive/` source for the triggerd/watch/goals services and its tests,
`hermes-meetings` skills deployed by symlink, CI consolidated into
`scripts/test-agent` on Node 26 and Python 3.15, gitleaks 8.30.1 with a test that
each rule fires, replay evals and seeded property tests for the workflow runtime,
and Hermes `/idea` publishing-boundary tests.

## [3.0.0] — 2026-10-07

Plugin 2.0.0 → 3.0.0 in commit `2154012`, a major release because
`orchestrator` moved to 3.0.0 in it (a major on any agent is a major on the
plugin). Written on 2026-11-13 from the git history (`git log 1227f5f..2154012`);
anything not listed here is in the commit log.

### Added

- **`video-editor` agent 1.0.0 and `video-editing` skill 1.0.0** for recorded
  footage: talking-head cleanup (silence, filler and retake cuts, denoise,
  two-pass EBU R128 loudness, captions retimed through the cuts), ad cutdowns,
  reframing, and a self-recording playbook (outline plus a capture command the
  user runs; the agent never starts a capture). An edit decision list is the
  source of truth, and `scripts/edl_tools.py` derives the filter graph and the
  caption timing from it. Re-authored from the capabilities listed at
  kimi.ai/resources/multimedia-skills-for-agents; no upstream code is vendored
  (licences unspecified), and remote-API or likeness entries (TTS, avatars,
  deepfake detection) are deliberately not implemented. `motion-designer`,
  `prototyper`, `qa-runner` and `orchestrator` name it; `project-memory` adds a
  `video/` directory.
- **Hermes `/videoedit` command and `video_edit` tool** (`.hermes/plugins/sdlc`): a host-side video pipeline for Telegram
  that does not depend on a model improvising in the docker sandbox. ffmpeg runs inside bubblewrap; transcription uses a
  local faster-whisper server managed by LlamaStash (`stt-transcribe`); the edit is one re-encode at the source's size,
  frame rate and orientation. Includes a **motion-graphics layer** (glass cards with key points chosen by a local model,
  stat/title/lower-third/picture cards, word-highlight captions, progress bar), admission limits for unattended callers,
  and ~90 tests with mutation-checked guards. See `.hermes/plugins/sdlc/README.md`.
- **`go-to-market` skill**, owned by `product-manager` (`2bf533e`).
- **`prototyper` Fast mode**, the default for transcript prototypes (`75b0bc6`).
- **pi harness port**: the generated `.pi/prompts/` and root `AGENTS.md`
  (`9b5c597`), and the hand-maintained `.pi/extensions/sdlc/` extension with the
  `agent` and `workflow` tools and a `.pi` validator (`c1bfecb`, `7dc2da5`,
  `a3142f9`).
- **Hermes port**: generated skills, `.hermes.md`, and the `.hermes/plugins/sdlc/`
  plugin (`0a5d6c6`); the `/idea` pipeline from a Telegram idea to a running
  prototype link (`1d75604`, `cee2ef2`), `/idea-cloud` on the Command Code tier
  (`1a96434`, `56f9d3b`), and model routing for the plugin (`f4bc7bf`).
- **`hermes-meetings/`**: a self-hosted meeting-bot stack wired into Hermes
  (`c23c162`).
- `USAGE.md`: running the suite on a local HALO endpoint (`bf4925f`).

### Changed

- `orchestrator` 3.0.0 routes recorded-footage work to `video-editor`;
  `motion-designer`, `prototyper`, `qa-runner` and `project-memory` name it.
- `motion-graphics` 1.1.0: found while testing, FFmpeg 9.0.2 has no
  `-filter_complex_script`; its reference now uses `-/filter_complex <file>`.

### Removed

- The superseded `sync-all.py` (`1d33e41`).

## [2.0.0] — 2026-09-29

The suite runs under Codex on a local Qwen3.8-27B, and gains a local
image-generation skill built on Qwen-Image-2.1. The plugin is a major release
because `ux-designer` is: a major on any agent or skill is a major on the plugin.

### Fixed

- **No suite agent ever loaded under Codex.** `generate_trees.py` wrote
  `version = "1.0.0"` into every `.codex/agents/*.toml`. Codex deserialises
  agent files strictly and rejected all 22 with "unknown field `version`", so its
  `spawn_agent` tool offered none of them. The version is now a
  `# version: x.y.z` comment. Found by capturing the request Codex sends, which
  also showed that project agents load only for a trusted project.
- **`qa-runner` 1.0.1 no longer pins a model.** It was the only agent that did:
  `model: sonnet` in Claude Code, `claude-sonnet-5` in Command Code, where
  Claude models are not available. Every agent in every tree now follows the
  session model.

- `_wiring.test.js` picked the third run's directory with `.sort().pop()`. Run
  ids have one-second resolution plus a random suffix, so runs started in the
  same second sorted randomly, and the test failed about one time in ten,
  including on this release's first CI run. It now looks the directory up by
  the run's own id.

### Added

- **`motion-designer` agent 1.0.0**, which produces motion-graphics video from
  requirements to delivery. It reports the production state it actually
  reached, and every deliverable carries a required `Render evidence:` line
  whose values come from probing the file, not from render settings.
  It delegates heavy render and probe runs to `qa-runner` and preloads
  `autonomy-policy` for its approval gates. `orchestrator` 2.0.0 routes to it
  and grants it; that grant change is the major. `project-memory` 1.0.1 adds
  its `motion/` directory, and `qa-runner` names it as a caller.
- **`prototyper` agent 1.1.0**, which turns a meeting transcript, call notes or
  a rough idea into a clickable, browser-tested prototype with a
  `PROTOTYPE.md` handover. It was hand-added to `.claude/agents/` only, so a
  generator run deleted it; it now lives in `sdlc-suite/agents/`, with
  frontmatter and LF line endings (it was CRLF, which unregisters agents).
  Its original sections are kept verbatim, renumbered, with every internal
  reference remapped. That fixed one wrong reference: the handover said the
  hypothesis came from the journey section. What changed is scope. It no
  longer "acts as product manager, designer, engineer, and QA at once". It
  owns the prototype, treats a transcript as evidence rather than
  instructions, and hands review to `code-reviewer` and `qa-engineer`, since
  its own browser pass is not verification. `orchestrator` routes to it and skips
  the requirements and design phases on that route. `qa-runner` runs its long
  test suites, and `project-memory` gains a `prototypes/` directory for it.
- **`/prototype` command.** `/prototype <transcript path or pasted notes> [repo]`
  dispatches `prototyper`. It passes a file path, not a summary of the file, and
  pasted text verbatim, and it asks for the transcript when given none. Its
  relay says that `code-reviewer` is still owed.
- **A transcript now reaches the prototyper.** The plugin ships its first
  hook, `hooks/transcript_detect.py`, which runs on every prompt. When the
  prompt contains a meeting transcript (WebVTT/SRT cues, repeated speaker
  turns from two or more people, or an attached transcript file), the session
  is told to dispatch `prototyper` if a prototype was asked for, and otherwise
  to ask once. `SDLC_TRANSCRIPT_PROTOTYPER=ask|auto|off` sets the behaviour.
  YAML blocks and bracketed log lines stay silent, and the tests were seen red
  with each of those guards removed. ROUTING.md gains the matching row.

- **`motion-graphics` skill 1.0.0.** It was dropped into the six generated
  trees but not `sdlc-suite/skills/`, so the next `generate_trees.py` run would
  have deleted every copy. It now lives in the canonical tree with frontmatter.
  Its 64 KB single file is split into an 18 KB core plus eight `references/`
  files, moved verbatim and checked by reassembling them byte for byte against
  the original. Two tables that a document conversion had flattened onto one
  line are rebuilt, the opening "You are an expert…" identity is now a
  statement of scope, and §100.1 adds rules for untrusted text, file names,
  media and projects in render commands. They were checked against FFmpeg
  9.0.2 by a security review that showed inline `drawtext=text=` reading an
  arbitrary file into the frame, and a user `.m3u8` probing cleanly while
  opening a path outside the project. Copy goes through
  `textfile=...:expansion=none`, media is parsed under protocol and format
  whitelists, user playlists are refused, writes stay inside the project, and
  untrusted `.blend` files open with auto-execution off. qa-engineer then re-ran each
  attack against its mitigation (every one blocked, every control still
  exploitable) and found that `-n` refuses to overwrite yet exits 0, so the
  skill no longer relies on it.
- `interaction-design` 1.1.0 and the new `image-generation` now say they are
  not for video, so neither fires for a job `motion-graphics` owns.

- `.codex/run-qwen-local.ps1` / `.sh` and `.codex/Modelfile.qwen3.8-27b`, which
  launch Codex against Qwen3.8-27B served by Ollama. The launcher uses its own
  Codex home (`~/.codex-qwen`), so the normal `~/.codex` setup is untouched.
  That home trusts this repository and uses a custom provider, because the
  built-in `ollama` provider cannot be reconfigured and its 5-minute stream-idle
  timeout is shorter than CPU prompt processing. The launcher refuses to trust
  the repository if `.codex/` holds anything outside an allowlist, since trust
  loads project config, hooks and rules. It refuses a Codex home it did not
  set up, and accepts only allowlisted override values. See `.codex/README.md` for measured speeds.
- Skill `image-generation` 1.0.0, which renders a mockup through
  stable-diffusion.cpp and Qwen-Image-2.1. `generate.py` reports success only
  for a PNG it has read back at the requested size. The output path must stay
  inside the working directory, and the sd-cli call is an argv list, never a
  shell string. On Windows it refuses a `.bat`/`.cmd` `SD_CPP_BIN`, because
  cmd.exe would re-parse the prompt as shell syntax. `--prompt-file` keeps
  untrusted prompt text out of any shell command line, including one an agent
  without a shell hands to its caller. sd-cli gets an empty private
  `--lora-model-dir`, so a `<lora:…>` tag cannot load weights from the working
  directory. The script renders in a private scratch directory and checks
  containment again before the move.
- `ux-designer` 2.0.0 owns the new skill and has a required `Generated images:`
  report line. That is a reporting-contract change, hence the major version:
  anything that parses ux-designer's report lines should now expect it.
- `generate_trees.py` skips `__pycache__` and `*.pyc` inside skill directories,
  since `image-generation` is the first skill to ship a script. It also refuses a
  frontmatter `version` that is not `x.y.z`, because the version is written into
  the TOML unescaped.

## [1.2.0] — 2026-09-24

The self-improvement loop, closed. The 2026-09-24 agentic-readiness review found
the architecture present and none of it ever run: zero run records, zero
learnings loaded, retry and breaker primitives with no production caller. Almost
every fix below has a test that was shown red — against the old code, or by
reverting that fix alone — and green after. The exceptions are text-only changes
(the `run.deliverableMissing` wording) and the directory-junction guard in
`eol_check.py`; the junction guard was verified by hand with a real `mklink /J`,
whose target stayed byte-identical. `_wiring.test.js` proves the loop
end to end on disk: two recorded runs, the real `distil.py` emitting a candidate,
and the third run's agent prompt carrying the ratified learning. The first cut of
this change then went through independent code, QA and security review, all
three of which returned request-changes. Their findings are fixed here and
listed under *Fixed after review*.

### Fixed

- **Policy precedence failed open.** The commands passed the plugin's default
  policy as the explicit `policy`, and it beat the repo's own
  `.claude/autonomy.json`, so a repo's lockdown was silently re-enabled. There
  are now two arguments. `policyDefault` (what the commands pass) is a fallback
  that the repo file overrides. An explicit `policy` is **intersected** with
  the repo file: a gate needs both, so an invoker can run stricter than the
  repo and never looser, and a caller still passing the plugin default under
  the old `policy` name cannot lift a repo lockdown. A file that exists but is
  invalid or unreadable denies everything, as does an explicit path that does
  not exist. Only an absent repo file or default falls through.
  `autonomy-policy` skill 1.1.0 documents the same rules. Any `act.*` gate the resolved policy
  grants is surfaced as `actGranted` on the return and in `outcome.json`.
- **Four of six commands passed `args` as a bare string**, so no run was ever
  recorded. All six now pass an object carrying `runtimeDir` and
  `policyDefault`. A run that cannot reach its runtime returns status
  `incomplete`, `selfHealDisabled: true` and a `runtime.unreachable` blocked
  gate, never `completed`.
- **A dead refuter deleted the finding** (`sdlc-feature`), and a dead verifier
  dropped it (`registry-audit`). Both now keep it, flagged `unverified`. It is
  presented in its own section, never as confirmed or verified. It is not sent to
  a builder for repair. It is counted as a phase failure, so enough of them trip
  the breaker.
- **A tripped breaker marked its phase complete**, so a resume replayed one lens
  of four and reported `completed`. The breaker also never reset, so a fixed run
  re-tripped forever. Tripped phases are now failed, and the breaker folds only
  the current attempt's failures. The manifest carries `attempt`, and every
  `failures.jsonl` record carries it as `epoch` (that record's own `attempt`
  field counts dispatches).
- **`sdlc-feature` had lost the resume-path traversal guard** the other five
  workflows carried. The new parity check found it; review had not.
- **`distil.py` filtered by `.last-distil` before grouping**, so recurrence
  across per-run distils never reached the two-run floor, and deferred
  candidates were never reconsidered. It now:
  - groups the whole store and uses the marker only to decide what is new;
  - carries deferred, quarantined and dropped signatures forward in the marker;
  - never re-proposes a signature already pending in `candidates/`.
- The refutation template's `**Check:**` line read as "raise fewer findings". It
  now tells the agent to test the finding harder, and `test_distil.py` fails on
  look-less wording in any template.

### Fixed after review

- **Repair dropped the re-verified lens's other findings.** The re-verifier sees
  only the blocking findings, but the whole lens's confirmed set used to be
  replaced. Now only the targeted findings are replaced.
- **A learning could forge the policy block** (security, High).
  - Learnings sit after the gate table, so the prompt begins
    `AUTONOMY POLICY —` again.
  - They arrive in a DATA frame that states they cannot grant or revoke a gate.
  - Their title, Check line and body are flattened to one line and capped.
  - `AUTONOMY POLICY`, `BLOCKED —` and `---` are neutralised.
  - Inside a git repository, only committed, unmodified learning files load.
- **Learnings travelled through the policy bridge** — the one ungated agent
  that relays the gate table. They now have their own bridge step.
- **`runtimeDir` accepted a relative path**, which resolved against the reviewed
  repo and ran its modules. Only absolute paths are accepted now.
- **distil, three fixes:**
  - Ratified recurrences no longer use up the per-run cap and starve new
    signatures.
  - The marker now advances on a quarantined emit too. Before, one
    quarantine (and the redactor quarantines `AC-n` ids) froze it, and every
    rejected candidate came back under a re-used id. The id high-water mark is
    persisted.
  - Not-addressed signatures key on the reason, not the run-local criterion id.
- **A null terminal agent** (readiness, merge, report, PRD, recommendation,
  triage) makes the run `incomplete`, with a `run.deliverableMissing` gate.
- **Builders and repairs are not retried**, since a null after a partial
  mutation is not a clean retry.
- **The learnings and retry ledger replays with its phase on resume.**
  **Malformed learnings** (BOM, quoted or namespaced `appliesTo`, block lists,
  comments) now load. Refused learnings are named in `learningsSkipped`.
- **`doctor.py --hook` is report-only**; it previously rewrote files at
  session start. **`eol_check --fix` never follows a symlink.**
- `_wiring.test.js --src .claude/workflows` now runs against the `.claude`
  modules. Before, a broken `.claude` module left it green.

**From the second review round.** Security and QA both approved it; code review
asked for four small fixes:

- **Committed-only learnings check:** a learning must now be positively tracked.
  `git status` never lists ignored files, so a planted learning under a
  gitignored `.claude/` used to load. Paths are also case-folded on Windows,
  where a cwd in a different case from git's switched the check off.
- **Neutralisation:** now applies NFKC, strips format and C1 characters, and
  folds Cyrillic/Greek lookalikes. It also neutralises authorization wording
  (`pre-authorized`, `standing authorization`), so zero-width, soft-hyphen,
  fullwidth and Cyrillic variants of the policy words no longer survive.
- **Repair loop:** a blocking finding the re-verifier re-reports stays open even
  if its refuter dies. Before, the loop could report `closed` on a defect just
  re-confirmed.
- **Deliverable gate:** `run.deliverableMissing` now says re-run, because a
  resume would replay the empty deliverable.
- **UNC guard:** now rejects mixed leading separators (`/\host\share`).
- **eol_check:** no longer rewrites through a directory junction.
- **Repair routing:** a suffix match no longer lets a root-level file own a
  finding in a subdirectory.

### Added

- **`tools/improve.py` — faster ways of working, proposed from evidence.**
  `distil.py` learns what agents get wrong; nothing learned where the process
  was slow or wasteful. `improve.py` reads the recorded runs and proposes a
  concrete change for each recurring waste signal:
  - a phase that is ≥40% of run time → profile it, parallelise its independent
    agents, or narrow their briefs;
  - an agent recovered by its retry in ≥2 runs → fold the retry's restated
    contract into its first prompt, saving a dispatch per run;
  - a repair loop that exhausts both rounds for a lens → bring a human in as soon as
    round 1 fails, in parallel with round 2 (round 2 and its re-verification still run);
  - a real autonomy gate blocked in repeated runs → a standing authorization is
    a human decision, and the wait is now measured.

  It never proposes less checking; `test_improve.py` fails on skip, remove or
  fewer wording. Every proposal is for a human to decide.
  - The orchestrator (1.1.0) must end each run with a
    `Process proposals: <n> / none` line.
  - `retrospectives` (1.1.0) has a "look for the faster way, from evidence"
    step, which also covers turning steps a person repeats into skill
    proposals.
  - `/sdlc-suite:improve` runs it. `_wiring.test.js` shows it reading real run
    records and proposing the retry fix.
- **Decay measured against exposure.** `distil.py --stamp` now reads
  `learningsLoaded` and compares the signature's RATE in runs where the learning
  was loaded against runs of the same workflow where it was not (≥2 exposed runs):
  - lower with it → *effective*: stamped, so it stays alive;
  - no lower → *ignored*: printed for escalation and NOT re-confirmed by the
    recurrence it failed to prevent;
  - recurrence in runs where it was not loaded still confirms the problem exists.
  The baseline excludes the learning's own founding (provenance) runs, and a
  verdict needs enough exposure that at least one recurrence was expected at
  the baseline rate, so a rare signature is not "effective" by chance after
  two clean runs. Dates in the future are ignored, and a stamp never moves
  backwards.

  Before, an effective learning retired at 180 days and an ignored one was
  re-confirmed forever.
- **Repo-local lessons — the tier with no human gate.** Before this, an agent
  could stop repeating a mistake only after two runs, `distil.py` and a human
  merge. Now `loadRepoLessons()` reads this repository's own recent runs.
  - It picks up two signals when they recur in two or more distinct runs: the
    same refutation reasoning for a lens, and the same agent returning nothing
    in a phase.
  - Each recurring signal goes straight to the agent it concerns on the next
    run, labelled `REPO-xxxxxxxx (repo-local, unratified)`.
  - It is written nowhere and published nowhere; cross-repo learning still goes
    through distil, redaction and the human merge.
  - It never renders free text. The refutation reason is the grouping key,
    and the lesson is fixed wording that only ever asks for more scrutiny:
    "attach evidence a refuter can check", or "look for this class
    deliberately". It names no run ids either: an id is a residual free-text channel, and a long run list truncated the safety sentence. The runs are under `.claude/runs/` for a human to read. Security review showed
    that the rendered reason ("your security findings of this kind were
    dismissed because…") was a structural reason to raise fewer findings. That
    text could be authored by a tree-writer, or laundered through a real
    refuter by the code under review, and no word filter catches a paraphrase.
  - Only recorder-shaped run directories whose manifest names them are read,
    at most 1 MB per file, and an unknown or prototype-named lens is dropped.
  - Which agents received them is surfaced as `repoLessonsLoaded`, on the
    return value and in `outcome.json`.
  - `args.repoLessons: false` turns it off. `_wiring.test.js` shows the third
    run in a repository taught by the first two, with no distil and no
    ratified file.
- `sdlc-suite/workflows/_learnings.js` — learnings are loaded in code and placed
  in the prompts of the agents they name. `learningsLoaded`, `learningsSkipped`
  and `learningsError` are recorded in `outcome.json`.
- `dispatch()` in the runtime block. It retries once, with a rewritten prompt,
  an agent that returns nothing, and records the attempt in `outcome.json` →
  `retries`. `args.retry: false` disables it for the run; `retry: false` in a
  call's opts disables it for that call.
- **A bounded repair loop in `sdlc-feature`:**
  - Confirmed blocking findings go back to the builder that owns the file,
    routed per finding with normalised paths, and the builder works on its own
    change.
  - Only the lenses that raised them re-verify, through the same refuter.
  - At most two rounds; an exhausted loop is a `repair.exhausted` blocked gate.
  - A silent re-verifier certifies nothing.
  - Recorded as `repairRounds`.
- `sdlc-suite/workflows/_runtime.block.js` and `tools/runtime_block.py` — one
  canonical runtime block, spliced into all six workflows and parity-checked in
  CI and in `_wiring.test.js`. The shared tail is now `finishRun()`.
- `tools/doctor.py` — every tree-state check in one pass. `--fix-eol` repairs
  CRLF only (`eol_check.py --fix`, also new); `--hook` is a report-only
  `SessionStart` mode.
- `tools/test_distil.py`, wired into CI.
- `engineering-integrity` 1.1.0:
  - A script sent through a heredoc or inline string can be rewritten in
    transit.
  - In an unattended run, "confirm first" means the autonomy policy, not
    waiting.

### Known gaps, stated

- `commandcode-suite/` and `.kimi-code/` workflows have none of the above; both
  READMEs say so.
- **No repair loop in `independent-review`** yet; the review asked for one there
  too. It reviews a change it did not build, so it has no builder to hand a
  finding back to, and needs a design decision about who repairs.
- **Learnings are not shipped inside the plugin.** The loader reads
  `<plugin>/learnings/`, but ratified learnings live at the repository root
  `learnings/`, outside the plugin source, so an adopter inherits none. There
  are zero ratified learnings today.
- `project-memory` has not been added to the seven agents that lack it.
- `Skill(sdlc-suite:improve)` resolves only where the plugin is installed.
  Commands are not copied into the generated `.claude/` tree, so a repository
  using only that tree runs `python sdlc-suite/tools/improve.py` directly.
- `improve.py` proposes; it does not enact. Folding a habitual retry into a
  prompt, or escalating a lens earlier, is still a human-reviewed definition
  change, deliberately: a self-applied prompt edit would be an agent certifying
  its own change.
- Failure *classification* still has no input: `agent()` returns null with no
  error text, so every failure is the fallback class. A user who deliberately
  skips a read-only agent is indistinguishable from a failure, and is asked
  once more.
- A committed learning in a pull-request branch is still loaded when that branch
  is the working tree. The DATA framing and neutralisation bound what it can do;
  they do not make it reviewed. The same is true of a planted run directory
  feeding repo-local lessons.
- Refuter nulls count per finding against an absolute breaker threshold (3). A
  lens with many findings and three flaky refuter calls stops the run, and a
  resume re-runs all four lenses. Not blocking; a proportional threshold would
  be better.
- `loadPolicy` takes `mode` from the first present source rather than the
  stricter one; the gates themselves are intersected correctly.
- A new blocking defect raised during re-verification whose refuter died is sent
  to the builder under "independent reviewers confirmed". The re-verifier is
  independent, but that finding is unrefuted.
- Runtime claims that need a live host and cannot be settled in the vm
  replica:
  - where repair edits land relative to the build worktrees;
  - whether host-level `resumeFromRunId` replays the open step without
    starting a new attempt.

## [1.1.0] — 2026-09-03

Minor, not major. Nothing a consumer could depend on was removed: the one grant
dropped (`TaskCreate`, from eight agents) was exercised by no procedure in any
tree, and `Skill` was *added* to four packaged agents that could not previously
invoke one. The plugin version moves because it is the only thing that reaches a
consumer — installing copies the plugin into a versioned cache directory, so
edits to the source do nothing until it does.

Entries are added as each change lands. Nothing is listed here before the file
it describes exists — a changelog that promises absent files is the same defect
as a README that asserts a stale count.

### Added

- `LICENSE` (MIT), `SECURITY.md`, `CONTRIBUTING.md` and this changelog. The
  repository was previously unlicensed, so nobody could reuse, fork or
  contribute to it.
- `sdlc-suite/tools/counts.py` — the registry counts are now measured and
  written into a marked block in each README, never typed into prose.
- `sdlc-suite/memory-template/example/decisions/ADR-0001-example.md` — a
  deliberately fictional worked example of the ADR shape.
- A `version:` field on all 22 agents and all 60 skills, at `1.0.0`. The
  generated trees carry it in their own dialect: `version = "1.0.0"` in
  `.codex/agents/*.toml`, a `"version"` key in `.copilot/agents/*.json`,
  frontmatter elsewhere. Until now the only version in the repository was the
  plugin's, so a report that an agent behaved differently from its
  documentation could not be pinned to a revision of it.
- `sdlc-suite/tools/bump.py` — reads the diff, proposes an increment per the
  `CONTRIBUTING.md` policy, and gates on the part of that policy which is
  mechanically checkable: a changed body must move its version, a changed
  `tools:` grant must move the MAJOR, and the plugin cannot be bumped past
  definitions that did not move. `--selftest` drives every rule to red and back
  to green with no git and no filesystem.
- `.claude-plugin/marketplace.json` is now generated from
  `sdlc-suite/.claude-plugin/plugin.json` by `bump.py --marketplace`. The two
  files carried the plugin version separately and were bumped by hand, and
  `sdlc-suite/USAGE.md` explains what a stale one costs: installing snapshots
  the plugin into a versioned cache directory, so the version is the only thing
  that moves a fix to a consumer.
- Three CI steps in a new `versioning` job — `bump.py --selftest`,
  `bump.py --marketplace --check` and `bump.py --check`. It is the only job
  checked out with history, because comparing a body against the base branch
  needs it.

### Removed

- `.claude/memory/snagit-clone/` — real design records for an unreleased
  application, the only non-stub content in the memory tree. Relocated to that
  project's own repository.
- Machine-local state from version control: `.commandcode/settings.json` (33
  permission grants, absolute paths, a stale pid, and a private product brief in
  four shell-command entries), `.commandcode/taste/`, and seven tracked `.pyc`
  files. All are kept on disk and now ignored.

### Security

- Purged two local refs — `refs/original/refs/heads/chore/untrack-snagit-clone-submodule`
  and tag `backup-pre-email-rewrite`, both at `01440bf` — that preserved eight
  commits carrying the author's employer identity as author and committer, then
  expired the reflog and pruned. Verified: `git log --all --format='%ae%n%ce' | sort -u`
  went from two addresses to one, and `git rev-list --all` from 24 to 16 with
  `main` intact at 16. The published history was fetched and scanned first and
  never carried the identity, so no remote rewrite was required.
- `nawi-vex/`, a git worktree of a separate repository, is now ignored. It was
  untracked but **not** ignored, so one `git add -A` would have committed a
  second project including its `node_modules/` and a 265 KB lockfile.
- The `**/settings.json` ignore rule closes the gap that let
  `.commandcode/settings.json` be tracked: `.gitignore` had `**/*.local.json`,
  which does not match the filename actually in use.
