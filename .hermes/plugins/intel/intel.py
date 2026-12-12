#!/usr/bin/env python3
"""intel.py -- Hermes Intelligence command line (the Hermes `intel` tool calls this too).

    intel status                              store counts, sources, X connection + spend, model tiers
    intel collect [--deep] [--source rss,hn,github,arxiv,reddit,x]
    intel triage [--limit 120]                local model scores what was collected
    intel brief [--days 2]                    today's best items grouped by lens (tools, talks, ideas...)
    intel explore [--topic local-llm] [--lens tool] [--item ID ...] [--objective TEXT]
                  [--max-candidates N] [--max-ops N] [--max-minutes N] [--resume XID]
    intel cancel XID
    intel report [XID]                        last exploration's report if no id
    intel ideas [--n 5] [--days 14] [--focus TEXT]
    intel search QUERY [--items]              knowledge artifacts (or raw items) matching QUERY
    intel latest [--n 10]                     latest knowledge artifacts
    intel show ARTIFACT_ID [--version N]
    intel promote ARTIFACT_ID [--no-graph]    copy into Basic Memory research/intel/ (+ Graphiti)
    intel run [--topic T] [...]               collect + triage + explore + report, in one go
    intel x status | connect [--listen] | finish URL | disconnect

Every command prints one JSON object on the last line of stdout (Markdown for brief/report/show
unless --json). Data lives in ~/.hermes/plugin-data/intel/ (INTEL_HOME overrides).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import intel_engine as eng  # noqa: E402
import intel_sources as src  # noqa: E402
from intel_store import Store, default_home  # noqa: E402


def out(obj, as_json: bool = True) -> None:
    if isinstance(obj, str) and not as_json:
        print(obj)
    else:
        print(json.dumps(obj, ensure_ascii=False, default=str))


def notify(store: Store, res: dict) -> None:
    """Short Telegram note through the existing ~/.hermes/scripts/tg_send.py; silent if it is missing."""
    import subprocess
    tg = Path.home() / ".hermes" / "scripts" / "tg_send.py"
    if not tg.is_file() or not res.get("exploration_id"):
        return
    titles = [store.artifact(a)["title"] for a in res.get("artifacts") or [] if store.artifact(a)]
    text = (f"🔎 **Intel exploration done** · `{res['exploration_id']}`\n_{res.get('stop_reason') or res.get('status')}_\n\n"
            + "\n".join(f"• {t}" for t in titles[:6]) + "\n\nAsk me for the intel report to read it.")
    subprocess.run([sys.executable, str(tg), "message", text], capture_output=True, timeout=30)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="intel", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    p = sub.add_parser("collect"); p.add_argument("--deep", action="store_true"); p.add_argument("--source")
    p = sub.add_parser("triage"); p.add_argument("--limit", type=int, default=120)
    p = sub.add_parser("brief"); p.add_argument("--days", type=int, default=2); p.add_argument("--json", action="store_true")
    for name in ("explore", "run"):
        p = sub.add_parser(name)
        p.add_argument("--topic", action="append"); p.add_argument("--lens"); p.add_argument("--item", action="append")
        p.add_argument("--objective", default=""); p.add_argument("--resume")
        p.add_argument("--max-candidates", type=int); p.add_argument("--max-ops", type=int)
        p.add_argument("--max-minutes", type=int); p.add_argument("--max-depth", type=int)
        p.add_argument("--notify", action="store_true", help="Telegram the owner a short result when done")
        if name == "run":
            p.add_argument("--deep", action="store_true"); p.add_argument("--source")
    p = sub.add_parser("cancel"); p.add_argument("id")
    p = sub.add_parser("report"); p.add_argument("id", nargs="?"); p.add_argument("--json", action="store_true")
    p = sub.add_parser("ideas"); p.add_argument("--n", type=int, default=5); p.add_argument("--days", type=int, default=14)
    p.add_argument("--focus", default="")
    p = sub.add_parser("search"); p.add_argument("query", nargs="+"); p.add_argument("--items", action="store_true")
    p = sub.add_parser("latest"); p.add_argument("--n", type=int, default=10)
    p = sub.add_parser("show"); p.add_argument("id"); p.add_argument("--version", type=int); p.add_argument("--json", action="store_true")
    p = sub.add_parser("promote"); p.add_argument("id"); p.add_argument("--no-graph", action="store_true")
    p = sub.add_parser("x"); p.add_argument("action", choices=["status", "connect", "finish", "disconnect"])
    p.add_argument("url", nargs="?"); p.add_argument("--listen", action="store_true")
    a = ap.parse_args(argv)

    cfg = eng.load_config()
    store = Store()

    if a.cmd == "status":
        out(eng.status(store, cfg))
    elif a.cmd == "collect":
        out(eng.collect(store, cfg, a.source.split(",") if a.source else None, deep=a.deep))
    elif a.cmd == "triage":
        out(eng.triage(store, cfg, limit=a.limit))
    elif a.cmd == "brief":
        md = eng.brief(store, cfg, days=a.days)
        out({"brief": md} if a.json else md, a.json)
    elif a.cmd in ("explore", "run"):
        overrides = {k: v for k, v in {"max_candidates": a.max_candidates, "max_ops": a.max_ops,
                                       "max_minutes": a.max_minutes, "max_depth": a.max_depth}.items() if v}
        res = {}
        if a.cmd == "run" and not a.resume:
            res["collect"] = eng.collect(store, cfg, a.source.split(",") if a.source else None, deep=a.deep)
            res["triage"] = eng.triage(store, cfg)
        res["explore"] = eng.explore(store, cfg, objective=a.objective, topics=a.topic, item_ids=a.item, lens=a.lens,
                                     budget_overrides=overrides, resume=a.resume)
        if a.notify:
            notify(store, res["explore"])
        out(res)
    elif a.cmd == "cancel":
        out(eng.cancel(a.id))
    elif a.cmd == "report":
        eid = a.id or (store.one("SELECT id FROM explorations ORDER BY started_at DESC LIMIT 1") or [None])[0]
        if not eid:
            out({"error": "no explorations yet"})
            return 1
        ex = store.one("SELECT report FROM explorations WHERE id=?", (eid,))
        md = (ex and ex["report"]) or eng.report(store, cfg, eid)
        out({"exploration_id": eid, "report": md} if a.json else md, a.json)
    elif a.cmd == "ideas":
        out(eng.ideas(store, cfg, n=a.n, days=a.days, focus=a.focus))
    elif a.cmd == "search":
        q = " ".join(a.query)
        rows = store.search_items(q, 15) if a.items else store.search_artifacts(q, 15)
        keys = ("id", "source", "kind", "author", "title", "url", "published_at") if a.items else \
               ("id", "version", "kind", "title", "confidence", "origin", "updated_at")
        out({"query": q, "results": [{k: r[k] for k in keys} for r in rows]})
    elif a.cmd == "latest":
        out({"artifacts": [{k: r[k] for k in ("id", "version", "kind", "title", "confidence", "origin", "updated_at")}
                           for r in store.latest_artifacts(a.n)]})
    elif a.cmd == "show":
        r = store.artifact(a.id, a.version)
        if not r:
            out({"error": f"no artifact {a.id}"})
            return 1
        d = dict(r)
        versions = [v[0] for v in store.q("SELECT version FROM artifacts WHERE id=? ORDER BY version", (a.id,))]
        md = (f"# {d['title']}\n_{d['kind']} · {d['origin']} · confidence {d['confidence']} · v{d['version']} "
              f"(versions {versions})_\n\n{d['content']}\n\nSources: {', '.join(json.loads(d['source_refs'] or '[]'))}")
        out({**d, "versions": versions} if a.json else md, a.json)
    elif a.cmd == "promote":
        out(eng.promote(store, a.id, graph=not a.no_graph))
    elif a.cmd == "x":
        x = src.XClient(default_home(), cfg.get("x", {}), store, "x-cli")
        try:
            if a.action == "status":
                st = {"configured": x.configured(), "connected": x.token_file.exists(),
                      "capabilities": x.capabilities()}
                if st["connected"]:
                    me = x.me()
                    st["account"] = {"username": me.get("username"), "id": me.get("id")}
                out(st)
            elif a.action == "connect":
                url = x.begin_connect()
                if a.listen:
                    print(f"Open this link and approve read-only access:\n{url}", file=sys.stderr)
                    out(x.finish_connect(x.listen_for_callback()))
                else:
                    out({"open_this": url, "then": "approve, then run `intel x finish '<the URL you were redirected to>'` "
                                                   "(the page may fail to load on 127.0.0.1; copy its address anyway)"})
            elif a.action == "finish":
                if not a.url:
                    out({"error": "give the redirected URL"})
                    return 2
                out(x.finish_connect(a.url))
            elif a.action == "disconnect":
                out(x.disconnect())
        except src.XUnavailable as e:
            out({"error": str(e)})
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
