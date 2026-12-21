---
name: change-scan
description: "List what a change touches (diff ref, files with roles) and which routing triggers git alone can settle, before deciding which agents to invoke. Usage: /change-scan [base ref, default the merge base with the default branch]"
---

<!-- GENERATED from sdlc-suite/commands/change-scan.md — do not edit. Run python sdlc-suite/tools/generate_trees.py -->

`<the User instruction>` below is the text that followed `/change-scan`, shown as the `User instruction:` line of this message. If there is none, ask for it rather than guessing.

Run the script. It reads git and writes nothing:

```
python "sdlc-suite/tools/change_scan.py" --root .
```

Use `python3` where there is no `python`, as on many Linux systems.

If a base ref was given, add `--base <ref>`: <the User instruction>

- **FIRED** is settled by the changed files. Invoke the agent.
- **CHECK** is a text match. Read the named files, then invoke the agent or state
  the fact that shows the condition is absent.
- **JUDGE** is what a diff cannot show. Decide each one yourself.

An empty FIRED or CHECK list means the script saw nothing, not that no trigger
fired. If it exits non-zero, say so and check the triggers by reading the diff.
