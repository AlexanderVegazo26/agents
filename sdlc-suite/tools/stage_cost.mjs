#!/usr/bin/env node
/**
 * Cost per stage of one `/sdlc-feature` run, from the two files a headless run leaves.
 *
 *     node "${CLAUDE_PLUGIN_ROOT}/tools/stage_cost.mjs" --run run.json --result result.json
 *     node "${CLAUDE_PLUGIN_ROOT}/tools/stage_cost.mjs" --run run.json --result result.json --out cost.md
 *     node "${CLAUDE_PLUGIN_ROOT}/tools/stage_cost.mjs" --run run.json --result result.json --json
 *
 * Inputs
 * ------
 *   --run     The JSON `claude -p --output-format json` printed for the session
 *             that ran the workflow: `total_cost_usd`, `duration_ms` and
 *             `modelUsage` (cost per model). This is the only place cost exists.
 *   --result  The Workflow tool's completion output for that run, as the session
 *             saved it: `workflowProgress` (every agent with its phase, model,
 *             tokens, start and duration) and `result` (the workflow's return
 *             value: `findings`, `repairRounds`).
 *
 * Why it exists
 * -------------
 * A total says a run was expensive; it does not say where. On a real feature run
 * the total was USD 39.2 equivalent, and the first guess at the cause (repair
 * rounds, bridge steps) was wrong: the plan on the most expensive tier and the
 * refuters on the session model were half of it. This is arithmetic over JSON —
 * no model — so it can run after every run and be compared across runs.
 *
 * What is exact and what is not
 * -----------------------------
 * Cost per MODEL and the total are exact: they come from `modelUsage`. Cost per
 * STAGE is an allocation: the session reports cost per model, not per agent, so
 * each model's cost is split across that model's agents by their share of its
 * tokens. Tokens are not priced alike (cache reads are cheap, output is not), so
 * a stage's figure is an estimate. A model with cost but no agent tokens (the
 * session that launched the workflow) is reported on its own row, not spread.
 *
 * Exit status: 0 on success, 2 when an input is missing or unreadable.
 */

import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

/** `claude-opus-5-5` -> `opus`; an unknown id is kept as given. */
export function tierOf(modelId) {
  const m = /^claude-([a-z]+)/.exec(String(modelId || ''))
  return m ? m[1] : String(modelId || 'unknown')
}

/** The workflow's return value, whether the saved output holds it as an object or a JSON string. */
function workflowResult(wf) {
  let r = wf && wf.result
  if (typeof r === 'string') {
    try { r = JSON.parse(r) } catch { r = null }
  }
  return r && typeof r === 'object' ? r : {}
}

/**
 * Summarise one run. `run` is the session's JSON, `wf` the Workflow output.
 * Throws when either lacks the fields the summary is built from.
 */
export function summarize(run, wf) {
  if (!run || typeof run !== 'object' || !run.modelUsage || typeof run.modelUsage !== 'object') {
    throw new Error('the run file has no modelUsage: pass the JSON `claude -p --output-format json` printed')
  }
  const progress = wf && Array.isArray(wf.workflowProgress) ? wf.workflowProgress : null
  if (!progress) throw new Error('the result file has no workflowProgress: pass the Workflow tool\'s saved output')

  const agents = progress.filter(x => x && x.type === 'workflow_agent')
  const modelCost = {}
  for (const [id, u] of Object.entries(run.modelUsage)) modelCost[id] = Number(u && u.costUSD) || 0
  const modelTokens = {}
  for (const a of agents) modelTokens[a.model] = (modelTokens[a.model] || 0) + (Number(a.tokens) || 0)
  const share = a => {
    const t = modelTokens[a.model]
    return t ? ((Number(a.tokens) || 0) / t) * (modelCost[a.model] || 0) : 0
  }

  const total = Number(run.total_cost_usd)
  const totalUsd = Number.isFinite(total) ? total : Object.values(modelCost).reduce((s, c) => s + c, 0)
  const totalTokens = agents.reduce((s, a) => s + (Number(a.tokens) || 0), 0)

  const stages = new Map()
  for (const a of agents) {
    const k = a.phaseTitle || '(no phase)'
    if (!stages.has(k)) stages.set(k, { stage: k, order: Number(a.phaseIndex) || 0, agents: 0, tokens: 0, usd: 0, models: new Set(), start: Infinity, end: -Infinity })
    const s = stages.get(k)
    s.agents++
    s.tokens += Number(a.tokens) || 0
    s.usd += share(a)
    s.models.add(tierOf(a.model))
    const st = Number(a.startedAt)
    const du = Number(a.durationMs)
    if (Number.isFinite(st)) {
      s.start = Math.min(s.start, st)
      if (Number.isFinite(du)) s.end = Math.max(s.end, st + du)
    }
  }
  const stageRows = [...stages.values()]
    .sort((a, b) => a.order - b.order)
    .map(s => ({
      stage: s.stage,
      agents: s.agents,
      tokens: s.tokens,
      usd: s.usd,
      pctUsd: totalUsd ? (100 * s.usd) / totalUsd : 0,
      spanMin: s.end > s.start ? (s.end - s.start) / 60000 : null,
      models: [...s.models].sort(),
    }))

  // Cost a model reports with no agent tokens behind it: the session that ran
  // the workflow. Reported apart rather than spread over the stages.
  const unattributed = Object.entries(modelCost)
    .filter(([id, c]) => c > 0 && !modelTokens[id])
    .reduce((s, [, c]) => s + c, 0)

  const byPrefix = p => agents.filter(a => String(a.label || '').startsWith(p))
  const bridges = byPrefix('bridge:')
  const refuters = byPrefix('refute:')
  const sumTok = list => list.reduce((s, a) => s + (Number(a.tokens) || 0), 0)
  const sumUsd = list => list.reduce((s, a) => s + share(a), 0)

  const result = workflowResult(wf)
  const f = result.findings && typeof result.findings === 'object' ? result.findings : {}
  // `findings.confirmed` is every finding that survived, unverified ones and
  // Nits included. Only the rest were confirmed by a refuter, so they are
  // counted apart: a Nit skips the refuter and an unverified refuter said nothing.
  const confirmed = Array.isArray(f.confirmed)
    ? f.confirmed.filter(x => !(x && typeof x === 'object' && (x.unverified || x.crossChecked === false))).length
    : null
  const notCrossChecked = Array.isArray(f.notCrossChecked) ? f.notCrossChecked.length : 0
  const unverified = Array.isArray(f.unverified) ? f.unverified.length : null
  const refuted = Number.isFinite(f.refutedCount) ? f.refutedCount : null
  const rr = result.repairRounds && typeof result.repairRounds === 'object' ? result.repairRounds : null
  const rounds = rr && Array.isArray(rr.rounds) ? rr.rounds : []

  // Wall clock from the first agent's start to the last agent's end. The run
  // file's `duration_ms` is not it: a headless session that waits for the
  // workflow's notification reports only its own last turn there.
  const starts = agents.map(a => Number(a.startedAt)).filter(Number.isFinite)
  const ends = agents
    .filter(a => Number.isFinite(Number(a.startedAt)) && Number.isFinite(Number(a.durationMs)))
    .map(a => Number(a.startedAt) + Number(a.durationMs))
  const durationMin = starts.length && ends.length ? (Math.max(...ends) - Math.min(...starts)) / 60000 : null

  return {
    totalUsd,
    durationMin,
    agents: agents.length,
    tokens: totalTokens,
    status: typeof result.status === 'string' ? result.status : null,
    byModel: Object.entries(modelCost)
      .map(([id, usd]) => ({ model: tierOf(id), usd, tokens: modelTokens[id] || 0 }))
      .sort((a, b) => b.usd - a.usd),
    stages: stageRows,
    unattributedUsd: unattributed,
    bridges: {
      agents: bridges.length,
      pctTokens: totalTokens ? (100 * sumTok(bridges)) / totalTokens : 0,
      usd: sumUsd(bridges),
    },
    refuters: {
      agents: refuters.length,
      usd: sumUsd(refuters),
      models: [...new Set(refuters.map(a => tierOf(a.model)))].sort(),
      refuted,
      confirmed,
      unverified,
      notCrossChecked,
    },
    repair: rr
      ? {
          max: Number.isFinite(rr.max) ? rr.max : null,
          rounds: rounds.length,
          outcome: typeof rr.outcome === 'string' ? rr.outcome : null,
          // A finding fixed in a round is one targeted that did not remain.
          fixed: rounds.reduce((s, r) => s + Math.max(0, (Number(r.targeted) || 0) - (Number(r.remaining) || 0)), 0),
        }
      : null,
  }
}

const usd = n => n.toFixed(2)
const pct = n => `${Math.round(n)} %`
const mtok = n => `${(n / 1e6).toFixed(2)}M`

/** The summary as Markdown, for a PR, a run log or a chat message. */
export function toMarkdown(s) {
  const lines = []
  lines.push(`**Total: USD ${usd(s.totalUsd)}** equivalent` +
    (s.durationMin !== null ? ` · ${Math.round(s.durationMin)} min` : '') +
    ` · ${s.agents} agents · ${mtok(s.tokens)} tokens` +
    (s.status ? ` · status \`${s.status}\`` : ''))
  lines.push('')
  lines.push('By model (exact): ' + s.byModel.map(m => `${m.model} ${usd(m.usd)}`).join(', '))
  lines.push('')
  lines.push('| Stage | Agents | Tokens | USD (est.) | % | Span (min) | Models |')
  lines.push('|---|---:|---:|---:|---:|---:|---|')
  for (const r of s.stages) {
    lines.push(`| ${r.stage} | ${r.agents} | ${mtok(r.tokens)} | ${usd(r.usd)} | ${pct(r.pctUsd)} | ${r.spanMin === null ? '—' : r.spanMin.toFixed(1)} | ${r.models.join(', ')} |`)
  }
  if (s.unattributedUsd > 0) lines.push(`| (launching session) | — | — | ${usd(s.unattributedUsd)} | ${pct(s.totalUsd ? (100 * s.unattributedUsd) / s.totalUsd : 0)} | — | — |`)
  lines.push('')
  lines.push(`- Bridge steps: ${s.bridges.agents} agents, ${pct(s.bridges.pctTokens)} of the tokens, USD ${usd(s.bridges.usd)}.`)
  const rf = s.refuters
  lines.push(`- Refuters: ${rf.agents} on ${rf.models.join(', ') || '—'}, USD ${usd(rf.usd)}` +
    (rf.refuted !== null ? `; ${rf.refuted} finding(s) refuted, ${rf.confirmed ?? '?'} confirmed` : '') +
    (rf.unverified ? `, ${rf.unverified} unverified` : '') +
    (rf.notCrossChecked ? `, ${rf.notCrossChecked} Nit(s) not sent to a refuter` : '') + '.')
  if (s.repair) {
    lines.push(`- Repair: ${s.repair.rounds} of ${s.repair.max ?? '?'} round(s), outcome \`${s.repair.outcome ?? '?'}\`, ${s.repair.fixed} finding(s) fixed.`)
  }
  lines.push('')
  lines.push('_Cost per stage splits each model\'s exact cost by its agents\' share of that model\'s tokens, so it is an estimate; the total and the per-model figures are exact._')
  return lines.join('\n') + '\n'
}

function argValue(argv, name) {
  const i = argv.indexOf(name)
  return i >= 0 && i + 1 < argv.length ? argv[i + 1] : null
}

function readJson(file, what) {
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8'))
  } catch (e) {
    throw new Error(`cannot read the ${what} file ${file}: ${e.message}`)
  }
}

export function main(argv) {
  const runFile = argValue(argv, '--run')
  const resultFile = argValue(argv, '--result')
  const out = argValue(argv, '--out')
  if (!runFile || !resultFile) {
    process.stderr.write('usage: stage_cost.mjs --run <run.json> --result <result.json> [--out <file.md>] [--json]\n')
    return 2
  }
  let s
  try {
    s = summarize(readJson(runFile, 'run'), readJson(resultFile, 'result'))
  } catch (e) {
    process.stderr.write(`stage_cost: ${e.message}\n`)
    return 2
  }
  const text = argv.includes('--json') ? JSON.stringify(s, null, 2) + '\n' : toMarkdown(s)
  if (out) fs.writeFileSync(out, text, { encoding: 'utf8' })
  process.stdout.write(text)
  return 0
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  process.exitCode = main(process.argv.slice(2))
}
