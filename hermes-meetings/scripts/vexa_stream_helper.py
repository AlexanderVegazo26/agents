#!/usr/bin/env python3
"""vexa_stream_helper — print live transcript events from Vexa's Redis stream.

Runs INSIDE the vexa-lite container (its Redis is not published to the host), reading
the collector's live transcript stream `tc:meeting:{id}` — the same feed Vexa's own
agent control plane subscribes to. Every entry is a transcription payload with the
segments it produced and a `completed` flag:

    {"type": "transcription", "meeting_id": "...", "segments": [
        {"speaker": "...", "text": "hola me escuchas", "start": ..., "end": ...,
         "completed": false, "language": "es", "segment_id": "ch-1:1:..."}]}

`completed: false` is a partial (the words are still being finalised); `true` is the
final text. That is the end-of-utterance signal — the same thing the join-meeting
skill calls VAD gap buffering, except Vexa already computes it for us.

Output: one JSON object per line on stdout, so the host can consume it like a stream.

Usage (inside the container):
    python3 vexa_stream_helper.py <meeting-id> [redis-host:port]
"""
from __future__ import annotations

import json
import socket
import sys


class Resp:
    """A minimal RESP reader — just enough for XREAD."""

    def __init__(self, host: str, port: int, timeout: float = 10.0):
        self.sock = socket.create_connection((host, port), timeout)
        self.buf = b""

    def _fill(self) -> None:
        chunk = self.sock.recv(65536)
        if not chunk:
            raise ConnectionError("redis closed the connection")
        self.buf += chunk

    def _read_line(self) -> bytes:
        while b"\r\n" not in self.buf:
            self._fill()
        line, self.buf = self.buf.split(b"\r\n", 1)
        return line

    def _read_exact(self, n: int) -> bytes:
        while len(self.buf) < n:
            self._fill()
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def read(self):
        line = self._read_line()
        kind, rest = line[:1], line[1:]
        if kind == b"+":
            return rest.decode()
        if kind == b"-":
            raise RuntimeError(rest.decode())
        if kind == b":":
            return int(rest)
        if kind == b"$":
            n = int(rest)
            if n == -1:
                return None
            data = self._read_exact(n + 2)[:-2]
            return data.decode("utf-8", "replace")
        if kind == b"*":
            n = int(rest)
            if n == -1:
                return None
            return [self.read() for _ in range(n)]
        raise RuntimeError(f"unexpected RESP byte {kind!r}")

    def command(self, *args) -> None:
        out = b"*%d\r\n" % len(args)
        for a in args:
            b = str(a).encode()
            out += b"$%d\r\n%s\r\n" % (len(b), b)
        self.sock.sendall(out)

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: vexa_stream_helper.py <meeting-id> [host:port]", file=sys.stderr)
        return 2
    meeting_id = sys.argv[1]
    host, port = ("127.0.0.1", 6379)
    if len(sys.argv) > 2:
        h, _, p = sys.argv[2].partition(":")
        host, port = h, int(p or 6379)

    # The stream is keyed by the MEETING ROW id, not the native meeting id.
    key = f"tc:meeting:{meeting_id}"
    r = Resp(host, port, timeout=30)
    # Start from the live tail: only events from now on. Pass "0-0" to replay.
    start = sys.argv[3] if len(sys.argv) > 3 else "$"
    cursor = start
    if start == "$":
        r.command("XREVRANGE", key, "+", "-", "COUNT", "1")
        last = r.read()
        try:
            if last and isinstance(last, list) and last[0] and isinstance(last[0][1], list) and last[0][1]:
                cursor = last[0][1][0][0]
        except (IndexError, TypeError):
            cursor = "$"

    print(json.dumps({"type": "ready", "key": key}), flush=True)
    while True:
        try:
            r.command("XREAD", "BLOCK", "5000", "COUNT", "10", "STREAMS", key, cursor)
            reply = r.read()
        except (ConnectionError, OSError) as e:
            print(json.dumps({"type": "error", "error": str(e)}), flush=True)
            return 1
        if not reply:
            continue
        for _stream, entries in reply:
            for entry_id, fields in entries:
                cursor = entry_id
                payload = None
                for i in range(0, len(fields) - 1, 2):
                    if fields[i] == "payload":
                        payload = fields[i + 1]
                if not payload:
                    continue
                try:
                    data = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                data["_stream_id"] = entry_id
                print(json.dumps(data), flush=True)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(0)
