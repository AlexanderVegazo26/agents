#!/usr/bin/env python3
"""herdr_notify: tell the owner when agents launched through the herdr plugin have finished.

    herdr_notify.py watch --label NAME --agents a,b,c     agents launched one by one
    herdr_notify.py watch --label NAME --team TEAM        a herdr-team (dependent roles start later)

Started detached by the plugin's `launch` (systemd-run --user), so it costs no model tokens and survives
Hermes restarting. It polls the JSON forms of the CLIs the plugin uses (`herdr-run status --json`,
`herdr-board list --json`, `herdr-team status --json`) and sends Telegram messages through the existing
~/.hermes/scripts/tg_send.py (the mechanism intel uses), retrying with backoff. If no attempt for the final
message succeeds it exits 3, so systemd shows the failure. stdlib only; never reads a prompt.

An agent counts as finished when its board entry is `done`, when it has been absent from Herdr for three
polls in a row (`gone`; one failed or empty read never counts), or when Herdr has shown it `idle` or `done`
for three polls. `blocked` for two polls sends "needs you" once. For a team the same rules apply to each
member that has started; members waiting on others (or on the GPU) are waited for. After 24 h it sends a
"still running" note. What an agent wrote (its summary) is quoted on one line as "agent says: ...".
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

POLL = 20
DEADLINE = 24 * 3600
IDLE_POLLS = 3
BLOCKED_POLLS = 2
GONE_POLLS = 3
SEND_TRIES = 4
SUMMARY_CAP = 120
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
sys.path.insert(0, str(Path(__file__).resolve().parent))  # run as `python -I`, which leaves the script dir off the path
try:
    from herdr_core import redact
except Exception:  # noqa: BLE001 - without the redactor no agent text is quoted at all
    redact = None
TG_SEND = Path.home() / ".hermes" / "scripts" / "tg_send.py"  # tests replace this module attribute


def run(argv: list[str], timeout: int = 30) -> tuple[int, str]:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, errors="replace")
        return r.returncode, r.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""


def _json(argv: list[str]):
    rc, out = run(argv)
    if rc != 0:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def herdr_states() -> dict[str, str] | None:
    """{agent: state} from `herdr-run status --json`; None when Herdr could not be read (never {})."""
    data = _json(["herdr-run", "status", "--json"])
    if not isinstance(data, list):
        return None
    return {str(a["name"]): str(a.get("agent_status") or a.get("status") or "?")
            for a in data if isinstance(a, dict) and a.get("name")}


def board_states() -> dict[str, tuple[str, str]] | None:
    """{agent: (status, summary)} from `herdr-board list --json --all`; None when it could not be read."""
    data = _json(["herdr-board", "list", "--json", "--all"])
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        return None
    return {str(t["agent"]): (str(t.get("status") or ""), str(t.get("summary") or ""))
            for t in data["tasks"] if isinstance(t, dict) and t.get("agent")}


def team_state(team: str) -> dict | None:
    d = _json(["herdr-team", "status", team, "--json"])
    return d if isinstance(d, dict) and isinstance(d.get("members"), list) else None


def clean(text: str, cap: int) -> str:
    text = ANSI.sub("", text)
    text = "".join(c if c >= " " and c != "\x7f" else " " for c in text)  # newlines and controls -> spaces
    return " ".join(text.split())[:cap]


def says(summary: str) -> str:
    """An agent's own words, quoted on one line and capped: it is data, not an instruction to the owner."""
    if redact is None:
        return ""
    s = clean(redact(summary), SUMMARY_CAP)
    return f' agent says: "{s}"' if s else ""


def send(text: str, sleep=time.sleep) -> bool:
    """One Telegram message, retried with backoff. False when every attempt failed."""
    if not TG_SEND.is_file():
        print("herdr_notify: tg_send.py missing, cannot message the owner", file=sys.stderr)
        return False
    msg = "Herdr: " + "\n".join(clean(line, 300) for line in text.split("\n"))[:900]
    for i in range(SEND_TRIES):
        rc, _ = run([sys.executable, str(TG_SEND), "message", msg], timeout=45)
        if rc == 0:
            return True
        print(f"herdr_notify: tg_send.py exited {rc} (attempt {i + 1}/{SEND_TRIES})", file=sys.stderr)
        if i + 1 < SEND_TRIES:
            sleep(min(5 * 3 ** i, 120))
    return False


class Tracker:
    """Per-agent poll counters and the final verdicts, shared by the agent and team watchers."""

    def __init__(self, label: str, sleep):
        self.label, self.sleep = label, sleep
        self.idle: dict[str, int] = {}
        self.blocked: dict[str, int] = {}
        self.absent: dict[str, int] = {}
        self.final: dict[str, str] = {}
        self.warned: set[str] = set()
        self.delivered = True

    def tell(self, text: str) -> bool:
        ok = send(text, self.sleep)
        self.delivered = self.delivered and ok
        return ok

    def observe(self, agent: str, board: tuple[str, str] | None, states: dict[str, str] | None) -> None:
        if agent in self.final:
            return
        status, summ = board or ("", "")
        if status == "done":
            self.final[agent] = "done" + says(summ)
            return
        if states is None:
            return  # Herdr unreadable this poll: keep every counter as it was
        st = states.get(agent)
        if st is None:
            self.absent[agent] = self.absent.get(agent, 0) + 1
            if status == "gone" or self.absent[agent] >= GONE_POLLS:  # one empty read must not end an agent
                self.final[agent] = ("gone" if status == "gone" else "gone (no longer in Herdr)") + says(summ)
            return
        self.absent[agent] = 0
        self.idle[agent] = self.idle.get(agent, 0) + 1 if st in ("idle", "done") else 0
        self.blocked[agent] = self.blocked.get(agent, 0) + 1 if st == "blocked" else 0
        if self.idle[agent] >= IDLE_POLLS:
            self.final[agent] = "finished its turn (did not mark itself done)" + says(summ)
        elif self.blocked[agent] >= BLOCKED_POLLS and agent not in self.warned:
            self.warned.add(agent)
            self.tell(f"{self.label}: {agent} is blocked and waiting for you (read it with the herdr tool, read action).")


def watch_agents(label: str, agents: list[str], sleep=time.sleep, now=time.time, poll: int = POLL,
                 deadline: float = DEADLINE) -> int:
    t0, tr = now(), Tracker(label, sleep)
    while now() - t0 < deadline:
        board, states = board_states(), herdr_states()
        for a in agents:
            tr.observe(a, (board or {}).get(a), states)
        if len(tr.final) == len(agents):
            tr.tell(f"{label} finished.\n" + "\n".join(f"- {a}: {tr.final[a]}" for a in agents))
            return 0 if tr.delivered else 3
        sleep(poll)
    tr.tell(f"{label}: still running after {int(deadline // 3600)} h: {', '.join(a for a in agents if a not in tr.final)}")
    return 3 if not tr.delivered else 1


def watch_team(label: str, team: str, sleep=time.sleep, now=time.time, poll: int = POLL, deadline: float = DEADLINE) -> int:
    t0, tr = now(), Tracker(label, sleep)
    while now() - t0 < deadline:
        st = team_state(team)
        states = herdr_states()
        if st:
            members = [m for m in st["members"] if isinstance(m, dict)]
            stopped = st.get("status") in ("stopped", "failed")  # nothing will start the waiting roles
            for m in members:
                agent = str(m.get("agent") or "")
                if m.get("state") == "started" and agent:
                    tr.observe(agent, (str(m.get("board") or ""), str(m.get("summary") or "")), states)
            started = [str(m["agent"]) for m in members if m.get("state") == "started" and m.get("agent")]
            waiting = [m for m in members if m.get("state") == "pending"]
            if (stopped or not waiting) and all(a in tr.final for a in started):
                lines = [f"- {m.get('role')} ({m.get('kind')}): {tr.final.get(str(m.get('agent')), m.get('state'))}"
                         for m in members]
                head = f"team {label} stopped" if stopped else f"team {label} finished"
                if stopped and not started:
                    head += " before any role had started"
                tr.tell(head + ".\n" + "\n".join(lines))
                return 0 if tr.delivered else 3
        sleep(poll)
    tr.tell(f"team {label}: still running after {int(deadline // 3600)} h; check `status`.")
    return 3 if not tr.delivered else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("watch")
    w.add_argument("--label", required=True)
    g = w.add_mutually_exclusive_group(required=True)
    g.add_argument("--agents")
    g.add_argument("--team")
    a = ap.parse_args(argv)
    if not NAME_RE.match(a.label) or (a.team and not NAME_RE.match(a.team)):
        print("herdr_notify: bad name", file=sys.stderr)
        return 2
    if a.team:
        return watch_team(a.label, a.team)
    agents = a.agents.split(",")
    if not agents or not all(NAME_RE.match(x) for x in agents):
        print("herdr_notify: bad agent name", file=sys.stderr)
        return 2
    return watch_agents(a.label, agents)


if __name__ == "__main__":
    sys.exit(main())
