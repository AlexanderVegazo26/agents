#!/usr/bin/env python3
"""Detector fixtures for harvest D1-D5, driven through detect.py as a subprocess.

    python sdlc-suite/tools/test_harvest_detect.py

All fixtures are synthetic events with made-up commands (toolx build, lintx --fix,
genx --verify ...); none resembles a known trap. HARVEST_SRC is a test-side hook
only, used for the red-before-green runs.
"""

import hashlib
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

import hv_schema as sch  # noqa: E402
import redact  # noqa: E402

FIELDS = sch.EVENT_FIELDS


def sess(n):
    return str(uuid.UUID(int=0x5E5500 + n))


def h16(s):
    return hashlib.sha256(s.encode()).hexdigest()[:16]


def h12(s):
    return hashlib.sha256(s.encode()).hexdigest()[:12]


def base(s, src, line, blk=0):
    e = {k: None for k in FIELDS}
    u = str(uuid.UUID(int=(s * 1000 + src) * 100000 + line))
    e.update(schema=1, harness="claude-code", profile="p0000abcd", project="repo",
             session=sess(s), uuid="%s#%d" % (u, blk), sidechain=False,
             ts="2026-11-01T10:%02d:%02dZ" % (line // 60, line % 60), src="f%012x" % (0xA00 + s * 100 + src),
             line=line, kind="tool_call")
    return e


def call(s, line, cmd, src=0, tool="Bash", **kw):
    e = base(s, src, line)
    e.update(tool=tool, normalized_cmd=cmd, link=h12("%d-%d-%d" % (s, src, line)),
             model="claude-fx-1", **kw)
    return e


def result(s, line, call_ev, err=None, code=None):
    e = base(s, 0 if call_ev is None else int(call_ev["src"][-2:], 16) % 100, line)
    e["src"] = call_ev["src"]
    e.update(kind="tool_result", link=call_ev["link"], is_error=True if err is not None else None)
    if err is not None:
        e.update(exit_code=code, err_sig=err, err_sig_hash=h16(err))
    return e


class World:
    def __init__(self, tc):
        self.td = tempfile.TemporaryDirectory()
        tc.addCleanup(self.td.cleanup)
        self.store = Path(self.td.name) / "store"
        self.store.mkdir()
        self.events = []

    def add(self, *evs):
        self.events.extend(evs)

    def write_events(self, lines=None):
        text = lines if lines is not None else "".join(
            json.dumps(e, sort_keys=True, separators=(",", ":")) + "\n" for e in self.events)
        (self.store / "events.jsonl").write_text(text, encoding="utf-8", newline="\n")

    def detect(self, *extra, write=True):
        if write:
            self.write_events()
        r = subprocess.run([sys.executable, str(HV / "detect.py"), "--store", str(self.store)] + list(extra),
                           capture_output=True, text=True, cwd=str(self.store))
        return r

    def clusters(self, name="clusters.jsonl"):
        p = self.store / name
        return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()]

    def of(self, det, name="clusters.jsonl"):
        return [c for c in self.clusters(name) if c["detector"] == det]


def seq(w, s, cmds, src=0, start=1, usage=None):
    """Append one tool_call per command in session s. Returns the events."""
    out = []
    for i, c in enumerate(cmds):
        e = call(s, start + i * 2, c, src=src)
        if usage:
            e.update(req=h12("req%d-%d" % (s, i)), tokens_in=usage[0], tokens_out=usage[1],
                     tokens_cache_write=usage[2], tokens_cache_read=usage[3])
        out.append(e)
    w.add(*out)
    return out


class Fields(unittest.TestCase):
    def test_t01_cluster_fields_pointers_and_recount(self):
        w = World(self)
        for s in (1, 2, 3):
            seq(w, s, ["toolx build", "toolx test", "toolx ship"], usage=(10, 5, 1, 100))
        r = w.detect()
        self.assertEqual(r.returncode, 0, r.stderr)
        cs = w.of("D1")
        self.assertEqual(len(cs), 1)
        c = cs[0]
        for k in ("schema", "id", "detector", "key", "evidence", "distinct_sessions",
                  "distinct_projects", "projects", "harnesses", "models", "est_tokens", "turns",
                  "occurrences", "origin"):
            self.assertIn(k, c)
        self.assertEqual(c["key"], {"ngram": ["toolx build", "toolx test", "toolx ship"]})
        self.assertEqual((c["distinct_sessions"], c["distinct_projects"]), (3, 1))
        self.assertEqual(c["harnesses"], ["claude-code"])
        self.assertEqual(c["models"], ["claude-fx-1"])
        self.assertEqual(len(c["evidence"]), 9)
        self.assertEqual(c["evidence"], sorted(c["evidence"]))
        self.assertEqual(c["turns"], 9)
        self.assertEqual(c["est_tokens"], 9 * 116)
        self.assertEqual(c["occurrences"], 3)
        self.assertRegex(c["id"], r"^D1-[0-9a-f]{12}$")

    def test_t01b_distinct_projects_from_project_label(self):
        w = World(self)
        for s, proj in ((1, "repo"), (2, "nawi"), (3, "nawi")):
            evs = seq(w, s, ["toolx build", "toolx test"])
            for e in evs:
                e["project"] = proj
        r = w.detect()
        self.assertEqual(r.returncode, 0, r.stderr)
        cs = w.of("D1")
        self.assertEqual(len(cs), 1)
        self.assertEqual(cs[0]["distinct_projects"], 2)
        self.assertEqual(cs[0]["projects"], ["nawi", "repo"])
        rep, rc = sch.run_validator(str(w.store / "events.jsonl"), str(w.store / "clusters.jsonl"),
                                    redact_sweep=True)
        self.assertEqual(rc, 0, rep)
        self.assertEqual(rep["pointers_unresolved"], 0)
        self.assertEqual(rep["count_mismatches"], {})
        self.assertEqual(rep["cluster_published"], rep["cluster_strings"])

    def test_t11_every_cluster_string_is_published(self):
        w = World(self)
        for s in (1, 2, 3):
            seq(w, s, ["toolx build <path:repo:py>", "lintx --fix", "genx --verify"])
        self.assertEqual(w.detect().returncode, 0)
        n = 0
        for c in w.clusters():
            stack = [c]
            while stack:
                o = stack.pop()
                if isinstance(o, str):
                    n += 1
                    self.assertTrue(redact.redact(o, [], "cluster").published, o)
                elif isinstance(o, dict):
                    stack.extend(o.values())
                elif isinstance(o, list):
                    stack.extend(o)
        self.assertGreater(n, 10)

    def test_t05_usage_counted_once_per_request(self):
        w = World(self)
        a = [call(1, 1 + i, "x", ) for i in range(3)]
        for e in a:
            e.update(req=h12("A"), tokens_in=100, tokens_out=50, tokens_cache_write=10,
                     tokens_cache_read=1000, script_kind="python-c", script_shape=h16("s"))
        b = call(1, 9, "y", script_kind="python-c", script_shape=h16("s"))
        b.update(req=h12("B"), tokens_in=7, tokens_out=3)
        other = call(2, 1, "z", script_kind="python-c", script_shape=h16("s"))
        w.add(*a, b, other)
        r = w.detect()
        self.assertEqual(r.returncode, 0, r.stderr)
        cs = w.of("D3")
        self.assertEqual(len(cs), 1)
        self.assertEqual(cs[0]["est_tokens"], 1170)
        self.assertEqual(cs[0]["turns"], 2)


class Floors(unittest.TestCase):
    def test_t02_sidechains_fold_into_one_parent_session(self):
        w = World(self)
        for src in range(10):
            seq(w, 1, ["toolx build", "toolx test", "toolx ship"], src=src)
            e = call(1, 20, "x", src=src, script_kind="python-c", script_shape=h16("same"))
            w.add(e)
        r = w.detect()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(w.clusters(), [])

    def test_t02_no_cluster_below_floors(self):
        w = World(self)
        for s in (1, 2):
            seq(w, s, ["toolx build", "toolx test", "toolx ship"])
            w.add(call(s, 40, "x", script_kind="heredoc", script_shape=h16("q")))
        seq(w, 3, ["toolx build", "toolx test", "toolx ship"])
        self.assertEqual(w.detect().returncode, 0)
        for c in w.clusters():
            self.assertGreaterEqual(c["distinct_sessions"], 2)
            if c["detector"] == "D1":
                self.assertGreaterEqual(c["distinct_sessions"], 3)
        w2 = World(self)
        for s in (1, 2):
            seq(w2, s, ["toolx build", "toolx test", "toolx ship"])
        self.assertEqual(w2.detect().returncode, 0)
        self.assertEqual(w2.of("D1"), [])

    def test_t12_argparse_rejects_floors(self):
        w = World(self)
        w.add(*seq(w, 1, ["toolx a"]))
        w.write_events()
        for bad in (["--min-sessions", "1"], ["--d1-min-sessions", "2"], ["--d5-threshold", "1"],
                    ["--d5-threshold", "0"], ["--d5-min-sessions", "1"], ["--before", "yesterday"]):
            r = w.detect(*bad, write=False)
            self.assertEqual(r.returncode, 2, bad)

    def test_t03_zero_is_valid(self):
        w = World(self)
        seq(w, 1, ["toolx a", "toolx b"])
        seq(w, 2, ["toolx c", "toolx d"])
        r = w.detect()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((w.store / "clusters.jsonl").read_bytes(), b"")
        self.assertEqual(json.loads(r.stdout)["total"], 0)

    def test_t03_malformed_input_exits_2_naming_the_line(self):
        w = World(self)
        good = json.dumps(call(1, 1, "toolx a"), sort_keys=True)
        for label, bad in (("unparseable JSON", '{"zzcanary": nope'),
                           ("wrong schema version", json.dumps({"schema": 9, "zzcanary": 1})),
                           ("not a JSON object", "[1, 2]")):
            w.write_events(good + "\n" + bad + "\n")
            r = w.detect(write=False)
            self.assertEqual(r.returncode, 2, label)
            self.assertIn("line 2", r.stderr)
            self.assertIn(label, r.stderr)
            self.assertNotIn("zzcanary", r.stdout + r.stderr)
        w.write_events(good + "\n" + good[:20])
        self.assertEqual(w.detect(write=False).returncode, 2)
        shapeless = call(1, 1, "toolx a")
        shapeless["session"] = "../../x"
        w.write_events(json.dumps(shapeless) + "\n")
        r = w.detect(write=False)
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("../../x", r.stderr)
        (w.store / "events.jsonl").unlink()
        self.assertEqual(w.detect(write=False).returncode, 2)

    def test_t04_deterministic(self):
        w = World(self)
        for s in (1, 2, 3, 4):
            seq(w, s, ["toolx build", "toolx test", "toolx ship"], usage=(1, 1, 1, 1))
            w.add(call(s, 50, "x", script_kind="python-c", script_shape=h16("d")))
        w.detect()
        a = (w.store / "clusters.jsonl").read_bytes()
        self.assertGreater(len(a), 0)
        w.detect()
        self.assertEqual((w.store / "clusters.jsonl").read_bytes(), a)
        # input order must not matter either
        w.events.reverse()
        w.detect()
        self.assertEqual((w.store / "clusters.jsonl").read_bytes(), a)

    def test_before_cutoff_writes_its_own_file(self):
        w = World(self)
        for s in (1, 2, 3):
            seq(w, s, ["toolx build", "toolx test", "toolx ship"])
        w.detect()
        main_bytes = (w.store / "clusters.jsonl").read_bytes()
        r = w.detect("--before", "2026-11-01T10:00:00Z", write=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(w.clusters("clusters.before-20261101T100000Z.jsonl"), [])
        self.assertEqual((w.store / "clusters.jsonl").read_bytes(), main_bytes)
        r = w.detect("--before", "2026-11-02T00:00:00Z", write=False)
        self.assertEqual(len(w.of("D1", "clusters.before-20261102T000000Z.jsonl")), 1)


class D1(unittest.TestCase):
    def test_t06_three_sessions_yes_two_no(self):
        w = World(self)
        for s in (1, 2, 3):
            seq(w, s, ["lintx --fix", "genx --verify"])
        self.assertEqual(w.detect().returncode, 0)
        self.assertEqual(len(w.of("D1")), 1)
        w = World(self)
        for s in (1, 2):
            seq(w, s, ["lintx --fix", "genx --verify"])
        w.detect()
        self.assertEqual(w.of("D1"), [])

    def test_t06_occurrences_in_one_session_do_not_count(self):
        w = World(self)
        seq(w, 1, ["lintx --fix", "genx --verify"] * 4)
        seq(w, 2, ["lintx --fix", "genx --verify"])
        w.detect()
        self.assertEqual(w.of("D1"), [])

    def test_t06_closed_pattern_and_identical_actions(self):
        w = World(self)
        for s in (1, 2, 3):
            seq(w, s, ["toolx a", "toolx b", "toolx c"])
            seq(w, s, ["same", "same", "same"], src=1)
        w.detect()
        grams = [c["key"]["ngram"] for c in w.of("D1")]
        self.assertIn(["toolx a", "toolx b", "toolx c"], grams)
        self.assertNotIn(["toolx a", "toolx b"], grams)
        self.assertNotIn(["same", "same"], grams)


class D1Chains(unittest.TestCase):
    def test_f08_nine_call_pattern_is_one_cluster(self):
        w = World(self)
        pattern = ["step%s run" % chr(97 + i) for i in range(9)]
        for s in (1, 2, 3):
            seq(w, s, pattern)
        r = w.detect()
        self.assertEqual(r.returncode, 0, r.stderr)
        d1 = w.of("D1")
        self.assertEqual([c["key"]["ngram"] for c in d1], [pattern])
        self.assertEqual(d1[0]["distinct_sessions"], 3)
        self.assertEqual(len(d1[0]["evidence"]), 27)

    def test_f08_eight_call_pattern_unchanged(self):
        w = World(self)
        pattern = ["step%s run" % chr(97 + i) for i in range(8)]
        for s in (1, 2, 3):
            seq(w, s, pattern)
        w.detect()
        self.assertEqual([c["key"]["ngram"] for c in w.of("D1")], [pattern])


class Scale(unittest.TestCase):
    def test_f10_twenty_thousand_events_stay_bounded(self):
        """A coarse guard against a quadratic regression, not a benchmark: the perf
        lens measured 1.79 s at 25k events; a blow-up shows as minutes."""
        import random
        import time
        rnd = random.Random(7)
        vocab = ["toolx %s" % w for w in ("build", "test", "lint", "ship", "fmt", "check",
                                          "pack", "sync", "plan", "diff")]
        w = World(self)
        for s in range(1, 201):
            seq(w, s, [rnd.choice(vocab) for _ in range(100)])
        t0 = time.perf_counter()
        r = w.detect()
        took = time.perf_counter() - t0
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["events_read"], 20000)
        self.assertLess(took, 60.0)


class D2(unittest.TestCase):
    def build(self, w, branching=False, constant=False):
        for s, err in ((1, None), (2, "boom <num>"), (3, None)):
            a = call(s, 1, "toolx probe")
            e = err if not constant else None
            r = result(s, 2, a, err=e, code=1 if e else None)
            nxt = "toolx recover" if (branching and err) else "toolx next"
            w.add(a, r, call(s, 3, nxt))

    def test_t07_positive(self):
        w = World(self)
        self.build(w)
        self.assertEqual(w.detect().returncode, 0)
        cs = w.of("D2")
        self.assertEqual(len(cs), 1)
        self.assertEqual(cs[0]["key"], {"a": "toolx probe", "b": "toolx next", "result_variants": 2})

    def test_t07_branching_negative(self):
        w = World(self)
        self.build(w, branching=True)
        w.detect()
        self.assertEqual(w.of("D2"), [])

    def test_t07_constant_result_negative(self):
        w = World(self)
        self.build(w, constant=True)
        w.detect()
        self.assertEqual(w.of("D2"), [])


class D3(unittest.TestCase):
    def test_t08_same_shape_clusters_different_does_not(self):
        w = World(self)
        for s in (1, 2):
            w.add(call(s, 1, "python -c <script>", script_kind="python-c", script_shape=h16("same")))
        self.assertEqual(w.detect().returncode, 0)
        cs = w.of("D3")
        self.assertEqual(len(cs), 1)
        self.assertEqual(cs[0]["key"], {"script_kind": "python-c", "script_shape": h16("same")})
        w = World(self)
        w.add(call(1, 1, "python -c <script>", script_kind="python-c", script_shape=h16("x")))
        w.add(call(2, 1, "python -c <script>", script_kind="python-c", script_shape=h16("y")))
        w.add(call(3, 1, "python -c <script>", script_kind="heredoc", script_shape=h16("x")))
        w.detect()
        self.assertEqual(w.of("D3"), [])


class D4(unittest.TestCase):
    def build(self, w, fixes):
        for s, fix in zip((1, 2), fixes):
            a = call(s, 1, "toolx build")
            r = result(s, 2, a, err="E <num> bad", code=1)
            w.add(a, r, call(s, 3, fix))

    def test_t09_same_fix_clusters(self):
        w = World(self)
        self.build(w, ["lintx --fix", "lintx --fix"])
        self.assertEqual(w.detect().returncode, 0)
        cs = w.of("D4")
        self.assertEqual(len(cs), 1)
        self.assertEqual(cs[0]["key"]["fix"], "lintx --fix")
        self.assertEqual(cs[0]["key"]["err_sig"], "E <num> bad")
        self.assertEqual(cs[0]["distinct_sessions"], 2)
        self.assertEqual(len(cs[0]["evidence"]), 6)

    def test_t09_different_fix_each_session_no_cluster(self):
        w = World(self)
        self.build(w, ["lintx --fix", "genx --verify"])
        w.detect()
        self.assertEqual(w.of("D4"), [])


class D5(unittest.TestCase):
    def build(self, w, checks):
        """Four sessions edit <repo>/sdlc-suite; `checks` maps command -> sessions that run it after."""
        for s in (1, 2, 3, 4):
            e = call(s, 1, "Edit <path:repo:py>", tool="Edit", path_class="repo/sdlc-suite/*.py")
            w.add(e)
            line = 3
            for cmd, sessions in checks.items():
                if s in sessions:
                    w.add(call(s, line, cmd))
                line += 2

    def test_t10_inferred_positive_lists_missing_sessions(self):
        w = World(self)
        self.build(w, {"genx --verify": {1, 2, 3}, "lintx --all": {1, 2, 3, 4}})
        self.assertEqual(w.detect().returncode, 0)
        cs = w.of("D5")
        self.assertEqual([c["key"]["check"] for c in cs], ["genx --verify"])
        c = cs[0]
        self.assertEqual(c["origin"], "inferred")
        self.assertEqual(c["key"]["missing_sessions"], [sess(4)])
        self.assertEqual(c["key"]["rate"], 0.75)
        self.assertEqual(c["key"]["path_class"], "repo/sdlc-suite/*.py")
        self.assertEqual(c["distinct_sessions"], 4)

    def test_t10_below_threshold_or_min_sessions_no_cluster(self):
        w = World(self)
        self.build(w, {"genx --verify": {1}})
        w.detect()
        self.assertEqual(w.of("D5"), [])
        w = World(self)
        self.build(w, {"genx --verify": {1, 2, 3}})
        w.detect("--d5-min-sessions", "5")
        self.assertEqual(w.of("D5"), [])

    def test_t10_check_present_everywhere_is_not_forgotten(self):
        w = World(self)
        self.build(w, {"genx --verify": {1, 2, 3, 4}})
        rules = w.store / "rules.json"
        rules.write_text(json.dumps([{"path_class": "repo/sdlc-suite/*.py", "check": "genx --verify"}]))
        r = w.detect("--d5-rules", str(rules))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(w.of("D5"), [])

    def test_t10_configured_rule_origin(self):
        w = World(self)
        self.build(w, {"genx --verify": {1, 2}})
        rules = w.store / "rules.json"
        rules.write_text(json.dumps([{"path_class": "repo/sdlc-suite/*.py", "check": "genx --verify"}]))
        r = w.detect("--d5-rules", str(rules))
        self.assertEqual(r.returncode, 0, r.stderr)
        cs = w.of("D5")
        self.assertEqual([c["origin"] for c in cs], ["configured"])
        self.assertEqual(cs[0]["key"]["missing_sessions"], [sess(3), sess(4)])
        rules.write_text('{"not": "a list"}')
        self.assertEqual(w.detect("--d5-rules", str(rules), write=False).returncode, 2)


class Hygiene(unittest.TestCase):
    def test_output_is_lf_only_and_sorted(self):
        w = World(self)
        for s in (1, 2, 3):
            seq(w, s, ["toolx a", "toolx b", "toolx c"])
            w.add(call(s, 60, "x", script_kind="python-c", script_shape=h16("z")))
        w.detect()
        raw = (w.store / "clusters.jsonl").read_bytes()
        self.assertNotIn(b"\r", raw)
        self.assertTrue(raw.endswith(b"\n"))
        keys = [(c["detector"], c["id"]) for c in w.clusters()]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len(keys), len(set(keys)))


if __name__ == "__main__":
    unittest.main(verbosity=1)
