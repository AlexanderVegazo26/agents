"""The redaction wrapper around sdlc-suite/tools/redact.py (read-only import).

Tier 1 (the literal denylist) WITHHOLDS: a record whose raw source text hits an
entry yields no events, and the entry is counted by index only, never by value.
Tier 2 (the compiled classes) MASKS each match with <redacted:CLASS>, and the
masked text must then come back `published` from redact.redact() or the field is
withheld (KH-RD-02). redact.py itself is not modified.
"""

import contextlib
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import redact  # noqa: E402


def gate():
    """redact.selftest(): a list of failures, empty when the redactor works."""
    return redact.selftest()


def load_denylist(path, warn):
    """[] (and a warning without any path) when the file is absent or unreadable.
    redact.load_denylist prints the full path, which carries the home directory, so
    its stderr is captured and discarded."""
    if path is None or not Path(path).exists():
        warn("[harvest] tier-1 denylist absent; tier 1 INERT for this run")
        return []
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        entries = redact.load_denylist(path=Path(path))
    if buf.getvalue():
        warn("[harvest] tier-1 denylist unreadable; tier 1 INERT")
        return []
    return entries


def tier1_hit(raw_texts, denylist):
    """1-based index of the first denylist entry found (case-insensitive) in any of
    `raw_texts`, or None. The value is never returned."""
    if not denylist:
        return None
    lowered = [t.lower() for t in raw_texts if isinstance(t, str)]
    for i, entry in enumerate(denylist, start=1):
        e = entry.strip().lower()
        if e and any(e in t for t in lowered):
            return i
    return None


def raw_strings_of_block(block):
    """The raw source strings tier 1 scans for one content block."""
    if not isinstance(block, dict):
        return []
    if block.get("type") == "tool_use":
        try:
            return [json.dumps(block.get("input"), ensure_ascii=False)]
        except (TypeError, ValueError):
            return []
    if block.get("type") == "tool_result":
        c = block.get("content")
        if isinstance(c, str):
            return [c]
        if isinstance(c, list):
            return [i.get("text") for i in c if isinstance(i, dict) and isinstance(i.get("text"), str)]
    return []


def scrub(value, field, denylist):
    """-> (value | None, masked, withheld). `masked` maps class -> count. `withheld`
    is None, or the reason name ('denylist entry #i' or a tier-2 class) when the
    value could not be made publishable; the value is then None."""
    masked = {}
    if value is None:
        return None, masked, None
    v = str(value)
    for name, pattern in redact.CLASSES.items():
        v, n = pattern.subn("<redacted:%s>" % name, v)
        if n:
            masked[name] = masked.get(name, 0) + n
    verdict = redact.redact(v, denylist, field)
    if verdict.outcome != "published":
        return None, masked, verdict.reasons[0].name if verdict.reasons else "unknown"
    return v, masked, None
