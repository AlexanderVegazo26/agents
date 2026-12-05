#!/usr/bin/env python3
"""Presence oracle and recall report: were the five known traps in the corpus, and did a cluster find them?

    python sdlc-suite/tools/harvest/recall.py [--store DIR] [--profile-root DIR]... [--allow ...]
        [--repo-root DIR] [--cutoff 2026-11-30T00:00:00Z] [--json]

Reads events.jsonl, clusters.jsonl, clusters.before-<cutoff>.jsonl (exit 2 when it
is missing: run `detect.py --before` first) and the raw allowlisted transcripts,
through audit.py's discovery and matching. Writes no file. Never prints matched
text: counts, ids and pointers only. The detectors do not import this module.

Each trap has exactly one state: found-as-cluster, in-corpus-not-clustered, or
not-in-corpus. A cluster finds a trap iff its evidence pointers that are also hits
of the trap span >= 2 distinct sessions; clusters from configured D5 rules never
count (KH-RC-03). The gate is PROPOSED and NOT CONFIRMED (KH-RC-05): pass when >= 3
of the in-corpus traps are found; fail when >= 3 are in the corpus and fewer than 3
are found; otherwise not-evaluable, which is never reported as pass.
"""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit  # noqa: E402
import hv_schema as sch  # noqa: E402

# trap id -> (description, pattern, where). where: "cr" command and result,
# "c" command only, "ps" command and result of PowerShell calls only.
QUERIES = {
    "T1": ("CRLF breaks agent registration",
           r"\bcrlf\b|\\r\\n|dos2unix|unix2dos|core\.autocrlf|eol_check\.py|agent type not found", "cr"),
    "T2": ("heredoc/sed/Edit collapse backslashes",
           r"chr\(92\)|invalid escape sequence|bad escape"
           r"|backslash(?:es)? (?:were |was |got |get )?(?:collapsed|stripped|lost|eaten|doubled)", "cr"),
    "T3": ("PowerShell 5.1 wraps native stderr",
           r"NativeCommandError|RemoteException|\$ErrorActionPreference", "ps"),
    "T4": ("node --check exits 0 on ESM", r"\bnode(?:\.exe)?\s+(?:--check|-c)\b", "c"),
    "T5": ("ffmpeg -n exits 0", r"\bffmpeg(?:\.exe)?\b[^|;&\n]*\s-n\b", "c"),
}
COMPILED = {k: re.compile(v[1], re.IGNORECASE) for k, v in QUERIES.items()}
STATES = ("found-as-cluster", "in-corpus-not-clustered", "not-in-corpus")


def block_hits(block, tool_names):
    """Trap ids hit by one content block: (c, r) per the query table."""
    hits = set()
    if not isinstance(block, dict):
        return hits
    bt = block.get("type")
    if bt == "tool_use" and block.get("name") in ("Bash", "PowerShell"):
        inp = block.get("input")
        c = inp.get("command") if isinstance(inp, dict) else None
        if isinstance(c, str):
            for k, rx in COMPILED.items():
                if QUERIES[k][2] == "ps" and block.get("name") != "PowerShell":
                    continue
                if rx.search(c):
                    hits.add(k)
    elif bt == "tool_result":
        content = block.get("content")
        if isinstance(content, list):
            content = "\n".join(i.get("text", "") for i in content
                                if isinstance(i, dict) and isinstance(i.get("text"), str))
        if isinstance(content, str):
            tool = tool_names.get(block.get("tool_use_id"))
            for k, rx in COMPILED.items():
                where = QUERIES[k][2]
                if where == "c":
                    continue
                if where == "ps" and tool != "PowerShell":
                    continue
                if rx.search(content):
                    hits.add(k)
    return hits


def scan_transcripts(roots, allow):
    """-> (hits, corpus). hits: trap -> {pointer: (session, ts)}. corpus: facts about the records."""
    hits = {k: {} for k in QUERIES}
    files, sessions, recs = set(), {}, []
    for _root, p, _parts, kind in audit.files(roots):
        if kind != "transcript":
            continue
        tool_names = {}
        for o, _label in audit.allowlisted_records(p, allow):
            msg = o.get("message")
            content = msg.get("content") if isinstance(msg, dict) else None
            ts, sid = o.get("timestamp"), o.get("sessionId")
            files.add(p)
            sessions.setdefault(sid, []).append(ts)
            recs.append((p, ts))
            if not isinstance(content, list):
                continue
            for idx, b in enumerate(content):
                if isinstance(b, dict) and b.get("type") == "tool_use" and isinstance(b.get("id"), str):
                    tool_names[b["id"]] = b.get("name")
                for trap in block_hits(b, tool_names):
                    hits[trap]["%s:%s#%d" % (sid, o.get("uuid"), idx)] = (sid, ts)
    return hits, {"files": files, "sessions": sessions, "recs": recs}


def ts_key(ts):
    head, _, frac = str(ts)[:-1].partition(".")
    return (head, frac.ljust(9, "0"))


def cluster_finds(cluster, hit_pointers):
    if cluster.get("origin") == "configured":
        return False
    inter = [p for p in cluster["evidence"] if p in hit_pointers]
    return len({p.partition(":")[0] for p in inter}) >= 2


def trap_state(hit_pointers, clusters):
    finders = [c for c in clusters if cluster_finds(c, hit_pointers)]
    if finders:
        return "found-as-cluster", finders
    return ("in-corpus-not-clustered" if hit_pointers else "not-in-corpus"), []


def gate(n_in_corpus, n_found):
    if n_in_corpus >= 3:
        return "pass" if n_found >= 3 else "fail"
    return "not-evaluable"


def evaluate(hits, clusters):
    """hits: trap -> {pointer: ...}. -> (per-trap dict, gate outcome)."""
    out = {}
    for trap in QUERIES:
        state, finders = trap_state(hits[trap], clusters)
        out[trap] = {
            "trap": QUERIES[trap][0], "state": state, "hits": len(hits[trap]),
            "pointers": sorted(hits[trap])[:5],
            "clusters": [{"id": c["id"], "detector": c["detector"],
                          "distinct_sessions": c["distinct_sessions"], "est_tokens": c["est_tokens"]}
                         for c in finders]}
    n_in = sum(1 for v in out.values() if v["state"] != "not-in-corpus")
    n_found = sum(1 for v in out.values() if v["state"] == "found-as-cluster")
    return out, {"in_corpus": n_in, "found": n_found, "outcome": gate(n_in, n_found)}


def read_clusters(path):
    with open(path, "rb") as fh:
        return [json.loads(l) for l in fh if l.strip()]


def events_corpus(events_path, cutoff=None):
    n, lo, hi = 0, None, None
    for _ln, e in sch.read_events(events_path):
        if cutoff is not None and ts_key(e["ts"]) >= cutoff:
            continue
        n += 1
        k = ts_key(e["ts"])
        lo = k if lo is None or k < lo else lo
        hi = k if hi is None or k > hi else hi
    fmt = lambda k: None if k is None else k[0] + ("." + k[1].rstrip("0") if k[1].strip("0") else "") + "Z"
    return {"events": n, "first_ts": fmt(lo), "last_ts": fmt(hi)}


def build_report(hits, corpus, clusters, events_path, cutoff_text):
    cutoff = ts_key(cutoff_text)
    passes = {}
    for label, flt in (("all", None), ("before-cutoff", cutoff)):
        h = {t: {p: v for p, v in d.items() if flt is None or (v[1] and ts_key(v[1]) < flt)}
             for t, d in hits.items()}
        sess = {s for s, tss in corpus["sessions"].items()
                if any(flt is None or (t and ts_key(t) < flt) for t in tss)}
        fls = {p for p, t in corpus["recs"] if flt is None or (t and ts_key(t) < flt)}
        traps, gate_ = evaluate(h, clusters[label])
        passes[label] = {"label": "uncontaminated" if label == "before-cutoff" else "all allowlisted records",
                         "traps": traps, "gate": gate_,
                         "corpus": dict(events_corpus(events_path, flt), parent_sessions=len(sess),
                                        files=len(fls))}
    return {"cutoff": cutoff_text, "passes": passes,
            "queries": {k: {"trap": v[0], "pattern": v[1], "on": v[2]} for k, v in QUERIES.items()}}


def render(rep):
    L = ["## Recall (KH-RC-01..05)", "",
         "Gate (PROPOSED, NOT CONFIRMED): pass = >= 3 in-corpus traps found as clusters; "
         "fail = >= 3 in corpus but < 3 found; not-evaluable = < 3 in corpus. "
         "Cutoff for the uncontaminated split: %s." % rep["cutoff"], "",
         "### Presence queries (case-insensitive; on: c = command, r = result, ps = PowerShell calls only)", ""]
    for k, q in rep["queries"].items():
        L.append("- %s %s (on %s): `%s`" % (k, q["trap"], q["on"], q["pattern"]))
    for name, ps in rep["passes"].items():
        c, g = ps["corpus"], ps["gate"]
        L += ["", "### Pass: %s (%s)" % (name, ps["label"]), "",
              "Corpus: %d allowlisted parent sessions, %d files, %d events, %s to %s." % (
                  c["parent_sessions"], c["files"], c["events"], c["first_ts"] or "n/a", c["last_ts"] or "n/a"),
              "", "| Trap | State | Hits | Clusters (id, detector, distinct_sessions, est_tokens) |",
              "|---|---|---|---|"]
        for t, v in ps["traps"].items():
            cl = "; ".join("%s %s %d %d" % (x["id"], x["detector"], x["distinct_sessions"], x["est_tokens"])
                           for x in v["clusters"]) or "-"
            L.append("| %s %s | %s | %d | %s |" % (t, v["trap"], v["state"], v["hits"], cl))
        L += ["", "Evidence pointers (first 5 per trap):"]
        for t, v in ps["traps"].items():
            L.append("- %s: %s" % (t, ", ".join(v["pointers"]) or "none"))
        L += ["", "Traps in corpus: %d; found as clusters: %d. **Gate outcome: %s**" % (
            g["in_corpus"], g["found"], g["outcome"])]
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Recall report over the harvest store.")
    audit.add_args(ap)
    ap.add_argument("--store")
    ap.add_argument("--cutoff", default="2026-11-30T00:00:00Z")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", a.cutoff):
        ap.error("--cutoff must look like 2026-11-30T00:00:00Z")
    store = Path(a.store) if a.store else Path(__file__).resolve().parents[3] / ".claude" / "harvest"
    stamp = re.sub(r"[-:]", "", a.cutoff)
    before = store / ("clusters.before-%s.jsonl" % stamp)
    if not before.exists():
        print("[recall] %s missing: run detect.py --before %s first" % (before.name, a.cutoff),
              file=sys.stderr)
        return 2
    try:
        roots, allow = audit.build_inputs(a)
        clusters = {"all": read_clusters(store / "clusters.jsonl"),
                    "before-cutoff": read_clusters(before)}
        hits, corpus = scan_transcripts(roots, allow)
        rep = build_report(hits, corpus, clusters, store / "events.jsonl", a.cutoff)
    except (OSError, ValueError, sch.EventsError) as e:
        print("[recall] failed: %s" % type(e).__name__, file=sys.stderr)
        return 2
    sys.stdout.write(json.dumps(rep, sort_keys=True, indent=1) + "\n" if a.json else render(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
