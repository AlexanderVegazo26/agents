---
name: chat-share-reader
version: 1.0.0
description: Read shared chat transcripts and render a clean transcript or summary. Loads when the user pastes a chat share link or asks to "open/read/summarize" a shared chat. Supports chatgpt.com/share (public, unauthenticated — full extraction) and claude.ai/share (authenticated — requires a locally exported HTML/JSON, since Claude content is Cloudflare-gated and never embedded server-side). Do NOT use for plain chat windows, non-share URLs, or any authenticated chat the user cannot already access.
---

# Chat Share Reader

Read the contents of a **shared** chat link and render a transcript or summary.
One skill, two providers with very different access models.

| Provider | Example | Access |
|---|---|---|
| ChatGPT | `chatgpt.com/share/<id>` | Public, unauthenticated. Full transcript via a JSON API. |
| Claude | `claude.ai/share/<id>` | **Authenticated only.** Content is not server-embedded and the API is Cloudflare-blocked. Must run against a local HTML/JSON the user exported while logged in. |

## The one rule that matters

**Never authenticate, use cookies, or bypass challenges.** The public ChatGPT path
needs nothing but a URL. Claude's content is gated; if the user cannot hand you an
authenticated export, report that honestly rather than trying to scrape a login.

## Usage

```bash
# ChatGPT — public, works out of the box
python3 <skill-dir>/extract.py "<chatgpt share URL or id>"

# Claude — pass an export you obtained while logged into Claude
python3 <skill-dir>/extract.py --local-claude <path-to-shared.html|exported.json>
```

The script is provider-aware: it detects the domain from the URL, normalizes the
endpoint, and prints a `===== role =====` transcript. Pipe to a file or `head` as needed.

## ChatGPT (public)

Fetches `https://chatgpt.com/backend-api/share/<id>` (the JSON API, not the HTML page).
Handles both the newer `mapping` graph (walked by `message.create_time`) and the older
`conversation_lists[].conversation_messages[]` shape. Content may be `content.parts[]`,
`content.text`, or `content_type: audio_transcription` (voice chats).

If extraction returns nothing, the share is private — say so.

## Claude (authenticated)

Claude renders the share page with a client-side React app that fetches messages via
`/edge-api/bootstrap` **with `credentials: include`**. An anonymous visitor gets an
empty shell (the HTML carries only meta tags; no conversation). The API endpoints also
return Cloudflare 403 challenges. So there is no unauthenticated fetch that works.

To read a Claude share, the user must first export it while logged in:
- In Claude, open the shared conversation, then **Save / Export** (or "Download .html"/
  copy the rendered page) — producing an HTML or JSON file.
- Then run: `extract.py --local-claude <file>`.

`--local-claude` parses JSON exports, embedded `<script type="application/json">` blocks,
and React-hydration `window.__*` objects, matching Claude's nested message shapes
(`role` + `content`/`content.parts`/`content.text`).

## Rendering the result for the user

- **Transcript** — verbatim `role: text`, for "show me the chat".
- **Summary** — title + the actual exchange, for "what's in this".
- **Follow-up** — offer to fact-check claims, write it to a file, or act on it.

Flag claims as **unverified** when the transcript references model names, numbers, or
facts that may be speculative or hallucinated by the assistant.

## Gotchas

- `content.parts` may hold non-text items; stringify conservatively.
- Skip noise nodes: `model_editable_context`, empty `system` nodes, `{}`/`[]` placeholders.
- Claude `thoughts` and `tool` nodes (tool outputs are often redacted) are usually not
  worth including in a plain transcript.
- Repeated empty results on a Claude URL = auth-gated; never retry the network path.
