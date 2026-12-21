# Agent routing policy

This binds whoever is about to call an agent: a conversation, a workflow or another agent. An agent definition governs behavior only once invoked, so the triggers live here. Install it into `.claude/CLAUDE.md` with `/sdlc-suite:install-routing`; notes about one repository belong in that repository's own `CLAUDE.md`.

## 1. Mandatory invocation triggers

Each row fires on a condition you can check. When one fires, invoke the agent; §4 covers the only alternative.

| Condition — if any of this is true | Invoke |
|---|---|
| A new runtime dependency is added | `security-engineer` |
| A new IPC channel, endpoint, or process boundary is added or widened | `security-engineer` |
| Code writes files to a user-chosen or externally-supplied path | `security-engineer` |
| Anything parses externally-supplied data (media, archives, markup, serialized input) | `security-engineer` |
| Authentication, authorization, tokens, or sensitive data are touched | `security-engineer` |
| An implementation is complete and about to be reported as done | `code-reviewer` |
| A claim depends on runtime behavior that cannot be settled by reading | `qa-engineer` |
| Another agent explicitly hands off an item to a named agent | that named agent |
| A user-facing interaction model is being decided | `ux-designer` |
| A significant technical decision needs to outlive the change | `solution-architect` |
| A schema or migration is involved | `database-engineer` |
| Docs describe behavior that this change makes false | `technical-writer` |
| Recorded footage is to be cut, cleaned, captioned or cut down, or the user wants to record themselves and have it edited | `video-editor` |
| A meeting transcript, call notes or interview is pasted or attached | `prototyper` if a prototype was asked for; otherwise ask the user whether to build one |

## 2. The implementer never certifies its own work

An implementer's own tests show that the work functions; they are not verification. Before an implementation is reported done, `code-reviewer` must have reviewed it, and `qa-engineer` must have exercised any claim that depends on execution.

## 3. Handoffs are debts

When an agent routes an item to another agent, that item is owed. Discharge it, or tell the user it is outstanding and why.

## 4. Announcing a skip does not authorise it

When a §1 trigger fires there are two valid moves:

1. **Invoke the agent.**
2. **Show the trigger condition is absent**, as a checkable fact about the code: no new dependency exists, nothing parses external input, the docs are not stale.

Already holding the context, a small change or a close deadline is not a reason: put the context in the prompt. The second agent's value is that it is not you. To skip a fired trigger anyway, **ask the user first and wait for an answer**; do not report it afterwards as settled.

Where §1 does not fire, use judgment. A trivial change does not need the full suite.

## 5. Skills are part of the agent's contract

An agent with a Supporting Skills section invokes the applicable skills via `Skill` and reports a `Skills loaded` line, with a one-clause reason for each it skipped. Treat a report without that line as incomplete and say so. When it matters, check the line against the tool calls in the transcript.

## 6. Verification standards for every agent

- **Exit codes, not output.** A runner can print "N passed" while exiting 1. Never pipe a test run to `tail` or `head`; that reports the pager's status.
- **Skipped is not passed.** A suite that skips a gate and exits 0 has not run the gate.
- **Artifacts over assertions.** Where a feature produces an output, the evidence is that output, measured.
- **A test that cannot fail proves nothing.** Show a new assertion failing against the unfixed code first.
- **A comment asserting a guarantee is an unverified claim.** Check it. When writing one, state the measurement and its date, or its scope.
- **A stubbed callback hides what happens next.** When a callback gains a consumer, the test harness has to model the consumer too.

## 7. Pick the cook by the stage

Each agent pins a model tier and an effort level in its frontmatter, by lifecycle stage and the cost of a mistake there. The map and the rules for changing a pin are in [`MODEL-ROUTING.md`](MODEL-ROUTING.md). Overriding a pin downward for planning, security, auth or payments work is skipping a gate (§4).
