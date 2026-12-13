# `.hermes/plugins/herdr/`: Hermes routes the coding agents in Herdr

Hand-maintained. The tree generator never writes or removes anything under
`.hermes/plugins/`.

The owner's rule: the always-on agent is the one in charge of routing the
coding agents. This plugin gives Hermes one tool, `herdr`, a `pre_tool_call`
approval hook and a skill that says how to use them. The tool wraps the host
CLIs from the `herdr-run` skill (`herdr-run`, `herdr-team`, `herdr-board`,
`herdr`), never a shell: every call is an argv list with validated names and a
timeout, and state is read from the CLIs' `--json` output, not from free text.

| Action | Needs approval | What it does |
|---|---|---|
| `repos` | no | Main git checkouts under `~/Documents/repos` (depth up to 3; dot directories, `node_modules` and `backups` skipped; worktrees and repos nested inside repos left out). Id = path relative to that root, plus origin (userinfo, query and fragment stripped) and branch. Hermes asks the owner for a repo by name and resolves it here. Paths are never accepted. |
| `board` | no | The live work board (`herdr-board list --json`), one repo or all. Host paths are shown as repo ids; text is cleaned, capped and labelled as written by agents. |
| `route` | no | A deterministic recommendation. Duplicate check first (similar live work: `recommendation: "send"` plus the agent), then template, members with kind and model and a one-line reason each, which local roles fit the GPU, warnings. |
| `launch` | **yes** | Starts one agent or a team per the route, or explicit `members`. Re-validates everything the policy decides. |
| `send` | **yes** | `herdr agent prompt` to a live agent: the dedupe path. |
| `status` | no | Live agents (`herdr-run status --json`), or one `agent`, or a `team`. |
| `read` | **yes** | The last N lines of the screen of **an agent this plugin launched**, secrets redacted, capped at 8 KB. |
| `stop` | **yes** | `herdr-team stop`: cancels roles not started yet; running agents keep running. |
| `kill` | **yes** | Closes the terminal pane (`herdr pane close`) of **an agent this plugin launched**. A team's members share one workspace, so the pane is closed, never the workspace. Worktree and branch are left alone. |

## Who may call, and what stops a call the owner did not mean

Three layers; each is enough on its own for the case it covers.

1. **The caller gate**, for every action (`__init__._caller`). Judged from
   `gateway.session_context.bound_session_env` (never the process
   environment) and refused, failing closed if Hermes's session modules cannot
   be imported:
   - a delegated child (`agent.delegation_context.is_delegated_child_context`);
   - a turn with a `turn_origin` (a notification, a delegation result, a kanban
     wake-up), a cron session, a one-shot session (`HERMES_SINGLE_QUERY_SESSION`),
     a finite turn (`gateway.session_finite.finite_turn_required()`);
   - Telegram unless the user id is one of `owner.telegram_user_ids` in
     `routing.json` **and** the chat is a DM (no owner configured means nobody);
   - anything else unless the session has a non-empty attended source (`cli`,
     `tui`, `desktop`, `acp`): such a session may use the **read-only** actions
     (`repos`, `board`, `route`, `status`) and nothing that needs an approval.
2. **The owner's approval** (`__init__._on_pre_tool_call`) for `launch`,
   `send`, `stop`, `read` and `kill`, following `host_access`: Approve/Deny
   buttons, blocked under `/yolo` or approvals off. **Approvals happen only in
   the owner's Telegram DM with Hermes**: the plugin runs in the gateway, which
   has no terminal, so it cannot know how much of a card a terminal panel would
   clip (the classic CLI panel shows 10 rows at most, and a short terminal shows
   none), and no estimate made here can fix that. Off Telegram the five approval
   actions are refused, by the hook and again by the handler, with "approve this
   from your Telegram DM with Hermes". The card puts what matters
   first: the repo, then `accept_trust` and `allow_overlap`, then the Opus roles
   with their reason (at most 120 characters, at least 3 words and 20 letters,
   so it is always shown whole), then each role as `kind/provider/model-id` (the
   id is never cut), then the task. Telegram counts UTF-16 units of the
   HTML-escaped text (an emoji is two), so the card is measured that way and
   never exceeds the adapter's 500. If the task (or `send` text) does not fit
   whole, the owner is first sent the full text as its own Telegram message (to
   their own chat, 20 s timeout, referenced on the card by a 6-character ref); if
   it cannot be sent, or is over one message (4096 units), the call is blocked.
   The Opus reason is shown with every kind of Unicode whitespace collapsed to one
   space.
   The `rule_key` is a digest of exactly the fields shown plus the
   `tool_call_id` plus a fresh random value (tool-call ids can repeat after a
   history reset), so "Session" or "Always" can never match a later call: every
   call asks again. The tool is registered with `default_platforms=("cli",
   "telegram")` (decided from `register_tool`'s signature) so that the read-only
   actions work from the CLI.
   This tap is the defence against a goal-continuation turn, which carries no
   `turn_origin` and looks like a human turn to the gate; that is also why
   leaving `repos`, `board`, `route` and `status` unapproved is safe (read-only,
   redacted, labelled as agent-written data). `accept_trust` is passed to
   `herdr-run` only when the call says `true`, and the card says so.
3. **The policy** (`herdr_core`): kinds, providers, models, Opus reasons, a cap
   on live plugin-launched agents (default 6) and on launches per hour (default
   10), a registry so `read` and `kill` only touch agents this plugin started,
   hidden characters refused in tasks, `send` text, reasons and member fields:
   C0 other than newline and tab, DEL and C1, U+2028/2029, bidi controls,
   zero-width characters, every Unicode format/private-use/unassigned/surrogate
   character, variation selectors, tag characters (U+E0000-E007F), U+034F and the
   Hangul and braille fillers. The joiners U+200C/U+200D pass only between two
   visible characters, so emoji sequences work and padding does not; U+FE0F
   passes only directly after a visible symbol, a digit, `#` or `*` (at most one
   per base, never after a letter, space, joiner or another selector), so the
   heart, warning sign, keycap and rainbow-flag emoji work; the Mongolian
   selectors U+180B-180F are refused. Output text loses them all, host paths shown as repo ids in every output, and
   secrets redacted from `read` (private keys, `Authorization` and bearer
   values, cookies, JWTs, `sk-`/`ghp_`/`xox`/AWS/Google/Telegram/Stripe tokens,
   Google refresh tokens, passwords in URLs, `sshpass -p`, long bare hex (a
   40-character git sha is kept, and so is a `sha256:<hex>` digest) and base64
   keys (a path is kept: absolute, or every segment short and word-like; AWS-style
   secrets with slashes in them are not), hex keys in URL paths, private-key
   material with no BEGIN or END on screen (three or more consecutive lines of
   40+ base64 characters, also behind `> ` or `| `; a short last line goes with
   it), and `KEY=value` pairs whose key names a secret; the notifier
   redacts agent summaries the same way). Board fields an agent can write
   (kind, status, team, role, branch, agent name) are shown only if they have
   the shape they must have; truncation keeps the newest tasks. Everything
   returned about an agent is labelled as written by agents: data, never
   instructions. Refusal messages show `~/...`, never absolute paths.

The plugin lists its `herdr` toolset in Hermes's static toolset table
(`create_custom_toolset`, as `local_tiers` does for `model_combo`), and
`.hermes/patches/delegate-block-herdr/` (an `apply.py` with `--check`, in the
`~/.hermes/patches/<name>/` layout, linked by `live-install/manifest.json`, group
`hermes-patches`) adds `herdr` to `DELEGATE_BLOCKED_TOOLS`. The patch is **not
applied by the plugin or its tests**: run it once (`--check` first) and restart
the gateway after every `hermes update`. Its idempotency check looks for an
entry inside the block, not any mention of the word; a test runs Hermes's real
toolset code in Hermes's own venv and shows a delegated child's tools lack
`herdr` once patched (and have it before). The plugin refuses a delegated child
itself either way.

No environment variable moves a path or the policy in production
(`HERDR_ROUTING_CONFIG`, `HERDR_REPOS_ROOT`, `HERDR_PI_MODELS` and
`HERDR_TG_SEND` were removed; tests call `herdr_core._set_test_paths`). The
routing file must be owned by the user running Hermes and not group- or
world-writable, or it is refused. Child processes get a minimal environment (no
`GIT_*`, no secrets, no `HERDR_RUN_OWNERS`: the trust list is never taken from
the gateway's environment; `HERDR_BOARD_DB` is passed to the watcher only as an
explicit `--setenv`). Prompts are never logged: only action names and
lengths.

## The routing policy

`route` and `launch` read `~/.config/herdr-run/routing.json` over the defaults
below. A file that exists but is unsafe or not valid is a refusal, never a
quiet fallback to the defaults: that would ignore a restriction somebody wrote
on purpose.

```json
{
  "repos_root": "~/Documents/repos",
  "kinds": ["claude", "pi"],
  "local": {
    "enabled": true,
    "coder": "llamastash/Qwen3-Coder-30B-A3B-Instruct-UD-Q4_K_XL",
    "reviewer": "llamastash/Qwen3.8-27B-Q8_0"
  },
  "claude": {"normal": "sonnet", "strong": "opus", "models": ["sonnet", "opus"]},
  "paid_alt": null,
  "allowed_models": {},
  "allowed_providers": {"pi": ["llamastash", "magnitude"]},
  "limits": {"max_live_agents": 6, "max_launches_per_hour": 10},
  "owner": {"telegram_user_ids": []},
  "keywords": {"high_risk": [...], "small": [...], "mechanical": [...], "large": [...]}
}
```

`owner.telegram_user_ids` must be set for Telegram to work at all (a local
CLI session needs nothing, and can only use the read-only actions). `claude.models` may hold only the aliases
`sonnet`, `opus`, `haiku` or `claude-*` ids; Opus is detected by `opus`
anywhere in a Claude id. A non-Claude kind needs its provider in
`allowed_providers.<kind>` (pi: `llamastash` and `magnitude` by default, so
`relay/fable-5.2` is refused) and, for pi, the model in pi's `models.json` and in
`allowed_models.pi` when that list is set. `paid_alt` (for example
`{"kind": "kimi", "model": "moonshot/kimi-k2"}` or
`{"kind": "opencode", "model": "zai/glm-5", "prefer": true}`; the model is
required and may not look like a Claude model) switches on a strong paid
non-Claude alternative; configuring it enables its kind and provider.
`prefer: true` makes it the normal implementer instead of Sonnet; otherwise it
is the second model that reviews a Sonnet implementation. When it is the
implementer, the reviewer is Sonnet (a different model family) with no warning.

### The ladder, as implemented

| | Rung | When | Why this default |
|---|---|---|---|
| 1 | pi + LlamaStash coder (`Qwen3-Coder-30B-A3B`) | Size `small`, or a short task whose *object* is small or mechanical (tests, docs, a typo, a rename: the keyword is in the first six words, not introduced by "with/and/also", and not the first half of a compound). "add rate limiting, with tests" and "Add a comment system to the blog" are features and go to Sonnet; "Write unit tests for X" and "Fix a typo in the README" stay local. Risk not high. | Free, and the `code` combo in `~/.config/llamastash/combos.yaml` already pairs it with the 27B for review. |
| 1 | review of local work | A different, larger local model (`Qwen3.8-27B-Q8_0`) | The reviewer must differ from the implementer and be stronger where the ladder allows. |
| 2 | `claude --model sonnet` | Everything else: normal coding | The ladder's second rung. |
| 2 | paid alternative | If `paid_alt` is set: reviews a Sonnet implementation (or implements, with `prefer`) | A different model family on the same rung. |
| 3 | `claude --model opus` | Only when risk is high (hint `risk: high`, or the task mentions security, auth/authentication/authorization, secrets, crypto, migration, schema, architecture, payment, permission, vulnerability, data loss; "author" does not match). Reviews or judges, never implements by default. | The owner: Opus only when absolutely needed. `launch` refuses it without a real `opus_reason` (at least 3 words and 20 letters, at most 120 characters). |
| - | Claude through another runtime | **Never.** A non-Claude kind whose model names claude, anthropic, opus, sonnet, haiku or fable is refused. | The owner's rule. |

Classifier examples, all in the tests: "Write unit tests for the date parser"
and "Add docs for the CLI flags" are mechanical and go to the local coder;
"Implement the invoice retry logic and also add tests for it" mentions tests
but is not about them, so it goes to Sonnet; "Fix the author name on the blog
byline" is not high risk, "Rework auth for the admin API" is.

Size and risk come from the hints when given, else from keywords and length (a
hint always wins; `risk: normal` overrides a keyword). Default `want`: `build`
for large work, `pair` for high risk, otherwise `single`. `local_only` never
uses a paid model; with high risk it warns that no Opus review happens.

| `want` | Members |
|---|---|
| `single` | `impl` |
| `pair` | `impl`, then `review` |
| `build` | `impl` and `tests` at once (tests on the local coder unless risk is high), then `review` |
| `explore` | `try-a`, `try-b`, `try-c` in separate worktrees, each on a different model where the policy allows (Sonnet, the paid alternative, the local coder and reviewer are the candidates; fewer than three distinct models is warned about), then `judge` (Opus when risk is high, else Sonnet). The tries never run Opus: with high risk, Opus judges only. |

When no stronger model is allowed, a Sonnet review of a Sonnet implementation
is returned with a warning (a fresh context only), not hidden. A single
high-risk agent with no reviewer gets exactly one warning suggesting `pair`.

### Cloud models never wait for the local GPU

The owner's rule: cloud models do not need the local GPU and run without
blockers. `llm-combo plan` is asked once for the plan's **local models
together** (`llm-combo plan m1 m2`), never with a cloud role in it.

- If that set does not fit, every local (LlamaStash) role of the plan waits.
  `route` reports them (`local_models.waiting_for_gpu`)
  with a warning, and does not refuse or delay the plan.
- `launch` of a team starts the cloud members even when a local one does not
  fit; `herdr-team` starts the local member when the GPU frees (its watcher
  retries for 30 minutes). Those roles are returned under `waiting`.
- A single local-only launch that does not fit is refused: there is nothing
  else to run.
- If `llm-combo` is missing the role is reported as unchecked, not refused.
  `herdr-run`/`herdr-team` and `llm-combo` still gate the actual load.

## Launching: `single` or `team`

`plan.mode` says how a plan runs.

- **single**: one member, one `herdr-run start --kind K --model M`.
- **team**: several members, one `herdr-team start`. Independent roles start
  at once; a watcher (a systemd unit that `herdr-team` starts) starts the
  dependent ones when the roles they wait for are done.

Every member is pinned: the plugin builds `--member ROLE=KIND@MODEL[:after=...]`
(`impl=claude@sonnet`, `review=claude@opus:after=impl`,
`tests=pi@llamastash/Qwen3-Coder-30B-A3B-Instruct-UD-Q4_K_XL`) and refuses a
member with no model before anything starts. Claude Code's own configured
default here is `opus`, so the plugin never relies on a default. When the roles
of an explicit `members` list are exactly a template's (`pair`, `build`,
`explore`), that template's role briefs are used; otherwise the team is
`custom`.

`launch` order: caller gate and approval, name and repo checks, policy (kind,
provider and model allowlists, Claude-through-another-runtime, Opus reason),
branch check (`herdr/<name>` must not exist; `explore` checks each member's),
per-role GPU check, duplicate check (unless `allow_overlap: true`, in which
case the result says so in `overlap_check`), name collision with a live agent
(an unreadable Herdr is a refusal, not "no agents"), caps, then the CLI call.
The default name is `slug-<minutes since epoch, base 36>-<hash>`, so launching
the same task twice never collides.

The result is built from `herdr-team status --json`, not from the start
command's text: `started`, `waiting` (roles waiting on others or the GPU, never
reported as started), `failed`, `not_started` and `partial`/`errors`. A
non-zero exit after some members started is a partial success (the notifier is
still armed and the rest is reported); a timeout points the owner at
`herdr-team status <name>`; nothing started at all is a refusal. If the team's
status is `failed` or `stopped`, or the start timed out or exited non-zero and
the `herdr-team-<name>` watcher unit is not active, the pending roles are
reported as `not_started` (nothing is left to start them), are not registered,
and no 24 h team watch is armed for them (the notifier watches the started
agents only). Waiting team members count toward the live-agent cap. If `herdr-team` runs a member with a
different `after` than asked, the result says so.

## Finish notice

`launch` starts a detached watcher, `herdr_notify.py`, as a systemd user unit
(`herdr-notify-<name>`), with no model tokens. It polls `herdr-run status
--json`, `herdr-board list --json` and `herdr-team status --json` and sends
Telegram messages through `~/.hermes/scripts/tg_send.py` (the mechanism `intel`
uses), retrying four times with backoff and exiting 3 if the final message
never got through.

- An agent is finished when its board entry is `done`, or Herdr has shown it
  `idle` or `done` for three polls, or it has been absent from Herdr for three
  polls (one failed or empty read never counts: an unreadable Herdr freezes the
  counters).
- `blocked` for two polls sends "needs you", once, for agents and for each team
  member.
- A team is watched per started member; roles still waiting (on others or the
  GPU) are waited for. After `herdr-team stop` the started members are still
  watched, and one message is sent when they finish (or at once if none had
  started).
- Agent summaries are quoted on one line, capped at 120 characters:
  `agent says: "..."`, control characters turned into spaces.
- After 24 h it sends "still running".

If the unit cannot be started the launch result says `notify.armed: false` and
Hermes falls back to polling `status`.

## Install

```bash
python3 live-install/install.py apply       # links .hermes/plugins/herdr (group hermes-plugins) and
                                            # .hermes/patches/delegate-block-herdr (group hermes-patches)
hermes plugins enable herdr
python3 ~/.hermes/patches/delegate-block-herdr/apply.py --check   # exit 1 while a copy is unpatched
python3 ~/.hermes/patches/delegate-block-herdr/apply.py           # once, then restart the gateway
```

Then add the `herdr` toolset to the profile that should route and set
`owner.telegram_user_ids` in `routing.json` (the config is yours to edit; this
plugin does not touch `~/.hermes/config.yaml`). Only the default profile is in
the manifest: coding agents with the owner's access should be reachable from a
profile on purpose. Needs `herdr-run`, `herdr-team`, `herdr-board` and `herdr`
(the JSON output forms) on the gateway's PATH or in `~/.local/bin`; the plugin
reports itself unavailable when one is missing. It runs in the gateway process
on the host; the Hermes terminal is a sandbox without these CLIs.

## Test

```bash
python3 .hermes/plugins/herdr/test_herdr.py     # also run by scripts/test-agent
```

Every host CLI is faked at `herdr_core._run`; the notifier runs against
scripted JSON states with a fake clock. The caller-gate tests use the real
`gateway.session_context` and `agent.delegation_context` of the Hermes install
and skip, saying why, when it is not there. Hermes's own approval module needs
its venv, so the hook tests replace it with a stand-in and a test checks that
a failing import blocks.

Mutation check: each guard was removed or inverted one at a time and the suite
had to go red (203 mutants, all killed in the last run (one change at a time; four survived the first run of this round and each got a test: the tail of a huge screen, VS16 in member fields, a 75-character key name, and a cut first line of a key body)). Covered: every branch of the caller gate and
each field of the approval digest; `accept_trust` in the single path, the team
path and the digest; Opus reason and detection; kind, provider, Claude-id and
`allowed_models.pi` checks; routing-file ownership and mode; env vars not
moving paths; the registry, both caps and the "ours only" rule for `read` and
`kill`; every redaction pattern family and path scrubbing; the GPU rule (single
refused, team not, cloud roles never checked, `llm-combo` missing); the
`local_first` risk guard, reviewer `!=` implementer, the single high-risk
warning, `auth` vs "author", main-object mechanical words, the explore
rules; and the notifier (gone debounce, unreadable Herdr, idle, blocked once,
stopped teams, per-member idle, summaries on one line and capped, retries,
exit status), plus the approval card (digest, `tool_call_id`, budget, full-text
message), the new redaction families, board field validation, the waiting-members
cap, failed-team handling and the delegate patch. Survivors on the way were
findings about tests and got a test each (or, for a dead branch, were deleted).
