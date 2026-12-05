#!/usr/bin/env python3
"""session-distiller: record shell commands, classify sessions, distil scripts.

Standard library only. No model is called: same events in, same scripts out.
Usage: distill.py <command> [args]   (distill.py --help)
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
CLAUDE_DIR = Path.home() / ".claude"
DATA = Path(os.environ.get("DISTILL_HOME", CLAUDE_DIR / "session-distiller"))
SCRIPTS = DATA / "scripts"
RULES = DATA / "rules.json"
SETTINGS = CLAUDE_DIR / "settings.json"
SELF = Path(__file__).resolve()
sys.path.insert(0, str(SELF.parent))     # python -I leaves the script folder out
sys.dont_write_bytecode = True
import adapters  # noqa: E402

SYNC_EVERY = 600     # seconds between automatic imports from other agents
CC_SETTINGS = Path.home() / ".commandcode" / "settings.json"
CC_SKILL_LINK = Path.home() / ".commandcode" / "skills" / "session-distiller"

READY_RUNS, READY_RATE, BROKEN_STREAK = 3, 0.8, 2
CATALOG_BEGIN, CATALOG_END = "<!-- catalog:begin -->", "<!-- catalog:end -->"

# ------------------------------------------------------------------ rules

# First match wins. rules.json "categories" entries are tried before these.
CATEGORIES = [
    ("test", r"\b(pytest|vitest|jest|playwright test|go test|cargo test|flutter test|npm (run )?test|pnpm (run )?test|ci-local|selftest|suite\.sh)\b"),
    ("build", r"\b(make|cargo build|go build|tsc|vite build|(npm|pnpm) run (build|lint|typecheck)|flutter build|xcodebuild|ruff|eslint|mypy)\b"),
    ("deps", r"\b(npm (i|install|ci|view|audit|outdated)|pnpm (add|install)|uv (add|sync|pip|venv)|pip3? install|cargo add|apt(-get)? |brew |flutter pub)"),
    ("github", r"\bgh (pr|run|issue|api|repo|release|workflow|auth)\b"),
    ("git", r"\bgit\b"),
    ("containers", r"\b(docker|podman|kubectl|helm)\b"),
    ("services", r"\b(systemctl|journalctl|launchctl|pkill|kill|ps |ss -|lsof|nvidia-smi|rocm-smi)\b"),
    ("local-ai", r"\b(llamastash|llm-ask|llm-combo|ollama|llama-server|hermes)\b"),
    ("remote", r"\b(ssh|scp|rsync|tailscale)\b"),
    ("network", r"\b(curl|wget|http)\b"),
    ("media", r"\b(ffmpeg|ffprobe|magick|convert|hyperframes|whisper)\b"),
    ("database", r"\b(psql|sqlite3|supabase|redis-cli)\b"),
    ("scripting", r"\b(python3?|node|ruby|perl|bash|sh)\b"),
    ("file-edit", r"(\bsed -i\b|\btee\b|\bmkdir\b|\bcp\b|\bmv\b|<<\s*['\"]?\w+|(?<![0-9&])>>?(?!\s*(/dev/null|&)))"),
    ("search-read", r"\b(grep|rg|find|ls|cat|head|tail|sed|wc|awk|jq|tree|stat|du|df)\b"),
]

# Highest matching level wins. This is a label to help review, NOT a sandbox.
RISKS = [
    ("destructive", r"\brm\s+(-\w*[rf]|--recursive|--force)|\bgit\s+(reset\s+--hard|clean\s+-\w*f|checkout\s+--|restore\b|branch\s+-D|stash\s+(drop|clear))|--force\b|\bpush\b.*\s-f\b|\bmkfs|\bdd\s+if=|\bshred\b|\btruncate\b|\b(drop|truncate)\s+(table|database)|\bdelete\s+from\b|\bdocker\s+(system|volume|image)\s+(prune|rm)|\bkill(all)?\b|\bpkill\b|-delete\b|\brmdir\b|\brm\s"),
    ("privileged", r"\bsudo\b|\bdoas\b|\bchown\b|\bchmod\s+(-R\s+)?[0-7]*7[0-7]*7\b"),
    ("external", r"\bgit\s+push\b|\bgh\s+(pr|issue|release|repo|workflow|secret)\s+(create|merge|close|comment|edit|delete|run|set|review)|\bgh\s+api\b.*(-X|--method|\s-f\s|\s-F\s)|\bcurl\b[^|;&]*(\s-X\s*(POST|PUT|PATCH|DELETE)|\s-d\s|--data|\s-F\s|--form|\s-T\s|--upload)|\b(ssh|scp)\b|\brsync\b.*:|\b(npm|cargo)\s+publish\b|\b(vercel|supabase|kubectl|terraform)\b.*\b(deploy|apply|push|delete)\b|\bsend(mail)?\b"),
    ("write", r"\bsed\s+-i|\btee\b|\bmkdir\b|\bcp\b|\bmv\b|\btouch\b|\bln\b|\bchmod\b|<<|(?<![0-9&<=-])>>?(?!\s*(/dev/null|&\d))|\bgit\s+(add|commit|merge|rebase|checkout|switch|pull|fetch|clone|worktree|tag|stash)\b|\b(install|add|sync|build|up|down|restart|start|stop|enable|disable|run)\b|\b(python3?|node|bash|sh|ruby|perl|make|eval|source|xargs)\b|\bcurl\b.*\s-[oO]\b|\bwget\b"),
]

TRIVIAL = {"cd", "ls", "cat", "head", "tail", "echo", "pwd", "which", "sleep", "wc", "true",
           "date", "env", "printenv", "clear", "stat", "file", "type", "whoami", "grep", "rg",
           "find", "sed", "du", "df", "tree"}

SECRET_PATTERNS = [
    r"(?i)(authorization\s*:\s*(?:bearer|basic|token)\s+)([^\s'\"]+)",
    r"(?i)((?:[A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|ACCESS_KEY|PRIVATE_KEY)[A-Z0-9_]*)\s*[=:]\s*['\"]?)([^\s'\"$&|;<>()]{6,})",
    r"(?i)(--(?:password|token|api-key|apikey|secret)[= ]['\"]?)([^\s'\"$]+)",
    r"([a-z][a-z0-9+.-]*://[^\s/:@'\"]+:)([^\s/@'\"$]+)(?=@)",
    r"()\b(sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}|npm_[A-Za-z0-9]{30,}|hf_[A-Za-z0-9]{30,}|sb[ps]_[A-Za-z0-9_]{20,})",
    r"(-----BEGIN [A-Z ]*PRIVATE KEY-----)([\s\S]+?)(?=-----END|$)",
]


def redact(text: str) -> tuple[str, bool]:
    found = False
    for pat in SECRET_PATTERNS:
        text, n = re.subn(pat, lambda m: m.group(1) + "<REDACTED>", text)
        found = found or n > 0
    return text, found


def load_rules() -> dict:
    base = {"categories": [], "risks": [], "ignore": []}
    try:
        base.update(json.loads(RULES.read_text()))
    except FileNotFoundError:
        pass
    except (ValueError, OSError) as e:
        print(f"session-distiller: ignoring bad rules.json: {e}", file=sys.stderr)
    return base


def classify(cmd: str, rules: dict) -> tuple[str, str]:
    # Heredoc bodies are data: they must not decide the category.
    head = re.sub(r"<<-?\s*(['\"]?)(\w+)\1([^\n]*)\n.*?\n\s*\2\b", r"<<\2\3", cmd, flags=re.S)
    cat = next((c for c, p in [*rules["categories"], *CATEGORIES] if re.search(p, head)), "other")
    # Risk scans everything, heredocs included: better to over-warn.
    order = [r[0] for r in RISKS]
    hits = [lvl for lvl, p in [*rules["risks"], *RISKS] if re.search(p, cmd, re.I)]
    risk = min(hits, key=lambda h: order.index(h) if h in order else 0) if hits else "read"
    return cat, risk


# ------------------------------------------------------------ templating

CD_PREFIX = re.compile(r"^\s*cd\s+(\"[^\"$`]*\"|'[^']*'|[^\s;&|$`]+)\s*(?:&&|;|\n)\s*")


def split_cd(cmd: str, cwd: str) -> tuple[str, str]:
    m = CD_PREFIX.match(cmd)
    if not m or not cmd[m.end():].strip():
        return cmd.strip(), cwd
    d = os.path.expanduser(m.group(1).strip("\"'"))
    return cmd[m.end():].strip(), os.path.normpath(os.path.join(cwd or "/", d))


def words(cmd: str):
    """Yield (start, end, raw) for shell words, skipping comments and heredoc bodies."""
    i, n, pending = 0, len(cmd), []
    while i < n:
        c = cmd[i]
        if c == "\n" and pending:
            i += 1
            for tag in pending:
                m = re.compile(rf"^\t*{re.escape(tag)}$", re.M).search(cmd, i)
                i = m.end() if m else n
            pending = []
        elif c in " \t\n;&|()<>":
            if cmd.startswith("<<", i) and not cmd.startswith("<<<", i):
                m = re.compile(r"<<-?\s*(['\"]?)(\w+)\1").match(cmd, i)
                if m:
                    pending.append(m.group(2))
                    i = m.end()
                    continue
            i += 1
        elif c == "#":
            j = cmd.find("\n", i)
            i = n if j < 0 else j
        else:
            start, quote, depth = i, "", 0
            while i < n:
                ch = cmd[i]
                if ch == "\\" and quote != "'":
                    i += 2
                    continue
                if quote:
                    quote = "" if ch == quote else quote
                elif ch in "'\"":
                    quote = ch
                elif ch == "(" and cmd[i - 1] == "$":
                    depth += 1
                elif ch == ")" and depth:
                    depth -= 1
                elif not depth and ch in " \t\n;&|()<>":
                    break
                i += 1
            yield start, min(i, n), cmd[start:i]


VARIABLE = re.compile(
    r"^(?:\d+(?:\.\d+)*[smhd]?"                # numbers, versions, durations
    r"|[0-9a-f]{7,64}"                          # hashes
    r"|https?://\S+"                            # urls
    r"|[\w.@:+-]*/[\w.@:+/-]*"                  # paths
    r"|[\w@+-]+\.[A-Za-z0-9]{1,8}"              # file names
    r"|[A-Za-z]+[-_]\d[\w.-]*)$")               # ids like task-123


def literal_value(raw: str) -> str | None:
    """Value of a word that is safe to turn into "$P": pure literal, no expansion."""
    if len(raw) >= 2 and raw[0] == raw[-1] == "'" and "'" not in raw[1:-1]:
        return raw[1:-1]
    if len(raw) >= 2 and raw[0] == raw[-1] == '"' and not re.search(r'[$`\\!"]', raw[1:-1]):
        return raw[1:-1]
    if re.search(r"[\s'\"$`\\*?\[\]{}~=#!]", raw):
        return None
    return raw


def templatize(cmd: str) -> tuple[str, list[str], list[tuple[int, int]]]:
    """Return (skeleton, slot values, slot spans). Equal skeletons share one script."""
    values, spans, parts, last = [], [], [], 0
    command_position_end = ("|", "&", ";", "\n", "(")
    arithmetic = [m.span() for m in re.finditer(r"\(\(.*?\)\)", cmd, re.S)]
    for start, end, raw in words(cmd):
        before = cmd[:start].rstrip(" \t")
        is_program = not before or before.endswith(command_position_end)
        val = literal_value(raw)
        if is_program or val is None or val.startswith("-") or val == "/dev/null":
            continue
        quoted = raw[0] in "'\""
        short_quoted = quoted and "\n" not in val and len(val) <= 200
        if not (short_quoted or VARIABLE.match(val)):
            continue
        if any(a <= start < b for a, b in arithmetic):
            continue                       # quoting is a syntax error inside (( ))
        if before.endswith("<<") or (val.isdigit() and cmd[end:end + 1] in ("<", ">")):
            continue
        parts.append(cmd[last:start] + "\0")
        last = end
        values.append(val)
        spans.append((start, end))
    parts.append(cmd[last:])
    return "".join(parts), values, spans


def is_trivial(cmd: str) -> bool:
    if "<<" in cmd or "\n" in cmd.strip():
        return False
    toks = [w[2] for w in words(cmd)]
    if not toks:
        return True
    if re.search(r"\||&&|;", cmd):
        segments = [s.split() for s in re.split(r"\|\|?|&&|;", cmd) if s.split()]
        return len(segments) <= 3 and all(s[0] in TRIVIAL for s in segments)
    return toks[0] in TRIVIAL or len(toks) <= 2


def slug(cmd: str) -> str:
    names = []
    for seg in re.split(r"\|\|?|&&|;|\n", cmd.split("<<")[0]):
        toks = [t for t in seg.split() if re.fullmatch(r"[A-Za-z][\w.-]*", t)]
        if toks and toks[0] not in ("cd", "set", "export", "echo", "do", "done", "then", "fi"):
            names.append("-".join(toks[:2]))
        if len(names) == 2:
            break
    return re.sub(r"[^a-z0-9-]+", "-", "-".join(names).lower()).strip("-")[:40] or "cmd"


def render_body(raw: str, spans: list[tuple[int, int]], varying: list[int], first: int = 1) -> str:
    """Replace only the slots that have actually varied with positional variables."""
    out, last = [], 0
    for i, (start, end) in enumerate(spans):
        if i in varying:
            out += [raw[last:start], f'"$P{first + varying.index(i)}"']
            last = end
    out.append(raw[last:])
    return "".join(out)


# ---------------------------------------------------------------- storage

SCHEMA = """
CREATE TABLE IF NOT EXISTS events(
  uid TEXT PRIMARY KEY, session TEXT, turn TEXT, ts REAL, cwd TEXT, command TEXT,
  ok INTEGER, ms INTEGER, category TEXT, risk TEXT, template TEXT, source TEXT);
CREATE INDEX IF NOT EXISTS ev_session ON events(session, ts);
CREATE INDEX IF NOT EXISTS ev_template ON events(template);
CREATE TABLE IF NOT EXISTS templates(
  id TEXT PRIMARY KEY, kind TEXT, name TEXT, category TEXT, risk TEXT,
  sample TEXT, cwd TEXT, vals TEXT, varying TEXT, runs INTEGER DEFAULT 0,
  oks INTEGER DEFAULT 0, sessions INTEGER DEFAULT 0, last_ts REAL DEFAULT 0,
  approved_hash TEXT, rejected INTEGER DEFAULT 0, script_runs INTEGER DEFAULT 0,
  script_fail_streak INTEGER DEFAULT 0, missed INTEGER DEFAULT 0, note TEXT);
CREATE TABLE IF NOT EXISTS calls(uid TEXT PRIMARY KEY, agent TEXT, session TEXT, ts REAL, tool TEXT);
CREATE TABLE IF NOT EXISTS sources(path TEXT PRIMARY KEY, signature TEXT);
CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT);
"""


@contextlib.contextmanager
def db():
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(DATA, 0o700)
    con = sqlite3.connect(DATA / "events.db", timeout=20)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)
        if "agent" not in [r[1] for r in con.execute("PRAGMA table_info(events)")]:
            with contextlib.suppress(sqlite3.OperationalError):     # lost a race: already added
                con.execute("ALTER TABLE events ADD COLUMN agent TEXT NOT NULL DEFAULT 'claude'")
        con.execute("BEGIN IMMEDIATE")
        yield con
        con.commit()
    finally:
        con.close()


def write_atomic(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def script_path(t) -> Path:
    return SCRIPTS / f"{t['name']}-{t['id'][:8]}.sh"


def script_text(t) -> str:
    """Deterministic: depends only on the template's sample and varying slots."""
    if t["kind"] == "workflow":
        steps = json.loads(t["sample"])
    else:
        steps = [{"cmd": t["sample"], "cwd": t["cwd"], "varying": json.loads(t["varying"])}]
    lines = ["#!/usr/bin/env bash",
             f"# distilled by session-distiller  id={t['id']}",
             f"# category={t['category']}  risk={t['risk']}  kind={t['kind']}"]
    body, params = [], []
    for n, step in enumerate(steps, 1):
        _, values, spans = templatize(step["cmd"])
        varying = [i for i in step["varying"] if i < len(values)]
        first = len(params) + 1
        params += [values[i] for i in varying]
        text = render_body(step["cmd"], spans, varying, first)
        wd = f"WORKDIR{n if len(steps) > 1 else ''}"
        default = shlex.quote(step["cwd"] or ".")
        body += ["(", f"_wd={default}", f'cd -- "${{{wd}:-$_wd}}" || exit 1', text, ")"]
    if params:
        usage = " ".join(f"<p{i}>" for i in range(1, len(params) + 1))
        lines.append(f"# usage: {t['name']}-{t['id'][:8]}.sh {usage}")
        lines += [f"#   p{i}: e.g. {shlex.quote(v)[:100]}".replace("\n", " ") for i, v in enumerate(params, 1)]
        lines += [f'if [ "$#" -ne {len(params)} ]; then echo "need {len(params)} argument(s): {usage}" >&2; exit 64; fi']
        lines += [f'P{i}="${i}"' if i < 10 else f'P{i}="${{{i}}}"' for i in range(1, len(params) + 1)]
    else:
        lines.append('if [ "$#" -ne 0 ]; then echo "takes no arguments" >&2; exit 64; fi')
    lines.append("set --")   # the original command saw no positional arguments
    if len(steps) > 1:
        lines.append("set -e")
    return "\n".join(lines + body) + "\n"


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def status(t) -> str:
    if t["rejected"]:
        return "rejected"
    if t["script_fail_streak"] >= BROKEN_STREAK:
        return "broken"
    if t["approved_hash"]:
        return "approved" if t["approved_hash"] == digest(script_text(t)) else "changed"
    if t["runs"] >= READY_RUNS and t["oks"] / t["runs"] >= READY_RATE:
        return "ready"
    return "candidate"


def sync_script(con, tid: str) -> str | None:
    """Create/update the script file for one template. Returns the path if it changed."""
    t = con.execute("SELECT * FROM templates WHERE id=?", (tid,)).fetchone()
    path = script_path(t)
    if t["rejected"] or t["oks"] == 0:   # never distil something that never worked
        return None
    text = script_text(t)
    if path.exists() and path.read_text() == text:
        return None
    # An approved file is frozen; a new shape waits beside it for re-approval.
    if t["approved_hash"] and t["approved_hash"] != digest(text):
        path = path.with_suffix(".sh.new")
    if path.exists() and path.read_text() == text:
        return None
    if subprocess.run(["bash", "-n"], input=text, text=True, capture_output=True).returncode:
        return None
    write_atomic(path, text, 0o700)
    return str(path)


# ---------------------------------------------------------------- recording

OWN = re.compile(r"distill\.py|session-distiller")
USED_SCRIPT = re.compile(r"session-distiller/scripts/[\w.-]*?-([0-9a-f]{8})\.sh")
RUNS_SCRIPT = re.compile(r"(?:^|&&|;|\|)\s*(?:(?:WORKDIR\d*=\S+)\s+)*(?:bash\s+|sh\s+)?[\"']?(?:~|\$HOME|/)[^\s\"']*session-distiller/scripts/")


def add_event(con, *values) -> None:
    con.execute("INSERT INTO events(uid,session,turn,ts,cwd,command,ok,ms,category,risk,template,source,agent) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", values)


def record(con, rules, *, uid, session, turn, ts, cwd, command, ok, ms=0, source="live", write=True,
           agent="claude") -> str | None:
    if not command or not command.strip() or any(re.search(p, command) for p in rules["ignore"]):
        return None
    if con.execute("SELECT 1 FROM events WHERE uid=?", (uid,)).fetchone():
        return None
    if OWN.search(command):
        # Feedback loop: how did a distilled script do when it was actually run?
        used = USED_SCRIPT.search(command)
        if used and RUNS_SCRIPT.search(command):
            con.execute("UPDATE templates SET script_runs=script_runs+1, script_fail_streak="
                        "CASE WHEN ? THEN 0 ELSE script_fail_streak+1 END WHERE substr(id,1,8)=?",
                        (ok, used.group(1)))
            add_event(con, uid, session, turn, ts, cwd, redact(command)[0], int(ok), ms,
                      "distilled", "read", None, source, agent)
        return None
    clean, had_secret = redact(command)
    cat, risk = classify(clean, rules)
    body, wd = split_cd(clean, cwd)
    tid = None
    known_dir = bool(wd)    # without the folder, a script could act on the wrong files
    if known_dir and not had_secret and not is_trivial(body) and len(body) <= 20000:
        skeleton, values, _ = templatize(body)
        tid = digest(skeleton)[:16]
        t = con.execute("SELECT * FROM templates WHERE id=?", (tid,)).fetchone()
        if t is None:
            con.execute("INSERT INTO templates(id,kind,name,category,risk,sample,cwd,vals,varying) "
                        "VALUES(?,?,?,?,?,?,?,?,?)",
                        (tid, "command", slug(body), cat, risk, body, wd, json.dumps(values), "[]"))
        else:
            base = json.loads(t["vals"])
            varying = sorted(set(json.loads(t["varying"])) | {i for i, v in enumerate(values) if i < len(base) and v != base[i]})
            order = [r[0] for r in RISKS] + ["read"]
            worst = min(t["risk"], risk, key=lambda r: order.index(r) if r in order else 0)
            con.execute("UPDATE templates SET varying=?, risk=? WHERE id=?", (json.dumps(varying), worst, tid))
            if t["approved_hash"] and source == "live":
                con.execute("UPDATE templates SET missed=missed+1 WHERE id=?", (tid,))
        new_session = not con.execute("SELECT 1 FROM events WHERE template=? AND session=?", (tid, session)).fetchone()
        con.execute("UPDATE templates SET runs=runs+1, oks=oks+?, sessions=sessions+?, last_ts=max(last_ts,?) WHERE id=?",
                    (int(ok), int(new_session), ts, tid))
    add_event(con, uid, session, turn, ts, wd, body, int(ok), ms, cat, risk, tid, source, agent)
    if tid and write:
        return sync_script(con, tid)
    return None


def record_workflow(con, session: str, turn: str, write=True) -> None:
    """A turn's successful scripted commands, in order, form a workflow once it repeats."""
    rows = con.execute("SELECT * FROM events WHERE session=? AND turn=? AND template IS NOT NULL AND ok=1 "
                       "ORDER BY ts, rowid", (session, turn)).fetchall()
    seq = [r for i, r in enumerate(rows) if i == 0 or r["template"] != rows[i - 1]["template"]]
    if not 2 <= len(seq) <= 8:
        return
    tid = digest("wf:" + ",".join(r["template"] for r in seq))[:16]
    key = f"{session}/{turn}"
    steps, names, risks, cats = [], [], [], []
    for r in seq:
        t = con.execute("SELECT * FROM templates WHERE id=?", (r["template"],)).fetchone()
        steps.append({"cmd": r["command"], "cwd": r["cwd"], "varying": json.loads(t["varying"])})
        names.append(t["name"].split("-")[0])
        risks.append(r["risk"])
        cats.append(r["category"])
    order = [x[0] for x in RISKS] + ["read"]
    t = con.execute("SELECT * FROM templates WHERE id=?", (tid,)).fetchone()
    if t is None:
        con.execute("INSERT INTO templates(id,kind,name,category,risk,sample,cwd,vals,varying,runs,oks,sessions,last_ts,note) "
                    "VALUES(?,?,?,?,?,?,?,?,?,1,1,1,?,?)",
                    (tid, "workflow", "wf-" + "-".join(dict.fromkeys(names))[:36],
                     max(set(cats), key=cats.count), min(risks, key=order.index),
                     json.dumps(steps), "", "[]", "[]", rows[-1]["ts"], key))
        return
    if t["note"] == key:
        return
    old = json.loads(t["sample"])
    for a, b in zip(old, steps):
        va, vb = templatize(a["cmd"])[1], templatize(b["cmd"])[1]
        a["varying"] = sorted(set(a["varying"]) | set(b["varying"]) | {i for i, (x, y) in enumerate(zip(va, vb)) if x != y})
    con.execute("UPDATE templates SET sample=?, runs=runs+1, oks=oks+1, last_ts=max(last_ts,?), note=? WHERE id=?",
                (json.dumps(old), rows[-1]["ts"], key, tid))
    if write:
        sync_script(con, tid)


# ------------------------------------------------------------------- hooks

def approved(con):
    rows = con.execute("SELECT * FROM templates WHERE approved_hash IS NOT NULL ORDER BY runs DESC, id").fetchall()
    return [t for t in rows if status(t) in ("approved", "changed") and script_path(t).exists()]


def describe(t) -> str:
    sample = t["sample"] if t["kind"] == "command" else " && ".join(s["cmd"] for s in json.loads(t["sample"]))
    first = next((l for l in sample.splitlines() if l.strip()), "")
    first = first.replace("`", "'").replace("<!--", "")[:90]
    try:
        n = int(re.search(r"need (\d+) arg", script_path(t).read_text()).group(1))
    except (AttributeError, OSError):
        n = 0
    return f"- `{script_path(t)}` ({n} args, {t['category']}, risk={t['risk']}): `{first}`"


def refresh_catalog(con) -> bool:
    """Rewrite the catalog block in SKILL.md. Claude Code reloads the skill on change."""
    md = SKILL_DIR / "SKILL.md"
    if not md.exists():
        return False
    text = md.read_text()
    if CATALOG_BEGIN not in text or CATALOG_END not in text:
        return False
    items = [describe(t) for t in approved(con)[:40]]
    block = "\n".join(items) if items else "_No approved scripts yet._"
    head, rest = text.split(CATALOG_BEGIN, 1)
    new = f"{head}{CATALOG_BEGIN}\n{block}\n{CATALOG_END}{rest.split(CATALOG_END, 1)[1]}"
    if new == text:
        return False
    write_atomic(md, new, 0o644)
    return True


def get_state(con, key: str, default: str | None = None) -> str | None:
    row = con.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def set_state(con, key: str, value) -> None:
    con.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (key, str(value)))


def session_context(con) -> str:
    refresh_catalog(con)
    items = approved(con)[:15]
    ready = sum(status(t) == "ready" for t in con.execute("SELECT * FROM templates WHERE runs>=? AND sessions>1", (READY_RUNS,)))
    broken = con.execute("SELECT count(*) FROM templates WHERE script_fail_streak>=? AND rejected=0", (BROKEN_STREAK,)).fetchone()[0]
    if not items and not broken:
        return ""
    ctx = ""
    if items:
        ctx = ("User-approved deterministic scripts. When one does exactly what you need, run it with bash "
               "instead of retyping the command (read it first if unsure):\n" + "\n".join(map(describe, items)))
    if broken:
        ctx += f"\n{broken} distilled script(s) are failing; the session-distiller skill can repair them."
    if ready:
        ctx += f"\n{ready} script(s) await the user's review (session-distiller skill)."
    return ctx.strip()[:9000]


def hook(agent: str = "claude") -> None:
    event = json.load(sys.stdin)
    name = event.get("hook_event_name", "")
    session = event.get("session_id", "")
    rules = load_rules()
    shell_tools = ("Bash",) if agent == "claude" else ("shell_command", "bash")
    with db() as con:
        # Agents without a prompt id: a turn is whatever happens between two Stop events.
        counter = int(get_state(con, f"turn:{agent}:{session}", "0"))
        turn = event.get("prompt_id") or f"live{counter}"
        if name in ("PostToolUse", "PostToolUseFailure") and event.get("tool_name") in shell_tools:
            inp = event.get("tool_input") or {}
            if inp.get("run_in_background"):
                return                      # outcome unknown: do not learn from it
            resp = event.get("tool_response")
            interrupted = event.get("is_interrupt") or (isinstance(resp, dict) and resp.get("interrupted"))
            if interrupted:
                return
            command, cwd, ok = inp.get("command", ""), event.get("cwd", ""), name == "PostToolUse"
            if agent == "commandcode":
                out = str(resp or "")
                if adapters.NOT_RUN.search(out[:600]):
                    return
                out = re.sub(r"\A<repair_note>.*?</repair_note>\s*", "", out, flags=re.S)
                ok = not adapters.CC_FAILED.search(out)
                command = adapters.command_of(inp)
                # The hook reports the project folder, but `cd` persists between calls.
                override = inp.get("cwd") or inp.get("directory")
                shell_dir = get_state(con, f"cwd:{agent}:{session}", cwd)
                cwd = override or shell_dir
                if ok and not override and "[cwd change to" not in out:
                    set_state(con, f"cwd:{agent}:{session}", adapters.follow_cd(command, shell_dir))
            record(con, rules, uid=event.get("tool_use_id") or f"{session}:{time.time_ns()}",
                   session=session, turn=turn, ts=time.time(), cwd=cwd, command=command, ok=ok,
                   ms=event.get("duration_ms") or 0, agent=agent)
        elif name == "Stop":
            record_workflow(con, session, turn)
            set_state(con, f"turn:{agent}:{session}", counter + 1)
            refresh_catalog(con)
        elif name == "SessionStart":
            ctx = session_context(con)
            if ctx:
                out = {"hookEventName": "SessionStart", "additionalContext": ctx}
                if agent == "claude":
                    out["reloadSkills"] = True
                print(json.dumps({"hookSpecificOutput": out}))
    # Claude's Stop hook is async, so it can also collect what the other agents did.
    if name == "Stop" and agent == "claude":
        sync(list(adapters.AGENTS), min_interval=SYNC_EVERY, budget=15, quiet=True)


# event -> (matcher, async)
HOOK_EVENTS = {
    "claude": {"PostToolUse": ("Bash", True), "PostToolUseFailure": ("Bash", True),
               "Stop": (None, True), "SessionStart": (None, False)},
    # Command Code: four events only, no documented async, failures arrive as PostToolUse.
    "commandcode": {"PostToolUse": ("shell", False), "Stop": (None, False), "SessionStart": (None, False)},
}


def set_hooks(install: bool, agent: str = "claude") -> None:
    target = SETTINGS if agent == "claude" else CC_SETTINGS
    settings = json.loads(target.read_text()) if target.exists() else {}
    if target.exists():
        shutil.copy2(target, target.with_name(f"settings.json.bak-distiller-{time.strftime('%Y%m%d-%H%M%S')}"))
    hooks = settings.setdefault("hooks", {})
    command = f"python3 -I {shlex.quote(str(SELF))} hook"
    if agent != "claude":
        command += f" --agent {agent}"
    for event, (matcher, is_async) in HOOK_EVENTS[agent].items():
        groups = []
        for g in hooks.get(event, []):
            rest = [h for h in g.get("hooks", []) if str(SELF) not in h.get("command", "")]
            if rest:
                groups.append({**g, "hooks": rest})
        if install:
            h = {"type": "command", "command": command, "timeout": 20}
            if is_async:
                h["async"] = True
            groups.append({**({"matcher": matcher} if matcher else {}), "hooks": [h]})
        if groups:
            hooks[event] = groups
        else:
            hooks.pop(event, None)
    if not hooks:
        settings.pop("hooks")
    mode = target.stat().st_mode & 0o777 if target.exists() else 0o600
    write_atomic(target, json.dumps(settings, indent=2) + "\n", mode)
    if agent == "commandcode":       # make the skill itself available there too
        if install and not CC_SKILL_LINK.exists() and not CC_SKILL_LINK.is_symlink():
            CC_SKILL_LINK.parent.mkdir(parents=True, exist_ok=True)
            CC_SKILL_LINK.symlink_to(SKILL_DIR)
        elif not install and CC_SKILL_LINK.is_symlink() and CC_SKILL_LINK.resolve() == SKILL_DIR:
            CC_SKILL_LINK.unlink()
    print(("installed hooks in " if install else "removed hooks from ") + str(target))


# ------------------------------------------------------------------- sync

def sync(agents: list[str], days: int | None = None, min_interval: int = 0, budget: float = 0,
         quiet: bool = False) -> None:
    """Incrementally import every agent's own history. Safe to repeat; events are deduplicated."""
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (DATA / "sync.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        with db() as con:
            if min_interval and time.time() - float(get_state(con, "last_sync", "0")) < min_interval:
                return
            seen = dict(con.execute("SELECT path, signature FROM sources").fetchall())
        rules = load_rules()
        started = time.time()
        cutoff = started - days * 86400 if days else 0
        touched: set[str] = set()
        for agent in agents:
            reader = adapters.AGENTS[agent][0]
            read = added = failed = 0
            for path, signature in adapters.sources(agent):
                if budget and time.time() - started > budget:
                    break
                if seen.get(str(path)) == signature:
                    continue
                try:                                    # parse before taking the write lock
                    items = [i for i in reader(path) if i[1]["ts"] >= cutoff]
                except Exception as e:                  # one odd file must not stop the rest
                    failed += 1
                    log_error(f"sync {agent} {path.name}", e)
                    continue
                items.sort(key=lambda i: (i[1]["ts"], i[1]["uid"]))
                with db() as con:
                    turns = {}
                    for kind, ev in items:
                        if kind == "call":
                            con.execute("INSERT OR IGNORE INTO calls VALUES(?,?,?,?,?)",
                                        (ev["uid"], agent, ev["session"], ev["ts"], ev["tool"]))
                            continue
                        read += 1
                        if con.execute("SELECT 1 FROM events WHERE uid=?", (ev["uid"],)).fetchone():
                            continue
                        record(con, rules, source="sync", write=False, agent=agent, **ev)
                        row = con.execute("SELECT template FROM events WHERE uid=?", (ev["uid"],)).fetchone()
                        if row:
                            added += 1
                            turns[(ev["session"], ev["turn"])] = ev["ts"]
                            if row[0]:
                                touched.add(row[0] + ("!" if ev["ts"] > started - 3600 else ""))
                    for session, turn in sorted(turns, key=lambda k: (turns[k], k)):
                        record_workflow(con, session, turn, write=False)
                    if not days:                        # a partial import must be revisited
                        con.execute("INSERT OR REPLACE INTO sources VALUES(?,?)", (str(path), signature))
            if not quiet:
                print(f"{agent:<12} read {read} commands, added {added}" + (f", {failed} unreadable file(s)" if failed else ""))
        with db() as con:
            # Old history earns a file only once it repeats; fresh runs get one straight away.
            recent = {t[:-1] for t in touched if t.endswith("!")}
            ids = {t.rstrip("!") for t in touched}
            ids |= {r[0] for r in con.execute("SELECT id FROM templates WHERE kind='workflow' AND runs>=2")}
            written = 0
            for tid in sorted(ids):
                t = con.execute("SELECT runs FROM templates WHERE id=?", (tid,)).fetchone()
                if t and (t["runs"] >= 2 or tid in recent):
                    written += sync_script(con, tid) is not None
            set_state(con, "last_sync", time.time())
        if not quiet:
            print(f"wrote or updated {written} script file(s)")


# ----------------------------------------------------------------- reports

def sessions_report(limit: int, agent: str | None = None) -> None:
    with db() as con:
        for s in con.execute("SELECT agent, session, count(*) n, sum(1-ok) bad, max(ts) last FROM events "
                             "WHERE agent LIKE ? GROUP BY agent, session ORDER BY last DESC LIMIT ?",
                             (agent or "%", limit)).fetchall():
            cats = con.execute("SELECT category, count(*) c FROM events WHERE session=? GROUP BY category "
                               "ORDER BY c DESC, category", (s["session"],)).fetchall()
            # Reading and ad-hoc scripting happen everywhere; label by what is distinctive.
            generic = {"search-read", "scripting", "file-edit", "other"}
            main = [c for c in cats if c["category"] not in generic and c["c"] / s["n"] >= 0.08] or cats
            mix = ", ".join(f"{c['category']} {100 * c['c'] // s['n']}%" for c in cats[:4])
            risky = con.execute("SELECT count(*) FROM events WHERE session=? AND risk IN ('destructive','privileged','external')",
                                (s["session"],)).fetchone()[0]
            where = con.execute("SELECT cwd FROM events WHERE session=? GROUP BY cwd ORDER BY count(*) DESC, cwd LIMIT 1",
                                (s["session"],)).fetchone()[0]
            print(f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(s['last']))}  {s['agent']:<11} {s['session'][:8]}  "
                  f"[{'+'.join(c['category'] for c in main[:2])}]  {s['n']} cmds, {s['bad']} failed, "
                  f"{risky} risky  {where}\n    {mix}")


def calls_report(limit: int, agent: str | None) -> None:
    """Every kind of call per agent: shell commands plus other tools (names only)."""
    with db() as con:
        rows = con.execute(
            "SELECT agent, tool, count(*) n, count(DISTINCT session) s FROM ("
            " SELECT agent, tool, session FROM calls UNION ALL"
            " SELECT agent, '(shell)', session FROM events) WHERE agent LIKE ? "
            "GROUP BY agent, tool ORDER BY agent, n DESC, tool", (agent or "%",)).fetchall()
    shown: dict[str, int] = {}
    for r in rows:
        shown[r["agent"]] = shown.get(r["agent"], 0) + 1
        if shown[r["agent"]] <= limit:
            print(f"{r['agent']:<11} {r['n']:>7}  sessions={r['s']:<5} {r['tool'][:80]}")


def log_report(limit: int, session: str | None, follow: bool, agent: str | None = None) -> None:
    def fetch(after: int):
        q = "SELECT rowid, * FROM events WHERE rowid>? AND session LIKE ? AND agent LIKE ? ORDER BY rowid DESC LIMIT ?"
        with db() as con:
            return con.execute(q, (after, (session or "") + "%", agent or "%", limit)).fetchall()[::-1]
    last = 0
    while True:
        for r in fetch(last):
            last = r["rowid"]
            print(f"{time.strftime('%m-%d %H:%M:%S', time.localtime(r['ts']))} {r['agent']:<11} {r['session'][:8]} "
                  f"{'ok ' if r['ok'] else 'ERR'} {r['category']:<11} {r['risk']:<11} "
                  f"{' '.join(r['command'].split())[:110]}", flush=True)
        if not follow:
            return
        time.sleep(2)


def find(con, ref: str):
    rows = con.execute("SELECT * FROM templates WHERE id LIKE ?", (ref + "%",)).fetchall()
    if len(ref) < 6 or len(rows) != 1:
        sys.exit(f"'{ref}' matches {len(rows)} templates; give a unique id (6+ characters)")
    return rows[0]


def list_templates(want: str | None, limit: int) -> None:
    with db() as con:
        rows = con.execute("SELECT * FROM templates WHERE runs>=2 OR approved_hash IS NOT NULL "
                           "OR script_fail_streak>0 ORDER BY sessions>1 DESC, runs DESC, id").fetchall()
        shown = 0
        for t in rows:
            st = status(t)
            if want and st != want:
                continue
            print(f"{t['id'][:8]} {st:<9} {t['kind']:<8} runs={t['runs']:<4} ok={100 * t['oks'] // max(t['runs'], 1)}% "
                  f"sessions={t['sessions']:<3} {t['category']}/{t['risk']}  {script_path(t).name}")
            shown += 1
            if shown >= limit:
                break
        print(f"({shown} shown)")


def review() -> None:
    """The self-improvement worklist. Deterministic; the agent acts on it."""
    with db() as con:
        all_t = con.execute("SELECT * FROM templates ORDER BY runs DESC, id").fetchall()
        by = {}
        for t in all_t:
            if t["runs"] >= 2 or t["approved_hash"] or t["script_fail_streak"]:
                by.setdefault(status(t), []).append(t)
        for key, title in (("broken", "BROKEN (fix or reject)"), ("changed", "CHANGED since approval (re-review)"),
                           ("ready", "READY for user approval")):
            items = by.get(key, [])
            if key == "ready":
                items = sorted(items, key=lambda t: (-(t["sessions"] > 1), -t["runs"] * len(t["sample"]), t["id"]))
            print(f"\n## {title}: {len(items)}")
            for t in items[:10]:
                print(f"  {t['id'][:8]} runs={t['runs']} sessions={t['sessions']} {t['category']}/{t['risk']} {script_path(t)}")
        print("\n## Approved but still typed by hand (make the script easier to pick)")
        for t in [t for t in all_t if t["missed"]][:10]:
            print(f"  {t['id'][:8]} missed={t['missed']} {script_path(t).name}")
        other = con.execute("SELECT command FROM events WHERE category='other' ORDER BY ts DESC LIMIT 2000").fetchall()
        heads = {}
        for r in other:
            w = r[0].split()
            if w:
                heads[w[0]] = heads.get(w[0], 0) + 1
        print("\n## Unclassified programs (add to rules.json categories)")
        for h, c in sorted(heads.items(), key=lambda kv: (-kv[1], kv[0]))[:10]:
            print(f"  {c:>4}  {h[:60]}")


def reclassify() -> None:
    rules = load_rules()
    with db() as con:
        for r in con.execute("SELECT rowid, command FROM events WHERE category!='distilled'").fetchall():
            con.execute("UPDATE events SET category=?, risk=? WHERE rowid=?", (*classify(r["command"], rules), r["rowid"]))
        order = [x[0] for x in RISKS] + ["read"]
        for t in con.execute("SELECT id FROM templates WHERE kind='command'").fetchall():
            rows = con.execute("SELECT category, risk FROM events WHERE template=?", (t["id"],)).fetchall()
            if rows:
                con.execute("UPDATE templates SET category=?, risk=? WHERE id=?",
                            (rows[-1]["category"], min((r["risk"] for r in rows), key=lambda x: order.index(x) if x in order else 0), t["id"]))
        refresh_catalog(con)
    print("reclassified")


def decide(ref: str, action: str, shown_hash: str | None = None) -> None:
    with db() as con:
        t = find(con, ref)
        path = script_path(t)
        if action == "show":
            text = script_text(t)
            print(f"# status={status(t)} file={path}\n# approve with: approve {t['id'][:8]} --hash {digest(text)[:12]}\n{text}", end="")
            return
        if action == "approve":
            text = script_text(t)
            # The hash ties approval to the exact text that was reviewed.
            if not shown_hash or len(shown_hash) < 12 or not digest(text).startswith(shown_hash):
                sys.exit("refusing: pass --hash from `show`; it changes whenever the script changes")
            write_atomic(path, text, 0o700)
            path.with_suffix(".sh.new").unlink(missing_ok=True)
            con.execute("UPDATE templates SET approved_hash=?, rejected=0, script_fail_streak=0, missed=0 WHERE id=?",
                        (digest(text), t["id"]))
        else:
            con.execute("UPDATE templates SET approved_hash=NULL, rejected=1 WHERE id=?", (t["id"],))
            path.unlink(missing_ok=True)
            path.with_suffix(".sh.new").unlink(missing_ok=True)
        refresh_catalog(con)
    print(f"{action}: {path}")


def log_error(where: str, e: Exception) -> None:
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (DATA / "errors.log").open("a") as f:
        f.write(f"{time.strftime('%F %T')} {where}: {type(e).__name__}: {redact(str(e))[0][:300]}\n")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    names = list(adapters.AGENTS)
    for name, text in (("hook", "read one hook event on stdin"), ("install", "add live monitoring hooks"),
                       ("uninstall", "remove those hooks")):
        sub.add_parser(name, help=text).add_argument("--agent", choices=list(HOOK_EVENTS), default="claude")
    p = sub.add_parser("sync", help="import new history from every agent")
    p.add_argument("--agent", choices=names, action="append")
    p.add_argument("--days", type=int)
    for name, text, default in (("sessions", "classify sessions", 15), ("calls", "calls per agent and tool", 12)):
        p = sub.add_parser(name, help=text)
        p.add_argument("-n", type=int, default=default)
        p.add_argument("--agent", choices=names)
    p = sub.add_parser("log", help="commands executed")
    p.add_argument("-n", type=int, default=30)
    p.add_argument("--session")
    p.add_argument("--agent", choices=names)
    p.add_argument("-f", "--follow", action="store_true")
    p = sub.add_parser("list", help="distilled scripts")
    p.add_argument("--status", choices=["candidate", "ready", "approved", "changed", "broken", "rejected"])
    p.add_argument("-n", type=int, default=30)
    sub.add_parser("review", help="self-improvement worklist")
    sub.add_parser("reclassify", help="re-apply rules.json to history")
    for name in ("show", "approve", "reject"):
        p = sub.add_parser(name)
        p.add_argument("id")
        if name == "approve":
            p.add_argument("--hash", required=True)
    a = ap.parse_args()
    os.umask(0o077)
    if a.cmd == "hook":
        try:
            hook(a.agent)
        except Exception as e:  # a monitor must never break the session
            log_error("hook", e)
    elif a.cmd in ("install", "uninstall"):
        set_hooks(a.cmd == "install", a.agent)
    elif a.cmd == "sync":
        sync(a.agent or names, a.days)
    elif a.cmd == "sessions":
        sessions_report(a.n, a.agent)
    elif a.cmd == "calls":
        calls_report(a.n, a.agent)
    elif a.cmd == "log":
        with contextlib.suppress(KeyboardInterrupt):
            log_report(a.n, a.session, a.follow, a.agent)
    elif a.cmd == "list":
        list_templates(a.status, a.n)
    elif a.cmd == "review":
        review()
    elif a.cmd == "reclassify":
        reclassify()
    else:
        decide(a.id, a.cmd, getattr(a, "hash", None))


if __name__ == "__main__":
    main()
