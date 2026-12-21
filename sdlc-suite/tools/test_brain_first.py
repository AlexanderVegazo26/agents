"""Contract tests for the brain-first skill (sdlc-suite/skills/brain-first/SKILL.md).

    python3 sdlc-suite/tools/test_brain_first.py

The skill is a list of shell commands that pi, OpenCode and every other agent on the
machine run before a task, so a wrong subcommand or flag silently turns the memory check
into "memory: unavailable". The CLIs are not installed in CI, so their command surface is
pinned here (read from `bm tool --help` and `graph --help` on 2026-12-21); a new command in
the skill needs its subcommand and flags added below after checking the CLI's help.
"""
from __future__ import annotations

import json
import re
import shlex
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / "sdlc-suite/skills/brain-first/SKILL.md"
MANIFEST = ROOT / "live-install/manifest.json"

# subcommand -> flags the skill may use with it (pinned from each CLI's --help).
BM_TOOL = {
    "search": {"--compact", "--page-size", "--all-projects", "--project", "--since", "--path", "--lines"},
    "read": {"--section", "--start-line", "--end-line", "--project"},
    "context": {"--depth", "--since", "--compact", "--max-related", "--project"},
    "edit": {"--command", "--content", "--section", "--find-text", "--project"},
    "write": {"--title", "--directory", "--content", "--note-type", "--tags", "--project"},
    "project-list": set(),
}
GRAPH = {
    "facts": {"-n", "--group"},
    "nodes": {"-n", "--group"},
    "add": {"--name", "--group", "--when"},
    "status": set(),
}
WRITES = {("bm", "write"), ("bm", "edit"), ("bm", "delete"), ("bm", "move"),
          ("graph", "add"), ("graph", "add-file")}
# MCP tools that write (basic-memory and graphiti servers).
MCP_WRITES = ("bm_write", "bm_edit", "bm_delete", "bm_move", "add_memory", "add_triplet",
              "delete_episode", "delete_entity_edge", "clear_graph")
FLAG = re.compile(r"^--?[a-z][a-z-]*$")
CLI_START = re.compile(r"^(timeout \d+ )?(bm tool|graph) ")


def text() -> str:
    return SKILL.read_text(encoding="utf-8")


def frontmatter(src: str) -> dict[str, str]:
    m = re.match(r"---\n(.*?)\n---\n", src, re.S)
    assert m, f"{SKILL}: no frontmatter block at the top"
    return dict(line.split(": ", 1) for line in m.group(1).splitlines())


def section(src: str, heading: str) -> str:
    m = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", src, re.S | re.M)
    assert m, f"{SKILL}: no '## {heading}' section"
    return m.group(1)


def commands(src: str) -> list[tuple[str, str, list[str], str]]:
    """Every `bm tool <sub>` / `graph <sub>` invocation, from code blocks and inline code.

    Returns (cli, subcommand, flags, the line) tuples.
    """
    snippets = re.findall(r"```sh\n(.*?)```", src, re.S) + re.findall(r"`([^`\n]+)`", src)
    found = []
    for snippet in snippets:
        for line in snippet.splitlines():
            line = line.split("  #", 1)[0].strip()
            try:
                words = shlex.split(line)
            except ValueError:
                # A command line agents cannot parse either must not escape the checks.
                assert not CLI_START.match(line), f"{SKILL}: unparsable command: {line!r}"
                continue
            if words[:1] == ["timeout"] and len(words) > 2:
                words = words[2:]
            if words[:2] == ["bm", "tool"] and len(words) > 2:
                found.append(("bm", words[2], [w for w in words[3:] if FLAG.match(w)], line))
            elif words[:1] == ["graph"] and len(words) > 1:
                found.append(("graph", words[1], [w for w in words[2:] if FLAG.match(w)], line))
    return found


class Frontmatter(unittest.TestCase):
    def test_names_itself_and_carries_a_version(self):
        fm = frontmatter(text())
        self.assertEqual(fm.get("name"), "brain-first", f"frontmatter: {fm}")
        self.assertRegex(fm.get("version", ""), r"^\d+\.\d+\.\d+$", f"frontmatter: {fm}")

    def test_description_says_when_it_loads_and_when_not(self):
        desc = frontmatter(text()).get("description", "")
        self.assertIn("start of every", desc, "the trigger must say it loads at the start of a task")
        self.assertIn("Do NOT", desc, "the description must name the near-misses it skips")
        for cli in ("`bm`", "`graph`"):
            self.assertIn(cli, desc, f"description should name the {cli} CLI it depends on")


class Commands(unittest.TestCase):
    def test_skill_uses_both_memories(self):
        clis = {(c, s) for c, s, _, _ in commands(text())}
        self.assertIn(("bm", "search"), clis, "no `bm tool search` lookup in the skill")
        self.assertIn(("graph", "facts"), clis, "no `graph facts` lookup in the skill")

    def test_every_command_is_a_real_subcommand_with_real_flags(self):
        cmds = commands(text())
        self.assertGreater(len(cmds), 5, f"parsed too few commands, parser broken? {cmds}")
        for cli, sub, flags, line in cmds:
            surface = BM_TOOL if cli == "bm" else GRAPH
            self.assertIn(sub, surface, f"`{line}`: {cli} has no subcommand {sub!r} "
                                        f"(known: {sorted(surface)})")
            unknown = [f for f in flags if f not in surface[sub]]
            self.assertEqual(unknown, [], f"`{line}`: flags not pinned for {cli} {sub}")

    def test_the_before_step_only_reads(self):
        before = section(text(), "Before the task (read only)")
        writes = [line for cli, sub, _, line in commands(before) if (cli, sub) in WRITES]
        self.assertEqual(writes, [], "the lookup before a task must not write to memory")
        mcp = [t for t in MCP_WRITES if re.search(rf"\b{t}\b", before)]
        self.assertEqual(mcp, [], "the lookup before a task must not call MCP write tools")

    def test_lookups_are_time_boxed(self):
        before = section(text(), "Before the task (read only)")
        for line in re.findall(r"```sh\n(.*?)```", before, re.S)[0].splitlines():
            self.assertRegex(line, r"^timeout \d+ ", f"lookup without a time limit: {line!r}")

    def test_mcp_basic_memory_calls_name_their_project(self):
        before = section(text(), "Before the task (read only)")
        self.assertIn("all_projects=true", before,
                      "bm_search over MCP fails without project/projects/all_projects")

    def test_destructive_calls_appear_only_as_prohibitions(self):
        for line in text().splitlines():
            if "clear_graph" in line or "delete notes" in line:
                self.assertIn("never", line.lower(), f"destructive call not forbidden: {line!r}")

    def test_no_machine_paths(self):
        self.assertNotRegex(text(), r"/home/|/Users/|~/\.", "the skill ships publicly: no machine paths")


class LiveInstall(unittest.TestCase):
    def test_manifest_links_the_skill_where_pi_and_opencode_read_skills(self):
        links = json.loads(MANIFEST.read_text(encoding="utf-8"))["links"]
        mine = [l for l in links if l["src"] == "sdlc-suite/skills/brain-first"]
        self.assertEqual(
            [(l["dst"], l["group"]) for l in mine],
            [("~/.agents/skills/brain-first", "agent-skills")],
            f"{MANIFEST}: brain-first must be linked once into ~/.agents/skills",
        )
        self.assertTrue((ROOT / mine[0]["src"] / "SKILL.md").is_file())


if __name__ == "__main__":
    unittest.main()
