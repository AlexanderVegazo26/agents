#!/usr/bin/env python3
"""Unit tests for the harvest normaliser, scrubber, registry and shape validators.

    python sdlc-suite/tools/test_harvest_normalise.py

Synthetic fixtures only; every planted secret is assembled at runtime so no source
line here is a whole credential. HARVEST_SRC (a test-side hook only) points the
suite at a mutated copy of the harvest directory for the red-before-green runs.
"""

import json
import os
import sys
import unittest
from pathlib import Path

HV = Path(os.environ.get("HARVEST_SRC") or Path(__file__).resolve().parent / "harvest")
REDACT_DIR = HV.parent
sys.path.insert(0, str(HV))
sys.path.insert(0, str(REDACT_DIR))

import hv_normalise as nrm  # noqa: E402
import hv_registry as reg  # noqa: E402
import hv_schema as sch  # noqa: E402
import hv_scrub as scr  # noqa: E402
import redact  # noqa: E402

BS = chr(92)
REPO = "C:/fx/repo"
SCR = "C:/fx/scr"
HOME = "C:/fx/hm"


def make_norm(**kw):
    args = dict(repo_roots=[REPO], scratch=[SCR], home=[HOME], identities=["fxuser9"])
    args.update(kw)
    return nrm.Normaliser(**args)


def norm_cmd(cmd, n=None):
    return (n or make_norm()).normalize_command(cmd)[0]


class AllowlistTests(unittest.TestCase):
    ENTRIES = [(REPO, "repo"), (REPO + "/nawi", "nawi"), (REPO + "/prototypes", "prototypes")]

    def test_n01_kh_in_03_cases(self):
        m = lambda c, entries=None, fold=True: nrm.match_allowlist(c, entries or self.ENTRIES, fold)
        self.assertEqual(m(REPO), "repo")
        self.assertIsNone(m(REPO + "-old"))
        self.assertIsNone(m(REPO + "/x/../../other"))
        # 'nawi-vex' is not a descendant of the nawi entry
        self.assertIsNone(m(REPO + "/nawi-vex", [(REPO + "/nawi", "nawi")]))
        self.assertEqual(m(REPO + "/.claude/worktrees/wf_x"), "repo")
        self.assertEqual(m(REPO.upper(), fold=True), "repo")
        self.assertIsNone(m(REPO.upper(), fold=False))
        self.assertEqual(m(REPO.replace("/", BS)), "repo")
        self.assertIsNone(m(None))
        self.assertIsNone(m(""))
        self.assertEqual(nrm.DEFAULT_FOLD, os.name == "nt")

    def test_n02_most_specific_label_wins(self):
        self.assertEqual(nrm.match_allowlist(REPO + "/nawi/src", self.ENTRIES, True), "nawi")
        self.assertEqual(nrm.match_allowlist(REPO + "/nawi", self.ENTRIES, True), "nawi")
        self.assertEqual(nrm.match_allowlist(REPO + "/prototypes/a", self.ENTRIES, True), "prototypes")
        self.assertEqual(nrm.match_allowlist(REPO + "/other", self.ENTRIES, True), "repo")
        rev = list(reversed(self.ENTRIES))
        self.assertEqual(nrm.match_allowlist(REPO + "/nawi/src", rev, True), "nawi")


class AnchorTests(unittest.TestCase):
    def test_n03_three_paths_all_spellings(self):
        n = make_norm()
        for root, name in ((REPO, "repo"), (SCR, "scratch"), (HOME, "home")):
            bs = root.replace("/", BS)
            spellings = [bs, root, json.dumps(bs)[1:-1], bs.upper(), bs.lower(), root.upper(),
                         "/" + root[0].lower() + root[2:]]
            for sp in spellings:
                text = "open %s%sx.py and %s" % (sp, BS, sp)
                out = n.expand(n.apply(text))
                self.assertNotIn(sp.lower(), out.lower(), (name, sp))
                self.assertIn("<%s>" % name, out)

    def test_worktree_under_repo_is_repo(self):
        n = make_norm()
        out = n.expand(n.apply(REPO + "/.claude/worktrees/wf_ab12/src/x.py"))
        self.assertEqual(out, "<repo>/src/x.py")

    def test_boundary_does_not_eat_sibling(self):
        n = make_norm()
        self.assertEqual(n.expand(n.apply(REPO + "-old/x")), REPO + "-old/x")

    def test_identity_token_masked_and_short_warned(self):
        warned = []
        n = make_norm(identities=["fxuser9", "ab"], warn=warned.append)
        self.assertEqual(n.expand(n.apply("by FXUSER9 and fxuser9x")), "by <user> and <user>x")
        self.assertTrue(warned)


class CommandTests(unittest.TestCase):
    def test_n04_literals_collapse(self):
        base = 'toolx build --jobs 4 "a b" deadbeef1234 %s/a.json 3f2b8c1e-1111-4222-8333-444455556666'
        other = 'toolx build --jobs 9 "zz" cafe0123abcd %s/b.json 9a9a9a9a-aaaa-4bbb-8ccc-dddd00001111'
        self.assertEqual(norm_cmd(base % SCR), norm_cmd(other % SCR))
        self.assertEqual(norm_cmd("toolx build -n 3"), norm_cmd("toolx build -n 99"))

    def test_n04_structure_differs(self):
        a = norm_cmd("toolx build --jobs 4")
        self.assertNotEqual(a, norm_cmd("tooly build --jobs 4"))
        self.assertNotEqual(a, norm_cmd("toolx test --jobs 4"))
        self.assertNotEqual(a, norm_cmd("toolx build --jobs 4 --fast"))
        self.assertNotEqual(a, norm_cmd("toolx build --jobs 4 && toolx test"))
        self.assertNotEqual(norm_cmd("python tools/eol_check.py --check"),
                            norm_cmd("python tools/generate_trees.py --check"))
        self.assertIn("tools/eol_check.py", norm_cmd("python " + REPO + "/tools/eol_check.py --check"))

    def test_n05_rewrite_prefix(self):
        self.assertEqual(norm_cmd("rtk git status"), norm_cmd("git status"))
        self.assertEqual(norm_cmd("rtk git status -s"), norm_cmd("git status -s"))
        self.assertIsInstance(reg.REWRITE_PREFIXES, tuple)
        self.assertIn("rtk", reg.REWRITE_PREFIXES)

    def test_stages_and_redirects_kept(self):
        out = norm_cmd("toolx a && toolx b | grep x 2>&1")
        self.assertIn("&&", out)
        self.assertIn("|", out)
        self.assertIn("2>&1", out)

    def test_bounded_and_truncated(self):
        out = norm_cmd("toolx " + " ".join("w%d" % i for i in range(400)))
        self.assertLessEqual(len(out), 512)
        self.assertTrue(out.endswith("<trunc>"))
        self.assertLessEqual(len(norm_cmd("x " * 200000)), 512)

    def test_unterminated_quote_does_not_raise(self):
        self.assertIsInstance(norm_cmd('toolx "never closed && ; |'), str)

    def test_n06_skill_invoked(self):
        n = make_norm()
        f = n.tool_features("Skill", {"skill": "sdlc-suite:engineering-integrity"})
        self.assertEqual(f["skill_invoked"], "sdlc-suite:engineering-integrity")
        for tool, inp in (("Bash", {"command": "ls"}), ("Read", {"file_path": REPO + "/a.py"}),
                          ("Edit", {"file_path": REPO + "/a.py"}), ("Agent", {"subagent_type": "x"}),
                          ("Other", {})):
            self.assertIsNone(n.tool_features(tool, inp)["skill_invoked"], tool)
        self.assertIsNone(n.tool_features("Skill", {})["skill_invoked"])

    def test_non_shell_tools_and_args_shape(self):
        n = make_norm()
        f = n.tool_features("Edit", {"file_path": REPO + "/sdlc-suite/a.py", "old_string": "x",
                                     "new_string": "y"})
        self.assertEqual(f["normalized_cmd"], "Edit <path:repo:py>")
        self.assertEqual(f["path_class"], "repo/sdlc-suite/*.py")
        self.assertEqual(f["args_shape"], "file_path:<path:repo:py>,new_string:text,old_string:text")
        self.assertEqual(n.tool_features("Agent", {"subagent_type": "qa"})["normalized_cmd"], "Agent qa")
        self.assertEqual(n.tool_features("mcp__0f0f0f0f-1111-4222-8333-444455556666__x", {})["tool"],
                         "mcp__<uuid>__x")


class ScriptTests(unittest.TestCase):
    def test_n07_shape_ignores_literals_not_structure(self):
        n = make_norm()
        a = n.script_shape('x = open("%s/a.txt").read()\nprint(x, 1)\n# note' % SCR)
        b = n.script_shape('x = open("%s/zz.txt").read()\nprint(x, 99)\n# other note' % SCR)
        c = n.script_shape('for line in open("%s/a.txt"):\n    print(line)\n' % SCR)
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)
        self.assertRegex(a, r"^[0-9a-f]{16}$")

    def test_n07_all_three_kinds_and_raw_body_absent(self):
        n = make_norm()
        marker = "zq_marker_value_77"
        cmds = {
            "python-c": 'python -c "print(\'%s\')"' % marker,
            "heredoc": "python - <<'EOF'\nprint('%s')\nEOF" % marker,
        }
        for kind, cmd in cmds.items():
            f = n.tool_features("Bash", {"command": cmd})
            self.assertEqual(f["script_kind"], kind)
            self.assertIsNotNone(f["script_shape"])
            self.assertNotIn(marker, json.dumps(f))
        f = n.tool_features("Write", {"file_path": SCR + "/t1.py", "content": "print('%s')\n" % marker})
        self.assertEqual(f["script_kind"], "scratch-py")
        self.assertNotIn(marker, json.dumps(f))
        f = n.tool_features("Write", {"file_path": REPO + "/t1.py", "content": "print('x')"})
        self.assertIsNone(f["script_kind"])
        f = n.tool_features("Write", {"file_path": SCR + "/t1.md", "content": "print('x')"})
        self.assertIsNone(f["script_kind"])

    def test_heredoc_replaced_in_command(self):
        out = norm_cmd("cat <<'EOF' > out.txt\nline one\nline two\nEOF\ntoolx next")
        self.assertIn("<<HEREDOC", out)
        self.assertNotIn("line one", out)
        self.assertIn("toolx next", out)

    def test_n08_error_signature(self):
        n = make_norm()
        text = "Exit code 2\n" + "\n".join("fail %d at %s/f%d.py uuid 3f2b8c1e-1111-4222-8333-444455556666 " % (i, SCR, i) + "x" * 80 for i in range(8))
        sig = n.error_signature(text)
        self.assertLessEqual(len(sig), 160)
        self.assertNotIn("Exit code", sig)
        self.assertNotIn(SCR, sig)
        self.assertNotIn("3f2b8c1e", sig)
        self.assertEqual(n.error_signature("Exit code 1\nboom 12"), n.error_signature("Exit code 7\nboom 99"))
        self.assertNotEqual(n.error_signature("boom 12"), n.error_signature("bang 12"))


class ReviewFixTests(unittest.TestCase):
    """Regressions for the confirmed findings of run 20261130T231020Z-sdlc-feature-3082."""

    PW = "hunt" + "er2pw"  # assembled so no source line is a whole credential

    def test_f01_attached_short_flag_value_masked(self):
        out = norm_cmd("mysql -u root -p" + self.PW + " db")
        self.assertNotIn(self.PW, out)
        self.assertIn("-p<v>", out)
        out = norm_cmd("toolx -P" + "Abc" + "Def")  # no digit: still a value, not a name
        self.assertNotIn("AbcDef", out)

    def test_f01_flag_names_still_kept(self):
        out = norm_cmd("toolx build -rf -xvf --jobs=4 -v -NoProfile -name")
        for kept in ("-rf", "-xvf", "--jobs=<v>", "-v", "-NoProfile", "-name"):
            self.assertIn(kept, out)

    def test_f02_first_positional_of_value_program_masked(self):
        self.assertNotIn(self.PW, norm_cmd("echo " + self.PW))
        self.assertNotIn("mysecretword", norm_cmd("echo mysecretword"))
        self.assertNotIn(self.PW, norm_cmd("toolx " + self.PW))  # digit: a value
        self.assertIn("git status", norm_cmd("git status"))
        self.assertIn("toolx build", norm_cmd("toolx build"))

    def test_f03_digit_heavy_program_token_masked(self):
        tok = "ab12cd34ef"
        self.assertNotIn(tok, norm_cmd(tok + " --x"))
        self.assertTrue(norm_cmd("python3 -V").startswith("python3"))

    def test_f04_parent_relative_paths_not_kept(self):
        out = norm_cmd("python ../client-x/run.py")
        self.assertNotIn("client-x", out)
        self.assertIn("<path:up:py>", out)
        out = norm_cmd("../other-project/bin/tool --x")
        self.assertNotIn("other-project", out)
        self.assertIn("scripts/run.py", norm_cmd("python ./scripts/run.py"))

    def test_f05_dot_profile_root_is_not_an_identity(self):
        ids = nrm.default_identities(profile_roots=[HOME + "/.claude",
                                                    HOME + "/s/1-someone_example.test"])
        self.assertNotIn(".claude", ids)
        self.assertIn("1-someone_example.test", ids)
        n = make_norm(identities=ids)
        self.assertEqual(n.path_class(n.apply(REPO + "/.claude/agents/x.md")), "repo/.claude/*.md")

    def test_f06_string_mask_is_linear_on_escaped_quote_runs(self):
        import time
        n = make_norm()
        body = '"' + (BS + '"') * 131072  # one 256 KiB line of escaped quotes
        t0 = time.perf_counter()
        n.script_shape(body)
        # measured: 7.9 s with the old regex, 0.13 s with the linear scanner
        self.assertLess(time.perf_counter() - t0, 2.0)

    def test_f06_string_mask_same_literals(self):
        m = nrm._mask_strings
        self.assertEqual(m('a "b" c'), "a <str> c")
        self.assertEqual(m("a 'b' c"), "a <str> c")
        self.assertEqual(m('a "b' + BS + '"c" d'), "a <str> d")
        self.assertEqual(m('x """multi\nline""" y'), "x <str> y")
        self.assertEqual(m('"open\n"x"'), '"open\n<str>')
        self.assertEqual(m('"' + "a" * 2001 + '"'), '"' + "a" * 2001 + '"')
        self.assertEqual(m('"un ' + "'q'"), '"un <str>')

    def test_f07_error_signature_masks_credentials(self):
        n = make_norm()
        for text, secret in (("Access denied for user admin using password " + self.PW, self.PW),
                             ("fatal: could not read Password for host: mypass" + "phrase", "mypassphrase"),
                             ("Invalid API key provided: abcd" + "1234efgh5678", "abcd1234efgh5678")):
            self.assertNotIn(secret, n.error_signature(text))


def _positives():
    return {
        "abs_home_path": "C:" + BS + "Users" + BS + "someone" + BS + "p",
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


class ScrubTests(unittest.TestCase):
    def test_n09_every_class_masked_then_published(self):
        pos = _positives()
        self.assertEqual(set(pos), set(redact.CLASSES), "a class has no fixture positive")
        for name, value in pos.items():
            raw = redact.redact("see " + value + " here", [], "normalized_cmd")
            self.assertFalse(raw.published, name)  # the fixture really is a positive
            v, masked, withheld = scr.scrub("see " + value + " here", "normalized_cmd", [])
            self.assertIsNone(withheld, name)
            self.assertIsNotNone(v, name)
            self.assertIn(name, masked)
            self.assertNotIn(value, v)
            self.assertTrue(redact.redact(v, [], "normalized_cmd").published, name)

    def test_n09_tier1_withholds_by_index(self):
        v, masked, withheld = scr.scrub("go to AcmeCorp now", "normalized_cmd", ["other", "acmecorp"])
        self.assertIsNone(v)
        self.assertEqual(withheld, "denylist entry #2")
        self.assertEqual(scr.tier1_hit(["x", "an ACMECORP y"], ["zzz", "acmecorp"]), 2)
        self.assertIsNone(scr.tier1_hit(["clean"], ["acmecorp"]))
        self.assertIsNone(scr.tier1_hit(["clean"], []))

    def test_clean_text_passes_unchanged(self):
        v, masked, withheld = scr.scrub("git status -s", "normalized_cmd", [])
        self.assertEqual((v, masked, withheld), ("git status -s", {}, None))
        self.assertEqual(scr.scrub(None, "x", []), (None, {}, None))


class RegistryTests(unittest.TestCase):
    def test_lists_are_disjoint_and_unknowns_are_not_declared(self):
        self.assertFalse(set(reg.EVENT_RECORD_TYPES) & set(reg.SKIP_RECORD_TYPES))
        self.assertFalse(set(reg.ASSISTANT_BLOCKS) & set(reg.ASSISTANT_BLOCKS_SKIP))
        self.assertFalse(set(reg.USER_BLOCKS) & set(reg.USER_BLOCKS_SKIP))
        self.assertNotIn("a-brand-new-type", reg.EVENT_RECORD_TYPES + reg.SKIP_RECORD_TYPES)

    def test_version_range_inclusive(self):
        lo, hi = reg.SUPPORTED_VERSIONS
        self.assertTrue(reg.version_supported(lo))
        self.assertTrue(reg.version_supported(hi))
        self.assertFalse(reg.version_supported("9.9.9"))
        self.assertFalse(reg.version_supported("2.1.99999999"))
        self.assertFalse(reg.version_supported("2.1"))
        self.assertFalse(reg.version_supported(None))

    def test_classify_path(self):
        u = "0f0f0f0f-1111-4222-8333-444455556666"
        self.assertEqual(reg.classify_path(("p", u + ".jsonl"))[0], "transcript")
        self.assertEqual(reg.classify_path(("p", u, "subagents", "agent-ab.jsonl"))[0], "transcript")
        self.assertEqual(reg.classify_path(("p", u, "subagents", "workflows", "w", "agent-x.jsonl"))[0],
                         "transcript")
        self.assertEqual(reg.classify_path(("p", u, "subagents", "workflows", "w", "journal.jsonl")),
                         ("nontranscript", "workflow-journal"))
        self.assertEqual(reg.classify_path(("p", "notes.jsonl")), (None, None))
        self.assertEqual(reg.classify_path(("p", u, "subagents", "other.jsonl")), (None, None))


def _valid_event():
    u = "0f0f0f0f-1111-4222-8333-444455556666"
    ev = {k: None for k in sch.EVENT_FIELDS}
    ev.update(schema=1, harness="claude-code", profile="p0123abcd", project="repo", session=u,
              uuid=u + "#0", ts="2026-11-01T10:00:00.000Z", kind="user", sidechain=False,
              src="f0123456789ab", line=1)
    return ev


class ShapeTests(unittest.TestCase):
    def test_valid_event_passes(self):
        self.assertEqual(sch.validate_event(_valid_event()), [])

    def test_n10_generated_fields_reject_paths(self):
        for field in ("session", "profile", "project", "src", "uuid", "ts", "parent_session"):
            for bad in ("../../x", "a/b", "a" + BS + "b"):
                ev = _valid_event()
                ev[field] = bad
                self.assertIn(field, sch.validate_event(ev), (field, bad))

    def test_missing_and_mistyped_fields_fail(self):
        ev = _valid_event()
        del ev["tool"]
        self.assertIn("tool", sch.validate_event(ev))
        ev = _valid_event()
        ev["is_error"] = 1
        self.assertIn("is_error", sch.validate_event(ev))
        ev = _valid_event()
        ev["kind"] = "thinking"
        self.assertIn("kind", sch.validate_event(ev))
        ev = _valid_event()
        ev["normalized_cmd"] = "x" * 513
        self.assertIn("normalized_cmd", sch.validate_event(ev))

    def test_request_usage_counts_each_request_once(self):
        u = "0f0f0f0f-1111-4222-8333-444455556666"
        evs = [{"session": u, "req": "aaaaaaaaaaaa", "tokens_in": 100, "tokens_out": 50,
                "tokens_cache_write": 10, "tokens_cache_read": 1000} for _ in range(3)]
        evs.append({"session": u, "req": "bbbbbbbbbbbb", "tokens_in": 7, "tokens_out": 3,
                    "tokens_cache_write": None, "tokens_cache_read": None})
        evs.append({"session": u, "req": None, "tokens_in": 5000})
        usage = sch.request_usage(evs)
        self.assertEqual(sum(sum(v) for v in usage.values()), 1170)


if __name__ == "__main__":
    unittest.main(verbosity=1)
