---
description: List what a change touches (diff ref, files with roles) and which routing triggers git alone can settle, before deciding which agents to invoke
argument-hint: [base ref, default the merge base with the default branch]
---

Run the script. It reads git and writes nothing:

```
python "${CLAUDE_PLUGIN_ROOT}/tools/change_scan.py" --root .
```

Use `python3` where there is no `python`, as on many Linux systems.

If a base ref was given, add `--base <ref>`: $ARGUMENTS

- **FIRED** is settled by the changed files. Invoke the agent.
- **CHECK** is a text match. Read the named files, then invoke the agent or state
  the fact that shows the condition is absent.
- **JUDGE** is what a diff cannot show. Decide each one yourself.

An empty FIRED or CHECK list means the script saw nothing, not that no trigger
fired. If it exits non-zero, say so and check the triggers by reading the diff.
