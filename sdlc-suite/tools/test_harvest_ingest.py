#!/usr/bin/env python3
"""Integration tests for harvest ingest: profiles, allowlist, drift, schema, cursor, store.

    python sdlc-suite/tools/test_harvest_ingest.py

Every test builds its own synthetic world in a temp dir and passes every path to
ingest explicitly, so nothing here reads the real home. HARVEST_SRC (test-side
hook only) points the suite at a mutated copy of the harvest directory for the
red-before-green runs.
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
from unittest import mock

HV = Path(os.environ.get("HARVEST_SRC") or Path(__file__).resolve().parent / "harvest")
REDACT_DIR = HV.parent
sys.path.insert(0, str(HV))
sys.path.insert(0, str(REDACT_DIR))

import hv_schema as sch  # noqa: E402
import hv_scrub  # noqa: E402
import ingest  # noqa: E402

BS = chr(92)
_counter = [0]


def uid():
    _counter[0] += 1
    return str(uuid.UUID(int=0xABC000 + _counter[0]))


class World:
    def __init__(self, tc):
        self.td = tempfile.TemporaryDirectory()
        tc.addCleanup(self.td.cleanup)
        self.t = Path(self.td.name).resolve()
        self.root = self.t / "repo"
        self.root.mkdir()
        self.home = self.t / "home"
        self.home.mkdir()
        self.scratch = self.t / "scratch"
        self.scratch.mkdir()
        self.store = self.t / "store"
        self.deny = self.t / "denylist.txt"
        self.prof = self.t / "profA"
        (self.prof / "projects" / "proj1").mkdir(parents=True)
        self.sid = uid()

    # ---- fixture builders
    def rec(self, typ="user", content="hello world", cwd=None, sid=None, ver="2.1.300", **kw):
        d = {"type": typ, "uuid": uid(), "sessionId": sid or self.sid,
             "timestamp": "2026-11-01T10:00:00.000Z", "isSidechain": False, "version": ver,
             "cwd": str(self.root) if cwd is None else cwd, "message": {"content": content}}
        if typ == "assistant":
            d["message"].update(model="claude-fx-1", id="msg_" + uid()[-6:],
                                usage={"input_tokens": 100, "output_tokens": 50,
                                       "cache_creation_input_tokens": 10,
                                       "cache_read_input_tokens": 1000})
        d.update(kw)
        if cwd == "":
            del d["cwd"]
        return d

    def call(self, command, tool="Bash", **kw):
        return self.rec("assistant", [{"type": "tool_use", "id": "tu_" + uid()[-6:], "name": tool,
                                       "input": {"command": command}}], **kw)

    def write(self, records, name=None, profile=None, sub=None):
        d = (profile or self.prof) / "projects" / "proj1"
        if sub:
            d = d / sub
            d.mkdir(parents=True, exist_ok=True)
        p = d / (name or (self.sid + ".jsonl"))
        lines = [r if isinstance(r, str) else json.dumps(r) for r in records]
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("".join(l + "\n" for l in lines))
        return p

    def append(self, path, records):
        with open(path, "a", encoding="utf-8", newline="\n") as fh:
            for r in records:
                fh.write((r if isinstance(r, str) else json.dumps(r)) + "\n")

    def args(self, *extra, profiles=None):
        a = []
        for p in (profiles or [self.prof]):
            a += ["--profile-root", str(p)]
        a += ["--allow", str(self.root) + "=repo", "--repo-root", str(self.root),
              "--store", str(self.store), "--home", str(self.home), "--scratch", str(self.scratch),
              "--denylist", str(self.deny)]
        return a + list(extra)

    def run(self, *extra, profiles=None):
        r = subprocess.run([sys.executable, str(HV / "ingest.py")] + self.args(*extra, profiles=profiles),
                           capture_output=True, text=True, cwd=str(self.t))
        rep = None
        try:
            rep = json.loads(r.stdout)
        except ValueError:
            pass
        return r.returncode, rep, r.stdout, r.stderr

    def events(self):
        p = self.store / "events.jsonl"
        if not p.exists():
            return []
        return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()]

    def events_bytes(self):
        p = self.store / "events.jsonl"
        return p.read_bytes() if p.exists() else b""


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def validator(world):
    rep, _rc = sch.run_validator(str(world.store / "events.jsonl"))
    return rep


class ProfilesAndAllowlist(unittest.TestCase):
    def test_i01_profile_labels_are_pseudonyms(self):
        w = World(self)
        email_dir = w.t / ("1-first.last" + chr(64) + "example.invalid")
        (email_dir / "projects" / "proj1").mkdir(parents=True)
        w.write([w.rec()])
        sid2 = uid()
        w.write([w.rec(sid=sid2)], name=sid2 + ".jsonl", profile=email_dir)
        w.write([w.rec(sid=sid2)], name=uid() + ".jsonl", profile=email_dir)
        rc, rep, out, err = w.run(profiles=[w.prof, email_dir])
        self.assertEqual(rc, 0, err)
        self.assertEqual([p["files"] for p in rep["profiles"]], [1, 2])
        for p in rep["profiles"]:
            self.assertRegex(p["label"], r"^p[0-9a-f]{8}$")
        for needle in ("example.invalid", "first.last", "profA"):
            self.assertNotIn(needle, out + err)

    def test_i01_default_profile_roots(self):
        w = World(self)
        h = w.t / "fakehome"
        (h / ".claude").mkdir(parents=True)
        for n in ("b2", "a1"):
            (h / ".claude-swap-backup" / "sessions" / n).mkdir(parents=True)
        (h / ".claude-swap-backup" / "sessions" / "afile").write_text("x")
        got = ingest.default_profile_roots(h)
        self.assertEqual(got, [h / ".claude", h / ".claude-swap-backup" / "sessions" / "a1",
                               h / ".claude-swap-backup" / "sessions" / "b2"])

    def test_i02_default_allowlist_and_worktree_root(self):
        w = World(self)
        al = ingest.default_allowlist(w.root)
        self.assertEqual([l for _, l in al], ["repo", "nawi", "prototypes"])
        self.assertEqual([Path(p) for p, _ in al], [w.root, w.root / "nawi", w.root / "prototypes"])
        main = w.t / "main"
        (main / ".git" / "worktrees" / "wt1").mkdir(parents=True)
        wt = w.t / "wt1"
        wt.mkdir()
        gitdir = str(main / ".git" / "worktrees" / "wt1").replace(BS, "/")
        (wt / ".git").write_text("gitdir: " + gitdir + "\n")
        self.assertEqual(ingest.resolve_repo_root(wt), main)
        self.assertEqual(ingest.resolve_repo_root(main), main)

    def test_i03_outside_session_yields_no_events(self):
        w = World(self)
        out_sid = uid()
        other = str(w.t / "elsewhere")
        w.write([w.call("toolx okword"), w.call("toolx zzoutsidecanary", cwd=other, sid=out_sid),
                 w.rec("user", "zzoutsidetext", cwd=other, sid=out_sid)])
        w.write([w.call("toolx zzoutsidecanary2", cwd=other, sid=out_sid)], name=out_sid + ".jsonl")
        # an event-bearing record with no cwd at all is outside the allowlist
        w.write([w.call("toolx zznocwdcanary", cwd=""), w.rec("user", "x", cwd="")],
                name=uid() + ".jsonl")
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        blob = w.events_bytes().decode()
        self.assertIn("okword", blob)  # positive control: the allowlisted record is there
        for canary in ("zzoutsidecanary", "zzoutsidetext", "zznocwdcanary"):
            self.assertNotIn(canary, blob + out + err)
        self.assertEqual({e["session"] for e in w.events()}, {w.sid})
        self.assertEqual(rep["records_outside_allowlist"], 5)

    def test_i03_sibling_directory_with_the_same_prefix_is_outside(self):
        w = World(self)
        w.write([w.call("toolx okword"), w.call("toolx zzsiblingcanary", cwd=str(w.root) + "-old"),
                 w.call("toolx zzupcanary", cwd=str(w.root / "x" / ".." / ".." / "other"))])
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        blob = w.events_bytes().decode()
        self.assertIn("okword", blob)
        self.assertNotIn("zzsiblingcanary", blob)
        self.assertNotIn("zzupcanary", blob)
        self.assertEqual(rep["records_outside_allowlist"], 2)

    def test_n_project_label_most_specific(self):
        w = World(self)
        (w.root / "nawi").mkdir()
        w.write([w.call("toolx a", cwd=str(w.root / "nawi" / "src")), w.call("toolx b")])
        r = subprocess.run([sys.executable, str(HV / "ingest.py")] + w.args("--allow", str(w.root / "nawi") + "=nawi")[:0]
                           + ["--profile-root", str(w.prof), "--allow", str(w.root) + "=repo",
                              "--allow", str(w.root / "nawi") + "=nawi", "--repo-root", str(w.root),
                              "--store", str(w.store), "--home", str(w.home), "--denylist", str(w.deny)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(e["project"] for e in w.events()), ["nawi", "repo"])


class Coverage(unittest.TestCase):
    def test_i04_counters(self):
        w = World(self)
        w.write([w.call("toolx one")])
        s2 = uid()
        w.write([w.call("toolx two", sid=s2)], name=s2 + ".jsonl")
        s3 = uid()
        w.write([w.call("toolx three", cwd=str(w.t / "x"), sid=s3)], name=s3 + ".jsonl")
        w.write(["not json {"], name="agent-j.jsonl", sub=Path(w.sid) / "subagents")
        jd = Path(w.sid) / "subagents" / "workflows" / "wf1"
        w.write(["also not json"], name="journal.jsonl", sub=jd)
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 1)
        self.assertEqual(rep["files_scanned"], 5)
        self.assertEqual(rep["files_allowlisted"], 2)
        self.assertEqual(rep["files_ingested"], 2)
        self.assertEqual(rep["files_failed"], 1)
        self.assertEqual(rep["files_skipped_nontranscript"], 1)
        self.assertEqual(rep["failures"][0]["reason"], "bad_json")

    def test_i05_journal_never_parsed_unknown_shape_fails(self):
        w = World(self)
        w.write([w.call("toolx one")])
        jd = Path(w.sid) / "subagents" / "workflows" / "wf1"
        w.write(["\x00 not json at all"], name="journal.jsonl", sub=jd)
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        self.assertEqual(rep["files_skipped_nontranscript"], 1)
        self.assertEqual(rep["files_failed"], 0)
        w.write([w.call("toolx one")], name="notes.jsonl")
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 1)
        self.assertEqual(rep["failures"][0]["reason"], "unknown_path_shape")
        self.assertIn("unknown path shape", err)

    def test_skip_types_counted_not_silent(self):
        w = World(self)
        w.write([w.call("toolx one"), {"type": "ai-title", "x": 1}, {"type": "mode"}])
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        self.assertEqual(rep["records_skipped_by_type"], {"ai-title": 1, "mode": 1})


class Drift(unittest.TestCase):
    CASES = [
        ("unknown_record_type", "unknown record type 'mystery-kind'", lambda w: {"type": "mystery-kind", "cwd": "zzcanary"}),
        ("unknown_block_type", "unknown content-block type 'hologram'",
         lambda w: w.rec("assistant", [{"type": "hologram", "text": "zzcanary"}])),
        ("missing_field", "missing required field 'sessionId'",
         lambda w: {k: v for k, v in w.rec(content="zzcanary").items() if k != "sessionId"}),
        ("bad_json", "unparseable JSON", lambda w: '{"zzcanary": not json'),
        ("unsupported_version", "unsupported version '9.9.9'",
         lambda w: w.rec(content="zzcanary", ver="9.9.9")),
    ]

    def test_i07_five_drift_fixtures(self):
        for reason, expect, bad in self.CASES:
            with self.subTest(reason):
                w = World(self)
                good_sid = uid()
                w.write([w.call("toolx good", sid=good_sid)], name=good_sid + ".jsonl")
                bad_sid = uid()
                w.write([w.call("toolx first", sid=bad_sid), bad(w)], name=bad_sid + ".jsonl")
                rc, rep, out, err = w.run()
                self.assertEqual(rc, 1, err)
                self.assertIn(expect, err)
                self.assertIn("line 2", err)
                self.assertRegex(err, r"FORMAT p[0-9a-f]{8}:f[0-9a-f]{12} line 2")
                self.assertEqual(rep["failures"][0]["reason"], reason)
                self.assertEqual(rep["files_ingested"], 1)
                self.assertEqual(rep["files_failed"], 1)
                self.assertEqual({e["session"] for e in w.events()}, {good_sid})
                self.assertNotIn("zzcanary", out + err + w.events_bytes().decode())

    def test_unprintable_names_are_not_echoed(self):
        w = World(self)
        w.write([w.call("toolx first"), {"type": "Evil Type;rm -rf zzcanary"}])
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 1)
        self.assertNotIn("zzcanary", out + err)
        self.assertIn("<unprintable>", err)

    def test_i08_versions_seen(self):
        w = World(self)
        w.write([w.call("toolx a"), w.call("toolx b"), w.call("toolx c", ver="2.1.301")])
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        self.assertEqual(rep["versions_seen"], {"2.1.300": 2, "2.1.301": 1})


class Events(unittest.TestCase):
    def test_i09_schema_nulls_and_lf(self):
        w = World(self)
        tid = "tu_fixed1"
        w.write([
            w.rec("user", "hello"),
            w.rec("assistant", [{"type": "text", "text": "hi"},
                                {"type": "tool_use", "id": tid, "name": "Bash",
                                 "input": {"command": "rtk toolx build --jobs 4"}},
                                {"type": "thinking", "thinking": "zzthought"}]),
            w.rec("user", [{"type": "tool_result", "tool_use_id": tid, "is_error": True,
                            "content": [{"type": "text", "text": "Exit code 2\nboom 17"}]}],
                  toolUseResult={"durationMs": 1234}),
            w.rec("user", [{"type": "tool_result", "tool_use_id": "tu_other",
                            "content": "all fine"}]),
            w.rec("assistant", [{"type": "tool_use", "id": "tu_s", "name": "Skill",
                                 "input": {"skill": "sdlc-suite:engineering-integrity"}}]),
        ])
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        evs = w.events()
        self.assertEqual(rep["events_written"], len(evs))
        for e in evs:
            self.assertEqual(sch.validate_event(e), [], e)
            self.assertEqual(set(sch.EVENT_FIELDS) - set(e), set())
            self.assertEqual(e["harness"], "claude-code")
        by_kind = {}
        for e in evs:
            by_kind.setdefault(e["kind"], []).append(e)
        call = [e for e in by_kind["tool_call"] if e["tool"] == "Bash"][0]
        self.assertEqual(call["normalized_cmd"], "toolx build --jobs <num>")
        self.assertEqual(call["model"], "claude-fx-1")
        err_res = [e for e in by_kind["tool_result"] if e["is_error"] is True][0]
        self.assertEqual((err_res["exit_code"], err_res["duration"]), (2, 1234))
        self.assertEqual(err_res["err_sig"], "boom <num>")
        self.assertEqual(err_res["link"], call["link"])
        ok_res = [e for e in by_kind["tool_result"] if e["is_error"] is None][0]
        self.assertIsNone(ok_res["err_sig"])
        self.assertIsNone(ok_res["exit_code"])
        self.assertIsNone(ok_res["duration"])
        skill = [e for e in by_kind["tool_call"] if e["tool"] == "Skill"][0]
        self.assertEqual(skill["skill_invoked"], "sdlc-suite:engineering-integrity")
        self.assertEqual([e for e in evs if e["skill_invoked"]], [skill])
        self.assertNotIn("zzthought", w.events_bytes().decode())
        raw = w.events_bytes()
        self.assertNotIn(b"\r", raw)
        self.assertTrue(raw.endswith(b"\n"))
        self.assertEqual(validator(w)["violations"], {})

    def test_i10_sidechain_and_agent_type(self):
        w = World(self)
        w.write([w.call("toolx main")])
        sub = Path(w.sid) / "subagents"
        w.write([w.call("toolx side", isSidechain=True)], name="agent-abc123.jsonl", sub=sub)
        w.write([w.call("toolx sidetwo", isSidechain=False, attributionAgent="software-engineer")],
                name="agent-def456.jsonl", sub=sub)
        meta = w.prof / "projects" / "proj1" / sub / "agent-abc123.meta.json"
        meta.write_text(json.dumps({"agentType": "qa-engineer", "other": "zzignored"}))
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        evs = {e["normalized_cmd"]: e for e in w.events() if e["kind"] == "tool_call"}
        self.assertFalse(evs["toolx main"]["sidechain"])
        self.assertIsNone(evs["toolx main"]["parent_session"])
        for k, at in (("toolx side", "qa-engineer"), ("toolx sidetwo", "software-engineer")):
            self.assertTrue(evs[k]["sidechain"], k)
            self.assertEqual(evs[k]["parent_session"], w.sid)
            self.assertEqual(evs[k]["session"], w.sid)
            self.assertEqual(evs[k]["agent_type"], at)
            self.assertRegex(evs[k]["agent"], r"^[0-9a-f]{12}$")

    def test_i11_usage_counted_once_per_request(self):
        w = World(self)
        recs = []
        for _ in range(3):
            r = w.rec("assistant", [{"type": "text", "text": "a"}])
            r["message"]["id"] = "msg_same"
            recs.append(r)
        w.write(recs)
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        self.assertEqual(rep["tokens"], {"in": 100, "out": 50, "cache_write": 10, "cache_read": 1000})
        evs = w.events()
        self.assertEqual(len(evs), 3)
        self.assertEqual({e["model"] for e in evs}, {"claude-fx-1"})
        self.assertEqual(len({e["req"] for e in evs}), 1)
        # the same rule on the stored events
        self.assertEqual(sum(sum(v) for v in sch.request_usage(evs).values()), 1160)

    def test_i12_no_prose_stored(self):
        w = World(self)
        w.write([w.rec("user", "zzusercanary prose here"),
                 w.rec("assistant", [{"type": "text", "text": "zzassistantcanary answer"}])])
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        blob = w.events_bytes().decode()
        self.assertNotIn("zzusercanary", blob)
        self.assertNotIn("zzassistantcanary", blob)
        lens = {e["kind"]: e["text_len"] for e in w.events()}
        self.assertEqual(lens["user"], len("zzusercanary prose here"))
        self.assertEqual(lens["assistant_text"], len("zzassistantcanary answer"))

    def test_i22_paths_normalised_in_four_spellings(self):
        w = World(self)
        spells = []
        for p in (w.root, w.scratch, w.home):
            s = str(p)
            fw = s.replace(BS, "/")
            spells += [s, fw, json.dumps(s)[1:-1], s.upper(), s.lower(), fw.upper()]
        cmd = " ".join("toolx " + s + BS + "f.txt" for s in spells)
        w.write([w.call(cmd), w.call("toolx " + str(w.root) + BS + ".claude" + BS + "worktrees" + BS + "wf_x" + BS + "y.py")])
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        blob = w.events_bytes().decode().lower()
        for s in spells:
            self.assertNotIn(s.lower(), blob)
            self.assertNotIn(json.dumps(s.lower())[1:-1], blob)
        self.assertIn("<path:repo:", blob)
        self.assertIn("<path:scratch:", blob)
        self.assertIn("<path:home:", blob)

    def test_i23_tier1_withholds_record_by_index(self):
        w = World(self)
        w.deny.write_text("# test denylist\nacmecorp-fixture\n", encoding="utf-8")
        hidden = w.rec("assistant", [
            {"type": "text", "text": "benign sibling block"},
            {"type": "tool_use", "id": "tu_h", "name": "Bash",
             "input": {"command": 'toolx run "acmecorp-fixture"'}}])
        w.write([w.call("toolx okword"), w.call("toolx acmecorp-fixture"), hidden])
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        # the quoted literal is masked in normalized_cmd, so only the record-level check
        # can see it; it withholds every event of that record, the benign text block too
        self.assertEqual(rep["withheld"]["tier1"], {"denylist entry #1": 2})
        self.assertEqual(len(w.events()), 1)
        self.assertEqual(rep["redactor"]["tier1"], "active")
        self.assertIn("entry #1", err)
        self.assertNotIn("acmecorp-fixture", out + err + w.events_bytes().decode())
        self.assertIn("okword", w.events_bytes().decode())


class Cursor(unittest.TestCase):
    def test_i13_unchanged_rerun_is_a_noop(self):
        w = World(self)
        w.write([w.call("toolx a"), w.call("toolx b")])
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        before = sha(w.store / "events.jsonl")
        self.assertGreater(rep["lines_read"], 0)
        rc, rep2, out, err = w.run()
        self.assertEqual(rc, 0, err)
        self.assertEqual((rep2["lines_read"], rep2["events_written"]), (0, 0))
        self.assertEqual(sha(w.store / "events.jsonl"), before)
        self.assertEqual(rep2["files_ingested"], 1)

    def test_i14_appended_lines_read_exactly_once(self):
        w = World(self)
        p = w.write([w.call("toolx a")])
        w.run()
        w.append(p, [w.call("toolx b"), w.call("toolx c"), w.call("toolx d")])
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        self.assertEqual(rep["lines_read"], 3)
        self.assertEqual(rep["events_written"], 3)
        self.assertEqual(len(rep["files_grown"]), 1)
        self.assertEqual(rep["files_grown"][0]["lines"], 3)
        self.assertEqual(len(w.events()), 4)
        self.assertEqual(validator(w)["duplicates"], 0)

    def test_i15_partial_trailing_line(self):
        w = World(self)
        p = w.write([w.call("toolx a")])
        tail = json.dumps(w.call("toolx tail"))
        with open(p, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(tail[:40])
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        self.assertEqual(rep["lines_read"], 1)
        self.assertEqual(len(w.events()), 1)
        with open(p, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(tail[40:] + "\n")
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        self.assertEqual(rep["lines_read"], 1)
        self.assertEqual(len(w.events()), 2)
        rc, rep, out, err = w.run()
        self.assertEqual(rep["lines_read"], 0)
        self.assertEqual(validator(w)["duplicates"], 0)

    def test_i16_truncated_and_replaced_file(self):
        for how in ("truncate", "replace"):
            with self.subTest(how):
                w = World(self)
                p = w.write([w.call("toolx a"), w.call("toolx b"), w.call("toolx c")])
                w.run()
                self.assertEqual(len(w.events()), 3)
                if how == "truncate":
                    w.write([w.call("toolx z")])
                else:
                    w.write([w.call("toolx r%d" % i) for i in range(5)])
                rc, rep, out, err = w.run()
                self.assertEqual(rc, 0, err)
                self.assertEqual(len(rep["files_reset"]), 1)
                self.assertEqual(len(w.events()), 1 if how == "truncate" else 5)
                self.assertEqual(validator(w)["duplicates"], 0)
                self.assertNotIn("toolx a", w.events_bytes().decode())

    def test_failed_file_retries_and_recovers(self):
        w = World(self)
        p = w.write([w.call("toolx a"), "{broken"])
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 1)
        self.assertEqual(len(w.events()), 0)
        w.write([w.call("toolx a"), w.call("toolx b")])
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        self.assertEqual(len(w.events()), 2)

    def test_i17_selftest_gate_blocks_everything(self):
        w = World(self)
        w.write([w.call("toolx a")])
        with mock.patch.object(hv_scrub, "gate", return_value=["x"]):
            with mock.patch("sys.stderr"):
                rc = ingest.main(w.args())
        self.assertEqual(rc, 3)
        self.assertFalse(w.store.exists())

    def test_i21_lock_and_schema(self):
        w = World(self)
        w.write([w.call("toolx a")])
        w.store.mkdir()
        lock = w.store / "ingest.lock"
        lock.write_text("1 now\n")
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 2)
        self.assertIn("lock", err)
        old = os.stat(lock).st_mtime - 7 * 3600
        os.utime(lock, (old, old))
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        self.assertIn("stale lock", err)
        self.assertFalse(lock.exists())
        st = json.loads((w.store / "state.json").read_text())
        st["schema"] = 2
        (w.store / "state.json").write_text(json.dumps(st))
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 2)
        self.assertIn("rerun with --rebuild", err)
        rc, rep, out, err = w.run("--rebuild")
        self.assertEqual(rc, 0, err)
        self.assertEqual(len(w.events()), 1)

    def test_shorter_events_file_is_integrity_error(self):
        w = World(self)
        w.write([w.call("toolx a"), w.call("toolx b")])
        w.run()
        (w.store / "events.jsonl").write_bytes(b"")
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 4)
        self.assertIn("--rebuild", err)

    def test_longer_events_file_is_truncated(self):
        w = World(self)
        w.write([w.call("toolx a")])
        w.run()
        before = w.events_bytes()
        with open(w.store / "events.jsonl", "ab") as fh:
            fh.write(b'{"half written')
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        self.assertEqual(w.events_bytes(), before)


class Store(unittest.TestCase):
    def _run_default_store(self, w):
        a = ["--profile-root", str(w.prof), "--allow", str(w.root) + "=repo",
             "--repo-root", str(w.root), "--home", str(w.home), "--scratch", str(w.scratch),
             "--denylist", str(w.deny)]
        return subprocess.run([sys.executable, str(HV / "ingest.py")] + a,
                              capture_output=True, text=True, cwd=str(w.t))

    def test_f09_default_store_refused_when_not_gitignored(self):
        w = World(self)
        w.write([w.call("toolx a")])
        r = self._run_default_store(w)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("--store", r.stderr)
        self.assertFalse((w.root / ".claude" / "harvest").exists())

    def test_f09_default_store_used_when_gitignored(self):
        w = World(self)
        w.write([w.call("toolx a")])
        (w.root / ".gitignore").write_text("x\n.claude/harvest/\n", encoding="utf-8", newline="\n")
        r = self._run_default_store(w)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((w.root / ".claude" / "harvest" / "events.jsonl").exists())

    def test_i18_generated_field_shape_fails_closed(self):
        w = World(self)
        w.write([w.call("toolx good"), w.call("toolx evil", sid="../../x"),
                 w.call("toolx evil2", sid="a" + BS + "b")])
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        self.assertEqual(rep["shape_rejects"], {"session": 2})
        self.assertNotIn("../../x", out + err)
        self.assertNotIn("evil", w.events_bytes().decode())
        self.assertEqual(len(w.events()), 1)

    def test_i19_store_has_no_crlf(self):
        w = World(self)
        w.write([w.call("toolx a")])
        w.run()
        names = sorted(p.name for p in w.store.iterdir())
        self.assertIn("events.jsonl", names)
        self.assertIn("state.json", names)
        for p in w.store.iterdir():
            self.assertNotIn(b"\r\n", p.read_bytes(), p.name)
        salt = (w.store / "salt").read_text().strip()
        self.assertRegex(salt, r"^[0-9a-f]{64}$")

    def test_i20_sources_untouched_and_symlinks_not_followed(self):
        w = World(self)
        p = w.write([w.call("toolx a")])
        outside = w.t / "outside" / "projects" / "projX"
        outside.mkdir(parents=True)
        osid = uid()
        w.write([w.call("toolx zzlinkcanary", sid=osid)], name=osid + ".jsonl")
        out_file = outside / (osid + ".jsonl")
        out_file.write_text(json.dumps(w.call("toolx zzlinkcanary", sid=osid)) + "\n")
        made = 0
        try:
            os.symlink(out_file, w.prof / "projects" / "proj1" / (uid() + ".jsonl"))
            made += 1
        except (OSError, NotImplementedError):
            pass
        linkdir = w.prof / "projects" / "linked"
        try:
            os.symlink(outside, linkdir, target_is_directory=True)
            made += 1
        except (OSError, NotImplementedError):
            try:
                import _winapi
                _winapi.CreateJunction(str(outside), str(linkdir))
                made += 1
            except Exception:
                pass
        if not made:
            self.skipTest("neither a symlink nor a junction could be created here")
        (w.prof / "projects" / "proj1" / (osid + ".jsonl")).unlink()

        def snap():
            out = {}
            for dp, dn, fn in os.walk(w.t):
                if Path(dp).is_relative_to(w.store):
                    continue
                for f in fn:
                    q = Path(dp) / f
                    if q.is_symlink():
                        continue
                    st = q.stat()
                    out[str(q)] = (st.st_size, st.st_mtime_ns, sha(q))
            return out
        before = snap()
        rc, rep, out, err = w.run()
        self.assertEqual(rc, 0, err)
        self.assertGreaterEqual(rep["files_skipped_symlink"], 1)
        self.assertNotIn("zzlinkcanary", w.events_bytes().decode())
        self.assertEqual(snap(), before)
        self.assertTrue(p.exists())


if __name__ == "__main__":
    unittest.main(verbosity=1)
