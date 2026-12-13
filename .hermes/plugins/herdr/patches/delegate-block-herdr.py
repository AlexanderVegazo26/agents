#!/usr/bin/env python3
"""Idempotently add `herdr` to Hermes' DELEGATE_BLOCKED_TOOLS, the way model_combo was added.

Delegated children inherit the parent's toolsets. The herdr plugin already refuses to act inside a delegated
child (agent.delegation_context.is_delegated_child_context), but the tool should not be offered to a child at
all. Patches every install workspace plus ~/.hermes/hermes-agent. Rerun after `hermes update`, then restart
the gateway. NOT applied by the plugin or its tests: the owner runs it.
Usage: delegate-block-herdr.py [--check]
"""
import glob, os, sys
H = os.path.expanduser("~/.hermes")
REL = "agent/subagents/toolsets.py"
ANCHOR = '        "model_combo",'
LINE = '        "herdr",  # LOCAL PATCH: no launching/killing coding agents in the parent\'s name (herdr plugin)\n'
targets = glob.glob(f"{H}/installs/*/environments/*/workspace/{REL}") + [f"{H}/hermes-agent/{REL}"]
rc, seen = 0, 0
for p in targets:
    if not os.path.exists(p):
        continue
    seen += 1
    s = open(p).read()
    if '"herdr"' in s:
        print(f"already patched: {p}"); continue
    if "--check" in sys.argv:
        print(f"NOT patched: {p}"); rc = 1; continue
    lines = s.splitlines(keepends=True)
    idx = [i for i, l in enumerate(lines) if l.startswith(ANCHOR)]
    if len(idx) != 1:
        print(f"ANCHOR MISSING, skipped (add herdr to DELEGATE_BLOCKED_TOOLS by hand): {p}"); rc = 1; continue
    lines.insert(idx[0] + 1, LINE)
    open(p + ".tmp", "w").write("".join(lines)); os.replace(p + ".tmp", p)
    print(f"patched: {p}")
if not seen:
    print(f"no {REL} found under {H}"); rc = 1
sys.exit(rc)
