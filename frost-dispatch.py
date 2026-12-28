#!/usr/bin/env python3
"""Owned desktop Frost delivery. SQLite is the queue; a lease runs it on demand."""
from contextlib import closing, contextmanager
import fcntl
import fnmatch
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import sqlite3
import subprocess
import sys
import time
import uuid

HERE = Path(__file__).resolve().parent
BUNDLES = {'Codex':'com.openai.codex', 'Claude':'com.anthropic.claudefordesktop'}
EVENTS = {'Stop':('complete','task.complete',2),
          'PermissionRequest':('permission','input.required',0)}
INPUT_KINDS = ('permission', 'question')
APPROVAL_ACTIONS = {
    'Bash': 'Run a command', 'exec_command': 'Run a command',
    'Read': 'Read a file', 'Edit': 'Edit a file', 'Write': 'Write a file',
    'apply_patch': 'Apply changes', 'ExitPlanMode': 'Review plan',
    'WebFetch': 'Fetch a webpage', 'WebSearch': 'Search the web',
}


def read_json(path, default=None):
    try:
        value = json.loads(Path(path).read_text())
        return value if isinstance(value,dict) else (default or {})
    except (OSError,ValueError):
        return default or {}


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_name(path.name+'.'+uuid.uuid4().hex)
    try:
        with temporary.open('x') as file:
            os.chmod(temporary,0o600)
            json.dump(value,file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary,path)
    finally:
        temporary.unlink(missing_ok=True)


def enabled(value, default=True):
    return default if value is None else str(value).lower() not in ('false','0','')


def valid_duration(value):
    try:return isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value) and value>=0
    except OverflowError:return False


def setting_number(value, default):
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return default
    return number if math.isfinite(number) and number >= 0 else default


def claude_registry_file(sid):
    """Find the interactive session's live process record. Old clients may have none."""
    directory = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home()/'.claude') / 'sessions'
    matches = []
    for path in directory.glob('[0-9]*.json'):
        state = read_json(path)
        pid = state.get('pid')
        if (state.get('sessionId') != sid or state.get('kind') != 'interactive' or
                type(pid) is not int or pid <= 0 or path.stem != str(pid) or not state.get('procStart')):
            continue
        # A dead session may leave its PID file behind, and PIDs are reused.
        try:
            started = subprocess.check_output(
                ['/bin/ps', '-p', str(pid), '-o', 'lstart='], text=True,
                env=dict(os.environ, LC_ALL='C', TZ='UTC'), stderr=subprocess.DEVNULL, timeout=.5)
        except (OSError, subprocess.SubprocessError):
            continue
        if started.strip() == state['procStart']:
            matches.append(path)
    return matches[0] if len(matches) == 1 else None


def claude_activity(path, sid):
    state = read_json(path) if path else {}
    changed = state.get('statusUpdatedAt')
    if (state.get('sessionId') == sid and state.get('status') in ('busy', 'waiting', 'idle')
            and valid_duration(changed) and changed > 0):
        return state['status'], changed / 1000, state.get('waitingFor')
    return None, 0, None


def permission_wait(activity):
    """Return the wait start time, 0 for no approval, or None for unknown activity."""
    status, changed, reason = activity
    if status is None:
        return None
    if status == 'waiting' and reason in (None, 'permission prompt', 'sandbox request'):
        return changed
    return 0


def claude_permission_wait(sid):
    # PermissionRequest can precede the desktop's prompt or an automatic denial.
    # Give only ambiguous busy/idle states a short grace period, outside SQLite.
    path = claude_registry_file(sid)
    activity = claude_activity(path, sid)
    for _ in range(3):
        if activity[0] not in ('busy', 'idle'):
            break
        time.sleep(.06)
        activity = claude_activity(path, sid)
    return permission_wait(activity)


def claude_stop_asks_user(payload):
    """Match a successful Claude Desktop next-step box to this final reply."""
    sid = payload.get('session_id')
    prompt = payload.get('prompt_id')
    reply = payload.get('last_assistant_message')
    hint = payload.get('transcript_path')
    if not all(isinstance(v, str) and v.strip() for v in (sid, prompt, reply, hint)):
        return False
    try:
        if str(uuid.UUID(sid)) != sid:
            return False
        projects = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home()/'.claude') / 'projects'
        path = Path(hint).resolve()
        if path.parent.parent != projects.resolve() or path.name != sid + '.jsonl' or not path.is_file():
            return False
        with path.open('rb') as stream:
            limit = 256 * 1024
            size = stream.seek(0, os.SEEK_END)
            stream.seek(max(0, size - limit))
            lines = stream.read(limit).splitlines()
        if not any(b'mcp__ccd_turn__wrap_up' in line for line in lines):
            return False
        # The hook and transcript must agree on the last reply. Never infer a
        # question from punctuation, a failed tool, or an earlier user turn.
        matched_reply = False
        results = set()
        continued = False
        for line in reversed(lines):
            row = json.loads(line)
            if not isinstance(row, dict) or row.get('type') not in ('assistant', 'user'):
                continue
            message = row.get('message')
            if row.get('sessionId') != sid or row.get('isSidechain') or not isinstance(message, dict):
                return False
            if row['type'] == 'user' and row.get('isMeta') is True and row.get('turnOrigin') == 'peer':
                # A peer can start a new prompt without the user answering.
                if not matched_reply or row.get('promptId') != prompt:
                    return False
                continued = True
                prompt = None
                continue
            blocks = message.get('content')
            if not isinstance(blocks, list) or not blocks or not all(isinstance(b, dict) for b in blocks):
                return False
            if not matched_reply:
                if (row['type'] != 'assistant' or message.get('stop_reason') != 'end_turn' or
                        not any(b.get('type') == 'text' and b.get('text') == reply for b in blocks)):
                    return False
                matched_reply = True
            elif row['type'] == 'user':
                if not row.get('promptId') or (prompt and row['promptId'] != prompt):
                    return False
                prompt = row['promptId']
                for b in blocks:
                    if b.get('type') != 'tool_result':
                        return False
                    if not b.get('is_error') and b.get('tool_use_id'):
                        results.add(b['tool_use_id'])
            else:
                for b in reversed(blocks):
                    if b.get('type') == 'thinking':
                        continue
                    if b.get('type') != 'tool_use' or b.get('name') != 'mcp__ccd_turn__wrap_up':
                        continued = True
                        continue
                    args = b.get('input')
                    ask = args.get('ask') if isinstance(args, dict) else None
                    if b.get('id') not in results or not isinstance(ask, str) or not ask.strip():
                        return False
                    # The box may be the only place the question appears. If
                    # work continued, require it again in the actual reply.
                    return not continued or reply.rstrip().endswith(ask.strip())
    except (OSError, ValueError, RuntimeError, TypeError):
        pass  # Missing or changing transcript data keeps the normal completion.
    return False


def banner_kind(record):
    # A next-step box is a Stop for settling, deduplication and cancellation.
    # It asks for input without leaving an open permission dialog.
    if record['kind'] == 'complete' and record['category'] == 'input.required':
        return 'question'
    return record['kind']


def chat_url(platform, session, value):
    if not isinstance(value,str):return ''
    if platform=='Codex':
        tid=session.removeprefix('codex-')
        if re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}',tid) and value=='codex://threads/'+tid:
            return value
    elif platform=='Claude' and re.fullmatch(r'claude://claude\.ai/epitaxy/local_[A-Za-z0-9-]{1,64}',value):
        return value
    return ''


def native_jxa():
    command=['/usr/bin/osascript','-l','JavaScript']
    if sys.platform=='darwin':
        try:
            if subprocess.check_output(['/usr/sbin/sysctl','-n','hw.optional.arm64'],timeout=1).strip()==b'1':
                command=['/usr/bin/arch','-arm64']+command
        except (OSError,subprocess.SubprocessError):pass
    return command


class Delivery:
    def __init__(self, peon_dir):
        self.peon_dir=Path(peon_dir).resolve()
        self.root=self.peon_dir/'.frost-delivery'
        self.root.mkdir(mode=0o700,parents=True,exist_ok=True)
        os.chmod(self.root,0o700)
        self.db_path=self.root/'queue.sqlite'
        self.children=[]
        self.players=[]
        self.visible = {}
        self.next_visible_check = 0
        self.recent_styles = {}
        with self.database() as db:
            db.executescript('''
              CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT, sid TEXT, kind TEXT, turn TEXT,
                accepted REAL, ready REAL, expires REAL, priority INTEGER, record TEXT,
                attempt TEXT DEFAULT '', launched REAL DEFAULT 0, pid INTEGER DEFAULT 0,
                errors INTEGER DEFAULT 0);
              CREATE TABLE IF NOT EXISTS seen (identity TEXT PRIMARY KEY, accepted REAL);
              CREATE TABLE IF NOT EXISTS sessions (sid TEXT PRIMARY KEY, generation INTEGER DEFAULT 0,
                started REAL DEFAULT 0, completed REAL DEFAULT 0, prompt_started REAL DEFAULT 0, input_turn TEXT);
              CREATE TABLE IF NOT EXISTS bursts (id INTEGER PRIMARY KEY AUTOINCREMENT,
                accepted REAL, sounded INTEGER DEFAULT 0);
              CREATE TABLE IF NOT EXISTS history (id INTEGER PRIMARY KEY, timestamp REAL, record TEXT);
              CREATE TABLE IF NOT EXISTS sounds (category TEXT PRIMARY KEY, file TEXT);
            ''')
        # Serialise the check and ALTER so simultaneous hooks can upgrade safely.
        with self.database(True) as db:
            columns = {row['name'] for row in db.execute('PRAGMA table_info(sessions)')}
            if 'prompt_started' not in columns:
                db.execute('ALTER TABLE sessions ADD COLUMN prompt_started REAL DEFAULT 0')
            if 'input_turn' not in columns:
                db.execute('ALTER TABLE sessions ADD COLUMN input_turn TEXT')
        os.chmod(self.db_path,0o600)

    @contextmanager
    def database(self, transaction=False):
        db=sqlite3.connect(self.db_path,timeout=3,isolation_level=None)
        db.row_factory=sqlite3.Row
        try:
            if transaction:db.execute('BEGIN IMMEDIATE')
            yield db
            if transaction:db.commit()
        except Exception:
            if transaction:db.rollback()
            raise
        finally:db.close()

    def config_path(self, cwd):
        project=Path(cwd or '/')/'.claude/hooks/peon-ping/config.json'
        return project if project.is_file() else self.peon_dir/'config.json'

    def compatible(self, cfg, cwd, sid):
        if not enabled(read_json(self.peon_dir/'frost.json').get('delivery_enabled'),False):return False
        if not enabled(cfg.get('desktop_notifications')) or cfg.get('notification_style','overlay')!='overlay' or cfg.get('overlay_theme')!='glass':return False
        if enabled(cfg.get('notification_all_screens'),False):return False
        for key in ('headphones_only','meeting_detect','focus_detect','suppress_sound_when_tab_focused'):
            if enabled(cfg.get(key),False):return False
        if setting_number(cfg.get('silent_window_seconds'), 0) > 0:return False
        if any(cfg.get(k) for k in ('pack_rotation','path_rules','ide_rules')):return False
        for key in ('tts','mobile_notify','trainer'):
            value=cfg.get(key,{})
            if isinstance(value,dict) and enabled(value.get('enabled'),False):return False
        if os.environ.get('TMUX') or os.environ.get('TERM_PROGRAM') not in (None,'','Codex','Claude'):return False
        terminal_bundles=('com.apple.Terminal','com.googlecode.iterm2','com.mitchellh.ghostty','com.cmuxterm.app','dev.warp.Warp-Stable','org.alacritty','net.kovidgoyal.kitty','com.github.wez.wezterm')
        if os.environ.get('__CFBundleIdentifier') in terminal_bundles:return False
        state=read_json(self.peon_dir/'.state.json')
        if sid in (state.get('session_names') or {}) or os.environ.get('CLAUDE_SESSION_NAME') or Path(cwd or '/') .joinpath('.peon-label').exists():return False
        custom=cfg.get('notification_title_script','')
        if custom and 'peon-label.sh' not in custom:return False
        return True

    def quiet(self, cfg, record, now):
        if (self.peon_dir/'.paused').exists() or not enabled(cfg.get('enabled')):return True
        if not enabled((cfg.get('categories') or {}).get(record['category'])):return True
        if os.environ.get('CLAUDE_CODE_ENTRYPOINT')=='sdk-cli' and os.environ.get('PEON_ALLOW_HEADLESS')!='1':return True
        cwd=os.path.normpath(os.path.expanduser(record.get('cwd') or '/'))
        for pattern in cfg.get('exclude_dirs',[]) or []:
            pattern=os.path.normpath(os.path.expanduser(str(pattern)))
            if fnmatch.fnmatch(cwd,pattern) or (not any(c in pattern for c in '*?[') and (cwd==pattern or cwd.startswith(pattern+os.sep))):return True
        state=read_json(self.peon_dir/'.state.json')
        if enabled(cfg.get('suppress_subagent_complete')) and record['session_id'] in (state.get('subagent_sessions') or {}):return True
        if enabled(cfg.get('suppress_delegate_sessions'),False) and (record.get('permission_mode') in ('delegate','dangerouslySkipPermissions') or record['session_id'] in (state.get('agent_sessions') or [])):return True
        starts=state.get('session_start_times') or {}
        start=setting_number(starts.get(record['session_id']), 0)
        with self.database() as db:
            session=db.execute('SELECT * FROM sessions WHERE sid=?',(record['session_id'],)).fetchone()
        if session:start=max(start,session['started'])
        # Resume can replay old completions. An actual question or approval may
        # be the first thing a newly opened session needs.
        if record['kind'] in ('complete', 'idle') and start and 0 <= now-start < 3:
            # A visible ACK clears the session timer before audio is played.
            prompt = record.get('prompt_started', session['prompt_started'] if session else 0)
            if prompt <= start:
                return True
        if record['kind']=='idle' and enabled(cfg.get('suppress_idle_prompt_repeats')):
            completed=setting_number((state.get('last_task_complete') or {}).get(record['session_id']), 0)
            if session:completed=max(completed,session['completed'])
            window=setting_number(cfg.get('idle_prompt_suppress_window_seconds'), 3600)
            if completed and now-completed<window:return True
        return False

    def labels(self, payload, platform):
        sid=str(payload['session_id'])
        label = {}
        script=HERE/'peon-label.sh'
        if script.exists():
            env=dict(os.environ,CLAUDE_PEON_DIR=str(self.peon_dir),PEON_SESSION_ID=sid,
                     PEON_CWD=str(payload.get('cwd') or '/'),PEON_HOOK_EVENT=str(payload.get('hook_event_name') or ''),
                     PEON_IDE='codex' if platform=='Codex' else 'claude',PEON_SESSION_NAME='')
            if platform == 'Claude':
                registry = claude_registry_file(sid)
                state = read_json(registry) if registry else {}
                env['FROST_CLAUDE_HOST_ID'] = ''
                if (state.get('entrypoint') == 'claude-desktop' and state.get('sessionId') == sid
                        and isinstance(state.get('hostSessionId'), str)):
                    env['FROST_CLAUDE_HOST_ID'] = state['hostSessionId']
            try:
                result = subprocess.check_output(['/bin/bash', str(script), '--json'], env=env,
                                                 stderr=subprocess.DEVNULL, timeout=2)
                parsed = json.loads(result)
                if isinstance(parsed, dict):
                    label = parsed
            except (OSError, subprocess.SubprocessError, ValueError):
                pass  # Never reuse the sidecar from a different turn.
        def text(key):
            value = label.get(key)
            return re.sub(r'[\x00-\x1f]', ' ', value)[:300] if isinstance(value, str) else ''
        return dict(platform=platform,project=text('project'),chat=text('chat'),
                    click_url=chat_url(platform,sid,label.get('click_url')))

    @staticmethod
    def resolve_input(db, sid, turn=''):
        # NULL denotes resolved. An empty string is a request from a client
        # without turn IDs. A late Stop must leave other turns alone.
        db.execute("""UPDATE sessions SET input_turn=NULL
                      WHERE sid=? AND (?='' OR input_turn IN ('',?))""", (sid, turn, turn))
        db.execute("""DELETE FROM jobs WHERE sid=? AND kind IN ('permission','question')
                      AND (?='' OR turn IN ('',?))""", (sid, turn, turn))

    def observe(self, payload, now, platform=None, question=None):
        transcript=payload.get('transcript_path')
        if ('agent_id' in payload or payload.get('hook_event_name') in ('SubagentStart','SubagentStop') or
            (isinstance(transcript,str) and '/subagents/' in transcript)):return None
        sid=str(payload.get('session_id') or '')
        event=payload.get('hook_event_name')
        turn=str(payload.get('turn_id') or '')
        new_session = event == 'SessionStart' and payload.get('source') != 'compact'
        request = event == 'PermissionRequest' or (event == 'Notification' and
                  payload.get('notification_type') in ('elicitation_dialog', 'elicitation_url_dialog'))
        with self.database(True) as db:
            db.execute('INSERT OR IGNORE INTO sessions(sid) VALUES(?)',(sid,))
            if new_session:
                db.execute('UPDATE sessions SET started=?,prompt_started=0 WHERE sid=?',(now,sid))
            if event=='UserPromptSubmit':
                db.execute('UPDATE sessions SET generation=generation+1,prompt_started=? WHERE sid=?',(now,sid))
            if request and platform == 'Codex' and turn:
                identity = json.dumps([platform, sid, turn])
                if db.execute('SELECT 1 FROM seen WHERE identity=?', (identity,)).fetchone():
                    return None  # A late request for an already completed turn.
                if question and db.execute('SELECT 1 FROM seen WHERE identity IN (?,?)',
                                           ('asked:' + question, 'answered:' + question)).fetchone():
                    return None  # A replay cannot displace a newer turn's input.
            if event in ('Stop','StopFailure'):
                db.execute('UPDATE sessions SET completed=? WHERE sid=?',(now,sid))
            if new_session or event in ('UserPromptSubmit', 'SessionEnd'):
                self.resolve_input(db, sid)
            elif event in ('Stop', 'StopFailure'):
                self.resolve_input(db, sid, turn)
            elif request:
                db.execute('UPDATE sessions SET input_turn=? WHERE sid=?', (turn,sid))
                db.execute("DELETE FROM jobs WHERE sid=? AND kind IN ('permission','question') AND turn<>?", (sid,turn))
            session=dict(db.execute('SELECT * FROM sessions WHERE sid=?',(sid,)).fetchone())
            if event=='SessionEnd':db.execute('DELETE FROM sessions WHERE sid=?',(sid,))
            return session

    def admit(self, payload, platform, now=None, start_worker=True):
        now=time.time() if now is None else now
        sid=str(payload.get('session_id') or '')
        if not sid or platform not in BUNDLES:return False
        event=payload.get('hook_event_name')
        question = None
        if platform == 'Codex' and payload.get('question_id') and event in ('Notification', 'QuestionAnswered'):
            # A turn can have several questions and approvals. The blocking
            # tool's result closes just its own banner, even before Stop.
            identity = json.dumps([sid, payload.get('turn_id'), payload['question_id']])
            question = hashlib.sha256(identity.encode()).hexdigest()
            if event == 'QuestionAnswered':
                with self.database(True) as db:
                    self.remember(db, 'answered:' + question, now)
                    db.execute("""DELETE FROM jobs WHERE sid=? AND kind='question'
                                  AND json_extract(record, '$.question_key')=?""", (sid, question))
                return True
        # Only mark a Claude approval as pending after checking the live prompt.
        approval = platform == 'Claude' and event == 'PermissionRequest' and payload.get('tool_name') != 'AskUserQuestion'
        if not approval:
            session=self.observe(payload,now,platform,question)
        definition=EVENTS.get(event)
        if platform == 'Claude':
            if event in ('PreCompact','PostCompact') or (event == 'Notification' and payload.get('notification_type') == 'idle_prompt'):
                return True
            if event == 'StopFailure' and payload.get('error') in ('rate_limit','max_output_tokens'):
                definition = ('limit','resource.limit',1)
            if event == 'PermissionRequest' and payload.get('tool_name') == 'AskUserQuestion':
                definition = ('question','input.required',0)
        if event == 'Notification':
            notice = payload.get('notification_type')
            if notice in ('elicitation_dialog','elicitation_url_dialog'):
                definition = ('question','input.required',0)
            elif notice == 'idle_prompt':
                definition = ('idle','task.complete',2)
        if not definition:return False
        cwd=str(payload.get('cwd') or '/')
        config_path=self.config_path(cwd)
        cfg=read_json(config_path)
        if not self.compatible(cfg,cwd,sid):return False
        wait_started = None
        if approval:
            wait_started = claude_permission_wait(sid)
            if wait_started == 0:
                return True  # Consume automatic denials without falling back to stock Peon.
            session=self.observe(payload,now,platform)
        if session is None:
            return True
        if platform == 'Claude' and event == 'Stop' and claude_stop_asks_user(payload):
            definition = ('complete', 'input.required', 0)
        kind,category,priority=definition
        record=dict(session_id=sid,kind=kind,category=category,cwd=cwd,config_path=str(config_path),
                    permission_mode=str(payload.get('permission_mode') or ''),bundle_id=BUNDLES[platform])
        if self.quiet(cfg,record,now):return True
        record.update(self.labels(payload,platform))
        if kind in INPUT_KINDS or (platform == 'Claude' and kind == 'complete'):
            record['generation'] = session['generation']
            record['started'] = session['started']
        if kind in INPUT_KINDS:
            record['input_turn'] = session['input_turn']
        if question:
            record['question_key'] = question
        if kind == 'permission':
            record['detail'] = APPROVAL_ACTIONS.get(str(payload.get('tool_name')), '')
            if wait_started is not None:
                record['permission_wait'] = wait_started
        if kind == 'limit':
            record['detail'] = 'Rate limit' if payload.get('error') == 'rate_limit' else 'Output token cap'
        turn=str(payload.get('turn_id') or '')
        if platform=='Claude' and kind=='complete':
            elapsed=now-session['prompt_started']
            if session['prompt_started']>0 and valid_duration(elapsed) and elapsed>0:
                record['duration_seconds']=elapsed
        transcript=payload.get('transcript_path')
        if platform == 'Codex' and kind == 'complete' and turn:
            # The local turn index also works when Stop omits its rollout hint.
            home = Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex')
            if (isinstance(transcript, str) and transcript) or (home/'thread_history_1.sqlite').is_file():
                record['transcript_path'] = transcript if isinstance(transcript, str) else ''
        duplicate=False
        with self.database(True) as db:
            if kind in INPUT_KINDS:
                current = db.execute('SELECT generation,started,input_turn FROM sessions WHERE sid=?',(sid,)).fetchone()
                if current is None or any(current[key] != session[key] for key in current.keys()):
                    return True
                if question:
                    if db.execute('SELECT 1 FROM seen WHERE identity IN (?,?)',
                                  ('asked:' + question, 'answered:' + question)).fetchone():
                        return True
                    self.remember(db, 'asked:' + question, now)
            if kind=='complete':
                if platform == 'Codex' and turn:
                    # Close the race between observing Stop and committing its
                    # dedupe marker while a concurrent request looks up a title.
                    self.resolve_input(db, sid, turn)
                generation=session['generation']
                digest=payload.get('completion_hash') or hashlib.sha256(str(payload.get('last_assistant_message') or payload.get('transcript_summary') or '').encode()).hexdigest()
                identity=json.dumps([platform,sid,turn or str(generation)+':'+digest])
                if platform == 'Claude' and (turn or generation):
                    # A continuation can finish before the worker checks the first Stop.
                    # Keep the last pending Stop for the same known turn/prompt, even
                    # when both messages have exactly the same text.
                    candidates = db.execute(
                        "SELECT id,accepted,attempt,record FROM jobs WHERE sid=? AND kind='complete' AND turn=?",
                        (sid, turn)).fetchall()
                    for old in candidates:
                        prior = json.loads(old['record'])
                        if prior.get('generation') != generation:
                            continue
                        if old['accepted'] > now:
                            return True
                        if old['attempt'] and read_json(self.root/(old['attempt']+'.ack.json')).get('visible') is True:
                            continue  # The renderer has already shown this notification.
                        self.discard_claude_stop(db, old, prior)
                previous=db.execute('SELECT accepted FROM seen WHERE identity=?',(identity,)).fetchone()
                duplicate=bool(previous and (turn or now-previous['accepted']<5))
                if not duplicate:
                    self.remember(db, identity, now)
                    if platform=='Claude':
                        record['completion_identity'] = identity
                        record['prompt_started'] = session['prompt_started']
            if not duplicate:
                if category=='task.complete':
                    burst=db.execute('SELECT id,accepted FROM bursts ORDER BY id DESC LIMIT 1').fetchone()
                    if not burst or now-burst['accepted']>=2:
                        burst_id=db.execute('INSERT INTO bursts(accepted) VALUES(?)',(now,)).lastrowid
                    else:burst_id=burst['id']
                    record['burst']=burst_id
                ready = now
                if platform == 'Claude' and kind == 'complete':
                    # Stop hooks run before the client finishes deciding whether to continue.
                    ready = now + 1.25
                elif 'transcript_path' in record:
                    ready = time.time() + .2
                db.execute('INSERT INTO jobs(sid,kind,turn,accepted,ready,expires,priority,record) VALUES(?,?,?,?,?,?,?,?)',
                           (sid,kind,turn,now,ready,now+600,priority,json.dumps(record)))
        # Once committed, Peon must not become a second owner if spawn fails.
        if start_worker:
            try:self.start_worker()
            except OSError:pass
        return True

    @staticmethod
    def remember(db, identity, now):
        db.execute('INSERT OR REPLACE INTO seen VALUES(?,?)', (identity, now))
        db.execute('DELETE FROM seen WHERE identity NOT IN (SELECT identity FROM seen ORDER BY accepted DESC LIMIT 1000)')

    def start_worker(self):
        env=dict(os.environ,CLAUDE_PEON_DIR=str(self.peon_dir))
        subprocess.Popen([sys.executable,str(HERE/'frost-dispatch.py'),'worker'],env=env,
                         stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                         start_new_session=True,close_fds=True)

    def pending(self):
        with self.database() as db:
            return [dict(row) for row in db.execute('SELECT * FROM jobs ORDER BY priority,id')]

    def has_pending(self):
        with self.database() as db:
            return db.execute('SELECT 1 FROM jobs LIMIT 1').fetchone() is not None

    def history(self):
        with self.database() as db:
            return [json.loads(row['record']) for row in db.execute('SELECT record FROM history ORDER BY timestamp DESC,id DESC LIMIT 20')]

    def codex_duration(self, record, turn):
        """Resolve a completed turn by exact identity, with a bounded rollout fallback."""
        tid=record['session_id'].removeprefix('codex-')
        if not re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}',tid):return None
        try:
            home=Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex')
            index = home / 'thread_history_1.sqlite'
            if index.is_file():
                try:
                    with closing(sqlite3.connect(index.resolve().as_uri() + '?mode=ro', uri=True, timeout=.08)) as db:
                        timing = db.execute(
                            "SELECT duration_ms FROM thread_turns WHERE thread_id=? AND turn_id=? AND status='completed'",
                            (tid, turn)).fetchone()
                    if timing and type(timing[0]) is int and timing[0] >= 0:
                        return timing[0] / 1000
                except sqlite3.Error:
                    pass  # Older clients or a busy index can still have a valid rollout.
            requested=Path(record.get('transcript_path', ''))
            if not requested.is_absolute():return None
            databases=sorted(home.glob('state_*.sqlite'),key=lambda p:p.stat().st_mtime,reverse=True)
            for path in databases:
                try:
                    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=.08)) as db:
                        row=db.execute('SELECT rollout_path FROM threads WHERE id=? LIMIT 1',(tid,)).fetchone()
                except sqlite3.Error:continue
                if row:
                    if not isinstance(row[0],str) or not Path(row[0]).is_absolute() or requested.resolve()!=Path(row[0]).resolve():return None
                    break
            else:return None
            with requested.open('rb') as file:
                size=file.seek(0,os.SEEK_END)
                offset=max(0,size-256*1024)
                file.seek(offset)
                lines=file.read(256*1024).splitlines()
            for line in reversed(lines):
                try:event=json.loads(line)
                except (ValueError,RecursionError):continue  # Includes a partial first tail line.
                if not isinstance(event,dict) or event.get('type')!='event_msg':continue
                payload=event.get('payload')
                if not isinstance(payload,dict) or payload.get('type')!='task_complete' or payload.get('turn_id')!=turn:continue
                milliseconds=payload.get('duration_ms')
                if not isinstance(milliseconds,int) or isinstance(milliseconds,bool) or not valid_duration(milliseconds):return None
                return milliseconds/1000
        except (OSError,ValueError,OverflowError):pass
        return None

    def acknowledge(self, job, ack):
        if not isinstance(ack,dict) or ack.get('attempt')!=job['attempt'] or ack.get('visible') is not True:return None
        try:
            if int(ack['pid'])<=0 or (job['pid'] and ack['pid']!=job['pid']):return None
            if not (0<float(ack.get('alpha',0))<=1 and job['launched']-1<=float(ack['shown_at'])<=min(job['launched']+5,time.time()+1)):return None
            if int(ack['display'])<=0 or not 0<=int(ack['slot'])<5:return None
        except (KeyError,ValueError,TypeError):return None
        record=json.loads(job['record'])
        history={k:record[k] for k in ('platform','project','chat','session_id','click_url','bundle_id')}
        history.update(id=job['id'],timestamp=ack['shown_at'],status=banner_kind(record))
        sound=True
        with self.database(True) as db:
            if not db.execute('SELECT 1 FROM jobs WHERE id=? AND attempt=?',(job['id'],job['attempt'])).fetchone():return None
            if 'prompt_started' in record:
                db.execute('UPDATE sessions SET prompt_started=0 WHERE sid=? AND generation=? AND prompt_started=?',
                           (record['session_id'], record['generation'], record['prompt_started']))
            db.execute('INSERT OR REPLACE INTO history VALUES(?,?,?)',(job['id'],history['timestamp'],json.dumps(history)))
            db.execute('DELETE FROM history WHERE id NOT IN (SELECT id FROM history ORDER BY timestamp DESC,id DESC LIMIT 20)')
            db.execute('DELETE FROM jobs WHERE id=?',(job['id'],))
            if 'burst' in record:
                sound=db.execute('UPDATE bursts SET sounded=1 WHERE id=? AND sounded=0',(record['burst'],)).rowcount==1
            db.execute('DELETE FROM bursts WHERE id NOT IN (SELECT id FROM bursts ORDER BY id DESC LIMIT 1000) AND id NOT IN (SELECT json_extract(record,\'$.burst\') FROM jobs WHERE json_extract(record,\'$.burst\') IS NOT NULL)')
        return sound

    def sound_file(self, record, cfg):
        state=read_json(self.peon_dir/'.state.json')
        selection=(state.get('session_packs') or {}).get(record['session_id']) or (state.get('session_packs') or {}).get('default')
        pack=selection.get('pack') if isinstance(selection,dict) else selection
        pack=str(pack or cfg.get('default_pack') or cfg.get('active_pack') or 'peon')
        packs=(self.peon_dir/'packs').resolve()
        root=(packs/pack).resolve()
        if not root.is_relative_to(packs):return None
        manifest=read_json(root/'openpeon.json') or read_json(root/'manifest.json')
        candidates=[]
        disabled=((cfg.get('disabled_sounds') or {}).get(pack) or {}).get(record['category'],[])
        for entry in ((manifest.get('categories') or {}).get(record['category']) or {}).get('sounds',[]):
            ref=entry.get('file') if isinstance(entry,dict) else None
            if not isinstance(ref,str) or Path(ref).name in disabled:continue
            path=(root/ref if '/' in ref else root/'sounds'/ref).resolve()
            if path.is_relative_to(root) and path.is_file():candidates.append(str(path))
        if not candidates:return None
        with self.database(True) as db:
            last=db.execute('SELECT file FROM sounds WHERE category=?',(record['category'],)).fetchone()
            choices=[p for p in candidates if not last or p!=last['file']] or candidates
            path=random.choice(choices)
            db.execute('INSERT OR REPLACE INTO sounds VALUES(?,?)',(record['category'],path))
        return path

    def play(self, record, player_command=None):
        cfg=read_json(record['config_path'])
        if self.quiet(cfg,record,time.time()) or not self.compatible(cfg,record['cwd'],record['session_id']):return
        volume = min(1, setting_number(cfg.get('volume', .5), 0))
        if volume<=0:return
        path=self.sound_file(record,cfg)
        if not path:return
        command=player_command
        if command is None:
            effects=self.peon_dir/'scripts/peon-play'
            command=[str(effects)] if enabled(cfg.get('use_sound_effects_device'),False) and os.access(effects,os.X_OK) else ['/usr/bin/afplay']
        env=dict(os.environ,PEON_DIR=str(self.peon_dir))
        self.players=[player for player in self.players if player.poll() is None]
        for player in self.players:
            player.terminate()
            player.wait(timeout=2)
        self.players=[subprocess.Popen(command+['-v',str(volume),path],env=env,stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,close_fds=True)]

    def discard_claude_stop(self, db, job, record):
        db.execute('DELETE FROM jobs WHERE id=?', (job['id'],))
        # A later real Stop can have exactly the same final text.
        db.execute('DELETE FROM seen WHERE identity=? AND accepted=?',
                   (record.get('completion_identity'), job['accepted']))

    def superseded(self, record, registry, accepted, activity=None):
        """Check only activity in the chat that owns this banner."""
        with self.database() as db:
            if record.get('question_key') and db.execute(
                    'SELECT 1 FROM seen WHERE identity=?', ('answered:' + record['question_key'],)).fetchone():
                return True
            session = db.execute('SELECT generation,started,input_turn FROM sessions WHERE sid=?',
                                 (record['session_id'],)).fetchone()
        if session is None or session['generation'] != record['generation']:
            return True
        if 'started' in record and session['started'] != record['started']:
            return True
        # Completions expect no pending input. Requests expect their own turn.
        if session['input_turn'] != record.get('input_turn'):
            return True
        activity = activity or claude_activity(registry, record['session_id'])
        if record['platform'] == 'Claude' and record['kind'] == 'permission':
            # A second wait in the same turn can belong to a different tool.
            current = permission_wait(activity)
            return current == 0 or current != record.get('permission_wait', current)
        status, changed, _ = activity
        if record['kind'] in INPUT_KINDS:
            return changed > accepted and status in ('busy', 'idle')
        return changed > accepted and status in ('busy', 'waiting')

    def retire_resumed_banners(self):
        if not self.visible or time.monotonic() < self.next_visible_check:
            return
        self.next_visible_check = time.monotonic() + .4
        for child, (record, path, accepted) in list(self.visible.items()):
            if child.poll() is None:
                if not self.superseded(record, path, accepted):
                    continue
                child.terminate()  # Only a renderer launched and still owned by this worker.
            del self.visible[child]

    def finish_delivery(self, job, ack, record, player_command, *, recovered=False):
        sound = self.acknowledge(job, ack)
        if sound is None:
            return False
        # With five slots, skipping four recent choices gives a fresh burst
        # five distinct looks. These names never enter the history database.
        for key in ('pattern', 'tint'):
            if isinstance(ack.get(key), str):
                self.recent_styles[key] = (self.recent_styles.get(key, []) + [ack[key]])[-4:]
        self.clean_attempt(job['attempt'])
        if recovered and sound and record['platform'] == 'Claude' and record['kind'] == 'permission':
            # An earlier worker displayed the banner. Never replay its sound
            # after Claude has moved on, even if the ACK survived a crash.
            registry = claude_registry_file(record['session_id'])
            if self.superseded(record, registry, job['accepted']):
                return True
        if sound:
            try:
                self.play(record, player_command)
            except (OSError, subprocess.SubprocessError, ValueError, TypeError, sqlite3.Error):
                # This banner was shown. A failed player must never replay it
                # or strand the rest of a burst.
                pass
        return True

    def deliver_one(self, renderer_command=None, player_command=None):
        self.children=[child for child in self.children if child.poll() is None]
        now=time.time()
        with self.database(True) as db:
            db.execute('DELETE FROM jobs WHERE expires<? OR errors>=3',(now,))
            # Give fresh work a turn while an interrupted renderer still has
            # time to acknowledge. Once its grace expires it regains priority.
            row=db.execute("""SELECT * FROM jobs WHERE ready<=?
                              ORDER BY (attempt<>'' AND launched>?), priority, id LIMIT 1""",
                           (now, now - 20)).fetchone()
        if not row:return False
        job=dict(row); record=json.loads(job['record'])
        cfg=read_json(record['config_path'])
        if self.quiet(cfg,record,now) or not self.compatible(cfg,record['cwd'],record['session_id']):
            with self.database(True) as db:db.execute('DELETE FROM jobs WHERE id=?',(job['id'],))
            return False
        # A crash after native display but before queue consumption leaves its ACK.
        if job['attempt']:
            old=self.root/(job['attempt']+'.ack.json')
            ack=read_json(old)
            if ack and self.finish_delivery(job, ack, record, player_command, recovered=True):
                return True
            # The worker may have died between spawn and PID persistence.
            # Preserve every recent token long enough for its original ACK.
            if now-job['launched']<5:return False
            if job['pid']:
                try:os.kill(job['pid'],0)
                except OSError:pass
                else:
                    # Never kill a PID discovered from a saved row; just wait.
                    if now-job['launched']<20:return False
            self.clean_attempt(job['attempt'])
        registry = None
        if 'generation' in record:
            if record['platform'] == 'Claude':
                registry = claude_registry_file(record['session_id'])
            activity = claude_activity(registry, record['session_id'])
            stale = self.superseded(record, registry, job['accepted'], activity)
            settling = record['kind'] == 'complete' and activity[0] in ('busy','waiting')
            if stale or settling:
                with self.database(True) as db:
                    if record['kind'] in INPUT_KINDS:
                        db.execute('DELETE FROM jobs WHERE id=?', (job['id'],))
                    elif stale or now >= job['accepted'] + 4:
                        self.discard_claude_stop(db, job, record)
                    else:
                        # The client may still be finishing the very turn that emitted Stop.
                        db.execute('UPDATE jobs SET ready=? WHERE id=?', (min(now + 1, job['accepted'] + 4), job['id']))
                return False
        attempt=uuid.uuid4().hex
        ack_path=self.root/(attempt+'.ack.json')
        meta_path=self.root/(attempt+'.meta.json')
        if 'transcript_path' in record:
            elapsed=self.codex_duration(record,job['turn'])
            record.pop('transcript_path')
            if elapsed is not None:record['duration_seconds']=elapsed
            # Persist omission too: overflow/retry never rereads a changing log.
            with self.database(True) as db:
                if not db.execute('UPDATE jobs SET record=? WHERE id=? AND record=?',
                                  (json.dumps(record),job['id'],job['record'])).rowcount:return False
            job['record']=json.dumps(record)
        metadata={k:record[k] for k in ('platform','project','chat','click_url')}
        if self.recent_styles:
            metadata['recent_styles'] = self.recent_styles
        kind = banner_kind(record)
        if kind=='complete' and valid_duration(record.get('duration_seconds')):
            metadata['duration_seconds']=record['duration_seconds']
        atomic_json(meta_path,metadata)
        with self.database(True) as db:
            claimed=db.execute('UPDATE jobs SET attempt=?,launched=?,pid=0 WHERE id=?',(attempt,now,job['id'])).rowcount
        if claimed!=1:
            self.clean_attempt(attempt)
            return False
        job.update(attempt=attempt,launched=now)
        env=dict(os.environ,PEON_DIR=str(self.peon_dir),PEON_SESSION_ID=record['session_id'],
                 PEON_FROST_METADATA=str(meta_path),PEON_FROST_ACK_PATH=str(ack_path),PEON_FROST_ATTEMPT=attempt,
                 PEON_CLICK_COMMAND='')
        duration = 13 if kind in INPUT_KINDS else setting_number(cfg.get('notification_dismiss_seconds'), 7)
        if isinstance(duration,float) and duration.is_integer():duration=int(duration)
        color='red' if kind in ('permission','limit') else 'yellow' if kind=='idle' else 'blue'
        args=[record['platform'],color,'',str(job['id']),str(duration),record['bundle_id'],'0','',
              record.get('detail',''),str(cfg.get('notification_position') or 'top-right'),kind,'false','',
              str(enabled(cfg.get('notification_close_button'))).lower()]
        try:
            child=subprocess.Popen((renderer_command or native_jxa()+[str(HERE/'mac-overlay-frost.js')])+args,
                                   env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL,close_fds=True)
        except OSError:
            with self.database(True) as db:db.execute("UPDATE jobs SET attempt='',pid=0,ready=?,errors=errors+1 WHERE id=?",(now+5,job['id']))
            self.clean_attempt(attempt)
            return False
        self.children.append(child)
        if 'generation' in record:
            self.visible[child] = (record, registry, job['accepted'])
        job['pid']=child.pid
        with self.database(True) as db:db.execute('UPDATE jobs SET pid=? WHERE id=?',(child.pid,job['id']))
        deadline=time.monotonic()+4
        while time.monotonic()<deadline:
            with self.database() as db:
                owned=db.execute('SELECT 1 FROM jobs WHERE id=? AND attempt=?',(job['id'],attempt)).fetchone()
            if not owned:
                if child.poll() is None:child.terminate()
                self.clean_attempt(attempt)
                return False
            ack=read_json(ack_path)
            if ack:
                if child in self.visible and self.superseded(*self.visible[child]):
                    with self.database(True) as db:
                        if record['kind'] in INPUT_KINDS:
                            db.execute('DELETE FROM jobs WHERE id=?', (job['id'],))
                        else:
                            self.discard_claude_stop(db, job, record)
                    if child.poll() is None:
                        child.terminate()
                    self.clean_attempt(attempt)
                    return False
                if self.finish_delivery(job, ack, record, player_command):
                    return True
            if child.poll() is not None:break
            time.sleep(.025)
        # A slot-full exit is retryable overflow. Invalid ACK/nonzero/hang is error.
        error=ack_path.exists() or child.poll() not in (0,None)
        if child.poll() is None:
            child.terminate()  # This live Popen handle is owned by this worker.
            error=True
        with self.database(True) as db:
            db.execute("UPDATE jobs SET attempt='',pid=0,ready=?,errors=errors+? WHERE id=?",(now+(5 if error else .25),int(error),job['id']))
        self.clean_attempt(attempt)
        return False

    def clean_attempt(self, attempt):
        if re.fullmatch('[0-9a-f]{32}',attempt or ''):
            for suffix in ('.ack.json','.meta.json'):(self.root/(attempt+suffix)).unlink(missing_ok=True)

    def worker(self, renderer_command=None, player_command=None):
        with (self.root/'worker.lock').open('a') as lease:
            try:fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:return
            while True:
                self.retire_resumed_banners()
                self.children=[child for child in self.children if child.poll() is None]
                self.players=[player for player in self.players if player.poll() is None]
                pending=self.has_pending()
                if not pending and not self.children and not self.players:
                    # Release before recheck: an enqueue that saw this lease held
                    # is either visible here or will spawn the next lease holder.
                    fcntl.flock(lease,fcntl.LOCK_UN)
                    if not self.has_pending():return
                    try:fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    except BlockingIOError:return
                    continue
                if pending and len(self.children)<5:self.deliver_one(renderer_command,player_command)
                time.sleep(.1)


def main():
    os.umask(0o077)
    peon=Path(os.environ.get('CLAUDE_PEON_DIR') or Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home()/'.claude')/'hooks/peon-ping')
    operation=sys.argv[1] if len(sys.argv)>1 else 'history'
    try:
        delivery=Delivery(peon)
        if operation=='route':
            payload=json.load(sys.stdin)
            if not isinstance(payload,dict):return 10
            return 0 if delivery.admit(payload,sys.argv[2]) else 10
        if operation=='worker':delivery.worker()
        elif operation=='history':print(json.dumps(delivery.history()))
        else:return 2
    except (OSError,ValueError,TypeError,sqlite3.Error):return 10 if operation=='route' else 1
    return 0


if __name__=='__main__':sys.exit(main())
