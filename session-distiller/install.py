#!/usr/bin/env python3
"""Keep this source tree and the installed skill in step.

    python3 session-distiller/install.py check             # what differs; exit 1 if anything does
    python3 session-distiller/install.py install [--force] # this tree -> the installed skill
    python3 session-distiller/install.py pull              # installed skill -> this tree

The installed copy is a real directory, never a symlink to this tree: the engine writes the
approved-script catalog (your commands and paths) into its SKILL.md, and this repository is
public. The catalog is therefore kept on install and always emptied on pull.

Live hooks are separate: run the installed `distill.py install [--agent commandcode]`.
"""
from __future__ import annotations

import argparse
import difflib
import os
import re
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
INSTALLED = Path.home() / ".claude" / "skills" / "session-distiller"
DATA = Path(os.environ.get("DISTILL_HOME", Path.home() / ".claude" / "session-distiller"))
FILES = ("SKILL.md", "scripts/distill.py", "scripts/adapters.py", "scripts/test_distill.py")
CATALOG = re.compile(r"(<!-- catalog:begin -->\n).*?(\n<!-- catalog:end -->)", re.S)
EMPTY = "_No approved scripts yet._"


def with_catalog(text: str, body: str) -> str:
    return CATALOG.sub(lambda m: m.group(1) + body + m.group(2), text, count=1)


def catalog_of(text: str) -> str:
    m = CATALOG.search(text)
    return text[m.end(1):m.start(2)] if m else EMPTY


def clean(root: Path, name: str) -> str | None:
    """A file's content with the machine-specific catalog removed; None if absent."""
    path = root / name
    if not path.is_file():
        return None
    text = path.read_text()
    return with_catalog(text, EMPTY) if name == "SKILL.md" else text


def differing() -> list[str]:
    return [n for n in FILES if clean(SOURCE, n) != clean(INSTALLED, n)]


def check() -> int:
    names = differing()
    for name in names:
        sys.stdout.writelines(difflib.unified_diff(
            (clean(SOURCE, name) or "").splitlines(True), (clean(INSTALLED, name) or "").splitlines(True),
            f"source/{name}", f"installed/{name}"))
    print(f"{len(names)} file(s) differ" if names else "source and installed copy match")
    return 1 if names else 0


def install(force: bool) -> int:
    if INSTALLED.is_symlink():
        sys.exit(f"refusing: {INSTALLED} is a symlink; the installed copy must be its own directory")
    changed = [n for n in differing() if (INSTALLED / n).is_file()]
    if changed and not force:
        sys.exit("refusing: the installed copy differs in " + ", ".join(changed) +
                 "\nIt may hold self-improvements. Review with `check`, keep them with `pull`, or pass --force.")
    for name in FILES:
        text = (SOURCE / name).read_text()
        target = INSTALLED / name
        if name == "SKILL.md" and target.is_file():
            text = with_catalog(text, catalog_of(target.read_text()))
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.tmp")       # hooks may be reading it right now
        tmp.write_text(text)
        os.replace(tmp, target)
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    (DATA / "source").write_text(f"{SOURCE}\n")
    print(f"installed into {INSTALLED}")
    return 0


def pull() -> int:
    names = differing()
    missing = [n for n in FILES if not (INSTALLED / n).is_file()]
    if missing:
        sys.exit("refusing: not fully installed, missing " + ", ".join(missing))
    for name in names:
        (SOURCE / name).write_text(clean(INSTALLED, name))
    print(f"pulled {len(names)} file(s)" + (": " + ", ".join(names) if names else ""))
    if names:
        print("This repository is public: read `git diff` for private names, paths and commands before committing.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["check", "install", "pull"])
    ap.add_argument("--force", action="store_true", help="install: overwrite a changed installed copy")
    a = ap.parse_args()
    return check() if a.action == "check" else install(a.force) if a.action == "install" else pull()


if __name__ == "__main__":
    sys.exit(main())
