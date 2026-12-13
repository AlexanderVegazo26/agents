# `.hermes/plugins/herdr/`: Hermes routes the coding agents in Herdr

Hand-maintained. The tree generator never writes or removes anything under
`.hermes/plugins/`.

The owner's rule: the always-on agent is the one in charge of routing the
coding agents. This plugin gives Hermes one tool, `herdr`, and a skill that
says how to use it. The tool wraps the host CLIs from the `herdr-run` skill
(`herdr-run`, `herdr-team`, `herdr-board`, `herdr`), never a shell: every call
is an argv list with validated names and a timeout.

| Action | Changes things | What it does |
|---|---|---|
| `repos` | no | Main git checkouts under `~/Documents/repos` (depth up to 3; dot directories, `node_modules` and `backups` skipped; worktrees and repos nested inside repos left out). Id = path relative to that root, plus origin (credentials stripped) and branch. Hermes asks the owner for a repo by name and resolves it here. Paths are never accepted. |
| `board` | no | The live work board, one repo or all. Host paths are shown as repo ids. |
| `route` | no | A deterministic recommendation. Duplicate check first (similar live work: `recommendation: "send"` plus the agent), then template, members with kind and model and a one-line reason each, whether the local models fit (`llm-combo plan`), warnings. |
| `launch` | **yes** | Starts one agent or a team per the route, or explicit `members`. Re-validates everything the policy decides. |
| `send` | **yes** | `herdr agent prompt` to a live agent: the dedupe path. |
| `status` | no | Live agents, or one `agent`, or a `team`. |
| `read` | owner only | The last N lines of an agent's screen, capped at 8 KB. Labelled as data. |
| `stop` | **yes** | `herdr-team stop`: cancels roles not started yet; running agents keep running. |

## Who may call

Same allowlist as `intel` and `sonnet_link`. `repos`, `board`, `route` and
`status` are open to any session that has the tool, scheduled and sub-agent
sessions included. `launch`, `send`, `stop` and `read` need the owner: a
Telegram session whose user is in `TELEGRAM_ALLOWED_USERS`, or a local
interactive CLI/TUI session. Never a scheduled job (`HERMES_CRON_SESSION`), a
sub-agent (`HERMES_SDLC_DEPTH`), a non-owner Telegram user, or a process with
no session context and no terminal. Prompts are never logged: only action
names and text lengths. Everything returned about an agent (task, note,
screen) is data, and the schema and skill say so.

## The routing policy

`route` and `launch` read `~/.config/herdr-run/routing.json`
(`HERDR_ROUTING_CONFIG` overrides the path) over the defaults below. A file
that exists but is not valid is a refusal, never a quiet fallback to the
defaults: that would ignore a restriction somebody wrote on purpose.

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
  "keywords": {"high_risk": [...], "small": [...], "mechanical": [...], "large": [...]}
}
```

`paid_alt` (for example `{"kind": "kimi", "model": "moonshot/kimi-k2"}` or
`{"kind": "opencode", "model": "zai/glm-5", "prefer": true}`; the model is
required) switches on a strong paid
non-Claude alternative. Configuring it is what enables its kind. `prefer: true`
makes it the normal implementer instead of Sonnet; otherwise it is the second
model that reviews a Sonnet implementation. `allowed_models.<kind>` lists the
models a kind may be given explicitly. The keyword lists are regexes matched
with word boundaries over the task text; the shipped lists are in
`herdr_core.DEFAULTS`.

### The ladder, as implemented

| | Rung | When | Why this default |
|---|---|---|---|
| 1 | pi + LlamaStash coder (`Qwen3-Coder-30B-A3B`) | Size `small`, or a short task that is mechanical (tests, docs, scaffolding, drafts), and risk not high | Free, and the `code` combo in `~/.config/llamastash/combos.yaml` already pairs it with the 27B for review (81.8 GiB with the 9B resident, so the pair fits; `route` still checks with `llm-combo plan` against what is loaded now). |
| 1 | review of local work | A different, larger local model (`Qwen3.8-27B-Q8_0`) | The reviewer must differ from the implementer and be stronger where the ladder allows. |
| 2 | `claude --model sonnet` | Everything else: normal coding | The ladder's second rung. |
| 2 | paid alternative | If `paid_alt` is set: reviews a Sonnet implementation (or implements, with `prefer`) | A different model family on the same rung. |
| 3 | `claude --model opus` | Only when risk is high (hint `risk: high`, or the task mentions security, auth, secrets, crypto, migration, schema, architecture, payment, permission, vulnerability, data loss). Reviews or judges, never implements by default. | The owner: Opus only when absolutely needed. `launch` refuses it without `opus_reason` (at least 12 characters, so "ok" does not pass). |
| - | Claude through another runtime | **Never.** A model named claude, anthropic, opus, sonnet or haiku on any kind other than `claude` is refused, and `kinds` has no Command Code entry. | The owner's rule. |

Size and risk come from the hints when given, else from keywords and length (a
hint always wins; `risk: normal` overrides a keyword). Default `want`: `build`
for large work, `pair` for high risk, otherwise `single`. `local_only` never
uses a paid model; with high risk it warns that no Opus review happens.

| `want` | Members |
|---|---|
| `single` | `impl` |
| `pair` | `impl`, then `review` |
| `build` | `impl` and `tests` at once (tests on the local coder unless risk is high), then `review` |
| `explore` | `try-a`, `try-b`, `try-c` in separate worktrees on different models where possible, then `judge` (Opus when risk is high, else Sonnet) |

When no stronger model is allowed, a Sonnet review of a Sonnet implementation
is returned with a warning (a fresh context only), not hidden.

Not decided by the router: the local models' fit is *reported* (`local_models`
in the route) and *enforced* at launch (a plan whose models do not fit
together is refused); `herdr-run` and `llm-combo` then gate the actual load.

## Launching: `single` or `team`

`plan.mode` says how a plan runs.

- **single**: one member, one `herdr-run start --kind K --model M`.
- **team**: several members, one `herdr-team start`. Independent roles start
  at once; a watcher (a systemd unit that `herdr-team` starts) starts the
  dependent ones when the roles they wait for are done.

Every member is pinned: the plugin builds `--member ROLE=KIND@MODEL[:after=...]`
(`impl=claude@sonnet`, `review=claude@opus:after=impl`,
`tests=pi@llamastash/Qwen3-Coder-30B-A3B-Instruct-UD-Q4_K_XL`) and refuses a
member with no model before anything starts. `herdr-team` itself refuses a
Claude role with no model, and `herdr-run start --kind claude` defaults to
Sonnet; the plugin does not rely on either default, because Claude Code's own
configured default here is `opus`. An earlier revision ran plans with a Claude
role step by step through `herdr-run`, because `herdr-team` could not pin a
Claude model then; with `claude@sonnet` supported there is no reason left, so
that mode and its step gating are gone. When the roles of an explicit
`members` list are exactly a template's (`pair`, `build`, `explore`), that
template's role briefs are used; otherwise the team is `custom`, so no
template role is added without a model.

`launch` order: owner gate, name and repo checks, policy (kind and model
allowlists, Claude-through-another-runtime, Opus reason), local-model
feasibility, duplicate check (unless `allow_overlap: true`, in which case the
result says so in `overlap_check`), name collision with a live agent, then the
CLI call. Any non-zero exit is a refusal carrying the CLI's own message.
Timeout: 300 s (a local model can take a while to load); on timeout the
message says to check `status` before retrying.

## Finish notice

`hermes-triggerd` fires cron jobs from HMAC-verified webhooks, but nothing in
the herdr-run tooling emits one when an agent finishes (Herdr's own `herdr api`
and `herdr notification` were not investigated, so a push path may exist). So
`launch` starts a detached
watcher, `herdr_notify.py`, as a systemd user unit (`herdr-notify-<agent>`,
the way `herdr-team` starts its own), with no model tokens. It polls the
board and Herdr and sends one Telegram message through
`~/.hermes/scripts/tg_send.py`, the mechanism `intel` uses. An agent counts as
finished when its board entry is `done` or `gone`, or Herdr has shown it `idle`
or `done` for three polls (a Claude Code agent that ended its turn without
running `herdr-board done`: measured with a real local agent, whose board entry
stayed `active`). `blocked` for two polls sends "needs you". After 24 h it
sends "still running". If the unit cannot be started, the launch result says
`notify.armed: false` and Hermes falls back to polling `status`.

## Install

```bash
python live-install/install.py              # links .hermes/plugins/herdr (manifest group hermes-plugins)
hermes plugins enable herdr
```

Then add the `herdr` toolset to the profile that should route (the config is
yours to edit; this plugin does not touch `~/.hermes/config.yaml`). Only the
default profile is in the manifest: coding agents with the owner's access
should be reachable from a profile on purpose, not from every profile.
Needs `herdr-run`, `herdr-team`, `herdr-board` and `herdr` on the gateway's
PATH or in `~/.local/bin` (the plugin adds that directory for its children and
reports itself unavailable when one is missing). It runs in the gateway process
on the host; the Hermes terminal is a sandbox without these CLIs.

## Test

```bash
python3 .hermes/plugins/herdr/test_herdr.py     # also run by scripts/test-agent
```

Every host CLI is faked at `herdr_core._run`. The policy gates are covered by
tests that were each seen failing under a mutant of the guard they cover
(see the comment on the suite in `scripts/test-agent`).
