#!/bin/bash
# Frost's peon-ping notification_title_script. Peon sanitizes stdout to 50 chars;
# the overlay reads full title parts and a validated click_url from the sidecar.
# Keep all metadata work in one Python process to fit Peon's 2 second timeout.
exec python3 - "$@" <<'PY'
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time

env = os.environ
home = Path(env.get("HOME", str(Path.home())))
claude_home = Path(env.get("CLAUDE_CONFIG_DIR") or home / ".claude")
peon_dir = Path(env.get("CLAUDE_PEON_DIR") or claude_home / "hooks/peon-ping")
sid = env.get("PEON_SESSION_ID", "")
ide = env.get("PEON_IDE", "")
cwd = env.get("PEON_CWD", "")
platform = "Codex" if sid.startswith("codex-") else {"codex": "Codex", "claude": "Claude"}.get(ide)
if not platform:
    platform = (ide[:1].upper() + ide[1:]) if ide else (
        "Codex" if sid.startswith("codex-") or env.get("__CFBundleIdentifier") == "com.openai.codex" else "Claude")
UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z")
LOCAL_ID = re.compile(r"local_[A-Za-z0-9-]{1,64}\Z")
chat = ""
click_url = ""


def project_context():
    fallback = Path(cwd).name if cwd and cwd != '/' else ''
    if platform != 'Codex' or not cwd:
        return fallback
    tid = sid[6:] if sid.startswith('codex-') else sid
    codex_home = Path(env.get('CODEX_HOME') or home / '.codex')
    database = codex_home / '.codex-global-state.sqlite'
    try:
        if database.is_file():
            # Output directories moved into the active desktop account's scope.
            # Reading the legacy JSON here gave stale paths even for named chats.
            with sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True, timeout=0.08) as db:
                values = db.execute("""
                    SELECT key, value FROM settings WHERE scope='global' AND (
                        key IN ('projectless-thread-ids', 'thread-project-assignments')
                        OR key = 'electron-owner-value:thread-projectless-output-directories:' ||
                           (SELECT json_extract(value, '$') FROM settings
                            WHERE scope='global' AND key='electron-renderer-content-owner'))
                """)
                state = {key.split(':')[1] if key.startswith('electron-owner-value:') else key: json.loads(value)
                         for key, value in values}
        else:
            with (codex_home / '.codex-global-state.json').open() as stream:
                state = json.load(stream)
        if not isinstance(state, dict):
            return fallback
        ids = state.get('projectless-thread-ids', [])
        assignments = state.get('thread-project-assignments', {})
        outputs = state.get('thread-projectless-output-directories', {})
        if not isinstance(ids, list) or not isinstance(assignments, dict) or not isinstance(outputs, dict):
            return fallback
        output = outputs.get(tid)
        # Explicit app metadata identifies a generated workspace. Saved projects
        # and tasks now working in an unrelated directory retain their context.
        if tid in ids and not assignments.get(tid) and isinstance(output, str):
            if Path(output) in (Path(cwd), Path(cwd) / 'outputs'):
                return 'Codex chat'
    except (OSError, ValueError, TypeError, sqlite3.Error):
        pass
    return fallback


def codex_generated_description(tid, codex_home):
    # Automatic naming can update the UI without persisting threads.name.
    # This exact-session generated summary is a better fallback than a prompt;
    # it is not an authoritative copy of the visible title.
    database = codex_home / '.codex-global-state.sqlite'
    if database.is_file():
        # Current desktop stores each account's descriptions separately. Resolve
        # the active owner and the exact thread together in one read snapshot.
        try:
            path = '$."' + tid + '"'
            with sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True, timeout=0.08) as db:
                row = db.execute("""
                    SELECT json_extract(descriptions.value, ?)
                    FROM settings AS owner JOIN settings AS descriptions
                      ON descriptions.scope = 'electron-owner-atoms:' || json_extract(owner.value, '$')
                    WHERE owner.scope = 'global' AND owner.key = 'electron-renderer-content-owner'
                      AND descriptions.key = 'thread-descriptions-v1'
                      AND json_type(descriptions.value, ?) = 'text'
                """, (path, path)).fetchone()
            return row[0] if row and row[0].strip() else ''
        except (OSError, sqlite3.Error):
            return ''
    # Older desktop builds have only the JSON cache.
    try:
        with (codex_home / '.codex-global-state.json').open() as stream:
            state = json.load(stream)
        atoms = state.get('electron-persisted-atom-state') if isinstance(state, dict) else None
        descriptions = atoms.get('thread-descriptions-v1') if isinstance(atoms, dict) else None
        text = descriptions.get(tid) if isinstance(descriptions, dict) else None
        return text if isinstance(text, str) and text.strip() else ''
    except (OSError, ValueError):
        return ''


def codex_parts():
    tid = sid[6:] if sid.startswith("codex-") else sid
    if not UUID.fullmatch(tid):
        return "", "", ""
    codex_home = Path(env.get("CODEX_HOME") or home / ".codex")
    try:
        databases = sorted(codex_home.glob("state_*.sqlite"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return "", "", ""
    for path in databases:
        try:
            with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.08) as db:
                # Saved name wins. When missing, try the exact chat's generated
                # description before title, which can contain an opening prompt.
                columns = {row[1] for row in db.execute("PRAGMA table_info(threads)")}
                name_expr = "coalesce(name, '')" if "name" in columns else "''"
                title_expr = "coalesce(title, '')" if "title" in columns else "''"
                cwd_expr = "coalesce(cwd, '')" if "cwd" in columns else "''"
                row = db.execute("SELECT " + name_expr + ", " + title_expr + ", " + cwd_expr + " FROM threads WHERE id = ? LIMIT 1", (tid,)).fetchone()
            if row is not None:
                name = row[0] if isinstance(row[0], str) else ""
                title = row[1] if isinstance(row[1], str) else ""
                label = name if name.strip() else codex_generated_description(tid, codex_home) or title
                return (label, "codex://threads/" + tid,
                        row[2] if isinstance(row[2], str) else "")
        except (OSError, sqlite3.Error):
            continue
    return "", "", ""


def claude_desktop_parts():
    if not (UUID.fullmatch(sid) or LOCAL_ID.fullmatch(sid)):
        return "", ""
    root = home / "Library/Application Support/Claude/claude-code-sessions"
    # A live desktop process identifies its host record. Still verify the saved
    # desktop and CLI identities before using either the label or the link.
    host = env.get("FROST_CLAUDE_HOST_ID", "")
    filename = host + ".json" if LOCAL_ID.fullmatch(host) else "local_*.json"
    matches = []
    try:
        for path in root.glob("*/*/" + filename):
            try:
                # Session identity is in the metadata header. Later fields can
                # contain enormous prompt snapshots; parse only candidate files.
                with path.open("rb") as stream:
                    prefix = stream.read(16384)
                    if filename == "local_*.json" and sid.encode("ascii") not in prefix:
                        continue
                    raw = prefix + stream.read(2 * 1024 * 1024 - len(prefix) + 1)
                if len(raw) > 2 * 1024 * 1024:
                    continue
                doc = json.loads(raw)
                if not isinstance(doc, dict) or doc.get("isArchived"):
                    continue
                desktop_id = doc.get("sessionId", "")
                if not isinstance(desktop_id, str) or not LOCAL_ID.fullmatch(desktop_id) or desktop_id != path.stem:
                    continue
                if doc.get("cliSessionId") == sid or desktop_id == sid:
                    matches.append(doc)
            except (OSError, ValueError):
                continue
    except OSError:
        return "", ""
    # A CLI UUID is not the UUID after local_. Never guess, import a session, or
    # choose another account's match when the mapping is ambiguous.
    if len(matches) != 1:
        return "", ""
    doc = matches[0]
    title = doc.get("title")
    # Claude gates /code/continue separately from its existing-session route.
    # The app's explicit claude.ai/epitaxy handler opens this saved session
    # directly, without importing or starting a conversation.
    return title if isinstance(title, str) else "", "claude://claude.ai/epitaxy/" + doc["sessionId"]


def claude_transcript_title():
    if not cwd or not UUID.fullmatch(sid):
        return ""
    # Claude uses punctuation-free directory slugs; keep the old slash-only
    # location as a fallback for existing transcripts from older installations.
    slugs = dict.fromkeys((re.sub(r"[^A-Za-z0-9]", "-", cwd), cwd.replace("/", "-")))
    for slug in slugs:
        path = claude_home / "projects" / slug / (sid + ".jsonl")
        try:
            with path.open("rb") as stream:
                size = stream.seek(0, os.SEEK_END)
                offset = max(0, size - 4_000_000)
                stream.seek(max(0, offset - 1))
                previous = stream.read(1) if offset else b"\n"
                lines = stream.read(4_000_000).splitlines()
                if offset and previous != b"\n":
                    lines = lines[1:]
            for line in reversed(lines):
                try:
                    record = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(record, dict) and record.get("type") == "custom-title" and isinstance(record.get("customTitle"), str):
                    return record["customTitle"]
        except OSError:
            continue
    return ""


if platform == "Codex":
    chat, click_url, saved_cwd = codex_parts()
    if cwd in ("", "/") and saved_cwd:
        cwd = saved_cwd
elif platform == "Claude":
    chat, click_url = claude_desktop_parts()
    if not chat:
        chat = claude_transcript_title()

project = project_context()
chat = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", chat)
chat = re.sub(r"https?://\S+", " ", chat)
chat = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", chat).split())[:200]
if platform == "Codex" and click_url and not chat:
    chat = "Untitled chat"

# The dispatcher captures the result for this event directly. Only the
# original Peon path needs a shared sidecar and its 50-character label.
if sys.argv[1:] == ["--json"]:
    print(json.dumps(dict(project=project, chat=chat, click_url=click_url)))
    sys.exit(0)

if sid:
    parts_dir = peon_dir / ".label-parts"
    safe_sid = re.sub(r"[^A-Za-z0-9._-]", "_", sid)[:120]
    doc = dict(platform=platform, project=project, chat=chat, ide=ide, ts=int(time.time()))
    if click_url:
        doc["click_url"] = click_url
    temporary = None
    try:
        parts_dir.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=parts_dir, prefix=".p.", suffix=".json")
        with os.fdopen(fd, "w") as stream:
            json.dump(doc, stream)
        os.replace(temporary, parts_dir / (safe_sid + ".json"))
        temporary = None
        cutoff = time.time() - 2 * 86400
        for path in parts_dir.glob("*.json"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                pass
    except OSError:
        pass
    finally:
        if temporary:
            try:
                os.unlink(temporary)
            except OSError:
                pass

head = project if project == platform + " chat" else platform + (" " + project if project else "")
label_chat = re.sub(r"[^A-Za-z0-9 ._-]", " ", chat)
label_chat = " ".join(re.sub(r"[-_. ]{2,}", " ", label_chat).split())
room = 50 - len(head) - 3
out = head + (" - " + label_chat[:room].rstrip() if label_chat and room > 6 else "")
print(out[:50], end="")
PY
