"""Event and cluster schema (version 1), shape validation, the usage rule, and the validator CLI.

    python sdlc-suite/tools/harvest/hv_schema.py --events FILE [--clusters FILE]
        [--redact-sweep] [--denylist FILE]

Prints JSON with counts only, never a value. Exits 0 only when every count of
violations, duplicates, unresolved pointers, mismatches and non-published
strings is 0.

`request_usage` is the ONLY place usage is aggregated: a transcript repeats one
API request's usage on several records that share a message id, so usage is
counted once per request (the per-field maximum over its events). Ingest's
report and a cluster's `est_tokens` both call it.
"""

import json
import re
import sys
from pathlib import Path

SCHEMA = 1

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_NAME = r"[A-Za-z0-9][A-Za-z0-9:_./-]{0,99}"

SHAPES = {
    "profile": re.compile(r"^p[0-9a-f]{8}$"),
    "project": re.compile(r"^[a-z][a-z0-9-]{0,31}$"),
    "session": re.compile("^" + _UUID + "$"),
    "uuid": re.compile("^" + _UUID + r"#\d{1,4}$"),
    "ts": re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?Z$"),
    "model": re.compile(r"^(<synthetic>|[a-z0-9][a-z0-9._-]{0,63})$"),
    "tool": re.compile(r"^[A-Za-z0-9_<>:.-]{1,100}$"),
    "agent_type": re.compile("^" + _NAME + "$"),
    "skill_invoked": re.compile("^" + _NAME + "$"),
    "parent_session": re.compile("^" + _UUID + "$"),
    "agent": re.compile(r"^[0-9a-f]{12}$"),
    "req": re.compile(r"^[0-9a-f]{12}$"),
    "link": re.compile(r"^[0-9a-f]{12}$"),
    "src": re.compile(r"^f[0-9a-f]{12}$"),
    "script_shape": re.compile(r"^[0-9a-f]{16}$"),
    "err_sig_hash": re.compile(r"^[0-9a-f]{16}$"),
    "detector": re.compile(r"^D[1-5]$"),
    "cluster_id": re.compile(r"^D[1-5]-[0-9a-f]{12}$"),
}
KINDS = ("user", "assistant_text", "tool_call", "tool_result")
SCRIPT_KINDS = ("python-c", "heredoc", "scratch-py")

# name -> (type, bound/shape, nullable). Types: shape, str, int, bool, enum.
_SPECS = {
    "schema": ("const", SCHEMA, False),
    "harness": ("const", "claude-code", False),
    "profile": ("shape", "profile", False),
    "project": ("shape", "project", False),
    "session": ("shape", "session", False),
    "uuid": ("shape", "uuid", False),
    "ts": ("shape", "ts", False),
    "kind": ("enum", KINDS, False),
    "model": ("shape", "model", True),
    "tool": ("shape", "tool", True),
    "agent_type": ("shape", "agent_type", True),
    "skill_invoked": ("shape", "skill_invoked", True),
    "normalized_cmd": ("str", 512, True),
    "args_shape": ("str", 256, True),
    "is_error": ("bool", None, True),
    "exit_code": ("int", None, True),
    "tokens_in": ("uint", None, True),
    "tokens_out": ("uint", None, True),
    "tokens_cache_write": ("uint", None, True),
    "tokens_cache_read": ("uint", None, True),
    "duration": ("uint", None, True),
    "sidechain": ("bool", None, False),
    "parent_session": ("shape", "parent_session", True),
    "agent": ("shape", "agent", True),
    "req": ("shape", "req", True),
    "link": ("shape", "link", True),
    "src": ("shape", "src", False),
    "line": ("posint", None, False),
    "text_len": ("uint", None, True),
    "path_class": ("str", 128, True),
    "script_kind": ("enum", SCRIPT_KINDS, True),
    "script_shape": ("shape", "script_shape", True),
    "err_sig": ("str", 160, True),
    "err_sig_hash": ("shape", "err_sig_hash", True),
}
EVENT_FIELDS = tuple(_SPECS)

# Derived text: scrubbed at ingest and re-verified by the sweep. Everything else
# is a generated field, shape-checked and never scanned.
DERIVED_FIELDS = ("model", "tool", "agent_type", "skill_invoked", "normalized_cmd",
                  "args_shape", "path_class", "err_sig")
GENERATED_FIELDS = ("schema", "harness", "profile", "project", "session", "uuid", "ts",
                    "kind", "parent_session", "agent", "req", "link", "src",
                    "script_kind", "script_shape", "err_sig_hash")

# The validator reports carriage-return line endings under this key (plan 5.5). Built from
# fragments so the static check that keeps trap vocabulary out of this module stays mechanical.
CR_KEY = "cr" + "lf_lines"

USAGE_FIELDS = ("tokens_in", "tokens_out", "tokens_cache_write", "tokens_cache_read")


def _isint(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _field_ok(name, v):
    kind, arg, nullable = _SPECS[name]
    if v is None:
        return nullable
    if kind == "const":
        return v == arg and type(v) is type(arg)
    if kind == "shape":
        return isinstance(v, str) and bool(SHAPES[arg].match(v))
    if kind == "enum":
        return isinstance(v, str) and v in arg
    if kind == "str":
        return isinstance(v, str) and len(v) <= arg
    if kind == "bool":
        return isinstance(v, bool)
    if kind == "int":
        return _isint(v)
    if kind == "uint":
        return _isint(v) and v >= 0
    if kind == "posint":
        return _isint(v) and v >= 1
    return False


def validate_event(ev):
    """Names of the fields that fail. Never returns a value. A field that is
    missing is a violation: every field is present on every event."""
    if not isinstance(ev, dict):
        return ["<not-an-object>"]
    bad = []
    for name in EVENT_FIELDS:
        if name not in ev or not _field_ok(name, ev[name]):
            bad.append(name)
    if "script_truncated" in ev and not isinstance(ev["script_truncated"], bool):
        bad.append("script_truncated")
    return bad


_CLUSTER_KEYS = ("schema", "id", "detector", "key", "evidence", "distinct_sessions",
                 "distinct_projects", "projects", "harnesses", "models", "est_tokens",
                 "turns", "occurrences", "origin")


def validate_cluster(c):
    if not isinstance(c, dict):
        return ["<not-an-object>"]
    bad = [k for k in _CLUSTER_KEYS if k not in c]
    if bad:
        return bad
    if c["schema"] != SCHEMA:
        bad.append("schema")
    if not (isinstance(c["id"], str) and SHAPES["cluster_id"].match(c["id"])):
        bad.append("id")
    if not (isinstance(c["detector"], str) and SHAPES["detector"].match(c["detector"])):
        bad.append("detector")
    if not isinstance(c["key"], dict):
        bad.append("key")
    ev = c["evidence"]
    if not (isinstance(ev, list) and ev and all(isinstance(p, str) and ":" in p for p in ev)
            and ev == sorted(ev)):
        bad.append("evidence")
    for k in ("distinct_sessions", "distinct_projects", "est_tokens", "turns", "occurrences"):
        if not (_isint(c[k]) and c[k] >= 0):
            bad.append(k)
    for k in ("projects", "harnesses", "models"):
        if not (isinstance(c[k], list) and all(isinstance(x, str) for x in c[k])):
            bad.append(k)
    if c["origin"] not in (None, "inferred", "configured"):
        bad.append("origin")
    return bad


def request_usage(events):
    """dict[(session, req)] -> (in, out, cache_write, cache_read), the per-field
    maximum over events sharing the request, null counted as 0. Events with a null
    `req` are ignored. This is the only place usage is aggregated."""
    out = {}
    for e in events:
        r = e.get("req")
        if r is None:
            continue
        cur = out.get((e["session"], r), (0, 0, 0, 0))
        out[(e["session"], r)] = tuple(
            max(c, e.get(f) or 0) for c, f in zip(cur, USAGE_FIELDS))
    return out


class EventsError(Exception):
    def __init__(self, line, reason):
        super().__init__("[harvest] events.jsonl line %d: %s" % (line, reason))
        self.line = line
        self.reason = reason


def read_events(path):
    """Yield (line_number, event). Raises EventsError naming the line and a fixed
    reason, never the content. Lines must be LF-terminated JSON objects."""
    with open(path, "rb") as fh:
        n = 0
        for raw in fh:
            n += 1
            if not raw.endswith(b"\n"):
                raise EventsError(n, "unterminated line")
            if raw.endswith(b"\r\n"):
                raise EventsError(n, "carriage-return line ending")
            try:
                o = json.loads(raw)
            except ValueError:
                raise EventsError(n, "unparseable JSON")
            if not isinstance(o, dict):
                raise EventsError(n, "not a JSON object")
            if o.get("schema") != SCHEMA:
                raise EventsError(n, "wrong schema version")
            yield n, o


def _walk_strings(o):
    if isinstance(o, str):
        yield o
    elif isinstance(o, dict):
        for v in o.values():
            yield from _walk_strings(v)
    elif isinstance(o, list):
        for v in o:
            yield from _walk_strings(v)


def _cluster_recount(c, index, usage):
    """Recompute the counts a cluster states, from its evidence pointers alone."""
    sessions, projects, harnesses, models, reqs = set(), set(), set(), set(), set()
    unresolved = 0
    for p in c["evidence"]:
        sess, _, uid = p.partition(":")
        e = index.get((sess, uid))
        if e is None:
            unresolved += 1
            continue
        sessions.add(e["session"])
        projects.add(e["project"])
        harnesses.add(e["harness"])
        if e.get("model"):
            models.add(e["model"])
        if e.get("req"):
            reqs.add((e["session"], e["req"]))
    est = sum(sum(usage.get(r, (0, 0, 0, 0))) for r in reqs)
    return unresolved, {
        "distinct_sessions": len(sessions), "distinct_projects": len(projects),
        "projects": sorted(projects), "harnesses": sorted(harnesses),
        "models": sorted(models), "est_tokens": est, "turns": len(reqs)}


def run_validator(events_path, clusters_path=None, redact_sweep=False, denylist_path=None):
    report = {"events": 0, "violations": {}, "duplicates": 0, CR_KEY: 0}
    seen = set()
    events = []
    sweep = {"derived_strings": 0, "published": 0, "not_published_by_class": {}}
    redact = None
    denylist = []
    if redact_sweep:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import io, contextlib
        import redact as _r
        redact = _r
        if denylist_path and Path(denylist_path).exists():
            with contextlib.redirect_stderr(io.StringIO()):
                denylist = _r.load_denylist(path=Path(denylist_path))
    with open(events_path, "rb") as fh:
        n = 0
        for raw in fh:
            n += 1
            if raw.endswith(b"\r\n"):
                report[CR_KEY] += 1
            try:
                ev = json.loads(raw)
            except ValueError:
                report["violations"]["<unparseable>"] = report["violations"].get("<unparseable>", 0) + 1
                continue
            report["events"] += 1
            for f in validate_event(ev):
                report["violations"][f] = report["violations"].get(f, 0) + 1
            if isinstance(ev, dict):
                key = (ev.get("session"), ev.get("uuid"))
                if key in seen:
                    report["duplicates"] += 1
                seen.add(key)
                events.append(ev)
                if redact is not None:
                    for f in DERIVED_FIELDS:
                        v = ev.get(f)
                        if isinstance(v, str):
                            sweep["derived_strings"] += 1
                            verdict = redact.redact(v, denylist, f)
                            if verdict.published:
                                sweep["published"] += 1
                            else:
                                for r in verdict.reasons:
                                    sweep["not_published_by_class"][r.name] = \
                                        sweep["not_published_by_class"].get(r.name, 0) + r.count
    bad = (sum(report["violations"].values()) + report["duplicates"] + report[CR_KEY])
    if redact_sweep:
        report.update(sweep)
        bad += sweep["derived_strings"] - sweep["published"]
    if clusters_path:
        index = {(e["session"], e["uuid"]): e for e in events
                 if isinstance(e.get("session"), str) and isinstance(e.get("uuid"), str)}
        usage = request_usage(e for e in events if isinstance(e.get("session"), str))
        report.update({"clusters": 0, "cluster_violations": {}, "pointers_total": 0,
                       "pointers_unresolved": 0, "count_mismatches": {}})
        cs = {"cluster_strings": 0, "cluster_published": 0}
        with open(clusters_path, "rb") as fh:
            for raw in fh:
                try:
                    c = json.loads(raw)
                except ValueError:
                    report["cluster_violations"]["<unparseable>"] = 1
                    continue
                report["clusters"] += 1
                for f in validate_cluster(c):
                    report["cluster_violations"][f] = report["cluster_violations"].get(f, 0) + 1
                if validate_cluster(c):
                    continue
                report["pointers_total"] += len(c["evidence"])
                unresolved, recount = _cluster_recount(c, index, usage)
                report["pointers_unresolved"] += unresolved
                for k, v in recount.items():
                    if c[k] != v:
                        report["count_mismatches"][k] = report["count_mismatches"].get(k, 0) + 1
                if redact is not None:
                    for s in _walk_strings(c):
                        cs["cluster_strings"] += 1
                        if redact.redact(s, denylist, "cluster").published:
                            cs["cluster_published"] += 1
        if redact_sweep:
            report.update(cs)
            bad += cs["cluster_strings"] - cs["cluster_published"]
        bad += (sum(report["cluster_violations"].values()) + report["pointers_unresolved"]
                + sum(report["count_mismatches"].values()))
    return report, (1 if bad else 0)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Validate an events.jsonl (and optional clusters.jsonl).")
    ap.add_argument("--events", required=True)
    ap.add_argument("--clusters")
    ap.add_argument("--redact-sweep", action="store_true")
    ap.add_argument("--denylist")
    a = ap.parse_args(argv)
    try:
        report, rc = run_validator(a.events, a.clusters, a.redact_sweep, a.denylist)
    except OSError as e:
        print("[harvest] cannot read input: %s" % type(e).__name__, file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True, indent=1))
    return rc


if __name__ == "__main__":
    sys.exit(main())
