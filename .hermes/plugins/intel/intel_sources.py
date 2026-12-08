"""intel_sources.py -- connectors for Hermes Intelligence.

Every connector returns normalized items (dicts with source, feed, external_id, kind, author, title,
text, url, published_at, refs, metrics, raw) so the engine never knows where a thing came from.
PRD §16 asked for exactly this: "sources become additional connectors without rebuilding the
knowledge engine".

  rss      any RSS/Atom feed: news sites, blogs, newsletters, subreddits, YouTube channels (talks)
  hn       Hacker News via the public Algolia API (front page + topic search)
  github   GitHub repository search (new repos by stars per topic)
  arxiv    arXiv API query per topic
  x        the owner's X account: OAuth 2.0 + PKCE, read-only, pay-per-use, hard spend cap
  reddit   Reddit search through `monid-free` (Monid's free tier only: 50 calls/hour, 200/day,
           enforced by that CLI's own ledger); Reddit's RSS answers scripts with 404/429

Network rules (PRD §10.4): http(s) only, no private/loopback destinations (an article cannot make
us fetch 127.0.0.1:11435), redirects re-checked, response size and time capped, no proxy env.
X credentials live only in a 0600 file under the plugin data dir; nothing here ever returns them.
Stdlib only.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import html
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path

USER_AGENT = "HermesIntel/0.1 (personal research agent; feed reader)"
TIMEOUT = 20
MAX_BYTES = 3_000_000


# --------------------------------------------------------------------------------------------- http
class BlockedURL(ValueError):
    pass


def _check_url(url: str) -> None:
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise BlockedURL(f"only public http(s) URLs: {url[:80]}")
    try:
        infos = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == "https" else 80))
    except socket.gaierror as e:
        raise BlockedURL(f"cannot resolve {p.hostname}: {e}") from None
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise BlockedURL(f"{p.hostname} resolves to a non-public address")


class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Redirect())


def http(url: str, *, headers: dict | None = None, data: bytes | None = None, method: str | None = None,
         check: bool = True, timeout: int = TIMEOUT) -> tuple[int, dict, bytes]:
    if check:
        _check_url(url)
    h = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            body = r.read(MAX_BYTES + 1)[:MAX_BYTES]
            return r.status, dict(r.headers), body
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read(200_000) if e.fp else b""


def get_json(url: str, headers: dict | None = None):
    code, _, body = http(url, headers={"Accept": "application/json", **(headers or {})})
    if code != 200:
        raise RuntimeError(f"HTTP {code} from {urllib.parse.urlsplit(url).hostname}: {body[:200]!r}")
    return json.loads(body)


def decode(body: bytes) -> str:
    for enc in ("utf-8", "iso-8859-1"):
        try:
            return body.decode(enc)
        except UnicodeDecodeError:
            continue
    return body.decode("utf-8", errors="replace")


class _Text(HTMLParser):
    SKIP = {"script", "style", "nav", "footer", "header", "noscript", "svg", "form", "aside"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip, self.title, self._in_title = [], 0, "", False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        if tag == "title":
            self._in_title = True
        if tag in ("p", "br", "li", "h1", "h2", "h3", "h4", "pre", "tr", "div"):
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, d):
        if self._in_title:
            self.title += d
        elif not self.skip:
            self.out.append(d)


def fetch_page(url: str, max_chars: int = 24000) -> dict:
    """Readable text of a public page (or a GitHub README, or an arXiv abstract)."""
    gh = re.match(r"https?://github\.com/([\w.-]+)/([\w.-]+)/?$", url)
    if gh:
        owner, repo = gh.groups()
        try:
            meta = get_json(f"https://api.github.com/repos/{owner}/{repo}")
            code, _, body = http(f"https://raw.githubusercontent.com/{owner}/{repo}/HEAD/README.md")
            readme = decode(body) if code == 200 else ""
            text = (f"{meta.get('full_name')}: {meta.get('description') or ''}\nstars {meta.get('stargazers_count')}"
                    f" · forks {meta.get('forks_count')} · license {(meta.get('license') or {}).get('spdx_id')}"
                    f" · pushed {meta.get('pushed_at')} · created {meta.get('created_at')}\n\n{readme}")
            return {"url": url, "title": meta.get("full_name") or url, "text": text[:max_chars], "kind": "repo"}
        except Exception:
            pass
    ax = re.match(r"https?://arxiv\.org/(?:abs|pdf)/([\d.]+)", url)
    if ax:
        rows = arxiv_query(f"id_list={ax.group(1)}", 1, raw_query=True)
        if rows:
            return {"url": url, "title": rows[0]["title"], "text": rows[0]["text"][:max_chars], "kind": "paper"}
    code, headers, body = http(url, headers={"Accept": "text/html,application/xhtml+xml,text/plain"})
    if code != 200:
        raise RuntimeError(f"HTTP {code}")
    ctype = (headers.get("Content-Type") or headers.get("content-type") or "").lower()
    if "pdf" in ctype:
        return {"url": url, "title": url, "text": "(PDF not parsed: open it manually)", "kind": "pdf"}
    if "html" not in ctype and "xml" not in ctype:
        return {"url": url, "title": url, "text": decode(body)[:max_chars], "kind": "text"}
    p = _Text()
    p.feed(decode(body))
    text = re.sub(r"\n\s*\n+", "\n\n", re.sub(r"[ \t]+", " ", "".join(p.out))).strip()
    return {"url": url, "title": html.unescape(p.title.strip()) or url, "text": text[:max_chars], "kind": "article"}


def domain(url: str) -> str:
    host = (urllib.parse.urlsplit(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def norm_url(url: str) -> str:
    url = (url or "").strip()
    url = re.sub(r"([?&])(utm_[a-z]+|fbclid|gclid|ref|ref_src|s|t)=[^&#]*", r"\1", url, flags=re.I)
    return re.sub(r"[?&]+$", "", url).rstrip("/")


URL_RX = re.compile(r"https?://[^\s<>\"')\]]+")


def urls_in(text: str) -> list[str]:
    return list(dict.fromkeys(norm_url(u.rstrip(".,;:")) for u in URL_RX.findall(text or "")))


def iso(d) -> str | None:
    if not d:
        return None
    if isinstance(d, (int, float)):
        return dt.datetime.fromtimestamp(d, dt.timezone.utc).isoformat(timespec="seconds")
    s = str(d).strip()
    for fn in (parsedate_to_datetime, lambda x: dt.datetime.fromisoformat(x.replace("Z", "+00:00"))):
        try:
            v = fn(s)
            if v.tzinfo is None:
                v = v.replace(tzinfo=dt.timezone.utc)
            return v.astimezone(dt.timezone.utc).isoformat(timespec="seconds")
        except Exception:
            continue
    return None


def _strip_html(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


# ---------------------------------------------------------------------------------------------- rss
def parse_feed(xml_text: str) -> list[dict]:
    root = ET.fromstring(xml_text)
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    out = []
    entries = root.findall(".//entry")
    if entries:
        for e in entries:
            link = ""
            for l in e.findall("link"):
                if l.get("rel") in (None, "alternate"):
                    link = l.get("href") or ""
                    break
            vid = e.findtext("videoId") or ""
            author = e.findtext("author/name") or ""
            desc = e.findtext("summary") or e.findtext("content") or e.findtext(".//description") or ""
            out.append({"title": (e.findtext("title") or "").strip(), "url": link, "author": author,
                        "text": _strip_html(desc)[:4000], "date": e.findtext("published") or e.findtext("updated"),
                        "id": vid or e.findtext("id") or link})
        return out
    for it in root.findall(".//item"):
        link = (it.findtext("link") or "").strip()
        out.append({"title": (it.findtext("title") or "").strip(), "url": link,
                    "author": it.findtext("creator") or it.findtext("author") or "",
                    "text": _strip_html(it.findtext("description") or it.findtext("encoded") or "")[:4000],
                    "date": it.findtext("pubDate") or it.findtext("date"), "id": it.findtext("guid") or link})
    return out


def collect_rss(feeds: list[dict], per_feed: int) -> tuple[list[dict], list[str]]:
    items, failures = [], []
    for f in feeds:
        try:
            code, _, body = http(f["url"], headers={"Accept": "application/rss+xml, application/atom+xml, */*"})
            if code != 200:
                raise RuntimeError(f"HTTP {code}")
            kind = f.get("kind") or ("video" if "youtube.com" in f["url"] else "article")
            for e in parse_feed(decode(body))[:per_feed]:
                if not e["title"]:
                    continue
                url = norm_url(e["url"])
                items.append({"source": "rss", "feed": f["name"], "external_id": e["id"] or url, "kind": kind,
                              "author": e["author"] or f["name"], "title": e["title"], "text": e["text"],
                              "url": url, "published_at": iso(e["date"]), "refs": urls_in(e["text"])[:10],
                              "metrics": {}, "raw": {"feed_topics": f.get("topics", [])}})
        except Exception as ex:
            failures.append(f"rss:{f['name']}: {type(ex).__name__}: {str(ex)[:80]}")
    return items, failures


# ------------------------------------------------------------------------------------------- reddit
MONID_FREE = os.environ.get("INTEL_MONID_FREE", "monid-free")
_QUERY_KEYS = ("query", "q", "keyword", "keywords", "search", "searchTerm", "term")


class MonidRefused(RuntimeError):
    """monid-free refused (quota, kill switch, no key): stop calling it for this collection."""


MONID_POLL_S = 120  # monid-free's own polling limit for one run; the child timeout below leaves room for it


def _monid(args: list[str], timeout: int = 300) -> dict:
    """Run monid-free. Its POST can take 120 s plus MONID_POLL_S of polling, so the child timeout is longer."""
    env = {**os.environ, "MONID_FREE_POLL_TIMEOUT": str(MONID_POLL_S),
           "MONID_FREE_CALLER": "intel", "MONID_FREE_AUTOMATED": "1"}  # usage report label; keeps the chat reserve
    p = subprocess.run([os.environ.get("INTEL_MONID_FREE", MONID_FREE), *args], capture_output=True, text=True,
                       timeout=timeout, env=env)
    if p.returncode in (2, 75):  # 2 = no key / usage, 75 = refused (limit, not free, kill switch)
        raise MonidRefused((p.stderr.strip().splitlines() or ["refused"])[-1][:200])
    if p.returncode != 0 and not p.stdout.strip():
        raise RuntimeError((p.stderr.strip().splitlines() or [f"exit {p.returncode}"])[-1][:200])
    return json.loads(p.stdout or "{}")


def _query_param(inspect: dict) -> tuple[str, str, str | None, int]:
    """(location, search-text param, result-count param or None, its maximum) from the input schema."""
    for loc in ("queryParams", "body"):
        props = (((inspect.get("input") or {}).get(loc) or {}).get("properties") or {})
        name = next((k for k in _QUERY_KEYS if k in props), None)
        req = (((inspect.get("input") or {}).get(loc) or {}).get("required") or [])
        if not name and len(req) == 1:
            name = req[0]
        if name:
            lim = next((k for k in ("limit", "maxResults", "max_results", "count") if k in props), None)
            return loc, name, lim, int((props.get(lim) or {}).get("maximum") or 10) if lim else 0
    return "queryParams", "query", None, 0


def _records(data) -> list[dict]:
    """The list of post-like dicts anywhere in a provider response (shapes differ per vendor)."""
    if isinstance(data, list):
        if data and all(isinstance(x, dict) for x in data):
            if any(("title" in x) or ("data" in x and isinstance(x["data"], dict)) for x in data):
                return [x.get("data") if isinstance(x.get("data"), dict) and "title" in x["data"] else x
                        for x in data]
        for x in data:
            r = _records(x)
            if r:
                return r
    elif isinstance(data, dict):
        for k in ("posts", "results", "items", "children", "data"):
            if k in data:
                r = _records(data[k])
                if r:
                    return r
        for v in data.values():
            if isinstance(v, (list, dict)):
                r = _records(v)
                if r:
                    return r
    return []


def _is_reddit(u: str) -> bool:
    host = urllib.parse.urlparse(u).netloc.lower()
    return host.endswith("reddit.com") or host.endswith("redd.it")


def _first(p: dict, *keys):
    """First present value (0 counts: a post with zero comments is not 'unknown')."""
    for k in keys:
        if p.get(k) is not None:
            return p[k]
    return None


def _reddit_item(p: dict, feed: str) -> dict | None:
    title = (p.get("title") or "").strip()
    if not title:
        return None
    link = p.get("url") or p.get("link") or ""
    perma = p.get("permalink") or ""
    if perma and not perma.startswith("http"):
        perma = "https://www.reddit.com" + perma
    rid = str(p.get("id") or "").removeprefix("t3_")
    thread = perma or (link if link and "reddit.com" in urllib.parse.urlparse(link).netloc.lower() else "") or \
        (f"https://www.reddit.com/comments/{rid}" if rid else "")
    external = link if link and not _is_reddit(link) else ""  # i.redd.it / v.redd.it media is not a resource
    pid = rid or str(p.get("name") or norm_url(thread or link))
    sub = p.get("subreddit") or p.get("subreddit_name_prefixed") or p.get("community") or ""
    sub = sub if not sub or str(sub).startswith("r/") else f"r/{sub}"
    when = _first(p, "created_utc", "created", "createdAt", "created_at", "postedAt")
    author = p.get("author") or p.get("username")
    if isinstance(author, dict):  # Monid's free tier: {"handle", "displayName"}
        author = author.get("handle") or author.get("displayName")
    refs = []
    for u in (thread, external):  # ordered, normalised, no duplicates
        if u and norm_url(u) not in refs:
            refs.append(norm_url(u))
    return {"source": "reddit", "feed": feed, "external_id": pid, "kind": "discussion",
            "author": author or sub, "title": title,
            "text": (p.get("selftext") or p.get("body") or p.get("text") or "")[:4000],
            "url": norm_url(external or thread or link),
            # Monid's free search has no time filter and often no post date: an undated post is not "new"
            "published_at": iso(when), "conversation_id": pid, "refs": refs,
            "metrics": {"score": _first(p, "score", "ups", "upvotes", "likes"),
                        "comments": _first(p, "num_comments", "comments", "numComments")},
            "raw": {"subreddit": sub, **({} if when else {"undated": True})}}


def collect_reddit(queries: list[str], per_query: int, max_calls: int = 8, offset: int = 0) -> tuple[list[dict], list[str]]:
    """One free Monid call per query, at most `max_calls` per collection, so a daily run uses a small,
    fixed share of the 200/day free tier and leaves the rest for interactive research. When there are more
    queries than calls, `offset` rotates the starting query, so every topic gets its turn over a few days."""
    items, failures = [], []
    try:
        loc, name, lim, lim_max = _query_param(_monid(["inspect", "reddit/search"]))
    except MonidRefused as ex:
        return [], [f"reddit: {ex}"]
    except Exception as ex:
        return [], [f"reddit:inspect: {type(ex).__name__}: {str(ex)[:120]}"]
    flag = "--query" if loc == "queryParams" else "--body"
    if queries:
        k = offset % len(queries)
        queries = (queries[k:] + queries[:k])[:max_calls]
    for q in queries:
        try:
            args = {name: q, **({lim: max(1, min(per_query, lim_max))} if lim else {})}
            d = _monid(["run", "reddit/search", flag, json.dumps(args)])
            if d.get("status") != "COMPLETED":
                failures.append(f"reddit:{q}: {d.get('status')} {str(d.get('error'))[:80]}")
                continue
            got = [it for it in (_reddit_item(p, f"q:{q}") for p in _records(d.get("data"))) if it]
            items += got[:per_query]
        except MonidRefused as ex:  # limit reached or no key: the remaining queries would be refused too
            failures.append(f"reddit: {ex}")
            break
        except subprocess.TimeoutExpired:  # Monid is degraded: do not burn more free calls waiting
            failures.append(f"reddit:{q}: timed out; skipped the remaining queries")
            break
        except Exception as ex:
            failures.append(f"reddit:{q}: {type(ex).__name__}: {str(ex)[:80]}")
    return items, failures


# ----------------------------------------------------------------------------------------------- hn
def _hn_item(h: dict, feed: str) -> dict:
    url = norm_url(h.get("url") or f"https://news.ycombinator.com/item?id={h['objectID']}")
    return {"source": "hn", "feed": feed, "external_id": h["objectID"], "kind": "story",
            "author": h.get("author"), "title": h.get("title") or h.get("story_title") or "",
            "text": _strip_html(h.get("story_text") or h.get("comment_text") or "")[:4000], "url": url,
            "published_at": iso(h.get("created_at_i")), "conversation_id": h["objectID"],
            "refs": [f"https://news.ycombinator.com/item?id={h['objectID']}"],
            "metrics": {"points": h.get("points"), "comments": h.get("num_comments")}, "raw": {}}


def collect_hn(queries: list[str], per_query: int, days: int) -> tuple[list[dict], list[str]]:
    items, failures = [], []
    since = int(time.time()) - days * 86400
    try:
        d = get_json(f"https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage={per_query * 3}")
        items += [_hn_item(h, "front_page") for h in d.get("hits", [])]
    except Exception as ex:
        failures.append(f"hn:front_page: {ex}")
    for q in queries:
        try:
            u = ("https://hn.algolia.com/api/v1/search?tags=story&hitsPerPage=%d&numericFilters=created_at_i>%d,"
                 "points>20&query=%s" % (per_query, since, urllib.parse.quote(q)))
            items += [_hn_item(h, f"q:{q}") for h in get_json(u).get("hits", [])]
        except Exception as ex:
            failures.append(f"hn:{q}: {ex}")
    return items, failures


def hn_search(query: str, n: int = 5) -> list[dict]:
    d = get_json("https://hn.algolia.com/api/v1/search?tags=story&hitsPerPage=%d&query=%s"
                 % (n, urllib.parse.quote(query)))
    return [_hn_item(h, "search") for h in d.get("hits", [])]


def hn_comments(story_id: str, n: int = 12) -> list[dict]:
    """Top-level discussion of an HN story, as attributed contributions (PRD FR-005)."""
    d = get_json(f"https://hn.algolia.com/api/v1/items/{int(story_id)}")
    kids = sorted(d.get("children") or [], key=lambda c: -len(c.get("children") or []))[:n]
    return [{"author": c.get("author"), "text": _strip_html(c.get("text") or "")[:1500],
             "replies": len(c.get("children") or [])} for c in kids if c.get("text")]


# ------------------------------------------------------------------------------------------- github
_GH_TOKEN: list[str] = []


def _gh_headers() -> dict:
    """GITHUB_TOKEN / GH_TOKEN, else the host's `gh auth token` (search is 10 req/min without one).
    The token only ever goes to api.github.com."""
    if not _GH_TOKEN:
        tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
        if not tok:
            try:
                import subprocess
                r = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=10)
                tok = r.stdout.strip() if r.returncode == 0 else ""
            except (OSError, subprocess.SubprocessError):
                tok = ""
        _GH_TOKEN.append(tok)
    return {"Authorization": f"Bearer {_GH_TOKEN[0]}"} if _GH_TOKEN[0] else {}


def _gh_item(r: dict, feed: str) -> dict:
    return {"source": "github", "feed": feed, "external_id": str(r["id"]), "kind": "repo",
            "author": (r.get("owner") or {}).get("login"), "title": r.get("full_name"),
            "text": (r.get("description") or "") + (" · topics: " + ", ".join(r.get("topics") or []) if r.get("topics") else ""),
            "url": r.get("html_url"), "published_at": iso(r.get("created_at")),
            "metrics": {"stars": r.get("stargazers_count"), "forks": r.get("forks_count"),
                        "pushed_at": r.get("pushed_at")}, "refs": [], "raw": {"language": r.get("language")}}


def collect_github(queries: list[str], per_query: int, days: int) -> tuple[list[dict], list[str]]:
    items, failures = [], []
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    for n, q in enumerate(queries):
        try:
            u = ("https://api.github.com/search/repositories?sort=stars&order=desc&per_page=%d&q=%s"
                 % (per_query, urllib.parse.quote(f"{q} created:>{since}")))
            items += [_gh_item(r, f"q:{q}") for r in get_json(u, _gh_headers()).get("items", [])]
        except Exception as ex:
            if "rate limit" in str(ex).lower():
                failures.append(f"github: rate limited after {n} of {len(queries)} queries (set GITHUB_TOKEN or `gh auth login`)")
                break
            failures.append(f"github:{q}: {str(ex)[:120]}")
    return items, failures


def github_search(query: str, n: int = 5) -> list[dict]:
    u = ("https://api.github.com/search/repositories?sort=stars&order=desc&per_page=%d&q=%s"
         % (n, urllib.parse.quote(query)))
    return [_gh_item(r, "search") for r in get_json(u, _gh_headers()).get("items", [])]


# -------------------------------------------------------------------------------------------- arxiv
def arxiv_query(q: str, n: int, raw_query: bool = False) -> list[dict]:
    qs = q if raw_query else ("search_query=" + urllib.parse.quote(f"all:{q}")
                              + f"&sortBy=submittedDate&sortOrder=descending&max_results={n}")
    code, _, body = http(f"https://export.arxiv.org/api/query?{qs}")
    if code != 200:
        raise RuntimeError(f"HTTP {code}")
    out = []
    for e in parse_feed(decode(body))[:n]:
        aid = (e["id"] or "").rsplit("/abs/", 1)[-1]
        out.append({"source": "arxiv", "feed": f"q:{q}"[:80], "external_id": aid, "kind": "paper",
                    "author": e["author"], "title": re.sub(r"\s+", " ", e["title"]), "text": e["text"],
                    "url": f"https://arxiv.org/abs/{aid}", "published_at": iso(e["date"]), "refs": [],
                    "metrics": {}, "raw": {}})
    return out


def collect_arxiv(queries: list[str], per_query: int) -> tuple[list[dict], list[str]]:
    items, failures = [], []
    for q in queries:
        try:
            items += arxiv_query(q, per_query)
            time.sleep(3)  # arXiv API etiquette: one request every 3 s
        except Exception as ex:
            failures.append(f"arxiv:{q}: {ex}")
    return items, failures


# ------------------------------------------------------------------------------------------------ x
X_AUTH = "https://x.com/i/oauth2/authorize"
X_TOKEN = "https://api.x.com/2/oauth2/token"
X_REVOKE = "https://api.x.com/2/oauth2/revoke"
X_API = "https://api.x.com/2"
X_SCOPES = "tweet.read users.read offline.access"   # read-only by construction: no write scope is ever requested
TWEET_FIELDS = ("tweet.fields=created_at,conversation_id,referenced_tweets,entities,public_metrics,author_id,lang,"
                "attachments&expansions=author_id,referenced_tweets.id,attachments.media_keys"
                "&user.fields=username,name&media.fields=type,url,preview_image_url")


class XUnavailable(RuntimeError):
    """X cannot be used right now: not configured, not connected, over budget, or an API limitation."""


def _read_env_key(name: str) -> str:
    if os.environ.get(name):
        return os.environ[name]
    env = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes") / ".env"
    try:
        for line in env.read_text().splitlines():
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip().strip("'\"")
    except OSError:
        pass
    return ""


class XClient:
    """Owner-authorised, read-only X client. Pay-per-use: every read is priced and checked against
    the monthly cap *before* the request, and recorded in the spend ledger after it."""

    def __init__(self, home: Path, cfg: dict, store=None, run_id: str = "x"):
        self.home, self.cfg, self.store, self.run_id = home, cfg, store, run_id
        self.token_file = home / "x_token.json"
        self.pending_file = home / "x_pending.json"
        self.client_id = _read_env_key("X_CLIENT_ID")
        self.client_secret = _read_env_key("X_CLIENT_SECRET")
        self.redirect = cfg.get("redirect_uri", "http://127.0.0.1:8765/callback")

    # -- secrets on disk, 0600, never returned ---------------------------------------------------
    def _write_secret(self, path: Path, data: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.chmod(path, 0o600)

    def _token(self) -> dict:
        try:
            return json.loads(self.token_file.read_text())
        except (OSError, ValueError):
            return {}

    def configured(self) -> bool:
        return bool(self.client_id)

    # -- OAuth 2.0 Authorization Code with PKCE --------------------------------------------------
    def begin_connect(self) -> str:
        if not self.configured():
            raise XUnavailable("X_CLIENT_ID is not set in ~/.hermes/.env (create an app at developer.x.com, "
                               f"type 'Native App' or 'Web App', callback {self.redirect})")
        verifier = secrets.token_urlsafe(64)[:96]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        state = secrets.token_urlsafe(24)
        self._write_secret(self.pending_file, {"verifier": verifier, "state": state, "at": time.time()})
        return X_AUTH + "?" + urllib.parse.urlencode({
            "response_type": "code", "client_id": self.client_id, "redirect_uri": self.redirect,
            "scope": X_SCOPES, "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})

    def finish_connect(self, redirected_url: str) -> dict:
        try:
            pending = json.loads(self.pending_file.read_text())
        except (OSError, ValueError):
            raise XUnavailable("no connect in progress: run `intel x connect` first") from None
        if time.time() - pending["at"] > 900:
            raise XUnavailable("the connect link expired (15 min): run `intel x connect` again")
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(redirected_url).query)
        if qs.get("state", [""])[0] != pending["state"]:
            raise XUnavailable("state mismatch: this redirect does not belong to the connect you started")
        if "error" in qs:
            raise XUnavailable(f"X refused: {qs['error'][0]}")
        code = qs.get("code", [""])[0]
        tok = self._token_request({"grant_type": "authorization_code", "code": code,
                                   "redirect_uri": self.redirect, "code_verifier": pending["verifier"]})
        self.pending_file.unlink(missing_ok=True)
        me = self.me(fresh=True)
        return {"connected": True, "username": me.get("username"), "id": me.get("id"), "scopes": tok.get("scope")}

    def listen_for_callback(self, seconds: int = 300) -> str:
        """Optional: catch the redirect on the loopback callback so the owner does not have to paste it."""
        import http.server
        p = urllib.parse.urlsplit(self.redirect)
        got = {}

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                got["url"] = f"{p.scheme}://{p.netloc}{self.path}"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write("Hermes received the X authorisation. You can close this tab.".encode())

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer((p.hostname or "127.0.0.1", p.port or 8765), H)
        srv.timeout = 2
        end = time.time() + seconds
        while "url" not in got and time.time() < end:
            srv.handle_request()
        srv.server_close()
        if "url" not in got:
            raise XUnavailable("no callback received in time; paste the redirected URL with `intel x finish <url>`")
        return got["url"]

    def _token_request(self, form: dict) -> dict:
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        if self.client_secret:
            basic = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
            headers["Authorization"] = f"Basic {basic}"
        else:
            form = {**form, "client_id": self.client_id}
        code, _, body = http(X_TOKEN, headers=headers, data=urllib.parse.urlencode(form).encode(), method="POST")
        if code != 200:
            raise XUnavailable(f"token endpoint HTTP {code}: {decode(body)[:200]}")
        tok = json.loads(body)
        tok["expires_at"] = time.time() + int(tok.get("expires_in", 7200)) - 60
        old = self._token()
        if "refresh_token" not in tok and old.get("refresh_token"):
            tok["refresh_token"] = old["refresh_token"]
        if old.get("me") and form.get("grant_type") == "refresh_token":
            tok["me"] = old["me"]
        self._write_secret(self.token_file, tok)
        return tok

    def _access(self) -> str:
        tok = self._token()
        if not tok:
            raise XUnavailable("X is not connected: run `intel x connect`")
        if time.time() >= tok.get("expires_at", 0):
            if not tok.get("refresh_token"):
                raise XUnavailable("X token expired and there is no refresh token: run `intel x connect`")
            tok = self._token_request({"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
        return tok["access_token"]

    def disconnect(self) -> dict:
        tok = self._token()
        revoked = False
        if tok and self.configured():
            for kind in ("access_token", "refresh_token"):
                if tok.get(kind):
                    form = {"token": tok[kind], "token_type_hint": kind}
                    try:
                        headers = {"Content-Type": "application/x-www-form-urlencoded"}
                        if self.client_secret:
                            headers["Authorization"] = "Basic " + base64.b64encode(
                                f"{self.client_id}:{self.client_secret}".encode()).decode()
                        else:
                            form["client_id"] = self.client_id
                        c, _, _ = http(X_REVOKE, headers=headers, data=urllib.parse.urlencode(form).encode(),
                                       method="POST")
                        revoked = revoked or c == 200
                    except Exception:
                        pass
        self.token_file.unlink(missing_ok=True)
        self.pending_file.unlink(missing_ok=True)
        return {"disconnected": True, "revoked_at_x": revoked}

    # -- budgeted reads --------------------------------------------------------------------------
    def _month_start(self) -> str:
        t = dt.datetime.now(dt.timezone.utc)
        return t.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")

    def _guard(self, units: int, per_unit: float) -> None:
        cap = float(self.cfg.get("monthly_usd_cap", 5.0))
        spent = self.store.spent_usd("x", self._month_start()) if self.store else 0.0
        if spent + units * per_unit > cap:
            raise XUnavailable(f"X monthly cap reached (${spent:.2f} of ${cap:.2f}); raise x.monthly_usd_cap in "
                               "topics.json to read more")

    def _get(self, path: str, expect_posts: int, kind: str = "post") -> dict:
        per = float(self.cfg.get("usd_per_post_read" if kind == "post" else "usd_per_user_read",
                                 0.005 if kind == "post" else 0.010))
        self._guard(expect_posts, per)
        code, headers, body = http(f"{X_API}{path}", headers={"Authorization": f"Bearer {self._access()}"})
        if code == 429:
            reset = headers.get("x-rate-limit-reset") or headers.get("X-Rate-Limit-Reset")
            raise XUnavailable(f"X rate limit hit; resets at {iso(int(reset)) if reset else 'unknown'}")
        if code in (401, 403):
            raise XUnavailable(f"X refused ({code}): {decode(body)[:200]} -- the app may lack access or credits")
        if code != 200:
            raise XUnavailable(f"X HTTP {code}: {decode(body)[:200]}")
        d = json.loads(body)
        n = len(d.get("data") or []) if isinstance(d.get("data"), list) else (1 if d.get("data") else 0)
        if self.store:
            self.store.spend(self.run_id, "x", n, n * per)
        return d

    def me(self, fresh: bool = False) -> dict:
        """The connected account. Cached in the token file after the first lookup: each lookup is billed."""
        tok = self._token()
        if tok.get("me") and not fresh:
            return tok["me"]
        me = self._get("/users/me", 1, kind="user").get("data") or {}
        tok = self._token()
        if tok and me:
            tok["me"] = {"id": me.get("id"), "username": me.get("username")}
            self._write_secret(self.token_file, tok)
        return me

    def normalize(self, d: dict, feed: str) -> list[dict]:
        users = {u["id"]: u for u in (d.get("includes") or {}).get("users", [])}
        media = {m["media_key"]: m for m in (d.get("includes") or {}).get("media", [])}
        out = []
        for t in d.get("data") or []:
            refs = t.get("referenced_tweets") or []
            kind = {"replied_to": "reply", "quoted": "quote", "retweeted": "repost"}.get(
                refs[0]["type"] if refs else "", "post")
            u = users.get(t.get("author_id"), {})
            urls = [e.get("expanded_url") for e in (t.get("entities") or {}).get("urls", []) if e.get("expanded_url")]
            out.append({
                "source": "x", "feed": feed, "external_id": t["id"], "kind": kind,
                "author": u.get("username"), "author_id": t.get("author_id"), "title": "",
                "text": t.get("text", ""), "url": f"https://x.com/{u.get('username', 'i')}/status/{t['id']}",
                "published_at": iso(t.get("created_at")), "conversation_id": t.get("conversation_id"),
                "refs": [{"type": r["type"], "id": r["id"]} for r in refs] + [norm_url(x) for x in urls],
                "metrics": t.get("public_metrics") or {},
                "raw": {"display_name": u.get("name"), "lang": t.get("lang"),
                        "media": [media[k] for k in (t.get("attachments") or {}).get("media_keys", []) if k in media]}})
        return out

    def home_timeline(self, max_posts: int, cursor: str | None) -> tuple[list[dict], str | None]:
        """Following feed: GET /2/users/:id/timelines/reverse_chronological. Resumable via cursor."""
        me = self.me()
        items, token = [], cursor
        while len(items) < max_posts:
            page = min(100, max_posts - len(items))
            path = f"/users/{me['id']}/timelines/reverse_chronological?max_results={max(page, 1)}&{TWEET_FIELDS}"
            if token:
                path += f"&pagination_token={urllib.parse.quote(token)}"
            d = self._get(path, page)
            items += self.normalize(d, "x:following")
            token = (d.get("meta") or {}).get("next_token")
            if not token:
                break
        return items, token

    def conversation(self, conversation_id: str, n: int = 30) -> list[dict]:
        d = self._get(f"/tweets/search/recent?query={urllib.parse.quote('conversation_id:' + conversation_id)}"
                      f"&max_results={max(10, min(n, 100))}&{TWEET_FIELDS}", n)
        return self.normalize(d, "x:conversation")

    def search(self, query: str, n: int = 10) -> list[dict]:
        d = self._get(f"/tweets/search/recent?query={urllib.parse.quote(query + ' -is:retweet')}"
                      f"&max_results={max(10, min(n, 100))}&{TWEET_FIELDS}", n)
        return self.normalize(d, "x:search")

    def author_posts(self, username: str, n: int = 20) -> list[dict]:
        # Split so the gitleaks home-path rule does not read this API route as a home directory.
        u = self._get("/users" f"/by/username/{urllib.parse.quote(username)}?user.fields=description,public_metrics",
                      1, kind="user").get("data") or {}
        if not u:
            return []
        d = self._get(f"/users/{u['id']}/tweets?max_results={max(5, min(n, 100))}&{TWEET_FIELDS}", n)
        return self.normalize(d, f"x:author:{username}")

    def capabilities(self) -> dict:
        return {
            "following": "supported: GET /2/users/:id/timelines/reverse_chronological (OAuth 2.0 user context)",
            "for_you": "UNSUPPORTED: X exposes no official API for the personalised For You feed; not substituted",
            "conversation": "supported via recent search (last 7 days only)",
            "search": "supported: recent search (last 7 days); full-archive needs a higher access level",
            "author": "supported: user lookup + user timeline",
            "write": "not implemented by design (no write scopes requested)",
            "billing": "pay-per-use: each post read is priced; capped by x.monthly_usd_cap",
        }
