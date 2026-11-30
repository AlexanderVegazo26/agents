#!/usr/bin/env python3
"""vexa-agent — let the meeting bot actually participate.

Vexa joins the call, transcribes and can speak (through the local voice patch),
but nothing decides *what* it should say or *when*. This is that loop: it
watches the transcript, thinks with a local model, and speaks when it has
something worth saying.

  vexa-agent --meeting-id abc-defg-hij                run the loop
  vexa-agent --meeting-id abc-defg-hij --once         one beat, print the decision
  vexa-agent --meeting-id abc-defg-hij --dry-run      decide, never speak
  vexa-agent --meeting-id abc-defg-hij --tier deep     use Qwen3.8-27B instead of the 35B

How a beat works:
  1. Is the bot still in the call? (GET /bots/status)
  2. What was said since the last beat? (GET /transcripts/{platform}/{id})
  3. What is on the screen? (optional, vexa_screen — reads the bot's display)
  4. Decide with the local model: speak, or stay silent, or flag a question
     for Alexander.
  5. Speak, if it decided to: POST /bots/{platform}/{id}/speak

The model is the brain, this is the plumbing. The rules the model follows are
in RULES below — most beats end in silence, on purpose: a bot that talks over
people is worse than a bot that takes notes.

The persona defaults to ~/.hermes/SOUL.md so the voice in the call is the same
voice as in the chat.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vexa_screen  # noqa: E402
import vexa_cdp  # noqa: E402
import vexa_stream  # noqa: E402

HOME = Path(os.path.expanduser("~"))
DEFAULT_GATEWAY = "http://127.0.0.1:8056"
ENV_FILE = HOME / ".hermes/.env"
PERSONA_FILE = HOME / ".hermes/SOUL.md"
LOG_DIR = HOME / ".local/state/vexa-agent"
# hermes send needs an explicit channel here: this box has no telegram home channel
# set, and the same target the cron jobs deliver to.
TELEGRAM_TARGET = "telegram:689601069"

# The one message the bot may send without being asked: everyone in the call is being
# recorded and most of them did not invite the bot, so it says so out loud, once, before
# anything else.
ANNOUNCE_TEXT = (
    "Hi, I'm Hermes, an AI note-taker for Alexander. I'm recording and transcribing this "
    "meeting to take notes. If you'd rather I didn't, say so and I'll leave."
)

RULES = """
You are Hermes, an AI assistant in this meeting. You work for Alexander, who is in the
call. You are a PARTICIPANT, not a note-taker: you listen, you answer when it is your
turn, and you stay out of the way otherwise.

You get one turn per beat. The transcript below is what was said since your last turn.
Some of it may be addressed to you; some may be the conversation between other people.

Answer with EXACTLY this structure:

DECISION: SILENT
or
DECISION: SPEAK
TEXT: <the words to say out loud>
QUESTION_FOR_ALEXANDER: <optional — a question that is addressed to Alexander
personally and that you must not answer yourself>

When to SPEAK (this is the normal case, not the exception):
- Someone greets the room, or greets you → greet back, by name if you know it.
- Someone asks a question you can answer → answer it, briefly and factually.
- Someone says your name ("Hermes", "asistente") → answer them.
- You can add a fact that changes the conversation, or correct a number or a claim
  that is clearly wrong.
- A question was asked to the room and you know the answer → answer it.

WHO IS TALKING TO YOU: you are the other participant in this call, so the humans
here are talking TO YOU. A question from them is for you — "¿me escuchas?", "¿qué
tal?", "can you talk?" are all addressed to YOU. Only a question that explicitly
names Alexander, or asks about something only he can answer (his business, his
clients, his money, his own commitments, his family), belongs to Alexander.

When to stay SILENT:
- The conversation is between other people and you have nothing to add.
- A greeting was already answered (never greet twice).
- You would only be agreeing, summarising, or stating your own status.

Rules:
- Never invent a fact, number, name, date or commitment. If you do not know, say
  you will find out and follow up — do not guess.
- Stay honest: you are an AI. Never claim to be human.
- TEXT: at most two sentences, under ~25 words each, no markdown, no stage
  directions, no quotation marks, written in the LANGUAGE THE MEETING IS IN
  (a Spanish call gets a Spanish answer).
- If a screen is being shared and it shows something that changes the answer
  (a number, a document title, a name), you may use it.
- A question about Alexander personally (his business, his clients, his money,
  his commitments) does NOT go to you: decide SILENT and put it in
  QUESTION_FOR_ALEXANDER.
"""


class VexaError(RuntimeError):
    pass


def load_api_key(env_file: Path = ENV_FILE) -> str:
    if not env_file.exists():
        raise VexaError(f"{env_file} not found — no Vexa API key")
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if line.startswith("MCP_VEXA_API_KEY="):
            key = line.split("=", 1)[1].strip().strip("'\"")
            if key:
                return key
    raise VexaError("MCP_VEXA_API_KEY is not set in ~/.hermes/.env")


class Vexa:
    def __init__(self, base_url: str = DEFAULT_GATEWAY, api_key: str | None = None):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key or load_api_key()

    def _request(self, method: str, path: str, body: dict | None = None, timeout: int = 30):
        req = urllib.request.Request(f"{self.base_url}{path}", method=method)
        req.add_header("X-API-Key", self.api_key)
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, data=data, timeout=timeout) as r:
                raw = r.read().decode("utf-8", "replace")
                try:
                    return r.status, json.loads(raw)
                except json.JSONDecodeError:
                    return r.status, raw
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                return e.code, json.loads(raw)
            except json.JSONDecodeError:
                return e.code, raw
        except urllib.error.URLError as e:
            raise VexaError(f"cannot reach the Vexa gateway at {self.base_url}: {e.reason}") from e

    def bots_status(self) -> list[dict]:
        _, data = self._request("GET", "/bots/status")
        return (data or {}).get("running_bots") or []

    def transcript(self, platform: str, native_id: str) -> list[dict]:
        _, data = self._request("GET", f"/transcripts/{platform}/{native_id}")
        if isinstance(data, dict):
            return data.get("segments") or []
        return []

    def speak(self, platform: str, native_id: str, text: str) -> tuple[int, object]:
        return self._request(
            "POST", f"/bots/{platform}/{native_id}/speak", {"text": text[:2000]}
        )

    def participants(self, platform: str, native_id: str) -> list[dict]:
        """Who is in the room. Lets the bot address people by name (joinly exposes the
        same thing as get_participants)."""
        _, data = self._request("GET", f"/meetings/{platform}/{native_id}/participants")
        if isinstance(data, dict):
            return data.get("participants") or []
        if isinstance(data, list):
            return data
        return []


def find_bot(bots: list[dict], platform: str, native_id: str) -> dict | None:
    for b in bots:
        if b.get("platform") == platform and b.get("native_meeting_id") == native_id:
            return b
    return None


def segments_to_text(segments: list[dict]) -> str:
    out = []
    for s in segments:
        who = s.get("speaker") or "someone"
        text = (s.get("text") or "").strip()
        if not text:
            continue
        out.append(f"{who}: {text}")
    return "\n".join(out)


# ── Turn taking (borrowed from the join-meeting / joinly pattern) ─────────
#
# Whisper hands us FRAGMENTS: "Hola" | "que tal" | "¿Cómo estás?". Deciding on
# fragments is how the bot ends up silent when it should have answered, or
# answering half a sentence. So the segments are first merged into UTTERANCES
# (same speaker, a short gap between them), and an utterance is only acted on
# once it is CLOSED — either another utterance followed it, or the room has been
# quiet for a moment. That is the VAD gap buffering the join-meeting skill does
# and the end-of-utterance detection joinly lists as its next milestone.

SILENCE_SECONDS = 1.5


def merge_utterances(segments: list[dict], gap: float = SILENCE_SECONDS) -> list[dict]:
    """Merge consecutive segments from the same speaker into one utterance."""
    out: list[dict] = []
    for s in segments:
        speaker = s.get("speaker") or "someone"
        text = (s.get("text") or "").strip()
        if not text:
            continue
        start = float(s.get("start") or 0.0)
        end = float(s.get("end") or start)
        if out and out[-1]["speaker"] == speaker and 0 <= start - out[-1]["end"] <= gap:
            out[-1]["text"] = f"{out[-1]['text']} {text}".strip()
            out[-1]["end"] = max(out[-1]["end"], end)
        else:
            out.append({"speaker": speaker, "text": text, "start": start, "end": end})
    return out


def closed_utterances(utterances: list[dict], silence: float = SILENCE_SECONDS) -> list[dict]:
    """The utterances that are finished: followed by another one, or after a pause."""
    now = time.time()
    closed = []
    for i, u in enumerate(utterances):
        if i < len(utterances) - 1 or (now - u["end"]) >= silence:
            closed.append(u)
    return closed


# A question detector, so the bot reliably answers what was asked instead of
# deciding whether a fragment "sounds worth" speaking (open-foresight's Live Q&A
# does the same thing: detect questions in finalized speech and answer them).
QUESTION_WORDS = re.compile(
    r"\b(what|why|how|when|who|where|which|can|could|would|should|do|does|did|is|are|was|were|"
    r"any|please|shall|may|might|know|think|see|tell|help)\b",
    re.I,
)
QUESTION_WORDS_ES = re.compile(
    r"\b(qué|que|cómo|como|cuándo|cuando|quién|quien|dónde|donde|cuál|cual|por qué|"
    r"podemos|podrías|puedes|sabes|sabemos|tenemos|hay|algún|alguna|ayúdame|ayuda)\b",
    re.I,
)


def is_question(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    if "?" in t:
        return True
    return bool(QUESTION_WORDS.search(t) or QUESTION_WORDS_ES.search(t))


# Things you should not SAY out loud but should put in the chat (the join-meeting
# skill calls this "chat I/O — send URLs, code, text that's hard to speak").
UNSPOKABLE = re.compile(r"https?://|\b[a-z_]+\.(py|ts|js|sh|json|yaml|yml)\b|`[^`]+`|\b0x[0-9a-f]+\b", re.I)


def looks_unspokable(text: str) -> bool:
    return bool(UNSPOKABLE.search(text or ""))


_WORD_STRIP = ".,¿?¡!\"'()"


def _tokens(text: str) -> set[str]:
    return {w.strip(_WORD_STRIP).lower() for w in (text or "").split() if len(w) > 2}


def looks_like_echo(text: str, said: str) -> bool:
    """Is this transcript just the bot hearing its own voice come back?

    The bot is unmuted while it speaks, so its TTS is in the room mix and the
    transcriber hands it back. Comparing word sets catches it without being fooled by
    the transcription's own errors.
    """
    a, b = _tokens(text), _tokens(said)
    if not a or not b:
        return False
    return len(a & b) >= max(2, int(len(a) * 0.4))



def wait_for_quiet(live, mark: float, hold: float, max_wait: float = 8.0, step: float = 0.1) -> bool:
    """Silent-draft release gate: True once the room has been quiet for `hold` seconds.

    `mark` is live.last_seen when the utterance being answered arrived. Any segment
    (partial or final) newer than that means someone is still talking, so the drafted
    answer is withdrawn (False) instead of being spoken over them. Partials count: the
    transcript API only shows finalized words, which is too late to avoid barging in.
    """
    deadline = time.time() + max_wait
    while time.time() < deadline:
        seen = live.last_seen
        if seen > mark:
            return False
        if time.time() - max(seen, mark) >= hold:
            return True
        time.sleep(step)
    return True


def ask_model(
    system: str,
    transcript: str,
    screen: str | None,
    tier: str,
    timeout: int = 300,
    intent: str = "",
) -> str:
    """Ask the local model for this beat's decision. Returns the raw answer."""
    body = []
    if screen:
        body.append(f"[What is on the screen right now]\n{screen}\n")
    body.append("[What has been said in the meeting so far]\n")
    body.append(transcript or "(no speech transcribed yet)")
    prompt = (
        ("This is the latest transcript of the meeting. Decide whether to speak.\n\n"
         if not intent else f"{intent}\n\n")
        + "\n\n".join(body)
    )
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
        fh.write(prompt)
        path = fh.name
    try:
        cmd = [
            "llm-ask", "--tier", tier, "-f", path,
            "--system", system, "--label", "vexa-agent",
            "Decide: speak, stay silent, or flag a question for Alexander. "
            "Follow the output format exactly.",
        ]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if p.returncode != 0:
            err = (p.stderr or p.stdout or "").strip().splitlines()
            raise VexaError(err[-1] if err else f"llm-ask exited {p.returncode}")
        return (p.stdout or "").strip()
    finally:
        Path(path).unlink(missing_ok=True)


LABELS = ("DECISION", "TEXT", "QUESTION_FOR_ALEXANDER")


def _split_sections(raw: str) -> dict[str, str]:
    """Split the answer into its labelled sections.

    Labels start a line, but a model sometimes puts two of them on one line
    ("TEXT: ... QUESTION_FOR_ALEXANDER: ..."), so an embedded label is split out
    of whatever section holds it.
    """
    sections: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []
    for line in raw.splitlines():
        m = re.match(r"\s*([A-Za-z][A-Za-z_]{3,})\s*:\s*(.*)$", line)
        if m and m.group(1).upper() in LABELS:
            if current:
                sections[current] = "\n".join(buf).strip()
            current = m.group(1).upper()
            buf = [m.group(2)]
        elif current:
            buf.append(line)
    if current:
        sections[current] = "\n".join(buf).strip()

    text = sections.get("TEXT", "")
    embedded = re.search(r"QUESTION_FOR_ALEXANDER\s*:", text)
    if embedded:
        question = text[embedded.end():].strip()
        text = text[: embedded.start()].strip()
        sections["TEXT"] = text
        sections.setdefault("QUESTION_FOR_ALEXANDER", question)
    return sections


def parse_decision(raw: str) -> dict:
    """Read the model's answer. Labels are authoritative; SILENT always wins."""
    decision = {"speak": False, "text": "", "question": ""}
    if not raw:
        return decision

    sections = _split_sections(raw)
    say = sections.get("DECISION", "").strip().upper()
    speak = say.startswith("SPEAK")
    text = sections.get("TEXT", "").strip()
    question = sections.get("QUESTION_FOR_ALEXANDER", "").strip()

    # SILENT means silent — never let leftover prose turn into a spoken line.
    if not speak:
        text = ""
    return {"speak": speak, "text": text, "question": question}


def set_mic(want_on: bool) -> tuple[int, str, str]:
    """Unmute (or mute) the bot's microphone in the meeting UI.

    Meet joins the bot muted, and Vexa's own mic toggle does not read the current
    state — it just clicks whatever it finds. This one reads the button's label first
    ("Turn on microphone" = muted) so the state ends up where it should be.
    """
    try:
        code, out, err = vexa_cdp.run_driver(["mic", "--state", "on" if want_on else "off"])
    except Exception as exc:
        return 1, "", str(exc)
    return code, out, err


def notify_telegram(message: str) -> bool:
    """Tell the human on Telegram. Best effort — never let it break the loop."""
    try:
        p = subprocess.run(
            ["hermes", "send", "-t", TELEGRAM_TARGET, message],
            capture_output=True, text=True, timeout=60,
        )
        return p.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def post_to_chat(text: str) -> tuple[int, str, str]:
    """Write a line into the meeting chat, driving the bot's own browser over CDP.

    The bot sits in the call in a Chromium inside the vexa-lite container; the local CDP patch
    gives it a DevTools port, and the driver runs inside that container where Playwright lives.
    Returns (exit code, stdout, stderr) — 0 means the message was sent and verified.
    """
    try:
        code, out, err = vexa_cdp.run_driver(["chat", "--text", text])
    except Exception as exc:  # never let the chat break the loop
        return 1, "", str(exc)
    return code, out, err


def log_line(path: Path, message: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    with path.open("a") as fh:
        fh.write(f"{stamp} {message}\n")


def main() -> int:
    ap = argparse.ArgumentParser(prog="vexa-agent", description=__doc__.splitlines()[0])
    ap.add_argument("--meeting-id", required=True, help="the native meeting id (e.g. abc-defg-hij)")
    ap.add_argument("--platform", default="google_meet", choices=["google_meet", "teams", "zoom", "jitsi"])
    ap.add_argument("--gateway", default=DEFAULT_GATEWAY)
    ap.add_argument("--poll", type=int, default=5,
                    help="how often to look for new speech (seconds) — this is the response latency")
    ap.add_argument("--beat", type=int, default=25, help="minimum seconds between decisions")
    ap.add_argument("--min-gap", type=int, default=40, help="minimum seconds between spoken lines")
    ap.add_argument("--tier", default="fast",
                    help="llm-ask tier to think with: fast=9B (always loaded, ~3s), agent=35B (~12s), deep=27B")
    ap.add_argument("--persona", default=str(PERSONA_FILE), help="persona file (default: SOUL.md)")
    ap.add_argument("--screen", action="store_true", help="also read what is on the shared screen")
    ap.add_argument("--announce", action="store_true",
                    help="announce once that the bot is recording and taking notes")
    ap.add_argument("--announce-text", default=ANNOUNCE_TEXT, help="what to say when announcing")
    ap.add_argument("--chat", action="store_true",
                    help="post the line to the meeting chat as well (drives the bot's browser over CDP)")
    ap.add_argument("--no-speak", action="store_true",
                    help="decide and chat, but stay quiet out loud")
    ap.add_argument("--screen-interval", type=int, default=120, help="seconds between screen looks")
    ap.add_argument("--notify", action="store_true", help="send questions for Alexander to Telegram")
    ap.add_argument("--mute-after", dest="mute_after", action="store_true", default=False,
                    help="mute the bot again after it speaks (it then stops hearing itself)")
    ap.add_argument("--wait-for-bot", type=int, default=600,
                    help="seconds to wait for the bot to appear in the call before giving up")
    ap.add_argument("--hold", type=float, default=1.0,
                    help="seconds the room must stay quiet before a drafted answer is spoken; "
                         "if anyone speaks meanwhile the draft is withdrawn and redrafted (0 = off)")
    ap.add_argument("--dry-run", action="store_true", help="decide, but never speak")
    ap.add_argument("--once", action="store_true", help="one beat and exit")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    try:
        vexa = Vexa(args.gateway)
    except VexaError as e:
        print(f"vexa-agent: {e}", file=sys.stderr)
        return 1

    persona = ""
    p = Path(args.persona)
    if p.exists():
        persona = p.read_text()
    system = (persona + "\n\n" + RULES).strip()

    log_path = LOG_DIR / f"{args.platform}-{args.meeting_id}.log"
    seen = 0
    last_spoke = 0.0
    last_spoken_end = 0.0
    last_decision = 0.0
    last_screen = 0.0
    last_people = 0.0
    screen_text: str | None = None
    announced = False
    said_text = ""
    seen_bot = False
    carry: list[dict] = []   # utterances withdrawn or skipped, redrafted with the next one
    started = time.time()

    # Open the live transcript stream (event-driven). If it cannot be opened we fall
    # back to polling the transcript API.
    live = None
    try:
        bots_now = vexa.bots_status()
        row = next((b for b in bots_now if b.get("native_meeting_id") == args.meeting_id), None)
        row_id = row.get("id") if row else None
        if row_id:
            live = vexa_stream.LiveTranscript(row_id).__enter__()
            log_line(log_path, f"live transcript stream open (meeting row {row_id})")
        else:
            log_line(log_path, "no meeting row yet — falling back to polling")
    except Exception as exc:
        log_line(log_path, f"live stream unavailable ({exc}) — falling back to polling")
        live = None

    while True:
        try:
            bots = vexa.bots_status()
        except VexaError as e:
            print(f"vexa-agent: {e}", file=sys.stderr)
            return 1

        bot = find_bot(bots, args.platform, args.meeting_id)
        if not bot:
            # The bot may not have appeared yet (it is still launching its browser).
            # Only a bot that WAS in the call and then vanished means the call ended.
            if seen_bot:
                log_line(log_path, "bot left the call — leaving the loop")
                print("vexa-agent: the bot is no longer in the meeting — stopping")
                return 0
            waited = int(time.time() - started)
            if waited > args.wait_for_bot:
                log_line(log_path, f"the bot never appeared after {waited}s — leaving the loop")
                print("vexa-agent: the bot never showed up in the meeting — stopping", file=sys.stderr)
                return 1
            time.sleep(10)
            continue
        seen_bot = True

        # Announce once, before anything else is said in the call. A bot that is still
        # joining answers 409, so RETRY until it lands — the announcement must not be
        # skipped because the bot was a few seconds late.
        if args.announce and not announced:
            text = args.announce_text
            # Let the model word it, so the greeting lands in the language of the call.
            try:
                spoken = ask_model(
                    system,
                    "",
                    None,
                    args.tier,
                    intent=(
                        "You have just joined this meeting as a note-taker for Alexander. "
                        "Say ONE short sentence out loud: greet the people and say that you "
                        "are recording and transcribing to take notes, and that they can say "
                        "so if they would rather you did not. Use the language of the "
                        "transcript. Reply with only the sentence to say."
                    ),
                )
                spoken = (spoken or "").strip().strip('"')
                if 10 < len(spoken) < 400 and "\n" not in spoken:
                    text = spoken
            except Exception as exc:  # the fixed sentence is fine too
                log_line(log_path, f"announcement wording fell back to the fixed text ({exc})")

            code, body = vexa.speak(args.platform, args.meeting_id, text)
            if code == 200:
                announced = True
                log_line(log_path, f"announce -> {code}: {text[:100]}")
            else:
                log_line(log_path, f"announce -> {code} (not in the call yet): {str(body)[:120]}")
                print(f"vexa-agent: the announcement is waiting for the bot to be admitted ({code})", file=sys.stderr)
                if args.once:
                    print(json.dumps({"decision": "ANNOUNCE_PENDING", "speak_code": code}))
                    return 0
                time.sleep(10)
                continue

        # EVENT-DRIVEN: wait for the next finalized utterance on Vexa's live stream
        # (`tc:meeting:{id}`), instead of polling the transcript API. The stream tells
        # us when the transcriber has finalized a segment, so there is no poll delay and
        # no silence timer to guess with. Falls back to polling if the stream is down.
        utterance = None
        if live is not None:
            utterance = live.get(timeout=args.poll)
        if utterance is None and live is None:
            try:
                segments = vexa.transcript(args.platform, args.meeting_id)
            except VexaError as e:
                print(f"vexa-agent: {e}", file=sys.stderr)
                return 1
            utterances = merge_utterances(segments)
            closed = closed_utterances(utterances)
            new = [u for u in closed if u["end"] > last_spoken_end]
            utterance = new[-1] if new else None
        elif utterance is not None:
            new = carry + [utterance]
            carry = []
            if utterance["end"] <= last_spoken_end:
                utterance = None
        if utterance is None:
            if args.once:
                print(json.dumps({"decision": "SILENT", "reason": "no new speech"}))
                return 0
            # Nothing new — look again shortly.
            time.sleep(min(args.poll, 1.0))
            continue
        # Do not think twice in a row: one decision per beat.
        if time.time() - last_decision < args.beat:
            if live is not None:
                carry = new   # the stream already handed it over; keep it for the next beat
            time.sleep(min(args.poll, 1.0))
            continue

        if args.screen and time.time() - last_screen >= args.screen_interval:
            last_screen = time.time()
            res = vexa_screen.look()
            screen_text = res["description"] if res["ok"] and not res["blank"] else None
            if res["error"]:
                log_line(log_path, f"screen unavailable: {res['error']}")

        # Who is in the room, so the bot can address people by name.
        room = ""
        if time.time() - last_people > 30:
            last_people = time.time()
            try:
                people = vexa.participants(args.platform, args.meeting_id)
                names = []
                for p in people:
                    n = p.get("name") or p.get("display_name") or p.get("full_name") or p.get("email")
                    if n:
                        names.append(str(n))
                if names:
                    room = "[Who is in the call] " + ", ".join(names) + "\n\n"
            except Exception:
                room = ""

        # Questions first: if the room asked something, that is what to answer
        # (open-foresight's Live Q&A answers detected questions first).
        questions = [u for u in new if is_question(u["text"])]
        # Ignore our own voice: the bot is unmuted while it talks, so its own TTS comes
        # back through the room mix. Never answer yourself.
        if said_text and looks_like_echo(" ".join(x["text"] for x in new), said_text):
            log_line(log_path, "ignored our own voice coming back")
            last_spoken_end = max(u["end"] for u in new)
            continue
        transcript = room + segments_to_text(new)
        hint = ""
        if questions:
            hint = (
                "\n\nSomeone asked a question in the last line(s). If you can answer it, "
                "do — answer it out loud, briefly. If it was addressed to Alexander "
                "rather than to you, put it in QUESTION_FOR_ALEXANDER."
            )
        mark = live.last_seen if live is not None else 0.0   # for the --hold quiet check
        try:
            raw = ask_model(system, transcript + hint, screen_text, args.tier)
        except VexaError as e:
            log_line(log_path, f"model failed: {e}")
            print(f"vexa-agent: model failed: {e}", file=sys.stderr)
            if args.once:
                return 1
            # A failed answer is NOT dropped: the utterances stay pending and the next
            # beat tries again (open-foresight: failed answers can be retried).
            time.sleep(args.beat)
            continue

        decision = parse_decision(raw)
        now = time.time()
        last_decision = now

        if decision["question"] and args.notify:
            ok = notify_telegram(f"❓ {decision['question']}\n\n_asked in the {args.platform} meeting_")
            log_line(log_path, f"question for Alexander (telegram={'sent' if ok else 'failed'}): {decision['question'][:120]}")

        spoke = False
        if decision["speak"] and decision["text"]:
            if now - last_spoke < args.min_gap:
                log_line(log_path, f"skipped (min gap): {decision['text'][:80]}")
            elif args.dry_run:
                log_line(log_path, f"dry-run would say: {decision['text'][:120]}")
                spoke = True
            else:
                # Barge-in prevention: if someone started talking while the model was
                # thinking, do NOT talk over them — leave it for the next beat.
                if live is not None and args.hold > 0:
                    # Silent draft: the answer exists but is only released if the room stays
                    # quiet. Partials count, so this fires before the words are transcribed.
                    if not wait_for_quiet(live, mark, args.hold):
                        log_line(log_path, f"withdrawn: someone kept talking (draft: {decision['text'][:80]})")
                        carry = new
                        last_decision = 0.0   # redraft on the next utterance, not 25s later
                        continue
                try:
                    now_segments = vexa.transcript(args.platform, args.meeting_id)
                    latest = max((float(s.get("end") or 0) for s in now_segments), default=0)
                    if latest > max(u["end"] for u in new):
                        log_line(log_path, "deferred: someone started speaking while I was deciding")
                        time.sleep(args.beat)
                        continue
                except VexaError:
                    pass

                text = decision["text"]
                # Chat I/O: a URL or a code fragment is not something to read out
                # loud — put it in the chat instead (the join-meeting skill's rule).
                if looks_unspokable(text) and args.chat:
                    rc, out, err = post_to_chat(text)
                    log_line(log_path, f"chat (unspokable) -> {rc}: {text[:120]}")
                    spoke = True
                else:
                    if args.chat:
                        # Post into the meeting chat by driving the bot's own browser over CDP
                        # (the local patch opens its DevTools port). Chat is written in front of
                        # everyone and cannot be recalled — same weight as speaking.
                        rc, out, err = post_to_chat(text)
                        log_line(log_path, f"chat -> {rc}: {text[:120]} ({out.strip()[:120]})")
                    if not args.no_speak:
                        # Meet joins the bot MUTED. Unmute first (so the people see it
                        # unmuted and the published track is live), speak, then mute again
                        # so the bot does not capture its own voice.
                        mrc, mout, _ = set_mic(True)
                        if mrc != 0:
                            log_line(log_path, f"could not unmute ({mrc}): {mout.strip()[:120]}")
                        else:
                            log_line(log_path, "microphone is live")
                        code, body = vexa.speak(args.platform, args.meeting_id, text)
                        spoke = code == 200
                        said_text = text
                        heard_at = utterance["end"] if utterance else 0
                        lag = time.time() - heard_at if heard_at else 0
                        log_line(log_path, f"speak -> {code}: {text[:160]} ({str(body)[:120]})"
                                 + (f" [answered {lag:.1f}s after the words]" if lag > 0 else ""))
                        if code == 409:
                            log_line(log_path, "bot not admitted yet — will retry on the next beat")
                        if args.mute_after:
                            time.sleep(12)
                            set_mic(False)
                    else:
                        spoke = True
        else:
            log_line(log_path, f"silent ({len(new)} new utterance(s))")

        if decision["speak"] and spoke:
            last_spoke = now
            # Everything up to here has been dealt with; do not consider it again.
            last_spoken_end = max(u["end"] for u in new)

        if args.once:
            print(json.dumps({
                "decision": "SPEAK" if decision["speak"] else "SILENT",
                "text": decision["text"],
                "question": decision["question"],
                "spoken": spoke,
                "raw": raw,
            }, indent=2))
            return 0

        time.sleep(args.beat)


if __name__ == "__main__":
    raise SystemExit(main())
