# Meeting-bot knowledge — what actually works on this box

Working notes for the Vexa meeting bot: the things that took real effort to find, so the next
agent does not have to rediscover them. Everything here was verified on this machine
(Strix Halo, 96 GiB VRAM, Ubuntu 24.04) unless it says "assumed".

Related: [`skills/meeting-bot-ops/SKILL.md`](../skills/meeting-bot-ops/SKILL.md) (the operational
version), [`../../resources/task-stack/SKILL.md`](../../resources/task-stack/SKILL.md) (models and
containers on demand), `../ops/jitsi/` (the local test rig).

---

## 1. What the stack is

```
Meet / Jitsi  ←  Vexa bot (Chromium in the vexa-lite container, Xvfb :99)
                      │
                      ├─ tab audio capture → faster-whisper (CPU) → transcript segments
                      ├─ segments → Redis stream tc:meeting:{row id}   ← the live feed
                      ├─ MCP server 127.0.0.1:18010/mcp  (14 tools)
                      └─ REST gateway 127.0.0.1:8056
                             │
   host ── vexa_agent.py ────┴─ decides (local model) → /bots/{p}/{id}/speak → TTS → room
        └─ vexa_cdp.py ──────── drives the bot's browser (chat, mic, clicks) over CDP
```

Local patch image: `vexa-lite:v0.12.28-voice` (voice + CDP), built from
`~/AI/engines/vexa-lite/voice-patch/`.

---

## 2. The Google Meet guest join (the hard part)

Meet's guest flow is a set of walls, each with its own timing. The order that works:

1. **Navigate with the query form** — `https://meet.google.com/<code>?hl=en`, **no `#fragment`**.
   The fragment form the Vexa join brick uses (`#config.startWithAudioMuted=…&userInfo.displayName=…`)
   lands on *"You can't join this video call"*. Query form → the sign-in sheet.
   *(verified: the same URL, with and without the fragment, lands differently)*
2. **Dismiss the sign-in sheet** — `Continue as guest`, or `Other ways to join` (which reveals the
   lobby when the guest button is not rendered). The sheet renders after ~8 s; wait for the
   element, do not use a timer.
3. **Turn the camera off** — there is no camera in the container and the *"Camera not found"*
   error sits over the join button, making it zero-size and unclickable. `Turn off camera` clears it.
   Meet keeps hidden duplicates of the same aria-label: pick the one with a real bounding box.
4. **Fill "Your name"** — the field is `input[aria-label="Your name"]` (not "Enter your name", which
   is the *sign-in sheet's* field). Meet disables joining until a name is set.
5. **Click `Join now without microphone & camera`**.

Then the bot is in: `Chat with everyone` and `Leave call` are present.

### The three walls

| Wall | Symptom | Cause | Fix |
|---|---|---|---|
| Marketing | `workspace.google.com/products/meet` | first visit with a fresh profile | re-navigate to the query form (the cookie is set by the first visit) |
| Sign-in sheet | "Continue as guest" / "Sign in with Google" | signed out | click `Continue as guest` (or `Other ways to join`) |
| Invite-only | *"You can't join this video call — no one can join unless invited or admitted by the host"* | the meeting is "Only people invited" | **needs a signed-in Google account** — not a better click |

The invite-only wall is Meet's policy. The honest answer is a signed-in bot, not a trick.

### Meet ignores synthetic clicks

Playwright/CDP clicks arrive with `isTrusted=false` and no pointer movement; Meet does not react
(no state change, no error). This is why clicking the join button "did nothing" for a long time.

**Fix: use Vexa's own humanized interactor** —
`/app/core/meetings/modules/join/dist/googlemeet/humanized/` exports `HumanizedInteractor`, which
moves the real X pointer with xdotool/XTEST along a recorded mocap trajectory. It wants:

- an **ElementHandle** (a Playwright `Locator` cannot be serialized into the page → "Attempting to
  serialize unexpected value"), and
- the element to be **scrolled into the viewport** and to have a non-zero box.

The container has `xdotool` ✓ and the display is `:99`.

```js
const { HumanizedInteractor, MOCAP_LIBRARY } =
  await import("file:///app/core/meetings/modules/join/dist/googlemeet/humanized/index.js");
const human = new HumanizedInteractor(MOCAP_LIBRARY, { display: ":99" });
await human.calibrate(page, true);
await human.navigateAndClick(page, handle);   // handle = ElementHandle
```

---

## 3. The microphone

Meet joins the bot **muted**, so its tile reads "muted" for the whole call. Vexa's own mic toggle
does not read the current state — it just clicks whatever it finds — so it is not reliable.

**Read the state from the button's label**: `Turn on microphone` = muted, `Turn off microphone` =
live. `vexa_cdp.py mic --state on|off` does this, and only acts when the state needs to change.

The in-call loop unmutes before speaking. It leaves the bot live by default (`--mute-after` mutes
it again afterwards). Staying unmuted does **not** make the bot hear itself — the room mix does
not carry the bot's own published track back into its capture, and `looks_like_echo()` in
`vexa_agent.py` drops any segment that overlaps what we just said (the bot's own TTS does come
back through the tab capture sometimes, and it must never answer itself).

---

## 4. How it hears — the live feed

Vexa publishes every transcription event to a **Redis stream** in its container:

```
tc:meeting:{meeting ROW id}       ← not the native meeting id
XADD → {"payload": {"type": "transcription", "segments": [{speaker, text, start, end,
                                                          completed: bool, language, segment_id}]}}
```

- `completed: false` → partial (the words are still settling); `true` → final. **This is the
  end-of-utterance signal** — the transcriber already computes it, so no silence timer is needed.
- Key by **meeting row id** (the `id` in `/bots/status`), not `native_meeting_id`.
- The container's Redis is not published to the host → `vexa_stream_helper.py` runs inside the
  container (piped over `docker exec -i … python3 -`) and prints one JSON object per line.
- Other keys in that Redis: `transcription_segments` (the durable list), `processed_pending`.

**Merging**: consecutive segments from one speaker less than ~1.5 s apart are one utterance.
Without this the model decides on fragments ("Hola" | "que tal" | "¿Cómo estás?") and either
answers half a sentence or says nothing.

---

## 5. Latency, measured

| Stage | Cost |
|---|---|
| Transcriber finalises a segment | ~1–2 s (Vexa's own) |
| **Decision, 9B (`fast`)** | **2.9–3.4 s** |
| Decision, 35B (`agent`) | ~12 s |
| TTS renders and the bot starts talking | ~3–5 s |
| **End to end** | **~7–10 s** (was 15–25 s) |

What mattered:

- **event-driven vs polling** — polling cost the poll interval plus a silence timer.
- **the fast tier** — the 9B is always loaded (no cold start) and decides a reply in ~3 s.
- **prompt size** — the full 15 KB `SOUL.md` costs **18 s cold** and ~3 s warm. Keep the decision
  prompt small; the persona belongs to the voice, not to the preamble.
- **prefix caching** — llama.cpp caches the shared prefix, so a stable persona is nearly free
  once warm. A cold call after an eviction is the expensive one.

Sub-second (what agentcall's commercial realtime mode does) is **not reachable here**: that is a
dedicated speech-to-speech voice model. Our floor is STT + decision + TTS.

---

## 6. The bot's own voice

With the bot unmuted, its TTS comes back through the room mix and the transcriber hands it to
us — attributed to the human's channel, and often garbled (the 9B/whisper can turn a short
utterance into Greek: *"Με γουστάρι"*). Two defences: `looks_like_echo()` (word overlap with
what we just said) and `--mute-after`.

---

## 7. Signed-in mode (for invite-only meetings)

Vexa supports a signed-in bot; the session lives in the stack's own object store (MinIO).

```bash
# 1. the deployment knobs (recreate-with-voice.sh, VEXA_BOT_AUTHENTICATED=1)
BOT_AUTHENTICATED=true
BOT_USERDATA_S3_PATH=vexa-bot-session
BOT_S3_ENDPOINT=http://vexa-lite-storage:9000
BOT_S3_BUCKET=vexa
BOT_S3_ACCESS_KEY=vexa-access-key
BOT_S3_SECRET_KEY=vexa-secret-key

# 2. provision the session ONCE — a human logs in over noVNC (published on :6080, no password)
docker exec -d vexa-lite env AUTH_PLATFORM=google LOGIN_PROFILE_DIR=/tmp/browser-data \
  LOGIN_TIMEOUT_MS=900000 node /app/core/meetings/modules/remote-browser/dist/provision-cli.js google
#    → the profile lands at s3://vexa/vexa-bot-session/browser-data

# 3. the bot then joins signed-in (no guest walls, no marketing page)
```

With `BOT_AUTHENTICATED=true` and **no** provisioned session, the bot refuses to launch — that is
correct (it will not silently join signed-out).

---

## 8. The local Jitsi rig (`ops/jitsi/`)

A self-hosted Jitsi with the **lobby off**, so the first participant is the moderator and a
conference starts unattended — which `meet.jit.si` will not do (it needs a signed-in moderator).

- 4 containers on `vexa-lite-net`: prosody, jicofo, jvb, web (alias `jitsi.local`).
- The web container serves **TLS** with our own certificate (`~/.local/share/vexa-jitsi-tls/`),
  because Vexa only joins `https://` meetings. The bot's browser trusts it via an
  `--ignore-certificate-errors-spki-list=<hash>` flag in the image patch (a targeted allowlist for
  exactly one certificate — not `--ignore-certificate-errors`).
- Start/stop: `svc up jitsi` / `svc down jitsi`; create: `ops/jitsi/create.sh`.
- **Known gap:** a headless participant still gets Meet/Jitsi's *"enable microphone and camera
  access"* wall, so the scripted participant does not get into the room by itself. The rig is good
  for testing the **bot's** side; a scripted second participant still needs work.

---

## 9. Patterns worth stealing (and where they came from)

Read 2026-11-26; the code in this repo implements the ones that fit a local, self-hosted stack.

| Source | Pattern | Here |
|---|---|---|
| [agentcall / join-meeting](https://github.com/pattern-ai-labs/agentcall) | VAD gap buffering; barge-in prevention; interruption detection; crash recovery; chat I/O for things hard to say | merged utterances; the barge-in check before speaking; the loop waits for the bot instead of dying; URLs/code go to the chat |
| [joinly](https://github.com/joinly-ai/joinly) | turn-taking / end-of-utterance; `get_participants`; mute/unmute | the `completed` flag + utterance merging; the participant list in the prompt; `vexa_cdp.py mic` |
| [open-foresight](https://github.com/teng-lin/open-foresight) | Live Q&A — detect questions in finalized speech and answer those first; failed answers can be retried | question detection (EN + ES) prioritises the answer; a failed model call keeps the utterance pending |
| [meetily](https://github.com/Zackriya-Solutions/meetily) | Parakeet TDT ONNX as a faster STT; audio ducking when mixing | *not applied* — faster-whisper large-v3-turbo is already good; no audio mixing on the browser path |
| [meetingbot](https://github.com/meetingbot/meetingbot) / [attendee](https://github.com/attendee-labs/attendee) | per-bot isolation; "bots are killed on restart" | the loop waits for the bot instead of exiting and tearing the stack down |
| [lightpanda](https://github.com/lightpanda-io/browser) | a 16× lighter headless browser with a CDP server | **not usable as the meeting browser** — no rendering engine, no WebRTC, no extensions, no media. The Vexa capture extension, tab audio and fake devices all need a real Chromium. It could serve as a cheap "is this meeting joinable?" probe, nothing more |

---

## 10. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `hermes mcp test vexa` → connection failed | the vexa stack is down (on demand) | `svc up vexa` |
| bot "requested" forever, no browser | authenticated mode without a provisioned session | provision the session (§7) or recreate with `VEXA_BOT_AUTHENTICATED=0` |
| bot "joining" forever, page shows the marketing wall | the brick's fragment URL | navigate with the query form (§2) |
| bot "joining" forever, page shows the invite-only wall | the meeting is invite-only | signed-in mode (§7) |
| clicks do nothing | synthetic input | the humanized interactor (§2) |
| the bot says nothing to your questions | the model thought the question was for the human | the rules must say the humans are talking **to** the bot |
| the bot answers itself | it is unmuted while it talks | `looks_like_echo()` / `--mute-after` |
| "no home channel set for telegram" | `hermes send -t telegram` needs an explicit channel | `telegram:689601069` (the cron target) |
| the stack tears down mid-call | the loop exited and its parent released the lease | the loop now waits for the bot instead of exiting |
