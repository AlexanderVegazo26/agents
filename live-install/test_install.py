"""Offline tests for install.py: a fake home, a fake live checkout, no git and no services.

    python3 live-install/test_install.py
"""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import install

MANIFEST = {
    "profiles": ["p1", "p2"],
    "after_apply": {"skills": ["reload skills"], "bin": ["nothing"]},
    "links": [
        {"src": "skills/a", "dst": "~/.tool/skills/a", "group": "skills"},
        {"src": "skills/a", "dst": "~/.tool/profiles/{profile}/skills/a", "group": "skills", "per_profile": True},
        {"src": "bin/x.py", "dst": "~/.local/bin/x", "group": "bin"},
    ],
}


class Fixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        t = Path(self._tmp.name)
        self.live, self.home, self.dev = t / "live", t / "home", t / "dev"
        for root in (self.live, self.dev):
            (root / "skills/a").mkdir(parents=True)
            (root / "skills/a/SKILL.md").write_text("x")
            (root / "bin").mkdir()
            (root / "bin/x.py").write_text("x")
        for d in (".tool/skills", ".tool/profiles/p1/skills", ".local/bin"):  # p2 is not installed
            (self.home / d).mkdir(parents=True)
        self.manifest = t / "manifest.json"
        self.manifest.write_text(json.dumps(MANIFEST))
        self.m = install.load(self.manifest)

    def tearDown(self):
        self._tmp.cleanup()

    def states(self):
        return {str(l["dst"].relative_to(self.home)): s for l, s, _ in install.plan(self.m, self.live, self.home)}

    def apply(self, force=False):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = install.run_apply(self.m, self.live, self.home, force)
        return rc, out.getvalue()


class Check(Fixture):
    def test_missing_links_are_create_and_a_missing_profile_is_skipped(self):
        s = self.states()
        self.assertEqual(s[".tool/skills/a"], "create")
        self.assertEqual(s[".tool/profiles/p1/skills/a"], "create")
        self.assertEqual(s[".tool/profiles/p2/skills/a"], "skip")

    def test_link_into_another_checkout_is_repoint_and_dry_run_writes_nothing(self):
        dst = self.home / ".tool/skills/a"
        os.symlink(self.dev / "skills/a", dst)
        self.assertEqual(self.states()[".tool/skills/a"], "repoint")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(install.run_check(self.m, self.live, self.home), 1)
        self.assertEqual(Path(os.readlink(dst)), self.dev / "skills/a")

    def test_real_directory_and_foreign_link_are_conflicts(self):
        (self.home / ".tool/skills/a").mkdir()
        os.symlink("/usr/bin/env", self.home / ".local/bin/x")
        s = self.states()
        self.assertEqual(s[".tool/skills/a"], "conflict")
        self.assertEqual(s[".local/bin/x"], "conflict")

    def test_source_missing_from_live_checkout_is_an_error(self):
        (self.live / "bin/x.py").unlink()
        self.assertEqual(self.states()[".local/bin/x"], "error")

    def test_tree_mode_judges_by_the_given_file_list_not_the_disk(self):
        link = {"src": "skills/a", "dst": self.home / ".tool/skills/a", "group": "skills"}
        self.assertEqual(install.classify(link, self.live / "nope", {"skills/a/SKILL.md"})[0], "create")
        self.assertEqual(install.classify(link, self.live / "nope", {"other"})[0], "error")


class Apply(Fixture):
    def test_apply_creates_repoints_and_is_idempotent(self):
        os.symlink(self.dev / "skills/a", self.home / ".tool/skills/a")
        rc, out = self.apply()
        self.assertEqual(rc, 0)
        self.assertIn("after skills: reload skills", out)
        self.assertEqual(Path(os.readlink(self.home / ".tool/skills/a")), self.live / "skills/a")
        self.assertEqual(Path(os.readlink(self.home / ".local/bin/x")), self.live / "bin/x.py")
        self.assertFalse((self.home / ".tool/profiles/p2").exists())  # a missing parent is never created
        self.assertEqual(set(self.states().values()), {"ok", "skip"})
        rc, out = self.apply()
        self.assertIn("0 link(s) written", out)

    def test_apply_never_touches_a_real_directory_or_a_foreign_link(self):
        (self.home / ".tool/skills/a").mkdir()
        (self.home / ".tool/skills/a/mine.txt").write_text("keep")
        os.symlink("/usr/bin/env", self.home / ".local/bin/x")
        rc, _ = self.apply()
        self.assertEqual(rc, 1)
        self.assertEqual((self.home / ".tool/skills/a/mine.txt").read_text(), "keep")
        self.assertEqual(os.readlink(self.home / ".local/bin/x"), "/usr/bin/env")

    def test_force_replaces_a_foreign_link_but_still_not_a_real_directory(self):
        (self.home / ".tool/skills/a").mkdir()
        os.symlink("/usr/bin/env", self.home / ".local/bin/x")
        self.apply(force=True)
        self.assertEqual(Path(os.readlink(self.home / ".local/bin/x")), self.live / "bin/x.py")
        self.assertTrue((self.home / ".tool/skills/a").is_dir() and not (self.home / ".tool/skills/a").is_symlink())


class Real(unittest.TestCase):
    def test_the_real_manifest_is_well_formed_and_its_sources_exist_in_this_tree(self):
        m = install.load()
        links = install.expand(m, Path("/h"))
        self.assertEqual(len({str(l["dst"]) for l in links}), len(links), "a destination is listed twice")
        for e in m["links"]:
            self.assertIn(e["group"], m["after_apply"], f"{e['dst']}: no after_apply entry for its group")
            self.assertTrue((install.REPO / e["src"]).exists(), f"{e['src']} is not in the repository")


if __name__ == "__main__":
    unittest.main()
