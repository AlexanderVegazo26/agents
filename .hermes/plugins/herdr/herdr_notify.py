#!/usr/bin/env python3
"""herdr_notify: tell the owner when agents launched through the herdr plugin have finished.

    herdr_notify.py watch --label NAME --agents a,b,c     agents launched one by one
    herdr_notify.py watch --label NAME --team TEAM        a herdr-team (dependent roles start later)

Started detached by the plugin's `launch` (systemd-run --user), so it costs no model tokens and survives
Hermes restarting. It polls the same CLIs the plugin uses and sends one Telegram message through the
existing ~/.hermes/scripts/tg_send.py (the mechanism intel uses). stdlib only; never reads a prompt.

An agent counts as finished when its board entry is `done` or `gone`, or when Herdr has shown it `idle` or
`done` for three polls in a row (a Claude Code agent that ended its turn without `herdr-board done`).
`blocked` for two polls sends a "needs you" message at once. After 24 h it sends a "still running" note.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

POLL = 20
DEADLINE = 24 * 3600
IDLE_POLLS = 3
BLOCKED_POLLS = 2
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def run(argv: list[str], timeout: int = 30) -> tuple[int, str]:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, errors="replace")
        return r.returncode, r.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""


def herdr_states() -> dict[str, str] | None:
    rc, out = run(["herdr-run", "status"])
    if rc != 0:
        return None
    states = {}
    for line in out.splitlines()[1:]:
        parts = line.split(None, 5)
        if len(parts) >= 5:
            states[parts[0]] = parts[1]
    return states


def board_states() -> dict[str, tuple[str, str]]:
    """{agent: (status, summary)} from `herdr-board list --all`."""
    rc, out = run(["herdr-board", "list", "--all"])
    res = {}
    if rc != 0:
        return res
    for line in out.splitlines():
        m = re.match(r"^- (\S+)(?: \[[^\]]*\])? \(([^,)]*), (active|done|gone)\b(.*)$", line)
        if m:
            summ = re.match(r": (.*), \d+(?:h\d\dm|m|s)\): ", m.group(4))
            res[m.group(1)] = (m.group(3), summ.group(1) if summ else "")
    return res


def parse_team(text: str) -> tuple[str, list[dict]]:
    head = re.match(r"^team \S+ .*: (\w+)\s*$", text.splitlines()[0]) if text.strip() else None
    members = []
    for line in text.splitlines():
        m = re.match(r"^- (\S+)\s+(\S+)\s+(\S+)\s+board:(\S+)(.*)$", line)
        if m:
            summ = re.search(r"\s+- (.*)$", m.group(5))
            members.append({"name": m.group(1), "kind": m.group(2), "state": m.group(3), "board": m.group(4),
                            "summary": summ.group(1) if summ else ""})
    return (head.group(1) if head else "?"), members


def clean(text: str, cap: int) -> str:
    text = ANSI.sub("", text)
    text = "".join(c for c in text if c == "\n" or ord(c) >= 32)
    return text[:cap]


def send(text: str) -> bool:
    tg = Path(os.environ.get("HERDR_TG_SEND") or Path.home() / ".hermes" / "scripts" / "tg_send.py")  # env: tests
    if not tg.is_file():
        print("herdr_notify: tg_send.py missing, cannot message the owner", file=sys.stderr)
        return False
    rc, _ = run([sys.executable, str(tg), "message", "Herdr: " + clean(text, 900)], timeout=45)
    if rc != 0:
        print(f"herdr_notify: tg_send.py exited {rc}", file=sys.stderr)
    return rc == 0


def watch_agents(label: str, agents: list[str], sleep=time.sleep, now=time.time, poll: int = POLL,
                 deadline: float = DEADLINE) -> int:
    t0 = now()
    idle = {a: 0 for a in agents}
    blocked = {a: 0 for a in agents}
    final: dict[str, str] = {}
    warned: set[str] = set()
    while now() - t0 < deadline:
        board, states = board_states(), herdr_states()
        for a in agents:
            if a in final:
                continue
            b, summ = board.get(a, (None, ""))
            if b in ("done", "gone"):
                final[a] = f"{b}" + (f": {summ}" if summ else "")
                continue
            st = (states or {}).get(a)
            if states is not None and st is None and b is not None:
                final[a] = "gone (no longer in Herdr)"
                continue
            idle[a] = idle[a] + 1 if st in ("idle", "done") else 0
            blocked[a] = blocked[a] + 1 if st == "blocked" else 0
            if idle[a] >= IDLE_POLLS:
                final[a] = "finished its turn (did not mark itself done)"
            elif blocked[a] >= BLOCKED_POLLS and a not in warned:
                warned.add(a)
                send(f"{label}: {a} is blocked and waiting for you (read it with the herdr tool, read action).")
        if len(final) == len(agents):
            send(f"{label} finished.\n" + "\n".join(f"- {a}: {final[a]}" for a in agents))
            return 0
        sleep(poll)
    send(f"{label}: still running after {int(deadline // 3600)} h: {', '.join(a for a in agents if a not in final)}")
    return 1


def watch_team(label: str, team: str, sleep=time.sleep, now=time.time, poll: int = POLL, deadline: float = DEADLINE) -> int:
    t0 = now()
    while now() - t0 < deadline:
        rc, out = run(["herdr-team", "status", team])
        if rc == 0 and out.strip():
            status, members = parse_team(out)
            if status == "stopped":
                return 0
            pending = [m for m in members if m["state"] == "pending"]
            active = [m for m in members if m["board"] == "active"]
            if members and not pending and not active:
                send(f"team {label} finished ({status}).\n" + "\n".join(
                    f"- {m['name']} ({m['kind']}): {m['board']}" + (f": {m['summary']}" if m["summary"] else "")
                    + ("" if m["state"] == "started" else f" [{m['state']}]") for m in members))
                return 0
        sleep(poll)
    send(f"team {label}: still running after {int(deadline // 3600)} h; check `status`.")
    return 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("watch")
    w.add_argument("--label", required=True)
    g = w.add_mutually_exclusive_group(required=True)
    g.add_argument("--agents")
    g.add_argument("--team")
    a = ap.parse_args(argv)
    name_re = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
    if not name_re.match(a.label) or (a.team and not name_re.match(a.team)):
        print("herdr_notify: bad name", file=sys.stderr)
        return 2
    if a.team:
        return watch_team(a.label, a.team)
    agents = a.agents.split(",")
    if not agents or not all(name_re.match(x) for x in agents):
        print("herdr_notify: bad agent name", file=sys.stderr)
        return 2
    return watch_agents(a.label, agents)


if __name__ == "__main__":
    sys.exit(main())
