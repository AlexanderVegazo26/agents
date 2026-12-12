# `.hermes/plugins/ptc/`: programmatic tool calling

Hand-maintained. The tree generator never writes or removes anything under
`.hermes/plugins/`.

**Code executes, the model reasons.** The model writes one short JavaScript
program. The program calls tools, loops, filters and aggregates. Only its
return value goes back to the model. A five-call workflow then costs one model
turn instead of five, and raw intermediate results never enter the context.

Hermes's built-in `execute_code` already does this in Python, but its
allowlist holds seven core tools (`web_search`, `read_file`, `terminal`, ...),
so it cannot reach this repo's plugin tools. `run_program` covers them.

## The three modes

| Mode | When | Model needed |
|---|---|---|
| **Script**: `run_program(action="run", name="weekly-status")` | A known, recurring workflow | Only to read the result |
| **Program**: `run_program(action="run", program=..., save_as=...)` | A new combination of read-only calls | Once, to write the program |
| **Agentic**: direct tool calls | Each result decides the next step, the task is ambiguous, or the step publishes, writes or pings people | Every step |

A program that worked can be saved with `save_as` plus a one-line
`description` into `$HERMES_HOME/ptc-programs/`, where it becomes a script.
Programs in `programs/` here are reviewed repo code. A session cannot
overwrite them.

## Security model

| Layer | What it does |
|---|---|
| `node --permission --disallow-code-generation-from-strings` | **The boundary.** The runner process cannot open files, sockets, child processes, workers or native addons, and cannot `eval`. `test_process_level_permissions_hold_even_after_an_escape` runs a script that imports `node:fs` directly with these flags and expects `ERR_ACCESS_DENIED`. |
| `node:vm` context with `codeGeneration.strings=false` | A clean global namespace: no `require`, `process`, `fetch` or timers. Only strings cross from the runner's realm into the program's, and errors and results are rebuilt inside the program realm. A runner-realm `Error` would hand the program the runner's `Function`, and with it `process`. Not a boundary on its own: the flags above carry the weight, and the tests check both layers. |
| `ptc_core.POLICY` (host side, Python) | Which tools a program may call, and with which actions. Read-only: `project_manager` without `post` or RAID writes, `intel` without collect, explore or promote, plus web and file reads. No tool may get `device` (that would reroute reads to the user's connected computer). The runner's output is untrusted, so this check runs in Python, and any malformed input is a refusal, never a crash. |
| Session grant | A program sees, and may call, only tools enabled for the calling session. Hermes passes `enabled_tools` only to `execute_code`, so the plugin falls back to the same source `execute_code` uses: the process's last resolved tool list. When neither is available, the plugin refuses the run. |
| `tools.calls.handle_function_call` | Every allowed call goes through Hermes's normal hooks, approvals and middleware, on the handler's own thread, so session identity and approval state (ContextVars) carry over. If it cannot be imported, the run is refused rather than sent to the bare registry. |
| Lifetime | No call outlives `run_program`. The program is killed on Hermes's `/stop` (interrupt flag polled) and at its timeout, which is capped at 400 s, under Hermes's 420 s sequential tool deadline. |
| Limits | 40 calls, 180 s wall clock by default (up to 400), 5 s per synchronous slice, 192 MB heap, 30 KB program, 40 KB result, 40 log lines. |

Calls are dispatched **one at a time, inline on the handler thread**. Measured on 2026-12-11: three
concurrent calls each tripped a different single-flight `pre_tool_call` hook
and were refused, fail-closed. Hermes's `execute_code` is serial for the same
reason. `parallel()` still keeps order and isolates failures. The saving is
model turns, not wall-clock time.

## Measured

Live, 2026-12-11, real ClickUp data through the real Hermes registry and
hooks, `project_manager` in dry-run mode:

| | Direct calls | `weekly-status` (full text) | `weekly-status` (`include_text: false`) |
|---|---|---|---|
| Model turns to gather the data | 5 | 1 | 1 |
| Tool output entering the context | 10,102 B | 9,136 B | 332 B |

With full text the byte saving is small, about 10 %, because the program
keeps each section's text for the model to read. The real saving is the four
turns that never happen. Every turn re-sends the whole conversation, so on a
long session they cost far more than the tool output itself. In headline mode
the context cost drops by 97 %.

## Install

```bash
ln -s "$PWD/.hermes/plugins/ptc" ~/.hermes/plugins/ptc   # or: python live-install/install.py
hermes plugins enable ptc
```

Needs node 25 or later: `--permission` restricts the network only from node 25. On node 22 and 24 it leaves sockets open, so the tool reports itself unavailable there. Measured on node 26.

## Test

```bash
python3 -m unittest .hermes/plugins/ptc/test_ptc.py   # also run by scripts/test-agent
```
