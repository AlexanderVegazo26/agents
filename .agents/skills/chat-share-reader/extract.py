#!/usr/bin/env python3
"""Read a shared chat transcript. Provider-aware.

Usage:
    extract.py "<SHARE_URL_OR_ID>"
    extract.py --local-claude PATH_TO_HTML_OR_JSON   # authenticated Claude export

Providers:
    chatgpt.com/share/<id>   Public, unauthenticated -> full transcript.
    grok.com/share/<id>      Public, unauthenticated -> full transcript (JSON API).
    gemini.google.com/share/<id>, share.gemini.google/<id>
                             Public, but the conversation is loaded client-side, so it
                             is read by rendering the page in headless Chromium
                             (gemini_render.mjs; needs Node + a global playwright).
    claude.ai/share/<id>     Authenticated. Content is NOT embedded server-side
                             and the API is Cloudflare-gated, so this must be run
                             against an HTML/JSON you already exported while logged
                             in (see the skill). Anonymous fetches yield nothing.

No login/cookies are ever attempted by the public path.
"""
import json
import os
import re
import subprocess
import sys
import urllib.request
from urllib.parse import urlparse

CHATGPT_API = "https://chatgpt.com/backend-api/share/{}"
CLAUDE_SHARE_URL = "https://claude.ai/share/{}"
GROK_API = "https://grok.com/rest/app-chat/share_links/{}"
GEMINI_RENDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gemini_render.mjs")
UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
UA = "Mozilla/5.0 (compatible; chat-share-reader/1.0)"


def detect(target: str):
    target = target.strip()
    if "chatgpt.com/share" in target:
        sid = re.search(r"share/([0-9a-fA-F-]{16,})", target)
        return "chatgpt", (sid.group(1) if sid else target)
    host = (urlparse(target).hostname or "").lower()
    if host in ("grok.com", "www.grok.com") and "/share/" in target:
        # Share ids look like <base64 label>_<uuid>; the API wants only the trailing uuid.
        sid = re.search(UUID + r"$", target.split("?")[0].rstrip("/"))
        return "grok", (sid.group(0) if sid else None)
    # The Gemini renderer opens this URL in a browser, so match the HOST, not a substring:
    # "https://evil.example/?x=share.gemini.google" must not be opened.
    if (host == "gemini.google.com" and urlparse(target).path.startswith("/share/")) or (
            host == "share.gemini.google" and len(urlparse(target).path.strip("/")) > 0):
        return "gemini", target
    if "claude.ai/share" in target:
        sid = re.search(r"share/([0-9a-fA-F-]{16,})", target)
        return "claude", (sid.group(1) if sid else target)
    return None, target


# ---------------------------------------------------------------- ChatGPT ----

def _fetch(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def chatgpt_text(message: dict) -> str:
    content = message.get("content") or {}
    if message.get("content_type") == "audio_transcription":
        return content.get("text", "")
    parts = content.get("parts")
    if isinstance(parts, list):
        return "\n".join(str(p) for p in parts)
    if isinstance(content, dict) and content.get("text"):
        return content["text"]
    if not content:
        return ""
    return json.dumps(content, ensure_ascii=False)[:1500]


def chatgpt(payload: dict):
    rows = []
    mapping = payload.get("mapping") or {}
    for node in mapping.values():
        msg = (node or {}).get("message") or {}
        rows.append(((msg.get("create_time")) or 0,
                     (msg.get("author") or {}).get("role"), chatgpt_text(msg)))
    # Older shape.
    for entry in payload.get("conversation_lists", []) or []:
        for msg in entry.get("conversation_messages", []) or []:
            rows.append(((msg.get("create_time")) or 0,
                         (msg.get("author") or {}).get("role"), chatgpt_text(msg)))
    rows.sort(key=lambda r: r[0])
    _emit(rows)


# -------------------------------------------------------------------- Grok -----

def grok(payload: dict):
    title = ((payload.get("conversation") or {}).get("title") or "").strip()
    if title:
        print(f"# {title}\n")
    rows = []
    for r in payload.get("responses") or []:
        role = {"human": "user", "assistant": "assistant"}.get(r.get("sender"), r.get("sender"))
        # <grok:render> blocks are inline citation/card markers, noise in a plain transcript.
        msg = re.sub(r"<grok:render.*?</grok:render>", "", r.get("message") or "", flags=re.S)
        rows.append((r.get("createTime") or "", role, msg))
    rows.sort(key=lambda r: r[0])  # ISO timestamps sort lexically
    _emit(rows)


# ------------------------------------------------------------------ Gemini -----

def gemini(url: str) -> int:
    """Render the public share page in headless Chromium and print its turns."""
    try:
        p = subprocess.run(["node", GEMINI_RENDER, url], capture_output=True, text=True, timeout=120)
    except FileNotFoundError:
        print("[gemini] node is not installed; rendering the page needs Node.js and a global "
              "playwright (npm i -g playwright).", file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired:
        print("[gemini] rendering timed out after 120s", file=sys.stderr)
        return 1
    if p.returncode != 0:
        err = (p.stderr or "").strip().splitlines()
        print(f"[gemini] render failed: {err[-1] if err else p.returncode}", file=sys.stderr)
        return 1
    try:
        data = json.loads(p.stdout)
    except json.JSONDecodeError:
        print("[gemini] the renderer returned no JSON", file=sys.stderr)
        return 1
    if not data.get("turns"):
        print("[gemini] no conversation found: the link may be private, deleted or not a share.",
              file=sys.stderr)
        return 3
    if data.get("title"):
        print(f"# {data['title']}\n")
    _emit([(0, t["role"], t["text"]) for t in data["turns"]])
    return 0


# ------------------------------------------------------------------ Claude -----

def claude_local(path: str):
    """Parse a locally-saved, authenticated Claude share (HTML or JSON).

    Claude embeds the conversation only in an authenticated render; use this
    with an HTML/JSON you exported while logged in."""
    raw = open(path, encoding="utf-8", errors="replace").read()
    text = raw

    # JSON export: an array or object of messages.
    try:
        data = json.loads(raw)
        return _emit(list(_claude_rows_from_obj(data)))
    except json.JSONDecodeError:
        pass

    # HTML export: pull embedded JSON blocks and search for message-like data.
    for block in re.findall(r'<script[^>]*application/json[^>]*>(.*?)</script>', text, re.S):
        try:
            return _emit(list(_claude_rows_from_obj(json.loads(block))))
        except json.JSONDecodeError:
            pass
    # React hydration / inline window objects.
    for block in re.findall(r'(window\.__[A-Z_]+\s*=\s*\{.*?\})</script>', text, re.S):
        try:
            return _emit(list(_claude_rows_from_obj(json.loads(block))))
        except json.JSONDecodeError:
            pass

    print("[claude] no message data found in the file. It must be an authenticated "
          "render of this share; an anonymous one has none.", file=sys.stderr)
    return 3


def _claude_rows_from_obj(obj):
    """Yield (ts, role, text) from Claude's nested message shapes, best-effort."""
    found = False

    def walk(node):
        nonlocal found
        if isinstance(node, list):
            for x in node:
                yield from walk(x)
            return
        if isinstance(node, dict):
            if "role" in node and ("content" in node or "text" in node):
                found = True
                yield (0, _claude_role(node), _claude_text(node))
            for v in node.values():
                if isinstance(v, (list, dict)):
                    yield from walk(v)

    # Deduplicate: a message dict may be found directly and again nested.
    seen = set()
    for ts, role, text in walk(obj):
        key = (role, text)
        if key in seen:
            continue
        seen.add(key)
        yield ts, role, text


def _claude_text_block(block) -> str:
    if isinstance(block, str):
        return block
    if isinstance(block, dict):
        if block.get("type") == "text":
            return block.get("text", "")
        if isinstance(block.get("text"), str):
            return block["text"]
        return "".join(_claude_text_block(b) for b in block.get("parts", []))
    return str(block)


def _claude_text(node) -> str:
    content = node.get("content")
    if isinstance(content, str):
        return content
    if not content:
        return ""
    if isinstance(content, list):
        return "\n".join(_claude_text_block(b) for b in content)
    if isinstance(content, dict) and isinstance(content.get("parts"), list):
        return "\n".join(p.get("text", "") if isinstance(p, dict) else str(p)
                         for p in content["parts"])
    if isinstance(content, dict) and content.get("type") == "text":
        return content.get("text", "")
    return json.dumps(content, ensure_ascii=False)[:1500]


def _claude_role(node) -> str:
    role = node.get("role")
    if role:
        return role
    content = node.get("content") or {}
    if isinstance(content, list) and content:
        first = content[0]
        if isinstance(first, dict):
            return first.get("role", "unknown")
    if isinstance(content, dict):
        inner = content.get("content") or content.get("parts")
        if isinstance(inner, list) and inner:
            first = inner[0]
            if isinstance(first, dict):
                return first.get("role", "unknown")
    return "unknown"


def _emit(rows):
    for _ts, role, text in rows:
        t = text.strip()
        if t and t not in ("{}", "[]"):
            print(f"===== {role} =====")
            print(t)
            print()


# -------------------------------------------------------------------- main ----

def main() -> int:
    args = [a for a in sys.argv[1:]]
    if args and args[0] == "--local-claude":
        if len(args) < 2:
            print(__doc__.strip(), file=sys.stderr)
            return 2
        return 0 if claude_local(args[1]) else 0

    if len(args) < 1:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    provider, sid = detect(args[0])
    if provider is None and "://" in sid:
        print(f"[error] unrecognized share URL: {args[0]}", file=sys.stderr)
        return 2
    if provider is None:
        # Bare id with no domain: default to ChatGPT (public, unauthenticated).
        provider, sid = "chatgpt", sid
    if provider == "chatgpt":
        try:
            chatgpt(_fetch(CHATGPT_API.format(sid)))
        except Exception as e:  # noqa: BLE001
            print(f"[error] could not fetch chatgpt share: {e}", file=sys.stderr)
            return 1
        return 0
    if provider == "grok":
        if not sid:
            print("[error] a Grok share URL ends in a uuid: grok.com/share/<label>_<uuid>", file=sys.stderr)
            return 2
        try:
            grok(_fetch(GROK_API.format(sid)))
        except Exception as e:  # noqa: BLE001
            print(f"[error] could not fetch grok share (private or deleted?): {e}", file=sys.stderr)
            return 1
        return 0
    if provider == "gemini":
        return gemini(sid)
    if provider == "claude":
        print(f"[claude] '{sid}' is auth-gated. Claude shares are not embedded "
              "server-side and the API is Cloudflare-blocked.\n"
              "Re-run with:  extract.py --local-claude <authenticated-export.html|json>",
              file=sys.stderr)
        return 3
    print(f"[error] unrecognized share URL: {args[0]}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
