"""intel_store.py -- the knowledge store behind Hermes Intelligence.

One SQLite file (default ~/.hermes/plugin-data/intel/intel.db) holding the PRD §6 logical model:
raw items from every connector, their triage scores, exploration sessions with their graph
(nodes + edges, each edge carrying provenance), claims, evidence, findings, versioned knowledge
artifacts, and an audit trail. FTS5 makes items and artifacts searchable.

Why SQLite and not PostgreSQL/pgvector: Hermes itself keeps its state in SQLite (state.db,
kanban.db), the only Postgres on the machine belongs to the Vexa meetings stack, and the PRD's
own rule is "add new infrastructure only when necessary". Layers stay separate (PRD §6.3):
`items` is raw source data, `claims` are assertions, `findings` are researched conclusions,
`artifacts` are reusable knowledge with kind `hypothesis` for agent-generated ideas, and nothing
here becomes a personal memory until `promote` writes it to Basic Memory on request.

Stdlib only. Every write is idempotent on a natural key, so a collection or exploration can be
re-run or resumed without duplicating work.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import sqlite3
import uuid
from pathlib import Path

SCHEMA_VERSION = 1


def default_home() -> Path:
    base = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
    return Path(os.environ.get("INTEL_HOME") or base / "plugin-data" / "intel")


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def item_key(source: str, external_id: str) -> str:
    return hashlib.sha256(f"{source}\x00{external_id}".encode()).hexdigest()[:20]


DDL = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);

-- Raw source information. One row per post / article / repo / paper / video, any connector.
CREATE TABLE IF NOT EXISTS items (
  id TEXT PRIMARY KEY,               -- item_key(source, external_id)
  source TEXT NOT NULL,              -- connector: rss, hn, github, arxiv, youtube, x
  feed TEXT,                         -- logical feed inside the connector (feed name, x:following, ...)
  external_id TEXT NOT NULL,
  kind TEXT,                         -- post, reply, quote, repost, article, repo, paper, video, story
  author TEXT, author_id TEXT,
  title TEXT, text TEXT,
  url TEXT,
  published_at TEXT, collected_at TEXT NOT NULL,
  conversation_id TEXT,
  refs TEXT,                         -- JSON: referenced items / urls
  metrics TEXT,                      -- JSON: engagement as reported by the source
  raw TEXT,                          -- JSON: the normalized source payload, for reprocessing
  collection_id TEXT,
  UNIQUE(source, external_id)
);
CREATE INDEX IF NOT EXISTS items_pub ON items(published_at);

-- Triage: separate dimensions, never one collapsed score (PRD stage 4).
CREATE TABLE IF NOT EXISTS triage (
  item_id TEXT PRIMARY KEY REFERENCES items(id),
  topics TEXT,                       -- JSON list of topic ids
  lenses TEXT,                       -- JSON list: tool, talk, idea, experiment, business, research, risk
  relevance INTEGER, novelty INTEGER, technical INTEGER, business INTEGER,
  evidence INTEGER, actionability INTEGER,   -- each 0-5
  low_info INTEGER DEFAULT 0,
  reason TEXT, model TEXT, triaged_at TEXT
);

CREATE TABLE IF NOT EXISTS collections (
  id TEXT PRIMARY KEY, started_at TEXT, finished_at TEXT, status TEXT,
  sources TEXT, stats TEXT, cursor TEXT          -- cursor: JSON per-connector pagination state
);

CREATE TABLE IF NOT EXISTS explorations (
  id TEXT PRIMARY KEY, objective TEXT, topics TEXT, seeds TEXT, budget TEXT, spent TEXT,
  status TEXT,                       -- running, done, cancelled, failed, budget
  started_at TEXT, finished_at TEXT, report TEXT, stop_reason TEXT
);

-- Exploration graph (PRD §5.2). Nodes are keyed by (kind, ref) so the same repo seen twice is one node.
CREATE TABLE IF NOT EXISTS nodes (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, ref TEXT NOT NULL, label TEXT, data TEXT,
  first_seen TEXT, UNIQUE(kind, ref)
);
CREATE TABLE IF NOT EXISTS edges (
  src TEXT NOT NULL, rel TEXT NOT NULL, dst TEXT NOT NULL,
  exploration_id TEXT, provenance TEXT, created_at TEXT,
  PRIMARY KEY (src, rel, dst)
);

-- Queue of exploration steps: makes an interrupted exploration resumable without redoing work.
CREATE TABLE IF NOT EXISTS steps (
  exploration_id TEXT, key TEXT, action TEXT, target TEXT, priority REAL,
  status TEXT,                       -- queued, done, skipped, failed
  result TEXT, done_at TEXT,
  PRIMARY KEY (exploration_id, key)
);

CREATE TABLE IF NOT EXISTS claims (
  id TEXT PRIMARY KEY, text TEXT NOT NULL, kind TEXT, claimant TEXT, source_url TEXT,
  item_id TEXT, exploration_id TEXT, extracted_at TEXT,
  status TEXT DEFAULT 'unverified'   -- unverified, supported, contradicted, mixed, insufficient
);
CREATE TABLE IF NOT EXISTS evidence (
  id TEXT PRIMARY KEY, claim_id TEXT REFERENCES claims(id), url TEXT, domain TEXT, kind TEXT,
  stance TEXT,                       -- supports, contradicts, neutral
  independent INTEGER,               -- 0 when it comes from the claimant's own domain/author
  reliability INTEGER, note TEXT, retrieved_at TEXT,
  UNIQUE(claim_id, url)
);
CREATE TABLE IF NOT EXISTS findings (
  id TEXT PRIMARY KEY, exploration_id TEXT, title TEXT, description TEXT, conclusion TEXT,
  confidence TEXT, evidence_refs TEXT, limitations TEXT, created_at TEXT
);

-- Knowledge artifacts, versioned: reprocessing adds a version, never overwrites (PRD acceptance).
CREATE TABLE IF NOT EXISTS artifacts (
  id TEXT NOT NULL, version INTEGER NOT NULL, kind TEXT, title TEXT, content TEXT,
  topics TEXT, related TEXT, source_refs TEXT, confidence TEXT,
  origin TEXT,                       -- extracted | verified | hypothesis
  exploration_id TEXT, promoted_to TEXT,
  created_at TEXT, updated_at TEXT,
  PRIMARY KEY (id, version)
);

CREATE TABLE IF NOT EXISTS audit (
  at TEXT, run_id TEXT, event TEXT, detail TEXT
);

-- Spend ledger: X post reads, web fetches, model calls, per run.
CREATE TABLE IF NOT EXISTS spend (
  at TEXT, run_id TEXT, kind TEXT, units REAL, usd REAL
);

CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(id UNINDEXED, title, text, author);
CREATE VIRTUAL TABLE IF NOT EXISTS artifacts_fts USING fts5(id UNINDEXED, version UNINDEXED, title, content, topics);
"""


class Store:
    def __init__(self, path: Path | str | None = None):
        if path is None:
            home = default_home()
            home.mkdir(parents=True, exist_ok=True)
            path = home / "intel.db"
        self.path = str(path)
        self.db = sqlite3.connect(self.path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(DDL)
        self.db.execute("INSERT OR IGNORE INTO meta VALUES('schema_version', ?)", (str(SCHEMA_VERSION),))
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    # -- generic -------------------------------------------------------------------------------
    def q(self, sql: str, args=()) -> list[sqlite3.Row]:
        return self.db.execute(sql, args).fetchall()

    def one(self, sql: str, args=()):
        return self.db.execute(sql, args).fetchone()

    def audit(self, run_id: str, event: str, detail) -> None:
        self.db.execute("INSERT INTO audit VALUES(?,?,?,?)",
                        (now(), run_id, event, detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)))
        self.db.commit()

    def spend(self, run_id: str, kind: str, units: float, usd: float = 0.0) -> None:
        self.db.execute("INSERT INTO spend VALUES(?,?,?,?,?)", (now(), run_id, kind, units, usd))
        self.db.commit()

    def spent_usd(self, kind: str, since_iso: str) -> float:
        r = self.one("SELECT COALESCE(SUM(usd),0) FROM spend WHERE kind=? AND at>=?", (kind, since_iso))
        return float(r[0])

    # -- items -----------------------------------------------------------------------------------
    def upsert_item(self, it: dict, collection_id: str | None) -> bool:
        """Insert a normalized item. Returns True when it is new; a duplicate only refreshes metrics."""
        iid = item_key(it["source"], str(it["external_id"]))
        exists = self.one("SELECT 1 FROM items WHERE id=?", (iid,))
        if exists:
            self.db.execute("UPDATE items SET metrics=? WHERE id=?", (json.dumps(it.get("metrics") or {}), iid))
            return False
        self.db.execute(
            "INSERT INTO items(id,source,feed,external_id,kind,author,author_id,title,text,url,published_at,"
            "collected_at,conversation_id,refs,metrics,raw,collection_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (iid, it["source"], it.get("feed"), str(it["external_id"]), it.get("kind"), it.get("author"),
             it.get("author_id"), it.get("title"), it.get("text"), it.get("url"), it.get("published_at"), now(),
             it.get("conversation_id"), json.dumps(it.get("refs") or []), json.dumps(it.get("metrics") or {}),
             json.dumps(it.get("raw") or {}, ensure_ascii=False)[:20000], collection_id))
        self.db.execute("INSERT INTO items_fts(id,title,text,author) VALUES(?,?,?,?)",
                        (iid, it.get("title") or "", it.get("text") or "", it.get("author") or ""))
        return True

    def untriaged(self, limit: int) -> list[sqlite3.Row]:
        return self.q("SELECT i.* FROM items i LEFT JOIN triage t ON t.item_id=i.id WHERE t.item_id IS NULL "
                      "ORDER BY COALESCE(i.published_at,i.collected_at) DESC LIMIT ?", (limit,))

    def save_triage(self, item_id: str, t: dict, model: str) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO triage VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (item_id, json.dumps(t.get("topics") or []), json.dumps(t.get("lenses") or []),
             *(int(t.get(k) or 0) for k in ("relevance", "novelty", "technical", "business", "evidence",
                                            "actionability")),
             1 if t.get("low_info") else 0, (t.get("reason") or "")[:400], model, now()))
        self.db.commit()

    def candidates(self, topics: list[str] | None, lens: str | None, min_relevance: int, limit: int,
                   since_iso: str | None = None) -> list[sqlite3.Row]:
        rows = self.q(
            "SELECT i.*, t.topics AS t_topics, t.lenses AS t_lenses, t.relevance, t.novelty, t.technical, "
            "t.business, t.evidence, t.actionability, t.reason FROM items i JOIN triage t ON t.item_id=i.id "
            "WHERE t.low_info=0 AND t.relevance>=? AND COALESCE(i.published_at,i.collected_at)>=? ",
            (min_relevance, since_iso or "0000"))
        out = []
        for r in rows:
            tt, ll = json.loads(r["t_topics"] or "[]"), json.loads(r["t_lenses"] or "[]")
            if topics and not set(topics) & set(tt):
                continue
            if lens and lens not in ll:
                continue
            out.append(r)
        out.sort(key=lambda r: priority(r), reverse=True)
        return out[:limit]

    def search_items(self, query: str, limit: int = 10) -> list[sqlite3.Row]:
        return self.q("SELECT i.* FROM items_fts f JOIN items i ON i.id=f.id WHERE items_fts MATCH ? "
                      "ORDER BY rank LIMIT ?", (fts_query(query), limit))

    # -- graph -----------------------------------------------------------------------------------
    def node(self, kind: str, ref: str, label: str = "", data: dict | None = None) -> str:
        r = self.one("SELECT id FROM nodes WHERE kind=? AND ref=?", (kind, ref))
        if r:
            return r[0]
        nid = new_id("n")
        self.db.execute("INSERT INTO nodes VALUES(?,?,?,?,?,?)",
                        (nid, kind, ref, label[:300], json.dumps(data or {}, ensure_ascii=False), now()))
        return nid

    def edge(self, src: str, rel: str, dst: str, exploration_id: str, provenance: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO edges VALUES(?,?,?,?,?,?)",
                        (src, rel, dst, exploration_id, provenance[:500], now()))

    # -- artifacts -------------------------------------------------------------------------------
    def save_artifact(self, a: dict, artifact_id: str | None = None) -> tuple[str, int]:
        """New artifact, or a new version of an existing one. Old versions are kept."""
        aid = artifact_id or new_id("k")
        r = self.one("SELECT MAX(version), MIN(created_at) FROM artifacts WHERE id=?", (aid,))
        version = (r[0] or 0) + 1
        created = r[1] or now()
        self.db.execute(
            "INSERT INTO artifacts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (aid, version, a.get("kind"), a.get("title"), a.get("content"), json.dumps(a.get("topics") or []),
             json.dumps(a.get("related") or []), json.dumps(a.get("source_refs") or []), a.get("confidence"),
             a.get("origin") or "extracted", a.get("exploration_id"), None, created, now()))
        self.db.execute("DELETE FROM artifacts_fts WHERE id=?", (aid,))
        self.db.execute("INSERT INTO artifacts_fts(id,version,title,content,topics) VALUES(?,?,?,?,?)",
                        (aid, version, a.get("title") or "", a.get("content") or "", " ".join(a.get("topics") or [])))
        self.db.commit()
        return aid, version

    def artifact(self, aid: str, version: int | None = None):
        if version:
            return self.one("SELECT * FROM artifacts WHERE id=? AND version=?", (aid, version))
        return self.one("SELECT * FROM artifacts WHERE id=? ORDER BY version DESC LIMIT 1", (aid,))

    def latest_artifacts(self, limit: int = 20, kinds: list[str] | None = None, since_iso: str | None = None):
        rows = self.q("SELECT a.* FROM artifacts a JOIN (SELECT id, MAX(version) v FROM artifacts GROUP BY id) m "
                      "ON a.id=m.id AND a.version=m.v WHERE a.updated_at>=? ORDER BY a.updated_at DESC",
                      (since_iso or "0000",))
        if kinds:
            rows = [r for r in rows if r["kind"] in kinds]
        return rows[:limit]

    def search_artifacts(self, query: str, limit: int = 10):
        return self.q("SELECT a.* FROM artifacts_fts f JOIN artifacts a ON a.id=f.id AND a.version=f.version "
                      "WHERE artifacts_fts MATCH ? ORDER BY rank LIMIT ?", (fts_query(query), limit))


def priority(r) -> float:
    """Expected value of exploring an item (PRD §5.4). The dimensions stay stored separately; this
    only orders the queue, and the weights are printed in reports so the ranking is explainable."""
    return (2.0 * (r["relevance"] or 0) + 1.5 * (r["novelty"] or 0) + 1.0 * (r["actionability"] or 0)
            + 1.0 * max(r["technical"] or 0, r["business"] or 0) + 0.5 * (r["evidence"] or 0))


PRIORITY_FORMULA = "2·relevance + 1.5·novelty + actionability + max(technical, business) + 0.5·evidence"


def fts_query(text: str) -> str:
    """Quote each word so user text can never be read as FTS5 syntax."""
    words = [w.replace('"', "") for w in (text or "").split() if w.strip('"')]
    return " OR ".join(f'"{w}"' for w in words[:12]) or '""'
