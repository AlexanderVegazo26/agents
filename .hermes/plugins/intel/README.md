# intel — Hermes Intelligence

A research radar for Hermes. It started as the PRD *Hermes X Intelligence & Knowledge Explorer*
(v1.0, kept in [`PRD.md`](PRD.md) with the adaptations below). The PRD's own closing line holds: "the X
connector is only one input source; the exploration engine and knowledge infrastructure are the
actual product". So the engine was built source-agnostic first. X is an optional connector, because
it is now paid per read.

What it is for: news on many topics, used for several things at once. That means new tools, expert
talks, ideas and techniques, experiments to try, business opportunities, risks, and *mixes* of
those into product ideas.

```
connectors ──▶ items ──▶ triage (local fast model) ──▶ brief (by lens)
 rss/atom (news, blogs,        6 separate scores            │
  YouTube talks, HN Show)      topics + lenses              ▼
 hacker news                                     explore (bounded loop)
 github                                            plan → fetch primary sources, discussions,
 arxiv                                             related HN/GitHub/arXiv/X → analyse → claims →
 reddit (Monid free tier)                          verify (independent domains) → artifact (versioned)
 x (optional, paid, capped)                        → integrate with existing knowledge → follow-ups
                                                            │
                                         report (PRD §8.3) ◀┤
                                         ideas (mix artifacts → hypotheses)
                                         promote ──▶ Basic Memory research/intel/ + Graphiti (on request)
```

## Use

From Telegram or the CLI, ask Hermes in plain words ("what's new in local LLMs?", "explore the coding
agent news", "give me product ideas for Dominican SMEs"); the `intel` skill maps that to the tool.
Directly:

```bash
P=~/.hermes/plugins/intel/intel.py
python3 $P run --topic local-llm --notify      # collect + triage + explore + report
python3 $P brief                               # today's best items by lens
python3 $P explore --lens business --max-minutes 15
python3 $P explore --item <id from brief>
python3 $P ideas --focus "products for Dominican SMEs"
python3 $P search "mcp security"
python3 $P report                              # latest exploration
python3 $P promote k_0123456789ab              # into Basic Memory, only when you want it kept
python3 $P x status | connect | finish URL | disconnect
```

Tune topics, feeds, lenses, model tiers and budgets in `topics.json`. Your own override goes in
`~/.hermes/plugin-data/intel/topics.json`; its keys replace the defaults one by one.

## Install

```bash
ln -s "$PWD" ~/.hermes/plugins/intel        # from this folder; same as the other repo plugins
# enable the `intel` toolset for the Telegram platform, then restart the gateway
python3 -m unittest test_intel.py           # offline: no network, no model
```

## Architecture compatibility report (PRD §2.3, Phase 0)

Checked on the live machine on 2026-11-26.

| PRD asks for | What exists | Decision |
|---|---|---|
| Hermes v0.21.x runtime | Hermes Agent v0.22.5, plugins symlinked from this repo | Plugin `intel`, same pattern as `watch_video` / `sonnet_link`: one tool + one skill, host-side, typed argv |
| PostgreSQL + pgvector | No Postgres for Hermes. The only one, `vexa-lite-postgres`, belongs to the meetings stack. Graphiti uses FalkorDB. Hermes state is SQLite (`state.db`, `kanban.db`) | **SQLite + FTS5** in `~/.hermes/plugin-data/intel/intel.db`; relational graph tables (PRD §6.2 allows it); no new service |
| Existing memory | Basic Memory vault `~/AI/memory`, Graphiti, Hermes memories | Untouched. Artifacts go to Basic Memory `research/intel/` and Graphiti **only via `promote`** (PRD §6.3) |
| Model routing, no hard-coded names | `llm-ask` tiers: fast, agent, deep, coder, vision, frontier, cloud*. They respect `llm-combo` fit, fallback and the "only Ornith-9B resident" policy | Every step names a **tier** in `topics.json`. Local by default; cloud tiers only if you set them |
| Research tools | `web_extract` is broken here (ai-radar prompt); the browser MCP is flaky (radar_out note) | Built-in stdlib fetch with an SSRF guard; GitHub README and arXiv abstract readers; HN, GitHub and arXiv search as research actions |
| Scheduling | Hermes cron (`ai-radar` weekdays 05:30 runs the same RSS feeds) | MVP is manual, as the PRD says. No existing job was changed. A suggested job is below |
| Telegram + approval | Owner allowlist (`TELEGRAM_ALLOWED_USERS`), `tg_send.py` | Same allowlist. Cron and sub-agent sessions are read-only. `promote` and `x_*` are owner-only. Exploration end is sent as a Telegram note |
| X API | Pay-per-use since Feb 2026: about $0.005 per post read, $0.010 per user lookup; legacy Basic/Pro for existing subscribers only | Read-only OAuth 2.0 PKCE connector, **off by default**, hard `monthly_usd_cap` ($5), prices in config |
| "For You" feed | No official API | Reported `UNSUPPORTED`, never scraped (PRD FR-002) |

**Rejected:** [`saifyxpro/x-scraper-ai`](https://github.com/saifyxpro/x-scraper-ai). It reads X through a
logged-in Playwright session (cookies in `storage/session.json`) and X's internal GraphQL. The PRD
forbids exactly that (§10.2), it breaks X's terms and it endangers the account. Nothing from it is used.
[`twitterviewer.net`](https://twitterviewer.net/): an anonymous, free public X viewer ("Nitter alternative")
that doesn't say where its data comes from. It has no API or feed, and its terms (§3.2) forbid "automated
scraping or bulk data collection". Not usable as a connector. A REA pass on 2026-11-27 over its public
bundle (Nuxt/Vue behind Cloudflare) found: a private Connect-RPC/protobuf API at `api.twitterviewer.net/api/rpc`
(`TimelineService`, `SearchTimeline`, `GetUserMedia`, `GetAccountLocation`, `CommunityService`, `SpaceService`,
`TrendsService`, and more); per-visitor quotas (`x-anti-bot-uses-left` plus Cloudflare Turnstile); paid top-ups
through NOWPayments; and Google Analytics, Microsoft Clarity and AdSense, despite its "no tracking" claim. The
method set mirrors X's internal GraphQL, not the official API, so it is almost certainly a scraping proxy.

**Cheaper X search:** Hermes ships an `x_search` tool (xAI Grok, needs `XAI_API_KEY`, not set on this
machine). It searches public X but not your timeline. When it is configured, Hermes can use it in
conversation next to `intel`; the engine itself only uses the official API connector.

## Adaptations to the PRD

1. **Multi-source from day one.** PRD §16 listed RSS, HN, GitHub, arXiv and YouTube as "future
   connectors". They are the MVP sources because they are free and already part of how you work.
   X is connector #6. The PRD's MVP workflow (§15) runs end to end without X.
   Reddit is connector #7: its RSS answers scripts with 404/429, so it goes through `monid-free`
   (Monid's free tier, 50 calls/hour and 200/day, enforced by that CLI): one search per topic, at most
   `reddit.max_calls_per_collect` (8) per collection, starting from a different topic each day so all
   topics take turns. That search has no time filter and often no post date: such items are marked
   undated and triage is told so. The key comes from the Monid CLI (`monid keys add`) or MONID_API_KEY.
   Without a key it reports one failure.
2. **Lenses** on top of topic categories: `tool, talk, idea, experiment, business, research, risk`.
   They answer "what is this good for" separately from "what is it about".
3. **`ideas`** goes beyond the PRD's reporting. It cross-pollinates at least two artifacts or items into
   product, service, experiment or content ideas. Each idea is saved as `origin: hypothesis` and
   cites the ids it combines.
4. **`brief`** is a cheap daily view (no deep research), the radar mode. Deep work is `explore`.
5. **Persistence** uses SQLite, not Postgres (see the table). The graph is relational (`nodes`, `edges` with
   provenance), and search is FTS5. Vector search is deferred until FTS stops being enough.
6. **Budgets** cover ops, fetches, minutes, depth, candidates and X dollars. A token budget is approximated
   by ops, since local tokens cost nothing; `llm-ask stats` reports them.

## How the PRD's hard requirements are met

- **Separate scores**: six columns in `triage`. The queue order formula is printed in every report.
- **Independent corroboration**: evidence from the claimant's own domain is stored with `independent=0`.
  A "supported" verdict with no independent support is downgraded to `insufficient`.
- **Prompt injection**: all fetched text is wrapped in `<untrusted>`. Models get no tools and must answer
  in JSON. Outputs are validated: topic and lens ids are filtered, scores clamped, idea ids checked against
  the inputs. The Hermes tool tells the agent the results are data.
- **Network**: http(s) only. Private and loopback targets are blocked, including after redirects. Proxy
  env is ignored. Size and time are capped.
- **Credentials**: X tokens and the PKCE verifier sit in 0600 files under the plugin data dir. They are
  never printed, never in prompts or logs, never in git. Only read scopes are requested.
  *Gap:* the files are not encrypted at rest (user-only file permissions, no keyring). Stdlib has none.
- **Resumable + idempotent**: items are keyed `(source, external_id)`. Exploration steps are keyed per
  `(exploration, action:target)`, so `--resume` skips work already done. Artifacts are versioned, never overwritten.
- **Audit**: `audit` table (collection runs, every exploration action, blocked URLs, knowledge creation,
  promotion) and `spend` ledger.
- **No X write operations**: no such code and no write scope.

## Suggested schedule (not installed)

Not installed because the PRD's MVP is manual and the cron jobs are yours to change. A weekday
`collect + triage` before `ai-radar` would let that job read `intel brief` instead of re-fetching:

```
intel-collect   20 5 * * 1-5   script: python3 ~/.hermes/plugins/intel/intel.py collect && … triage
```

## Files

`intel.py` (CLI) · `intel_engine.py` (pipeline + exploration) · `intel_sources.py` (connectors, fetch,
X OAuth) · `intel_store.py` (schema) · `topics.json` (defaults) · `__init__.py` (Hermes tool) ·
`SKILL.md` · `test_intel.py` · `PRD.md` (the original, annotated).
