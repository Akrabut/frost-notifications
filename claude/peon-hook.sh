#!/bin/bash
# Claude bridge: a Stop is a completed response, but background work may remain.
# Keep those intermediate stops quiet before Peon produces sound or a banner.
# Preserve all payload fields and lifecycle events used by Peon pack bookkeeping.

# Hook stdout can become Claude instructions; notifications must never write it.
exec >/dev/null
PEON_DIR="${CLAUDE_PEON_DIR:-${CLAUDE_CONFIG_DIR:-$HOME/.claude}/hooks/peon-ping}"
PEON_SH="$PEON_DIR/peon.sh"
[ -f "$PEON_SH" ] || exit 0
[ -t 0 ] && exit 0

# Stdin avoids the environment-size limit, and the original bytes reach Peon.
python3 -c '
import json
import os
import subprocess
import sys
from pathlib import Path

try:
    raw = sys.stdin.buffer.read()
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        sys.exit(0)
except (ValueError, TypeError):
    sys.exit(0)

event = payload.get("hook_event_name")

def suppress(event_name, reason):
    if os.environ.get("PEON_DEBUG") == "1":
        print("peon-claude: suppressed " + event_name + " (" + reason + ")", file=sys.stderr)
    sys.exit(0)

# Both stock Peon and older Frost dispatchers classify compaction as a limit.
# An idle reminder after a response also requires no action from the user.
if event in ("PreCompact", "PostCompact"):
    suppress(event, "context maintenance")
if event == "Notification" and payload.get("notification_type") == "idle_prompt":
    suppress(event, "idle reminder")
if event == "SubagentStop":
    suppress("SubagentStop", "child agent")
if event == "Stop":
    transcript = payload.get("transcript_path")
    if "agent_id" in payload or (isinstance(transcript, str) and "/subagents/" in transcript):
        suppress("Stop", "child agent")
    # Claude supplies only in-flight background tasks in this list. Missing or
    # malformed fields fail open so older clients still announce final replies.
    for key, reason in (("background_tasks", "background tasks remain"),
                        ("session_crons", "session crons remain")):
        if isinstance(payload.get(key), list) and payload[key]:
            suppress("Stop", reason)
    # stop_hook_active describes an earlier hook continuation, not work remaining.

try:
    dispatcher = Path(sys.argv[1]).parent / "scripts/frost-dispatch.py"
    if dispatcher.is_file():
        routed = subprocess.run([sys.executable, str(dispatcher), "route", "Claude"],
                                input=raw, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if routed.returncode == 0:
            sys.exit(0)
    subprocess.run(["bash", sys.argv[1]], input=raw, stdout=subprocess.DEVNULL, check=False)
except OSError:
    pass  # Notification failures must not block Claude.
' "$PEON_SH" || exit 0
exit 0
