"""The harvest store: salt, pseudonyms, lock, state file and LF-only atomic writes.

Every path is `store / <constant name>`. No path ever comes from transcript data,
and pseudonyms (HMAC outputs) are never used as file names. All files are written
with LF line endings. The lock never calls os.kill, which terminates the process
on Windows.
"""

import hashlib
import hmac
import json
import os
import time
from pathlib import Path

STATE_SCHEMA = 1
EVENTS = "events.jsonl"
STATE = "state.json"
LAST_RUN = "last-run.json"
SALT = "salt"
LOCK = "ingest.lock"
STALE_LOCK_SECONDS = 6 * 3600


def atomic_write_text(path, text):
    tmp = str(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def append_text(path, text):
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())


class StoreError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Store:
    def __init__(self, directory):
        self.dir = Path(directory)
        self.salt = None
        self.state = None
        self._locked = False

    def p(self, name):
        return self.dir / name

    # ------------------------------------------------------------ lifecycle
    def open(self, warn):
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock(warn)
        self._read_salt()

    def close(self):
        if self._locked:
            try:
                os.unlink(self.p(LOCK))
            except OSError:
                pass
            self._locked = False

    def _lock(self, warn):
        path = self.p(LOCK)
        body = "%d %s\n" % (os.getpid(), time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        for attempt in (0, 1):
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    age = time.time() - os.stat(path).st_mtime
                except OSError:
                    continue
                if age > STALE_LOCK_SECONDS and attempt == 0:
                    warn("[harvest] stale lock older than 6h taken over")
                    try:
                        os.unlink(path)
                    except OSError:
                        pass
                    continue
                raise StoreError(2, "[harvest] another ingest holds the store lock")
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(body)
            self._locked = True
            return
        raise StoreError(2, "[harvest] could not take the store lock")

    def _read_salt(self):
        path = self.p(SALT)
        if path.exists():
            s = path.read_text(encoding="utf-8").strip()
            if len(s) != 64 or any(c not in "0123456789abcdef" for c in s):
                raise StoreError(2, "[harvest] salt file is malformed")
            self.salt = bytes.fromhex(s)
        else:
            self.salt = os.urandom(32)
            atomic_write_text(path, self.salt.hex() + "\n")

    # ------------------------------------------------------------ pseudonyms
    def hmac_hex(self, text, n):
        return hmac.new(self.salt, text.encode("utf-8", "replace"), hashlib.sha256).hexdigest()[:n]

    def profile_label(self, norm_root):
        return "p" + self.hmac_hex(norm_root, 8)

    def src(self, profile_label, relpath_posix):
        return "f" + self.hmac_hex(profile_label + "/" + relpath_posix, 12)

    # ---------------------------------------------------------------- state
    def rebuild(self):
        """Delete events, state, report and clusters; the salt is kept."""
        for name in os.listdir(self.dir):
            if name in (EVENTS, STATE, LAST_RUN) or name.startswith("clusters"):
                os.unlink(self.p(name))

    def load_state(self):
        path = self.p(STATE)
        if not path.exists():
            self.state = {"schema": STATE_SCHEMA, "events_size": 0, "files": {}}
            return
        try:
            st = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            raise StoreError(2, "[harvest] state.json is not valid JSON; rerun with --rebuild")
        if not isinstance(st, dict) or st.get("schema") != STATE_SCHEMA:
            raise StoreError(2, "[harvest] store schema %s != %d; rerun with --rebuild"
                             % (st.get("schema") if isinstance(st, dict) else "?", STATE_SCHEMA))
        self.state = st

    def save_state(self):
        atomic_write_text(self.p(STATE), json.dumps(self.state, sort_keys=True,
                                                    separators=(",", ":")) + "\n")

    def recover(self):
        """Crash recovery: events longer than the committed size is truncated; shorter
        is an integrity error (exit 4)."""
        ev = self.p(EVENTS)
        size = ev.stat().st_size if ev.exists() else 0
        want = self.state["events_size"]
        if size > want:
            with open(ev, "r+b") as fh:
                fh.truncate(want)
        elif size < want:
            raise StoreError(4, "[harvest] events.jsonl is shorter than the committed size; "
                                "rerun with --rebuild")

    def commit_events(self, lines):
        """Append event lines, fsync, then atomically record the new committed size."""
        if lines:
            append_text(self.p(EVENTS), "".join(lines))
            self.state["events_size"] = self.p(EVENTS).stat().st_size
        self.save_state()

    def remove_events_of(self, src):
        """Atomically rewrite events.jsonl without the events of one source file."""
        ev = self.p(EVENTS)
        if not ev.exists():
            return 0
        needle = '"src":"%s"' % src
        kept, dropped = [], 0
        with open(ev, "r", encoding="utf-8", newline="\n") as fh:
            for line in fh:
                if needle in line:
                    dropped += 1
                else:
                    kept.append(line)
        atomic_write_text(ev, "".join(kept))
        self.state["events_size"] = ev.stat().st_size
        return dropped
