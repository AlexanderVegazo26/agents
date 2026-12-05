#!/usr/bin/env python3
"""Static checks over the harvest sources and tests: imports, network, eval, paths, emails, CRLF.

    python sdlc-suite/tools/test_harvest_static.py

Mechanical, read-only. The forbidden patterns are built from fragments so this file
does not trip the checks it implements. HARVEST_SRC is a test-side hook for the
red-before-green runs (it points at a mutated copy of the harvest directory).
"""

import ast
import getpass
import os
import re
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
HV = Path(os.environ.get("HARVEST_SRC") or TOOLS / "harvest")
REPO = TOOLS.parents[1]

SOURCES = sorted(HV.glob("*.py"))
STEMS = {p.stem for p in SOURCES}
FORBIDDEN_MODULES = {"subprocess", "socket", "ssl", "http", "urllib", "ftplib", "smtplib",
                     "asyncio", "ctypes"}
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__"}
FORBIDDEN_ATTR_CALLS = {("os", "system"), ("pickle", "load"), ("pickle", "loads"),
                        ("marshal", "load"), ("marshal", "loads"), ("os", "popen")}
TEXT_FILES = SOURCES + sorted(TOOLS.glob("test_harvest_*.py")) + sorted(HV.glob("*.md"))


def imports(path):
    out = []
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out += [a.name.split(".")[0] for a in n.names]
        elif isinstance(n, ast.ImportFrom):
            if n.level:
                out.append("<relative>")
            elif n.module:
                out.append(n.module.split(".")[0])
    return tree, out


class Imports(unittest.TestCase):
    def test_s1_imports_are_stdlib_harvest_or_redact(self):
        self.assertGreaterEqual(len(SOURCES), 9, "harvest sources not found")
        for p in SOURCES:
            _tree, mods = imports(p)
            for m in mods:
                ok = m in sys.stdlib_module_names or m in STEMS or m == "redact"
                self.assertTrue(ok, "%s imports %s" % (p.name, m))
                self.assertNotIn(m, FORBIDDEN_MODULES, "%s imports %s" % (p.name, m))

    def test_s1_no_eval_exec_pickle_or_shell(self):
        for p in SOURCES:
            tree, _ = imports(p)
            for n in ast.walk(tree):
                if not isinstance(n, ast.Call):
                    continue
                f = n.func
                if isinstance(f, ast.Name):
                    self.assertNotIn(f.id, FORBIDDEN_CALLS, "%s calls %s" % (p.name, f.id))
                elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
                    self.assertNotIn((f.value.id, f.attr), FORBIDDEN_ATTR_CALLS,
                                     "%s calls %s.%s" % (p.name, f.value.id, f.attr))

    def test_scope_fence_no_candidates_dir_or_new_definitions(self):
        self.assertFalse((HV / "candidates").exists())
        self.assertFalse((REPO / "harvest" / "candidates").exists())


class Paths(unittest.TestCase):
    def test_s2_no_machine_path_username_or_email(self):
        drive = re.compile("[A-Za-z]:" + "[\\\\/]+" + "Users" + "[\\\\/]", re.IGNORECASE)
        posix = [("/" + "home" + "/"), ("/" + "Users" + "/")]
        email = re.compile(r"[A-Za-z0-9._%+-]+" + chr(64) + r"[A-Za-z0-9-]+\.[A-Za-z]{2,}")
        home = str(Path.home())
        user = getpass.getuser()
        for p in TEXT_FILES:
            text = p.read_text(encoding="utf-8")
            self.assertIsNone(drive.search(text), p.name)
            for frag in posix:
                self.assertTrue(frag not in text, p.name)
            self.assertIsNone(email.search(text), p.name)
            if len(home) > 6:
                self.assertTrue(home.lower() not in text.lower(), p.name)
            if len(user) >= 5:
                self.assertTrue(user.lower() not in text.lower(), p.name)

    def test_s2_the_scanner_can_fail(self):
        drive = re.compile("[A-Za-z]:" + "[\\\\/]+" + "Users" + "[\\\\/]", re.IGNORECASE)
        self.assertIsNotNone(drive.search("C:" + chr(92) + "Users" + chr(92) + "x"))
        email = re.compile(r"[A-Za-z0-9._%+-]+" + chr(64) + r"[A-Za-z0-9-]+\.[A-Za-z]{2,}")
        self.assertIsNotNone(email.search("a.b" + chr(64) + "example.invalid"))


class Independence(unittest.TestCase):
    def test_s3_module_graph(self):
        for p in SOURCES:
            _t, mods = imports(p)
            if p.stem == "audit":
                self.assertFalse(set(mods) & (STEMS - {"audit"}), "audit imports a harvest module")
                self.assertNotIn("redact", mods)
            elif p.stem == "detect":
                self.assertFalse(set(mods) & {"recall", "audit", "ingest"}, "detect imports an oracle")
            elif p.stem != "recall":
                self.assertFalse(set(mods) & {"recall", "audit"}, "%s imports an oracle" % p.name)
        _t, mods = imports(HV / "detect.py")
        self.assertEqual(set(mods) & STEMS, {"hv_schema", "hv_store"})

    def test_s3_no_trap_token_in_detectors_or_normaliser(self):
        tokens = ["crl" + "f", "ffm" + "peg", "node " + "--check", "ErrorAction" + "Preference",
                  "chr(" + "92)", "dos2" + "unix"]
        for name in ("detect.py", "hv_normalise.py", "hv_registry.py", "hv_schema.py"):
            text = (HV / name).read_text(encoding="utf-8").lower()
            for t in tokens:
                self.assertTrue(t.lower() not in text, "%s mentions %s" % (name, t))


class Endings(unittest.TestCase):
    def test_s4_no_crlf_in_sources_or_tests(self):
        for p in TEXT_FILES:
            self.assertNotIn(b"\r\n", p.read_bytes(), p.name)
        self.assertTrue(TEXT_FILES)


if __name__ == "__main__":
    unittest.main(verbosity=1)
