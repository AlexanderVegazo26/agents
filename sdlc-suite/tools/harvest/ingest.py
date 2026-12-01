#!/usr/bin/env python3
"""Ingest Claude Code transcripts into the harvest event store (local, stdlib only).

    python sdlc-suite/tools/harvest/ingest.py [--profile-root DIR]... [--allow PATH[=LABEL]]...
        [--repo-root DIR] [--store DIR] [--denylist FILE] [--home DIR] [--scratch DIR]...
        [--identity TOKEN]... [--rebuild] [--locate PSEUDONYM]

Reads every *.jsonl under <profile>/projects/ for each profile root, keeps only
records whose own `cwd` is inside the project allowlist, normalises them to the
schema-1 events of hv_schema, and appends them to <store>/events.jsonl. It never
modifies a transcript, never follows a symlink out of a profile root, and never
sends anything anywhere. Transcript content is data: it is parsed with json and
mapped to placeholders; it is never executed, evaluated or passed to a shell.

The privacy line is the order of operations per record (see `process_record`):
parse, then type, then `cwd` against the allowlist, and only then any other key.

Exit codes (precedence 3 > 2 > 4 > 1 > 0): 0 success; 1 a file failed format
checks (every other file was committed); 2 usage/config error, lock held or schema
mismatch; 3 redactor selftest failed; 4 events.jsonl shorter than committed size.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hv_normalise as nrm  # noqa: E402
import hv_registry as reg  # noqa: E402
import hv_schema as sch  # noqa: E402
import hv_scrub as scr  # noqa: E402
import hv_store as sto  # noqa: E402

LABEL = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_NAME_OK = re.compile(r"^[a-z][a-z0-9_-]{0,40}$")
_VER_OK = re.compile(r"^\d+\.\d+\.\d+$")
_UUID_SHAPE = sch.SHAPES["session"]
_EXIT = re.compile(r"^Exit code (-?\d+)$")
MAX_SHAPE_WARNINGS = 20
HEAD = 4096

REASON_TEXT = {
    "unknown_record_type": "unknown record type",
    "unknown_block_type": "unknown content-block type",
    "missing_field": "missing required field",
    "bad_json": "unparseable JSON",
    "unsupported_version": "unsupported version",
    "unknown_path_shape": "unknown path shape",
    "unreadable": "unreadable file",
}


class FormatFailure(Exception):
    def __init__(self, reason, name=None):
        super().__init__(reason)
        self.reason = reason
        self.name = name


def safe_name(v, pattern):
    """The value only if it is a short, shape-valid string; never anything else."""
    return v if isinstance(v, str) and pattern.match(v) else None


def store_ignored(repo_root):
    """True when <repo_root>/.gitignore carries the `.claude/harvest/` rule. The
    file is read; git is never called."""
    try:
        text = (Path(repo_root) / ".gitignore").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return any(ln.strip() in (".claude/harvest/", ".claude/harvest", "/.claude/harvest/")
               for ln in text.splitlines())


def resolve_repo_root(root):
    """`root` is parents[3] of this script. In a git worktree the `.git` entry is a
    file `gitdir: <X>` with X inside <main>/.git/worktrees/; the real root is then
    the main checkout, so a builder in a worktree still ingests the main sessions.
    The file is read; git is never called."""
    root = Path(root)
    git = root / ".git"
    try:
        if git.is_file():
            lines = git.read_text(encoding="utf-8", errors="replace").splitlines()
            first = lines[0] if lines else ""
            if first.startswith("gitdir:"):
                x = first[len("gitdir:"):].strip().replace("\\", "/")
                i = x.find("/.git/worktrees/")
                if i >= 0:
                    base = Path(x[:i])
                    return base if base.is_absolute() else Path(os.path.normpath(root / base))
    except OSError:
        pass
    return root


def default_profile_roots(home):
    home = Path(home)
    roots = [home / ".claude"]
    sessions = home / ".claude-swap-backup" / "sessions"
    try:
        roots.extend(sorted(p for p in sessions.iterdir() if p.is_dir()))
    except OSError:
        pass
    return roots


def default_allowlist(root):
    root = Path(root)
    return [(str(root), "repo"), (str(root / "nawi"), "nawi"),
            (str(root / "prototypes"), "prototypes")]


def _is_link(p):
    if os.path.islink(p):
        return True
    j = getattr(os.path, "isjunction", None)
    return bool(j and j(p))


def _under(real, root_real):
    a, b = os.path.normcase(real), os.path.normcase(root_real)
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


class Run:
    def __init__(self, args, store, normaliser, allow, denylist, fold):
        self.a = args
        self.store = store
        self.n = normaliser
        self.allow = allow
        self.denylist = denylist
        self.fold = fold
        self.t0 = time.time()
        self.c = dict(files_scanned=0, files_skipped_nontranscript=0, files_skipped_symlink=0,
                      lines_read=0, events_written=0, records_outside_allowlist=0,
                      scripts_extra=0)
        self.skipped_types = {}
        self.versions = {}
        self.shape_rejects = {}
        self.w_tier1 = {}
        self.w_tier2 = {}
        self.masked = {}
        self.failures = []
        self.reset = []
        self.grown = []
        self.seen = set()
        self.profiles = []
        self.usage_events = []
        self._shape_warned = 0
        self._cwd = {}
        self._memo = {}

    # --------------------------------------------------------------- output
    def warn(self, msg):
        print(msg, file=sys.stderr)

    def shape_warn(self, fi, lineno, field):
        self.shape_rejects[field] = self.shape_rejects.get(field, 0) + 1
        if self._shape_warned < MAX_SHAPE_WARNINGS:
            self._shape_warned += 1
            self.warn("[harvest] SHAPE %s:%s line %d: field '%s' failed shape; record not written"
                      % (fi["profile"], fi["src"], lineno, field))

    # -------------------------------------------------------------- scrubbing
    def scrub_field(self, field, value, fi, lineno):
        """-> (ok, value). On a withheld field the event is dropped and counted."""
        if value is None:
            return True, None
        key = (field, value)
        hit = self._memo.get(key)
        if hit is None:
            hit = scr.scrub(value, field, self.denylist)
            if len(self._memo) < 50000:
                self._memo[key] = hit
        v, masked, withheld = hit
        for k, n in masked.items():
            self.masked[k] = self.masked.get(k, 0) + n
        if withheld is not None:
            if withheld.startswith("denylist entry"):
                self.w_tier1[withheld] = self.w_tier1.get(withheld, 0) + 1
                self.warn("[harvest] WITHHELD %s:%s line %d: tier-1 denylist %s"
                          % (fi["profile"], fi["src"], lineno, withheld.replace("denylist ", "")))
            else:
                self.w_tier2[withheld] = self.w_tier2.get(withheld, 0) + 1
                self.warn("[harvest] WITHHELD %s:%s line %d: tier-2 class %s"
                          % (fi["profile"], fi["src"], lineno, withheld))
            return False, None
        return True, v

    # ------------------------------------------------------------ allowlist
    def label_for(self, cwd):
        if not isinstance(cwd, str):
            return None
        if cwd in self._cwd:
            return self._cwd[cwd]
        label = nrm.match_allowlist(cwd, self.allow, self.fold)
        if len(self._cwd) < 20000:
            self._cwd[cwd] = label
        return label

    # --------------------------------------------------------------- records
    def process_record(self, o, fi, lineno):
        """One parsed line -> list of event dicts. The order of operations IS the
        privacy line: type, then cwd against the allowlist, and only then any other key."""
        t = o.get("type")
        if isinstance(t, str) and t in reg.SKIP_RECORD_TYPES:
            self.skipped_types[t] = self.skipped_types.get(t, 0) + 1
            return []
        if not (isinstance(t, str) and t in reg.EVENT_RECORD_TYPES):
            raise FormatFailure("unknown_record_type", safe_name(t, _NAME_OK))
        label = self.label_for(o.get("cwd"))
        if label is None:
            self.c["records_outside_allowlist"] += 1
            return []
        fi["allowlisted"] = True
        for f in reg.REQUIRED_FIELDS[t]:
            if f not in o:
                raise FormatFailure("missing_field", f)
        msg = o["message"]
        if not isinstance(msg, dict) or "content" not in msg:
            raise FormatFailure("missing_field", "message.content")
        content = msg["content"]
        if not isinstance(content, (str, list)):
            raise FormatFailure("missing_field", "message.content")
        if t == "assistant" and not isinstance(msg.get("model"), str):
            raise FormatFailure("missing_field", "message.model")
        ver = o["version"]
        if not reg.version_supported(ver):
            raise FormatFailure("unsupported_version", safe_name(ver, _VER_OK))
        self.versions[ver] = self.versions.get(ver, 0) + 1
        sid, uid, ts = o["sessionId"], o["uuid"], o["timestamp"]
        if not (isinstance(sid, str) and _UUID_SHAPE.match(sid)):
            self.shape_warn(fi, lineno, "session")
            return []
        if not (isinstance(uid, str) and _UUID_SHAPE.match(uid)):
            self.shape_warn(fi, lineno, "uuid")
            return []
        if not (isinstance(ts, str) and sch.SHAPES["ts"].match(ts)):
            self.shape_warn(fi, lineno, "ts")
            return []
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        if self.denylist:
            raw = []
            for b in blocks:
                raw.extend(scr.raw_strings_of_block(b))
            idx = scr.tier1_hit(raw, self.denylist)
            if idx is not None:
                key = "denylist entry #%d" % idx
                self.w_tier1[key] = self.w_tier1.get(key, 0) + 1
                self.warn("[harvest] WITHHELD %s:%s line %d: tier-1 denylist entry #%d"
                          % (fi["profile"], fi["src"], lineno, idx))
                return []
        return self.build_events(o, t, label, sid, uid, ts, msg, blocks, fi, lineno)

    def build_events(self, o, t, label, sid, uid, ts, msg, blocks, fi, lineno):
        side = o.get("isSidechain") is True or fi["sidechain_path"]
        at = o.get("attributionAgent")
        agent_type = at if isinstance(at, str) else fi["meta_agent"]()
        aid = o.get("agentId") if isinstance(o.get("agentId"), str) else fi["file_agent"]
        mid = msg.get("id")
        usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}

        def u(k):
            v = usage.get(k)
            return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None

        common = dict(
            schema=sch.SCHEMA, harness="claude-code", profile=fi["profile"], project=label,
            session=sid, ts=ts, sidechain=side, parent_session=sid if side else None,
            agent=hashlib.sha256(aid.encode("utf-8", "replace")).hexdigest()[:12] if aid and side else None,
            src=fi["src"], line=lineno, agent_type=agent_type)
        if t == "assistant":
            common.update(
                model=msg.get("model"),
                req=hashlib.sha256(mid.encode("utf-8", "replace")).hexdigest()[:12]
                if isinstance(mid, str) else None,
                tokens_in=u("input_tokens"), tokens_out=u("output_tokens"),
                tokens_cache_write=u("cache_creation_input_tokens"),
                tokens_cache_read=u("cache_read_input_tokens"))
        results = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_result"]
        duration = None
        tur = o.get("toolUseResult")
        if len(results) == 1 and isinstance(tur, dict):
            for k in ("durationMs", "totalDurationMs"):
                v = tur.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
                    duration = int(v)
                    break
        events = []
        for idx, b in enumerate(blocks):
            if not isinstance(b, dict):
                raise FormatFailure("unknown_block_type", None)
            bt = b.get("type")
            ev = {k: None for k in sch.EVENT_FIELDS}
            ev.update(common)
            ev["uuid"] = "%s#%d" % (o["uuid"], idx)
            if t == "assistant":
                if bt in reg.ASSISTANT_BLOCKS_SKIP:
                    continue
                if bt not in reg.ASSISTANT_BLOCKS:
                    raise FormatFailure("unknown_block_type", safe_name(bt, _NAME_OK))
                ev["kind"] = reg.ASSISTANT_BLOCKS[bt]
                if bt == "text":
                    txt = b.get("text")
                    ev["text_len"] = len(txt) if isinstance(txt, str) else 0
                else:
                    name = b.get("name")
                    f = self.n.tool_features(name if isinstance(name, str) else None, b.get("input"))
                    for k in ("tool", "normalized_cmd", "args_shape", "path_class",
                              "skill_invoked", "script_kind", "script_shape"):
                        ev[k] = f[k]
                    if f["script_truncated"]:
                        ev["script_truncated"] = True
                    self.c["scripts_extra"] += f["scripts_extra"]
                    tid = b.get("id")
                    ev["link"] = hashlib.sha256(tid.encode("utf-8", "replace")).hexdigest()[:12] \
                        if isinstance(tid, str) else None
            else:
                if bt in reg.USER_BLOCKS_SKIP:
                    continue
                if bt not in reg.USER_BLOCKS:
                    raise FormatFailure("unknown_block_type", safe_name(bt, _NAME_OK))
                ev["kind"] = reg.USER_BLOCKS[bt]
                if bt == "text":
                    txt = b.get("text")
                    ev["text_len"] = len(txt) if isinstance(txt, str) else 0
                else:
                    self.fill_result(ev, b, duration)
            events.append(ev)
        out = []
        for ev in events:
            ok = True
            for fld in sch.DERIVED_FIELDS:
                good, val = self.scrub_field(fld, ev.get(fld), fi, lineno)
                if not good:
                    ok = False
                    break
                ev[fld] = val
            if not ok:
                continue
            if ev["err_sig"] is not None:
                ev["err_sig_hash"] = hashlib.sha256(ev["err_sig"].encode("utf-8", "replace")).hexdigest()[:16]
            bad = sch.validate_event(ev)
            if bad:
                self.shape_warn(fi, lineno, bad[0])
                continue
            out.append(ev)
        return out

    def fill_result(self, ev, b, duration):
        c = b.get("content")
        if isinstance(c, str):
            text = c
        elif isinstance(c, list):
            parts = []
            for inner in c:
                if not isinstance(inner, dict):
                    raise FormatFailure("unknown_block_type", None)
                it = inner.get("type")
                if it in reg.TOOL_RESULT_INNER:
                    if isinstance(inner.get("text"), str):
                        parts.append(inner["text"])
                elif it not in reg.TOOL_RESULT_INNER_SKIP:
                    raise FormatFailure("unknown_block_type", safe_name(it, _NAME_OK))
            text = "\n".join(parts)
        else:
            text = ""
        iserr = b.get("is_error")
        ev["is_error"] = iserr if isinstance(iserr, bool) else None
        ev["duration"] = duration
        tid = b.get("tool_use_id")
        ev["link"] = hashlib.sha256(tid.encode("utf-8", "replace")).hexdigest()[:12] \
            if isinstance(tid, str) else None
        if iserr is True:
            first = text[:200].splitlines()[0].strip() if text else ""
            m = _EXIT.match(first)
            if m:
                ev["exit_code"] = int(m.group(1))
            ev["err_sig"] = self.n.error_signature(text)

    # ----------------------------------------------------------------- files
    def ingest_file(self, path, parts, profile):
        kind, _rule = reg.classify_path(parts)
        if kind == "nontranscript":
            self.c["files_skipped_nontranscript"] += 1
            return
        src = self.store.src(profile, "/".join(parts))
        self.seen.add(src)
        files = self.store.state["files"]
        ent = files.get(src)
        fi = {"profile": profile, "src": src, "allowlisted": False,
              "sidechain_path": "subagents" in parts[:-1],
              "file_agent": None, "meta_agent": lambda: None}
        try:
            if kind is None:
                self.fail_file(src, ent, profile, 0, "unknown_path_shape", None, os.stat(path).st_size)
                return
            st = os.stat(path)
            size = st.st_size
            if ent:
                with open(path, "rb") as fh:
                    head = fh.read(min(HEAD, ent["offset"]))
                if size < ent["offset"] or hashlib.sha256(head).hexdigest() != ent["head_sha256"]:
                    self.reset.append(src)
                    files.pop(src, None)
                    self.store.remove_events_of(src)
                    self.store.save_state()
                    ent = None
                elif size == ent["size"] and ent["status"] == "ok":
                    # Deliberate deviation from plan 6.2 / KH-IN-25, which skip any
                    # file whose size is unchanged: a file that FAILED last time is
                    # re-read so a fixed adapter or registry picks it up. An
                    # unchanged re-run therefore reads 0 lines only when no file
                    # is in a failed state.
                    return
            self._read_file(path, parts, fi, ent, size)
        except OSError:
            self.fail_file(src, ent, profile, 0, "unreadable", None, 0)

    def _meta_reader(self, path, parts):
        stem = parts[-1][:-len(".jsonl")]
        cache = []

        def read():
            if cache:
                return cache[0]
            val = None
            mp = os.path.join(os.path.dirname(path), stem + ".meta.json")
            try:
                if not _is_link(mp) and os.path.getsize(mp) <= 1024 * 1024:
                    with open(mp, "rb") as fh:
                        d = json.loads(fh.read())
                    if isinstance(d, dict) and isinstance(d.get("agentType"), str):
                        val = d["agentType"]
            except (OSError, ValueError):
                val = None
            cache.append(val)
            return val
        return read

    def _read_file(self, path, parts, fi, ent, size):
        src = fi["src"]
        if fi["sidechain_path"]:
            fi["meta_agent"] = self._meta_reader(path, parts)
            m = re.match(r"^agent-(.+)\.jsonl$", parts[-1])
            fi["file_agent"] = m.group(1) if m else None
        offset = ent["offset"] if ent else 0
        lineno = ent["lines"] if ent else 0
        base_lineno = lineno
        lines_out = []
        usage_out = []
        partial = 0
        try:
            with open(path, "rb") as fh:
                fh.seek(offset)
                pos = offset
                while pos < size:
                    raw = fh.readline()
                    if not raw:
                        break
                    if not raw.endswith(b"\n"):
                        partial = len(raw)
                        break
                    pos += len(raw)
                    lineno += 1
                    self.c["lines_read"] += 1
                    try:
                        o = json.loads(raw)
                    except ValueError:
                        raise FormatFailure("bad_json", None)
                    if not isinstance(o, dict):
                        raise FormatFailure("bad_json", None)
                    for ev in self.process_record(o, fi, lineno):
                        lines_out.append(json.dumps(ev, sort_keys=True, ensure_ascii=True,
                                                    separators=(",", ":")) + "\n")
                        if ev["req"] is not None:
                            usage_out.append({k: ev[k] for k in ("session", "req") + sch.USAGE_FIELDS})
                fh.seek(0)
                head = fh.read(min(HEAD, pos))
        except FormatFailure as f:
            self.fail_file(src, ent, fi["profile"], lineno, f.reason, f.name, size,
                           allowlisted=fi["allowlisted"])
            return
        new = {"profile": fi["profile"], "offset": pos, "size": max(size, pos + partial),
               "head_sha256": hashlib.sha256(head).hexdigest(), "lines": lineno,
               "partial": partial,
               "allowlisted": bool(fi["allowlisted"] or (ent and ent.get("allowlisted"))),
               "status": "ok", "failure": None}
        self.store.state["files"][src] = new
        if lineno > base_lineno:
            self.grown.append({"profile": fi["profile"], "file": src, "lines": lineno - base_lineno})
        if lines_out:
            self.usage_events.extend(usage_out)
            self.c["events_written"] += len(lines_out)
            self.store.commit_events(lines_out)

    def fail_file(self, src, ent, profile, lineno, reason, name, size, allowlisted=False):
        prev = ent or {"profile": profile, "offset": 0, "size": size, "head_sha256":
                       hashlib.sha256(b"").hexdigest(), "lines": 0, "partial": 0,
                       "allowlisted": False}
        prev = dict(prev)
        prev["status"] = "failed"
        prev["failure"] = {"line": lineno, "reason": reason}
        prev["allowlisted"] = bool(prev.get("allowlisted") or allowlisted)
        self.store.state["files"][src] = prev
        self.failures.append({"profile": profile, "file": src, "line": lineno,
                              "reason": reason, "name": name})
        what = REASON_TEXT.get(reason, reason)
        shown = ""
        if name is not None:
            shown = " '%s'" % name
        elif reason in ("unknown_record_type", "unknown_block_type", "unsupported_version"):
            shown = " <unprintable>"
        self.warn("[harvest] FORMAT %s:%s line %d: %s%s" % (profile, src, lineno, what, shown))

    # ----------------------------------------------------------------- walk
    def walk_profile(self, root):
        norm = nrm.norm_path(str(root), self.fold)
        label = self.store.profile_label(norm)
        projects = os.path.join(str(root), "projects")
        count = 0
        if os.path.isdir(projects) and not _is_link(projects):
            real_root = os.path.realpath(projects)
            for dp, dn, fn in os.walk(projects, followlinks=False):
                keep = []
                for d in sorted(dn):
                    if _is_link(os.path.join(dp, d)):
                        self.c["files_skipped_symlink"] += 1
                    else:
                        keep.append(d)
                dn[:] = keep
                for f in sorted(fn):
                    if not f.endswith(".jsonl"):
                        continue
                    p = os.path.join(dp, f)
                    if _is_link(p) or not _under(os.path.realpath(p), real_root):
                        self.c["files_skipped_symlink"] += 1
                        continue
                    rel = os.path.relpath(p, projects).replace(os.sep, "/").split("/")
                    count += 1
                    self.c["files_scanned"] += 1
                    self.ingest_file(p, tuple(rel), label)
        self.profiles.append({"label": label, "files": count})

    def locate(self, root, wanted):
        norm = nrm.norm_path(str(root), self.fold)
        label = self.store.profile_label(norm)
        projects = os.path.join(str(root), "projects")
        for dp, dn, fn in os.walk(projects, followlinks=False):
            for f in fn:
                p = os.path.join(dp, f)
                rel = os.path.relpath(p, projects).replace(os.sep, "/")
                if self.store.src(label, rel) == wanted:
                    return p
        return None

    # --------------------------------------------------------------- report
    def report(self):
        files = self.store.state["files"]
        seen = self.seen
        allow_ents = [e for s, e in files.items() if s in seen and e.get("allowlisted")]
        ingested = [e for e in allow_ents if e["status"] == "ok"
                    and e["offset"] + e.get("partial", 0) == e["size"]]
        failed = [s for s, e in files.items() if s in seen and e["status"] == "failed"]
        usage = sch.request_usage(self.usage_events)
        tok = [sum(v[i] for v in usage.values()) for i in range(4)]
        return {
            "schema": sch.SCHEMA,
            "run_started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.t0)),
            "run_started_epoch": int(self.t0),
            "duration_s": round(time.time() - self.t0, 2),
            "redactor": {"selftest": "ok", "tier1": "active" if self.denylist else "inert",
                         "tier1_entries": len(self.denylist)},
            "profiles": self.profiles,
            "files_scanned": self.c["files_scanned"],
            "files_allowlisted": len(allow_ents),
            "files_ingested": len(ingested),
            "files_failed": len(failed),
            "files_skipped_nontranscript": self.c["files_skipped_nontranscript"],
            "files_skipped_symlink": self.c["files_skipped_symlink"],
            "files_missing": len([s for s in files if s not in seen]),
            "files_reset": self.reset,
            "files_grown": self.grown,
            "lines_read": self.c["lines_read"],
            "events_written": self.c["events_written"],
            "records_outside_allowlist": self.c["records_outside_allowlist"],
            "records_skipped_by_type": self.skipped_types,
            "versions_seen": self.versions,
            "shape_rejects": self.shape_rejects,
            "scripts_extra": self.c["scripts_extra"],
            "withheld": {"tier1": self.w_tier1, "tier2_unmaskable": self.w_tier2},
            "masked": self.masked,
            "tokens": {"in": tok[0], "out": tok[1], "cache_write": tok[2], "cache_read": tok[3]},
            "failures": self.failures,
        }


def build_parser():
    ap = argparse.ArgumentParser(description="Ingest Claude Code transcripts into the harvest store.")
    ap.add_argument("--profile-root", action="append", default=[])
    ap.add_argument("--allow", action="append", default=[])
    ap.add_argument("--repo-root")
    ap.add_argument("--store")
    ap.add_argument("--denylist")
    ap.add_argument("--home", action="append", default=[])
    ap.add_argument("--scratch", action="append", default=[])
    ap.add_argument("--identity", action="append", default=[])
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("--locate")
    return ap


def parse_allow(items, parser):
    out = []
    for i, item in enumerate(items, start=1):
        path, label = item, "allow%d" % i
        if "=" in item:
            p, _, lab = item.rpartition("=")
            path, label = p, lab
        if not LABEL.match(label) or not path:
            parser.error("allowlist label must match ^[a-z][a-z0-9-]{0,31}$")
        out.append((path, label))
    return out


def main(argv=None):
    ap = build_parser()
    a = ap.parse_args(argv)
    fold = nrm.DEFAULT_FOLD
    script_root = Path(__file__).resolve().parents[3]
    repo_root = Path(a.repo_root) if a.repo_root else resolve_repo_root(script_root)
    store_dir = Path(a.store) if a.store else repo_root / ".claude" / "harvest"
    if not a.store and not a.locate and not store_ignored(repo_root):
        # Run from an unmerged worktree, the default store resolves into the main
        # checkout, whose .gitignore may not yet ignore it: the store and its salt
        # would sit as untracked files one `git add -A` away from a commit.
        print("[harvest] refusing the default store: <repo>/.gitignore has no "
              "'.claude/harvest/' rule; merge it first or pass --store", file=sys.stderr)
        return 2
    denylist_path = Path(a.denylist) if a.denylist else repo_root / "redaction" / "denylist.txt"
    home = Path.home()
    roots = [Path(p) for p in a.profile_root] if a.profile_root else default_profile_roots(home)
    allow = parse_allow(a.allow, ap) if a.allow else default_allowlist(repo_root)

    if a.locate:
        if not (store_dir / sto.SALT).exists():
            print("[harvest] no store to locate in", file=sys.stderr)
            return 2
        s = sto.Store(store_dir)
        s._read_salt()
        run = Run(a, s, None, allow, [], fold)
        for r in roots:
            p = run.locate(r, a.locate)
            if p:
                print(p)
                return 0
        return 2

    failures = scr.gate()
    if failures:
        print("[harvest] redactor selftest failed (%d)" % len(failures), file=sys.stderr)
        return 3

    def warn(m):
        print(m, file=sys.stderr)

    denylist = scr.load_denylist(denylist_path, warn)
    store = sto.Store(store_dir)
    try:
        store.open(warn)
        try:
            if a.rebuild:
                store.rebuild()
            store.load_state()
            store.recover()
            repo_roots = [repo_root] if a.repo_root else sorted({str(repo_root), str(script_root)})
            repos, scratch, homes = nrm.default_anchors(
                extra_home=a.home, extra_scratch=a.scratch, repo_roots=repo_roots)
            ident = nrm.default_identities(roots, list(a.identity) + [Path(h).name for h in a.home])
            n = nrm.Normaliser(repo_roots=repos, scratch=scratch, home=homes,
                               profile_roots=[str(r) for r in roots], identities=ident, warn=warn)
            run = Run(a, store, n, allow, denylist, fold)
            seen_roots = set()
            for r in roots:
                key = nrm.norm_path(str(r), fold)
                if key in seen_roots:
                    continue
                seen_roots.add(key)
                run.walk_profile(r)
            store.save_state()
            rep = run.report()
            text = json.dumps(rep, sort_keys=True, indent=1) + "\n"
            sto.atomic_write_text(store.p(sto.LAST_RUN), text)
            sys.stdout.write(text)
            return 1 if rep["files_failed"] else 0
        finally:
            store.close()
    except sto.StoreError as e:
        print(str(e), file=sys.stderr)
        return e.code


if __name__ == "__main__":
    sys.exit(main())
