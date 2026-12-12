"""ptc_core: programmatic tool calling for Hermes, without Hermes.

A model writes one JavaScript program; runner.mjs executes it in a locked-down node process; every
`tools.<name>(args)` the program makes comes back here, is checked against POLICY and the session's
tool grant, and is dispatched by the caller-supplied `dispatch(name, args) -> str`. Only the program's
return value goes back to the model, so N intermediate tool results cost no model round trips and no
context.

This module imports nothing from Hermes so the tests can drive it with a fake dispatcher.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional

HERE = Path(__file__).resolve().parent
RUNNER = HERE / "runner.mjs"
REPO_PROGRAMS = HERE / "programs"
NAME_RX = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")

DEFAULT_TIMEOUT = 180          # wall clock for the whole program, seconds
DEFAULT_MAX_CALLS = 40         # tool calls per program
MAX_RESULT_BYTES = 40_000      # what the model gets back
MAX_PROGRAM_BYTES = 30_000
MAX_LOG_LINES = 40
CALL_WORKERS = 4               # host-side concurrency for parallel() when the dispatcher is thread-safe
NODE_HEAP_MB = 192

# Which tools a program may call, and with what. Read-only by construction: anything that publishes,
# pings people, writes the RAID log, spends credits or starts background work stays a direct tool
# call the model makes in the open, where the session's own checks and the person can see it.
#   field/allow  -> args[field] must be one of allow
#   forbid_true  -> these args must be absent or false
POLICY: dict[str, dict] = {
    "project_manager": {
        "field": "action",
        "allow": {"report", "stale", "followups", "health", "standup_summary", "status", "healthcheck",
                  "mappings", "risk_list", "risk_review", "decision_list"},
        "forbid_true": ("post",),
    },
    "intel": {"field": "action", "allow": {"status", "brief", "report", "search", "latest", "show"}},
    "web_search": {},
    "web_extract": {},
    "read_file": {},
    "search_files": {},
}


class PolicyError(Exception):
    pass


# Args no program may set on any tool. `device` reroutes read_file/search_files to the user's
# connected computer under authorization callbacks a program's call does not carry.
FORBIDDEN_ARGS = frozenset({"device"})


def check_call(name, args, enabled_tools: Optional[list[str]] = None) -> None:
    """Raise PolicyError unless a program may make this call. Every input is untrusted (it comes off
    the runner's stdout), so a wrong type is a refusal, never a TypeError."""
    if not isinstance(name, str) or name not in POLICY:
        raise PolicyError(f"tool '{str(name)[:60]}' is not callable from a program "
                          f"(allowed: {', '.join(sorted(POLICY))})")
    rule = POLICY[name]
    if enabled_tools is not None and name not in enabled_tools:
        raise PolicyError(f"tool '{name}' is not enabled in this session")
    if not isinstance(args, dict):
        raise PolicyError("tool args must be an object")
    if bad := FORBIDDEN_ARGS & set(args):
        raise PolicyError(f"{name}: {', '.join(sorted(bad))} is not allowed inside a program")
    field = rule.get("field")
    if field and (not isinstance(args.get(field), str) or args[field] not in rule["allow"]):
        raise PolicyError(f"{name}: {field} must be one of {', '.join(sorted(rule['allow']))} inside a program")
    for k in rule.get("forbid_true", ()):
        if args.get(k):
            raise PolicyError(f"{name}: {k}=true is not allowed inside a program; make that call directly")


def user_programs_dir() -> Path:
    home = Path(os.environ.get("HERMES_HOME", str(Path.home() / ".hermes")))
    return home / "ptc-programs"


def _program_path(name: str) -> Optional[Path]:
    if not NAME_RX.match(name or ""):
        return None
    for d in (REPO_PROGRAMS, user_programs_dir()):
        p = d / f"{name}.js"
        if p.is_file():
            return p
    return None


def describe(path: Path) -> str:
    first = path.read_text(encoding="utf-8").split("\n", 1)[0]
    return first[len("// ptc:"):].strip() if first.startswith("// ptc:") else ""


def list_programs() -> list[dict]:
    seen, out = set(), []
    for origin, d in (("repo", REPO_PROGRAMS), ("user", user_programs_dir())):
        for p in sorted(d.glob("*.js")) if d.is_dir() else []:
            if p.stem in seen or not NAME_RX.match(p.stem):
                continue
            seen.add(p.stem)
            out.append({"name": p.stem, "origin": origin, "description": describe(p)})
    return out


def load_program(name: str) -> str:
    p = _program_path(name)
    if p is None:
        raise ValueError(f"no saved program '{name}'; list shows what exists")
    return p.read_text(encoding="utf-8")


def save_program(name: str, description: str, source: str) -> Path:
    """Persist a program that just ran clean, under the user's Hermes home. Repo programs are
    reviewed code and are never overwritten from a session."""
    if not NAME_RX.match(name or ""):
        raise ValueError("save_as must be lowercase letters, digits and dashes, at most 48 characters")
    if (REPO_PROGRAMS / f"{name}.js").exists():
        raise ValueError(f"'{name}' is a repo program; pick another name")
    desc = " ".join((description or "").split())[:200]
    if not desc:
        raise ValueError("saving needs a one-line description")
    d = user_programs_dir()
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{name}.js"
    tmp = path.with_suffix(".js.tmp")
    tmp.write_text(f"// ptc: {desc}\n{source.rstrip()}\n", encoding="utf-8", newline="\n")
    os.replace(tmp, path)
    return path


MIN_NODE_MAJOR = 25  # --permission restricts sockets only from node 25 (on 22/24 it leaves network open)


def node_bin() -> Optional[str]:
    """A node whose permission model also covers the network, or None (the tool is then unavailable)."""
    node = shutil.which("node") or next((p for p in ("/usr/local/bin/node", "/usr/bin/node") if Path(p).exists()), None)
    if not node:
        return None
    try:
        out = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=10).stdout
        major = int(out.strip().lstrip("v").split(".")[0])
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return node if major >= MIN_NODE_MAJOR else None


def node_argv(node: str, script: Path = RUNNER) -> list[str]:
    """The flags ARE the sandbox: no fs, child processes, sockets, workers, addons or eval."""
    return [node, "--permission", "--disallow-code-generation-from-strings",
            f"--max-old-space-size={NODE_HEAP_MB}", str(script)]


def _parse(result):
    if isinstance(result, (dict, list)):
        return result
    try:
        return json.loads(result)
    except (TypeError, ValueError):
        return result


def run_program(source: str, *, dispatch: Callable[[str, dict], object], args=None,
                enabled_tools: Optional[list[str]] = None, timeout: float = DEFAULT_TIMEOUT,
                max_calls: int = DEFAULT_MAX_CALLS, concurrency: int = CALL_WORKERS,
                interrupted: Optional[Callable[[], bool]] = None) -> dict:
    """Run one program; returns {success, result|error, logs, stats}.

    concurrency=1 dispatches every call inline on the calling thread, so the dispatcher sees the
    caller's ContextVars (Hermes keeps session identity and approval state there) and no call can
    outlive this function. >1 uses a pool and still waits for every in-flight call before returning.
    `interrupted()` is polled; when it turns true the program is killed."""
    node = node_bin()
    if not node:
        return {"success": False, "error": f"node {MIN_NODE_MAJOR} or later is not installed"}
    if len(source.encode()) > MAX_PROGRAM_BYTES:
        return {"success": False, "error": f"program is over {MAX_PROGRAM_BYTES} bytes"}
    tool_names = sorted(n for n in POLICY if enabled_tools is None or n in enabled_tools)
    started = time.monotonic()
    proc = subprocess.Popen(node_argv(node), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1, cwd=str(HERE),
                            env={"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8"})
    write_lock = threading.Lock()
    stats = {"tool_calls": 0, "refused": 0, "bytes_from_tools": 0, "by_tool": {}}
    logs: list[str] = []
    done: dict = {}
    killed = {"why": ""}
    stop = threading.Event()

    def kill(why: str) -> None:
        if not killed["why"]:
            killed["why"] = why
        proc.kill()

    def watch() -> None:
        deadline = started + timeout
        while not stop.wait(0.25):
            if time.monotonic() >= deadline:
                return kill(f"program timed out after {timeout:.0f}s")
            if interrupted is not None:
                try:
                    if interrupted():
                        return kill("program interrupted")
                except Exception:
                    pass

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()

    def answer(msg: dict) -> None:
        # ensure_ascii: a lone surrogate in a tool result must not make the write fail silently.
        line = json.dumps(msg, ensure_ascii=True, default=str) + "\n"
        with write_lock:
            try:
                proc.stdin.write(line)
                proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                pass  # the runner already ended or was killed

    def serve(call_id, name, call_args) -> None:
        # Whatever happens, the program gets an answer: an unanswered call would hang it to the timeout.
        try:
            raw = dispatch(name, call_args)
            text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=True, default=str)
            with write_lock:
                stats["bytes_from_tools"] += len(text.encode("utf-8", "backslashreplace"))
            reply = {"id": call_id, "ok": True, "result": _parse(text)}
        except Exception as e:  # a dispatcher failure is the program's error to handle, not ours
            reply = {"id": call_id, "ok": False, "error": f"{name} failed: {type(e).__name__}: {e}"[:2000]}
        answer(reply)

    pool = ThreadPoolExecutor(max_workers=concurrency) if concurrency > 1 else None
    futures = []
    try:
        answer({"program": source, "args": args, "tools": tool_names})
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            kind = msg.get("t")
            if kind == "log":
                if len(logs) < MAX_LOG_LINES:
                    logs.append(str(msg.get("msg", ""))[:500])
            elif kind == "call":
                call_id, name, call_args = msg.get("id"), msg.get("name"), msg.get("args")
                try:
                    if stats["tool_calls"] >= max_calls:
                        raise PolicyError(f"tool call budget of {max_calls} is spent")
                    check_call(name, call_args, enabled_tools)
                except PolicyError as e:
                    stats["refused"] += 1
                    answer({"id": call_id, "ok": False, "error": str(e)})
                    continue
                stats["tool_calls"] += 1
                stats["by_tool"][name] = stats["by_tool"].get(name, 0) + 1
                if pool is None:
                    serve(call_id, name, call_args)
                else:
                    futures.append(pool.submit(serve, call_id, name, call_args))
            elif kind == "done":
                done = msg
                break
    finally:
        stop.set()
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=True)  # no call outlives run_program
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        stderr = (proc.stderr.read() or "").strip()
        proc.stdout.close()
        proc.stderr.close()
    stats["duration_ms"] = int((time.monotonic() - started) * 1000)
    if not done:
        if killed["why"]:
            why = killed["why"]
        elif proc.returncode in (-9, 137):
            why = "program was killed (out of memory?)"
        else:
            why = "program ended without a result"
        return {"success": False, "error": f"{why}{': ' + stderr[:600] if stderr else ''}", "logs": logs, "stats": stats}
    if not done.get("ok"):
        return {"success": False, "error": str(done.get("error"))[:2000], "logs": logs, "stats": stats}
    result = done.get("result")
    text = json.dumps(result, ensure_ascii=False)
    stats["bytes_returned"] = len(text.encode("utf-8", "backslashreplace"))
    if stats["bytes_returned"] > MAX_RESULT_BYTES:
        return {"success": False, "logs": logs, "stats": stats,
                "error": f"result is {stats['bytes_returned']} bytes, over {MAX_RESULT_BYTES}: aggregate or "
                         f"filter inside the program and return only what the answer needs"}
    return {"success": True, "result": result, "logs": logs, "stats": stats}
