---
name: dual-build
description: "Build one change twice in isolation, let two blind reviewers try to break both solutions, and land the survivor through a small merge queue; for changes whose blast radius justifies paying twice. Usage: /dual-build <what to build>"
---

<!-- GENERATED from sdlc-suite/commands/dual-build.md — do not edit. Run python sdlc-suite/tools/generate_trees.py -->

`<the User instruction>` below is the text that followed `/dual-build`, shown as the `User instruction:` line of this message. If there is none, ask for it rather than guessing.

A script holds the state and enforces the rules. You run it, start the agents and
relay between them. Run every step below as:

```
node "sdlc-suite/tools/factory.mjs" <command> --root .
```

It prints one JSON object. Exit 0 is done, 1 is a refusal or a negative result
(read `error` or `reason`), 2 is a usage or environment error. A `warning` can come
with exit 0: act on it. Never edit its state, and never work around a refusal: it is
the rule doing its job.

Write every free text (a bug summary, a reason, a reflection) to a file and pass it as
`"$(cat <file>)"`, as shown below. Typed between quotes, the backticks of a text that
quotes code would run in your shell.

What the user gave:

```
<the User instruction>
```

## 1. Decide whether to pay twice

Use this when a mistake would be expensive: a public contract, stored data, code
that many others call, or a problem with several plausible designs. Send a small
or easily reverted change through the normal route instead, and say so.

## 2. Write the brief

Put it in a file: the goal in one sentence on the first line, then the success
criteria. Each criterion is a command that exits 0 only when the work is done. If
you cannot write one, ask the user before starting. Then read the brief for what it
leaves open, above all what happens after the main path ends. Two builders fill the
same gap in two ways, and both can be wrong.

`start --brief <file> --check "<command>"` takes one `--check` per criterion, plus
`--setup "npm ci"` when a fresh clone needs preparing and `--timeout <seconds>` for
slow checks. On a `warning`, the checks already pass without the work: fix them
and start again.

## 3. Two builders

Start two fresh implementer agents together, in one message:
`software-engineer`, or the implementer that fits the change. Paste the
same text into both prompts: the file `brief` points to, unchanged. Tell each one
only its own `dir`, to work there and commit there, and: "do not look at any other
agent's work, do not list processes, and do not search the temp directory". Name neither the other builder nor this repository's path.

When one reports done, run `submit --task <id> --builder <1|2>`. On a refusal, give
that builder the `reason` and what the failing check's `log` says, then submit
again. If it cannot finish, run `forfeit --task <id> --builder <n> --reason "$(cat <why>)"`.

## 4. Two blind reviewers

`blind --task <id>` returns Solution A, Solution B or both, each with a `dir` and a
`diff` command. Start two fresh agents together, `code-reviewer` as
reviewer 1 and `qa-engineer` as reviewer 2. Give each the brief, the
dirs, the diff commands and this rule:

> Try to break both solutions. A rejection counts only with a script (`.mjs`,
> `.js`, `.cjs`, `.py`, otherwise `sh`) that exits 42 when the bug is there and 0
> when it is not. It runs in a fresh clone, so load the code from the current
> directory, never from an absolute path. Answer per solution: pass, or one
> summary and one script file per bug.

Do not tell them the task id, who built what, where the builders worked, or what
you think.
File what each returns, unchanged:

- `verdict --task <id> --reviewer <1|2> --solution <A|B> --pass`
- `verdict --task <id> --reviewer <1|2> --solution <A|B> --reject --summary "$(cat <bug>)" --repro <file>`

The script reproduces each bug itself. On `recorded: false`, return the `reason` to
that reviewer once: it files a script that works, or passes the solution.

## 5. Decide

`decide --task <id>` returns one outcome:

- `selected`: the winner is on `branch`. Continue with step 6.
- `repair`: send each builder its own `bugs` and nothing else. It fixes them in the
  same `dir`. Then submit, blind and review again, with fresh reviewers.
- `restart`: both solutions failed twice, so suspect the brief. Find the root cause
  before `restart --task <id> --root-cause "$(cat <cause>)"`, which gives two new dirs for
  two new builders. There is one restart per task.
- `failed`: stop, and take the bugs to the user.

The triggers in `ROUTING.md` section 1 still apply to the winner. If one fires, such as
`security-engineer`, invoke that agent before queueing.

The queue takes a task at exactly the commit the reviewers saw. A fix after `decide` is
a change of its own: cut a branch for it (`git worktree add -b <fix> <dir> factory/<task>`),
commit there, and give it to a fresh `code-reviewer` that did not write it.
Give that reviewer `git diff <reviewed commit> <fix commit>`, not the task id. Never
commit on `factory/<task>` itself.

## 6. Queue, reflect, report

1. `queue add --task <id>`, and for a reviewed fix `queue add --branch <fix> --check
   "<command>"` as well, so that both are in the same batch; add `--timeout <seconds>`
   when its checks take more than 10 minutes. Then `git fetch` and
   `queue run`. It merges up to three queued changes on the target (`--target <ref>`,
   default `origin/HEAD`) and runs all their checks. `ready` names the branch to land;
   `unreviewed` names the entries added with `--branch`. `kicked-back` returns the whole
   batch, also when a task's branch moved after it was queued: relay the `reason`, fix
   it, and add the changes again.
2. `reflect --task <id> --worked "$(cat <worked>)" --friction "$(cat <friction>)"
   --improvement "$(cat <improvement>)"`
   with `--implemented` or `--queued`. Say what this run showed, not a platitude.
3. `report --task <id>` prints the pull request body, with its `Process Reflection`.
   Use it whole: refused claims, failed checks and forfeits stay in. For a fix queued
   with `--branch`, add below it who reviewed the fix and the verdict.

The user merges. Never push or merge to the target yourself. Once merged, or dropped,
run `queue close --batch <n>`, and `clean --task <id>` to delete the clones.
