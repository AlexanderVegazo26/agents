#!/usr/bin/env python3
"""install.py never leaks the machine's catalog into this public tree, nor drops local changes."""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import install as ins  # noqa: E402

PRIVATE = "- `/home/someone/private.sh` (0 args): `ssh internal-host`"


class T(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="distill-install-"))
        for name in ins.FILES:
            (tmp / "src" / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp / "src" / name).write_text((HERE / name).read_text())
        saved = ins.SOURCE, ins.INSTALLED, ins.DATA
        self.addCleanup(lambda: (setattr(ins, "SOURCE", saved[0]), setattr(ins, "INSTALLED", saved[1]),
                                 setattr(ins, "DATA", saved[2])))
        ins.SOURCE, ins.INSTALLED, ins.DATA = tmp / "src", tmp / "installed", tmp / "data"

    def quiet(self, fn, *a):
        with contextlib.redirect_stdout(io.StringIO()):
            return fn(*a)

    def approve_something(self):
        md = ins.INSTALLED / "SKILL.md"
        md.write_text(ins.with_catalog(md.read_text(), PRIVATE))

    def test_committed_catalog_is_empty(self):
        self.assertEqual(ins.catalog_of((HERE / "SKILL.md").read_text()), ins.EMPTY)

    def test_catalog_survives_install_and_never_reaches_the_source(self):
        self.quiet(ins.install, False)
        self.approve_something()
        self.assertEqual(self.quiet(ins.check), 0, "a catalog alone is not a difference")
        md = ins.INSTALLED / "SKILL.md"
        md.write_text(md.read_text() + "\n- a new lesson\n")
        self.quiet(ins.pull)
        pulled = (ins.SOURCE / "SKILL.md").read_text()
        self.assertIn("a new lesson", pulled)
        self.assertNotIn("internal-host", pulled)
        self.quiet(ins.install, False)
        self.assertIn("internal-host", md.read_text())

    def test_install_refuses_to_drop_installed_changes(self):
        self.quiet(ins.install, False)
        engine = ins.INSTALLED / "scripts/distill.py"
        engine.write_text(engine.read_text() + "# improved\n")
        with self.assertRaises(SystemExit):
            self.quiet(ins.install, False)
        self.assertIn("# improved", engine.read_text())
        self.quiet(ins.install, True)
        self.assertNotIn("# improved", engine.read_text())

    def test_install_refuses_a_symlinked_destination(self):
        ins.INSTALLED.symlink_to(ins.SOURCE)
        with self.assertRaises(SystemExit):
            self.quiet(ins.install, True)


if __name__ == "__main__":
    unittest.main()
