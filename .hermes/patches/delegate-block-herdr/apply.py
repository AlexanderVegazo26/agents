#!/usr/bin/env python3
"""Idempotently add `herdr` to Hermes' DELEGATE_BLOCKED_TOOLS, the way model_combo was added.

Delegated children inherit the parent's toolsets; the herdr plugin lists its `herdr` toolset in the static
TOOLSETS table (create_custom_toolset, as local_tiers does for local_models), and this puts the tool name on
the block list so Hermes strips it from a child. The plugin also refuses to act inside a delegated child
itself. Patches every install workspace plus ~/.hermes/hermes-agent. Rerun after `hermes update`, then
restart the gateway. The plugin and its tests never run this against a real install: the owner does.
Usage: apply.py [--check]
"""
import glob, os, re, sys
H = os.path.expanduser("~/.hermes")
REL = "agent/subagents/toolsets.py"
BLOCK = re.compile(r"(DELEGATE_BLOCKED_TOOLS\s*=\s*frozenset\(\s*\[)(.*?)(\n\s*\]\s*\))", re.S)
ENTRY = re.compile(r'^\s*"herdr"\s*,', re.M)
LINE = '        "herdr",  # LOCAL PATCH: no launching/killing coding agents in the parent\'s name (herdr plugin)'
targets = glob.glob(f"{H}/installs/*/environments/*/workspace/{REL}") + [f"{H}/hermes-agent/{REL}"]
rc, seen = 0, 0
for p in targets:
    if not os.path.exists(p):
        continue
    seen += 1
    s = open(p).read()
    m = BLOCK.search(s)
    if not m:
        print(f"BLOCK NOT FOUND, skipped (Hermes changed; add herdr to DELEGATE_BLOCKED_TOOLS by hand): {p}")
        rc = 1; continue
    if ENTRY.search(m.group(2)):  # an entry inside the block itself, not a mention elsewhere in the file
        print(f"already patched: {p}"); continue
    if "--check" in sys.argv:
        print(f"NOT patched: {p}"); rc = 1; continue
    new = s[:m.end(2)] + "\n" + LINE + s[m.end(2):]
    open(p + ".tmp", "w").write(new); os.replace(p + ".tmp", p)
    print(f"patched: {p}")
if not seen:
    print(f"no {REL} found under {H}"); rc = 1
sys.exit(rc)
