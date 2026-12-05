#!/usr/bin/env python3
"""vexa_stream — the live transcript, as an event stream instead of a poll.

Vexa publishes every transcription event to a Redis stream inside its container
(`tc:meeting:{id}`). The helper inside the container reads that stream and prints
one JSON object per line; this module consumes those lines and hands the CALLER the
utterances as they are finalized.

Why it matters: polling the transcript API meant waiting for the next poll (5s) and
then for the utterance to be "closed" (1.5s) before the model was even asked. The
stream delivers the moment Vexa finalizes a segment, and the payload says whether it
is final (`completed: true`) or still partial — which is exactly the end-of-utterance
signal, computed by the transcriber rather than guessed from a timer.

  with vexa_stream.LiveTranscript(24) as live:   # the MEETING ROW id, not the native id
      for utterance in live:
          print(utterance["speaker"], utterance["text"])
"""
from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
from pathlib import Path

HELPER = Path(__file__).resolve().parent / "vexa_stream_helper.py"
CONTAINER = "vexa-lite"


class LiveTranscript:
    """Yields finalized utterances from the live transcript stream."""

    def __init__(self, meeting_id: str | int, container: str = CONTAINER, redis: str = "127.0.0.1:6379",
                 start: str = "$"):
        self.meeting_id = meeting_id
        self.container = container
        self.redis = redis
        self.start = start   # "$" = live tail, "0-0" = replay
        self._proc: subprocess.Popen | None = None
        self._queue: list[dict] = []
        self._lock = threading.Lock()
        self._utterances: "queue.Queue[dict]" = queue.Queue()
        self._ready = threading.Event()
        self._error: str | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._last_seen = 0.0   # wall-clock arrival of the newest segment, partial or final

    @property
    def last_seen(self) -> float:
        """When the newest segment (partial OR final) arrived. Unlike segments(), reading
        this consumes nothing, so the agent can ask "is anyone still talking?" without
        stealing segments from the utterance pump."""
        return self._last_seen

    # ── the container side ────────────────────────────────────────────────
    def _spawn(self) -> None:
        script = HELPER.read_text()
        self._proc = subprocess.Popen(
            ["docker", "exec", "-i", self.container, "python3", "-", str(self.meeting_id), self.redis, self.start],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1,
        )
        assert self._proc.stdin and self._proc.stdout
        self._proc.stdin.write(script)
        self._proc.stdin.close()

        def pump():
            try:
                for line in self._proc.stdout:  # type: ignore[union-attr]
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if event.get("type") == "ready":
                        self._ready.set()
                        continue
                    if event.get("type") == "error":
                        self._error = event.get("error")
                        self._ready.set()
                        continue
                    for seg in event.get("segments") or []:
                        with self._lock:
                            self._queue.append(seg)
                            self._last_seen = time.time()
            except Exception as exc:  # the stream died; the caller falls back to polling
                self._error = str(exc)
            finally:
                self._ready.set()

        self._thread = threading.Thread(target=pump, daemon=True)
        self._thread.start()

    def __enter__(self) -> "LiveTranscript":
        self._spawn()
        self._ready.wait(timeout=20)
        self._pump = threading.Thread(target=self.pump_utterances, daemon=True)
        self._pump.start()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self._stop.set()
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()

    @property
    def error(self) -> str | None:
        return self._error

    # ── the consumer side ─────────────────────────────────────────────────
    def pump_utterances(self, gap: float = 1.5) -> None:
        """Background task: merge the stream's segments into utterances and queue them.

        A segment is only counted once Vexa marks it `completed` — the transcriber's own
        end-of-utterance signal, which is better than a silence timer.
        """
        current: dict | None = None
        for seg in self.segments():
            if not seg.get("completed"):
                continue
            speaker = seg.get("speaker") or "someone"
            text = (seg.get("text") or "").strip()
            if not text:
                continue
            start = float(seg.get("start") or 0.0)
            end = float(seg.get("end") or start)
            if current and current["speaker"] == speaker and 0 <= start - current["end"] <= gap:
                current["text"] = f"{current['text']} {text}".strip()
                current["end"] = max(current["end"], end)
                continue
            if current:
                self._utterances.put(current)
            current = {"speaker": speaker, "text": text, "start": start, "end": end}
        if current:
            self._utterances.put(current)

    def get(self, timeout: float = 5.0):
        """The next finalized utterance, or None if nothing arrived in time."""
        try:
            return self._utterances.get(timeout=timeout)
        except queue.Empty:
            return None

    def segments(self, timeout: float = 1.0):
        """Yield raw segments (final ones first-class) as they arrive."""
        while not self._stop.is_set():
            with self._lock:
                batch, self._queue = self._queue, []
            for seg in batch:
                yield seg
            if not batch:
                time.sleep(0.05 if timeout <= 0.05 else min(timeout, 0.5))

    def utterances(self, gap: float = 1.5):
        """Yield finalized UTTERANCES: consecutive segments from one speaker,
        less than `gap` seconds apart, merged into one (VAD gap buffering)."""
        current: dict | None = None
        for seg in self.segments():
            if not seg.get("completed"):
                continue  # partial: the words are still settling
            speaker = seg.get("speaker") or "someone"
            text = (seg.get("text") or "").strip()
            if not text:
                continue
            start = float(seg.get("start") or 0.0)
            end = float(seg.get("end") or start)
            if current and current["speaker"] == speaker and 0 <= start - current["end"] <= gap:
                current["text"] = f"{current['text']} {text}".strip()
                current["end"] = max(current["end"], end)
                continue
            if current:
                yield current
            current = {"speaker": speaker, "text": text, "start": start, "end": end}
        if current:
            yield current


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("usage: vexa_stream.py <meeting-id> [--seconds N]", file=sys.stderr)
        raise SystemExit(2)
    seconds = 60
    if "--seconds" in sys.argv:
        seconds = int(sys.argv[sys.argv.index("--seconds") + 1])
    deadline = time.time() + seconds
    with LiveTranscript(sys.argv[1]) as live:
        for u in live.utterances():
            print(f"[{time.strftime('%H:%M:%S')}] {u['speaker']}: {u['text']}", flush=True)
            if time.time() > deadline:
                break
