# session-distiller

A skill that records the shell commands your coding agents run, classifies each session, and turns repeated commands and workflows into bash scripts. Recording, classification and script generation use no model: the same events give the same scripts. [`SKILL.md`](SKILL.md) is what the agent reads and documents every command.

| Agent | Live hooks | History import | Call counts for non-shell tools |
|---|---|---|---|
| Claude Code | yes | yes | yes |
| Command Code | yes | yes | yes |
| Pi, Kimi Code, Hermes Agent, OpenCode | no | yes | yes |

With the Claude Code hooks installed, the end of a Claude turn also imports the other agents' new history, at most every 10 minutes.

## Install

Needs Python 3 (standard library only) and bash. Tested on Linux. It uses `fcntl`, so it does not run on native Windows.

```sh
python3 session-distiller/install.py install                                      # copy the skill to ~/.claude/skills/
python3 ~/.claude/skills/session-distiller/scripts/distill.py sync                # import existing history
python3 ~/.claude/skills/session-distiller/scripts/distill.py install             # Claude Code live hooks
python3 ~/.claude/skills/session-distiller/scripts/distill.py install --agent commandcode
```

The last two edit that agent's user settings, after backing the file up. `uninstall` with the same arguments removes them. `--agent commandcode` also links the skill into `~/.commandcode/skills/`.

The installed copy is a separate directory on purpose: the engine writes your approved-script catalog into its `SKILL.md`. When the skill improves itself there, `install.py check` shows the difference and `install.py pull` brings it back here with the catalog emptied. Read the diff before committing it.

## What is stored, and where

Everything the engine records stays on your machine, in `~/.claude/session-distiller/` (mode 700): the command log, the generated scripts and `rules.json`. Nothing is sent anywhere by the engine.

- Shell commands are stored with detected secrets masked, and a command with a detected secret never becomes a script. Detection is pattern matching and can miss one, so treat the log as sensitive.
- For other tools only the name is stored, never the arguments.

## Safety

- A script reaches later sessions only after the user approves it. Approval is bound to a hash of the exact text that was shown, and a change in the command's shape needs a new one.
- The `risk=` label comes from regular expressions. It helps with review and is not a sandbox: read a script before approving it.
- Only values that have differed between runs become arguments, passed as quoted variables, so an argument is not evaluated again by the shell. A command that itself passes an argument to `eval`, `sh -c` or a remote shell still will be.
- A script exits if its working directory is gone, instead of running somewhere else.

## Limits

- Only shell commands become scripts. Background and interrupted commands are skipped.
- The Command Code live hook is built from the 1.93.4 source and tested with simulated payloads.

## Tests

`python scripts/test-agent -k session-distiller` from the repository root runs both suites with a temporary home directory.
