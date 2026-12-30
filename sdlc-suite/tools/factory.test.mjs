/**
 * Tests for factory.mjs. Run with `node sdlc-suite/tools/factory.test.mjs`.
 *
 * No test framework, like stage_cost.test.mjs: the exit code is the result. Every
 * case spawns the real CLI against its own throwaway repository, with TMPDIR
 * pointing inside this run's directory, so nothing here touches this repository.
 *
 * Proven capable of failing: each of these was injected into a copy of factory.mjs,
 * one at a time, on 2026-12-29, and the named test went red. The tests for the bugs
 * of the first review also went red on the code that had them.
 *   - fetching into a clone without --no-write-fetch-head, or fetching every ref
 *       -> "a builder's clone holds nothing that leads to the other builder ..."
 *   - one clone shared by all checks; no --setup in a check's clone
 *       -> "every check runs in its own fresh clone of the commit ..."
 *   - accepting a dirty tree, a HEAD off the base, or a red check
 *       -> "submit refuses work that is dirty, absent, off the base or red ..."
 *   - killing the timed-out command but not its process group
 *       -> "a timed-out command fails and takes its children with it"
 *   - no signal handlers, or ones that exit without an answer
 *       -> "an interrupted run answers in JSON with exit 2 ..."
 *   - passing GIT_* on -> "GIT_* variables of a hook do not redirect the tool ..."
 *   - showing the builder's own commit; a status with the builders, or only their
 *     directories, in it; a diff command without its final --; B on a tie
 *       -> "a reviewer gets the exact tree as one neutral commit ..."
 *   - reviewing a submission its builder went past -> "blind waits when a builder ..."
 *   - a fixed label -> "the label is drawn at random ..."
 *   - one exit of 42 is enough; any non-zero exit is a bug; no test for a script
 *     that names a review directory
 *       -> "a claim that does not exit 42 twice is refused, and kept"
 *   - not running the script on the other solution; allowing a pass after a rejection
 *       -> "a reproduced bug blocks its solution, replaces a pass ..."
 *   - no sort by changed lines; deciding with a verdict missing
 *       -> "the change with fewer lines wins, and decide waits for every verdict"
 *       (the first got past an earlier version of this test whenever the shorter
 *       solution drew A, so the test now waits for a draw where it is B)
 *   - three attempts, three rounds, or a repair that points into the repository
 *       -> "a shared bug blocks both; two rounds, one restart, then failed"
 *   - no recheck that the review is still open
 *       -> "a rejection still running when the review closes is kept as refused"
 *   - writing a state version without the exclusive link
 *       -> "a writer that was overtaken applies its change again ..."
 *       (an earlier test, eight writers at once, missed this in one run of two)
 *   - merging the branch and not the pinned commit, or without a word that it moved;
 *     a check per entry; a duplicate in the queue or in the open batch; a second open
 *     batch; never closing a merged one; a tag taken for the branch of that name;
 *     refs kept for entries that were refused or left the queue
 *       -> "a green batch is one new branch ..."
 *   - looking for a merged batch only in its own target, or only in the next run's
 *       -> "a batch closes once it is in its own target ..."
 *   - no ref that keeps a queued commit, or a task's base
 *       -> "a queued commit and the base of a task outlive the branches ..."
 *   - queuing a task whose branch moved;
 *     no kick-back once it moves; a report without the later commits
 *       -> "a task is queued at exactly the reviewed commit ..."
 *   - matching the --branch argument as typed; keeping its ^ or ~ suffix; asking git only
 *     about the argument without its suffix
 *       -> "a task branch cannot come in with --branch ..."
 *   - no `unreviewed`, or every entry in it
 *       -> "a fix cut from the winner lands beside it ..."
 *   - the default timeout for every branch -> "a branch brings its own timeout ..."
 *   - no look at the target after the checks -> "a target that moves while the checks run ..."
 *   - looking for the whole path of a review directory in a script
 *       -> "a script that names a review directory by its real path ..."
 *   - reading the user's configuration in the clones; no protocol.file.allow or
 *     core.attributesFile over it -> "the git configuration of the user changes no result"
 *   - no safe.directory for the fetch into a clone
 *       -> "a repository of another owner, trusted by safe.directory ..."
 *   - the user's configuration in the fetch into a clone
 *       -> "fsck settings of the user do not reach the fetch into a clone"
 *   - refusing any branch whose name ends in factory/<task> -> "a task branch cannot come in ..."
 *   - counting lines in the user's repository; no i18n.logOutputEncoding over theirs
 *       -> "the git configuration of the user changes no result"
 *   - a way back that does not save the fix first -> "a task is queued at exactly ..."
 *   - escaping `<` alone, or inside code spans too; collapsing the spaces of a check
 *       -> "the report shows code spans and prose as they were typed"
 *   - no `* !diff` in a review clone -> "a file marked -diff still counts ..."
 *   - core.fsmonitor left to the builder -> "submit runs no file system monitor ..."
 *   - copying over a link, or into a linked directory -> "a repair does not write through ..."
 *   - no zero-width space after @, # or GH- -> "the report mentions no account ..."
 *   - giving parseArgs an option and its value apart -> "a free text may start with a dash"
 *   - a free text between plain quotes in the command -> "the command keeps free text ..."
 *   - a kicked-back batch that stays queued -> "a conflict or a red check kicks ..."
 *   - a report without the refused claims, or without a reflection
 *       -> "the report waits for the reflection, then hides nothing"
 *   - clean deleting every task's refs -> "clean deletes this task's directories ..."
 *   - an unvalidated task id; a failed start that keeps its state (missed until the
 *     test had a start whose --setup fails); a start beside a branch named `factory`
 *       -> "bad input is a usage error, and an id never becomes a path"
 */

import assert from 'node:assert'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { spawn, spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

// Run from a git hook, these would point the fixtures' git calls at the hook's repository.
for (const k of Object.keys(process.env)) if (k.startsWith('GIT_')) delete process.env[k]
const CLI = path.join(path.dirname(fileURLToPath(import.meta.url)), 'factory.mjs')
const DIR = fs.mkdtempSync(path.join(os.tmpdir(), 'factory-test-'))
const ENV = { ...process.env, TMPDIR: path.join(DIR, 'tmp') }
fs.mkdirSync(ENV.TMPDIR)

let passed = 0
async function test(name, fn) {
  try {
    await fn()
    passed++
    console.log(`  pass  ${name}`)
  } catch (e) {
    process.exitCode = 1
    console.log(`  FAIL  ${name}\n        ${e.message}`)
  }
}

const sh = (cwd, command) => {
  const r = spawnSync('sh', ['-c', command], { cwd, encoding: 'utf8' })
  assert.strictEqual(r.status, 0, `${command}: ${r.stderr}`)
  return r.stdout.trim()
}
const file = (name, text) => {
  const p = path.join(DIR, name)
  fs.writeFileSync(p, text)
  return p
}
const lines = p => fs.existsSync(p) ? fs.readFileSync(p, 'utf8').trim().split('\n').length : 0

/** Run the CLI and expect an exit status. JSON comes back parsed, a report as text. */
function cli(status, root, ...args) {
  return cliIn(ENV, status, root, ...args)
}
function cliIn(env, status, root, ...args) {
  const r = spawnSync(process.execPath, [CLI, ...args, '--root', root], { cwd: DIR, encoding: 'utf8', env })
  assert.strictEqual(r.status, status, `${args.join(' ')} exited ${r.status}: ${r.stdout}${r.stderr}`)
  return args[0] === 'report' && status === 0 ? r.stdout : JSON.parse(r.stdout)
}
/** The same without waiting: a promise of the exit status. */
const later = (root, args, env = ENV) => new Promise(resolve =>
  spawn(process.execPath, [CLI, ...args, '--root', root], { cwd: DIR, env, stdio: 'ignore' }).on('close', resolve))
const appears = async p => { for (let i = 0; i < 300 && !fs.existsSync(p); i++) await new Promise(r => setTimeout(r, 100)) }

let repos = 0
function repo() {
  const root = path.join(DIR, `repo-${++repos}`)
  fs.mkdirSync(root)
  sh(root, 'git init -q -b main && git config user.name U && git config user.email u@example.com')
  // A file named HEAD makes a bare `HEAD` ambiguous to git, in every command that takes paths too.
  sh(root, 'echo base > base.txt && echo x > HEAD && git add -A && git commit -qm base')
  return root
}

const BRIEF = file('brief.md', '# Say <hello>\n\nDetail.\n')
const CHECK = 'test -f out.txt'
const FAST = 'exit 0' // a check for cases that are not about checks
const start = (root, ...args) => cli(0, root, 'start', '--brief', BRIEF, ...args)
const commit = (dir, text, name = 'out.txt') => {
  fs.writeFileSync(path.join(dir, name), text)
  sh(dir, 'git add -A && GIT_AUTHOR_NAME=TellTale git commit -qm "by TellTale"')
}
const submit = (root, task, n, status = 0) => cli(status, root, 'submit', '--task', task, '--builder', String(n))

/** Commit, submit and blind one text per builder. Returns the texts' labels too. */
function review(root, s, texts) {
  texts.forEach((text, i) => { commit(s.builders[i].dir, text); submit(root, s.task, i + 1) })
  const { solutions } = cli(0, root, 'blind', '--task', s.task)
  const labelOf = text => Object.keys(solutions).find(l => fs.readFileSync(path.join(solutions[l].dir, 'out.txt'), 'utf8') === text)
  return { solutions, labels: texts.map(labelOf) }
}
const pass = (root, task, reviewer, label, status = 0) =>
  cli(status, root, 'verdict', '--task', task, '--reviewer', String(reviewer), '--solution', label, '--pass')
const reject = (root, task, reviewer, label, repro, status = 0, summary = 'it is bad') =>
  cli(status, root, 'verdict', '--task', task, '--reviewer', String(reviewer), '--solution', label, '--reject', '--summary', summary, '--repro', repro)
const passAll = (root, task) => { for (const r of [1, 2]) for (const l of ['A', 'B']) pass(root, task, r, l) }
const decide = (root, task, status = 0) => cli(status, root, 'decide', '--task', task)

const BAD = file('bad.sh', 'if grep -q bad out.txt; then exit 42; fi\n')

/** A selected task in a new repository: builder 1 wrote one line, builder 2 three. */
function selected(...args) {
  const root = repo()
  const s = start(root, '--check', FAST, ...args)
  const r = review(root, s, ['short\n', 'a\nb\nc\n'])
  passAll(root, s.task)
  return { root, s, ...r, decision: decide(root, s.task) }
}

// --- isolation and checks ----------------------------------------------------------

await test('a builder\'s clone holds nothing that leads to the other builder or the repository', () => {
  const root = repo()
  const first = start(root, '--check', FAST)
  commit(first.builders[0].dir, 'x\n')
  const { commit: other } = submit(root, first.task, 1)
  const { builders } = start(root, '--check', FAST)
  for (const { dir } of builders) {
    assert.strictEqual(sh(dir, 'git remote'), '')
    assert.strictEqual(sh(dir, 'git for-each-ref --format="%(refname)"'), 'refs/heads/work')
    const text = fs.readdirSync(path.join(dir, '.git'), { recursive: true, withFileTypes: true })
      .filter(f => f.isFile()).map(f => fs.readFileSync(path.join(f.parentPath, f.name), 'latin1')).join('\n')
    assert.ok(!text.includes(DIR), 'a file under .git holds a path')
    assert.notStrictEqual(spawnSync('git', ['cat-file', '-e', other], { cwd: dir }).status, 0, 'another submission is in the clone')
  }
})

await test('every check runs in its own fresh clone of the commit, after the setup', () => {
  const root = repo()
  const setups = path.join(DIR, 'setups')
  const s = start(root, '--setup', `echo x >> ${setups}; mkdir ready`, '--check', CHECK, '--check', 'test -d ready && ! test -e left && touch left', '--check', '! test -e left')
  assert.deepStrictEqual(s.baseline.map(b => b.exit), [1, 0, 0])
  assert.strictEqual(lines(setups), 5, 'two builders and three checks')
  const { dir } = s.builders[0]
  commit(dir, 'out.txt\n', '.gitignore')
  fs.writeFileSync(path.join(dir, 'out.txt'), 'ignored, so not in the commit\n')
  const r = submit(root, s.task, 1, 1)
  assert.deepStrictEqual(r.checks.map(c => c.exit), [1, 0, 0])
})

await test('submit refuses work that is dirty, absent, off the base or red, and says why', () => {
  const root = repo()
  const s = start(root, '--check', CHECK)
  const { dir } = s.builders[0]
  const refused = why => {
    const r = submit(root, s.task, 1, 1)
    assert.strictEqual(r.accepted, false)
    assert.match(r.reason, why)
    return r
  }
  refused(/no commit beyond the base/)
  fs.writeFileSync(path.join(dir, 'out.txt'), 'x\n')
  refused(/uncommitted changes[^]*out\.txt/)
  sh(dir, 'git checkout -q --orphan alone && git add -A && git commit -qm alone')
  refused(/does not descend/)
  sh(dir, 'git checkout -q work')
  commit(dir, 'x\n', 'wrong-name.txt')
  assert.match(fs.readFileSync(refused(/1 of 1 checks failed/).checks[0].log, 'utf8'), /\[exit 1\]/)
  cli(1, root, 'blind', '--task', s.task)
  commit(dir, 'x\n')
  assert.strictEqual(submit(root, s.task, 1).commit, sh(dir, 'git rev-parse HEAD'))
})

await test('a timed-out command fails and takes its children with it', async () => {
  const root = repo()
  const alive = path.join(DIR, 'alive')
  const t0 = Date.now()
  const s = start(root, '--timeout', '1', '--check', `(sleep 3; touch ${alive}; sleep 60) & exec sleep 60`)
  assert.strictEqual(s.baseline[0].exit, 124)
  assert.ok(Date.now() - t0 < 30000, 'waited for the children')
  await new Promise(r => setTimeout(r, 3000))
  assert.ok(!fs.existsSync(alive), 'the child outlived the timeout')
})

await test('an interrupted run answers in JSON with exit 2, and leaves no clone behind', async () => {
  const root = repo()
  const tmp = path.join(DIR, 'killed')
  const marker = path.join(DIR, 'started')
  fs.mkdirSync(tmp)
  const child = spawn(process.execPath, [CLI, 'start', '--brief', BRIEF, '--check', `touch ${marker}; sleep 60`, '--work-dir', tmp, '--root', root], { env: ENV })
  let out = ''
  child.stdout.on('data', data => { out += data })
  const ended = new Promise(resolve => child.on('close', resolve))
  await appears(marker)
  child.kill('SIGTERM')
  assert.strictEqual(await ended, 2)
  assert.deepStrictEqual(JSON.parse(out), { error: 'stopped by SIGTERM' })
  assert.deepStrictEqual(fs.readdirSync(tmp), [])
})

await test('GIT_* variables of a hook do not redirect the tool, nor what it runs', () => {
  const [root, other] = [repo(), repo()]
  const env = { ...ENV, GIT_DIR: path.join(other, '.git'), GIT_WORK_TREE: other, GIT_INDEX_FILE: path.join(other, '.git', 'index') }
  const r = spawnSync(process.execPath, [CLI, 'start', '--brief', BRIEF, '--check', 'test -z "$GIT_DIR"', '--root', root], { encoding: 'utf8', env })
  assert.strictEqual(r.status, 0, r.stderr)
  assert.strictEqual(JSON.parse(r.stdout).baseline[0].exit, 0)
  assert.ok(fs.existsSync(path.join(root, '.git', 'factory')) && !fs.existsSync(path.join(other, '.git', 'factory')))
})

// --- the blind review ----------------------------------------------------------------

await test('a reviewer gets the exact tree as one neutral commit, and nothing names its builder', () => {
  const root = repo()
  const s = start(root, '--check', FAST)
  const { solutions, labels } = review(root, s, ['one\n', 'two\n'])
  labels.forEach((l, i) => {
    const { dir, diff } = solutions[l]
    assert.strictEqual(sh(dir, 'git rev-parse HEAD^{tree}'), sh(s.builders[i].dir, 'git rev-parse HEAD^{tree}'))
    assert.strictEqual(sh(dir, 'git rev-parse HEAD^'), s.base)
    assert.ok(!sh(dir, 'git log --all --format="%an %ae %cn %ce %B"').includes('TellTale'))
    assert.notStrictEqual(spawnSync('git', ['cat-file', '-e', sh(s.builders[i].dir, 'git rev-parse HEAD')], { cwd: dir }).status, 0, 'the builder\'s commit is in the clone')
    assert.match(sh(dir, diff), /\+(one|two)/)
  })
  const [a, b] = ['A', 'B'].map(l => sh(solutions[l].dir, 'git log -1 --format="%an %ae %at %cn %ce %ct %B"'))
  assert.strictEqual(a, b)
  const open = cli(0, root, 'status', '--task', s.task)
  assert.strictEqual(open.phase, 'review')
  const shown = JSON.stringify(open)
  assert.ok(!shown.includes('"builder"'), 'status ties something to a builder')
  for (const { dir } of s.builders) {
    assert.ok(!shown.includes(sh(dir, 'git rev-parse HEAD')) && !shown.includes(dir), 'status leads to a builder\'s repository')
  }
  submit(root, s.task, 1, 1)
  passAll(root, s.task)
  assert.strictEqual(decide(root, s.task).solution, 'A', 'A wins a tie')
  assert.strictEqual(cli(0, root, 'status', '--task', s.task).reviews[0].solutions[labels[0]].builder, 1)
})

await test('the label is drawn at random, and a forfeited builder has none', () => {
  const root = repo()
  const seen = new Set()
  for (let i = 0; i < 20 && seen.size < 2; i++) {
    const s = start(root, '--check', FAST)
    cli(0, root, 'forfeit', '--task', s.task, '--builder', '2', '--reason', 'gave up')
    submit(root, s.task, 2, 1)
    const { solutions } = review(root, s, ['x\n'])
    assert.strictEqual(Object.keys(solutions).length, 1)
    seen.add(Object.keys(solutions)[0])
  }
  assert.strictEqual(seen.size, 2)
})

await test('blind waits when a builder went on after its submission', () => {
  const root = repo()
  const s = start(root, '--check', FAST)
  s.builders.forEach(({ dir }, i) => { commit(dir, 'x\n'); submit(root, s.task, i + 1) })
  commit(s.builders[1].dir, 'later\n')
  assert.match(cli(1, root, 'blind', '--task', s.task).error, /builder 2 is no longer at its accepted submission/)
  submit(root, s.task, 2)
  cli(0, root, 'blind', '--task', s.task)
})

await test('a claim that does not exit 42 twice is refused, and kept', () => {
  const root = repo()
  const s = start(root, '--check', FAST, '--timeout', '2')
  const { solutions } = review(root, s, ['x\n', 'y\n'])
  const flaky = path.join(DIR, 'flaky')
  const claims = {
    'exit 0\n': [0, 0],
    'exit 1\n': [1, 1],
    'no-such-command\n': [127, 127],
    'sleep 60\n': [124, 124],
    [`test -e ${flaky} && exit 0; touch ${flaky}; exit 42\n`]: [42, 0],
  }
  for (const [script, exits] of Object.entries(claims)) {
    const r = reject(root, s.task, 1, 'A', file('claim.sh', script), 1)
    assert.strictEqual(r.recorded, false)
    assert.ok(r.reason)
    assert.deepStrictEqual(r.runs, { A: exits })
  }
  // It would reproduce, against A, whichever solution it was meant to run on.
  assert.match(reject(root, s.task, 1, 'B', file('fixed.sh', `cd ${solutions.A.dir} && exit 42\n`), 1).reason, /names a review directory/)
  assert.strictEqual(cli(0, root, 'status', '--task', s.task).refused.length, 6)
  passAll(root, s.task)
  assert.strictEqual(decide(root, s.task).outcome, 'selected')
})

await test('a reproduced bug blocks its solution, replaces a pass and cannot be passed again', () => {
  const root = repo()
  const s = start(root, '--check', FAST)
  const { labels: [bad, good] } = review(root, s, ['bad\n', 'x\ny\nz\n'])
  passAll(root, s.task)
  assert.deepStrictEqual(reject(root, s.task, 1, bad, BAD), { recorded: true, blocks: [bad], runs: { [bad]: [42, 42], [good]: [0] } })
  pass(root, s.task, 1, bad, 1)
  const d = decide(root, s.task)
  assert.deepStrictEqual([d.solution, d.builder, d.bugs.length], [good, 2, 1])
  assert.strictEqual(sh(root, `git rev-parse ${d.branch}`), sh(s.builders[1].dir, 'git rev-parse HEAD'))
})

await test('scripts run by extension: node and python3', () => {
  const root = repo()
  const s = start(root, '--check', FAST)
  const { labels: [bad] } = review(root, s, ['bad\n', 'x\n'])
  const js = "import fs from 'node:fs'\nprocess.exit(fs.readFileSync('out.txt', 'utf8') === 'bad\\n' ? 42 : 0)\n"
  assert.strictEqual(reject(root, s.task, 1, bad, file('r.mjs', js)).recorded, true)
  assert.strictEqual(reject(root, s.task, 2, bad, file('r.py', "import sys\nsys.exit(42 if open('out.txt').read() == 'bad\\n' else 0)\n")).recorded, true)
})

await test('the change with fewer lines wins, and decide waits for every verdict', () => {
  const root = repo()
  let s, short
  // Until the shorter one is B: under A it would win without the rule.
  for (let i = 0; i < 20 && short !== 'B'; i++) {
    s = start(root, '--check', FAST);
    [, short] = review(root, s, ['a\nb\nc\n', 'short\n']).labels
  }
  assert.strictEqual(short, 'B')
  for (const [r, l] of [[1, 'A'], [1, 'B'], [2, 'A']]) pass(root, s.task, r, l)
  assert.match(decide(root, s.task, 1).error, /reviewer 2 on B/)
  pass(root, s.task, 2, 'B')
  assert.strictEqual(decide(root, s.task).solution, 'B')
})

await test('a shared bug blocks both; two rounds, one restart, then failed', () => {
  const root = repo()
  let s = start(root, '--check', FAST)
  const round = tag => {
    review(root, s, [`bad ${tag}\n`, `bad\n${tag}\n`])
    assert.deepStrictEqual(reject(root, s.task, 1, 'A', BAD).blocks.sort(), ['A', 'B'])
    pass(root, s.task, 1, 'B')
    for (const l of ['A', 'B']) pass(root, s.task, 2, l)
    return decide(root, s.task)
  }
  const repair = round(1)
  assert.deepStrictEqual([repair.outcome, repair.round, repair.repairs.length], ['repair', 2, 2])
  for (const { builder, dir, bugs } of repair.repairs) {
    assert.strictEqual(dir, s.builders[builder - 1].dir)
    assert.ok(bugs[0].repro.startsWith(dir), 'the script a builder gets must not lead to the repository')
    assert.strictEqual(spawnSync('sh', [bugs[0].repro], { cwd: dir }).status, 42)
    assert.strictEqual(sh(dir, 'git status --porcelain'), '')
  }
  cli(1, root, 'blind', '--task', s.task)
  cli(1, root, 'restart', '--task', s.task, '--root-cause', 'too early')
  assert.strictEqual(round(2).outcome, 'restart')
  cli(2, root, 'restart', '--task', s.task)
  const again = cli(0, root, 'restart', '--task', s.task, '--root-cause', 'the brief was wrong')
  assert.deepStrictEqual([again.attempt, again.round, again.base], [2, 1, s.base])
  s = again
  assert.strictEqual(round(3).outcome, 'repair')
  assert.strictEqual(round(4).outcome, 'failed')
  cli(1, root, 'restart', '--task', s.task, '--root-cause', 'once more')
  cli(1, root, 'queue', 'add', '--task', s.task)
})

await test('two forfeits end the attempt: a restart is allowed once, then the task failed', () => {
  const root = repo()
  const s = start(root, '--check', FAST)
  const both = () => [1, 2].map(n => cli(0, root, 'forfeit', '--task', s.task, '--builder', String(n), '--reason', 'stuck')).at(-1)
  assert.strictEqual(both().phase, 'restart')
  cli(0, root, 'restart', '--task', s.task, '--root-cause', 'no one could')
  assert.strictEqual(both().phase, 'failed')
})

await test('a rejection still running when the review closes is kept as refused', async () => {
  const root = repo()
  const s = start(root, '--check', FAST)
  const { labels: [bad] } = review(root, s, ['bad\n', 'x\n'])
  passAll(root, s.task)
  const [marker, go] = [path.join(DIR, 'running'), path.join(DIR, 'go')]
  const slow = file('slow.sh', `touch ${marker}; while ! test -e ${go}; do sleep 0.1; done; exit 42\n`)
  const verdict = later(root, ['verdict', '--task', s.task, '--reviewer', '1', '--solution', bad, '--reject', '--summary', 'late', '--repro', slow])
  await appears(marker)
  decide(root, s.task)
  fs.writeFileSync(go, '')
  assert.strictEqual(await verdict, 1)
  const [claim] = cli(0, root, 'status', '--task', s.task).refused
  assert.deepStrictEqual([claim.summary, claim.runs[bad]], ['late', [42, 42]])
})

// --- the queue -------------------------------------------------------------------------

const branch = (root, name, text = name) =>
  sh(root, `git checkout -q -b ${name} main && echo ${text} > ${name.split('-')[0]}.txt && git add -A && git commit -qm ${name} && git checkout -q main`)
const add = (root, name, check = FAST, status = 0) => cli(status, root, 'queue', 'add', '--branch', name, '--check', check)

await test('a writer that was overtaken applies its change again, so neither is lost', async () => {
  const root = repo()
  for (const x of ['a', 'b', 'c']) branch(root, x)
  add(root, 'a')
  cli(0, root, 'queue', 'run') // with a batch open, `queue add` calls git between reading the state and writing it
  const [bin, reading, go] = ['bin', 'reading', 'overtaken'].map(x => path.join(DIR, x))
  fs.mkdirSync(bin)
  fs.writeFileSync(path.join(bin, 'git'), `#!/bin/sh
case "$*" in *merge-base*) touch ${reading}; while ! test -e ${go}; do sleep 0.1; done;; esac
PATH=\${PATH#*:} exec git "$@"
`, { mode: 0o755 })
  const slow = later(root, ['queue', 'add', '--branch', 'b', '--check', FAST], { ...ENV, PATH: `${bin}:${ENV.PATH}` })
  await appears(reading)
  add(root, 'c')
  fs.writeFileSync(go, '')
  assert.strictEqual(await slow, 0)
  assert.deepStrictEqual(cli(0, root, 'queue', 'status').queued, ['c', 'b'])
})

await test('a green batch is one new branch: the pinned commits, each check once, nothing else moved', () => {
  const root = repo()
  const count = path.join(DIR, 'count')
  for (const x of ['a', 'b', 'c']) branch(root, x)
  sh(root, 'git tag b main') // git alone would take `b` to be the tag
  for (const x of ['a', 'b']) add(root, x, `echo x >> ${count}; test -f a.txt && test -f b.txt`)
  assert.match(add(root, 'refs/heads/a', FAST, 1).error, /already queued as a/)
  sh(root, 'git branch -f a c') // after the add, so not in the batch
  fs.writeFileSync(path.join(root, 'base.txt'), 'mine\n')
  sh(root, 'git add -A && echo untracked > new.txt')
  const seen = () => sh(root, 'git rev-parse HEAD main; git symbolic-ref HEAD; git status --porcelain; git diff HEAD --')
  const before = seen()
  const r = cli(0, root, 'queue', 'run')
  assert.deepStrictEqual([r.status, r.branch, r.entries], ['ready', `factory/batch-${r.batch}`, ['a', 'b']])
  assert.strictEqual(seen(), before)
  assert.strictEqual(sh(root, `git ls-tree --name-only ${r.branch}`), 'HEAD\na.txt\nb.txt\nbase.txt')
  assert.match(r.warning, /^a moved/)
  assert.strictEqual(sh(root, 'git for-each-ref refs/factory'), '', 'the refs of entries that left the queue')
  assert.strictEqual(lines(count), 1)

  assert.match(add(root, 'b', FAST, 1).error, /already in batch 1, which is open/)
  add(root, 'c')
  assert.match(cli(1, root, 'queue', 'run').error, /still open/)
  sh(root, `git stash -q && git merge -q --ff-only ${r.branch}`)
  cli(0, root, 'queue', 'run') // the merged batch closed by itself
  const { open, history } = cli(0, root, 'queue', 'status')
  assert.deepStrictEqual([history.map(h => h.status), open.entries], [['merged'], ['c']])
  assert.strictEqual(cli(0, root, 'queue', 'close', '--batch', String(open.batch)).status, 'dropped')
})

await test('a conflict or a red check kicks the whole batch back and leaves no branch', () => {
  const root = repo()
  branch(root, 'same-1')
  branch(root, 'same-2')
  branch(root, 'z')
  for (const [names, check, why] of [[['same-1', 'same-2'], FAST, /same-2 does not merge/], [['same-1', 'z'], 'exit 7', /exited 7/]]) {
    for (const x of names) add(root, x, check)
    const r = cli(1, root, 'queue', 'run')
    assert.deepStrictEqual([r.status, r.entries], ['kicked-back', names])
    assert.match(r.reason, why)
    assert.ok(fs.existsSync(r.log))
  }
  const { queued, open, history } = cli(0, root, 'queue', 'status')
  assert.deepStrictEqual([queued, open, history.length], [[], null, 2])
  assert.strictEqual(sh(root, 'git branch --list "factory/*"'), '')
})

await test('a batch closes once it is in its own target, or in that of the next run', () => {
  const root = repo()
  for (const x of ['a', 'b', 'c']) branch(root, x)
  sh(root, 'git branch release')
  const land = (name, where) => {
    add(root, name)
    const r = cli(0, root, 'queue', 'run', '--target', 'release')
    sh(root, `git checkout -q ${where} && git merge -q ${r.branch} && git checkout -q main`)
  }
  land('a', 'release')
  add(root, 'c')
  cli(0, root, 'queue', 'run') // for main, which does not have batch 1
  assert.strictEqual(cli(0, root, 'queue', 'close', '--batch', '2').status, 'dropped')
  land('b', 'main')
  add(root, 'c')
  cli(0, root, 'queue', 'run')
  assert.deepStrictEqual(cli(0, root, 'queue', 'status').history.map(h => h.status), ['merged', 'dropped', 'merged'])
})

await test('a queued commit and the base of a task outlive the branches they came from', () => {
  const root = repo()
  for (const x of ['x', 'side']) branch(root, x)
  add(root, 'x')
  const s = start(root, '--check', FAST, '--base', 'side')
  sh(root, 'git branch -q -D x side && git reflog expire --expire=now --all && git gc -q --prune=now')
  for (const n of ['1', '2']) cli(0, root, 'forfeit', '--task', s.task, '--builder', n, '--reason', 'stuck')
  cli(0, root, 'restart', '--task', s.task, '--root-cause', 'r')
  assert.strictEqual(cli(0, root, 'queue', 'run').status, 'ready')
})

/** Commit `name` on `on`, and go back to main. */
const onBranch = (root, on, name) =>
  sh(root, `git checkout -q ${on} && echo x > ${name} && git add ${name} && git commit -qm "add ${name}" && git checkout -q main`)
const reflected = (root, task) => cli(0, root, 'reflect', '--task', task, '--worked', 'a', '--friction', 'b', '--improvement', 'c', '--queued')

await test('a task is queued at exactly the reviewed commit, whatever moved its branch', () => {
  const { root, s, decision: { branch: own, commit: reviewed } } = selected()
  const queue = status => cli(status, root, 'queue', 'add', '--task', s.task)
  reflected(root, s.task)
  cli(2, root, 'queue', 'add', '--task', s.task, '--reviewed', 'someone')
  onBranch(root, own, 'late')
  assert.match(queue(1).error, new RegExp(`git branch <fix> ${own}.*git switch <fix>.*git update-ref refs/heads/${own} ${reviewed}`))
  const report = cli(0, root, 'report', '--task', s.task)
  assert.ok(report.includes(`Reviewed: commit \`${reviewed}\``) && /add late \(not part of the reviewed change\)/.test(report), report)
  assert.doesNotMatch(report, /not queued|was queued/i)
  onBranch(root, 'main', 'other')
  sh(root, `git checkout -q ${own} && git reset -q --hard ${reviewed} && git rebase -q main && git checkout -q main`)
  queue(1)
  sh(root, `git branch -f ${own} ${s.base}`)
  queue(1)
  sh(root, `git branch -q -D ${own}`)
  queue(0)
  sh(root, `git branch ${own} main`) // moved while queued
  assert.match(cli(1, root, 'queue', 'run').reason, /moved after it was queued\. Put the fix on its own branch.*then point it back/)
})

await test('a task branch cannot come in with --branch, however it is spelled', () => {
  const { root, decision: { branch: own } } = selected()
  const refused = name => assert.match(add(root, name, FAST, 1).error, /branch of a task/, name)
  for (const name of [own, `heads/${own}`, `refs/heads/${own}`, `${own}^0`, `${own}~0`, `${own}@{0}`]) refused(name)
  sh(root, `git checkout -q ${own}`)
  for (const name of ['HEAD', '@']) refused(name)
  sh(root, 'git checkout -q main')
  refused('@{-1}')
  sh(root, `git branch --track -q follows ${own}`)
  refused('follows@{u}')
  sh(root, 'git branch factory/0123abcd main')
  add(root, 'factory/0123abcd') // of no task this store knows
  sh(root, `git branch fix/${own} ${own} && git update-ref refs/remotes/origin/${own} ${own}`)
  refused(`origin/${own}`)
  add(root, `fix/${own}`) // not under factory/
})

await test('a fix cut from the winner lands beside it, and the queue lists it as unreviewed', () => {
  const { root, s, decision: { branch: own } } = selected()
  sh(root, `git branch fix ${own}`)
  onBranch(root, 'fix', 'mended')
  assert.deepStrictEqual(cli(0, root, 'queue', 'add', '--task', s.task).unreviewed, [])
  assert.deepStrictEqual(add(root, 'fix').unreviewed, ['fix'])
  assert.deepStrictEqual(cli(0, root, 'queue', 'status').unreviewed, ['fix'])
  const r = cli(0, root, 'queue', 'run')
  assert.deepStrictEqual(r.unreviewed, ['fix'])
  assert.strictEqual(sh(root, `git ls-tree --name-only ${r.branch}`), 'HEAD\nbase.txt\nmended\nout.txt')
  cli(0, root, 'queue', 'close', '--batch', String(r.batch))
  add(root, 'fix', 'exit 7')
  assert.deepStrictEqual(cli(1, root, 'queue', 'run').unreviewed, ['fix'])
})

await test('a branch brings its own timeout to the queue', () => {
  const root = repo()
  sh(root, 'git checkout -q -b slow && echo s > s.txt && git add -A && git commit -qm slow && git checkout -q main')
  const add = (status, ...more) => cli(status, root, 'queue', 'add', '--branch', 'slow', '--check', 'sleep 5', ...more)
  add(2, '--timeout', '0')
  add(0, '--timeout', '1')
  assert.match(cli(1, root, 'queue', 'run').reason, /exited 124/)
  add(0)
  assert.strictEqual(cli(0, root, 'queue', 'run').status, 'ready')
  const { s, root: other } = selected()
  cli(2, other, 'queue', 'add', '--task', s.task, '--timeout', '5')
})

await test('a target that moves while the checks run is a warning that names the tested commit', () => {
  const root = repo()
  branch(root, 'a')
  const tested = sh(root, 'git rev-parse main')
  add(root, 'a', `git -C '${root}' commit -q --allow-empty -m moved`)
  assert.ok(cli(0, root, 'queue', 'run').warning?.includes(tested))
})

await test('a script that names a review directory by its real path is refused under a symlinked TMPDIR', () => {
  const root = repo()
  const [real, link] = [path.join(DIR, 'disk'), path.join(DIR, 'link')]
  fs.mkdirSync(real)
  fs.symlinkSync(real, link)
  const run = (status, ...args) => cliIn({ ...ENV, TMPDIR: link }, status, root, ...args)
  const s = run(0, 'start', '--brief', BRIEF, '--check', FAST)
  s.builders.forEach(({ dir }, i) => { commit(dir, 'x\n'); run(0, 'submit', '--task', s.task, '--builder', String(i + 1)) })
  const { solutions: { A } } = run(0, 'blind', '--task', s.task)
  const script = file('real.sh', `cd ${fs.realpathSync(A.dir)} && exit 42\n`)
  const r = run(1, 'verdict', '--task', s.task, '--reviewer', '1', '--solution', 'B', '--reject', '--summary', 's', '--repro', script)
  assert.match(r.reason, /names a review directory/)
})

await test('the git configuration of the user changes no result', () => {
  const root = repo()
  branch(root, 'a')
  const home = path.join(DIR, 'home')
  fs.mkdirSync(path.join(home, 'git'), { recursive: true })
  fs.writeFileSync(path.join(home, '.gitconfig'), '[merge]\n\tverifySignatures = true\n[protocol "file"]\n\tallow = never\n[i18n]\n\tlogOutputEncoding = utf-16\n[diff "image"]\n\tbinary = true\n')
  fs.writeFileSync(path.join(home, 'git', 'attributes'), '* binary\n') // no lines to count, and no merge of text
  sh(root, 'echo "out.txt diff=image" > .gitattributes && git add -A && git commit -qm attributes')
  sh(root, 'git config merge.verifySignatures true && git config protocol.file.allow never && git config diff.image.binary true')
  const env = { ...ENV, HOME: home, XDG_CONFIG_HOME: home }
  const run = (...args) => cliIn(env, 0, root, ...args)
  const s = run('start', '--brief', BRIEF, '--check', FAST)
  s.builders.forEach(({ dir }, i) => { commit(dir, 'x\n'); run('submit', '--task', s.task, '--builder', String(i + 1)) })
  run('blind', '--task', s.task)
  assert.deepStrictEqual(Object.values(run('status', '--task', s.task).reviews[0].solutions).map(x => x.lines), [1, 1])
  run('queue', 'add', '--branch', 'a', '--check', FAST)
  assert.strictEqual(run('queue', 'run').status, 'ready')
})

await test('fsck settings of the user do not reach the fetch into a clone', () => {
  const root = repo()
  const tree = sh(root, 'git rev-parse HEAD^{tree}')
  const who = 'U <u@example.com> 1300000000 +051800' // a time zone that fsck rejects, as some old histories hold
  const old = sh(root, `printf 'tree ${tree}\nauthor ${who}\ncommitter ${who}\n\nold\n' | git hash-object -t commit -w --literally --stdin`)
  sh(root, `git reset -q --hard ${old}`)
  const home = path.join(DIR, 'strict')
  fs.mkdirSync(home)
  fs.writeFileSync(path.join(home, '.gitconfig'), '[transfer]\n\tfsckObjects = true\n[fetch]\n\tfsckObjects = true\n')
  cliIn({ ...ENV, HOME: home, XDG_CONFIG_HOME: home }, 0, root, 'start', '--brief', BRIEF, '--check', FAST)
})

await test('a repository of another owner, trusted by safe.directory, can still be cloned', () => {
  const root = repo()
  const [home, bin] = [path.join(DIR, 'trusting'), path.join(DIR, 'other-owner')]
  fs.mkdirSync(home)
  fs.mkdirSync(bin)
  fs.writeFileSync(path.join(home, '.gitconfig'), '[safe]\n\tdirectory = *\n')
  // A GIT_DIR that is given is not checked, so this stands for a clone of the user's own.
  fs.writeFileSync(path.join(bin, 'git'), '#!/bin/sh\ncase "$*" in *" fetch "*) export GIT_TEST_ASSUME_DIFFERENT_OWNER=1 GIT_DIR=$PWD/.git;; esac\nPATH=${PATH#*:} exec git "$@"\n', { mode: 0o755 })
  cliIn({ ...ENV, HOME: home, XDG_CONFIG_HOME: home, PATH: `${bin}:${ENV.PATH}` }, 0, root, 'start', '--brief', BRIEF, '--check', FAST)
})

// --- reflection, report, clean, usage ------------------------------------------------------

await test('the report shows code spans and prose as they were typed', () => {
  const { root, s } = selected('--check', "printf '%s' 'a  `b`'")
  cli(0, root, 'reflect', '--task', s.task, '--worked', 'the loop `i < n` in __init__.py, ``a ` <b>``',
    '--friction', '# h | *e* <!-- c', '--improvement', 'a lone ` mark', '--implemented')
  const text = cli(0, root, 'report', '--task', s.task)
  for (const part of [
    "Worked: the loop `i < n` in \\_\\_init\\_\\_.py, ``a ` <b>``", 'Friction: \\# h \\| \\*e\\* &lt;!-- c',
    'a lone \\` mark', "`` printf '%s' 'a  `b`' ``",
  ]) assert.ok(text.includes(part), `the report lacks ${part}:\n${text}`)
})

await test('a file marked -diff still counts, and still shows, in the review', () => {
  const root = repo(), s = start(root, '--check', FAST)
  fs.writeFileSync(path.join(s.builders[1].dir, '.gitattributes'), '* -diff\n')
  const { solutions, labels } = review(root, s, ['short\n', 'long\n'.repeat(50)])
  const { dir, diff } = solutions[labels[1]]
  assert.ok(sh(dir, diff).includes('+long'), 'the diff hides the change')
  passAll(root, s.task)
  assert.strictEqual(decide(root, s.task).builder, 1)
})

await test('submit runs no file system monitor that the builder configured', () => {
  const root = repo(), s = start(root, '--check', FAST), { dir } = s.builders[0]
  commit(dir, 'x\n')
  const ran = path.join(DIR, 'monitor-ran')
  fs.writeFileSync(path.join(dir, '.git', 'monitor'), `#!/bin/sh\ntouch '${ran}'\nexit 1\n`, { mode: 0o755 })
  sh(dir, `git config core.fsmonitor '${dir}/.git/monitor'`)
  submit(root, s.task, 1)
  assert.ok(!fs.existsSync(ran))
})

await test('a repair does not write through a link the builder left', () => {
  const precious = file('precious.txt', 'precious')
  const elsewhere = path.join(DIR, 'elsewhere')
  fs.mkdirSync(elsewhere)
  for (const [link, target] of [['factory', elsewhere], ['factory/attempt-1-bug-1.sh', precious]]) {
    const root = repo(), s = start(root, '--check', FAST)
    const { labels } = review(root, s, ['bad 1\n', 'bad 2\n'])
    for (const { dir } of s.builders) {
      const at = path.join(dir, '.git', link)
      fs.mkdirSync(path.dirname(at), { recursive: true })
      fs.symlinkSync(target, at)
    }
    for (const l of labels) { reject(root, s.task, 1, l, BAD); pass(root, s.task, 2, l) }
    const { repairs } = decide(root, s.task)
    for (const { bugs } of repairs) assert.strictEqual(bugs.length, 2)
    for (const { bugs } of repairs) for (const b of bugs) assert.strictEqual(fs.readFileSync(b.repro, 'utf8'), fs.readFileSync(BAD, 'utf8'))
  }
  assert.strictEqual(fs.readFileSync(precious, 'utf8'), 'precious')
  assert.deepStrictEqual(fs.readdirSync(elsewhere), [])
})

await test('the report mentions no account and links no issue', () => {
  const { root, s } = selected()
  cli(0, root, 'reflect', '--task', s.task, '--worked', 'see @someone, #12 and GH-12', '--friction', 'x', '--improvement', '`@prop` stays', '--implemented')
  const text = cli(0, root, 'report', '--task', s.task)
  assert.ok(!/@someone|#12|GH-12/.test(text), text)
  assert.ok(text.includes('`@prop` stays'))
})

await test('a free text may start with a dash', () => {
  const root = repo(), s = start(root, '--check', FAST)
  for (const [i, reason] of ['--timeout 0 is accepted', '- a list item'].entries()) {
    cli(0, root, 'forfeit', '--task', s.task, '--builder', String(i + 1), '--reason', reason)
  }
  assert.deepStrictEqual(cli(0, root, 'status', '--task', s.task).forfeits.map(f => f.reason), ['--timeout 0 is accepted', '- a list item'])
  cli(2, root, 'forfeit', '--task', s.task, '--builder', '1', '--reason')
})

await test('the command keeps free text off the command line', () => {
  // In "<text>" the backticks of a bug summary would run in the caller's shell.
  const command = fs.readFileSync(path.join(path.dirname(CLI), '..', 'commands', 'dual-build.md'), 'utf8')
  const options = [...command.matchAll(/--(summary|reason|root-cause|worked|friction|improvement)\s+(\S+ \S+)/g)]
  assert.ok(options.length >= 6)
  for (const [, name, value] of options) assert.match(value, /^"\$\(cat <[\w-]+>\)"/, `--${name}`)
})

await test('the report waits for the reflection, then hides nothing', () => {
  const root = repo()
  const s = start(root, '--check', CHECK, '--check', "grep -q 'x|y' out.txt")
  commit(s.builders[0].dir, 'wrong\n')
  submit(root, s.task, 1, 1)
  cli(0, root, 'forfeit', '--task', s.task, '--builder', '2', '--reason', 'FORFEIT-REASON')
  const { labels: [l] } = review(root, s, ['bad x|y\n'])
  reject(root, s.task, 1, l, file('no.sh', 'exit 0\n'), 1, 'REFUSED-CLAIM <!-- hides the rest')
  reject(root, s.task, 1, l, BAD, 0, 'REAL-BUG')
  pass(root, s.task, 2, l)
  assert.strictEqual(decide(root, s.task).outcome, 'repair')
  const { labels: [m] } = review(root, s, ['x|y\n'])
  for (const r of [1, 2]) pass(root, s.task, r, m)
  decide(root, s.task)
  assert.match(cli(1, root, 'report', '--task', s.task).error, /reflect/)
  const reflect = (status, friction, ...flags) => cli(status, root, 'reflect', '--task', s.task, '--worked', 'WORKED', '--friction', friction, '--improvement', 'IMPROVEMENT', ...flags)
  reflect(2, '  ', '--queued')
  reflect(2, 'FRICTION')
  reflect(0, 'FRICTION', '--queued')
  const text = cli(0, root, 'report', '--task', s.task)
  for (const part of [
    '# Say &lt;hello>', '| `test -f out.txt` | 1 | 0 |', "| `grep -q 'x\\|y' out.txt` | 2 | 0 |",
    'FORFEIT-REASON', 'REFUSED-CLAIM &lt;!-- hides', `${l}: 0, 0; refused`, 'REAL-BUG', `${l}: 42, 42; blocked ${l} (builder 1)`,
    "`grep -q 'x|y' out.txt` exited 1", 'by builder 1', '## Process Reflection', 'WORKED', 'FRICTION', 'Improvement (queued): IMPROVEMENT',
  ]) assert.ok(text.includes(part), `the report lacks ${part}:\n${text}`)
  assert.ok(!text.includes(DIR), 'the report shows a local path')
})

await test('a failed task reports the root cause of its restart', () => {
  const root = repo()
  const s = start(root, '--check', FAST)
  const both = () => [1, 2].forEach(n => cli(0, root, 'forfeit', '--task', s.task, '--builder', String(n), '--reason', 'stuck'))
  both()
  cli(0, root, 'restart', '--task', s.task, '--root-cause', 'ROOT-CAUSE')
  both()
  cli(0, root, 'reflect', '--task', s.task, '--worked', 'a', '--friction', 'b', '--improvement', 'c', '--implemented')
  assert.match(cli(0, root, 'report', '--task', s.task), /Failed: [^]*ROOT-CAUSE/)
})

await test('clean deletes this task\'s directories and refs, and only those', () => {
  const { root, s, solutions, decision } = selected()
  const other = start(root, '--check', FAST)
  commit(other.builders[0].dir, 'x\n')
  submit(root, other.task, 1)
  cli(0, root, 'clean', '--task', s.task)
  for (const { dir } of [...s.builders, ...Object.values(solutions)]) assert.ok(!fs.existsSync(dir))
  for (const { dir } of other.builders) assert.ok(fs.existsSync(dir))
  const left = sh(root, 'git for-each-ref --format="%(refname)" refs/factory').split('\n')
  assert.ok(left.length === 2 && left.every(ref => ref.startsWith(`refs/factory/${other.task}/`)), left.join(' '))
  assert.strictEqual(sh(root, `git rev-parse ${decision.branch}`), decision.commit)
  assert.strictEqual(sh(root, 'git status --porcelain'), '')
})

await test('bad input is a usage error, and an id never becomes a path', () => {
  const root = repo()
  const known = new Set(fs.readdirSync(ENV.TMPDIR))
  fs.mkdirSync(path.join(root, '.git', 'factory'), { recursive: true })
  file('state.000001.json', '{"task":"escaped"}')
  for (const id of ['../../..', '..', 'nope', '', '0123abcd']) cli(2, root, 'status', '--task', id)
  cli(2, root, 'frobnicate')
  cli(2, root, 'constructor')
  cli(2, root, 'queue')
  for (const args of [[], ['--check', FAST, '--no-such-flag'], ['--check', ' '], ['--check', FAST, '--timeout', '0'],
    ['--check', FAST, '--timeout', '99999999'], ['--check', FAST, '--base', 'no-such-ref'], ['--check', FAST, '--work-dir', root], ['--check', FAST, '--setup', 'exit 3']]) {
    cli(2, root, 'start', '--brief', BRIEF, ...args)
  }
  cli(2, DIR, 'queue', 'status') // not a repository
  sh(root, 'git branch factory') // which leaves git no room for factory/<task>
  assert.match(cli(2, root, 'start', '--brief', BRIEF, '--check', FAST).error, /a branch named "factory"/)
  assert.deepStrictEqual(fs.readdirSync(path.join(root, '.git', 'factory')), [], 'a refused start left state behind')
  assert.deepStrictEqual(fs.readdirSync(ENV.TMPDIR).filter(d => !known.has(d)), [], 'a refused start left a clone behind')
})

fs.rmSync(DIR, { recursive: true, force: true })
console.log(`\n${passed} passed, exit ${process.exitCode || 0}`)
