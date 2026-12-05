#!/usr/bin/env python3
"""Leak scans for harvest: planted secrets, outside-allowlist canaries, drift canaries.

    python sdlc-suite/tools/test_harvest_leak.py

This file deliberately imports NEITHER redact.py NOR any harvest module: the
scanner that decides "nothing leaked" must not share code, patterns or bugs with
the thing it checks. Ingest and detect are driven only as subprocesses. Every
planted value is assembled at runtime so no source line here is a whole credential,
an email address or an absolute machine path. HARVEST_SRC is a test-side hook only.
"""

import getpass
import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

HV = Path(os.environ.get("HARVEST_SRC") or Path(__file__).resolve().parent / "harvest")
REPO_ROOT = Path(__file__).resolve().parents[2]
BS = chr(92)
_n = [0]


def uid():
    _n[0] += 1
    return str(uuid.UUID(int=0xDEF000 + _n[0]))


def tier2_positives():
    return {
        "abs_home_path": "C:" + BS + "Users" + BS + "someone" + BS + "proj",
        "email": "first.last" + chr(64) + "example.invalid",
        "private_ip": "10.4.2.19",
        "internal_host": "build.corp",
        "ticket_id": "AB#41207",
        "high_entropy": "aB3xQ7mZ2pR9" + "tL4wS8vN6yH1" + "kJ5cD0fG",
        "aws_access_key_id": "AK" + "IA" + "QX7ZPLM2RT4VN8WB",
        "aws_secret_key": "wJalr" + "XUtnF" + "EMI/K7" + "MDENG" + "/bPxRf" + "iCYq3x9Zk2Lm7",
        "slack_token": "xo" + "xb-" + "1234567890-0987654321-abcdefghijklmnop",
        "stripe_key": "sk" + "_live_" + "abcdefghijklmnop12345678",
        "hex_key": "9f86d081" + "884c7d65" + "9a2feaa0" + "c55ad015" + "a3bf4f1b" + "2b0b822c",
        "credential_assignment": "DB_PASS" + "WORD=" + "correct-horse-battery",
        "private_key_block": "-----BEGIN " + "RSA PRIVATE KEY-----",
    }


def forms(v):
    esc = json.dumps(v)[1:-1]
    out = set()
    for s in (v, esc):
        out.update({s, s.lower(), s.upper()})
    return out


def scan(blobs, values):
    """{name: [blob label, ...]} for every value found in any form in any blob."""
    found = {}
    for name, v in values.items():
        for label, data in blobs.items():
            if any(f.encode("utf-8") in data for f in forms(v)):
                found.setdefault(name, []).append(label)
    return found


def tree_blobs(d):
    out = {}
    for dp, _dn, fn in os.walk(d):
        for f in fn:
            p = Path(dp) / f
            out[str(p.relative_to(d))] = p.read_bytes()
    return out


class World:
    def __init__(self, tc):
        self.td = tempfile.TemporaryDirectory()
        tc.addCleanup(self.td.cleanup)
        self.t = Path(self.td.name).resolve()
        self.root = self.t / "repo"
        self.root.mkdir()
        self.home = self.t / "fxhome"
        self.home.mkdir()
        self.scratch = self.t / "scratch"
        self.scratch.mkdir()
        self.store = self.t / "store"
        self.deny = self.t / "denylist.txt"
        self.email_dir = "1-first.last" + chr(64) + "example.invalid"
        self.prof = self.t / "profiles" / self.email_dir
        (self.prof / "projects" / "proj1").mkdir(parents=True)
        self.transcripts = self.prof / "projects" / "proj1"
        self.outputs = {}

    def rec(self, typ, content, sid, cwd=None, ver="2.1.300", **kw):
        d = {"type": typ, "uuid": uid(), "sessionId": sid, "timestamp": "2026-11-01T10:00:00.000Z",
             "isSidechain": False, "version": ver, "cwd": str(self.root) if cwd is None else cwd,
             "message": {"content": content}}
        if typ == "assistant":
            d["message"].update(model="claude-fx-1", id="msg_" + uid()[-6:],
                                usage={"input_tokens": 5, "output_tokens": 2})
        d.update(kw)
        return d

    def call(self, sid, command, **kw):
        tid = "tu_" + uid()[-8:]
        return tid, self.rec("assistant", [{"type": "tool_use", "id": tid, "name": "Bash",
                                            "input": {"command": command}}], sid, **kw)

    def result(self, sid, tid, text, err=True):
        return self.rec("user", [{"type": "tool_result", "tool_use_id": tid, "is_error": err,
                                  "content": text}], sid)

    def write(self, sid, records):
        p = self.transcripts / (sid + ".jsonl")
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            for r in records:
                fh.write((r if isinstance(r, str) else json.dumps(r)) + "\n")
        return p

    def ingest(self, *extra):
        cmd = [sys.executable, str(HV / "ingest.py"), "--profile-root", str(self.prof),
               "--allow", str(self.root) + "=repo", "--repo-root", str(self.root),
               "--store", str(self.store), "--home", str(self.home),
               "--scratch", str(self.scratch), "--denylist", str(self.deny)] + list(extra)
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=str(self.t))
        self.outputs["ingest.stdout"] = r.stdout.encode()
        self.outputs["ingest.stderr"] = r.stderr.encode()
        return r

    def detect(self, *extra):
        cmd = [sys.executable, str(HV / "detect.py"), "--store", str(self.store)] + list(extra)
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=str(self.t))
        key = "detect%d" % len(self.outputs)
        self.outputs[key + ".stdout"] = r.stdout.encode()
        self.outputs[key + ".stderr"] = r.stderr.encode()
        return r

    def output_blobs(self):
        blobs = dict(self.outputs)
        for k, v in tree_blobs(self.store).items():
            blobs["store/" + k] = v
        return blobs


class PlantedSecrets(unittest.TestCase):
    def build(self):
        w = World(self)
        w.deny.write_text("# test denylist\nacmecorp-leak\n", encoding="utf-8")
        user = getpass.getuser()
        values = dict(tier2_positives())
        values["tier1_entry"] = "acmecorp-leak"
        home = str(w.home)
        values["home_backslash"] = home
        values["home_forward"] = home.replace(BS, "/")
        values["home_upper"] = home.upper()
        values["home_json"] = json.dumps(home)[1:-1]
        values["profile_dir_email"] = w.email_dir
        has_user = len(user) >= 4 and not all(c in "0123456789abcdef" for c in user.lower())
        if has_user:
            values["os_username"] = user
        w.values = values
        w.has_user = has_user
        pos = tier2_positives()
        for i in range(3):
            sid = uid()
            recs = []
            for name, v in pos.items():
                tid, c = w.call(sid, "toolx build --label %s %s" % (name.replace("_", "-"), v))
                recs += [c, w.result(sid, tid, "failed with %s at %s" % (v, v))]
            tid, c = w.call(sid, "toolx probe %s %s %s" % (home, home.replace(BS, "/"), home.upper()))
            recs += [c, w.result(sid, tid, "bad path %s" % home)]
            if has_user:
                tid, c = w.call(sid, "toolx whoami %s" % user)
                recs += [c, w.result(sid, tid, "name %s" % user)]
            tid, c = w.call(sid, "toolx org acmecorp-leak")
            recs += [c, w.result(sid, tid, "acmecorp-leak")]
            tid, c = w.call(sid, "python -c \"print('%s')\"" % pos["email"])
            recs += [c, w.result(sid, tid, "ok", err=False)]
            tid, c = w.call(sid, "toolx tail")
            recs += [c, w.result(sid, tid, "boom %s" % pos["stripe_key"])]
            w.write(sid, recs)
        return w

    def test_l01_no_planted_value_survives_ingest_and_detect(self):
        w = self.build()
        # positive control: the scanner finds every planted value in the input fixture
        inputs = tree_blobs(w.prof)
        inputs["denylist"] = w.deny.read_bytes()
        inputs["dirname"] = w.email_dir.encode()
        missing = set(w.values) - set(scan(inputs, w.values))
        self.assertEqual(missing, set(), "scanner cannot see these in the input")
        r = w.ingest()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertGreater(json.loads(r.stdout)["events_written"], 20)
        for extra in ([], ["--before", "2027-01-01T00:00:00Z"]):
            d = w.detect(*extra)
            self.assertEqual(d.returncode, 0, d.stderr)
        stdout = json.loads(w.outputs["detect2.stdout"] if "detect2.stdout" in w.outputs else w.outputs["detect1.stdout"])
        self.assertGreater(stdout["total"], 0, "the fixture should produce clusters so they get scanned too")
        found = scan(w.output_blobs(), w.values)
        self.assertEqual(found, {}, "planted values survived: %s" % sorted(found))
        self.assertGreater(len(w.output_blobs()), 5)

    def test_scanner_can_fail(self):
        blobs = {"x": b"prefix " + tier2_positives()["email"].upper().encode() + b" suffix"}
        self.assertIn("email", scan(blobs, tier2_positives()))
        blobs = {"x": json.dumps(tier2_positives()["abs_home_path"]).encode()}
        self.assertIn("abs_home_path", scan(blobs, tier2_positives()))

    def test_l02_quarantine_untouched_and_tier1_by_index(self):
        w = self.build()
        q_fixture = w.root / "learnings" / "quarantine"
        q_fixture.mkdir(parents=True)
        (q_fixture / "keep.md").write_text("existing\n")
        real_q = REPO_ROOT / "learnings" / "quarantine"

        def listing(d):
            if not d.exists():
                return None
            return sorted((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in d.rglob("*"))
        before = (listing(q_fixture), listing(real_q))
        r = w.ingest()
        self.assertEqual(r.returncode, 0, r.stderr)
        w.detect()
        self.assertEqual((listing(q_fixture), listing(real_q)), before)
        rep = json.loads(r.stdout)
        self.assertTrue(rep["withheld"]["tier1"])
        for k in rep["withheld"]["tier1"]:
            self.assertRegex(k, r"^denylist entry #\d+$")
        self.assertNotIn(b"acmecorp-leak", b"".join(w.output_blobs().values()))
        self.assertIn("entry #1", r.stderr)


class Canaries(unittest.TestCase):
    def test_l03_outside_and_drift_canaries_absent_everywhere(self):
        w = World(self)
        canary_out = "zzcanary" + "outside" + "77"
        canary_bad = "zzcanary" + "drift" + "88"
        good = uid()
        w.write(good, [w.call(good, "toolx fine")[1]])
        out_sid = uid()
        w.write(out_sid, [w.call(out_sid, "toolx %s" % canary_out, cwd=str(w.t / "elsewhere"))[1],
                          w.rec("user", canary_out, out_sid, cwd=str(w.t / "elsewhere"))])
        bad_sid = uid()
        w.write(bad_sid, [w.call(bad_sid, "toolx first")[1],
                          json.dumps({"type": "novel-kind-" + "x", "cwd": str(w.root), "note": canary_bad}),
                          ])
        bad2 = uid()
        w.write(bad2, [w.rec("assistant", [{"type": "hologram", "text": canary_bad}], bad2)])
        bad3 = uid()
        w.write(bad3, ["{" + canary_bad + " not json"])
        bad4 = uid()
        w.write(bad4, [w.rec("user", canary_bad, bad4, ver="9.9." + "9")])
        inputs = tree_blobs(w.prof)
        self.assertIn("canary_out", scan(inputs, {"canary_out": canary_out}))
        self.assertIn("canary_bad", scan(inputs, {"canary_bad": canary_bad}))
        r = w.ingest()
        self.assertEqual(r.returncode, 1)
        self.assertIn("FORMAT", r.stderr)
        w.detect()
        found = scan(w.output_blobs(), {"canary_out": canary_out, "canary_bad": canary_bad})
        self.assertEqual(found, {})
        evs = (w.store / "events.jsonl").read_text().splitlines()
        self.assertEqual({json.loads(e)["session"] for e in evs}, {good})


if __name__ == "__main__":
    unittest.main(verbosity=1)
