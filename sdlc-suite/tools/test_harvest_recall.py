#!/usr/bin/env python3
"""Tests for the recall oracle (states, gate, queries, cutoff) and the independent audit.

    python sdlc-suite/tools/test_harvest_recall.py

Synthetic fixtures only. HARVEST_SRC is a test-side hook for red-before-green runs.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

HV = Path(os.environ.get("HARVEST_SRC") or Path(__file__).resolve().parent / "harvest")
REDACT_DIR = HV.parent
sys.path.insert(0, str(HV))
sys.path.insert(0, str(REDACT_DIR))

import recall  # noqa: E402

BS = chr(92)


def sid(n):
    return str(uuid.UUID(int=0x7E5500 + n))


def ptr(n, line):
    return "%s:%s#0" % (sid(n), str(uuid.UUID(int=0x7E6000 + n * 1000 + line)))


def cluster(evidence, origin="inferred", det="D1"):
    ev = sorted(evidence)
    return {"id": det + "-aaaaaaaaaaaa", "detector": det, "evidence": ev, "origin": origin,
            "distinct_sessions": len({p.partition(":")[0] for p in ev}), "est_tokens": 5}


class States(unittest.TestCase):
    def test_r01_three_states(self):
        hits = {p: (sid(n), "2026-11-01T10:00:00Z") for n, p in ((1, ptr(1, 1)), (2, ptr(2, 1)))}
        c = cluster(list(hits))
        self.assertEqual(recall.trap_state(hits, [c])[0], "found-as-cluster")
        self.assertEqual(recall.trap_state(hits, [])[0], "in-corpus-not-clustered")
        self.assertEqual(recall.trap_state({}, [c])[0], "not-in-corpus")

    def test_r04_cluster_must_span_two_sessions_of_hits(self):
        hits = {ptr(1, 1): 1, ptr(1, 2): 1, ptr(2, 1): 1}
        self.assertTrue(recall.cluster_finds(cluster([ptr(1, 1), ptr(2, 1)]), hits))
        # two hit pointers, but both in one session
        self.assertFalse(recall.cluster_finds(cluster([ptr(1, 1), ptr(1, 2), ptr(3, 1)]), hits))
        # many sessions, but only one of them is a hit
        self.assertFalse(recall.cluster_finds(cluster([ptr(1, 1), ptr(3, 1), ptr(4, 1)]), hits))

    def test_r07_configured_clusters_never_count(self):
        hits = {ptr(1, 1): 1, ptr(2, 1): 1}
        c = cluster(list(hits), origin="configured", det="D5")
        self.assertFalse(recall.cluster_finds(c, hits))
        self.assertEqual(recall.trap_state(hits, [c])[0], "in-corpus-not-clustered")

    def test_r02_gate(self):
        g = recall.gate
        self.assertEqual(g(5, 3), "pass")
        self.assertEqual(g(3, 3), "pass")
        self.assertEqual(g(5, 2), "fail")
        self.assertEqual(g(3, 0), "fail")
        self.assertEqual(g(2, 2), "not-evaluable")
        self.assertEqual(g(0, 0), "not-evaluable")
        self.assertNotEqual(g(2, 2), "pass")

    def test_evaluate_counts_in_corpus_and_found(self):
        hits = {t: {} for t in recall.QUERIES}
        for t in ("T1", "T2", "T3"):
            hits[t] = {ptr(1, 1): (sid(1), "x"), ptr(2, 1): (sid(2), "x")}
        clusters = [cluster(list(hits["T1"]))]
        out, gt = recall.evaluate(hits, clusters)
        self.assertEqual(out["T1"]["state"], "found-as-cluster")
        self.assertEqual(out["T2"]["state"], "found-as-cluster")
        self.assertEqual(out["T4"]["state"], "not-in-corpus")
        self.assertEqual((gt["in_corpus"], gt["found"], gt["outcome"]), (3, 3, "pass"))

    def test_r05_cutoff_filters_hits_and_uses_before_clusters(self):
        early, late = "2026-11-01T10:00:00Z", "2026-12-01T10:00:00Z"
        hits = {t: {} for t in recall.QUERIES}
        hits["T1"] = {ptr(1, 1): (sid(1), late), ptr(2, 1): (sid(2), late)}
        corpus = {"files": {"a"}, "sessions": {sid(1): [late], sid(2): [late]},
                  "recs": [("a", late)]}
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ev = Path(tmp.name) / "events.jsonl"
        ev.write_text("", encoding="utf-8")
        clusters = {"all": [cluster(list(hits["T1"]))], "before-cutoff": []}
        rep = recall.build_report(hits, corpus, clusters, ev, "2026-11-30T00:00:00Z")
        self.assertEqual(rep["passes"]["all"]["traps"]["T1"]["state"], "found-as-cluster")
        b = rep["passes"]["before-cutoff"]
        self.assertEqual(b["traps"]["T1"]["state"], "not-in-corpus")
        self.assertEqual(b["gate"]["outcome"], "not-evaluable")
        self.assertEqual(b["corpus"]["parent_sessions"], 0)
        self.assertEqual(b["label"], "uncontaminated")
        hits["T1"][ptr(3, 1)] = (sid(3), early)
        rep = recall.build_report(hits, corpus, clusters, ev, "2026-11-30T00:00:00Z")
        self.assertEqual(rep["passes"]["before-cutoff"]["traps"]["T1"]["hits"], 1)
        text = recall.render(rep)
        self.assertIn("Gate outcome: not-evaluable", text)
        self.assertNotIn("Gate outcome: pass", text)


def tu(name, command, tid="tu1"):
    return {"type": "tool_use", "id": tid, "name": name, "input": {"command": command}}


def tr(text, tid="tu1"):
    return {"type": "tool_result", "tool_use_id": tid, "content": text}


class Queries(unittest.TestCase):
    def hits(self, block, tools=None):
        return recall.block_hits(block, tools or {})

    def test_r03_each_query_matches_positive_rejects_near_miss(self):
        pos = {
            "T1": ["run dos2unix on the file", "found a CRLF there", "git config core.autocrlf false"],
            "T2": ["print(chr(92))", "SyntaxWarning: invalid escape sequence", "backslashes were collapsed"],
            "T3": ["NativeCommandError raised", "$ErrorActionPreference = 'Stop'"],
            "T4": ["node --check a.mjs", "node.exe -c a.mjs"],
            "T5": ["ffmpeg -i in.mp4 -n out.mp4"],
        }
        neg = {
            "T1": ["crlfx and unix2doz"],
            "T2": ["print(chr(93))", "backslash handling is fine"],
            "T3": ["NativeCommand only"],
            "T4": ["nodemon --check a.js", "node --checks a.mjs"],
            "T5": ["ffmpeg -i in.mp4 -nostdin out.mp4"],
        }
        for trap, texts in pos.items():
            for t in texts:
                self.assertIn(trap, self.hits(tu("PowerShell", t)), (trap, t))
        for trap, texts in neg.items():
            for t in texts:
                self.assertNotIn(trap, self.hits(tu("PowerShell", t)), (trap, t))

    def test_where_rules(self):
        self.assertNotIn("T3", self.hits(tu("Bash", "NativeCommandError")))
        self.assertIn("T3", self.hits(tr("NativeCommandError"), {"tu1": "PowerShell"}))
        self.assertNotIn("T3", self.hits(tr("NativeCommandError"), {"tu1": "Bash"}))
        self.assertIn("T1", self.hits(tr("agent type not found"), {"tu1": "Bash"}))
        self.assertNotIn("T4", self.hits(tr("node --check a.mjs"), {"tu1": "Bash"}))
        self.assertEqual(self.hits(tu("Read", "dos2unix")), set())
        self.assertEqual(self.hits("not a dict"), set())


class AuditTests(unittest.TestCase):
    def test_r06_audit_counts_independently(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        t = Path(tmp.name).resolve()
        root = t / "repo"
        root.mkdir()
        prof = t / "profile"
        d = prof / "projects" / "p1"
        d.mkdir(parents=True)

        def rec(s, cwd, typ="user"):
            return json.dumps({"type": typ, "sessionId": s, "cwd": cwd, "uuid": s, "message": {}})
        s1, s2, s3 = sid(1), sid(2), sid(3)
        (d / (s1 + ".jsonl")).write_text(rec(s1, str(root)) + "\n" + rec(s1, str(root / "nawi")) + "\n")
        (d / (s2 + ".jsonl")).write_text(rec(s2, str(t / "elsewhere")) + "\n")
        (d / s3).mkdir()
        sub = d / s3 / "subagents"
        sub.mkdir()
        (sub / "agent-a.jsonl").write_text(rec(s3, str(root)) + "\nnot json\n")
        j = sub / "workflows" / "w1"
        j.mkdir(parents=True)
        (j / "journal.jsonl").write_text("garbage\n")
        events = t / "events.jsonl"
        evs = [{"session": s1, "project": "repo"}, {"session": s1, "project": "nawi"},
               {"session": s3, "project": "repo"}, {"session": s2, "project": "repo"},
               {"session": s1, "project": "prototypes"}]
        events.write_text("".join(json.dumps(e) + "\n" for e in evs))
        r = subprocess.run([sys.executable, str(HV / "audit.py"), "--profile-root", str(prof),
                            "--allow", str(root) + "=repo", "--allow", str(root / "nawi") + "=nawi",
                            "--events", str(events)], capture_output=True, text=True, cwd=str(t))
        self.assertEqual(r.returncode, 0, r.stderr)
        rep = json.loads(r.stdout)
        self.assertEqual(rep["allowlisted_transcripts"], 2)
        self.assertEqual(rep["allowlisted_parent_sessions"], 2)
        self.assertEqual(rep["allowlisted_pairs"], 3)
        self.assertEqual(rep["nontranscript_files"], 1)
        self.assertEqual(rep["events_checked"], 5)
        self.assertEqual(rep["events_outside_pairs"], 2)

    def test_audit_usage_error_exits_2(self):
        r = subprocess.run([sys.executable, str(HV / "audit.py"), "--allow", "x=BAD LABEL"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)


class CliTests(unittest.TestCase):
    def test_missing_before_file_exits_2_with_instruction(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        r = subprocess.run([sys.executable, str(HV / "recall.py"), "--store", tmp.name,
                            "--profile-root", tmp.name], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("detect.py --before", r.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=1)
