#!/usr/bin/env python3
"""Independent oracle for the privacy line and the coverage denominator.

    python sdlc-suite/tools/harvest/audit.py [--profile-root DIR]... [--allow PATH[=LABEL]]...
        [--repo-root DIR] [--events FILE] [--born-before EPOCH]

This module imports NOTHING from the harvest package. It re-implements, on purpose
and from the plan's text rather than from ingest's code, profile discovery, the
journal rule, the transcript path shapes, allowlist matching, labels and worktree
root resolution, so that a mistake in ingest cannot hide in the check that is meant
to catch it (KH-IN-05, KH-IN-07). Reading ingest's run report as DATA (for the
--born-before epoch) is allowed; importing it is not.

Prints JSON: allowlisted_transcripts, allowlisted_parent_sessions, allowlisted_pairs,
nontranscript_files, events_checked, events_outside_pairs, birthtime_filter.
Exits 0, or 2 on a usage or IO error. Local, stdlib only, read-only.
"""

import argparse
import fnmatch
import json
import os
import posixpath
import re
import sys
from pathlib import Path

UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
LABEL = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
FOLD = os.name == "nt"


def repo_root(start):
    start = Path(start)
    git = start / ".git"
    if git.is_file():
        try:
            first = git.read_text(encoding="utf-8", errors="replace").splitlines()[0]
        except (OSError, IndexError):
            return start
        if first.startswith("gitdir:"):
            x = first[7:].strip().replace("\\", "/")
            i = x.find("/.git/worktrees/")
            if i >= 0:
                return Path(x[:i])
    return start


def default_roots(home):
    roots = [Path(home) / ".claude"]
    sess = Path(home) / ".claude-swap-backup" / "sessions"
    if sess.is_dir():
        roots += sorted(p for p in sess.iterdir() if p.is_dir())
    return roots


def default_allow(root):
    root = str(root)
    return [(root, "repo"), (root + "/nawi", "nawi"), (root + "/prototypes", "prototypes")]


def parse_allow(items):
    out = []
    for i, item in enumerate(items, start=1):
        path, label = item, "allow%d" % i
        if "=" in item:
            path, _, label = item.rpartition("=")
        if not LABEL.match(label):
            raise ValueError("bad label")
        out.append((path, label))
    return out


def norm(p):
    p = str(p).replace("\\", "/")
    p = posixpath.normpath(p)
    if len(p) > 1:
        p = p.rstrip("/")
    return p.casefold() if FOLD else p


def match(cwd, allow):
    if not isinstance(cwd, str):
        return None
    c = norm(cwd)
    best = None
    for path, label in allow:
        e = norm(path)
        if c == e or c.startswith(e + "/"):
            if best is None or len(e) > best[0]:
                best = (len(e), label)
    return best[1] if best else None


def classify(parts):
    n = len(parts)
    if n == 6 and parts[2] == "subagents" and parts[3] == "workflows" and parts[5] == "journal.jsonl":
        return "journal"
    if n == 2 and parts[1].endswith(".jsonl") and UUID.match(parts[1][:-6]):
        return "transcript"
    if (n == 4 and UUID.match(parts[1]) and parts[2] == "subagents"
            and fnmatch.fnmatchcase(parts[3], "agent-*.jsonl")):
        return "transcript"
    if (n == 6 and UUID.match(parts[1]) and parts[2] == "subagents" and parts[3] == "workflows"
            and fnmatch.fnmatchcase(parts[5], "agent-*.jsonl")):
        return "transcript"
    return "other"


def _link(p):
    j = getattr(os.path, "isjunction", None)
    return os.path.islink(p) or bool(j and j(p))


def files(roots, born_before=None):
    """Yield (root, abs_path, parts, kind) for every *.jsonl under <root>/projects, skipping links."""
    for root in roots:
        projects = os.path.join(str(root), "projects")
        for dp, dn, fn in os.walk(projects, followlinks=False):
            dn[:] = sorted(d for d in dn if not _link(os.path.join(dp, d)))
            for f in sorted(fn):
                if not f.endswith(".jsonl"):
                    continue
                p = os.path.join(dp, f)
                if _link(p):
                    continue
                if born_before is not None:
                    b = getattr(os.stat(p), "st_birthtime", None)
                    if b is not None and b > born_before:
                        continue
                parts = tuple(os.path.relpath(p, projects).replace(os.sep, "/").split("/"))
                yield root, p, parts, classify(parts)


def allowlisted_records(path, allow):
    """Yield (record, label) for user/assistant records whose own cwd is allowlisted."""
    with open(path, "rb") as fh:
        for raw in fh:
            try:
                o = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(o, dict) or o.get("type") not in ("user", "assistant"):
                continue
            label = match(o.get("cwd"), allow)
            if label is not None:
                yield o, label


def compute(roots, allow, born_before=None, events=None):
    transcripts = 0
    nontrans = 0
    sessions = set()
    pairs = set()
    for _root, p, _parts, kind in files(roots, born_before):
        if kind == "journal":
            nontrans += 1
            continue
        if kind != "transcript":
            continue
        got = False
        for o, label in allowlisted_records(p, allow):
            got = True
            pairs.add((o.get("sessionId"), label))
            sessions.add(o.get("sessionId"))
        transcripts += 1 if got else 0
    rep = {"allowlisted_transcripts": transcripts, "allowlisted_parent_sessions": len(sessions),
           "allowlisted_pairs": len(pairs), "nontranscript_files": nontrans,
           "events_checked": 0, "events_outside_pairs": 0,
           "birthtime_filter": "unavailable"}
    if born_before is not None:
        rep["birthtime_filter"] = "applied" if hasattr(os.stat("."), "st_birthtime") else "unavailable"
    if events:
        with open(events, "rb") as fh:
            for raw in fh:
                e = json.loads(raw)
                rep["events_checked"] += 1
                if (e.get("session"), e.get("project")) not in pairs:
                    rep["events_outside_pairs"] += 1
    return rep


def build_inputs(a):
    script_root = Path(__file__).resolve().parents[3]
    root = Path(a.repo_root) if a.repo_root else repo_root(script_root)
    roots = [Path(p) for p in a.profile_root] if a.profile_root else default_roots(Path.home())
    allow = parse_allow(a.allow) if a.allow else default_allow(root)
    return roots, allow


def add_args(ap):
    ap.add_argument("--profile-root", action="append", default=[])
    ap.add_argument("--allow", action="append", default=[])
    ap.add_argument("--repo-root")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Independent audit of the harvest privacy line.")
    add_args(ap)
    ap.add_argument("--events")
    ap.add_argument("--born-before", type=float)
    a = ap.parse_args(argv)
    try:
        roots, allow = build_inputs(a)
        rep = compute(roots, allow, a.born_before, a.events)
    except (OSError, ValueError) as e:
        print("[audit] failed: %s" % type(e).__name__, file=sys.stderr)
        return 2
    print(json.dumps(rep, sort_keys=True, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
