#!/usr/bin/env bash
# vexa-join-when-ready — wait for the Google sign-in, then join and start the loop.
#
# The signed-in session is provisioned by provision-cli.js into MinIO (the stack's own
# object store) at {bucket}/{BOT_USERDATA_S3_PATH}/browser-data. This script waits for
# that to appear, then:
#   1. requests the bot for the meeting
#   2. walks it through Meet's pre-join screens (the CDP driver)
#   3. starts the in-call loop (transcribe -> decide -> speak/chat)
#
# Usage: vexa-join-when-ready <meeting-url> [--platform google_meet] [--name "Hermes (transcribing)"]
set -uo pipefail
# readlink: this script is run through a symlink in ~/.hermes/scripts.
HERE="$(dirname "$(readlink -f "$0")")"
export PYTHONPATH="$HERE${PYTHONPATH:+:$PYTHONPATH}"
URL="${1:?usage: vexa-join-when-ready <meeting-url>}"
PLATFORM="google_meet"
NAME="Hermes (transcribing)"
shift || true
while [ $# -gt 0 ]; do
  case "$1" in
    --platform) PLATFORM="$2"; shift 2;;
    --name) NAME="$2"; shift 2;;
    *) shift;;
  esac
done

log() { echo "[join-when-ready] $(date '+%H:%M:%S') $*"; }

# 1. wait for the provisioned session in the object store
log "waiting for the signed-in session in the object store..."
for i in $(seq 1 120); do
  if docker exec vexa-lite-storage sh -c 'ls -d /srv/vexa-storage/data/vexa/vexa-bot-session/browser-data 2>/dev/null' | grep -q browser-data; then
    log "the session is in the store"
    break
  fi
  sleep 10
done

# 2. the bot
log "requesting the bot..."
python3 - "$URL" "$PLATFORM" "$NAME" <<'PY'
import sys
from vexa_mcp import Mcp
url, platform, name = sys.argv[1], sys.argv[2], sys.argv[3]
with Mcp() as m:
    r = m.call("request_meeting_bot", {"meeting_url": url, "bot_name": name})
    print("[join-when-ready] bot:", r.get("id"), r.get("status"), r.get("native_meeting_id"))
PY

# 3. wait for its browser, then walk it through the pre-join screens
log "waiting for the bot browser..."
for i in $(seq 1 24); do
  if docker exec vexa-lite python3 -c "
import urllib.request
try: urllib.request.urlopen('http://127.0.0.1:9222/json/version',timeout=3); print('up')
except Exception: print('down')
" 2>/dev/null | grep -q up; then log "browser up"; break; fi
  sleep 10
done

log "walking it through the pre-join screens..."
python3 "$HERE/vexa_cdp.py" join --name "$NAME" --url "$URL" 2>&1 | tail -20

# 4. the in-call loop
log "starting the in-call loop..."
nohup python3 "$HERE/vexa_agent.py" --meeting-id "$(python3 - <<'PY'
import sys
from vexa_mcp import Mcp
with Mcp() as m:
    r = m.call("parse_meeting_link", {"meeting_url": sys.argv[1]})
    print(r.get("native_meeting_id", ""))
PY
)" --platform "$PLATFORM" --chat --notify --announce --poll 5 --beat 20 --min-gap 35 >> ~/.local/state/vexa-agent/join-when-ready.log 2>&1 &
log "loop started — the bot should announce itself in a moment"
