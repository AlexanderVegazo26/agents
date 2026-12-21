#!/usr/bin/env python3
"""change_scan.py against real git repositories. Exit 0 on pass, 1 on fail."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOL = Path(__file__).resolve().parent / "change_scan.py"


class ChangeScanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="change-scan-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.git("init", "-q", "-b", "main")
        self.write("app.py", "x = 1\n")
        self.write("package.json", '{"dependencies": {"a": "1"}}\n')
        self.commit()

    def git(self, *a):
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *a], check=True, capture_output=True)

    def write(self, rel, text):
        f = self.root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8", newline="\n")

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")

    def run_tool(self, *a):
        return subprocess.run([sys.executable, str(TOOL), "--root", str(self.root), *a],
                              capture_output=True, encoding="utf-8")

    def scan(self, *a):
        r = self.run_tool("--json", *a)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def agents(self, r, key):
        return {t["agent"] for t in r[key]}

    def test_roles_and_file_triggers(self):
        self.write("app.py", "x = 2\n")
        self.write("db/migrations/001_add.sql", "ALTER TABLE t ADD c int;\n")
        self.write("tests/test_app.py", "password = 'fixture'\n")
        self.write("docs/guide.md", "token\n")
        r = self.scan()
        self.assertEqual({f["path"]: f["role"] for f in r["filesChanged"]}, {
            "app.py": "implementation", "db/migrations/001_add.sql": "implementation",
            "tests/test_app.py": "test", "docs/guide.md": "docs"})
        self.assertEqual(self.agents(r, "fired"), {"code-reviewer", "database-engineer"})
        self.assertEqual(r["check"], [], "tests and docs must not raise a security hint")
        self.assertTrue(r["diffRef"].endswith("..working tree"))

    def test_docs_only_change_fires_nothing_but_still_lists_what_it_cannot_see(self):
        self.write("README.md", "hello\n")
        r = self.scan()
        self.assertEqual((r["fired"], r["check"]), ([], []))
        self.assertIn("qa-engineer", self.agents(r, "judge"))

    def test_dependency_and_auth_are_hints_with_their_files(self):
        self.write("package.json", '{"dependencies": {"a": "1", "b": "2"}}\n')
        self.write("login.py", "def check(password): ...\n")
        r = self.scan()
        files = [f for t in r["check"] if t["agent"] == "security-engineer" for f in t["files"]]
        self.assertEqual(sorted(files), ["login.py", "package.json"])

    def test_authorization_words_are_hints(self):
        for i, word in enumerate(("authorize(user)", "isAuthorized", "unauthorized", 'h["Authorization"]')):
            self.write(f"m{i}.py", word + "\n")
        files = [f for t in self.scan()["check"] if "auth" in t["why"] for f in t["files"]]
        self.assertEqual(files, ["m0.py", "m1.py", "m2.py", "m3.py"])

    def test_uncommitted_work_does_not_hide_the_branch_commits(self):
        self.git("checkout", "-q", "-b", "feature")
        self.write("migrations/1.sql", "ALTER TABLE t ADD c int;\n")
        self.commit()
        self.write("stray.txt", "x\n")
        r = self.scan()
        self.assertIn("database-engineer", self.agents(r, "fired"))
        self.assertEqual({f["path"] for f in r["filesChanged"]}, {"migrations/1.sql", "stray.txt"})

    def test_roles_and_manifests_by_name(self):
        sys.path.insert(0, str(TOOL.parent))
        import change_scan as cs
        for p in ("requirements-dev.txt", "requirements/base.txt", "constraints.txt", "a/App.csproj",
                  "gradle/libs.versions.toml", "environment.yml", "mix.exs", "CMakeLists.txt"):
            self.assertTrue(cs.is_manifest(p), p)
            self.assertEqual(cs.role(p), "config", p)
        self.assertFalse(cs.is_manifest("docs/requirements.md"))
        for p, want in {"docs/conf.py": "implementation", "api-spec.yaml": "config", "spec/openapi.yaml": "config",
                        "src/a.spec.ts": "test", "agents/x.md": "implementation", "skills/a/SKILL.md": "implementation",
                        "ROUTING.md": "implementation", "CLAUDE.md": "implementation",
                        "pi/AGENTS.md": "implementation", "docs/a.md": "docs", "Dockerfile": "config"}.items():
            self.assertEqual(cs.role(p), want, p)
        self.assertEqual(cs.header_path('+++ "b/a\\"b\\\\c.py"'), 'a"b\\c.py')

    def test_removed_lines_and_the_word_author_are_not_hints(self):
        self.write("a.py", "token = 1\nkeep = 1\n")
        self.commit()
        self.write("a.py", "keep = 1\nauthor = 'x'\n")
        self.assertEqual(self.scan()["check"], [])

    def test_an_added_line_that_looks_like_a_diff_header_does_not_hide_the_next(self):
        self.write("a.py", "keep = 1\n")
        self.commit()
        self.write("a.py", "keep = 1\n++ b/other.py\npassword = 1\n")
        self.assertEqual([t["files"] for t in self.scan()["check"]], [["a.py"]])

    def test_clean_branch_is_compared_with_the_default_branch(self):
        self.git("checkout", "-q", "-b", "feature")
        self.write("new name é.py", "y = 1\n")
        self.commit()
        r = self.scan()
        self.assertEqual([f["path"] for f in r["filesChanged"]], ["new name é.py"])
        self.assertNotIn("working tree", r["diffRef"])

    def test_a_scan_that_cannot_run_exits_2(self):
        self.assertEqual(self.run_tool("--base", "nope").returncode, 2)
        self.assertEqual(self.run_tool("--base=--output=x").returncode, 2)
        self.assertFalse((self.root / "x").exists())
        with tempfile.TemporaryDirectory(prefix="change-scan-none-") as d:
            r = subprocess.run([sys.executable, str(TOOL), "--root", d], capture_output=True)
            self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    result = unittest.main(exit=False).result
    sys.exit(0 if result.wasSuccessful() else 1)
