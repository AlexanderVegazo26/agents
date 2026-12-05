"""Per-agent readers. Each turns one agent's native history into the same two items:

  ("bash", dict(uid, session, turn, ts, cwd, command, ok))   a finished shell command
  ("call", dict(uid, session, ts, tool))                     any other tool call (name only)

Readers only ever open the agent's files for reading. Commands that never ran, were
interrupted, run in the background or have an unknown outcome are not yielded.
"""
from __future__ import annotations

import calendar
import json
import os
import re
import shlex
import sqlite3
import time
from pathlib import Path

CC_FAILED = re.compile(r"\A(?:Exit code: (?!0\b)-?\d+|Signal: |Command timed out)|\nCommand timed out after \d+ms[^\n]*\s*\Z")
NOT_RUN = re.compile(r"doesn't want to proceed|Permission .{0,40}denied|Request interrupted|User (denied|rejected)|denied by (the )?user|Command aborted")
CD_SEGMENT = re.compile(r"^\s*cd(?:\s+(\"[^\"$`]*\"|'[^']*'|[^\s'\"$`<>|()]+))?\s*(?:\d?>\s*/dev/null\s*)?$")


def follow_cd(command: str, cwd: str, home: str | None = None) -> str:
    """Where a persistent shell is after `command`. "" means it can no longer be known."""
    home = home or str(Path.home())
    text = re.sub(r"<<-?\s*(['\"]?)(\w+)\1([^\n]*)\n.*?\n\s*\2\b", r"\3", command, flags=re.S)
    if "(cd " in text:
        text = re.sub(r"\([^()]*\)", "", text)          # a subshell's cd does not persist
    for seg in re.split(r"&&|;|\n", text):
        if not re.match(r"\s*(cd|pushd|popd)\b", seg):
            continue
        m = CD_SEGMENT.match(seg)
        if not m:
            return ""
        target = (m.group(1) or "~").strip("\"'")
        if target == "-":
            return ""
        if target == "~" or target.startswith("~/"):
            target = home + target[1:]
        if not target.startswith("/") and not cwd:
            return ""
        cwd = os.path.normpath(os.path.join(cwd or "/", target))
    return cwd


def iso(value: str) -> float:
    try:
        return float(calendar.timegm(time.strptime(value[:19], "%Y-%m-%dT%H:%M:%S")))
    except (ValueError, TypeError):
        return 0.0


def jsonl(path: Path):
    with path.open(errors="ignore") as f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict):
                yield d


def blocks(message) -> list:
    content = message.get("content") if isinstance(message, dict) else None
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content or [] if isinstance(b, dict))


def command_of(inp: dict) -> str:
    command = inp.get("command") or ""
    if command and isinstance(inp.get("args"), list):
        command += " " + shlex.join(map(str, inp["args"]))
    return command


# ------------------------------------------------------------- readers

def read_claude(path: Path):
    calls, turn = {}, ""
    for d in jsonl(path):
        turn = d.get("promptId") or turn
        for b in blocks(d.get("message")):
            if b.get("type") == "tool_use":
                session = d.get("sessionId", path.stem)
                if b.get("name") == "Bash":
                    calls[b["id"]] = (b.get("input") or {}, dict(uid=b["id"], session=session, turn=turn,
                                      ts=iso(d.get("timestamp")), cwd=d.get("cwd", "")))
                else:
                    yield "call", dict(uid=b["id"], session=session, ts=iso(d.get("timestamp")), tool=b.get("name", "?"))
            elif b.get("type") == "tool_result" and b.get("tool_use_id") in calls:
                inp, ev = calls.pop(b["tool_use_id"])
                head = json.dumps(b.get("content"))[:600]
                if not inp.get("run_in_background") and not NOT_RUN.search(head):
                    yield "bash", {**ev, "command": inp.get("command", ""), "ok": not b.get("is_error")}


def read_commandcode(path: Path):
    if path.name.endswith(".checkpoints.jsonl"):
        return
    session, cwd, turn, calls = path.stem, "", 0, {}
    for d in jsonl(path):
        if d.get("type") == "session":
            session, cwd = d.get("id", session), d.get("cwd", "")
            continue
        msg = d.get("message") or {}
        parts = blocks(msg)
        if isinstance(msg, dict) and msg.get("role") == "user" and not any(b.get("type") == "tool_result" for b in parts):
            turn += 1
        for b in parts:
            if b.get("type") == "tool_use":
                if b.get("name") in ("shell_command", "bash"):
                    calls[b["id"]] = (b.get("input") or {}, iso(d.get("timestamp")), turn)
                else:
                    yield "call", dict(uid=b["id"], session=session, ts=iso(d.get("timestamp")), tool=b.get("name", "?"))
            elif b.get("type") == "tool_result" and b.get("tool_use_id") in calls:
                inp, ts, t = calls.pop(b["tool_use_id"])
                out = text_of(b.get("content"))
                if inp.get("run_in_background") or NOT_RUN.search(out[:600]):
                    continue
                out = re.sub(r"\A<repair_note>.*?</repair_note>\s*", "", out, flags=re.S)
                ok = not (b.get("is_error") or CC_FAILED.search(out))
                command = command_of(inp)
                here = inp.get("cwd") or inp.get("directory") or cwd
                yield "bash", dict(uid=b["tool_use_id"], session=session, turn=f"t{t}", ts=ts, cwd=here,
                                   command=command, ok=ok)
                if ok and "[cwd change to" not in out and not (inp.get("cwd") or inp.get("directory")):
                    cwd = follow_cd(command, cwd)


def read_pi(path: Path):
    session, cwd, turn, calls = path.stem, "", "", {}
    for d in jsonl(path):
        if d.get("type") == "session":
            session, cwd = d.get("id", session), d.get("cwd", "")
        msg = d.get("message") or {}
        if not isinstance(msg, dict):
            continue
        if msg.get("role") == "user":
            turn = d.get("id", turn)
        for b in blocks(msg) if msg.get("role") == "assistant" else []:
            if b.get("type") == "toolCall":
                if b.get("name") == "bash":
                    calls[b["id"]] = (b.get("arguments") or {}, iso(d.get("timestamp")))
                else:
                    yield "call", dict(uid=f"pi:{session}:{b['id']}", session=session,
                                       ts=iso(d.get("timestamp")), tool=b.get("name", "?"))
        if msg.get("role") == "toolResult" and msg.get("toolCallId") in calls:
            inp, ts = calls.pop(msg["toolCallId"])
            if not NOT_RUN.search(text_of(msg.get("content"))[-300:]):
                yield "bash", dict(uid=f"pi:{session}:{msg['toolCallId']}", session=session, turn=turn, ts=ts,
                                   cwd=cwd, command=command_of(inp), ok=not msg.get("isError"))


def read_kimi(path: Path):
    # .../sessions/<workspace>/<session>/agents/<agent>/wire.jsonl
    session_dir, agent = path.parents[2], path.parent.name
    session, cwd, calls = session_dir.name, "", {}
    index = path.parents[5] / "session_index.jsonl"
    if index.exists():
        cwd = next((d.get("workDir", "") for d in jsonl(index) if d.get("sessionId") == session), "")
    for d in jsonl(path):
        e = d.get("event") if isinstance(d.get("event"), dict) else d
        stamp = d.get("time") or 0
        ts = stamp / 1000 if isinstance(stamp, (int, float)) else iso(stamp)
        uid = f"kimi:{session}:{agent}:{e.get('toolCallId')}"
        if e.get("type") == "tool.call":
            if e.get("name") == "Bash":
                calls[e["toolCallId"]] = (e.get("args") or {}, ts, f"{agent}:{e.get('turnId')}")
            else:
                yield "call", dict(uid=uid, session=session, ts=ts, tool=e.get("name", "?"))
        elif e.get("type") == "tool.result" and e.get("toolCallId") in calls:
            inp, started, turn = calls.pop(e["toolCallId"])
            result = e.get("result") or {}
            if inp.get("run_in_background") or NOT_RUN.search(str(result.get("output", ""))[:600]):
                continue
            yield "bash", dict(uid=uid, session=session, turn=turn, ts=started or path.stat().st_mtime,
                               cwd=inp.get("cwd") or cwd, command=command_of(inp), ok=not result.get("isError"))


def read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=10)


def read_hermes(path: Path):
    con = read_only(path)
    try:
        homes = dict(con.execute("SELECT id, cwd FROM sessions"))
        calls, turns, here = {}, {}, {}
        for session, role, content, call_id, tool_calls, ts in con.execute(
                "SELECT session_id, role, content, tool_call_id, tool_calls, timestamp FROM messages "
                "ORDER BY session_id, timestamp, id"):
            if role == "user":
                turns[session] = turns.get(session, 0) + 1
            try:
                requested = json.loads(tool_calls) if tool_calls else []
            except ValueError:
                requested = []
            for c in requested or []:
                fn, cid = c.get("function") or {}, c.get("call_id") or c.get("id")
                if fn.get("name") == "terminal":
                    try:
                        calls[(session, cid)] = (json.loads(fn.get("arguments") or "{}"), ts)
                    except ValueError:
                        pass
                else:
                    yield "call", dict(uid=f"hermes:{session}:{cid}", session=session, ts=ts, tool=fn.get("name", "?"))
            if role == "tool" and (session, call_id) in calls:
                inp, started = calls.pop((session, call_id))
                try:
                    out = json.loads(content)
                    code = out["exit_code"]
                except (ValueError, TypeError, KeyError):
                    continue
                if inp.get("background") or out.get("status") in ("blocked", "pending_approval", "approval_required") or code == -1:
                    continue
                cwd = inp.get("workdir") or here.get(session) or homes.get(session) or ""
                if out.get("cwd") and not inp.get("workdir"):
                    here[session] = out["cwd"]          # reported after the command ran
                yield "bash", dict(uid=f"hermes:{session}:{call_id}", session=session, turn=f"t{turns.get(session, 0)}",
                                   ts=started, cwd=cwd, command=command_of(inp),
                                   ok=code == 0 and not out.get("error"))
    finally:
        con.close()


def read_opencode(path: Path):
    con = read_only(path)
    try:
        homes = dict(con.execute("SELECT id, directory FROM session_v2"))
        turns = {}
        for mid, session, kind, created, data in con.execute(
                "SELECT id, session_id, type, time_created, data FROM session_message ORDER BY session_id, seq"):
            if kind == "user":
                turns[session] = mid
            if kind != "assistant":
                continue
            try:
                parts = blocks(json.loads(data))
            except ValueError:
                continue
            for b in parts:
                if b.get("type") != "tool":
                    continue
                uid = f"opencode:{session}:{b.get('id')}"
                state = b.get("state") or {}
                if b.get("name") != "shell":
                    yield "call", dict(uid=uid, session=session, ts=created / 1000, tool=b.get("name", "?"))
                    continue
                meta, inp = state.get("metadata") or {}, state.get("input") or {}
                code = meta.get("exit", meta.get("exitCode"))
                if state.get("status") == "error":
                    ok = False
                elif state.get("status") == "completed" and isinstance(code, int):
                    ok = code == 0
                else:
                    continue                            # outcome unknown
                yield "bash", dict(uid=uid, session=session, turn=turns.get(session, ""), ts=created / 1000,
                                   cwd=inp.get("workdir") or homes.get(session, ""), command=command_of(inp), ok=ok)
    finally:
        con.close()


# name -> (reader, history root relative to $HOME, glob; None = the root is one database)
AGENTS = {
    "claude": (read_claude, ".claude/projects", "**/*.jsonl"),
    "commandcode": (read_commandcode, ".commandcode/projects", "**/*.jsonl"),
    "pi": (read_pi, ".pi/agent/sessions", "**/*.jsonl"),
    "kimi": (read_kimi, ".kimi-code/sessions", "*/*/agents/*/wire.jsonl"),
    "hermes": (read_hermes, ".hermes/state.db", None),
    "opencode": (read_opencode, ".local/share/opencode/opencode.db", None),
}


def sources(agent: str):
    """Yield (path, signature). The signature changes whenever there may be new history."""
    _, root, pattern = AGENTS[agent]
    root = Path.home() / root
    for path in sorted(root.glob(pattern)) if pattern else [root]:
        sig = []
        for p in [path] if pattern else [path, path.with_name(path.name + "-wal")]:
            try:
                st = p.stat()
                sig.append(f"{st.st_mtime_ns}:{st.st_size}")
            except FileNotFoundError:
                pass
        if sig:
            yield path, "|".join(sig)
