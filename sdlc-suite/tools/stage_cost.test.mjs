/**
 * Tests for stage_cost.mjs. Run with `node sdlc-suite/tools/stage_cost.test.mjs`.
 *
 * No test framework, like init.test.mjs: the exit code is the result. The
 * fixtures are small hand-written runs, so every expected figure can be checked
 * by hand from the numbers in this file.
 *
 * Proven capable of failing: each of these was injected into stage_cost.mjs, one
 * at a time, and the named test went red.
 *   - splitting a model's cost by agent COUNT instead of tokens
 *       -> "a model's cost is split by its agents' share of its tokens" (and the
 *          bridge/refuter figures)
 *   - dropping the launching session's cost (no agent ran on its model)
 *       -> "a model with cost and no agent tokens is reported apart"
 *   - counting a repaired finding per round it was targeted, not once fixed
 *       -> "a fixed finding is one targeted that did not remain"
 *   - exiting 0 on an unreadable input
 *       -> "an unreadable input exits 2"
 */

import assert from 'node:assert'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { summarize, tierOf, toMarkdown } from './stage_cost.mjs'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const CLI = path.join(HERE, 'stage_cost.mjs')

let passed = 0
function test(name, fn) {
  try {
    fn()
    passed++
    console.log(`  pass  ${name}`)
  } catch (e) {
    process.exitCode = 1
    console.log(`  FAIL  ${name}\n        ${e.message}`)
  }
}

const agent = (label, phaseTitle, phaseIndex, model, tokens, startedAt = 0, durationMs = 60000) =>
  ({ type: 'workflow_agent', label, phaseTitle, phaseIndex, model, tokens, startedAt, durationMs })

// Opus: 30 USD over 300 tokens of agents. Sonnet: 6 USD over 600. Haiku: 1 USD over 1000.
const RUN = {
  total_cost_usd: 37.5,
  duration_ms: 3600000,
  modelUsage: {
    'claude-opus-5-5': { costUSD: 30 },
    'claude-sonnet-5-5': { costUSD: 6 },
    'claude-haiku-5-5': { costUSD: 1 },
    'claude-fable-5-2': { costUSD: 0.5 }, // the launching session: no agent ran on it
  },
}
const WF = {
  workflowProgress: [
    { type: 'workflow_phase', index: 1, title: 'Plan' },
    agent('architecture', 'Plan', 1, 'claude-opus-5-5', 200, 0, 120000),
    agent('build:backend', 'Build', 3, 'claude-sonnet-5-5', 400, 120000, 60000),
    agent('refute:qa', 'Cross-check', 6, 'claude-sonnet-5-5', 100, 200000, 30000),
    agent('refute:review', 'Cross-check', 6, 'claude-sonnet-5-5', 100, 210000, 30000),
    agent('verify:review', 'Review', 5, 'claude-opus-5-5', 100, 180000, 60000),
    agent('bridge:open', 'Runtime', 10, 'claude-haiku-5-5', 900, 0, 1000),
    agent('bridge:close', 'Runtime', 10, 'claude-haiku-5-5', 100, 300000, 1000),
  ],
  result: {
    status: 'completed',
    findings: { confirmed: [{}, {}, {}], unverified: [], refutedCount: 1 },
    repairRounds: { max: 2, outcome: 'closed', rounds: [{ targeted: 3, remaining: 1 }, { targeted: 1, remaining: 0 }] },
  },
}

const s = summarize(RUN, WF)
const stage = name => s.stages.find(r => r.stage === name)

test('the total and the per-model figures are the run\'s own, exactly', () => {
  assert.strictEqual(s.totalUsd, 37.5)
  assert.deepStrictEqual(s.byModel.map(m => [m.model, m.usd]), [['opus', 30], ['sonnet', 6], ['haiku', 1], ['fable', 0.5]])
})

test('a model\'s cost is split by its agents\' share of its tokens', () => {
  // Plan has 200 of Opus's 300 agent tokens -> 20 of its 30 USD; Review the other 10.
  assert.strictEqual(stage('Plan').usd, 20)
  assert.strictEqual(stage('Review').usd, 10)
  // Build has 400 of Sonnet's 600 -> 4 of 6; the two refuters 1 each.
  assert.strictEqual(stage('Build').usd, 4)
  assert.strictEqual(stage('Cross-check').usd, 2)
})

test('a model with cost and no agent tokens is reported apart, not spread over the stages', () => {
  assert.strictEqual(s.unattributedUsd, 0.5)
  const staged = s.stages.reduce((t, r) => t + r.usd, 0)
  assert.strictEqual(staged + s.unattributedUsd, 37.5)
  assert.match(toMarkdown(s), /\(launching session\) \| — \| — \| 0\.50/)
})

test('stages are in phase order, with their models and wall-clock span', () => {
  assert.deepStrictEqual(s.stages.map(r => r.stage), ['Plan', 'Build', 'Review', 'Cross-check', 'Runtime'])
  assert.deepStrictEqual(stage('Cross-check').models, ['sonnet'])
  // 200000 -> 240000 ms: the span of the two refuters, not the sum of their durations.
  assert.strictEqual(stage('Cross-check').spanMin, 40000 / 60000)
})

test('the run\'s duration is the agents\' wall clock, not the session\'s last turn', () => {
  // First start 0, last end bridge:close at 300000 + 1000 ms; RUN.duration_ms (an hour) is ignored.
  assert.strictEqual(s.durationMin, 301000 / 60000)
})

test('bridge steps and refuters are counted by label', () => {
  assert.deepStrictEqual(s.bridges, { agents: 2, pctTokens: (100 * 1000) / 1900, usd: 1 })
  assert.deepStrictEqual(s.refuters, { agents: 2, usd: 2, models: ['sonnet'], refuted: 1, confirmed: 3, unverified: 0, notCrossChecked: 0 })
})

test('a Nit no refuter saw and an unverified finding are not counted as confirmed', () => {
  const nit = { severity: 'Nit', crossChecked: false }
  const lost = { severity: 'Should Fix', unverified: true }
  const r = summarize(RUN, { ...WF, result: { ...WF.result, findings: { confirmed: [{}, nit, lost], unverified: [lost], notCrossChecked: [nit], refutedCount: 1 } } })
  assert.strictEqual(r.refuters.confirmed, 1)
  assert.strictEqual(r.refuters.unverified, 1)
  assert.strictEqual(r.refuters.notCrossChecked, 1)
})

test('a fixed finding is one targeted that did not remain', () => {
  // Round 1 fixed 2 of 3; round 2 fixed the one left. Three distinct findings, not four.
  assert.deepStrictEqual(s.repair, { max: 2, rounds: 2, outcome: 'closed', fixed: 3 })
})

test('a result saved as a JSON string is read the same', () => {
  const again = summarize(RUN, { ...WF, result: JSON.stringify(WF.result) })
  assert.deepStrictEqual(again.repair, s.repair)
  assert.strictEqual(again.refuters.refuted, 1)
})

test('a run with no repair loop and no findings still summarises', () => {
  const bare = summarize(RUN, { workflowProgress: WF.workflowProgress })
  assert.strictEqual(bare.repair, null)
  assert.strictEqual(bare.refuters.refuted, null)
  assert.doesNotMatch(toMarkdown(bare), /Repair:/)
})

test('inputs without the fields the summary needs are refused, naming the file', () => {
  assert.throws(() => summarize({}, WF), /run file has no modelUsage/)
  assert.throws(() => summarize(RUN, {}), /result file has no workflowProgress/)
})

test('tierOf names the tier and keeps an unknown id', () => {
  assert.strictEqual(tierOf('claude-haiku-5-5'), 'haiku')
  assert.strictEqual(tierOf('gpt-x'), 'gpt-x')
})

// --- the CLI, spawned: its exit status is its interface --------------------

const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'stage-cost-'))
const runFile = path.join(dir, 'run.json')
const resultFile = path.join(dir, 'result.json')
fs.writeFileSync(runFile, JSON.stringify(RUN))
fs.writeFileSync(resultFile, JSON.stringify(WF))
const cli = (...args) => spawnSync(process.execPath, [CLI, ...args], { encoding: 'utf8' })

test('the CLI prints the table and writes --out', () => {
  const out = path.join(dir, 'cost.md')
  const r = cli('--run', runFile, '--result', resultFile, '--out', out)
  assert.strictEqual(r.status, 0, r.stderr)
  assert.match(r.stdout, /\*\*Total: USD 37\.50\*\*/)
  assert.strictEqual(fs.readFileSync(out, 'utf8'), r.stdout)
})

test('the CLI prints JSON with --json', () => {
  const r = cli('--run', runFile, '--result', resultFile, '--json')
  assert.strictEqual(r.status, 0, r.stderr)
  assert.strictEqual(JSON.parse(r.stdout).totalUsd, 37.5)
})

test('missing arguments exit 2', () => {
  assert.strictEqual(cli('--run', runFile).status, 2)
})

test('an unreadable input exits 2', () => {
  const r = cli('--run', path.join(dir, 'nope.json'), '--result', resultFile)
  assert.strictEqual(r.status, 2)
  assert.match(r.stderr, /cannot read the run file/)
})

fs.rmSync(dir, { recursive: true, force: true })
console.log(`\n${passed} passed, exit ${process.exitCode || 0}`)
