# live-install

One stable checkout of this repository, and one manifest that says which file every service,
agent and command on the machine reads from it.

Without it, Hermes, `llm-ask` and the agent skill folders were symlinked by hand into whatever
branch the working checkout happened to be on, so an unfinished edit went live the moment it was
saved. With it, the working checkout is only for development: nothing reaches a service until it is
merged to `main` and pulled into the live checkout.

```sh
python3 live-install/install.py check   # dry run: lists every link that would change; exit 1 on drift
python3 live-install/install.py init    # once: a detached worktree of origin/main at ~/.local/share/agents-live
python3 live-install/install.py apply   # make the links match manifest.json
python3 live-install/install.py pull    # after a merge: fast-forward the live checkout, then apply
```

`check` never writes. `apply` replaces a symlink only when it already points into a checkout of this
repository, and creates a missing one only where its parent directory exists (a profile that is not
installed is skipped). A real file or directory, or a link to anywhere else, is reported as a conflict
and left alone; `--force` replaces the foreign link but still never a real file. Nothing is restarted:
`apply` prints, per group, what makes a service notice (`manifest.json` → `after_apply`).

To add something a service should see, add a line to `manifest.json` and run `check`.
`src` is relative to the live checkout; `dst` may use `~` and `{profile}` (with `"per_profile": true`).

Stays outside it on purpose: `session-distiller` (its installed copy carries your command catalog and
this repository is public; see its own `install.py`), the CI snapshots under `.repo-loop/`, and the
Hermes config entries that name this repository as a working directory.

Tests: `python3 live-install/test_install.py`.
