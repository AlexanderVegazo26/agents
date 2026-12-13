// ptc runner: executes ONE model-written program and bridges its tool calls to the Python host.
//
// Started by ptc_core.py as
//     node --permission --disallow-code-generation-from-strings --max-old-space-size=N runner.mjs
// so the process itself cannot open files, spawn processes, open sockets, start workers or eval
// strings. That flag set is the security boundary; node:vm below only gives the program a clean
// global namespace (vm is not a sandbox on its own, see the Node docs).
//
// Protocol: newline-delimited JSON. stdin line 1 is {program, args, tools}; after that stdin
// carries {id, ok, result|error} answers. stdout carries {t:"call", id, name, args},
// {t:"log", msg} and finally {t:"done", ok, result|error}. The host treats every stdout line as
// untrusted: policy, limits and the session's tool grant are enforced in Python, not here.

import vm from 'node:vm';
import readline from 'node:readline';

const out = (obj) => process.stdout.write(JSON.stringify(obj) + '\n');
const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
const pending = new Map();
let nextId = 1;
let init = null;
let logLines = 0;
const MAX_LOG_LINES = 40; // the host keeps no more than this; stop sending past it

// A program may start a call and never await it; if that call is refused, the rejection must not
// crash the runner (node's default is to throw). It stays visible as a log line.
process.on('unhandledRejection', (reason) => {
  if (logLines++ < MAX_LOG_LINES) out({ t: 'log', msg: `unawaited call failed: ${String(reason).slice(0, 300)}` });
});

function callTool(name, args) {
  if (typeof name !== 'string') throw new TypeError('tool name must be a string');
  const id = nextId++;
  out({ t: 'call', id, name, args: args ?? {} });
  return new Promise((resolve, reject) => pending.set(id, { resolve, reject }));
}

function finish(ok, payload) {
  const msg = ok ? { t: 'done', ok: true, result: payload === undefined ? null : payload }
                 : { t: 'done', ok: false, error: errorText(payload) };
  rl.close();
  // Exit only once the done line is flushed: a large result is written asynchronously, and exiting
  // earlier truncates it (the host then sees no result at all).
  process.stdout.write(JSON.stringify(msg) + '\n', () => process.exit(0));
}

function errorText(e) {
  try { return String(e && typeof e === 'object' && 'message' in e ? e.message : e).slice(0, 2000); }
  catch { return 'program failed'; }
}

async function run({ program, args, tools }) {
  // Only strings cross from this realm into the program's, in both directions of success and
  // failure. A runner-realm object (an Error, a parsed result) would hand the program this realm's
  // Function and Object.prototype; the bootstrap rebuilds errors and results in the program realm.
  const bridge = {
    call: (name, a) => {
      try {
        return callTool(name, a === undefined ? {} : JSON.parse(JSON.stringify(a)))
          .then((r) => JSON.stringify(r), (e) => Promise.reject(errorText(e)));
      } catch (e) {
        return Promise.reject(errorText(e));
      }
    },
    log: (m) => { if (logLines++ < MAX_LOG_LINES) out({ t: 'log', msg: String(m).slice(0, 2000) }); },
  };
  const context = vm.createContext(Object.create(null), {
    codeGeneration: { strings: false, wasm: false },
  });
  const bootstrap = `(function (bridge, toolNames, argsJson) {
    'use strict';
    const call = async (name, a) => {
      let text;
      try { text = await bridge.call(name, a); } catch (e) { throw new Error(String(e)); }
      return JSON.parse(text);
    };
    const tools = Object.freeze(Object.fromEntries(toolNames.map((n) => [n, (a) => call(n, a)])));
    const log = (...m) => bridge.log(m.map((x) => typeof x === 'string' ? x : JSON.stringify(x)).join(' '));
    // parallel(thunks, {limit}) runs async thunks with a concurrency cap and keeps input order;
    // a thunk that throws yields {error} in its slot instead of failing the whole batch.
    async function parallel(thunks, opts) {
      const limit = Math.max(1, Math.min(8, (opts && opts.limit) || 4));
      const results = new Array(thunks.length);
      let i = 0;
      async function worker() {
        while (i < thunks.length) {
          const k = i++;
          try { results[k] = await thunks[k](); } catch (e) { results[k] = { error: String(e && e.message || e) }; }
        }
      }
      await Promise.all(Array.from({ length: Math.min(limit, thunks.length) }, worker));
      return results;
    }
    Object.defineProperties(globalThis, {
      tools: { value: tools }, call: { value: call }, log: { value: log },
      parallel: { value: parallel }, args: { value: argsJson === null ? undefined : JSON.parse(argsJson) },
      console: { value: Object.freeze({ log, info: log, warn: log, error: log }) },
    });
  })`;
  vm.runInContext(bootstrap, context)(bridge, tools, args === undefined ? null : JSON.stringify(args));
  const script = new vm.Script(`(async () => {\n${program}\n})()`, { filename: 'program.js', lineOffset: -1 });
  const value = await script.runInContext(context, { timeout: 5000 }); // sync CPU slice; host owns wall clock
  // Round-trip through JSON inside the program's realm semantics: functions/undefined drop out.
  return value === undefined ? null : JSON.parse(JSON.stringify(value));
}

rl.on('line', (line) => {
  let msg;
  try { msg = JSON.parse(line); } catch { return; }
  if (init === null) {
    init = msg;
    run(msg).then((v) => finish(true, v), (e) => finish(false, e));
    return;
  }
  const p = pending.get(msg.id);
  if (!p) return;
  pending.delete(msg.id);
  if (msg.ok) p.resolve(msg.result);
  else p.reject(String(msg.error)); // a string, never a runner-realm Error
});
