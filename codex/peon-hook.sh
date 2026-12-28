#!/bin/bash
# peon-ping bridge for OpenAI Codex lifecycle hooks.
# Forward supported main-chat events without subagent markers.
# Untracked completions are quiet; unknown permission requests still reach Peon.
# Prefix stable session identities so empty-project labels fall back to "codex".
set -uo pipefail

PEON_DIR="${CLAUDE_PEON_DIR:-${CLAUDE_CONFIG_DIR:-$HOME/.claude}/hooks/peon-ping}"
PEON_SH="$PEON_DIR/peon.sh"
[ -f "$PEON_SH" ] || exit 0
[ -t 0 ] && exit 0

# Read JSON directly from stdin; tool payloads can exceed the OS environment limit.
# Finish validation before starting peon, including for intentionally quiet events.
TRANSFORMED="$(python3 -c '
import json
import hashlib
import os
from contextlib import closing
from pathlib import Path
import sqlite3
import sys

try:
    d = json.load(sys.stdin)
    if not isinstance(d, dict):
        raise ValueError
except (ValueError, TypeError):
    sys.exit(1)

event = str(d.get("hook_event_name", "")).strip()

# Presence alone marks a subagent payload, even if its agent_id is empty or null.
if "agent_id" in d or event in ("SubagentStart", "SubagentStop"):
    sys.exit(1)
question_id = None
if event in ("PreToolUse", "PostToolUse"):
    tool = d.get("tool_name")
    question_id = d.get("tool_use_id")
    if not isinstance(question_id, str) or not question_id.strip() or not d.get("turn_id"):
        sys.exit(1)
    if tool == "request_user_input" and event == "PostToolUse":
        event = "QuestionAnswered"
    else:
        # Blocking questions pause before execution. Async requests return
        # immediately, and only a successful send warrants a notification.
        if tool == "request_user_input_async" and event == "PostToolUse":
            response = d.get("tool_response")
            if isinstance(response, str):
                try:
                    response = json.loads(response)
                except ValueError:
                    sys.exit(1)
            if not isinstance(response, dict) or response.get("accepted") is not True:
                sys.exit(1)
        elif tool != "request_user_input" or event != "PreToolUse":
            sys.exit(1)
        args = d.get("tool_input")
        questions = args.get("questions") if isinstance(args, dict) else None
        if not isinstance(questions, list) or not questions:
            sys.exit(1)
        event = "Notification"
elif event not in ("SessionStart", "SessionEnd", "Stop", "PermissionRequest"):
    sys.exit(1)

sid = str(d.get("session_id", "") or d.get("turn_id", "") or "").strip()
if not sid:
    sys.exit(1)
if not sid.startswith("codex-"):
    sid = "codex-" + sid

cwd = str(d.get("cwd", "") or os.environ.get("PWD", "") or "/")

def is_subagent_thread(row):
    if row.get("thread_source") == "subagent":
        return True
    # Agent paths in the stored thread graph use /root/child for subagents.
    if str(row.get("agent_path") or "").startswith("/root/"):
        return True
    source = row.get("source")
    if source == "subagent":
        return True
    try:
        source = json.loads(source) if isinstance(source, str) else source
    except (TypeError, ValueError):
        pass
    return isinstance(source, dict) and "subagent" in source

def thread_kind(tid):
    try:
        codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        databases = list(codex_home.glob("state_*.sqlite"))
        found_subagent = False
        all_readable = True
        for path in databases:
            try:
                with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.08)) as db:
                    columns = {row[1] for row in db.execute("PRAGMA table_info(threads)")}
                    selected = [name for name in ("id", "source", "thread_source", "agent_path") if name in columns]
                    row = db.execute("SELECT " + ", ".join(selected) + " FROM threads WHERE id = ? LIMIT 1", (tid,)).fetchone()
                    if row:
                        if is_subagent_thread(dict(zip(selected, row))):
                            found_subagent = True
                        else:
                            return "main"  # A saved main chat wins over stale older state.
            except (OSError, RuntimeError, sqlite3.Error):
                all_readable = False
        if found_subagent:
            return "subagent"
        if databases and all_readable:
            return "missing"
    except (OSError, RuntimeError, sqlite3.Error):
        pass
    return None  # Missing or unreadable state must not hide a real notification.

# Internal transient Codex sessions can have a normal project cwd. They should
# not produce completion alerts for conversations absent from saved state.
# Project SessionStart can precede persistence, so keep its pack setup/greeting.
# Saved subagents are quiet even when their payload omits agent_id. Keep unknown
# permission requests and SessionEnd bookkeeping so approvals are never lost.
kind = thread_kind(sid[6:])
if kind == "subagent" or (kind == "missing" and (
    event == "Stop" or (event == "SessionStart" and cwd in ("", "/"))
)):
    sys.exit(1)

out = {
    "hook_event_name": event,
    "session_id": sid,
    "cwd": cwd,
    "permission_mode": str(d.get("permission_mode", "") or ""),
}
if d.get("turn_id"):
    out["turn_id"] = str(d["turn_id"])
# The owned dispatcher validates this path against the saved chat before use.
# Forward only the Stop hint; transcript parsing stays outside the hook.
transcript_path = d.get("transcript_path")
if event == "Stop" and isinstance(transcript_path, str) and transcript_path.strip():
    out["transcript_path"] = transcript_path
ntype = str(d.get("notification_type", "") or "")
if question_id:
    out["question_id"] = question_id
    if event == "Notification":
        out["notification_type"] = "elicitation_dialog"
elif ntype:
    out["notification_type"] = ntype
if event == "PermissionRequest" and "tool_name" in d:
    out["tool_name"] = str(d["tool_name"] or "")
# Peon interprets other start sources as IDE names, not Codex lifecycle reasons.
if event == "SessionStart":
    source = d.get("source")
    out["source"] = source if source in ("resume", "compact") else "codex"
# Preserve lifecycle metadata and the existing bounded summary.
if event == "SessionEnd" and d.get("reason"):
    out["reason"] = str(d["reason"])
msg = d.get("last_assistant_message")
if not question_id and isinstance(msg, str) and msg:
    out["completion_hash"] = hashlib.sha256(msg.encode()).hexdigest()
    out["transcript_summary"] = msg[:120]

print(json.dumps(out))
')" || exit 0
[ -n "$TRANSFORMED" ] || exit 0

# Peon can outlive Codex's hook timeout. Give it an unlinked input file so even
# large payloads survive the launcher's exit, and close all Codex hook pipes.
# On Apple Silicon, run native arm64: JXA's ObjC subclass registration can hang
# under Rosetta before the notification window is drawn.
printf '%s\n' "$TRANSFORMED" | PEON_SH="$PEON_SH" python3 -c '
import ctypes
import os
import subprocess
import sys
import tempfile
from pathlib import Path

payload = sys.stdin.buffer.read()
dispatcher = Path(os.environ["PEON_SH"]).parent / "scripts/frost-dispatch.py"
if dispatcher.is_file():
    try:
        routed = subprocess.run([sys.executable, str(dispatcher), "route", "Codex"],
                                input=payload, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if routed.returncode == 0:
            sys.exit(0)
    except OSError:
        pass  # No committed owned route: preserve the upstream fallback.
native_arm = False
if sys.platform == "darwin":
    try:
        arm_flag = ctypes.c_int()
        flag_size = ctypes.c_size_t(ctypes.sizeof(arm_flag))
        sysctlbyname = ctypes.CDLL(None).sysctlbyname
        sysctlbyname.argtypes = (
            ctypes.c_char_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t),
            ctypes.c_void_p, ctypes.c_size_t,
        )
        sysctlbyname.restype = ctypes.c_int
        native_arm = (sysctlbyname(
            b"hw.optional.arm64", ctypes.byref(arm_flag),
            ctypes.byref(flag_size), None, 0,
        ) == 0 and arm_flag.value == 1)
    except (AttributeError, OSError):
        pass
command = (["/usr/bin/arch", "-arm64", "/bin/bash"] if native_arm else ["/bin/bash"])
command.append(os.environ["PEON_SH"])
with tempfile.TemporaryFile() as input_file:
    input_file.write(payload)
    input_file.seek(0)
    subprocess.Popen(
        command, stdin=input_file, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True,
    )
' >/dev/null || exit 0
exit 0
