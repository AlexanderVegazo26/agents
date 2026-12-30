#!/usr/bin/env node
/**
 * Dual-build factory: two isolated builders, two blind reviewers, one landing queue.
 *
 *     node "${CLAUDE_PLUGIN_ROOT}/tools/factory.mjs" start --brief brief.md --check "npm test"
 *     node "${CLAUDE_PLUGIN_ROOT}/tools/factory.mjs" submit --task <id> --builder 1
 *     node "${CLAUDE_PLUGIN_ROOT}/tools/factory.mjs" blind --task <id>
 *
 * `commands/dual-build.md` says who runs what and when. This file holds the state
 * and refuses what breaks the rules, so no rule depends on an agent remembering it.
 *
 * What it guarantees
 * ------------------
 *   Isolation   A clone is `git init` plus a fetch of ONE commit: no remote, no
 *               other ref, no alternates, no path back to where it came from.
 *   Checks      Each check runs in its own fresh clone of the commit, so nothing
 *               uncommitted, ignored or left by another check can make it pass.
 *   Blindness   A reviewer's clone holds the builder's tree as one commit with a
 *               neutral author, date and message, under a label drawn at random.
 *   Bugs        A rejection counts only when its script exits 42 twice, each time
 *               in a fresh clone. Any other claim is kept, and reported, as refused.
 *   Landing     A task is queued at exactly the commit its reviewers saw. A later
 *               fix is a branch of its own, and the queue lists it as unreviewed.
 *   The repo    It writes only git objects, `refs/factory/*`, `factory/*` branches
 *               and `<git common dir>/factory/`. It never pushes, and never writes
 *               the target branch, the working tree, the index or HEAD.
 *
 * State
 * -----
 * Every change is a new file, `state.<n>.json`, put in place with a hard link. The
 * link fails when another process already wrote version n; the change is then
 * applied again to what that process wrote. That makes a write atomic, loses no
 * concurrent update and leaves no lock behind when a process is killed. Old
 * versions are kept: deleting one would let a slow writer reuse its number.
 *
 * Output: one JSON object on stdout (`report` prints Markdown), messages on stderr.
 * Exit status: 0 done; 1 refused, or a negative result (the JSON has `error` or
 * `reason`); 2 usage or environment error. Node built-ins only.
 */

import crypto from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { spawn, spawnSync } from 'node:child_process'
import { parseArgs } from 'node:util'

const BUG = 42 // a reproduction script's "the bug is here"
const TIMED_OUT = 124 // as timeout(1)
const NOT_FOUND = 127 // as sh
const MAX_ROUNDS = 2
const MAX_ATTEMPTS = 2
const MAX_QUEUED = 3
const DEFAULT_TIMEOUT = 600
const MAX_TIMEOUT = 2147483 // seconds; a longer setTimeout fires at once

/** The run ends here: `code` is the exit status, the message is for stdout and stderr. */
class Stop extends Error {
  constructor(code, message) {
    super(message)
    this.code = code
  }
}
const refuse = message => { throw new Stop(1, message) }
const fail = message => { throw new Stop(2, message) }

// --- processes and git -------------------------------------------------------

// A hook exports GIT_DIR and friends, which would point every git call at its repository.
const ENV = Object.fromEntries(Object.entries(process.env).filter(([k]) => !/^GIT_/i.test(k)))
// The user's git configuration must not change a result. These beat every configuration file,
// also in the user's repository; outside it, `tryGit` reads no configuration of the user's at all.
// A builder's own .git/config is not to be trusted either: no hook and no monitor of its runs here.
const GIT_CONFIG = ['core.fsmonitor=false', 'core.hooksPath=/dev/null', 'core.attributesFile=/dev/null', 'commit.gpgSign=false', 'gc.auto=0',
  'maintenance.auto=false', 'protocol.version=2', 'protocol.file.allow=always',
  'fetch.fsckObjects=false', 'i18n.logOutputEncoding=utf-8']
  .flatMap(c => ['-c', c])
const NO_USER_CONFIG = { GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_NOSYSTEM: '1' }
const FETCH = ['fetch', '-q', '--no-tags', '--no-write-fetch-head', '--no-recurse-submodules']

let ROOT // where the user runs this
let COMMON // its git common directory
let STORE // the state: COMMON/factory

function tryGit(cwd, args, env = cwd === ROOT ? {} : NO_USER_CONFIG) {
  const r = spawnSync('git', [...GIT_CONFIG, ...args],
    { cwd, encoding: 'utf8', maxBuffer: Infinity, env: { ...ENV, GIT_NO_REPLACE_OBJECTS: '1', ...env } })
  return r.error ? { status: null, stdout: '', stderr: r.error.message } : r // no such cwd, or no git
}

function git(cwd, args, env) {
  const r = tryGit(cwd, args, env)
  if (r.status !== 0) fail(`git ${args.find(a => !a.startsWith('-'))} in ${cwd}: ${r.stderr.trim()}`)
  return r.stdout.trim()
}

const resolveCommit = ref => git(ROOT, ['rev-parse', '--verify', '--end-of-options', `${ref}^{commit}`])
const hasRef = ref => tryGit(ROOT, ['show-ref', '--verify', '--quiet', ref]).status === 0
const isAncestor = (a, b) => tryGit(ROOT, ['merge-base', '--is-ancestor', a, b]).status === 0
/** Given a short name that a branch and a tag share, git means the tag; here the branch is meant. */
const branchFirst = ref => hasRef(`refs/heads/${ref}`) ? `refs/heads/${ref}` : ref

function commonDir(cwd) {
  const r = tryGit(cwd, ['rev-parse', '--git-common-dir'], {}) // as the user's own git sees it
  return r.status === 0 ? fs.realpathSync(path.resolve(cwd, r.stdout.trim())) : null
}

/** Create `branch` at `commit`, unless it is there: then someone may have committed on it. */
function createBranch(branch, commit) {
  const ref = `refs/heads/${branch}`
  if (!hasRef(ref)) git(ROOT, ['update-ref', ref, commit, ''])
}

/** Git cannot hold a branch `factory` beside `factory/<name>`: say so before the work, not after it. */
function needRoomForBranches() {
  if (hasRef('refs/heads/factory')) fail('a branch named "factory" leaves no room for the factory/<name> branches; rename it')
}

/** Keep a commit of this task from being garbage-collected until `clean`. */
const pin = (task, commit) => git(ROOT, ['update-ref', `refs/factory/${task}/${commit}`, commit])

// Directories to delete when the process ends, however it ends. One that the state
// takes over is removed from here once the state is written.
const scratch = new Set()
let running = null // pid of the current command, which leads its process group

function killGroup(pid) {
  if (!pid) return
  try {
    if (process.platform === 'win32') spawnSync('taskkill', ['/T', '/F', '/PID', String(pid)])
    else process.kill(-pid, 'SIGKILL')
  } catch { /* every process of the group has ended */ }
}

function remove(dir) {
  fs.rmSync(dir, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 })
  scratch.delete(dir)
}

/** `remove` for a clone nothing needs any more: failing to delete it does not change a result. */
function discard(dir) {
  try {
    remove(dir)
  } catch (e) {
    process.stderr.write(`factory: could not delete ${dir}: ${e.message}\n`)
  }
}

// Runs at every end but SIGKILL; `abort`, at the bottom, turns signals and faults into one.
process.on('exit', () => {
  killGroup(running)
  scratch.forEach(discard)
})

/**
 * Run one command to its exit status, its output appended to `log`. It gets a
 * process group of its own, killed at the timeout and also when the command ends,
 * and writes to a file, not a pipe: a child it leaves behind can hold up nothing.
 */
function run(argv, cwd, timeout, log) {
  const out = fs.openSync(log, 'a')
  fs.writeSync(out, `$ ${argv.join(' ')}\n`)
  return new Promise(resolve => {
    let timedOut = false
    const child = spawn(argv[0], argv.slice(1), { cwd, env: { ...ENV, PWD: cwd }, detached: true, stdio: ['ignore', out, out] })
    running = child.pid
    const timer = setTimeout(() => { timedOut = true; killGroup(child.pid) }, timeout * 1000)
    const end = (exit, note = '') => {
      clearTimeout(timer)
      killGroup(child.pid)
      running = null
      fs.writeSync(out, `\n[exit ${exit}${note}]\n`)
      fs.closeSync(out)
      resolve(exit)
    }
    child.once('error', e => end(NOT_FOUND, `: ${e.message}`))
    child.once('exit', (code, signal) => timedOut
      ? end(TIMED_OUT, `: timed out after ${timeout} s`)
      : end(code ?? 128 + os.constants.signals[signal]))
  })
}
const shell = command => ['sh', '-c', command]

const newLog = (dir, name) => path.join(dir, 'logs', `${name}-${crypto.randomBytes(4).toString('hex')}.log`)
const showEnd = log => process.stderr.write(`${fs.readFileSync(log, 'utf8').slice(-2000)}\n`)

// --- clones --------------------------------------------------------------------

/** A new repository under `parent`, checked out at the first of `commits` and holding only their history. */
function clone(parent, kind, commits) {
  const dir = fs.mkdtempSync(path.join(parent, `factory-${kind}-`))
  scratch.add(dir)
  git(dir, ['init', '-q', '--template=', '-b', 'work', `--object-format=${git(ROOT, ['rev-parse', '--show-object-format'])}`])
  for (const key of ['user.name', 'user.email']) {
    git(dir, ['config', key, tryGit(ROOT, ['config', key]).stdout.trim() || 'factory'])
  }
  // Their repository may have another owner. Git has read it for them already, so trust it here too.
  // It has to be said to upload-pack itself; a `-c` on the fetch does not reach it.
  const trusted = `git -c safe.directory='${COMMON.replaceAll("'", "'\\''")}' upload-pack`
  git(dir, [...FETCH, '--update-shallow', `--upload-pack=${trusted}`, COMMON, ...commits])
  git(dir, ['reset', '-q', '--hard', commits[0]])
  return dir
}

/** A clone that `--setup` has run in. `job` is a task's state, or anything with its setup, timeout and workDir. */
async function workspace(job, kind, commit, log) {
  const dir = clone(job.workDir, kind, [commit])
  if (job.setup) {
    const exit = await run(shell(job.setup), dir, job.timeout, log)
    if (exit !== 0) {
      showEnd(log)
      fail(`--setup exited ${exit} in a fresh clone of ${commit}`)
    }
  }
  return dir
}

/** Run one check in its own fresh clone. A setup that fails is a failed check, with the setup's exit status. */
async function runCheck(job, commit, check, log) {
  const dir = clone(job.workDir, 'check', [commit])
  let exit = job.setup ? await run(shell(job.setup), dir, job.timeout, log) : 0
  if (exit === 0) exit = await run(shell(check), dir, job.timeout, log)
  discard(dir)
  return { check, exit, log }
}

// --- state ---------------------------------------------------------------------

const VERSION = /^state\.(\d{6})\.json$/

function load(dir) {
  const last = fs.readdirSync(dir).filter(f => VERSION.test(f)).sort().at(-1)
  return last
    ? { version: Number(VERSION.exec(last)[1]), data: JSON.parse(fs.readFileSync(path.join(dir, last), 'utf8')) }
    : { version: 0, data: null }
}

/** Apply `change` to the latest state and return what it returns; it may run again. A throw writes nothing. */
function update(dir, change, initial) {
  for (;;) {
    const { version, data } = load(dir)
    const state = data ?? structuredClone(initial)
    const result = change(state)
    const draft = path.join(dir, `draft-${crypto.randomUUID()}`)
    fs.writeFileSync(draft, `${JSON.stringify(state, null, 2)}\n`, { flush: true })
    try {
      fs.linkSync(draft, path.join(dir, `state.${String(version + 1).padStart(6, '0')}.json`))
      return result
    } catch (e) {
      if (e.code !== 'EEXIST') throw e
    } finally {
      fs.rmSync(draft)
    }
  }
}

function taskDir(id) {
  if (!/^[0-9a-f]{8}$/.test(id)) fail(`not a task id: ${JSON.stringify(id)}`)
  const dir = path.join(STORE, id)
  if (!fs.existsSync(path.join(dir, 'state.000001.json'))) fail(`there is no task ${id}`)
  return dir
}
const loadTask = o => load(taskDir(o.task)).data
const updateTask = (o, change) => update(taskDir(o.task), change)

function need(s, ...phases) {
  if (!phases.includes(s.phase)) refuse(`task ${s.task} is in phase "${s.phase}"; this needs "${phases.join('" or "')}"`)
}
const now = s => ({ attempt: s.attempt, round: s.round })
const isNow = s => x => x.attempt === s.attempt && x.round === s.round

function openBuilder(s, number) {
  need(s, 'building')
  const b = s.builders[number - 1]
  if (b.forfeited) refuse(`builder ${number} forfeited this attempt`)
  return b
}

function openReview(s) {
  need(s, 'review')
  return s.reviews.find(isNow(s))
}

// --- the task commands -----------------------------------------------------------

function opening(s) {
  return {
    task: s.task,
    ...now(s),
    base: s.base,
    baseline: s.baseline,
    builders: s.builders.map(({ builder, dir }) => ({ builder, dir })),
    brief: s.brief,
    ...(s.baseline.every(b => b.exit === 0) && { warning: 'every check already passes on the base, so the checks cannot show that the work was done' }),
  }
}

/** The directories of a new attempt; the caller records them in the state. */
async function newBuilders(job, dir) {
  const builders = []
  for (const builder of [1, 2]) {
    builders.push({ builder, dir: await workspace(job, 'build', job.base, newLog(dir, 'setup')), commit: null, forfeited: false })
  }
  return builders
}

function seconds(given = DEFAULT_TIMEOUT) {
  const timeout = Number(given)
  if (!(timeout > 0 && timeout <= MAX_TIMEOUT)) fail(`--timeout takes seconds, above 0 and up to ${MAX_TIMEOUT}`)
  return timeout
}

async function start(o) {
  const brief = fs.readFileSync(o.brief, 'utf8')
  if (!brief.trim()) fail('the brief is empty')
  const timeout = seconds(o.timeout)
  const workDir = path.resolve(o['work-dir'] ?? os.tmpdir())
  needRoomForBranches()
  if (commonDir(workDir) === COMMON) fail(`${workDir} is inside this repository, so a clone there would not be isolated from it`)
  const job = { task: crypto.randomBytes(4).toString('hex'), base: resolveCommit(branchFirst(o.base ?? 'HEAD')), setup: o.setup ?? null, checks: o.check, timeout, workDir }

  const dir = path.join(STORE, job.task)
  fs.mkdirSync(path.join(dir, 'logs'), { recursive: true })
  fs.mkdirSync(path.join(dir, 'repros'))
  scratch.add(dir)
  const briefCopy = path.join(dir, 'brief.md')
  fs.writeFileSync(briefCopy, brief)

  const builders = await newBuilders(job, dir)
  const baseline = []
  for (const check of job.checks) {
    const { exit } = await runCheck(job, job.base, check, newLog(dir, 'base'))
    baseline.push({ check, exit })
  }
  const s = {
    ...job, phase: 'building', attempt: 1, round: 1, brief: briefCopy, baseline, builders,
    dirs: builders.map(b => b.dir), // every directory `clean` deletes
    submissions: [], forfeits: [], reviews: [], bugs: [], refused: [],
    rootCause: null, decision: null, reflection: null,
  }
  update(dir, state => { Object.assign(state, s) }, {})
  pin(s.task, s.base)
  scratch.clear()
  return opening(s)
}

/** Options that name a builder's repository outright: with its .git gone, git would look for one further up. */
const inside = dir => [`--git-dir=${path.join(dir, '.git')}`, `--work-tree=${dir}`]

async function submit(o) {
  const s = loadTask(o)
  const { dir } = openBuilder(s, o.builder)
  const here = inside(dir)
  const commit = git(dir, [...here, 'rev-parse', '--verify', 'HEAD'])
  const result = (reason, checks = []) => ({ task: s.task, builder: Number(o.builder), accepted: !reason, commit, checks, ...(reason && { reason }) })

  const dirty = git(dir, [...here, 'status', '--porcelain', '--untracked-files=all', '--ignore-submodules=none'], {})
  if (dirty) return result(`uncommitted changes:\n${dirty}`)
  if (commit === s.base) return result('there is no commit beyond the base')
  git(ROOT, [...FETCH, path.join(dir, '.git'), commit])
  if (!isAncestor(s.base, commit)) return result(`HEAD does not descend from the base ${s.base}`)

  const checks = []
  for (const check of s.checks) checks.push(await runCheck(s, commit, check, newLog(taskDir(s.task), `builder-${o.builder}`)))
  const red = checks.filter(c => c.exit !== 0)
  if (!red.length) pin(s.task, commit)
  return updateTask(o, t => {
    const b = t.builders[o.builder - 1]
    const open = t.phase === 'building' && isNow(s)(t) && !b.forfeited
    const reason = red.length ? `${red.length} of ${checks.length} checks failed` : open ? null : 'the round closed while the checks ran'
    t.submissions.push({ ...now(s), builder: b.builder, commit, accepted: !reason, checks })
    if (!reason) b.commit = commit
    return result(reason, checks)
  })
}

function forfeit(o) {
  return updateTask(o, s => {
    const b = openBuilder(s, o.builder)
    b.forfeited = true
    s.forfeits.push({ ...now(s), builder: b.builder, reason: o.reason })
    if (s.builders.every(x => x.forfeited)) s.phase = s.attempt < MAX_ATTEMPTS ? 'restart' : 'failed'
    return { task: s.task, builder: b.builder, forfeited: true, phase: s.phase }
  })
}

/** The builder's exact tree as one commit on the base that says nothing about who wrote it. */
function neutralCommit(s, commit) {
  const date = `@${git(ROOT, ['log', '-1', '--no-show-signature', '--format=%ct', s.base, '--'])} +0000`
  const who = role => ({ [`GIT_${role}_NAME`]: 'factory', [`GIT_${role}_EMAIL`]: 'factory@localhost', [`GIT_${role}_DATE`]: date })
  const neutral = git(ROOT, ['commit-tree', `${commit}^{tree}`, '-p', s.base, '-m', 'Solution under review'], { ...who('AUTHOR'), ...who('COMMITTER') })
  pin(s.task, neutral)
  return neutral
}

/** Added plus deleted lines; git gives "-" for a binary file, which has none. */
function changedLines(clone, base, commit) {
  return git(clone, ['diff-tree', '-r', '-M', '-l0', '--numstat', base, commit, '--']).split('\n')
    .flatMap(line => line.split('\t', 2)).reduce((sum, n) => sum + (Number(n) || 0), 0)
}

async function blind(o) {
  const s = loadTask(o)
  need(s, 'building')
  const waiting = s.builders.filter(b => !b.commit && !b.forfeited)
  if (waiting.length) refuse(`waiting for builder ${waiting.map(b => b.builder).join(' and ')} to submit or forfeit`)
  for (const b of s.builders.filter(x => !x.forfeited)) {
    // The review would leave those commits out. A directory that is gone has none.
    const head = tryGit(b.dir, [...inside(b.dir), 'rev-parse', '--verify', 'HEAD']).stdout.trim()
    if (head && head !== b.commit) refuse(`builder ${b.builder} is no longer at its accepted submission ${b.commit}; submit again, or go back to it`)
  }

  const solutions = {}
  const order = crypto.randomInt(2) ? [1, 2] : [2, 1]
  for (const [i, label] of ['A', 'B'].entries()) {
    const b = s.builders[order[i] - 1]
    if (b.forfeited) continue
    const commit = neutralCommit(s, b.commit)
    const dir = await workspace(s, 'review', commit, newLog(taskDir(s.task), 'setup'))
    // Beats a .gitattributes in the solution, where `-diff` or `binary` would hide a change from the
    // reviewers' diff and from the count of changed lines.
    fs.mkdirSync(path.join(dir, '.git', 'info'), { recursive: true })
    fs.writeFileSync(path.join(dir, '.git', 'info', 'attributes'), '* !diff\n')
    solutions[label] = { builder: b.builder, dir, commit, lines: changedLines(dir, s.base, commit) }
  }
  updateTask(o, t => {
    if (t.phase !== s.phase || JSON.stringify(t.builders) !== JSON.stringify(s.builders)) refuse('the task changed while the review was prepared; run blind again')
    t.phase = 'review'
    t.reviews.push({ ...now(t), solutions, verdicts: { 1: {}, 2: {} } })
    t.dirs.push(...Object.values(solutions).map(x => x.dir))
  })
  scratch.clear()
  // The final -- is for a repository that tracks a file named HEAD.
  const shown = Object.entries(solutions).map(([label, { dir }]) => [label, { dir, diff: `git diff ${s.base} HEAD --` }])
  return { task: s.task, ...now(s), solutions: Object.fromEntries(shown) }
}

/** The script goes inside the clone's .git: beside the code it loads from the current directory, in no diff. */
function placeRepro(repro, clone, name) {
  const dir = path.join(clone, '.git', 'factory')
  const file = path.join(dir, name + path.extname(repro))
  // The clone may be a builder's: a link it left here must not carry the copy somewhere else.
  if (fs.lstatSync(dir, { throwIfNoEntry: false })?.isSymbolicLink()) fs.unlinkSync(dir)
  fs.mkdirSync(dir, { recursive: true })
  fs.rmSync(file, { force: true })
  fs.copyFileSync(repro, file, fs.constants.COPYFILE_EXCL)
  return file
}

const INTERPRETERS = { '.mjs': process.execPath, '.js': process.execPath, '.cjs': process.execPath, '.py': 'python3' }

async function runRepro(s, commit, repro, log) {
  const dir = await workspace(s, 'repro', commit, log)
  const script = placeRepro(repro, dir, 'repro')
  const exit = await run([INTERPRETERS[path.extname(repro)] ?? 'sh', script], dir, s.timeout, log)
  discard(dir)
  return exit
}

function pass(o) {
  return updateTask(o, s => {
    const review = openReview(s)
    if (!review.solutions[o.solution]) refuse(`there is no solution ${o.solution} in this round`)
    const mine = review.verdicts[o.reviewer]
    if (mine[o.solution] === 'reject') refuse(`reviewer ${o.reviewer} already rejected ${o.solution} with a reproduced bug`)
    mine[o.solution] = 'pass'
    return { recorded: true, blocks: [] }
  })
}

async function verdict(o) {
  if (Boolean(o.pass) === Boolean(o.reject)) fail('give either --pass or --reject')
  if (o.pass && (o.summary || o.repro)) fail('--summary and --repro go with --reject')
  if (o.pass) return pass(o)
  if (!o.summary || !o.repro) fail('--reject needs --summary and --repro')

  const s = loadTask(o)
  const { solutions } = openReview(s)
  const label = o.solution
  if (!solutions[label]) refuse(`there is no solution ${label} in this round`)
  const script = fs.readFileSync(o.repro)
  const id = crypto.randomBytes(4).toString('hex')
  const repro = path.join(taskDir(s.task), 'repros', id + path.extname(o.repro))
  fs.writeFileSync(repro, script)

  const runs = {}
  let log = null
  let reason = null
  // By its own name, which the path through a symlink and the real path share.
  if (Object.values(solutions).some(x => script.includes(path.basename(x.dir)))) {
    reason = 'the script names a review directory, so it would test that one wherever it runs; load the code from the current directory'
  } else {
    log = newLog(taskDir(s.task), 'repro')
    const once = l => runRepro(s, solutions[l].commit, repro, log)
    runs[label] = [await once(label), await once(label)]
    if (runs[label].every(exit => exit === BUG)) {
      const other = label === 'A' ? 'B' : 'A'
      if (solutions[other]) {
        runs[other] = [await once(other)]
        if (runs[other][0] === BUG) runs[other].push(await once(other))
      }
    } else {
      reason = `not reproduced: the script must exit ${BUG} twice and exited ${runs[label].join(' and ')}` +
        (runs[label].some(exit => exit !== 0 && exit !== BUG) ? ' (anything but 0 and 42 is a broken script or a timeout, not a bug)' : '')
      showEnd(log)
    }
  }
  const blocks = Object.keys(runs).filter(l => runs[l].length === 2 && runs[l].every(exit => exit === BUG))
  return updateTask(o, t => {
    if (!reason && !(t.phase === 'review' && isNow(s)(t))) reason = 'the review closed while the script ran'
    const claim = { ...now(s), reviewer: Number(o.reviewer), solution: label, summary: o.summary, repro, runs, log }
    if (reason) {
      t.refused.push({ ...claim, reason })
      return { recorded: false, reason, runs }
    }
    t.bugs.push({ ...claim, blocks })
    openReview(t).verdicts[o.reviewer][label] = 'reject'
    return { recorded: true, blocks, runs }
  })
}

function decide(o) {
  const decision = updateTask(o, s => {
    if (s.phase === 'selected') return s.decision // again, in case the branch below was not created
    const { solutions, verdicts } = openReview(s)
    const labels = Object.keys(solutions)
    const missing = ['1', '2'].flatMap(r => labels.filter(l => !verdicts[r][l]).map(l => `reviewer ${r} on ${l}`))
    if (missing.length) refuse(`no verdict yet from ${missing.join(', ')}`)

    const bugs = s.bugs.filter(isNow(s))
    const blocking = l => bugs.filter(b => b.blocks.includes(l))
    // The sort is stable and A comes first, so A wins a tie.
    const [best] = labels.filter(l => !blocking(l).length).sort((x, y) => solutions[x].lines - solutions[y].lines)
    if (best) {
      const { builder } = solutions[best]
      s.phase = 'selected'
      s.decision = { outcome: 'selected', solution: best, builder, commit: s.builders[builder - 1].commit, branch: `factory/${s.task}`, bugs }
      return s.decision
    }
    if (s.round === MAX_ROUNDS) {
      s.phase = s.attempt < MAX_ATTEMPTS ? 'restart' : 'failed'
      return { outcome: s.phase, bugs }
    }
    const repairs = labels.map(l => {
      const { builder } = solutions[l]
      const { dir } = s.builders[builder - 1]
      s.builders[builder - 1].commit = null
      return { builder, dir, bugs: blocking(l).map((b, i) => ({ summary: b.summary, repro: placeRepro(b.repro, dir, `attempt-${s.attempt}-bug-${i + 1}`) })) }
    })
    s.phase = 'building'
    s.round++
    return { outcome: 'repair', round: s.round, repairs }
  })
  if (decision.outcome === 'selected') createBranch(decision.branch, decision.commit)
  return decision
}

async function restart(o) {
  const s = loadTask(o)
  need(s, 'restart')
  const builders = await newBuilders(s, taskDir(s.task))
  const result = updateTask(o, t => {
    need(t, 'restart')
    Object.assign(t, { phase: 'building', attempt: t.attempt + 1, round: 1, builders, rootCause: o['root-cause'] })
    t.dirs.push(...builders.map(b => b.dir))
    return opening(t)
  })
  scratch.clear()
  return result
}

function reflect(o) {
  if (Boolean(o.implemented) === Boolean(o.queued)) fail('give either --implemented or --queued')
  return updateTask(o, s => {
    need(s, 'selected', 'failed')
    s.reflection = { worked: o.worked, friction: o.friction, improvement: o.improvement, status: o.implemented ? 'implemented' : 'queued' }
    return { task: s.task, reflection: s.reflection }
  })
}

function status(o) {
  const s = loadTask(o)
  if (s.phase !== 'review') return s
  // A list of what may be seen, so a new field stays hidden until someone puts it here. A builder's
  // directory or commit gives a label away (compare the trees), and so does a forfeit, by elimination.
  const { task, phase, base, baseline, brief, setup, checks, timeout, bugs, refused, rootCause } = s
  const reviews = s.reviews.map(r => ({
    ...now(r),
    verdicts: r.verdicts,
    solutions: Object.fromEntries(Object.entries(r.solutions).map(([label, { dir, lines }]) => [label, { dir, lines }])),
  }))
  return {
    task, phase, ...now(s), base, baseline, brief, setup, checks, timeout, rootCause, reviews, bugs, refused,
    hidden: 'what the builders did is hidden while the review is open',
  }
}

function clean(o) {
  const { task, dirs } = loadTask(o)
  dirs.forEach(remove)
  const refs = git(ROOT, ['for-each-ref', '--format=%(refname)', `refs/factory/${task}/`]).split('\n').filter(Boolean)
  for (const ref of refs) git(ROOT, ['update-ref', '-d', ref])
  updateTask(o, s => {
    s.dirs = s.dirs.filter(d => !dirs.includes(d))
    if (!['selected', 'failed'].includes(s.phase)) s.phase = 'cleaned'
  })
  return { task, removed: dirs }
}

// --- the report --------------------------------------------------------------------

const oneLine = s => s.replace(/\s*[\r\n]\s*/g, ' ').trim()
// GitHub looks for mentions and issue numbers after rendering, so no escape stops them; a zero-width space does.
const unlinked = s => s.replace(/@(?=\w)|#(?=\d)|\bGH-(?=\d)/gi, '$&\u200b')
const literal = s => unlinked(s).replace(/[\\`*_~#|[\]]/g, '\\$&').replace(/</g, '&lt;')
/** Text from an agent, for Markdown: its code spans as they are, every mark outside them shown as typed. */
const prose = s => oneLine(s).split(/((?<!`)(`+)(?!`).*?(?<!`)\2(?!`))/) // text, span, its backticks, text...
  .map((part, i) => [literal(part), part, ''][i % 3]).join('')

function code(s) {
  const text = oneLine(s)
  const longest = Math.max(0, ...(text.match(/`+/g) ?? []).map(run => run.length))
  const fence = '`'.repeat(longest + 1)
  return longest ? `${fence} ${text} ${fence}` : fence + text + fence
}

function report(o) {
  const s = loadTask(o)
  need(s, 'selected', 'failed')
  if (!s.reflection) refuse(`task ${s.task} has no reflection yet; run reflect first`)

  const won = s.decision && s.submissions.findLast(x => x.accepted && x.builder === s.decision.builder && x.commit === s.decision.commit)
  const when = x => `Attempt ${x.attempt}, round ${x.round}`
  const reviewOf = x => s.reviews.find(r => r.attempt === x.attempt && r.round === x.round)
  const named = (x, l) => `${l} (builder ${reviewOf(x).solutions[l].builder})`
  const exits = x => Object.entries(x.runs).map(([l, codes]) => `${l}: ${codes.join(', ')}`).join('; ') || 'not run'
  const claim = (x, result) => `${when(x)}, reviewer ${x.reviewer} on ${named(x, x.solution)}: ${prose(x.summary)} (exit codes ${exits(x)}; ${result})`
  const { decision } = s
  const ref = decision && `refs/heads/${decision.branch}`
  const later = ref && hasRef(ref)
    ? git(ROOT, ['log', '--no-show-signature', '--format=%h %s', `${decision.commit}..${ref}`, '--']).split('\n').filter(Boolean)
    : []
  const section = (title, items) => ['', `## ${title}`, '', ...(items.length ? items.map(i => `- ${i}`) : ['None.'])]

  return [
    `# ${prose(fs.readFileSync(s.brief, 'utf8').trim().split('\n')[0].replace(/^#+\s*/, ''))}`,
    '',
    `Dual build \`${s.task}\` on base \`${s.base}\`: two isolated builders, two blind reviewers.`,
    s.decision
      ? `Selected: solution ${s.decision.solution} by builder ${s.decision.builder}, branch \`${s.decision.branch}\`. Reviewed: commit \`${s.decision.commit}\`.`
      : 'Failed: no solution survived the last attempt.',
    '',
    '## Success criteria',
    '',
    '| Check | Exit on the base | Exit on the winner |',
    '|---|---|---|',
    ...s.baseline.map((b, i) => `| ${code(b.check).replaceAll('|', '\\|')} | ${b.exit} | ${won ? won.checks[i].exit : 'no winner'} |`),
    ...section('Who built what', s.reviews.map(r => {
      const built = Object.entries(r.solutions).map(([l, x]) => `${l} = builder ${x.builder} (${x.lines} changed lines)`).join(', ')
      const said = Object.entries(r.verdicts).flatMap(([n, v]) => Object.entries(v).map(([l, x]) => `reviewer ${n}: ${l} ${x}`)).join(', ')
      return `${when(r)}: ${built}. Verdicts: ${said || 'none'}.`
    })),
    ...section('Commits after the review', later.map(c => `${prose(c)} (not part of the reviewed change)`)),
    ...section('Reproduced bugs', s.bugs.map(b => claim(b, `blocked ${b.blocks.map(l => named(b, l)).join(' and ')}`))),
    ...section('Refused rejections', s.refused.map(r => claim(r, `refused: ${prose(r.reason)}`))),
    ...section('Failed checks', s.submissions.flatMap(x => x.checks.filter(c => c.exit !== 0)
      .map(c => `${when(x)}, builder ${x.builder}, commit \`${x.commit}\`: ${code(c.check)} exited ${c.exit}.`))),
    ...section('Forfeits', s.forfeits.map(f => `${when(f)}, builder ${f.builder}: ${prose(f.reason)}`)),
    ...section('Restart', s.rootCause ? [`Root cause of the failed first attempt: ${prose(s.rootCause)}`] : []),
    ...section('Process Reflection', [
      `Worked: ${prose(s.reflection.worked)}`,
      `Friction: ${prose(s.reflection.friction)}`,
      `Improvement (${s.reflection.status}): ${prose(s.reflection.improvement)}`,
    ]),
    '',
  ].join('\n')
}

// --- the queue -----------------------------------------------------------------------

const QUEUE = { queued: [], open: null, history: [], last: 0 }
function queueDir() {
  const dir = path.join(STORE, 'queue')
  fs.mkdirSync(path.join(dir, 'logs'), { recursive: true })
  return dir
}
const loadQueue = () => load(queueDir()).data ?? QUEUE
const updateQueue = change => update(queueDir(), change, QUEUE)
const names = entries => entries.map(e => e.name)
/** The entries added with `--branch`: the queue saw no review of those. */
const unreviewed = entries => names(entries.filter(e => !e.task))

/** What to do about a task branch that moved. The order matters: first keep what is on it. */
const restore = (branch, commit) => `Put the fix on its own branch (git branch <fix> ${branch}), leave ${branch} where it is checked out ` +
  `(git switch <fix>), then point it back (git update-ref refs/heads/${branch} ${commit}), and queue the fix with --branch once it is reviewed`

/** A selected task at the commit its reviewers saw, whose branch must still be there or be gone. */
function taskEntry(o) {
  const s = loadTask(o)
  need(s, 'selected')
  const { branch, commit } = s.decision
  const ref = `refs/heads/${branch}`
  if (hasRef(ref) && resolveCommit(ref) !== commit) {
    refuse(`${branch} is no longer at the reviewed commit ${commit}. ${restore(branch, commit)}`)
  }
  return { name: s.task, task: true, ref, commit, setup: s.setup, checks: s.checks, timeout: s.timeout }
}

function branchEntry(o) {
  const ref = branchFirst(o.branch)
  // Git names the branch behind `heads/x`, `HEAD` or `@{-1}`, but not behind `x^0` or `x~1`.
  const spelled = ref.replace(/(?:[\^~]|(?<=.)@\{).*$/, '')
  const fullName = x => tryGit(ROOT, ['rev-parse', '--verify', '--quiet', '--symbolic-full-name', '--end-of-options', x]).stdout.trim()
  const full = fullName(ref) || fullName(branchFirst(spelled))
  const [, task] = /^refs\/(?:heads|remotes\/[^/]+)\/factory\/([0-9a-f]{8})(?:\/|$)/.exec(full) ?? []
  if (task && fs.existsSync(path.join(STORE, task))) refuse(`${o.branch} is the branch of a task; queue it with --task ${task}, which takes what was reviewed`)
  return { name: o.branch, task: false, ref, commit: resolveCommit(ref), setup: null, checks: o.check, timeout: seconds(o.timeout) }
}

function queueAdd(o) {
  if (Boolean(o.task) === Boolean(o.branch)) fail('give either --task or --branch')
  if (o.task && o.timeout) fail('--timeout goes with --branch; a task brings its own')
  if (Boolean(o.branch) !== Boolean(o.check)) fail('--check goes with --branch, which needs at least one; a task brings its own')
  const entry = o.task ? taskEntry(o) : branchEntry(o)
  // The ref keeps the commit if its branch is deleted. One per entry, so that releasing an old entry cannot free a new one.
  entry.hold = `refs/factory/queue/${crypto.randomUUID()}`
  git(ROOT, ['update-ref', entry.hold, entry.commit])
  try {
    return updateQueue(q => {
      const same = q.queued.find(e => e.name === entry.name || e.commit === entry.commit)
      if (same) refuse(`${entry.name} is already queued as ${same.name}`)
      if (q.open && isAncestor(entry.commit, q.open.commit)) refuse(`${entry.name} is already in batch ${q.open.batch}, which is open`)
      if (q.queued.length >= MAX_QUEUED) refuse(`the queue holds at most ${MAX_QUEUED} changes`)
      q.queued.push(entry)
      return { queued: names(q.queued), unreviewed: unreviewed(q.queued) }
    })
  } catch (e) {
    release(entry)
    throw e
  }
}
const release = entry => git(ROOT, ['update-ref', '-d', entry.hold])

/** Whether a batch is in the branch it was made for, or in any other of `refs`. */
function landed(batch, ...refs) {
  return [batch.target.ref, ...refs].some(ref => {
    const tip = tryGit(ROOT, ['rev-parse', '--verify', '--quiet', '--end-of-options', `${ref}^{commit}`]).stdout.trim()
    return tip && isAncestor(batch.commit, tip)
  })
}

function closeOpen(q, how) {
  q.history.push({ ...q.open, status: how })
  q.open = null
}

/** The merge of `entries` onto `target` as a commit in this repository, or why there is none. */
function mergeAll(target, entries, log) {
  const dir = clone(os.tmpdir(), 'batch', [target, ...entries.map(e => e.commit)])
  for (const e of entries) {
    const r = tryGit(dir, ['merge', '--no-ff', '-m', `Merge ${e.name}`, e.commit])
    fs.appendFileSync(log, `$ git merge ${e.name} (${e.commit})\n${r.stdout}${r.stderr}`)
    if (r.status !== 0) return { reason: `${e.name} does not merge onto the target and the changes before it` }
  }
  const commit = git(dir, ['rev-parse', 'HEAD'])
  git(ROOT, [...FETCH, path.join(dir, '.git'), commit])
  discard(dir)
  return { commit }
}

async function queueRun(o) {
  const origin = 'refs/remotes/origin/HEAD'
  const ref = o.target ? branchFirst(o.target) : hasRef(origin) ? origin : git(ROOT, ['rev-parse', '--symbolic-full-name', 'HEAD'])
  const target = resolveCommit(ref)
  needRoomForBranches()

  const { open } = loadQueue()
  if (open && landed(open, ref)) updateQueue(q => { if (q.open?.batch === open.batch) closeOpen(q, 'merged') })
  const { queued: entries, open: stillOpen } = loadQueue()
  if (stillOpen) refuse(`batch ${stillOpen.batch} is still open on ${stillOpen.branch}; merge it or run queue close --batch ${stillOpen.batch}`)
  if (!entries.length) refuse('the queue is empty')

  const log = newLog(queueDir(), 'batch')
  let { commit, reason } = mergeAll(target, entries, log)
  const checks = new Map() // each distinct setup and check once, with the longest timeout asked for
  for (const { setup, checks: own, timeout } of entries) {
    for (const check of own) {
      const key = JSON.stringify([setup, check])
      checks.set(key, { setup, check, workDir: os.tmpdir(), timeout: Math.max(timeout, checks.get(key)?.timeout ?? 0) })
    }
  }
  for (const job of checks.values()) {
    if (reason) break
    const { exit } = await runCheck(job, commit, job.check, log)
    if (exit !== 0) reason = `a check exited ${exit} on the merged batch: ${job.check}`
  }
  // Looked at last, so that a commit made while the checks ran counts too.
  const targetNow = tryGit(ROOT, ['rev-parse', '--verify', '--quiet', '--end-of-options', `${ref}^{commit}`]).stdout.trim()
  const moved = entries.filter(e => hasRef(e.ref) && resolveCommit(e.ref) !== e.commit)
  const task = moved.find(e => e.task)
  if (task) reason ??= `the branch of task ${task.name} moved after it was queued. ${restore(task.ref.slice('refs/heads/'.length), task.commit)}; then queue the task again`

  const batch = updateQueue(q => {
    if (q.open || JSON.stringify(q.queued.slice(0, entries.length)) !== JSON.stringify(entries)) refuse('another queue run took this batch')
    q.queued.splice(0, entries.length)
    do q.last++; while (hasRef(`refs/heads/factory/batch-${q.last}`))
    const base = { batch: q.last, target: { ref, commit: target }, entries: names(entries), unreviewed: unreviewed(entries), log }
    if (reason) q.history.push({ status: 'kicked-back', ...base, reason })
    else q.open = { status: 'ready', ...base, commit, branch: `factory/batch-${q.last}` }
    return q.open ?? q.history.at(-1)
  })
  if (batch.status === 'ready') createBranch(batch.branch, batch.commit)
  entries.forEach(release)
  const warnings = reason ? [] : [
    moved.length && `${names(moved).join(', ')} moved after being queued; the batch has the commits that were queued`,
    targetNow !== target && `${ref} moved while the checks ran; the batch was tested on ${target}`,
  ].filter(Boolean)
  return warnings.length ? { ...batch, warning: warnings.join('. ') } : batch
}

function queueClose(o) {
  if (!/^\d+$/.test(o.batch)) fail('--batch takes a number')
  return updateQueue(q => {
    if (String(q.open?.batch) !== o.batch) refuse(`batch ${o.batch} is not open`)
    closeOpen(q, landed(q.open) ? 'merged' : 'dropped')
    const { batch, status } = q.history.at(-1)
    return { batch, status }
  })
}

function queueStatus() {
  const { queued, open, history } = loadQueue()
  return { queued: names(queued), unreviewed: unreviewed(queued), open, history }
}

// --- the command line ------------------------------------------------------------------

const FLAGS = ['pass', 'reject', 'implemented', 'queued']
const CHOICES = { builder: ['1', '2'], reviewer: ['1', '2'], solution: ['A', 'B'] }
// command: [handler, required options, optional ones]. `check` may repeat.
const COMMANDS = {
  start: [start, ['brief', 'check'], ['setup', 'base', 'timeout', 'work-dir']],
  submit: [submit, ['task', 'builder'], []],
  forfeit: [forfeit, ['task', 'builder', 'reason'], []],
  blind: [blind, ['task'], []],
  verdict: [verdict, ['task', 'reviewer', 'solution'], ['pass', 'reject', 'summary', 'repro']],
  decide: [decide, ['task'], []],
  restart: [restart, ['task', 'root-cause'], []],
  'queue add': [queueAdd, [], ['task', 'branch', 'check', 'timeout']],
  'queue run': [queueRun, [], ['target']],
  'queue close': [queueClose, ['batch'], []],
  'queue status': [queueStatus, [], []],
  reflect: [reflect, ['task', 'worked', 'friction', 'improvement'], ['implemented', 'queued']],
  report: [report, ['task'], []],
  status: [status, ['task'], []],
  clean: [clean, ['task'], []],
}

function parse(argv) {
  const name = argv[0] === 'queue' ? argv.slice(0, 2).join(' ') : argv[0]
  if (!Object.hasOwn(COMMANDS, name ?? '')) fail(`unknown command ${JSON.stringify(name ?? '')}; one of: ${Object.keys(COMMANDS).join(', ')}`)
  const [handler, required, optional] = COMMANDS[name]
  const options = Object.fromEntries([...required, ...optional, 'root']
    .map(n => [n, { type: FLAGS.includes(n) ? 'boolean' : 'string', multiple: n === 'check' }]))
  // parseArgs takes a value that starts with a dash, as a bug summary may, only when joined to its option.
  const args = []
  const given = argv.slice(name.split(' ').length)
  while (given.length) {
    const arg = given.shift()
    const takesNext = arg.startsWith('--') && options[arg.slice(2)]?.type === 'string' && given.length
    args.push(takesNext ? `${arg}=${given.shift()}` : arg)
  }
  let o
  try {
    o = parseArgs({ args, options }).values
  } catch (e) {
    fail(e.message)
  }
  for (const n of required) if (o[n] === undefined) fail(`${name} needs --${n}`)
  for (const [n, value] of Object.entries(o)) {
    if ([value].flat().some(v => typeof v === 'string' && !v.trim())) fail(`--${n} is empty`)
    if (CHOICES[n] && !CHOICES[n].includes(value)) fail(`--${n} is one of ${CHOICES[n].join(', ')}`)
  }
  return [handler, o]
}

async function main(argv) {
  const [handler, o] = parse(argv)
  ROOT = path.resolve(o.root ?? '.')
  COMMON = commonDir(ROOT) ?? fail(`${ROOT} is not in a git repository`)
  STORE = path.join(COMMON, 'factory')
  return handler(o)
}

let answered = false // stdout gets one JSON object, however the run ends
function answer(exit, text) {
  answered = true
  process.exitCode = exit
  process.stdout.write(text)
}

function abort(e) {
  const exit = e instanceof Stop ? e.code : 2
  // A stack only for a fault in this file, not for a missing input file.
  process.stderr.write(`factory: ${e instanceof Stop || e.syscall ? e.message : e.stack}\n`)
  if (!answered) answer(exit, `${JSON.stringify({ error: e.message })}\n`)
  process.exit(exit) // also when it was the answer that could not be written
}
process.on('uncaughtException', abort)
for (const signal of ['SIGHUP', 'SIGINT', 'SIGTERM']) process.on(signal, () => abort(new Stop(2, `stopped by ${signal}`)))

try {
  const result = await main(process.argv.slice(2))
  // A negative result is one that carries a reason.
  answer(result.reason ? 1 : 0, typeof result === 'string' ? result : `${JSON.stringify(result, null, 2)}\n`)
} catch (e) {
  abort(e)
}
