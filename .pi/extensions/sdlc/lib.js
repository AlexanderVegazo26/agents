/**
 * Shared logic for the sdlc-suite pi extension (see ./index.js).
 *
 * What this file does
 * -------------------
 * Claude Code runs the suite's pipelines two ways this harness does not have
 * natively: `Agent(<name>)` sub-agent dispatch, and the `Workflow` tool, which
 * executes `sdlc-suite/workflows/*.js` inside a `node:vm` sandbox whose
 * globals are an explicit allowlist (agent, parallel, pipeline, workflow,
 * phase, log, args, budget, setTimeout, clearTimeout, console — no require,
 * process or fs; `Math.random()`, `Date.now()` and argless `new Date()`
 * replaced with throwers so resume stays deterministic).
 *
 * This module reproduces both for pi:
 *
 *  - `runAgent()` dispatches one sub-agent as a separate `pi -p` session.
 *    The role file's body is prepended to the brief; the session keeps pi's
 *    default system prompt (project context, skills, tools), which Claude
 *    Code's sub-agents also effectively have via the plugin. The agent
 *    frontmatter's `model:` is honored via `--model`; when that model is
 *    unavailable in the environment the run degrades to the default model
 *    and says so, rather than dying. `opts.effort` maps 1:1 onto pi's
 *    `--thinking` where the vocabularies overlap (low/medium/high).
 *
 *  - `runWorkflow()` loads a workflow script, extracts `export const meta`
 *    (a brace scan that respects string literals), wraps the remainder in an
 *    async IIFE — the scripts use top-level `await` and a top-level `return` —
 *    and runs it in a `node:vm` context carrying exactly the allowlisted
 *    globals, with the same throwers. `agent()` inside the sandbox is
 *    `runAgent()`, so every pipeline stage is a real, separate pi session.
 *    It runs ONLY the suite's shipped scripts (`resolveWorkflowScript()`:
 *    real paths directly inside `sdlc-suite/workflows/`, no `_` modules, no
 *    tests). The allowlist keeps the scripts deterministic; it is not a
 *    security boundary — node:vm is not one — so that path check is what
 *    keeps untrusted code out.
 *
 *  - `resolveSuitePaths()` reproduces the command layer's `${CLAUDE_PLUGIN_ROOT}`
 *    expansion: the suite's relative `runtimeDir` / `policy` / `policyDefault`
 *    argument values are resolved against this repository before the script
 *    sees them. The scripts still validate shape (absolute only, no `..`),
 *    because that validation is what stops a consuming repo from pointing the
 *    runtime at a `_policy.js` the repo itself wrote.
 *
 * Degradation policy, everywhere: a failed dispatch returns `null` (the
 * scripts' own retry/breaker/reducer logic is built around exactly that),
 * never a plausible-looking substitute.
 *
 * Selftest
 * --------
 *     node .pi/extensions/sdlc/lib.js --selftest
 *
 * Runs under plain node (no pi, no network, no LLM): it imports ./index.js
 * (a load check for the whole extension), exercises the sandbox against a
 * synthetic workflow with a stubbed agent, and proves every check can fail.
 */

import { spawn } from 'node:child_process';
import { spawnSync } from 'node:child_process';

/**
 * stdio for nested `pi` runs. MUST be explicit pipes: Node >= 26 (observed on
 * v26.10.0) gives spawned children socketpair stdio — and it does so even
 * when `stdio: ['pipe','pipe','pipe']` (or `'pipe'`) is passed explicitly;
 * pi's print mode deadlocks on socket stdio (no model connection, no output,
 * 0% CPU) while the identical command with pipe stdio completes in seconds.
 * (Reproduced from python, node, and pi parents alike; pre-26 node and
 * python/bash parents default to pipes, which is why this only bit here.)
 *
 * On Node >= 26 the socket cannot be avoided through the `stdio` option, so
 * the nested pi is run under `script -qec` (util-linux): `script` allocates
 * a PTY for the child, and pi's print mode runs fine on a PTY. On older Node
 * we spawn directly with pipes. See the selftest for the pure helpers.
 */
// stdin is 'ignore', never an open pipe: `pi -p` reads piped stdin as extra
// prompt input and waits for EOF, so an open stdin pipe that nobody writes or
// closes hangs the nested session before it ever calls the model (measured
// 2026-12-04 on macOS + node 24: open pipe -> stuck, ended pipe or 'ignore' ->
// answers). The prompt travels in argv. This is very likely the hang described
// above as a socket-stdio deadlock; the PTY route already ignored stdin.
const NESTED_STDIO = ['ignore', 'pipe', 'pipe'];
const commandCache = new Map();

/** Whether `cmd` is on PATH (cached; used once per process). */
export function commandExists(cmd) {
  if (commandCache.has(cmd)) return commandCache.get(cmd);
  let ok = false;
  try {
    const r = spawnSync('sh', ['-c', `command -v ${cmd}`], { stdio: ['ignore', 'pipe', 'ignore'] });
    ok = r.status === 0;
  } catch { ok = false; }
  commandCache.set(cmd, ok);
  return ok;
}

/** True when this node runtime hands children socket stdio (needs the PTY route). */
export function nodeNeedsPtySpawn() {
  return parseInt(process.versions.node, 10) >= 26;
}

/**
 * Which transport a nested session must use — and whether spawning is
 * possible at all. Pure in its inputs (node major version, `script`
 * availability) so the selftest can exercise every branch on any runtime.
 *
 * Node >= 26 hands spawned children socketpair stdio even when an explicit
 * pipe is requested, and pi's print mode deadlocks on socket stdio (no
 * output, 0% CPU) — so there the PTY route is MANDATORY. Without `script`
 * (util-linux on Linux, built in on macOS) the direct route would not be a
 * fallback but a 15-minute hang per agent, so the route is refused with a
 * fixable message instead of silently burning the whole per-agent budget.
 */
export function resolveSpawnRoute(nodeMajor, hasScript) {
  if (nodeMajor < 26) return { route: 'direct' };
  if (hasScript) return { route: 'pty' };
  return {
    route: 'none',
    error:
      `node ${nodeMajor}+ hands spawned children socket stdio, which pi's print ` +
      `mode deadlocks on — the nested run needs the PTY route, which needs the ` +
      `"script" utility (util-linux on Linux) on PATH. Install it, or run pi ` +
      `under node < 26.`,
  };
}

/** Flags runAgent passes that always take the next token as their value. */
const VALUE_FLAGS = new Set(['--model', '--thinking', '--skill']);

/** Shell-token safety for values embedded in the static `script -c` command. */
export function isSafeShellToken(token) {
  return /^[A-Za-z0-9._\-/]+$/.test(String(token));
}

/** Strip CR (PTY line endings) and ANSI escapes from captured output. */
/**
 * Nested sessions run in JSON mode, not text mode. Text mode (`pi -p`) prints only the text parts of the
 * LAST assistant message and still exits 0, so a session whose final turn held only thinking (local models
 * often put the whole answer in their reasoning) or that wrote its report before a last empty turn printed
 * nothing: 3 of 7 helper sessions in the 2026-12-04 local smoke run. JSON mode streams every finished
 * message, and finalAnswerFromEvents picks the answer out of it.
 */
const PRINT_ARGS = ['-p', '--mode', 'json', '--approve', '--no-session'];

/** Heads a free-text answer recovered from a session's reasoning, so whoever uses it knows what it is. */
export const RECOVERED_HEADER = '[UNVERIFIED: this agent ended without a reply. The text below is its private reasoning, recovered by the sdlc extension. It may be incomplete notes rather than a finished result: do not treat it as a completed review or as evidence, and verify any claim in it before relying on it.]';

function contentOf(message, type) {
  const key = type === 'thinking' ? 'thinking' : 'text';
  return (Array.isArray(message?.content) ? message.content : [])
    .filter((c) => c?.type === type && typeof c[key] === 'string')
    .map((c) => c[key])
    .join('\n')
    .trim();
}

/**
 * Turn pi's JSON event stream into the session's answer: { parsed, text, source, stopReason, errorMessage }.
 * source is 'final' (the last assistant message's text, what text mode prints), 'final-thinking' (that
 * message had no text; its reasoning is returned, and runAgent marks it as unverified), 'unfinished' (the last turn stopped on a tool call: the session never ended) or
 * 'none'. parsed is false when the output holds no assistant message at all (an
 * older pi, or a crash before the first turn): the caller then keeps the raw output.
 */
export function finalAnswerFromEvents(raw) {
  const assistant = [];
  for (const line of String(raw).split('\n')) {
    const t = line.trim();
    if (!t.startsWith('{')) continue;
    let ev;
    try { ev = JSON.parse(t); } catch { continue; }
    if (ev?.type === 'message_end' && ev.message?.role === 'assistant') assistant.push(ev.message);
  }
  if (!assistant.length) return { parsed: false, text: '', source: 'none', stopReason: null, errorMessage: null };
  const last = assistant[assistant.length - 1];
  const base = { parsed: true, stopReason: last.stopReason ?? null, errorMessage: last.errorMessage ?? null };
  const finalText = contentOf(last, 'text');
  if (finalText) return { ...base, text: finalText, source: 'final' };
  // Recover only from a finished turn. A last turn that stopped on a tool call means the session never
  // ended (killed or cut off), and that turn's reasoning is a plan, not an answer.
  if (last.stopReason === 'toolUse') return { ...base, text: '', source: 'unfinished' };
  // Reasoning from a finished turn is the only fallback, and runAgent marks it as unverified. Earlier
  // replies are never used: each was followed by more tool calls, so it is mid-work ("let me check the
  // file"), and passing it on would make a half-done review look finished.
  const thinking = contentOf(last, 'thinking');
  if (thinking) return { ...base, text: thinking, source: 'final-thinking' };
  return { ...base, text: '', source: 'none' };
}

export function cleanOutput(text) {
  return String(text)
    // BSD script (macOS) echoes the closed stdin's EOF as a leading "^D" plus backspaces.
    .replace(/^\^D\x08+/, '')
    .replace(/\r\n?/g, '\n')
    .replace(/\x1b\[[0-9;?]*[ -\/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b[@-Z\\-_]/g, '');
}

/**
 * Build the `script` invocation that gives the nested pi a PTY. The shell
 * command is static apart from the validated extraArgs; the dynamic values
 * (binary path, prompt) go through the environment so nothing user-shaped
 * ever touches the shell.
 */
export function buildPtyInvocation(bin, extraArgs = [], platform = process.platform) {
  // Every argument travels in its own environment variable (PI_SDLC_ARG_<n>), referenced in the command
  // only as "$PI_SDLC_ARG_<n>", so the shell never parses a value and nothing has to be filtered. Until
  // 2026-12-05 values were inlined after a shell-safety filter, which silently dropped any `--skill` path
  // with a space or other character outside [A-Za-z0-9._-/]: on this route (node >= 26) a role then ran
  // with `--no-skills` and lost the skill, while the direct route kept it. A value flag with no value is
  // still dropped, because pi would take the prompt as its value. `dropped` counts those tokens.
  const kept = [];
  let dropped = 0;
  for (let i = 0; i < extraArgs.length; i++) {
    const tok = String(extraArgs[i]);
    if (VALUE_FLAGS.has(tok)) {
      if (i + 1 >= extraArgs.length) { dropped++; continue; }
      kept.push(tok, String(extraArgs[++i]));
    } else kept.push(tok);
  }
  const env = {};
  kept.forEach((a, k) => { env[`PI_SDLC_ARG_${k}`] = a; });
  const refs = kept.map((_, k) => `"$PI_SDLC_ARG_${k}"`).join(' ');
  const cmd = `exec "${"$PI_SDLC_BIN"}" ${PRINT_ARGS.join(' ')}${refs ? ` ${refs}` : ''} "${"$PI_SDLC_PROMPT"}"`;
  // macOS ships BSD script, which has no -c: it takes the command after the
  // typescript file instead, and already exits with the child's status.
  // Without this branch every dispatch on macOS + node >= 26 failed with
  // "script: illegal option -- c" (the util-linux form below).
  if (platform === 'darwin') return { file: 'script', args: ['-q', '/dev/null', '/bin/sh', '-c', cmd], dropped, cmd, env };
  return { file: 'script', args: ['-qec', cmd, '/dev/null'], dropped, cmd, env };
}
import { appendFileSync, existsSync, mkdirSync, readFileSync, realpathSync, writeFileSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
/** This suite's own repository: the only place workflow scripts are run from. */
export const SUITE_ROOT = path.resolve(HERE, '../../..');

// ---------------------------------------------------------------------------
// Role files
// ---------------------------------------------------------------------------

/** Strip the `sdlc-suite:` plugin namespace (pi has no plugin namespaces). */
export function denamespace(text) {
  return String(text).split('sdlc-suite:').join('');
}

/** Split a markdown file into (naively parsed) frontmatter and body. */
export function stripFrontmatter(src) {
  const text = String(src);
  if (!text.startsWith('---\n')) return { frontmatter: {}, body: text };
  const end = text.indexOf('\n---', 4);
  if (end < 0) return { frontmatter: {}, body: text };
  const frontmatter = {};
  for (const line of text.slice(4, end).split('\n')) {
    const m = line.match(/^([A-Za-z0-9_-]+):\s*(.*)$/);
    if (m) frontmatter[m[1]] = m[2].trim();
  }
  const body = text.slice(end + 4).replace(/^\r?\n/, '');
  return { frontmatter, body };
}

/**
 * Resolve a suite agent name to its role file.
 *
 * Lookup: `.claude/agents/<name>.md` (the bare, de-namespaced tree), then
 * `sdlc-suite/agents/<name>.md` (canonical, de-namespaced at load). `null`
 * when the name is `general-purpose` (no role file) or nothing is found.
 */
/**
 * Whether this copy of the extension should register its tools. The suite can
 * be loaded twice in one session: globally (~/.pi/agent/settings.json
 * "extensions") and from a project's own .pi/extensions/sdlc (this repository
 * and its worktrees). Two copies would register `agent` and `workflow` twice.
 * Rule: the same file registers once per process, and a project's own copy
 * wins over any other copy, whichever loads first. If the project's copy is
 * not loaded (project not trusted), neither copy registers there: trust the
 * project (`pi --approve`) to get the tools.
 */
export function extensionLoadDecision(cwd, { here = HERE, exists = existsSync, registry = globalThis } = {}) {
  const real = (p) => { try { return realpathSync(p); } catch { return path.resolve(p); } };
  const self = real(here);
  const loaded = (registry.__sdlcSuiteLoaded ||= new Set());
  if (loaded.has(self)) return { register: false, reason: `already registered from ${self}` };
  const projectDir = path.join(cwd, '.pi', 'extensions', 'sdlc');
  if (exists(path.join(projectDir, 'index.js')) && real(projectDir) !== self) {
    return { register: false, reason: `the project's own copy (${projectDir}) takes precedence` };
  }
  loaded.add(self);
  return { register: true };
}

/**
 * The skills a role declares: its frontmatter `skills: [a, b]` plus every
 * bolded `name` bullet under its "Supporting Skills" heading (the ROUTING.md
 * §5 contract: those are the skills the role must be able to load).
 */
export function roleSkillNames(frontmatter, body) {
  const names = new Set();
  const fm = String(frontmatter.skills || '').replace(/^\[|\]$/g, '');
  for (const n of fm.split(',')) if (n.trim()) names.add(n.trim());
  const section = /^##[^\n]*Supporting Skills[^\n]*\n([\s\S]*?)(?=^## |^---\s*$|(?![\s\S]))/m.exec(String(body));
  if (section) for (const m of section[1].matchAll(/^\s*[-*]\s+\*\*`([a-z0-9][a-z0-9-]*)`\*\*/gm)) names.add(m[1]);
  return [...names];
}

/**
 * Skill directories for `names`, resolved like roles: the repository's own
 * `.agents/skills` and `sdlc-suite/skills`, then the suite's. Names that are
 * not skills (Supporting Skills sections also name agents) are skipped.
 */
export function resolveSkillDirs(anchor, names, { exists = existsSync, suiteRoot = SUITE_ROOT } = {}) {
  const dirs = [];
  for (const raw of names || []) {
    const name = denamespace(raw).trim();
    if (!/^[a-z0-9][a-z0-9-]*$/.test(name)) continue;
    const found = [path.join(anchor, '.agents', 'skills', name), path.join(anchor, 'sdlc-suite', 'skills', name), path.join(suiteRoot, 'sdlc-suite', 'skills', name)]
      .find((d) => exists(path.join(d, 'SKILL.md')));
    if (found && !dirs.includes(found)) dirs.push(found);
  }
  return dirs;
}

export function resolveRole(anchor, name) {
  const bare = denamespace(name).trim();
  if (!bare || bare.includes('/') || bare.includes('..') || bare === 'general-purpose') return null;
  // A repository's own role files win; the suite's canonical roles are the
  // fallback, so a repo with no agent files (the extension loaded globally
  // from ~/.pi/agent/settings.json) still resolves every suite role.
  const candidates = [
    path.join(anchor, '.claude', 'agents', `${bare}.md`),
    path.join(anchor, 'sdlc-suite', 'agents', `${bare}.md`),
    path.join(SUITE_ROOT, 'sdlc-suite', 'agents', `${bare}.md`),
  ];
  for (const p of candidates) {
    if (!existsSync(p)) continue;
    const { frontmatter, body } = stripFrontmatter(denamespace(readFileSync(p, 'utf8')));
    const model = frontmatter.model && frontmatter.model !== 'inherit' ? frontmatter.model : null;
    return { name: bare, systemPrompt: body, model, sourcePath: p, skills: roleSkillNames(frontmatter, body) };
  }
  return null;
}

// ---------------------------------------------------------------------------
// Nested pi sessions
// ---------------------------------------------------------------------------

/** Locate the pi binary: $PI_BIN, the standard install, this process, PATH. */
export function findPiBinary() {
  if (process.env.PI_BIN) return process.env.PI_BIN;
  const home = process.env.PI_HOME || path.join(os.homedir(), '.pi', 'agent');
  const std = path.join(home, 'bin', 'pi');
  if (existsSync(std)) return std;
  if (process.argv[1] && path.basename(process.argv[1]) === 'pi' && existsSync(process.argv[1])) {
    return process.argv[1];
  }
  return 'pi';
}

/** Default per-agent budget: 15 minutes. Override with $PI_SDLC_AGENT_TIMEOUT_MS. */
export function agentTimeoutMs(env = process.env) {
  const v = Number(env.PI_SDLC_AGENT_TIMEOUT_MS);
  return Number.isFinite(v) && v > 0 ? v : 15 * 60 * 1000;
}

/**
 * Run one print-mode pi session. Resolves (never rejects) with
 * { exitCode, stdout, stderr, timedOut, spawnError }.
 */
/** Debug logging, off unless $PI_SDLC_DEBUG is set. */
function dbg(...parts) {
  if (!process.env.PI_SDLC_DEBUG) return;
  try {
    const line = `[${new Date().toISOString()}] ${parts.join(' ')}\n`;
    try {
      import('node:fs').then((fs) => fs.appendFileSync('/tmp/sdlc-ext-debug.log', line)).catch(() => {});
    } catch { /* best effort */ }
  } catch { /* best effort */ }
}

/**
 * Environment for a nested session: the spawner's own session markers are
 * stripped so the child cannot attach to the parent's live session file
 * (it runs `--no-session`; the two are contradictory). Model/provider
 * markers are kept on purpose: they are how `model: inherit` stays
 * deterministic across the nesting.
 */
export function nestedSessionEnv(base = process.env) {
  const env = { ...base };
  const stripped = [];
  for (const key of Object.keys(env)) {
    // PI_SDLC_ARG_<n>: the parent's own PTY arguments (buildPtyInvocation), not meant for its children.
    if (key.startsWith('PI_SESSION') || key === 'PI_CODING_AGENT' || key.startsWith('PI_SDLC_ARG_')) {
      delete env[key];
      stripped.push(key);
    }
  }
  if (stripped.length) dbg('nestedSessionEnv', `stripped session markers: ${stripped.join(',')}`);
  return env;
}

/**
 * Optional tier → model map for pi dispatch. The agent files name Claude tiers
 * (`model: opus`, `sonnet`, …), which pi resolves only when that provider is
 * logged in. The map rewrites the `--model` value, so one machine can run the
 * same roles on local models, cloud models, or a mix, without touching the
 * generated agent files.
 *
 * Source, first match wins: `$PI_SDLC_MODEL_MAP` (inline JSON when it starts
 * with `{`, otherwise a file path), then `<pi agent dir>/sdlc-models.json`.
 * Shape: `{ "opus": "anthropic/claude-opus-5-5", "sonnet": "ollama/x" }`,
 * optionally nested under `"tiers"`. Values that fail isSafeShellToken are
 * dropped. A missing or unreadable source means no mapping (dbg says why).
 *
 * Applied in spawnPi only, never in runAgent: the Hermes port injects its own
 * spawner through runAgent's `_spawn` and keeps its own model translation.
 */
/**
 * The whole model config: { tiers, agents, parallel }. `tiers` maps the agent files' tier names (opus,
 * sonnet, ...) to models; `agents` maps one agent (by bare name, e.g. "code-reviewer") to a model and wins
 * over its tier; `parallel` gives a local provider its own number of concurrent sessions, e.g.
 * { "ollama-reviewers": 4 } for a second Ollama server that serves one small model to several sessions;
 * `workflows` scopes agent overrides to one workflow: { "independent-review": { "agents": {...} } } moves
 * those agents only when that workflow dispatches them, so a small reviewer model for a quick review does
 * not also review a feature build or a release. PI_SDLC_AGENT_MODELS=0 turns every agent override off.
 * A file with no `tiers` key is read as a bare tier map (the original format).
 */
export function loadModelConfig(env = process.env, home = os.homedir()) {
  const empty = { tiers: {}, agents: {}, parallel: {}, workflows: {} };
  const obj = readModelFile(env, home);
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return empty;
  const models = (m) => (m && typeof m === 'object' && !Array.isArray(m)
    ? Object.fromEntries(Object.entries(m).filter(([k, v]) => !k.startsWith('$') && typeof v === 'string' && isSafeShellToken(v)))
    : {});
  const parallel = obj.parallel && typeof obj.parallel === 'object' && !Array.isArray(obj.parallel)
    ? Object.fromEntries(Object.entries(obj.parallel).filter(([k, v]) => !k.startsWith('$') && Number.isInteger(v) && v >= 1 && v <= 16))
    : {};
  const workflows = {};
  if (obj.workflows && typeof obj.workflows === 'object' && !Array.isArray(obj.workflows)) {
    for (const [w, v] of Object.entries(obj.workflows)) {
      if (!w.startsWith('$') && v && typeof v === 'object' && v.enabled !== false) workflows[w] = { agents: models(v.agents) };
    }
  }
  return { tiers: models(obj.tiers && typeof obj.tiers === 'object' ? obj.tiers : obj), agents: models(obj.agents), parallel, workflows };
}

/** The agent overrides that apply in this workflow: its own block over the global `agents`. */
export function agentModelsFor(config, workflow, env = process.env) {
  if (env.PI_SDLC_AGENT_MODELS === '0') return {};
  const scoped = workflow && config.workflows[workflow] ? config.workflows[workflow].agents : {};
  return { ...config.agents, ...scoped };
}

export function loadModelMap(env = process.env, home = os.homedir()) {
  return loadModelConfig(env, home).tiers;
}

function readModelFile(env, home) {
  const raw = env.PI_SDLC_MODEL_MAP;
  try {
    let src;
    if (raw && raw.trim().startsWith('{')) {
      src = raw;
    } else {
      const file = raw || path.join(env.PI_HOME || path.join(home, '.pi', 'agent'), 'sdlc-models.json');
      if (!existsSync(file)) {
        if (raw) dbg('loadModelMap', `PI_SDLC_MODEL_MAP points at a missing file: ${file}`);
        return null;
      }
      src = readFileSync(file, 'utf8');
    }
    return JSON.parse(src);
  } catch (e) {
    dbg('loadModelMap', `ignored: ${e && e.message}`);
    return null;
  }
}

/** Put the agent's own model (config `agents`) in place of any --model; unchanged when it has none. */
export function applyAgentModel(extraArgs, agentName, agents) {
  const name = String(agentName || '').replace(/^.*:/, '');
  if (!name || !Object.prototype.hasOwnProperty.call(agents || {}, name)) return [...extraArgs];
  const out = [...extraArgs];
  const i = out.indexOf('--model');
  if (i >= 0 && i + 1 < out.length) out[i + 1] = agents[name];
  else out.unshift('--model', agents[name]);
  return out;
}

/** Rewrite the `--model` value through the map; everything else is untouched. */
export function applyModelMap(extraArgs, map) {
  const out = [...extraArgs];
  const i = out.indexOf('--model');
  if (i >= 0 && i + 1 < out.length && Object.prototype.hasOwnProperty.call(map, out[i + 1])) {
    out[i + 1] = map[out[i + 1]];
  }
  return out;
}

/** Append one line to <pi agent dir>/sdlc-dispatch.log; never throws. */
/**
 * A nested session's result from its JSON-mode output: { exitCode, stdout, stderr, source }. stdout is the
 * answer text, as text mode would print it but recovered when text mode would print nothing (see
 * finalAnswerFromEvents). The exit code follows text mode, which JSON mode does not: an errored or aborted
 * last turn is exit 1 with the error on stderr, and a reply cut off at the token limit is exit 1 too.
 */
export function answerFromRun({ raw, stderr = '', code, env = process.env }) {
  const ans = finalAnswerFromEvents(raw);
  if (!ans.parsed) return { exitCode: code, stdout: raw, stderr, source: 'raw' };
  let exitCode = code;
  let err = stderr;
  if (ans.stopReason === 'error' || ans.stopReason === 'aborted') {
    if (exitCode === 0) exitCode = 1;
    err += `${err && !err.endsWith('\n') ? '\n' : ''}${ans.errorMessage || `Request ${ans.stopReason}`}\n`;
    return { exitCode, stdout: '', stderr: err, source: ans.source };
  }
  if (ans.stopReason === 'length') {
    if (exitCode === 0) exitCode = 1;
    err += 'Response was truncated: the model reached its output token limit.\n';
  }
  if (ans.source === 'final-thinking') {
    dispatchLog(`answer: the session's last reply had no text; recovered its reasoning (${ans.text.length} chars), marked unverified`, env);
  }
  return { exitCode, stdout: ans.text, stderr: err, source: ans.source };
}

/** With PI_SDLC_DEBUG set, keep the raw event stream of a session that produced no answer, for diagnosis. */
function dumpRawOutput(pid, raw) {
  if (!process.env.PI_SDLC_DEBUG) return;
  const file = path.join(os.tmpdir(), `sdlc-empty-answer-${pid}.jsonl`);
  try { writeFileSync(file, raw); dbg('empty-answer', `pid=${pid} raw events kept in ${file}`); } catch { /* best effort */ }
}

function dispatchLog(line, env = process.env) {
  try {
    const dir = env.PI_HOME || path.join(os.homedir(), '.pi', 'agent');
    appendFileSync(path.join(dir, 'sdlc-dispatch.log'), `${new Date().toISOString()} ${line}\n`);
  } catch { /* logging is best effort */ }
}

/**
 * pi dispatch with the tier → model map applied. When a MAPPED model fails
 * (non-zero exit that is not a timeout or spawn failure: no login, a
 * subscription's hourly/weekly limit, a provider outage), retry once with no
 * `--model`, i.e. on pi's default model, and record it in sdlc-dispatch.log.
 * runAgent's own fallback only fires when the error text says "model", which
 * quota and rate-limit errors usually do not. `_once` is injectable for the selftest.
 *
 * Contract (shared with the Hermes runner's spawnHermes/spawnCmdc, which runAgent also accepts as `_spawn`):
 * input { prompt, extraArgs, cwd, timeoutMs, skills? }; resolves, never rejects, with
 * { exitCode, stdout, stderr, timedOut, spawnError, source? }. Both additions are optional, so other spawn
 * functions stay valid unchanged: `skills` (role skill directories) is ignored by runtimes with no skill
 * flags, and `source` ('final', 'final-thinking', 'unfinished', 'none' or 'raw') is set only by pi's JSON
 * mode; runAgent treats a missing source as a normal final answer.
 */
/**
 * Local model sessions take turns. Ollama serves one request at a time and keeps one model resident, so
 * "parallel" local sessions only queue inside Ollama, swap 18 GB models back and forth, and hit its 5-minute
 * load timeout (two 500s in the 2026-12-04 smoke test). Queueing here instead costs nothing and keeps each
 * session's timeout from running while it waits. Cloud sessions are not limited.
 * PI_SDLC_LOCAL_PARALLEL sets the number of concurrent local sessions (default 1).
 */
const localSlots = { active: 0, waiting: [] };
// One queue per local provider: two local servers (the main Ollama and a reviewer server) do not wait on
// each other. A pool's `limit` comes from the model config's `parallel`; without one, PI_SDLC_LOCAL_PARALLEL.
const localPools = new Map();
function poolFor(provider, parallel) {
  const key = provider || '(default)';
  if (!localPools.has(key)) localPools.set(key, key === 'ollama' || key === '(default)' ? localSlots : { active: 0, waiting: [] });
  const pool = localPools.get(key);
  pool.limit = parallel && parallel[key] ? parallel[key] : undefined;
  return pool;
}

/** Providers that run on this machine. PI_SDLC_LOCAL_PROVIDERS (comma-separated) replaces the list. */
function localProviders(env) {
  return String(env.PI_SDLC_LOCAL_PROVIDERS || 'ollama,lmstudio,llamacpp,llama.cpp').split(',').map((s) => s.trim()).filter(Boolean);
}

/**
 * pi's default provider, from <pi agent dir>/settings.json `defaultProvider`; null when unknown. A session
 * with no --model runs on it, so whether such a session is local depends on it, not on an assumption.
 */
export function piDefaultProvider(env = process.env, read = readFileSync) {
  try {
    const dir = env.PI_HOME || path.join(os.homedir(), '.pi', 'agent');
    const p = JSON.parse(read(path.join(dir, 'settings.json'), 'utf8')).defaultProvider;
    return typeof p === 'string' && p ? p : null;
  } catch { return null; }
}

/**
 * Whether a session with these args runs on a local model and must take a local slot. With --model, the
 * provider prefix decides (`ollama/x` is local, `anthropic/x` is not). Without one, pi's default provider
 * decides; when it cannot be read, the session counts as local, because queueing a cloud session costs only
 * waiting time while running two local sessions at once swaps models and trips Ollama's load timeout.
 */
export function isLocalModelArgs(extraArgs, env = process.env, defaultProvider = piDefaultProvider) {
  const p = providerOfArgs(extraArgs, env, defaultProvider);
  return p === null || isLocalProvider(p, env);
}

/** A provider is local when it is in the list, or is one of them plus a suffix ("ollama-reviewers"). */
function isLocalProvider(p, env) {
  return localProviders(env).some((l) => p === l || p.startsWith(`${l}-`));
}

/** The provider a session with these args runs on: the --model prefix, else pi's default; null if unknown. */
export function providerOfArgs(extraArgs, env = process.env, defaultProvider = piDefaultProvider) {
  const i = extraArgs.indexOf('--model');
  if (i >= 0) {
    const model = String(extraArgs[i + 1] || '');
    const slash = model.indexOf('/');
    return slash > 0 ? model.slice(0, slash) : '';
  }
  return defaultProvider(env);
}

/**
 * A timeout that counts only time the machine is awake. A plain setTimeout counts wall-clock time, so a
 * Mac that sleeps (a closed lid on battery, which no app can prevent) wakes with every limit already spent:
 * on 2026-12-05 a review started at 03:12, the lid closed at 03:16, and at each brief wake the 1-hour
 * session limits and the 2-hour queue cap fired on sessions that had run for minutes. This ticks every
 * tickMs; a tick that arrives more than gapMs late means the process was frozen (sleep), and that gap is
 * not counted. Returns { clear(), sleptMs() }.
 */
export function awakeTimer(ms, onFire, { tickMs = 5000, gapMs = 30000, now = Date.now } = {}) {
  let last = now();
  let awake = 0;
  let slept = 0;
  const iv = setInterval(() => {
    const t = now();
    const delta = t - last;
    last = t;
    if (delta > gapMs) slept += delta - tickMs;
    awake += delta > gapMs ? tickMs : delta;
    if (awake >= ms) { clearInterval(iv); onFire(); }
  }, Math.max(1, Math.min(tickMs, Math.ceil(ms / 10))));
  return { clear: () => clearInterval(iv), sleptMs: () => slept };
}

/**
 * Run fn in a local slot, waiting for one if all are busy. Each session already ends within its own timeout,
 * so the wait always ends, but a long queue can still hold a session for hours: PI_SDLC_LOCAL_QUEUE_MAX_MS
 * (default 2 hours) caps the wait, and a session that hits it fails as a spawn error (no pi run, no result)
 * instead of starting late. Every local session logs its wait and run time to sdlc-dispatch.log, so the
 * queue's cost is visible; a wait longer than PI_SDLC_LOCAL_QUEUE_WARN_MS (default 10 minutes) is flagged.
 * The cap counts awake time only (awakeTimer): time the machine spent asleep never uses it up.
 */
export async function withLocalSlot(isLocal, fn, env = process.env, slots = localSlots, log = dispatchLog, timerOpts = undefined) {
  if (!isLocal) return fn();
  const limit = Math.max(1, Number(slots.limit) || Number(env.PI_SDLC_LOCAL_PARALLEL) || 1);
  const maxWait = Number(env.PI_SDLC_LOCAL_QUEUE_MAX_MS) > 0 ? Number(env.PI_SDLC_LOCAL_QUEUE_MAX_MS) : 2 * 60 * 60 * 1000;
  const warnAt = Number(env.PI_SDLC_LOCAL_QUEUE_WARN_MS) > 0 ? Number(env.PI_SDLC_LOCAL_QUEUE_WARN_MS) : 10 * 60 * 1000;
  const t0 = Date.now();
  let ahead = 0;
  // A slot is handed straight from a finishing session to the first waiter (active stays counted), so a
  // session arriving between the release and the waiter's wake-up cannot take it too.
  if (slots.active < limit) slots.active++;
  else {
    ahead = slots.waiting.length + 1;
    const got = await new Promise((resolve) => {
      const waiter = () => { timer.clear(); resolve(true); };
      const timer = awakeTimer(maxWait, () => {
        const k = slots.waiting.indexOf(waiter);
        if (k >= 0) slots.waiting.splice(k, 1);
        resolve(false);
      }, timerOpts);
      slots.waiting.push(waiter);
    });
    if (!got) {
      const msg = `waited ${Math.round((Date.now() - t0) / 1000)}s for a local model slot (PI_SDLC_LOCAL_QUEUE_MAX_MS=${maxWait}); not started`;
      log(`local slot: ${msg}`, env);
      return { exitCode: 1, stdout: '', stderr: msg, timedOut: false, spawnError: true };
    }
  }
  const waited = Date.now() - t0;
  const t1 = Date.now();
  try { return await fn(); } finally {
    const next = slots.waiting.shift();
    if (next) next(); else slots.active--;
    log(`local slot: waited ${Math.round(waited / 1000)}s (${ahead} ahead), ran ${Math.round((Date.now() - t1) / 1000)}s${waited > warnAt ? ` [slow queue: wait over ${Math.round(warnAt / 1000)}s]` : ''}`, env);
  }
}

export async function spawnPi({ prompt, extraArgs: requestedArgs = [], cwd, timeoutMs, skills = null, agent = null, workflow = null, _once = spawnPiOnce, _env = process.env, _slots = null }) {
  const config = loadModelConfig(_env);
  const skillArgs = Array.isArray(skills) ? ['--no-skills', ...skills.flatMap((d) => ['--skill', d])] : [];
  const mappedArgs = applyAgentModel(applyModelMap(requestedArgs, config.tiers), agent, agentModelsFor(config, workflow, _env));
  const extraArgs = [...mappedArgs, ...skillArgs];
  if (skillArgs.length) dbg('spawnPi', `skills: ${skills.length} (${skills.map((d) => path.basename(d)).join(', ')})`);
  const once = (args) => withLocalSlot(isLocalModelArgs(args, _env), () => _once({ prompt, extraArgs: args, cwd, timeoutMs }), _env,
    _slots || poolFor(providerOfArgs(args, _env), config.parallel));
  const mapped = mappedArgs.join(' ') !== requestedArgs.join(' ');
  if (mapped) dbg('spawnPi', `model map: ${requestedArgs.join(' ')} -> ${mappedArgs.join(' ')}`);
  const run = await once(extraArgs);
  if (!mapped || run.exitCode === 0 || run.timedOut || run.spawnError) return run;
  const i = extraArgs.indexOf('--model');
  const model = extraArgs[i + 1];
  const reason = String(run.stderr || run.stdout || '').trim().split('\n').filter(Boolean).pop() || `exit ${run.exitCode}`;
  const fallbackArgs = extraArgs.filter((_, k) => k !== i && k !== i + 1);
  dispatchLog(`fallback: mapped model ${model} failed (${reason.slice(0, 200)}); retrying on pi's default model`, _env);
  const retry = await once(fallbackArgs);
  dispatchLog(`fallback: default-model retry for ${model} ${retry.exitCode === 0 ? 'succeeded' : `failed (exit ${retry.exitCode})`}`, _env);
  return retry;
}

function spawnPiOnce({ prompt, extraArgs = [], cwd, timeoutMs }) {
  return new Promise((resolve) => {
    const t0 = Date.now();
    const bin = findPiBinary();
    const rt = resolveSpawnRoute(parseInt(process.versions.node, 10), commandExists('script'));
    if (rt.error) {
      dbg('spawnPi', `route=none — refusing to spawn: ${rt.error}`);
      resolve({ exitCode: 1, stdout: '', stderr: rt.error, timedOut: false, spawnError: true });
      return;
    }
    const usePty = rt.route === 'pty';
    let file;
    let args;
    let env;
    let droppedArgs = 0;
    if (usePty) {
      const inv = buildPtyInvocation(bin, extraArgs);
      droppedArgs = inv.dropped;
      file = inv.file;
      args = inv.args;
      env = { ...nestedSessionEnv(), ...inv.env, PI_SDLC_BIN: bin, PI_SDLC_PROMPT: prompt, NO_COLOR: '1' };
    } else {
      file = bin;
      args = [...PRINT_ARGS, ...extraArgs, prompt];
      env = nestedSessionEnv();
    }
    let child;
    try {
      // detached: on the PTY route the child is a script+pi group we kill as
      // a whole on timeout; on the direct route it is a harmless no-op.
      child = spawn(file, args, { cwd, env, stdio: usePty ? ['ignore', 'pipe', 'pipe'] : NESTED_STDIO, detached: true });
    } catch (e) {
      resolve({ exitCode: -1, stdout: '', stderr: String(e), timedOut: false, spawnError: true });
      return;
    }
    const killTree = (sig) => {
      try { process.kill(-child.pid, sig); }
      catch { try { child.kill(sig); } catch { /* already dead */ } }
    };
    dbg('spawn', `route=${usePty ? 'pty' : 'direct'} file=${file} pid=${child.pid} cwd=${cwd} promptLen=${prompt.length} extra=${JSON.stringify(extraArgs)} dropped=${droppedArgs}`);
    let stdout = '';
    let stderr = '';
    let timedOut = false;
    let firstByte = false;
    // Awake time only: a session frozen by system sleep is not timed out on wake for time it never had.
    const timer = awakeTimer(timeoutMs, () => {
      timedOut = true;
      killTree('SIGTERM');
      setTimeout(() => killTree('SIGKILL'), 5000).unref();
    });
    child.stdout.on('data', (d) => {
      if (!firstByte) { firstByte = true; dbg('first-stdout', `pid=${child.pid} after=${Date.now() - t0}ms len=${d.length}`); }
      stdout += d;
    });
    child.stderr.on('data', (d) => { stderr += d; });
    child.on('error', (e) => {
      timer.clear();
      dbg('child-error', `pid=${child.pid} ${e.message}`);
      resolve({ exitCode: -1, stdout, stderr: stderr + String(e), timedOut: false, spawnError: true });
    });
    child.on('close', (code) => {
      timer.clear();
      if (timer.sleptMs() > 0) dispatchLog(`session pid=${child.pid}: the machine slept ${Math.round(timer.sleptMs() / 1000)}s during it; not counted against its ${Math.round(timeoutMs / 1000)}s limit`);
      // PTY output arrives CRLF-terminated and possibly ANSI-colored; the
      // direct pipe route is left untouched.
      const raw = usePty ? cleanOutput(stdout) : stdout;
      const result = answerFromRun({ raw, stderr: usePty ? cleanOutput(stderr) : stderr, code: code ?? -1 });
      dbg('close', `pid=${child.pid} code=${code} exit=${result.exitCode} after=${Date.now() - t0}ms rawLen=${raw.length} answer=${result.source}/${result.stdout.length} stderrTail=${JSON.stringify(result.stderr.slice(-200))}`);
      if (!result.stdout && raw) dumpRawOutput(child.pid, raw);
      resolve({ ...result, timedOut });
    });
  });
}

/** Parse a JSON object out of agent output (tolerating prose around it). */
export function parseJsonObject(text) {
  const t = String(text).trim();
  const tryParse = (s) => {
    try {
      const v = JSON.parse(s);
      return v && typeof v === 'object' && !Array.isArray(v) ? v : null;
    } catch { return null; }
  };
  const direct = tryParse(t);
  if (direct) return direct;
  const start = t.indexOf('{');
  const end = t.lastIndexOf('}');
  if (start < 0 || end <= start) return null;
  return tryParse(t.slice(start, end + 1));
}

/**
 * Dispatch one sub-agent. Returns the result (string, or object when
 * `opts.schema` is set and the output parses), or `null` — the scripts'
 * retry/breaker logic is built around exactly that.
 *
 * `_spawn` is injectable so the selftest runs without pi or a model.
 */
export async function runAgent({ anchor, prompt, opts = {}, log = () => {}, timeoutMs = agentTimeoutMs(), _spawn = spawnPi }) {
  const label = String(opts.label || 'agent');
  const agentType = String(opts.agentType || 'general-purpose');
  const role = agentType === 'general-purpose' ? null : resolveRole(anchor, agentType);
  if (agentType !== 'general-purpose' && !role) {
    log(`${label}: unknown agent type "${agentType}" — no role file under .claude/agents/ or sdlc-suite/agents/; no result`);
    return null;
  }
  let full = prompt;
  if (role) {
    full = `ROLE — ${role.name} (from ${role.sourcePath}). You are this agent for this session; follow the role file exactly, including any output contract it states.\n--- ROLE FILE ---\n${role.systemPrompt}\n--- END ROLE FILE ---\n\nTASK:\n${prompt}`;
  }
  if (opts.schema) {
    full += `\n\nOUTPUT CONTRACT: Respond with ONLY a valid JSON object — no prose before or after, no markdown fences — that conforms exactly to this JSON schema:\n${JSON.stringify(opts.schema)}`;
  }
  const extra = [];
  if (role?.model) extra.push('--model', role.model);
  if (opts.effort && ['low', 'medium', 'high'].includes(opts.effort)) extra.push('--thinking', opts.effort);

  // A role session loads only the skills its role declares, not every skill pi can discover (114 in this
  // repository: ~15k tokens, half a local model's 32K window, re-read on every turn). `skills` is a separate
  // field so only spawnPi turns it into pi flags; other runtimes' spawn functions ignore it.
  // PI_SDLC_ALL_SKILLS=1 restores pi's normal discovery.
  const skills = role && process.env.PI_SDLC_ALL_SKILLS !== '1' ? resolveSkillDirs(anchor, role.skills) : null;
  const spawnOnce = (args) => _spawn({ prompt: full, extraArgs: args, cwd: anchor, timeoutMs, skills, agent: role ? role.name : null, workflow: opts.workflow || null });

  let run = await spawnOnce(extra);
  if (run.exitCode !== 0 && role?.model && /model/i.test(`${run.stderr}\n${run.stdout}`)) {
    log(`${label}: model "${role.model}" (from the agent file) is unavailable in this environment — retrying on the default model`);
    const i = extra.indexOf('--model');
    if (i >= 0) extra.splice(i, 2);
    run = await spawnOnce(extra);
  }
  if (run.spawnError) {
    log(`${label}: could not start a pi session — ${String(run.stderr).split('\n')[0]}`);
    return null;
  }
  if (run.timedOut) {
    log(`${label}: timed out after ${timeoutMs} ms — no result`);
    return null;
  }
  if (run.exitCode !== 0) {
    // Transport retry: the host runtime owns it. One identical retry — a
    // second different request is the scripts' job, not the host's.
    log(`${label}: pi session exited ${run.exitCode} — one transport retry`);
    await new Promise((r) => setTimeout(r, 2000));
    run = await spawnOnce(extra);
    if (run.timedOut) { log(`${label}: transport retry timed out — no result`); return null; }
    if (run.exitCode !== 0) {
      log(`${label}: pi session failed again (exit ${run.exitCode}) — no result`);
      return null;
    }
  }
  const text = String(run.stdout || '').trim();
  if (!text) {
    log(`${label}: empty output — no result`);
    return null;
  }
  if (run.source === 'final-thinking') {
    // The session ended without a visible reply, and this text is its private reasoning. It can be a full
    // answer, or half-formed notes that only look like one, so it never passes as a finished result:
    // structured output must still parse to an object (the contract is the completeness check), and free
    // text goes back behind a header saying what it is.
    if (opts.schema) {
      const recovered = parseJsonObject(text);
      if (!recovered) { log(`${label}: no reply, and its reasoning holds no JSON object — no result`); return null; }
      log(`${label}: no reply; the JSON object was recovered from its reasoning — treat as unverified`);
      return recovered;
    }
    log(`${label}: no reply; returning its reasoning, marked unverified`);
    return `${RECOVERED_HEADER}\n\n${text}`;
  }
  if (!opts.schema) return text;
  const parsed = parseJsonObject(text);
  if (!parsed) {
    log(`${label}: output is not a JSON object — no result`);
    return null;
  }
  return parsed;
}

// ---------------------------------------------------------------------------
// Workflow sandbox
// ---------------------------------------------------------------------------

/**
 * Extract `export const meta = { ... }` from the top of a workflow script.
 * Returns { metaExpr, rest } or null when the script does not begin with a
 * meta export (in which case it is not a suite workflow script, and the
 * caller says so rather than guessing).
 */
export function extractMeta(source) {
  const text = String(source);
  const m = text.match(/^\s*export\s+const\s+meta\s*=\s*/);
  if (!m) return null;
  const start = m[0].length;
  if (text[start] !== '{') return null;
  let depth = 0;
  let inStr = null;
  let i = start;
  for (; i < text.length; i++) {
    const c = text[i];
    if (inStr) {
      if (c === '\\') { i++; continue; }
      if (c === inStr) inStr = null;
      continue;
    }
    if (c === '"' || c === "'" || c === '`') { inStr = c; continue; }
    if (c === '{') depth++;
    else if (c === '}') {
      depth--;
      if (depth === 0) break;
    }
  }
  if (depth !== 0) return null;
  return { metaExpr: text.slice(start, i + 1), rest: text.slice(i + 1) };
}

/**
 * Resolve the suite's relative path arguments against this repository —
 * pi's replacement for the command layer's `${CLAUDE_PLUGIN_ROOT}` expansion.
 * Only the three path-carrying keys, only values that are relative, free of
 * `${`, free of `..` and not protocol-relative. Everything else passes
 * through untouched; the scripts re-validate shape on their side.
 */
export function resolveSuitePaths(anchor, args, suiteRoot = SUITE_ROOT) {
  if (!args || typeof args !== 'object' || Array.isArray(args)) return args;
  const out = { ...args };
  for (const key of ['runtimeDir', 'policyDefault', 'policy']) {
    const v = out[key];
    if (typeof v === 'string' && v && !path.isAbsolute(v) && !v.includes('${')
        && !v.includes('..') && !/^[\\/]{2}/.test(v)) {
      // runtimeDir and policyDefault name SHIPPED suite files: they resolve
      // against the suite, never the session's repo, so a global install
      // works in any repository (and a repo cannot substitute its own
      // runtime). `policy` is the caller's own file and stays repo-relative.
      out[key] = path.resolve(key === 'policy' ? anchor : suiteRoot, v);
    }
  }
  return out;
}

/**
 * Resolve a model-supplied scriptPath to a shipped workflow, or null.
 * Accepted: `sdlc-suite/workflows/<name>.js` (as the commands give it), a
 * bare `<name>.js`, or an absolute path — each only if its real path is a
 * runnable script directly inside `<suiteRoot>/sdlc-suite/workflows/` (no
 * `_` shared modules, no tests). Symlinks are resolved before the check.
 * Relative paths resolve against the suite, never the session's working
 * directory, so a cloned repository's own `sdlc-suite/workflows/*.js` is
 * never run.
 *
 * This allowlist is the control that matters: the `node:vm` context below is
 * NOT a security boundary, and a script that runs in it must be trusted.
 */
export function resolveWorkflowScript(scriptPath, suiteRoot = SUITE_ROOT) {
  const raw = String(scriptPath || '').trim();
  if (!raw) return null;
  let dir;
  try { dir = realpathSync(path.join(suiteRoot, 'sdlc-suite', 'workflows')); } catch { return null; }
  const candidate = path.isAbsolute(raw)
    ? raw
    : (raw.includes('/') || raw.includes('\\') ? path.resolve(suiteRoot, raw) : path.join(dir, raw));
  let real;
  try { real = realpathSync(candidate); } catch { return null; }
  const base = path.basename(real);
  if (path.dirname(real) !== dir || !base.endsWith('.js') || base.startsWith('_') || base.endsWith('.test.js')) return null;
  return real;
}

/*
 * The sandbox's globals are built INSIDE the vm context from this source, so
 * every function and object a script can reach belongs to the context's own
 * realm: `log.constructor` is the context's Function, which has no `process`.
 * Host functions are reached only through `bridge`, a closure parameter the
 * script cannot name, and only strings, numbers and null cross back
 * (agent results and args travel as JSON). Before 2026-11-13 host functions
 * were placed in the context directly and `log.constructor('return process')()`
 * returned the host's process.
 *
 * This removes the cheap escapes; it does not make node:vm a security
 * boundary (Node documents that it is not one). What keeps untrusted code out
 * is resolveWorkflowScript(): only the suite's shipped scripts are run.
 */
const SANDBOX_BOOTSTRAP = `(function (bridge, argsJson) {
  'use strict';
  const fromHost = (e) => new Error(String(e && e.message ? e.message : e));
  const call = (fn, ...a) => { try { return fn(...a); } catch (e) { throw fromHost(e); } };
  const RealDate = Date;
  class SandboxDate extends RealDate {
    constructor(...a) {
      if (a.length === 0) {
        throw new Error('argless new Date() is unavailable in the workflow sandbox — resume must stay deterministic');
      }
      super(...a);
    }
    static now() {
      throw new Error('Date.now() is unavailable in the workflow sandbox — resume must stay deterministic');
    }
  }
  Math.random = () => {
    throw new Error('Math.random() is unavailable in the workflow sandbox — resume must stay deterministic');
  };
  const log = (msg) => { call(bridge.log, String(msg)); };
  const g = globalThis;
  g.agent = async (prompt, opts) => {
    let optsJson;
    try { optsJson = opts === undefined ? undefined : JSON.stringify(opts); }
    catch (e) { throw new Error('agent() opts must be JSON-serialisable: ' + e.message); }
    let out;
    try { out = await bridge.agent(String(prompt), optsJson); } catch (e) { throw fromHost(e); }
    return out === undefined || out === null ? null : JSON.parse(out);
  };
  g.parallel = async (items) => {
    if (!Array.isArray(items)) throw new Error('parallel() expects an array of thunks or promises');
    return Promise.all(items.map((t) => (typeof t === 'function' ? t() : t)));
  };
  // Streaming pipeline: each item flows through the stages on its own, no
  // barrier between stages, so a slow item never gates a fast one.
  g.pipeline = async (items, transform, cross) => {
    if (!Array.isArray(items)) throw new Error('pipeline() expects an array of items');
    return Promise.all(items.map(async (item, i) => {
      let r = typeof transform === 'function' ? await transform(item, i) : transform;
      if (typeof cross === 'function') r = await cross(r, item);
      return r;
    }));
  };
  g.workflow = {}; // present for allowlist parity; no shipped script uses it
  g.phase = (title) => { call(bridge.phase, String(title)); };
  g.log = log;
  g.args = argsJson === undefined ? undefined : JSON.parse(argsJson);
  g.budget = {}; // present for allowlist parity; no shipped script uses it
  g.setTimeout = (fn, ms, ...rest) => {
    if (typeof fn !== 'function') throw new TypeError('setTimeout() expects a function');
    return call(bridge.setTimer, () => fn(...rest), Number(ms) || 0);
  };
  g.clearTimeout = (id) => { call(bridge.clearTimer, Number(id)); };
  g.console = { log, info: log, warn: log, error: log, debug: () => {} };
  g.Date = SandboxDate;
})`;

/**
 * Build the sandbox context: exactly the allowlisted globals, created in the
 * context's own realm (see SANDBOX_BOOTSTRAP). `agent` is supplied by the
 * caller (bound to `runAgent`); `log`/`onUpdate` stream progress to the
 * parent session.
 */
export function makeSandbox({ args, log = () => {}, agent, onUpdate = null }) {
  let currentPhase = null;
  const emit = (line) => {
    try { if (typeof onUpdate === 'function') onUpdate({ content: [{ type: 'text', text: line }] }); } catch { /* best effort */ }
  };
  const sandboxLog = (msg) => {
    const line = `[${currentPhase || 'run'}] ${msg}`;
    log(line);
    emit(line);
  };
  const timers = new Map();
  let nextTimer = 1;
  const bridge = Object.freeze({
    log: (msg) => sandboxLog(msg),
    phase: (title) => { currentPhase = title; sandboxLog(`phase: ${title}`); },
    agent: async (prompt, optsJson) => {
      const value = await agent({ prompt, opts: optsJson === undefined ? undefined : JSON.parse(optsJson) });
      return value === undefined || value === null ? null : JSON.stringify(value);
    },
    setTimer: (cb, ms) => {
      const id = nextTimer++;
      timers.set(id, setTimeout(() => { timers.delete(id); cb(); }, ms));
      return id;
    },
    clearTimer: (id) => { clearTimeout(timers.get(id)); timers.delete(id); },
  });
  // A null-prototype global: with a plain `{}` here, `this.constructor` would
  // be the host's Object and its constructor the host's Function.
  const context = vm.createContext(Object.create(null));
  vm.runInContext(SANDBOX_BOOTSTRAP, context)(bridge, args === undefined ? undefined : JSON.stringify(args));
  return context;
}

// ---------------------------------------------------------------------------
// Bridge steps, run in the host
// ---------------------------------------------------------------------------

// A suite workflow reaches its run recorder, breaker and policy loader through "bridge" steps: an agent()
// call whose prompt carries a script (or a data file) between markers, with instructions to write it, run
// `node <file>` and relay stdout. Claude Code has no other way to give a sandboxed script that reach. Under
// pi each such call was a whole model session, so when the local model stalled (2026-12-05: the Mac slept
// overnight) the safeguards stalled with it: the run record was never opened, the breaker never ran, and a
// run with every reviewer dead said "completed". The host can do the mechanical step itself, exactly as the
// prompt describes it (and as _wiring.test.js does), with no model on the safety path. Only the suite's
// shipped scripts run here (resolveWorkflowScript), so this grants nothing a transcriber would not have
// done; the file must also lie under <cwd>/.claude/runs/, where every bridge step writes.
// PI_SDLC_BRIDGE_VIA_MODEL=1 restores the old route.
const BRIDGE_PROMPT_HEAD = 'Mechanical bridge step of an sdlc-suite workflow';
const BRIDGE_DATA_RE = /--- BEGIN DATA ([^\n]+) ---\n([\s\S]*?)\n--- END DATA \1 ---/;
const BRIDGE_SCRIPT_RE = /--- BEGIN ([^\n]+) ---\n([\s\S]*?)\n--- END \1 ---/;

export function isBridgeStep(prompt, opts) {
  return String((opts && opts.label) || '').startsWith('bridge:') && String(prompt).startsWith(BRIDGE_PROMPT_HEAD);
}

/** Resolve a bridge path against cwd; null unless it lies inside <cwd>/.claude/runs/. */
export function bridgeTarget(cwd, rel) {
  const root = path.resolve(cwd, '.claude', 'runs');
  const file = path.resolve(cwd, String(rel));
  const inside = path.relative(root, file);
  return inside && !inside.startsWith('..') && !path.isAbsolute(inside) ? file : null;
}

/**
 * Do one bridge step: write the DATA block, or write the script, run it with node and return its stdout.
 * Returns the bridge schema's shape, { ok, result } or { ok: false, error }. Never throws.
 */
export async function runBridgeStep({ prompt, cwd, timeoutMs = 5 * 60 * 1000, nodeBin = process.execPath }) {
  try {
    const dm = String(prompt).match(BRIDGE_DATA_RE);
    if (dm) {
      const file = bridgeTarget(cwd, dm[1]);
      if (!file) return { ok: false, error: `bridge data path is outside .claude/runs/: ${dm[1]}` };
      mkdirSync(path.dirname(file), { recursive: true });
      writeFileSync(file, dm[2], 'utf8');
      return { ok: true, result: '{"ok":true}' };
    }
    const m = String(prompt).match(BRIDGE_SCRIPT_RE);
    if (!m) return { ok: false, error: 'no bridge script between the markers' };
    const file = bridgeTarget(cwd, m[1]);
    if (!file) return { ok: false, error: `bridge script path is outside .claude/runs/: ${m[1]}` };
    mkdirSync(path.dirname(file), { recursive: true });
    writeFileSync(file, m[2], 'utf8');
    return await new Promise((resolve) => {
      let out = '';
      let err = '';
      let timedOut = false;
      const child = spawn(nodeBin, [file], { cwd, stdio: ['ignore', 'pipe', 'pipe'], env: nestedSessionEnv() });
      const timer = awakeTimer(timeoutMs, () => { timedOut = true; child.kill('SIGKILL'); });
      child.stdout.on('data', (d) => { out += d; });
      child.stderr.on('data', (d) => { err += d; });
      child.on('error', (e) => { timer.clear(); resolve({ ok: false, error: `could not run node: ${e.message}` }); });
      child.on('close', (code) => {
        timer.clear();
        if (timedOut) resolve({ ok: false, error: `bridge step timed out after ${timeoutMs} ms` });
        else if (code !== 0 || !out.trim()) resolve({ ok: false, error: (err || `exit ${code}, no output`).slice(-2000) });
        else resolve({ ok: true, result: out });
      });
    });
  } catch (e) {
    return { ok: false, error: `bridge step failed in the host: ${e && e.message ? e.message : e}` };
  }
}

/**
 * Run one workflow script in the sandbox.
 *
 * Returns { ok: true, meta, result } or { ok: false, error, meta? }.
 * `agent` is `({ prompt, opts }) => Promise<value|null>`.
 */
export async function runWorkflow({ anchor, scriptPath, args, log = () => {}, agent, onUpdate = null, suiteRoot = SUITE_ROOT }) {
  const abs = resolveWorkflowScript(scriptPath, suiteRoot);
  if (!abs) {
    return { ok: false, error: `workflow script not found: ${scriptPath} — only the shipped scripts in ${path.join(suiteRoot, 'sdlc-suite', 'workflows')} run` };
  }
  const source = readFileSync(abs, 'utf8');
  const metaInfo = extractMeta(source);
  if (!metaInfo) {
    return { ok: false, error: `no "export const meta = {" at the top of ${scriptPath} — not a suite workflow script` };
  }
  let meta;
  try {
    meta = vm.runInNewContext(`(${metaInfo.metaExpr})`, Object.create(null));
  } catch (e) {
    return { ok: false, error: `could not evaluate the meta export of ${scriptPath}: ${e.message}` };
  }
  const sandboxArgs = resolveSuitePaths(anchor, args);
  if (JSON.stringify(sandboxArgs) !== JSON.stringify(args ?? null)) {
    log(`resolved suite paths against ${anchor}: ${JSON.stringify(sandboxArgs)}`);
  }
  const viaModel = process.env.PI_SDLC_BRIDGE_VIA_MODEL === '1';
  const hostAgent = async ({ prompt, opts }) => {
    // The workflow's name rides along, so a model override scoped to this workflow applies to its agents only.
    if (viaModel || !isBridgeStep(prompt, opts)) return agent({ prompt, opts: { ...(opts || {}), workflow: meta && meta.name ? String(meta.name) : null } });
    const out = await runBridgeStep({ prompt, cwd: anchor });
    if (!out.ok) log(`${opts.label}: bridge step failed in the host — ${String(out.error).split('\n')[0].slice(0, 300)}`);
    return out;
  };
  const context = makeSandbox({ args: sandboxArgs, log, agent: hostAgent, onUpdate });
  const wrapped = `(async () => {\n${metaInfo.rest}\n})()`;
  let script;
  try {
    script = new vm.Script(wrapped, { filename: scriptPath });
  } catch (e) {
    return { ok: false, meta, error: `syntax error in ${scriptPath}: ${e.message}` };
  }
  let promise;
  try {
    promise = script.runInContext(context);
  } catch (e) {
    return { ok: false, meta, error: `workflow crashed before its first await: ${e.message}` };
  }
  // Duck-typed: the promise is created in the vm realm, so a cross-realm
  // `instanceof Promise` against the host's Promise would be false.
  if (!promise || typeof promise.then !== 'function') {
    return { ok: false, meta, error: 'workflow script did not yield a promise' };
  }
  try {
    const result = await promise;
    return { ok: true, meta, result };
  } catch (e) {
    return { ok: false, meta, error: `workflow threw: ${e && e.message ? e.message : e}` };
  }
}

// ---------------------------------------------------------------------------
// Selftest — plain node, no pi, no network, no LLM
// ---------------------------------------------------------------------------

async function selftest() {
  const failures = [];
  const check = (name, cond, detail = '') => {
    if (cond) { console.log(`ok   ${name}`); }
    else { failures.push(name); console.log(`FAIL ${name}${detail ? ` — ${detail}` : ''}`); }
  };

  // 1. The whole extension loads under plain node (index.js imports lib.js).
  let indexOk = false;
  try {
    const mod = await import('./index.js');
    indexOk = typeof mod.default === 'function';
  } catch (e) {
    console.log(`     index.js import failed: ${e.message}`);
  }
  check('index.js imports and exports a factory', indexOk);

  // 2. extractMeta on a real workflow script.
  const real = path.resolve(HERE, '../../../sdlc-suite/workflows/release-readiness.js');
  const info = extractMeta(readFileSync(real, 'utf8'));
  check('extractMeta finds meta in release-readiness.js', Boolean(info && info.metaExpr.startsWith('{')));
  let realMeta = null;
  try { realMeta = vm.runInNewContext(`(${info.metaExpr})`, {}); } catch { /* reported below */ }
  check('meta evaluates to the right name', realMeta && realMeta.name === 'release-readiness');
  check('rest keeps the body', Boolean(info.rest.includes('finishRun')));

  // 3. extractMeta fails on a non-workflow (proven capable of failing).
  check('extractMeta rejects a script without meta', extractMeta('const x = 1\nreturn x') === null);
  check('extractMeta rejects a meta whose object never closes', extractMeta('export const meta = { name: \'x\'\nreturn 1') === null);

  // 4. Sandbox semantics against a synthetic workflow with a stubbed agent.
  const os2 = await import('node:os');
  const fs2 = await import('node:fs');
  const dir = fs2.mkdtempSync(path.join(os2.tmpdir(), 'sdlc-selftest-'));
  // A synthetic suite root: runWorkflow only runs scripts directly inside
  // <suiteRoot>/sdlc-suite/workflows/.
  const wfDir = path.join(dir, 'sdlc-suite', 'workflows');
  fs2.mkdirSync(wfDir, { recursive: true });
  const scriptPath = path.join(wfDir, 'selftest-workflow.js');
  const scriptSrc = `export const meta = { name: 'selftest', description: 'd', whenToUse: 'w', phases: [{ title: 'P1', detail: 'x' }] }
const WORKFLOW = 'selftest'
const seq = []
const r1 = await agent('one', { label: 'a1', schema: { type: 'object', properties: { ok: { type: 'boolean' } } } })
const par = await parallel(['x', 'y'].map(s => () => agent('two-' + s, { label: 'a-' + s })))
const pip = await pipeline([1, 2, 3],
  async (n) => { const v = await agent('pipe-' + n, { label: 'p' + n }); seq.push('t' + n); return v; },
  async (v, n) => { seq.push('c' + n); return v + n; })
let threwDate = false, threwRandom = false
try { Date.now() } catch (e) { threwDate = true }
try { Math.random() } catch (e) { threwRandom = true }
seq.push('max:' + Math.max(1, 2))
phase('Done')
log('selftest-log')
return { r1, par, pip, seq, threwDate, threwRandom, args: args, workflowIsObj: typeof workflow === 'object', budgetIsObj: typeof budget === 'object' }
`;
  fs2.writeFileSync(scriptPath, scriptSrc);
  const logs = [];
  const stubAgent = async ({ prompt, opts }) => {
    if (prompt.includes('fail')) return null;
    return opts && opts.schema ? { ok: true } : 'text-result';
  };
  const out = await runWorkflow({
    anchor: dir,
    scriptPath,
    args: { release: 'selftest', runtimeDir: 'sdlc-suite/workflows' },
    log: (l) => logs.push(l),
    agent: stubAgent,
    suiteRoot: dir,
  });
  check('synthetic workflow completes', out.ok, out.error || '');
  if (out.ok) {
    const r = out.result;
    check('schema agent returns the parsed object', r.r1 && r.r1.ok === true);
    check('parallel runs every thunk', Array.isArray(r.par) && r.par.length === 2 && r.par.every((v) => v === 'text-result'));
    check('pipeline returns per-item results', Array.isArray(r.pip) && r.pip.length === 3 && r.pip[0] === 'text-result1');
    check('pipeline has no barrier between stages', r.seq.indexOf('t2') > -1 && r.seq.indexOf('t2') < r.seq.indexOf('c1'), JSON.stringify(r.seq));
    check('Date.now() throws in the sandbox', r.threwDate === true);
    check('Math.random() throws in the sandbox', r.threwRandom === true);
    check('real Math survives (Math.max)', r.seq.includes('max:2'));
    check('phase() and log() stream to the parent', logs.some((l) => l.includes('phase: Done')) && logs.some((l) => l.includes('selftest-log')));
    check('meta came through', out.meta && out.meta.name === 'selftest' && Array.isArray(out.meta.phases));
    check('relative runtimeDir resolved against the anchor', r.args && typeof r.args.runtimeDir === 'string' && r.args.runtimeDir.endsWith('sdlc-suite/workflows') && (r.args.runtimeDir.startsWith('/') || /^[A-Za-z]:/.test(r.args.runtimeDir)), JSON.stringify(r.args));
    check('workflow and budget globals exist for parity', r.workflowIsObj === true && r.budgetIsObj === true);
  }

  // 5. A script that throws fails the run (proven capable of failing).
  const badPath = path.join(wfDir, 'bad.js');
  fs2.writeFileSync(badPath, 'export const meta = { name: "bad" }\nthrow new Error("boom")\n');
  const bad = await runWorkflow({ anchor: dir, scriptPath: badPath, args: {}, agent: stubAgent, suiteRoot: dir });
  check('a throwing script fails the run', bad.ok === false && /boom/.test(bad.error), bad.error || '');

  // 6. A missing script fails the run.
  const missing = await runWorkflow({ anchor: dir, scriptPath: 'nope.js', args: {}, agent: stubAgent, suiteRoot: dir });
  check('a missing script fails the run', missing.ok === false);

  // 6a. Only the suite's shipped scripts run. A script anywhere else — the
  // session's working directory, a cloned repo, a shared `_` module — is
  // refused before it is read.
  const outside = path.join(dir, 'outside.js');
  fs2.writeFileSync(outside, 'export const meta = { name: "outside" }\nreturn "ran"\n');
  const refusedOutside = await runWorkflow({ anchor: dir, scriptPath: outside, args: {}, agent: stubAgent, suiteRoot: dir });
  check('a script outside sdlc-suite/workflows is refused', refusedOutside.ok === false && /only the shipped scripts/.test(refusedOutside.error), JSON.stringify(refusedOutside));
  const refusedTraversal = await runWorkflow({ anchor: dir, scriptPath: 'sdlc-suite/workflows/../../outside.js', args: {}, agent: stubAgent, suiteRoot: dir });
  check('traversal out of sdlc-suite/workflows is refused', refusedTraversal.ok === false);
  fs2.writeFileSync(path.join(wfDir, '_shared.js'), 'export const meta = { name: "shared" }\nreturn "ran"\n');
  const refusedShared = await runWorkflow({ anchor: dir, scriptPath: '_shared.js', args: {}, agent: stubAgent, suiteRoot: dir });
  check('a shared _ module is refused', refusedShared.ok === false);
  fs2.symlinkSync(outside, path.join(wfDir, 'linked.js'));
  const refusedLink = await runWorkflow({ anchor: dir, scriptPath: 'linked.js', args: {}, agent: stubAgent, suiteRoot: dir });
  check('a symlink out of sdlc-suite/workflows is refused', refusedLink.ok === false);
  check('a shipped workflow resolves against this suite', Boolean(resolveWorkflowScript('sdlc-suite/workflows/release-readiness.js')) && Boolean(resolveWorkflowScript('release-readiness.js')));
  check('the default suite root refuses a temp-dir script', resolveWorkflowScript(outside) === null);

  // 6b. Every global a script can reach belongs to the context's realm, so
  // its constructor chain ends at a Function that has no `process`. Before
  // 2026-11-13 `log.constructor('return process')()` returned the host's.
  const escapeSrc = `export const meta = { name: 'escape' }
const probes = {}
// Async functions' constructor is AsyncFunction, whose product returns a
// promise of the value: await it, or every async global would look 'object'.
const probe = async (name, get) => {
  try { const F = get(); probes[name] = typeof F === 'function' ? typeof (await F('return typeof process === "undefined" ? undefined : process')()) : 'no-function' }
  catch (e) { probes[name] = 'blocked' }
}
let agentError = null
try { await agent('throw-please', {}) } catch (e) { agentError = e }
const value = await agent('obj', { schema: { type: 'object' } })
await probe('log', () => log.constructor)
await probe('agent', () => agent.constructor)
await probe('agent-promise', () => agent('x').constructor.constructor)
await probe('agent-value', () => value.constructor.constructor)
await probe('agent-error', () => agentError.constructor.constructor)
await probe('parallel', () => parallel.constructor)
await probe('pipeline', () => pipeline.constructor)
await probe('phase', () => phase.constructor)
await probe('args', () => args.constructor.constructor)
await probe('args-nested', () => args.nested.constructor.constructor)
await probe('workflow', () => workflow.constructor.constructor)
await probe('budget', () => budget.constructor.constructor)
await probe('console', () => console.log.constructor)
await probe('console-object', () => console.constructor.constructor)
await probe('setTimeout', () => setTimeout.constructor)
await probe('timer-handle', () => setTimeout(() => {}, 0).constructor.constructor)
await probe('clearTimeout', () => clearTimeout.constructor)
await probe('Date', () => Date.constructor)
await probe('Math', () => Math.constructor.constructor)
await probe('global', () => this.constructor.constructor)
await probe('globalThis', () => globalThis.constructor.constructor)
await new Promise((r) => setTimeout(r, 1))
return probes
`;
  fs2.writeFileSync(path.join(wfDir, 'escape.js'), escapeSrc);
  const escapeAgent = async ({ prompt }) => {
    if (prompt === 'throw-please') throw new Error('host failure');
    return { ok: true };
  };
  const esc = await runWorkflow({ anchor: dir, scriptPath: 'escape.js', args: { nested: { a: 1 } }, agent: escapeAgent, suiteRoot: dir });
  check('escape probe workflow completes', esc.ok, esc.error || '');
  if (esc.ok) {
    const reached = Object.entries(esc.result).filter(([, v]) => v !== 'undefined' && v !== 'blocked');
    check('no sandbox global reaches the host process', reached.length === 0, JSON.stringify(reached));
    check('the escape probe covered every global', Object.keys(esc.result).length === 21, JSON.stringify(Object.keys(esc.result)));
  }

  // 7. runAgent: schema parse, empty output, transport retry, model fallback.
  const spawnCalls = [];
  const fakeSpawn = async ({ extraArgs = [] }) => {
    spawnCalls.push([...extraArgs]); // copy: runAgent may mutate its array on the model fallback
    if (spawnCalls.length === 1) return { exitCode: 1, stdout: '', stderr: 'no model matches pattern "sonnet"', timedOut: false };
    if (spawnCalls.length === 2) return { exitCode: 0, stdout: 'noise\n{"ok": true, "n": 3}\nnoise', timedOut: false };
    return { exitCode: 0, stdout: 'plain text', timedOut: false };
  };
  const v1 = await runAgent({
    anchor: dir, prompt: 'do it', opts: { label: 't1', agentType: 'x', schema: { type: 'object' } },
    log: () => {}, _spawn: fakeSpawn,
  });
  check('unknown agent type yields null', v1 === null);
  const roleDir = path.join(dir, 'sdlc-suite', 'agents');
  fs2.mkdirSync(roleDir, { recursive: true });
  fs2.writeFileSync(path.join(roleDir, 'tester.md'), '---\nname: tester\ndescription: t\nmodel: sonnet\n---\nbe a tester\n');
  spawnCalls.length = 0;
  const v2 = await runAgent({
    anchor: dir, prompt: 'do it', opts: { label: 't2', agentType: 'sdlc-suite:tester', schema: { type: 'object' } },
    log: () => {}, _spawn: fakeSpawn,
  });
  check('model fallback: first attempt uses --model sonnet', spawnCalls[0] && spawnCalls[0].includes('sonnet'));
  check('model fallback: retry drops --model', spawnCalls[1] && !spawnCalls[1].includes('sonnet'));
  check('schema output parses through prose', v2 && v2.ok === true && v2.n === 3);
  const v3 = await runAgent({
    anchor: dir, prompt: 'quiet', opts: { label: 't3', agentType: 'general-purpose' },
    log: () => {}, _spawn: async () => ({ exitCode: 0, stdout: '   \n', timedOut: false }),
  });
  check('empty output yields null', v3 === null);
  const v4 = await runAgent({
    anchor: dir, prompt: 'say hi', opts: { label: 't4', agentType: 'general-purpose' },
    log: () => {}, _spawn: async () => ({ exitCode: 0, stdout: 'hi', timedOut: false }),
  });
  check('plain output returns text', v4 === 'hi');

  // 8. resolveRole: bare tree preferred, canonical fallback, denamespace.
  const rr = resolveRole(dir, 'sdlc-suite:tester');
  check('resolveRole finds the canonical role', Boolean(rr && rr.model === 'sonnet' && rr.systemPrompt.includes('be a tester')));
  check('resolveRole strips the namespace', Boolean(rr && rr.name === 'tester'));
  const bareDir = path.join(dir, '.claude', 'agents');
  fs2.mkdirSync(bareDir, { recursive: true });
  fs2.writeFileSync(path.join(bareDir, 'tester.md'), '---\nname: tester\nmodel: inherit\n---\nbare body\n');
  const rr2 = resolveRole(dir, 'tester');
  check('resolveRole prefers the bare tree', Boolean(rr2 && rr2.systemPrompt.includes('bare body') && rr2.model === null));
  check('resolveRole returns null for general-purpose', resolveRole(dir, 'general-purpose') === null);
  check('resolveRole returns null for a missing agent', resolveRole(dir, 'no-such-agent') === null);
  check('resolveRole rejects traversal names', resolveRole(dir, '../etc/passwd') === null);

  // 9. denamespace and parseJsonObject basics.
  check('denamespace strips the plugin prefix', denamespace('use sdlc-suite:qa-runner now') === 'use qa-runner now');
  check('parseJsonObject handles prose around JSON', parseJsonObject('a\n{"a": 1}\nb') && parseJsonObject('a\n{"a": 1}\nb').a === 1);
  check('parseJsonObject rejects non-objects', parseJsonObject('[1,2]') === null && parseJsonObject('no json') === null);

  // 10. Nested-spawn helpers (Node >= 26 socket-stdio workaround).
  const envBase = { PI_SESSION_FILE: '/x/s.jsonl', PI_SESSION_ID: 'abc', PI_CODING_AGENT: 'true', PI_MODEL: 'qwen', PATH: '/bin' };
  const env1 = nestedSessionEnv(envBase);
  check('nestedSessionEnv strips session markers', env1.PI_SESSION_FILE === undefined && env1.PI_SESSION_ID === undefined && env1.PI_CODING_AGENT === undefined);
  check('nestedSessionEnv keeps model markers and PATH', env1.PI_MODEL === 'qwen' && env1.PATH === '/bin');
  check('isSafeShellToken accepts flag and value tokens', isSafeShellToken('--model') && isSafeShellToken('sonnet') && isSafeShellToken('qwen3.8-27b') && isSafeShellToken('high'));
  check('isSafeShellToken rejects shell metacharacters', !isSafeShellToken('a b') && !isSafeShellToken('$(rm -rf /)') && !isSafeShellToken('a;b') && !isSafeShellToken('a\n') && !isSafeShellToken(''));
  check('cleanOutput strips CRLF and ANSI', cleanOutput('PTY-OK\r\n') === 'PTY-OK\n' && cleanOutput('\x1b[31mred\x1b[0m line\r') === 'red line\n');
  const inv = buildPtyInvocation('/opt/pi/bin/pi', ['--model', 'sonnet', '--thinking', 'high'], 'linux');
  check('buildPtyInvocation uses script with a static command', inv.file === 'script' && inv.args[0] === '-qec' && inv.args[2] === '/dev/null');
  check('buildPtyInvocation passes dynamic values via env', inv.args[1].includes('$PI_SDLC_BIN') && inv.args[1].includes('$PI_SDLC_PROMPT') && inv.env.PI_SDLC_ARG_0 === '--model' && inv.env.PI_SDLC_ARG_1 === 'sonnet' && inv.env.PI_SDLC_ARG_3 === 'high');
  const inv2 = buildPtyInvocation('/opt/pi/bin/pi', ['--model', 'a b; rm', '--skill', '/Users/x/My Skills/review'], 'linux');
  check('buildPtyInvocation keeps every value, out of the shell text', inv2.dropped === 0 && !inv2.args[1].includes('rm') && !inv2.args[1].includes('My Skills')
    && inv2.env.PI_SDLC_ARG_1 === 'a b; rm' && inv2.env.PI_SDLC_ARG_3 === '/Users/x/My Skills/review'
    && /--no-session "\$PI_SDLC_ARG_0" "\$PI_SDLC_ARG_1" "\$PI_SDLC_ARG_2" "\$PI_SDLC_ARG_3" "\$PI_SDLC_PROMPT"$/.test(inv2.args[1]), inv2.args[1]);
  const inv4 = buildPtyInvocation('/opt/pi/bin/pi', ['--thinking'], 'linux');
  check('buildPtyInvocation drops a value flag with no value', inv4.dropped === 1 && Object.keys(inv4.env).length === 0 && /--no-session "\$PI_SDLC_PROMPT"$/.test(inv4.args[1]), inv4.args[1]);
  {
    // The real shell gets the exact arguments: run the command with a stand-in pi that prints its argv.
    const echoBin = path.join(os.tmpdir(), `sdlc-argv-${process.pid}.sh`);
    writeFileSync(echoBin, '#!/bin/sh\nfor a in "$@"; do printf "[%s]" "$a"; done\n', { mode: 0o755 });
    const tricky = ['--skill', '/a b/$(touch nope)/"q"', '--model', "o'k;x"];
    const invRun = buildPtyInvocation(echoBin, tricky, 'linux');
    const out = spawnSync('/bin/sh', ['-c', invRun.cmd], { env: { ...invRun.env, PI_SDLC_BIN: echoBin, PI_SDLC_PROMPT: 'p r' }, encoding: 'utf8' }).stdout;
    fs2.rmSync(echoBin, { force: true });
    check('the PTY command passes tricky values to pi byte for byte', out.trim() === `[-p][--mode][json][--approve][--no-session][--skill][/a b/$(touch nope)/"q"][--model][o'k;x][p r]`, out);
  }
  const invMac = buildPtyInvocation('/opt/pi/bin/pi', ['--model', 'sonnet'], 'darwin');
  check('buildPtyInvocation uses the BSD script form on macOS', JSON.stringify(invMac.args.slice(0, 4)) === JSON.stringify(['-q', '/dev/null', '/bin/sh', '-c']) && invMac.args[4] === invMac.cmd && invMac.env.PI_SDLC_ARG_1 === 'sonnet');
  check('cleanOutput strips the BSD script EOF echo', cleanOutput('^D\x08\x08{"ok":1}\r\n') === '{"ok":1}\n' && cleanOutput('a ^D\x08\x08 b') === 'a ^D\x08\x08 b');

  // Nested sessions run in JSON mode; the answer is picked out of the event stream.
  check('nested sessions run in JSON mode (PTY route)', invMac.cmd.includes('-p --mode json --approve --no-session'));
  const ev = (content, extra = {}) => JSON.stringify({ type: 'message_end', message: { role: 'assistant', content, stopReason: 'stop', ...extra } });
  const noise = [JSON.stringify({ type: 'session', id: 'x' }), JSON.stringify({ type: 'message_update', assistantMessageEvent: { type: 'text_delta', delta: 'zz' } }), 'not json'];
  const stream = (...msgs) => [...noise, ...msgs].join('\n');
  const thinkingOnly = [{ type: 'thinking', thinking: 'the review: no findings' }];
  let a = finalAnswerFromEvents(stream(ev([{ type: 'text', text: 'step' }, { type: 'toolCall', name: 'read' }], { stopReason: 'toolUse' }), ev([{ type: 'thinking', thinking: 'hm' }, { type: 'text', text: 'REPORT' }])));
  check('answer: the last reply\'s text wins, as text mode prints it', a.parsed && a.source === 'final' && a.text === 'REPORT', JSON.stringify(a));
  a = finalAnswerFromEvents(stream(ev(thinkingOnly)));
  check('answer: a thinking-only last reply yields its reasoning', a.source === 'final-thinking' && a.text === 'the review: no findings', JSON.stringify(a));
  a = finalAnswerFromEvents(stream(ev([{ type: 'text', text: 'FULL REPORT' }, { type: 'toolCall', name: 'bash' }], { stopReason: 'toolUse' }), ev([{ type: 'text', text: '  ' }])));
  check('answer: an earlier mid-work reply is never used as the answer', a.source === 'none' && a.text === '', JSON.stringify(a));
  // runAgent marks recovered reasoning: free text behind the header, structured output only if it parses.
  const recoveredSpawn = (stdout) => async () => ({ exitCode: 0, stdout, stderr: '', timedOut: false, source: 'final-thinking' });
  const recLog = [];
  const recText = await runAgent({ anchor: dir, prompt: 'p', log: (m) => recLog.push(m), _spawn: recoveredSpawn('let me check the file first') });
  check('recovered reasoning: free text comes back marked unverified', typeof recText === 'string' && recText.startsWith(RECOVERED_HEADER) && recText.endsWith('let me check the file first') && recLog.some((m) => /marked unverified/.test(m)), String(recText));
  const recNoJson = await runAgent({ anchor: dir, prompt: 'p', opts: { schema: { type: 'object' } }, log: () => {}, _spawn: recoveredSpawn('I should output the findings as JSON') });
  check('recovered reasoning: structured output without a JSON object is no result', recNoJson === null);
  const recLog2 = [];
  const recJson = await runAgent({ anchor: dir, prompt: 'p', opts: { schema: { type: 'object' } }, log: (m) => recLog2.push(m), _spawn: recoveredSpawn('so the answer is {"findings": []}') });
  check('recovered reasoning: a parsable JSON object is returned and logged as unverified', recJson && Array.isArray(recJson.findings) && recLog2.some((m) => /unverified/.test(m)));
  const normal = await runAgent({ anchor: dir, prompt: 'p', log: () => {}, _spawn: async () => ({ exitCode: 0, stdout: 'real reply', stderr: '', timedOut: false, source: 'final' }) });
  check('a normal reply is returned unmarked', normal === 'real reply');
  check('answer: no assistant message means unparsed', finalAnswerFromEvents('plain text output').parsed === false && finalAnswerFromEvents('').parsed === false);
  check('answer: assistant messages with no content at all give an empty answer', finalAnswerFromEvents(stream(ev([]))).source === 'none');
  a = finalAnswerFromEvents(stream(ev([{ type: 'text', text: 'earlier' }], { stopReason: 'toolUse' }), ev([{ type: 'thinking', thinking: 'plan: call the tool' }, { type: 'toolCall', name: 'bash' }], { stopReason: 'toolUse' })));
  check('answer: a stream ending on a tool call is unfinished, not recovered', a.source === 'unfinished' && a.text === '', JSON.stringify(a));
  const quiet = { PI_HOME: dir };
  let r = answerFromRun({ raw: stream(ev([{ type: 'text', text: 'ok' }])), code: 0, env: quiet });
  check('run result: a normal answer keeps exit 0', r.exitCode === 0 && r.stdout === 'ok' && r.stderr === '');
  r = answerFromRun({ raw: stream(ev([], { stopReason: 'error', errorMessage: 'HTTP 500 from ollama' })), code: 0, env: quiet });
  check('run result: an errored last turn is exit 1 with the error on stderr', r.exitCode === 1 && r.stdout === '' && r.stderr.includes('HTTP 500 from ollama'), JSON.stringify(r));
  r = answerFromRun({ raw: stream(ev([{ type: 'text', text: 'partial' }], { stopReason: 'aborted' })), code: 143, env: quiet });
  check('run result: an aborted turn keeps the signal exit code', r.exitCode === 143 && r.stderr.includes('Request aborted'));
  r = answerFromRun({ raw: stream(ev([{ type: 'text', text: 'cut' }], { stopReason: 'length' })), code: 0, env: quiet });
  check('run result: a truncated reply is exit 1, text kept', r.exitCode === 1 && r.stdout === 'cut' && /truncated/.test(r.stderr));
  r = answerFromRun({ raw: stream(ev(thinkingOnly)), code: 0, env: quiet });
  const dispatchText = fs2.existsSync(path.join(dir, 'sdlc-dispatch.log')) ? fs2.readFileSync(path.join(dir, 'sdlc-dispatch.log'), 'utf8') : '';
  check('run result: a recovered answer is exit 0 and noted in the dispatch log', r.exitCode === 0 && r.stdout === 'the review: no findings' && /last reply had no text/.test(dispatchText));
  r = answerFromRun({ raw: 'older pi text output\n', stderr: 'w', code: 0, env: quiet });
  check('run result: unparsed output passes through untouched', r.exitCode === 0 && r.stdout === 'older pi text output\n' && r.source === 'raw');

  // Spawn-route decision: pure, so every branch is testable on any runtime.
  check('route: node < 26 is always direct', resolveSpawnRoute(20, true).route === 'direct' && resolveSpawnRoute(25, false).route === 'direct');
  check('route: node >= 26 with script is pty', resolveSpawnRoute(26, true).route === 'pty' && resolveSpawnRoute(99, true).route === 'pty');
  const noScript = resolveSpawnRoute(26, false);
  check('route: node >= 26 without script is refused', noScript.route === 'none' && typeof noScript.error === 'string');
  check('route: the refusal says what to fix', /script/.test(noScript.error) && /util-linux|node < 26/.test(noScript.error));

  // Tier → model map (pi dispatch only).
  const mm = loadModelMap({ PI_SDLC_MODEL_MAP: '{"tiers":{"opus":"anthropic/claude-opus-5-5","sonnet":"ollama/north","bad":"a b; rm","$schema":"x"}}' });
  check('model map: inline JSON with tiers loads', mm.opus === 'anthropic/claude-opus-5-5' && mm.sonnet === 'ollama/north');
  check('model map: unsafe values and $-keys are dropped', !('bad' in mm) && !('$schema' in mm));
  check('model map: rewrites only the --model value', JSON.stringify(applyModelMap(['--model', 'opus', '--thinking', 'high'], mm)) === JSON.stringify(['--model', 'anthropic/claude-opus-5-5', '--thinking', 'high']));
  check('model map: unmapped tier and no --model pass through', applyModelMap(['--model', 'haiku'], mm)[1] === 'haiku' && applyModelMap(['--thinking', 'low'], mm).length === 2);
  check('model map: missing file or bad JSON means no mapping', Object.keys(loadModelMap({ PI_SDLC_MODEL_MAP: path.join(dir, 'nope.json') })).length === 0 && Object.keys(loadModelMap({ PI_SDLC_MODEL_MAP: '{bad' })).length === 0);
  const mapFile = path.join(dir, 'sdlc-models.json');
  fs2.writeFileSync(mapFile, '{"fable":"openai/gpt-6.2-sol"}');
  check('model map: default file under PI_HOME is read', loadModelMap({ PI_HOME: dir }).fable === 'openai/gpt-6.2-sol');

  // Global install: shipped suite paths and roles resolve from the suite, not the session's repo.
  const sp = resolveSuitePaths('/repo/other', { runtimeDir: 'sdlc-suite/workflows', policyDefault: 'sdlc-suite/autonomy.json', policy: '.claude/strict.json', target: 'x' }, '/suite');
  check('suite paths: runtimeDir and policyDefault resolve against the suite', sp.runtimeDir === path.resolve('/suite/sdlc-suite/workflows') && sp.policyDefault === path.resolve('/suite/sdlc-suite/autonomy.json'));
  check('suite paths: an explicit policy stays repo-relative, other args untouched', sp.policy === path.resolve('/repo/other/.claude/strict.json') && sp.target === 'x');
  const emptyRepo = fs2.mkdtempSync(path.join(os2.tmpdir(), 'sdlc-norepo-'));
  const fallbackRole = resolveRole(emptyRepo, 'code-reviewer');
  check('resolveRole falls back to the suite roles in a repo with no agent files', Boolean(fallbackRole && fallbackRole.sourcePath.startsWith(SUITE_ROOT)));
  fs2.mkdirSync(path.join(emptyRepo, '.claude', 'agents'), { recursive: true });
  fs2.writeFileSync(path.join(emptyRepo, '.claude', 'agents', 'code-reviewer.md'), '---\nname: code-reviewer\nmodel: haiku\n---\nlocal override\n');
  check("resolveRole prefers the repo's own role file", resolveRole(emptyRepo, 'code-reviewer')?.systemPrompt.includes('local override'));
  fs2.rmSync(emptyRepo, { recursive: true, force: true });

  // Double load (global + project copy): register once, the project's copy wins.
  const reg = {};
  const yes = () => true;
  const no = () => false;
  check('load: a repo without its own copy registers the global one', extensionLoadDecision('/repo/plain', { here: '/g/sdlc', exists: no, registry: reg }).register === true);
  check('load: the same file never registers twice', extensionLoadDecision('/repo/plain', { here: '/g/sdlc', exists: no, registry: reg }).register === false);
  check("load: a global copy defers to the project's own copy", extensionLoadDecision('/repo/agents', { here: '/g/sdlc', exists: yes, registry: {} }).register === false);
  check("load: the project's own copy registers", extensionLoadDecision('/repo/agents', { here: '/repo/agents/.pi/extensions/sdlc', exists: yes, registry: {} }).register === true);

  // spawnPi: a failing MAPPED model retries once on pi's default model and logs it.
  const fbEnv = { PI_HOME: dir, PI_SDLC_MODEL_MAP: '{"opus":"anthropic/claude-opus-5-5"}' };
  const fbCalls = [];
  const quotaThenOk = async ({ extraArgs }) => { fbCalls.push([...extraArgs]); return fbCalls.length === 1 ? { exitCode: 1, stdout: '', stderr: '429 usage limit reached', timedOut: false } : { exitCode: 0, stdout: 'done', stderr: '', timedOut: false }; };
  const fb = await spawnPi({ prompt: 'p', extraArgs: ['--model', 'opus', '--thinking', 'high'], cwd: dir, timeoutMs: 1000, _once: quotaThenOk, _env: fbEnv });
  check('fallback: first attempt uses the mapped model', fbCalls[0].includes('anthropic/claude-opus-5-5'));
  check('fallback: retry drops --model and keeps other flags', fb.exitCode === 0 && !fbCalls[1].includes('--model') && fbCalls[1].includes('--thinking'));
  check('fallback: the retry is logged', /fallback: mapped model anthropic\/claude-opus-5-5 failed \(429 usage limit reached\)/.test(fs2.readFileSync(path.join(dir, 'sdlc-dispatch.log'), 'utf8')));
  const noRetry = [];
  const fails = async ({ extraArgs }) => { noRetry.push(extraArgs); return { exitCode: 1, stdout: '', stderr: 'boom', timedOut: false }; };
  await spawnPi({ prompt: 'p', extraArgs: ['--model', 'haiku'], cwd: dir, timeoutMs: 1000, _once: fails, _env: fbEnv });
  check('fallback: an UNMAPPED model is not retried here (runAgent owns that)', noRetry.length === 1);
  noRetry.length = 0;
  const timesOut = async ({ extraArgs }) => { noRetry.push(extraArgs); return { exitCode: -1, stdout: '', stderr: '', timedOut: true }; };
  await spawnPi({ prompt: 'p', extraArgs: ['--model', 'opus'], cwd: dir, timeoutMs: 1000, _once: timesOut, _env: fbEnv });
  check('fallback: a timeout is not retried (would double the wait)', noRetry.length === 1);

  // --- role-scoped skills
  const rs = roleSkillNames({ skills: '[engineering-integrity, project-memory]' },
    '# R\n\n## 11. Supporting Skills\n\nintro `not-a-bullet`\n\n- **`code-review-craft`** — x\n- **`qa-engineer`** — an agent\n\n---\n\n## Appendix\n- **`not-in-section`** — y\n');
  check('roleSkillNames: frontmatter plus Supporting Skills bullets only', JSON.stringify(rs) === JSON.stringify(['engineering-integrity', 'project-memory', 'code-review-craft', 'qa-engineer']), JSON.stringify(rs));
  const realReviewer = resolveRole(SUITE_ROOT, 'code-reviewer');
  const reviewerDirs = resolveSkillDirs(SUITE_ROOT, realReviewer.skills);
  check('code-reviewer resolves its 8 declared skills to directories', reviewerDirs.length === 8 && reviewerDirs.every((d) => existsSync(path.join(d, 'SKILL.md'))), String(reviewerDirs.length));
  const someDirs = resolveSkillDirs(dir, ['code-review-craft', 'qa-engineer', '../x', 'missing-skill'], { suiteRoot: SUITE_ROOT });
  check('resolveSkillDirs skips agents, unsafe and unknown names', someDirs.length === 1 && someDirs[0].endsWith(path.join('skills', 'code-review-craft')), JSON.stringify(someDirs));
  const skillCalls = [];
  await spawnPi({ prompt: 'p', extraArgs: ['--thinking', 'low'], cwd: dir, timeoutMs: 1000, skills: ['/s/a', '/s/b'], _once: async ({ extraArgs }) => { skillCalls.push(extraArgs); return { exitCode: 0, stdout: 'ok' }; }, _env: { PI_SDLC_MODEL_MAP: '{}', PI_HOME: dir } });
  check('spawnPi turns skills into --no-skills plus one --skill each', JSON.stringify(skillCalls[0]) === JSON.stringify(['--thinking', 'low', '--no-skills', '--skill', '/s/a', '--skill', '/s/b']), JSON.stringify(skillCalls[0]));
  const noSkillCalls = [];
  await spawnPi({ prompt: 'p', extraArgs: [], cwd: dir, timeoutMs: 1000, _once: async ({ extraArgs }) => { noSkillCalls.push(extraArgs); return { exitCode: 0, stdout: 'ok' }; }, _env: { PI_SDLC_MODEL_MAP: '{}', PI_HOME: dir } });
  check('spawnPi without skills leaves discovery alone', noSkillCalls[0].length === 0);
  const ptySkill = buildPtyInvocation('/opt/pi/bin/pi', ['--no-skills', '--skill', '/s/a-b', '--skill', '/bad path'], 'linux');
  check('PTY keeps every --skill path, spaces included', ptySkill.dropped === 0 && JSON.stringify(Object.values(ptySkill.env)) === JSON.stringify(['--no-skills', '--skill', '/s/a-b', '--skill', '/bad path']), JSON.stringify(ptySkill));
  const roleSpawn = [];
  const skillRoleDir = fs2.mkdtempSync(path.join(os.tmpdir(), 'sdlc-role-'));
  fs2.mkdirSync(path.join(skillRoleDir, '.claude', 'agents'), { recursive: true });
  fs2.writeFileSync(path.join(skillRoleDir, '.claude', 'agents', 'rv.md'), '---\nname: rv\nskills: [code-review-craft]\n---\nbody\n');
  await runAgent({ anchor: skillRoleDir, prompt: 't', opts: { agentType: 'rv' }, _spawn: async (a) => { roleSpawn.push(a); return { exitCode: 0, stdout: 'ok' }; } });
  check('runAgent passes the role skill dirs as a separate field, not flags', Array.isArray(roleSpawn[0].skills) && roleSpawn[0].skills.length === 1 && !roleSpawn[0].extraArgs.includes('--skill'), JSON.stringify(roleSpawn[0] && roleSpawn[0].skills));
  roleSpawn.length = 0;
  process.env.PI_SDLC_ALL_SKILLS = '1';
  await runAgent({ anchor: skillRoleDir, prompt: 't', opts: { agentType: 'rv' }, _spawn: async (a) => { roleSpawn.push(a); return { exitCode: 0, stdout: 'ok' }; } });
  delete process.env.PI_SDLC_ALL_SKILLS;
  check('PI_SDLC_ALL_SKILLS=1 keeps pi discovery', roleSpawn[0].skills === null);
  roleSpawn.length = 0;
  await runAgent({ anchor: skillRoleDir, prompt: 't', opts: {}, _spawn: async (a) => { roleSpawn.push(a); return { exitCode: 0, stdout: 'ok' }; } });
  check('general-purpose sessions keep discovery', roleSpawn[0].skills === null);
  fs2.rmSync(skillRoleDir, { recursive: true, force: true });

  // --- local sessions take turns
  const dp = (v) => () => v;
  check('isLocalModelArgs: ollama/ is local, a cloud provider is not', isLocalModelArgs(['--model', 'ollama/x'], {}, dp('anthropic')) && !isLocalModelArgs(['--model', 'anthropic/claude-opus-5-5'], {}, dp('ollama')) && !isLocalModelArgs(['--model', 'sonnet'], {}, dp('ollama')));
  check('isLocalModelArgs: no --model follows pi\'s default provider', isLocalModelArgs([], {}, dp('ollama')) && !isLocalModelArgs([], {}, dp('openai-codex')) && isLocalModelArgs([], {}, dp(null)));
  check('isLocalModelArgs: PI_SDLC_LOCAL_PROVIDERS replaces the local list', isLocalModelArgs(['--model', 'vllm/x'], { PI_SDLC_LOCAL_PROVIDERS: 'vllm' }, dp(null)) && !isLocalModelArgs(['--model', 'ollama/x'], { PI_SDLC_LOCAL_PROVIDERS: 'vllm' }, dp(null)));
  {
    const home = fs2.mkdtempSync(path.join(os.tmpdir(), 'sdlc-pihome-'));
    writeFileSync(path.join(home, 'settings.json'), JSON.stringify({ defaultProvider: 'openai-codex', env: { SECRET: 'x' } }));
    check('piDefaultProvider reads settings.json', piDefaultProvider({ PI_HOME: home }) === 'openai-codex' && piDefaultProvider({ PI_HOME: path.join(home, 'none') }) === null);
    fs2.rmSync(home, { recursive: true, force: true });
  }
  const slotLog = [];
  const noteSlot = (l) => slotLog.push(l);
  const slots = { active: 0, waiting: [] };
  let live = 0; let peak = 0;
  const job = async () => { live++; peak = Math.max(peak, live); await new Promise((r) => setTimeout(r, 20)); live--; return 1; };
  await Promise.all([1, 2, 3].map(() => withLocalSlot(true, job, {}, slots, noteSlot)));
  check('local sessions run one at a time by default', peak === 1 && slots.active === 0, String(peak));
  peak = 0;
  await Promise.all([1, 2, 3].map(() => withLocalSlot(true, job, { PI_SDLC_LOCAL_PARALLEL: '2' }, slots, noteSlot)));
  check('PI_SDLC_LOCAL_PARALLEL raises the limit', peak === 2, String(peak));
  peak = 0;
  await Promise.all([1, 2, 3].map(() => withLocalSlot(false, job, {}, slots, noteSlot)));
  check('cloud sessions are not limited', peak === 3, String(peak));
  peak = 0;
  await Promise.allSettled([withLocalSlot(true, async () => { throw new Error('x'); }, {}, slots, noteSlot), withLocalSlot(true, job, {}, slots, noteSlot)]);
  check('a failed local session frees its slot', slots.active === 0 && slots.waiting.length === 0);
  check('each local session logs its wait and run time', slotLog.some((l) => /^local slot: waited \d+s \(\d+ ahead\), ran \d+s/.test(l)), slotLog[0]);
  {
    // A session released while another arrives: the waiter gets the slot, the newcomer queues behind it.
    const s2 = { active: 0, waiting: [] };
    let live2 = 0; let peak2 = 0;
    const j2 = async () => { live2++; peak2 = Math.max(peak2, live2); await new Promise((r) => setTimeout(r, 10)); live2--; };
    const first = withLocalSlot(true, j2, {}, s2, noteSlot);
    const second = withLocalSlot(true, j2, {}, s2, noteSlot);
    await first;
    const third = withLocalSlot(true, j2, {}, s2, noteSlot); // arrives right after the hand-off
    await Promise.all([second, third]);
    check('a released slot goes to the waiter, never to two sessions', peak2 === 1 && s2.active === 0, String(peak2));
    const s3 = { active: 1, waiting: [] };
    const capped = await withLocalSlot(true, j2, { PI_SDLC_LOCAL_QUEUE_MAX_MS: '30' }, s3, noteSlot);
    check('a wait past PI_SDLC_LOCAL_QUEUE_MAX_MS fails as a spawn error and leaves the queue', capped.spawnError === true && /local model slot/.test(capped.stderr) && s3.waiting.length === 0 && s3.active === 1, JSON.stringify(capped));
    slotLog.length = 0;
    const s4 = { active: 1, waiting: [] };
    const slow = withLocalSlot(true, j2, { PI_SDLC_LOCAL_QUEUE_WARN_MS: '5' }, s4, noteSlot);
    setTimeout(() => { const n = s4.waiting.shift(); n(); }, 20);
    await slow;
    check('a wait over PI_SDLC_LOCAL_QUEUE_WARN_MS is flagged', slotLog.some((l) => l.includes('[slow queue')), slotLog.join(' | '));
  }
  {
    // A 10-minute jump in the clock (the machine slept) is not counted; awake time still is.
    let offset = 0; let ticks = 0;
    const now = () => Date.now() + offset;
    const t0 = Date.now();
    const fired = await new Promise((resolve) => {
      const t = awakeTimer(120, () => resolve({ ms: Date.now() - t0, slept: t.sleptMs() }), { tickMs: 10, gapMs: 60, now: (() => { const f = () => { if (++ticks === 4) offset += 600000; return now(); }; return f; })() });
    });
    check('awakeTimer does not count a sleep gap, and still fires on awake time', fired.ms >= 100 && fired.ms < 2000 && fired.slept >= 590000, JSON.stringify(fired));
    const plain = await new Promise((resolve) => { const s0 = Date.now(); awakeTimer(60, () => resolve(Date.now() - s0), { tickMs: 10, gapMs: 1000 }); });
    check('awakeTimer without sleep fires after its time', plain >= 55 && plain < 1000, String(plain));
    let cleared = false; const tc = awakeTimer(30, () => { cleared = true; }, { tickMs: 5 }); tc.clear();
    await new Promise((r) => setTimeout(r, 80));
    check('awakeTimer.clear stops it', cleared === false);
  }
  check('nestedSessionEnv strips the parent\'s PTY arguments', nestedSessionEnv({ PI_SDLC_ARG_0: '--skill', PATH: '/bin' }).PI_SDLC_ARG_0 === undefined);

  // Per-agent models and per-provider queues (the reviewer server).
  {
    const cfg = loadModelConfig({ PI_SDLC_MODEL_MAP: JSON.stringify({
      tiers: { opus: 'ollama/big' },
      agents: { 'code-reviewer': 'ollama-reviewers/small', bad: 'a; rm' },
      parallel: { 'ollama-reviewers': 4, huge: 999, $c: 2 },
    }) });
    check('model config: tiers, agents and parallel are read; unsafe or out-of-range values dropped',
      cfg.tiers.opus === 'ollama/big' && cfg.agents['code-reviewer'] === 'ollama-reviewers/small' && !('bad' in cfg.agents) &&
      cfg.parallel['ollama-reviewers'] === 4 && !('huge' in cfg.parallel) && !('$c' in cfg.parallel), JSON.stringify(cfg));
    check('an agent\'s own model replaces its tier model',
      JSON.stringify(applyAgentModel(['--model', 'ollama/big', '--thinking', 'low'], 'sdlc-suite:code-reviewer', cfg.agents)) === JSON.stringify(['--model', 'ollama-reviewers/small', '--thinking', 'low']));
    check('an agent with no --model still gets its own model; other agents are untouched',
      applyAgentModel(['--thinking', 'low'], 'code-reviewer', cfg.agents)[1] === 'ollama-reviewers/small' &&
      JSON.stringify(applyAgentModel(['--model', 'ollama/big'], 'architect', cfg.agents)) === JSON.stringify(['--model', 'ollama/big']));
    check('a suffixed local provider (ollama-reviewers) is local; a cloud one is not',
      isLocalModelArgs(['--model', 'ollama-reviewers/small'], {}) && !isLocalModelArgs(['--model', 'anthropic/x'], {}) && !isLocalModelArgs(['--model', 'ollamax/x'], {}));
    // Four reviewer sessions run together while the main provider stays one at a time.
    const mapFile = path.join(dir, 'models-parallel.json');
    fs2.writeFileSync(mapFile, JSON.stringify({ tiers: {}, agents: { 'code-reviewer': 'ollama-reviewers/small' }, parallel: { 'ollama-reviewers': 4 } }));
    let live = 0; let peakSmall = 0; let peakMain = 0; let liveMain = 0;
    const fake = async ({ extraArgs }) => {
      const small = extraArgs.includes('ollama-reviewers/small');
      if (small) { live++; peakSmall = Math.max(peakSmall, live); } else { liveMain++; peakMain = Math.max(peakMain, liveMain); }
      await new Promise((r) => setTimeout(r, 40));
      if (small) live--; else liveMain--;
      return { exitCode: 0, stdout: 'ok', stderr: '' };
    };
    const env = { PI_SDLC_MODEL_MAP: mapFile, PI_HOME: dir };
    await Promise.all([
      ...[1, 2, 3, 4].map(() => spawnPi({ prompt: 'p', extraArgs: ['--model', 'ollama/big'], agent: 'code-reviewer', _once: fake, _env: env })),
      ...[1, 2].map(() => spawnPi({ prompt: 'p', extraArgs: ['--model', 'ollama/big'], agent: 'architect', _once: fake, _env: env })),
    ]);
    check('reviewer sessions share the reviewer server\'s 4 slots; the main server stays at 1',
      peakSmall === 4 && peakMain === 1, JSON.stringify({ peakSmall, peakMain }));
    // Scoped to one workflow: the same agent elsewhere keeps its tier model; a switch turns it all off.
    const scoped = loadModelConfig({ PI_SDLC_MODEL_MAP: JSON.stringify({ tiers: {},
      workflows: { 'independent-review': { agents: { 'code-reviewer': 'ollama-reviewers/small' } }, 'sdlc-feature': { enabled: false, agents: { 'code-reviewer': 'x/y' } } } }) });
    const pick = (wf, env = {}) => applyAgentModel(['--model', 'ollama/big'], 'code-reviewer', agentModelsFor(scoped, wf, env))[1];
    check('a workflow-scoped override applies in that workflow only',
      pick('independent-review') === 'ollama-reviewers/small' && pick('release-readiness') === 'ollama/big' && pick(null) === 'ollama/big');
    check('enabled:false and PI_SDLC_AGENT_MODELS=0 turn overrides off',
      pick('sdlc-feature') === 'ollama/big' && pick('independent-review', { PI_SDLC_AGENT_MODELS: '0' }) === 'ollama/big');
    const seenWf = [];
    const wfPath = path.join(wfDir, 'wfname.js');
    fs2.writeFileSync(wfPath, `export const meta = { name: 'independent-review', phases: [] }\nreturn await agent('review', { label: 'review:x' })\n`);
    await runWorkflow({ anchor: dir, scriptPath: wfPath, args: {}, suiteRoot: dir, agent: async ({ opts }) => { seenWf.push(opts.workflow); return 'ok'; } });
    check('runWorkflow tells each agent which workflow dispatched it', seenWf[0] === 'independent-review', JSON.stringify(seenWf));
  }

  // Bridge steps run in the host, with no model, and only under .claude/runs/.
  {
    const head = 'Mechanical bridge step of an sdlc-suite workflow. Do it.\n\n';
    check('isBridgeStep needs both the bridge label and the bridge prompt',
      isBridgeStep(head, { label: 'bridge:open' }) && !isBridgeStep(head, { label: 'review:security' }) && !isBridgeStep('Review this.', { label: 'bridge:open' }));
    check('bridgeTarget keeps a path inside .claude/runs', bridgeTarget(dir, '.claude/runs/r1/bridge/open-1.cjs') === path.join(dir, '.claude/runs/r1/bridge/open-1.cjs'));
    check('bridgeTarget refuses a path outside .claude/runs', bridgeTarget(dir, '.claude/runs/../../evil.cjs') === null && bridgeTarget(dir, '/tmp/evil.cjs') === null && bridgeTarget(dir, '.claude/runs') === null);
    const data = await runBridgeStep({ cwd: dir, prompt: `${head}--- BEGIN DATA .claude/runs/r1/x.data-0.hex ---\nabcdef\n--- END DATA .claude/runs/r1/x.data-0.hex ---` });
    check('a bridge DATA step writes its file and runs nothing', data.ok && fs2.readFileSync(path.join(dir, '.claude/runs/r1/x.data-0.hex'), 'utf8') === 'abcdef', JSON.stringify(data));
    const ran = await runBridgeStep({ cwd: dir, prompt: `${head}--- BEGIN .claude/runs/r1/s.cjs ---\nprocess.stdout.write(JSON.stringify({ cwd: process.cwd() }))\n--- END .claude/runs/r1/s.cjs ---` });
    check('a bridge script step runs under node in cwd and relays stdout', ran.ok && JSON.parse(ran.result).cwd === realpathSync(dir), JSON.stringify(ran));
    const bad = await runBridgeStep({ cwd: dir, prompt: `${head}--- BEGIN .claude/runs/r1/f.cjs ---\nprocess.stderr.write('boom'); process.exit(1)\n--- END .claude/runs/r1/f.cjs ---` });
    check('a failing bridge script returns ok=false with its stderr', bad.ok === false && /boom/.test(bad.error), JSON.stringify(bad));
    const out = await runBridgeStep({ cwd: dir, prompt: `${head}--- BEGIN ../evil.cjs ---\nprocess.stdout.write('{}')\n--- END ../evil.cjs ---` });
    check('a bridge script outside .claude/runs is refused and not written', out.ok === false && !fs2.existsSync(path.join(dir, '..', 'evil.cjs')), JSON.stringify(out));
    const slow = await runBridgeStep({ cwd: dir, timeoutMs: 300, prompt: `${head}--- BEGIN .claude/runs/r1/slow.cjs ---\nsetTimeout(() => {}, 60000)\n--- END .claude/runs/r1/slow.cjs ---` });
    check('a hung bridge script is killed at its timeout', slow.ok === false && /timed out/.test(slow.error), JSON.stringify(slow));
    // runWorkflow sends bridge steps to the host and everything else to the agent.
    const bwPath = path.join(wfDir, 'bridgewf.js');
    fs2.writeFileSync(bwPath, `export const meta = { name: 'bridgewf', phases: [] }
const b = await agent('Mechanical bridge step of an sdlc-suite workflow.\\n--- BEGIN .claude/runs/bw.cjs ---\\nprocess.stdout.write("{\\\\"hi\\\\":1}")\\n--- END .claude/runs/bw.cjs ---', { label: 'bridge:test' })
const a = await agent('review this', { label: 'review:x' })
return { b, a }
`);
    const seen = [];
    const bw = await runWorkflow({ anchor: dir, scriptPath: bwPath, args: {}, suiteRoot: dir,
      agent: async ({ opts }) => { seen.push(opts.label); return 'agent-answer'; } });
    check('runWorkflow runs a bridge step in the host and nothing else there',
      bw.ok && bw.result.b && bw.result.b.ok === true && bw.result.b.result === '{"hi":1}' && bw.result.a === 'agent-answer' && seen.join() === 'review:x',
      JSON.stringify({ bw, seen }));
  }

  fs2.rmSync(dir, { recursive: true, force: true });

  if (failures.length) {
    console.error(`\n${failures.length} selftest failure(s): ${failures.join(', ')}`);
    return 1;
  }
  console.log('\nall sdlc extension selftest checks passed');
  return 0;
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  const argv = process.argv.slice(2);
  if (argv.includes('--selftest')) {
    selftest().then((code) => process.exit(code)).catch((e) => { console.error(String(e && e.stack || e)); process.exit(1); });
  } else {
    console.error('usage: node .pi/extensions/sdlc/lib.js --selftest');
    process.exit(2);
  }
}
