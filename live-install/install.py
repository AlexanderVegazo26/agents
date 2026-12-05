#!/usr/bin/env python3
"""Point every service on this machine at one stable checkout of this repository.

    python3 live-install/install.py check            # dry run: what would change; exit 1 on drift
    python3 live-install/install.py apply            # make the links match manifest.json
    python3 live-install/install.py init             # create the live checkout (a detached worktree)
    python3 live-install/install.py pull             # fast-forward the live checkout, then apply

`check` never writes. `apply` only replaces a symlink that already points into some checkout of this
repository, or creates a missing one. A real file or directory, and a symlink to anywhere else, is
reported as a conflict and left alone unless --force is given. Nothing is restarted: the commands
that make a service notice are printed, per group, and you run them.

Options: --live DIR (default ~/.local/share/agents-live), --home DIR (default $HOME, for tests).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
MANIFEST = HERE / "manifest.json"
DEFAULT_LIVE = Path.home() / ".local" / "share" / "agents-live"


def load(manifest: Path = MANIFEST) -> dict:
    return json.loads(manifest.read_text(encoding="utf-8"))


def expand(m: dict, home: Path) -> list[dict]:
    """The manifest's links with ~ and {profile} resolved, one entry per destination."""
    out = []
    for e in m["links"]:
        for prof in (m["profiles"] if e.get("per_profile") else [None]):
            dst = e["dst"].replace("{profile}", prof or "")
            dst = home / dst[2:] if dst.startswith("~/") else Path(dst)
            out.append({"src": e["src"], "dst": dst, "group": e["group"]})
    return out


def in_tree(src: str, tree: set[str]) -> bool:
    return src in tree or any(p.startswith(src + "/") for p in tree)


def main_tree() -> set[str]:
    """Paths that origin/main would give the live checkout (used before it exists)."""
    git("fetch", "-q", "origin", "main", cwd=REPO)
    return set(git("ls-tree", "-r", "--name-only", "origin/main", cwd=REPO).splitlines())


def classify(link: dict, live: Path, tree: set[str] | None = None) -> tuple[str, str]:
    """(state, detail). States: ok, create, repoint, conflict, skip, error.

    tree: files origin/main has, consulted instead of the disk while the live checkout is absent."""
    target, dst = live / link["src"], link["dst"]
    present = in_tree(link["src"], tree) if tree is not None else target.exists()
    if not present:
        return "error", f"{link['src']} is not in {'origin/main' if tree is not None else 'the live checkout'}"
    if dst.is_symlink():
        current = Path(os.readlink(dst))
        if current == target:
            return "ok", ""
        if str(current).endswith("/" + link["src"]):
            return "repoint", f"currently points at {current}"
        return "conflict", f"is a link to {current}, which is not a checkout of this repo"
    if dst.exists():
        return "conflict", "is a real file or directory"
    if not dst.parent.is_dir():
        return "skip", f"{dst.parent} does not exist (profile or tool not installed)"
    return "create", ""


def relink(dst: Path, target: Path) -> None:
    """Atomic: build the new link beside the old one, then rename over it."""
    tmp = Path(tempfile.mktemp(prefix=f".{dst.name}.", dir=dst.parent))
    os.symlink(target, tmp)
    try:
        os.replace(tmp, dst)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


def plan(m: dict, live: Path, home: Path, tree: set[str] | None = None) -> list[tuple[dict, str, str]]:
    return [(l, *classify(l, live, tree)) for l in expand(m, home)]


def run_check(m: dict, live: Path, home: Path, tree: set[str] | None = None) -> int:
    rows = plan(m, live, home, tree)
    counts: dict[str, int] = {}
    for link, state, detail in rows:
        counts[state] = counts.get(state, 0) + 1
        if state != "ok":
            print(f"  {state:<9} {link['dst']}  {detail}".rstrip())
    summary = ", ".join(f"{n} {s}" for s, n in sorted(counts.items()))
    print(f"live checkout: {live}\n{len(rows)} links: {summary}")
    return 0 if set(counts) <= {"ok", "skip"} else 1


def run_apply(m: dict, live: Path, home: Path, force: bool) -> int:
    changed, groups, blocked = 0, set(), 0
    for link, state, detail in plan(m, live, home):
        dst, target = link["dst"], live / link["src"]
        if state in ("create", "repoint") or (force and state == "conflict" and dst.is_symlink()):
            relink(dst, target)
            changed += 1
            groups.add(link["group"])
            print(f"  linked    {dst}")
        elif state in ("conflict", "error"):
            blocked += 1
            print(f"  {state:<9} {dst}  {detail}  (left alone)")
    print(f"{changed} link(s) written, {blocked} left alone")
    for g in sorted(groups):
        for cmd in m["after_apply"].get(g, []):
            print(f"  after {g}: {cmd}")
    return 1 if blocked else 0


def git(*args: str, cwd: Path) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"git {' '.join(args)} failed in {cwd}:\n{r.stderr.strip()}")
    return r.stdout.strip()


def run_init(live: Path) -> int:
    if (live / ".git").exists():
        print(f"{live} already exists")
        return 0
    git("fetch", "origin", "main", cwd=REPO)
    live.parent.mkdir(parents=True, exist_ok=True)
    git("worktree", "add", "--detach", str(live), "origin/main", cwd=REPO)
    print(f"created {live} at origin/main")
    return 0


def run_pull(m: dict, live: Path, home: Path) -> int:
    if not (live / ".git").exists():
        sys.exit(f"{live} is not a checkout; run `init` first")
    if git("status", "--porcelain", "--untracked-files=no", cwd=live):
        sys.exit(f"{live} has local changes; it must stay a clean copy of main")
    git("fetch", "origin", "main", cwd=live)
    git("checkout", "--detach", "origin/main", cwd=live)
    print(f"live checkout now at {git('rev-parse', '--short', 'HEAD', cwd=live)}")
    return run_apply(m, live, home, force=False)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["check", "apply", "init", "pull"])
    ap.add_argument("--live", type=Path, default=DEFAULT_LIVE)
    ap.add_argument("--home", type=Path, default=Path.home())
    ap.add_argument("--manifest", type=Path, default=MANIFEST)
    ap.add_argument("--force", action="store_true", help="apply: also replace a symlink to elsewhere")
    a = ap.parse_args(argv)
    m = load(a.manifest)
    if a.cmd == "init":
        return run_init(a.live)
    if a.cmd == "pull":
        return run_pull(m, a.live, a.home)
    if not a.live.is_dir():
        if a.cmd == "apply":
            print(f"no live checkout at {a.live}; run `init` first")
            return 1
        print(f"no live checkout at {a.live} yet: showing what `init` + `apply` would do")
        return run_check(m, a.live, a.home, tree=main_tree()) or 1
    return run_check(m, a.live, a.home) if a.cmd == "check" else run_apply(m, a.live, a.home, a.force)


if __name__ == "__main__":
    sys.exit(main())
