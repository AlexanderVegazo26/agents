#!/usr/bin/env python3
"""Detectors D1-D5 over the harvest event store. Reads events.jsonl, writes clusters.jsonl.

    python sdlc-suite/tools/harvest/detect.py [--store DIR] [--before ISO8601Z]
        [--min-sessions N] [--d1-min-sessions N] [--d5-threshold F]
        [--d5-min-sessions N] [--d5-rules FILE]

Pure, deterministic, no model, no network, stdlib only. The detectors read only
events.jsonl (and this module imports only hv_schema, hv_store and redact); a
malformed or wrong-schema line exits 2 naming the line, never its content.

Detectors
    D1 repeated sequences: a contiguous n-gram (2 <= n <= 8) of normalised tool
       calls seen in >= --d1-min-sessions distinct parent sessions, closed-pattern
       pruned (an n-gram is dropped when a longer one extending it has the same
       session set), all-identical n-grams dropped.
    D2 no branching: an action whose results differ (is_error / exit_code / error
       signature) across occurrences but which is always followed by the same next
       action. Sequences whose results never vary belong to D1.
    D3 inline scripts: tool calls carrying the same (script_kind, script_shape).
    D4 error-to-fix loops: an error signature followed by the same normalised next
       action in >= --min-sessions sessions. Grouped by (signature, next action).
    D5 forgotten checks: a shell command that follows edits to a path class in at
       least --d5-threshold of the sessions that edit it, yet is missing in >= 1 of
       them. Rules derived from the data carry origin 'inferred'; rules given with
       --d5-rules carry origin 'configured' and are never counted as rediscovered.

A distinct session is the PARENT session id (sidechain transcripts fold into it).
Floors: no cluster below --min-sessions (>= 2), no D1 cluster below
--d1-min-sessions (>= 3).

est_tokens (the method, stated once): the sum, over the distinct (session, req)
pairs among a cluster's evidence events, of in + out + cache_write + cache_read
taken from hv_schema.request_usage(). Each API request is counted at most once per
cluster; events with no req contribute nothing; no constant or estimate is used.
The figure covers the whole request, so it overstates the cost of a pattern that
shared its request with other work.

Exit codes: 0 success (including 0 clusters; the output file then exists and is
empty); 1 a cluster string failed the redact() verification (that cluster is not
written); 2 input missing, unreadable or malformed; 3 redactor selftest failed.
"""

import argparse
import bisect
import hashlib
import json
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hv_schema as sch  # noqa: E402
import hv_store as sto  # noqa: E402
import redact  # noqa: E402

EDIT_TOOLS = ("Edit", "Write", "NotebookEdit")
SHELL_TOOLS = ("Bash", "PowerShell")
_CUTOFF = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def ts_key(ts):
    """Orderable key for an ISO timestamp with a variable-length fraction."""
    head, _, frac = ts[:-1].partition(".")
    return (head, frac.ljust(9, "0"))


def _blk(e):
    return int(e["uuid"].rsplit("#", 1)[1])


def pointer(e):
    return e["session"] + ":" + e["uuid"]


class Detect:
    def __init__(self, events, usage, min_sessions, d1_min, d5_thr, d5_min, d5_rules):
        self.events = events
        self.usage = usage
        self.min_s = min_sessions
        self.d1_min = d1_min
        self.d5_thr = d5_thr
        self.d5_min = d5_min
        self.d5_rules = d5_rules
        streams = defaultdict(list)
        for e in events:
            streams[e["src"]].append(e)
        self.streams = {}
        for src, evs in streams.items():
            evs.sort(key=lambda e: (e["line"], _blk(e)))
            self.streams[src] = evs
        self.order = sorted(self.streams)
        self.actions = {}
        self.results = {}
        self.calls = {}
        for src in self.order:
            acts = []
            for e in self.streams[src]:
                if e["kind"] == "tool_call" and e["normalized_cmd"] is not None:
                    acts.append(e)
                    if e["link"]:
                        self.calls.setdefault((src, e["link"]), e)
                elif e["kind"] == "tool_result" and e["link"]:
                    self.results.setdefault((src, e["link"]), e)
            self.actions[src] = acts

    # --------------------------------------------------------------- cluster
    def cluster(self, det, key, evs, occurrences, floor, origin=None):
        uniq = {}
        for e in evs:
            uniq[pointer(e)] = e
        if not uniq:
            return None
        sessions = {e["session"] for e in uniq.values()}
        if len(sessions) < floor:
            return None
        projects = sorted({e["project"] for e in uniq.values()})
        reqs = {(e["session"], e["req"]) for e in uniq.values() if e["req"]}
        c = {
            "schema": sch.SCHEMA,
            "id": "%s-%s" % (det, hashlib.sha256(json.dumps(
                key, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:12]),
            "detector": det, "key": key, "evidence": sorted(uniq),
            "distinct_sessions": len(sessions), "distinct_projects": len(projects),
            "projects": projects,
            "harnesses": sorted({e["harness"] for e in uniq.values()}),
            "models": sorted({e["model"] for e in uniq.values() if e["model"]}),
            "est_tokens": sum(sum(self.usage.get(r, (0, 0, 0, 0))) for r in reqs),
            "turns": len(reqs), "occurrences": occurrences, "origin": origin,
        }
        return c

    # -------------------------------------------------------------------- D1
    def d1(self):
        floor = max(self.d1_min, self.min_s)
        keep = {}
        for n in range(2, 9):
            grams = {}
            for src in self.order:
                acts = self.actions[src]
                if len(acts) < n:
                    continue
                cmds = [a["normalized_cmd"] for a in acts]
                sess = acts[0]["session"]
                for i in range(len(cmds) - n + 1):
                    g = tuple(cmds[i:i + n])
                    s = grams.get(g)
                    if s is None:
                        grams[g] = {sess}
                    else:
                        s.add(sess)
            keep[n] = {g: s for g, s in grams.items() if len(s) >= floor and len(set(g)) > 1}
        dominated = set()
        for n in range(2, 8):
            for g1, s1 in keep[n + 1].items():
                for p in (g1[:-1], g1[1:]):
                    if p in keep[n] and keep[n][p] == s1:
                        dominated.add(p)
        out = []
        for n in range(2, 9):
            want = {g for g in keep[n] if g not in dominated}
            if not want:
                continue
            occ = defaultdict(list)
            for src in self.order:
                acts = self.actions[src]
                if len(acts) < n:
                    continue
                cmds = [a["normalized_cmd"] for a in acts]
                for i in range(len(cmds) - n + 1):
                    g = tuple(cmds[i:i + n])
                    if g in want:
                        occ[g].append(acts[i:i + n])
            if n == 8:
                out.extend(self._d1_chains(occ, keep[8], floor))
                continue
            for g, lst in occ.items():
                c = self.cluster("D1", {"ngram": list(g)}, [e for o in lst for e in o],
                                 len(lst), floor)
                if c:
                    out.append(c)
        return out

    def _d1_chains(self, occ, sess8, floor):
        """Merge overlapping 8-grams into one cluster per longer pattern.

        A pattern of 9+ calls shows up as several 8-grams, each shifted by one,
        all with the same session set; closed-pattern pruning cannot merge them
        because n stops at 8. Here g1 -> g2 when g2 continues g1 by one call and
        both have the same sessions; each maximal chain becomes one cluster whose
        ngram is the full sequence and whose evidence is the union.
        """
        grams = sorted(occ)
        by_prefix = defaultdict(list)
        for g in grams:
            by_prefix[g[:-1]].append(g)
        nxt, has_pred = {}, set()
        for g in grams:
            cands = [h for h in by_prefix.get(g[1:], ()) if h != g and sess8[h] == sess8[g]]
            if len(cands) == 1:
                nxt[g] = cands[0]
                has_pred.add(cands[0])
        out, used = [], set()
        starts = [g for g in grams if g not in has_pred]
        rest = [g for g in grams if g in has_pred]  # reached from a start, or on a cycle
        for g in starts + rest:
            if g in used:
                continue
            chain = [g]
            used.add(g)
            while chain[-1] in nxt and nxt[chain[-1]] not in used:
                chain.append(nxt[chain[-1]])
                used.add(chain[-1])
            seq = list(chain[0]) + [h[-1] for h in chain[1:]]
            evs = [e for h in chain for o in occ[h] for e in o]
            c = self.cluster("D1", {"ngram": seq}, evs, min(len(occ[h]) for h in chain), floor)
            if c:
                out.append(c)
        return out

    # -------------------------------------------------------------------- D2
    def d2(self):
        occ = defaultdict(list)
        for src in self.order:
            acts = self.actions[src]
            for i in range(len(acts) - 1):
                a = acts[i]
                res = self.results.get((src, a["link"])) if a["link"] else None
                if res is not None:
                    occ[a["normalized_cmd"]].append((a, res, acts[i + 1]))
        out = []
        for cmd, lst in occ.items():
            variants = {(r["is_error"], r["exit_code"], r["err_sig_hash"]) for _, r, _ in lst}
            nexts = {b["normalized_cmd"] for _, _, b in lst}
            if len(variants) < 2 or len(nexts) != 1:
                continue
            evs = [e for t in lst for e in t]
            c = self.cluster("D2", {"a": cmd, "b": next(iter(nexts)),
                                    "result_variants": len(variants)}, evs, len(lst), self.min_s)
            if c:
                out.append(c)
        return out

    # -------------------------------------------------------------------- D3
    def d3(self):
        groups = defaultdict(list)
        for src in self.order:
            for e in self.streams[src]:
                if e["kind"] == "tool_call" and e["script_shape"] is not None:
                    groups[(e["script_kind"], e["script_shape"])].append(e)
        out = []
        for (kind, shape), evs in groups.items():
            c = self.cluster("D3", {"script_kind": kind, "script_shape": shape}, evs, len(evs),
                             self.min_s)
            if c:
                out.append(c)
        return out

    # -------------------------------------------------------------------- D4
    def d4(self):
        groups = defaultdict(list)
        for src in self.order:
            acts = self.actions[src]
            pos = [(a["line"], _blk(a)) for a in acts]
            for e in self.streams[src]:
                if e["kind"] != "tool_result" or e["err_sig_hash"] is None:
                    continue
                i = bisect.bisect_right(pos, (e["line"], _blk(e)))
                if i >= len(acts):
                    continue
                call = self.calls.get((src, e["link"])) if e["link"] else None
                groups[(e["err_sig_hash"], acts[i]["normalized_cmd"])].append(
                    (call, e, acts[i]))
        out = []
        for (h, fix), lst in groups.items():
            sig = min(e["err_sig"] for _, e, _ in lst if e["err_sig"] is not None) \
                if any(e["err_sig"] is not None for _, e, _ in lst) else ""
            evs = [x for t in lst for x in t if x is not None]
            c = self.cluster("D4", {"err_sig_hash": h, "err_sig": sig, "fix": fix}, evs,
                             len(lst), self.min_s)
            if c:
                out.append(c)
        return out

    # -------------------------------------------------------------------- D5
    def d5(self):
        per = defaultdict(list)
        for e in self.events:
            if e["kind"] == "tool_call" and (
                    (e["tool"] in EDIT_TOOLS and e["path_class"] is not None)
                    or (e["tool"] in SHELL_TOOLS and e["normalized_cmd"] is not None)):
                per[e["session"]].append(e)
        first_edit = {}
        kpos = {}
        for s, evs in per.items():
            evs.sort(key=lambda e: (ts_key(e["ts"]), e["src"], e["line"], _blk(e)))
            fe, kp = {}, defaultdict(list)
            for i, e in enumerate(evs):
                if e["tool"] in EDIT_TOOLS:
                    fe.setdefault(e["path_class"], (i, e))
                else:
                    kp[e["normalized_cmd"]].append((i, e))
            first_edit[s], kpos[s] = fe, kp
        sessions_p = defaultdict(set)
        for s, fe in first_edit.items():
            for p in fe:
                sessions_p[p].add(s)
        follow = defaultdict(set)
        for s in sorted(per):
            for k, plist in kpos[s].items():
                last = plist[-1][0]
                for p, (pos, _e) in first_edit[s].items():
                    if last > pos:
                        follow[(p, k)].add(s)
        out = []

        def emit(p, k, origin, thr_applies):
            S = sessions_p.get(p, set())
            fs = follow.get((p, k), set())
            if not S:
                return
            rate = len(fs) / len(S)
            missing = sorted(S - fs)
            if not missing:
                return
            if thr_applies and not (len(S) >= self.d5_min and self.d5_thr <= rate < 1):
                return
            evs = []
            for s in sorted(S):
                pos, e = first_edit[s][p]
                evs.append(e)
                plist = kpos[s].get(k, [])
                for i, ke in plist:
                    if i > pos:
                        evs.append(ke)
                        break
            key = {"path_class": p, "check": k, "origin": origin, "rate": round(rate, 4),
                   "sessions_with_edit": len(S), "missing_sessions": missing}
            c = self.cluster("D5", key, evs, len(S), self.min_s, origin)
            if c:
                out.append(c)

        for (p, k) in sorted(follow):
            emit(p, k, "inferred", True)
        for rule in self.d5_rules:
            emit(rule["path_class"], rule["check"], "configured", False)
        return out

    def run(self):
        clusters = []
        for fn in (self.d1, self.d2, self.d3, self.d4, self.d5):
            clusters.extend(fn())
        seen = {}
        for c in clusters:
            seen.setdefault((c["detector"], c["id"]), c)
        return [seen[k] for k in sorted(seen)]


def _strings(o, top=True):
    """Every string in a cluster that came from transcript content.

    The top-level `evidence` list is skipped: its entries are pointers this module
    builds from the session id and the generated event uuid (`session:uuid#n`),
    both already shape-validated by hv_schema on load, so they carry no
    transcript text. Sweeping them cost 16 of 25 s at 100k events.
    """
    if isinstance(o, str):
        yield o
    elif isinstance(o, dict):
        for k, v in o.items():
            if top and k == "evidence":
                continue
            yield from _strings(v, False)
    elif isinstance(o, list):
        for v in o:
            yield from _strings(v, False)


def load_events(path):
    """-> list of validated events. Raises sch.EventsError naming line + reason."""
    out = []
    for n, e in sch.read_events(path):
        bad = sch.validate_event(e)
        if bad:
            raise sch.EventsError(n, "field '%s' failed shape" % bad[0])
        out.append(e)
    return out


def _int_min(lo):
    def conv(v):
        i = int(v)
        if i < lo:
            raise argparse.ArgumentTypeError("must be >= %d" % lo)
        return i
    return conv


def _frac(v):
    f = float(v)
    if not 0 < f < 1:
        raise argparse.ArgumentTypeError("must satisfy 0 < F < 1")
    return f


def load_rules(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise sch.EventsError(0, "rules file unreadable")
    ok = isinstance(data, list) and all(
        isinstance(r, dict) and isinstance(r.get("path_class"), str)
        and isinstance(r.get("check"), str) for r in data)
    if not ok:
        raise sch.EventsError(0, "rules file malformed")
    return data


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run detectors D1-D5 over events.jsonl.")
    ap.add_argument("--store")
    ap.add_argument("--before")
    ap.add_argument("--min-sessions", type=_int_min(2), default=2)
    ap.add_argument("--d1-min-sessions", type=_int_min(3), default=3)
    ap.add_argument("--d5-threshold", type=_frac, default=0.75)
    ap.add_argument("--d5-min-sessions", type=_int_min(2), default=4)
    ap.add_argument("--d5-rules")
    a = ap.parse_args(argv)
    if a.before and not _CUTOFF.match(a.before):
        ap.error("--before must look like 2026-11-30T00:00:00Z")
    t0 = time.time()
    fails = redact.selftest()
    if fails:
        print("[harvest] redactor selftest failed (%d)" % len(fails), file=sys.stderr)
        return 3
    store = Path(a.store) if a.store else Path(__file__).resolve().parents[3] / ".claude" / "harvest"
    try:
        events = load_events(store / sto.EVENTS)
        rules = load_rules(a.d5_rules) if a.d5_rules else []
    except sch.EventsError as e:
        print(str(e) if e.line else "[harvest] %s" % e.reason, file=sys.stderr)
        return 2
    except OSError:
        print("[harvest] events.jsonl line 0: unreadable", file=sys.stderr)
        return 2
    usage = sch.request_usage(events)
    use = events
    out_name = "clusters.jsonl"
    if a.before:
        cut = ts_key(a.before)
        use = [e for e in events if ts_key(e["ts"]) < cut]
        out_name = "clusters.before-%s.jsonl" % re.sub(r"[-:]", "", a.before)
    det = Detect(use, usage, a.min_sessions, a.d1_min_sessions, a.d5_threshold,
                 a.d5_min_sessions, rules)
    clusters = det.run()
    kept, withheld = [], 0
    for c in clusters:
        if all(redact.redact(s, [], "cluster").published for s in _strings(c)):
            kept.append(c)
        else:
            withheld += 1
    text = "".join(json.dumps(c, sort_keys=True, ensure_ascii=True, separators=(",", ":")) + "\n"
                   for c in kept)
    store.mkdir(parents=True, exist_ok=True)
    sto.atomic_write_text(store / out_name, text)
    counts = {d: sum(1 for c in kept if c["detector"] == d) for d in ("D1", "D2", "D3", "D4", "D5")}
    rep = {"schema": sch.SCHEMA, "events_read": len(events), "before": a.before,
           "clusters": counts, "total": len(kept), "withheld_clusters": withheld,
           "output": out_name, "duration_s": round(time.time() - t0, 2)}
    body = json.dumps(rep, sort_keys=True, indent=1) + "\n"
    sto.atomic_write_text(store / "detect-last-run.json", body)
    sys.stdout.write(body)
    return 1 if withheld else 0


if __name__ == "__main__":
    sys.exit(main())
