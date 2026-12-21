#!/usr/bin/env python3
"""What changed, and which routing triggers that alone settles.

    python sdlc-suite/tools/change_scan.py                 # this repository's change
    python sdlc-suite/tools/change_scan.py --base main     # against another commit
    python sdlc-suite/tools/change_scan.py --root PATH --json

Prints the diff ref, every changed file with its role, and the ROUTING.md §1
triggers. It reads git and writes nothing. Without --base it compares the working
tree, committed and uncommitted work alike, with the merge base of HEAD and the
default branch.

Three lists, so that a silent scanner is never read as "no trigger fired":

    FIRED   the changed files settle it (a manifest changed, a migration exists)
    CHECK   a path or an added line suggests it; read the named files
    JUDGE   nothing in a diff can settle it; always printed

Exit 0 when the scan ran, 2 when it could not (not a repository, bad base).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

MANIFESTS = {
    "package.json", "requirements.txt", "pyproject.toml", "setup.py", "setup.cfg", "pipfile", "go.mod",
    "cargo.toml", "gemfile", "composer.json", "pom.xml", "build.gradle", "build.gradle.kts",
    "package.swift", "pubspec.yaml", "directory.packages.props",
}
LOCKS = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "poetry.lock", "uv.lock", "pipfile.lock",
    "go.sum", "cargo.lock", "gemfile.lock", "composer.lock",
}
MANIFEST_NAME = re.compile(
    r"^(.*requirements.*|constraints.*)\.(txt|in)$|\.(csproj|fsproj|vbproj|gemspec|cabal|versions\.toml)$|"
    r"^(environment\.ya?ml|mix\.exs|package\.swift|deno\.jsonc?|build\.sbt|cmakelists\.txt|podfile|conanfile\..+|vcpkg\.json)$|"
    r"(^|/)requirements/[^/]+\.(txt|in)$", re.I)
CODE = re.compile(r"\.(py|js|mjs|cjs|ts|tsx|jsx|vue|svelte|go|rs|java|kt|cs|rb|php|swift|c|cc|cpp|h|hpp|sh|ps1|scala|ex|exs|lua|dart)$", re.I)
# Prompts are behavior: an agent, skill or command definition is the product.
PROMPT = re.compile(r"(^|/)(agents|skills|commands)/.+\.md$|(^|/)(SKILL|CLAUDE|AGENTS|HERMES|\.hermes|ROUTING)\.md$", re.I)
TEST = re.compile(r"(^|/)(tests?|__tests__|e2e)/|(^|/)test_[^/]+$|[._-](test|spec)\.(py|rb|php|go|dart|[cm]?[jt]sx?)$|_test\.[^/]+$", re.I)
DOCS = re.compile(r"\.(md|mdx|rst|adoc|txt)$|(^|/)docs?/", re.I)
CONFIG = re.compile(r"\.(json|ya?ml|toml|ini|cfg|conf|properties|env)$|(^|/)(dockerfile|makefile|\.[^/]+)$", re.I)
MIGRATION = re.compile(r"(^|/)(migrations?|migrate|alembic)/|\.sql$|(^|/)schema\.(prisma|rb)$", re.I)
UI = re.compile(r"\.(tsx|jsx|vue|svelte|css|scss|html)$", re.I)

# (agent, what it suggests, pattern over an added line)
HINTS = [
    ("security-engineer", "auth, tokens or sensitive data", re.compile(
        r"auth(?!or(s|ed|ing|ship)?\b)|password|passwd|secret|api_?key|\btoken|jwt|oauth|session_?id|cookie|permission", re.I)),
    ("security-engineer", "an endpoint, IPC channel or process boundary", re.compile(
        r"\b(app|router|server)\.(get|post|put|patch|delete|use)\(|@\w+\.(route|get|post|put|patch|delete)\(|"
        r"ipc(Main|Renderer)|postMessage|\.listen\(|child_process|subprocess\.|createServer", re.I)),
    ("security-engineer", "parsing or writing externally supplied data", re.compile(
        r"JSON\.parse|json\.loads?\(|yaml\.(safe_)?load|pickle|XMLParser|unzip|zipfile|tarfile|"
        r"writeFile|write_(text|bytes)\(|open\(.*['\"][wax]b?\+?['\"]", re.I)),
    ("performance-engineer", "a latency, throughput or capacity claim", re.compile(
        r"\b(p9[59]|latency|throughput|req/s|rps)\b", re.I)),
]
JUDGE = [
    ("security-engineer", "a dependency, boundary, external input, user-chosen path or sensitive data the lists above missed"),
    ("ux-designer", "a user-facing interaction model is being decided"),
    ("qa-engineer", "a claim depends on runtime behavior that reading cannot settle"),
    ("solution-architect", "a technical decision has to outlive this change"),
    ("technical-writer", "docs elsewhere now describe behavior this change makes false"),
    ("(named agent)", "another agent handed an item to a named agent"),
]


class ScanError(Exception):
    pass


def git(root: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(root), "-c", "core.quotePath=false", *args],
                       capture_output=True)
    # Decoded here, not by text mode, which would turn a lone CR into a line break.
    if r.returncode:
        err = r.stderr.decode("utf-8", "replace").strip()
        raise ScanError(err.splitlines()[0] if err else f"git {args[0]} failed")
    return r.stdout.decode("utf-8", "replace")


ESCAPES = {"a": "\a", "b": "\b", "t": "\t", "n": "\n", "v": "\v", "f": "\f", "r": "\r", '"': '"', "\\": "\\"}


def header_path(line: str) -> str | None:
    """The path of a `+++ b/...` header, which git quotes when it holds a quote, backslash or tab."""
    rest = line[4:].rstrip("\t\r")
    if rest.startswith('"') and rest.endswith('"'):
        rest = re.sub(r'\\([abtnvfr"\\]|[0-7]{3})',
                      lambda m: ESCAPES.get(m[1]) or chr(int(m[1], 8)), rest[1:-1])
    return rest[2:] if rest.startswith("b/") else None


def is_manifest(path: str) -> bool:
    name = PurePosixPath(path).name
    return name.lower() in MANIFESTS or bool(MANIFEST_NAME.search(name) or MANIFEST_NAME.search(path))


def role(path: str) -> str:
    name = PurePosixPath(path).name.lower()
    if name in LOCKS:
        return "generated"
    if TEST.search(path):
        return "test"
    if is_manifest(path):
        return "config"
    if MIGRATION.search(path) or CODE.search(path) or PROMPT.search(path):
        return "implementation"
    if DOCS.search(path):
        return "docs"
    return "config" if CONFIG.search(path) else "implementation"


def default_base(root: Path) -> str | None:
    """Merge base of HEAD with the default branch, or None when there is none to compare with."""
    for ref in ("origin/HEAD", "origin/main", "origin/master", "main", "master"):
        try:
            return git(root, "merge-base", "HEAD", ref).strip()
        except ScanError:
            continue
    return None


def scan(root: Path, base: str | None = None) -> dict:
    root = Path(git(root, "rev-parse", "--show-toplevel").strip())
    untracked = [p for p in git(root, "ls-files", "-z", "--others", "--exclude-standard").split("\0") if p]
    dirty = bool(untracked) or bool(git(root, "status", "--porcelain", "--untracked-files=no").strip())
    if base is not None:
        if base.startswith("-"):
            raise ScanError(f"not a commit: {base!r}")
        start = git(root, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}").strip()
    else:
        start = git(root, "rev-parse", "--verify", f"{default_base(root) or 'HEAD'}^{{commit}}").strip()
    head = git(root, "rev-parse", "HEAD").strip()
    diff_ref = f"{start[:12]}..{'working tree' if dirty else head[:12]}"

    # -z: status, path pairs; --no-renames keeps every entry to one path.
    raw = git(root, "diff", "--no-ext-diff", "--no-renames", "--name-status", "-z", start).split("\0")
    files = {raw[i + 1]: raw[i][:1] for i in range(0, len(raw) - 1, 2)}
    files.update({p: "A" for p in untracked})

    added: dict[str, list[str]] = {}
    current = None
    in_hunk = False
    for line in git(root, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color", "--src-prefix=a/",
                    "--dst-prefix=b/", "--unified=0", start).split("\n"):
        if line.startswith("diff --git "):
            current, in_hunk = None, False
        elif line.startswith("@@"):
            in_hunk = True
        elif not in_hunk and line.startswith("+++ "):
            current = header_path(line)
        elif in_hunk and line.startswith("+") and current:
            added.setdefault(current, []).append(line[1:])
    for p in untracked:
        f = root / p
        if f.is_file() and not f.is_symlink() and f.stat().st_size < 1_000_000:
            added[p] = f.read_text(encoding="utf-8", errors="replace").split("\n")

    fired: dict[tuple[str, str], list[str]] = {}
    check: dict[tuple[str, str], list[str]] = {}
    code = []
    for path, status in sorted(files.items()):
        name = PurePosixPath(path).name.lower()
        r = role(path)
        if is_manifest(path) or name in LOCKS:
            check.setdefault(("security-engineer", "a dependency manifest changed: new runtime dependency?"), []).append(path)
        if MIGRATION.search(path) and r != "test":
            fired.setdefault(("database-engineer", "a schema or migration is involved"), []).append(path)
        if r == "implementation":
            code.append(path)
            if UI.search(path):
                check.setdefault(("ux-designer", "a UI file changed: is an interaction model being decided?"), []).append(path)
        elif r == "config":
            check.setdefault(("code-reviewer", "build, CI or runtime configuration changed"), []).append(path)
        if r in ("implementation", "config") and not PROMPT.search(path):
            for agent, what, pattern in HINTS:
                if any(pattern.search(x) for x in added.get(path, [])):
                    check.setdefault((agent, what), []).append(path)
    if code:
        fired[("code-reviewer", "implementation changed; owed before it is reported done")] = code

    def rows(d):
        return [{"agent": a, "why": w, "files": fs} for (a, w), fs in d.items()]

    return {"diffRef": diff_ref,
            "filesChanged": [{"path": p, "status": s, "role": role(p)} for p, s in sorted(files.items())],
            "fired": rows(fired), "check": rows(check),
            "judge": [{"agent": a, "why": w} for a, w in JUDGE]}


def render(r: dict, limit: int = 40) -> str:
    out = [f"diffRef: {r['diffRef']}", f"files: {len(r['filesChanged'])}"]
    out += [f"  {f['status']} {f['role']:<14} {f['path']}" for f in r["filesChanged"][:limit]]
    if len(r["filesChanged"]) > limit:
        out.append(f"  ... {len(r['filesChanged']) - limit} more (--json lists all)")
    for title, key in (("FIRED", "fired"), ("CHECK (suggested by text, read the files)", "check")):
        out.append(f"{title}:")
        for t in r[key]:
            more = f" and {len(t['files']) - 5} more" if len(t["files"]) > 5 else ""
            out.append(f"  {t['agent']}: {t['why']} [{', '.join(t['files'][:5])}{more}]")
        if not r[key]:
            out.append("  none seen in the diff")
    out.append("JUDGE (a diff cannot settle these):")
    out += [f"  {t['agent']}: {t['why']}" for t in r["judge"]]
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=".")
    ap.add_argument("--base")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        r = scan(Path(args.root), args.base)
    except (ScanError, OSError) as e:
        print(f"change_scan: {e or 'not a commit: ' + str(args.base)}", file=sys.stderr)
        return 2
    print(json.dumps(r, indent=2, ensure_ascii=False) if args.json else render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
