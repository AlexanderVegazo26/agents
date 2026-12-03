'use strict'

/**
 * Run recorder: a directory per run, resume from the last complete phase, and an
 * outcome record written even when the run dies.
 *
 * Before this, no workflow in any tree wrote a file. A `sdlc-feature` run spawns
 * roughly twelve agents across five phases, and a failure in Verify discarded
 * Requirements, Design and Build — including the numbered acceptance criteria
 * every downstream agent traces against, and everything three builders wrote.
 * There was no way to resume, to inspect what an agent actually returned, or to
 * explain afterwards why a run produced what it did.
 *
 *     .claude/runs/20260902T141500Z-sdlc-feature-a3f1/
 *     ├── manifest.json                 phases, status, resumableFrom, agentVersions
 *     ├── phase-1-requirements.json
 *     ├── phase-2-design.json
 *     ├── failures.jsonl                append-only, one record per failed attempt
 *     └── outcome.json                  written at close
 *
 * Usage:
 *
 *     const { openRun } = require('./_state.js')
 *     const run = openRun({ workflow: 'sdlc-feature', args, resumeFrom: opts.resume })
 *     try {
 *       const reqs = run.resumed('Requirements') ?? await agent(...)
 *       run.completePhase('Requirements', { agents: [{ label: 'requirements', result: reqs }] })
 *       ...
 *     } finally {
 *       run.close({ findings, refutations, blockedGates })
 *     }
 *
 * Two failure directions, deliberately different
 * ----------------------------------------------
 * A failed **write** is logged and the run continues. Losing a run to a full disk
 * is worse than losing its record.
 *
 * A failed **read during resume** refuses to resume. A resume that quietly becomes
 * a fresh run is how someone loses three phases twice — and the second time they
 * are not watching, because the first one "worked".
 */

const fs = require('fs')
const path = require('path')

const RUNS_DIR_NAME = path.join('.claude', 'runs')

/** 20260902T141500Z — sortable, filesystem-safe, no separators to quote. */
function stamp(d) {
  return d.toISOString().replace(/[-:]/g, '').replace(/\.\d{3}Z$/, 'Z')
}

/** Four hex chars. Enough to disambiguate runs inside one second. */
function shortId() {
  return Math.random().toString(16).slice(2, 6).padEnd(4, '0')
}

function slug(s) {
  return String(s).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 40)
}

class Run {
  constructor(opts) {
    const {
      workflow,
      args = null,
      cwd = process.cwd(),
      platformVersion = null,
      workflowVersion = null,
      resumeFrom = null,
      now = new Date(),
      logger = console.error,
    } = opts

    this.workflow = workflow
    this.cwd = cwd
    this.log = logger
    this.runsRoot = path.join(cwd, RUNS_DIR_NAME)
    /** Write failures are recorded, not thrown. Surfaced in the outcome. */
    this.recordingErrors = []
    this.resumedPhases = new Set()
    this._cache = new Map()
    this._closed = false
    this._startMs = Date.now()

    if (resumeFrom) {
      // Fail closed. If the prior run cannot be read, we must NOT silently start
      // a fresh one — the caller asked to resume and is entitled to an error.
      // Containment, enforced here as well as by the caller. Security review
      // showed `../../../outside/planted` resolving to an attacker-authored run
      // whose phase artifacts were then replayed into downstream prompts with
      // the authority of "this is what your own earlier phases produced" — and
      // `RUN.dir` becoming that directory, so every later bridge script was
      // written and executed from it. An absolute path did the same.
      //
      // Two layers on purpose: the workflow's `resumeIdOf` rejects a value that
      // is not a single path segment, and this rejects anything that resolves
      // outside `runsRoot` regardless of how it got here. A run id is a name,
      // never a path.
      const dir = path.resolve(this.runsRoot, resumeFrom)
      const inside = path.relative(this.runsRoot, dir)
      if (path.isAbsolute(resumeFrom) || inside.startsWith('..') || path.isAbsolute(inside)) {
        throw new Error(
          `cannot resume ${resumeFrom}: it resolves outside ${RUNS_DIR_NAME}. ` +
          `A run id is a single directory name, not a path.`)
      }
      let manifest
      try {
        manifest = JSON.parse(fs.readFileSync(path.join(dir, 'manifest.json'), 'utf8'))
      } catch (e) {
        throw new Error(
          `cannot resume ${resumeFrom}: ${e.message}\n` +
          `Refusing to start a fresh run instead — re-run without --resume if that is what you want.`
        )
      }
      if (manifest.workflow !== workflow) {
        throw new Error(
          `cannot resume ${resumeFrom}: it is a "${manifest.workflow}" run, not "${workflow}"`
        )
      }
      this.dir = dir
      this.runId = manifest.runId
      this.manifest = manifest
      this.manifest.resumedAt = new Date().toISOString()
      for (const ph of manifest.phases || []) {
        if (ph.status !== 'complete' || !ph.artifact) continue
        // `ph.artifact` is read out of the manifest file we just loaded, so on a
        // resume it is attacker-influenced input, not our own output. Security
        // review showed a manifest carrying `"artifact": "../secrets.json"`
        // reading an arbitrary JSON file into the replayed phase — and thence
        // into every downstream prompt. A legitimate artifact name never
        // contains a separator, so require that rather than trying to sanitise.
        if (typeof ph.artifact !== 'string' ||
            ph.artifact.includes('/') || ph.artifact.includes('\\') ||
            ph.artifact.includes('..') || path.isAbsolute(ph.artifact)) {
          throw new Error(
            `cannot resume ${this.runId}: phase "${ph.title}" names artifact ` +
            `${JSON.stringify(ph.artifact)}, which is not a plain filename`)
        }
        let artifact
        try {
          artifact = JSON.parse(fs.readFileSync(path.join(dir, ph.artifact), 'utf8'))
        } catch (e) {
          // A manifest claiming a phase is complete while its artifact is
          // unreadable is exactly the case that must not degrade into a rerun.
          throw new Error(
            `cannot resume ${this.runId}: phase "${ph.title}" is marked complete but ` +
            `${ph.artifact} could not be read — ${e.message}`
          )
        }
        this._cache.set(ph.title, artifact)
        this.resumedPhases.add(ph.title)
      }
      this.log(
        `[run] resuming ${this.runId} — ${this.resumedPhases.size} phase(s) replayed from cache` +
        (manifest.resumableFrom ? `, re-executing from "${manifest.resumableFrom}"` : '')
      )
    } else {
      this.runId = `${stamp(now)}-${slug(workflow)}-${shortId()}`
      this.dir = path.join(this.runsRoot, this.runId)
      this.manifest = {
        runId: this.runId,
        workflow,
        workflowVersion,
        platformVersion,
        args: typeof args === 'string' ? args : args == null ? null : JSON.stringify(args),
        startedAt: now.toISOString(),
        phases: [],
        resumableFrom: null,
        agentVersions: {},
        status: 'running',
        // Which attempt at this run is executing. A resume is a new attempt.
        // The breaker folds only the current attempt's failures: without that,
        // a run that tripped, was fixed and was resumed re-tripped on the
        // failures of the attempt it had already recovered from — forever.
        attempt: 1,
      }
      this._safeMkdir()
      this._writeManifest()
      this.log(`[run] ${this.runId} -> ${path.relative(cwd, this.dir)}`)
    }
  }

  // ----------------------------------------------------------------- writes

  _safeMkdir() {
    try {
      fs.mkdirSync(this.dir, { recursive: true })
      return true
    } catch (e) {
      this._recordingFailed('mkdir', e)
      return false
    }
  }

  _recordingFailed(what, e) {
    const msg = `${what}: ${e.message}`
    this.recordingErrors.push(msg)
    // Loud, once per distinct failure — but never fatal.
    this.log(`[run] WARNING recording failed (${msg}); the run continues without a record`)
  }

  _writeJson(name, value) {
    try {
      fs.writeFileSync(path.join(this.dir, name), JSON.stringify(value, null, 2) + '\n', 'utf8')
      return true
    } catch (e) {
      this._recordingFailed(`write ${name}`, e)
      return false
    }
  }

  _writeManifest() {
    return this._writeJson('manifest.json', this.manifest)
  }

  // ------------------------------------------------------------------ phases

  /**
   * The cached artifact for a phase when resuming, else undefined.
   * Callers use `run.resumed(title) ?? await agent(...)`.
   */
  resumed(title) {
    return this._cache.get(title)
  }

  /** True when this phase came from cache rather than being executed. */
  wasResumed(title) {
    return this.resumedPhases.has(title)
  }

  /**
   * Record a completed phase and its artifact.
   * @param {string} title
   * @param {{agents?: Array<object>, [k: string]: unknown}} artifact
   */
  completePhase(title, artifact, opts = {}) {
    // `keep` is the caller's statement that it EXECUTED this phase just now, and
    // the list of phases it vouches for: those it replayed from cache or ran
    // itself during this attempt. Without it the phase is a replay's own echo
    // and nothing is written.
    const keep = Array.isArray(opts && opts.keep) ? opts.keep : null
    if (this.resumedPhases.has(title) && !keep) return artifact
    if (keep) this.supersede(title, keep)
    // A phase that failed on an earlier attempt and now succeeds replaces its
    // failed entry rather than sitting beside it, so a title appears once.
    const failedAt = this.manifest.phases.findIndex(p => p.title === title && p.status === 'failed')
    if (failedAt >= 0) this.manifest.phases.splice(failedAt, 1)
    const index = this.manifest.phases.length + 1
    const file = `phase-${index}-${slug(title)}.json`
    const payload = {
      phase: title,
      completedAt: new Date().toISOString(),
      durationMs: Date.now() - (this._phaseStartMs || this._startMs),
      ...artifact,
    }
    this._writeJson(file, payload)
    this.manifest.phases.push({ title, status: 'complete', artifact: file })
    this.manifest.resumableFrom = null
    this._writeManifest()
    this._cache.set(title, payload)
    this._phaseStartMs = Date.now()
    return payload
  }

  /**
   * Drop what an execution of `title` makes stale: its own earlier record, and
   * every completed phase the caller neither replayed nor ran in this attempt.
   * Those phases consumed the output of work that has just been redone (a
   * Readiness verdict written before a second repair round), so a later resume
   * must not replay them. Their artifacts are not deleted — a verdict that was
   * once given is evidence — but renamed, so nothing that reads `phase-*.json`
   * counts them as part of the run. The new name carries the attempt and is
   * never one that exists: a phase index is reused, so the same artifact name
   * can be superseded again by a later resume, and an overwrite would destroy
   * the evidence this is here to keep.
   *
   * A record whose artifact could not be renamed is kept, marked `superseded`:
   * a resume does not replay it, and the manifest still names the file.
   */
  supersede(title, keep) {
    const stale = this.manifest.phases.filter(p => p.status === 'complete' && p.artifact &&
      (p.title === title || !keep.includes(p.title)))
    const dropped = []
    for (const p of stale) {
      const rec = this._cache.get(p.title)
      if (this._retire(p.artifact)) dropped.push(p)
      else p.status = 'superseded'
      this._cache.delete(p.title)
      this.resumedPhases.delete(p.title)
      // A CI result is the product of the code it ran on. When that code is redone, its start
      // record would make the next start refuse ("already started for another commit"), so a
      // definitive result frees it. A lost or unkillable run is NOT freed: that command may still
      // be running, and a second one beside it is exactly what the start record prevents.
      if (p.title === 'CI') this._retireCi(rec)
    }
    if (dropped.length) this.manifest.phases = this.manifest.phases.filter(p => !dropped.includes(p))
    return stale.map(p => p.title)
  }

  /** Move a run-directory file to a name nothing has. Returns false only when a file that exists could not be moved. */
  _retire(name) {
    const from = path.join(this.dir, name)
    if (!fs.existsSync(from)) return true
    const stem = `superseded.a${this.attempt}.${name}`
    let to = path.join(this.dir, stem)
    const ext = path.extname(stem)
    for (let i = 1; fs.existsSync(to); i++) to = path.join(this.dir, `${stem.slice(0, stem.length - ext.length)}.${i}${ext}`)
    try {
      fs.renameSync(from, to)
      return true
    } catch (e) {
      this._recordingFailed(`supersede ${name}`, e)
      return false
    }
  }

  _retireCi(rec) {
    const r = rec && rec.run && typeof rec.run === 'object' ? rec.run : null
    const definitive = !!r && r.lost !== true && r.killFailed !== true && (Number.isInteger(r.exitCode) || r.timedOut === true)
    if (!definitive) return
    let names = []
    try { names = fs.readdirSync(this.dir).filter(n => /^ci-1\./.test(n)) } catch (e) { names = [] }
    for (const n of names) this._retire(n)
    if (this.manifest.ciStarts) {
      const { ['1']: _gone, ...rest } = this.manifest.ciStarts
      this.manifest.ciStarts = rest
    }
  }

  /**
   * Mark a phase as started. On a crash, the manifest already names it as the
   * phase to resume from — which is the whole point of `resumableFrom`.
   */
  startPhase(title) {
    this._phaseStartMs = Date.now()
    if (this.resumedPhases.has(title)) return
    if (!this.manifest.phases.some(p => p.title === title && p.status !== 'superseded')) {
      this.manifest.resumableFrom = title
      this._writeManifest()
    }
  }

  /** Record a phase that failed. Its title becomes `resumableFrom`. */
  failPhase(title, reason) {
    const existing = this.manifest.phases.find(p => p.title === title)
    if (existing) existing.status = 'failed'
    else this.manifest.phases.push({ title, status: 'failed', artifact: null, reason: String(reason) })
    this.manifest.resumableFrom = title
    this._writeManifest()
  }

  /**
   * Start a new attempt at a resumed run. Called once per genuine resume — not
   * on every reopen, which the workflow bridge does at each phase boundary.
   */
  beginAttempt() {
    this.manifest.attempt = (this.manifest.attempt || 1) + 1
    this._writeManifest()
    return this.manifest.attempt
  }

  /** The attempt now executing. Runs recorded before attempts existed are attempt 1. */
  get attempt() {
    return this.manifest.attempt || 1
  }

  /** Append one failure record. `failures.jsonl` is append-only by design. */
  recordFailure(record) {
    const line = JSON.stringify({ at: new Date().toISOString(), epoch: this.attempt, ...record }) + '\n'
    try {
      fs.appendFileSync(path.join(this.dir, 'failures.jsonl'), line, 'utf8')
    } catch (e) {
      this._recordingFailed('append failures.jsonl', e)
    }
  }

  /** Read back every failure record. Used by `close()` to summarise by class. */
  readFailures() {
    try {
      return fs.readFileSync(path.join(this.dir, 'failures.jsonl'), 'utf8')
        .split('\n').filter(Boolean).map(l => { try { return JSON.parse(l) } catch { return null } })
        .filter(Boolean)
    } catch {
      return []
    }
  }

  /**
   * The CI command start this run recorded for an attempt — `{nonce, ranOn, at}` — or
   * null. Written before the command is spawned, so a resume can tell a start of its
   * own from start/status files that something else put in the run directory.
   */
  ciStart(attempt) {
    const s = this.manifest.ciStarts && this.manifest.ciStarts[String(attempt)]
    return s && typeof s === 'object' ? s : null
  }

  /** Record a CI command start (see ciStart). Returns whether the manifest was written. */
  noteCiStart(attempt, record) {
    this.manifest.ciStarts = { ...(this.manifest.ciStarts || {}), [String(attempt)]: record }
    return this._writeManifest()
  }

  noteAgentVersion(agent, version) {
    if (agent && version) this.manifest.agentVersions[agent] = version
  }

  // ------------------------------------------------------------------ close

  /**
   * Write `outcome.json` and finalise the manifest. Call from a `finally`.
   *
   * `status` distinguishes `completed`, `stopped` and `crashed`. A crashed run's
   * outcome is MORE informative than a successful one's, not less — so it is
   * written unconditionally, and with empty arrays rather than skipped when a run
   * produced no findings. "This lens found nothing on this kind of change" is a
   * signal the distiller reads.
   *
   * The file holds no free text from the target repository — only the agents' own
   * findings and reasoning. That is what keeps the redaction surface small. The one
   * field that describes the repository's own run, `ci`, carries a log's path, size and
   * exit status and never its text: the tail is untrusted, and may hold what the
   * command printed.
   */
  close(summary = {}) {
    if (this._closed) return this.outcome
    this._closed = true

    const { status = 'completed', findings = null, refutations = [],
            blockedGates = [], error = null,
            learningsLoaded = [], repoLessonsLoaded = [], learningsSkipped = [], learningsError = null,
            policyDegraded = null, actGranted = [],
            retries = [], repairRounds = null, ci = null } = summary

    const failures = this.readFailures()
    const byClass = {}
    for (const f of failures) byClass[f.class || 'unknown'] = (byClass[f.class || 'unknown'] || 0) + 1

    const durationsMs = {}
    for (const ph of this.manifest.phases) {
      const a = this._cache.get(ph.title)
      if (a && typeof a.durationMs === 'number') durationsMs[ph.title] = a.durationMs
    }

    this.outcome = {
      runId: this.runId,
      workflow: this.workflow,
      status,
      startedAt: this.manifest.startedAt,
      endedAt: new Date().toISOString(),
      totalMs: Date.now() - this._startMs,
      phasesCompleted: this.manifest.phases.filter(p => p.status === 'complete').map(p => p.title),
      resumableFrom: this.manifest.resumableFrom,
      resumedPhases: [...this.resumedPhases],
      findings: findings || { confirmed: 0, refuted: 0, byLens: {} },
      refutations,
      blockedGates,
      failures: Object.entries(byClass).map(([cls, count]) => ({ class: cls, count })),
      attempt: this.attempt,
      // The loop's own evidence. `learningsLoaded` is which ratified learnings
      // reached which agent — the input a learning's effectiveness is measured
      // against. `retries` is every agent call that returned nothing and was
      // re-dispatched, and whether the second attempt recovered it.
      // `repairRounds` is the bounded fix-and-re-verify loop, where a workflow
      // has one.
      learningsLoaded,
      // "Nothing loaded" has three causes that must stay distinguishable: no
      // learning names the agent, a learning was refused (named here), or the
      // loader never ran (`learningsError`).
      repoLessonsLoaded,
      learningsSkipped,
      learningsError,
      policyDegraded,
      actGranted,
      retries,
      repairRounds,
      // The caller's CI command, when a workflow ran one: each run's exit, timing, log
      // path and size (never its text), and whether a CI repair was made (committed
      // locally, never pushed by the workflow). Null when none was requested.
      ci,
      durationsMs,
      // If the recorder itself could not write, say so in the record rather than
      // leaving a plausible-looking file that is quietly incomplete.
      recordingErrors: this.recordingErrors,
      error: error ? String(error && error.message ? error.message : error) : null,
    }

    this.manifest.status = status
    this.manifest.endedAt = this.outcome.endedAt
    this._writeManifest()
    this._writeJson('outcome.json', this.outcome)
    this.log(`[run] ${this.runId} ${status} — ${path.relative(this.cwd, this.dir)}`)
    return this.outcome
  }
}

function openRun(opts) {
  return new Run(opts)
}

/** List run directories, newest first. Used by `--prune-runs` and by the distiller. */
function listRuns(cwd = process.cwd()) {
  const root = path.join(cwd, RUNS_DIR_NAME)
  try {
    return fs.readdirSync(root)
      .filter(n => fs.statSync(path.join(root, n)).isDirectory())
      .sort().reverse()
      .map(n => ({ runId: n, dir: path.join(root, n) }))
  } catch {
    return []
  }
}

/**
 * Delete run directories older than `days`.
 *
 * Explicitly a command, never an automatic sweep: nothing should delete evidence
 * on its own, least of all the thing whose job is to preserve it.
 */
function pruneRuns(days, cwd = process.cwd()) {
  const cutoff = Date.now() - days * 86400_000
  const removed = []
  for (const { runId, dir } of listRuns(cwd)) {
    let started
    try {
      started = Date.parse(JSON.parse(fs.readFileSync(path.join(dir, 'manifest.json'), 'utf8')).startedAt)
    } catch {
      continue   // unreadable manifest: leave it alone rather than guess its age
    }
    if (started < cutoff) {
      fs.rmSync(dir, { recursive: true, force: true })
      removed.push(runId)
    }
  }
  return removed
}

module.exports = { openRun, listRuns, pruneRuns, RUNS_DIR_NAME }
