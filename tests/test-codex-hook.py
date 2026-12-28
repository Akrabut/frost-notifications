#!/usr/bin/env python3
"""Run the real Codex bridge with a temporary Peon sink; no notifications."""
import json
import hashlib
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest


BRIDGE = Path(__file__).resolve().parents[1] / "codex/peon-hook.sh"


class CodexHookTests(unittest.TestCase):
    def test_owned_dispatch_preserves_identity_without_upstream_delivery(self):
        scripts=self.root/'scripts'; scripts.mkdir()
        dispatcher=scripts/'frost-dispatch.py'
        dispatcher.write_text('import json,os,sys\nfrom pathlib import Path\n'
                              'Path(os.environ["BRIDGE_CAPTURE"]+".owned").write_text(sys.stdin.read())\n'
                              'sys.exit(0)\n')
        payload=dict(hook_event_name='Stop',session_id='thread-123',turn_id='turn-7',
                     cwd='/repo',transcript_path='/codex/sessions/rollout-thread-123.jsonl',
                     last_assistant_message='a private response longer than the old truncated summary'*10)
        self.assertIsNone(self.send(json.dumps(payload)))
        owned=json.loads(Path(str(self.capture)+'.owned').read_text())
        self.assertEqual(owned['turn_id'],'turn-7')
        self.assertEqual(owned.get('transcript_path'),'/codex/sessions/rollout-thread-123.jsonl')
        self.assertEqual(owned['completion_hash'],hashlib.sha256(payload['last_assistant_message'].encode()).hexdigest())
        self.assertNotIn('last_assistant_message',owned)
        dispatcher.write_text('import sys\nsys.exit(10)\n')
        self.assertEqual(self.send(json.dumps(payload)).get('transcript_path'),
                         '/codex/sessions/rollout-thread-123.jsonl')
        dispatcher.write_text('import sys\nsys.exit(1)\n')
        self.assertEqual(self.send(json.dumps(payload)).get('transcript_path'),
                         '/codex/sessions/rollout-thread-123.jsonl')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="frost-codex-hook-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.process_cwd = self.root
        self.codex_dir = self.root / "codex"
        self.codex_dir.mkdir()
        self.capture = self.root / "forwarded.json"
        (self.root / "peon.sh").write_text(
            '#!/bin/bash\ncat > "$BRIDGE_CAPTURE.tmp"\n'
            'mv "$BRIDGE_CAPTURE.tmp" "$BRIDGE_CAPTURE"\n'
            'printf "peon output must stay hidden"\n'
        )
        self.env = dict(os.environ, CLAUDE_PEON_DIR=str(self.root),
                        BRIDGE_CAPTURE=str(self.capture), CODEX_HOME=str(self.codex_dir))

    def send(self, payload):
        self.capture.unlink(missing_ok=True)
        result = subprocess.run(["bash", str(BRIDGE)], input=payload, text=True,
                                capture_output=True, env=self.env, cwd=self.process_cwd, timeout=3)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "", "Peon stdout must not become Codex hook instructions")
        deadline = time.monotonic() + 1
        while not self.capture.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        return json.loads(self.capture.read_text()) if self.capture.exists() else None

    def start(self, **fields):
        return self.send(json.dumps(dict(hook_event_name="SessionStart",
                                         session_id="thread-123", cwd="/repo", **fields)))

    def make_database(self, ids=(), name="state_5.sqlite"):
        path = self.codex_dir / name
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE threads (id TEXT PRIMARY KEY)")
            db.executemany("INSERT INTO threads (id) VALUES (?)", [(tid,) for tid in ids])
        return path

    def make_classified_database(self, sid, fields, name="state_5.sqlite"):
        path = self.codex_dir / name
        path.unlink(missing_ok=True)
        with sqlite3.connect(path) as db:
            columns = ["id"] + list(fields)
            db.execute("CREATE TABLE threads (id TEXT PRIMARY KEY" +
                       "".join(", " + column + " TEXT" for column in fields) + ")")
            db.execute("INSERT INTO threads (" + ", ".join(columns) + ") VALUES (" +
                       ", ".join("?" for _ in columns) + ")", [sid] + list(fields.values()))
        return path

    def send_context(self, event="Stop", cwd="/", sid="11111111-2222-4333-8444-555555555555"):
        return self.send(json.dumps(dict(hook_event_name=event, session_id=sid, cwd=cwd)))

    def test_codex_lifecycle_sources_become_codex_platform(self):
        for source in ("startup", "clear", "codex", "other-lifecycle-source", "", None):
            with self.subTest(source=source):
                forwarded = self.start(source=source)
                self.assertIsNotNone(forwarded)
                self.assertEqual(forwarded.get("source"), "codex")
                self.assertEqual(forwarded["session_id"], "codex-thread-123")
                self.assertEqual(forwarded["cwd"], "/repo")

    def test_missing_start_source_also_identifies_codex(self):
        forwarded = self.start()
        self.assertEqual(forwarded.get("source"), "codex")

    def test_resume_and_compact_keep_peon_lifecycle_semantics(self):
        for source in ("resume", "compact"):
            with self.subTest(source=source):
                self.assertEqual(self.start(source=source)["source"], source)

    def test_source_mapping_only_applies_to_session_start(self):
        forwarded = self.send(json.dumps(dict(hook_event_name="Stop",
                                              session_id="codex-thread-123", source="startup")))
        self.assertIsNotNone(forwarded)
        self.assertNotIn("source", forwarded)
        self.assertEqual(forwarded["session_id"], "codex-thread-123")

    def test_stop_preserves_transcript_path_and_turn_without_reading_the_file(self):
        forwarded = self.send(json.dumps(dict(hook_event_name="Stop",
                                              session_id="thread-123", turn_id="turn-7",
                                              transcript_path="/nonexistent/Codex Sessions/rollout.jsonl")))
        self.assertIsNotNone(forwarded)
        self.assertEqual(forwarded.get("transcript_path"), "/nonexistent/Codex Sessions/rollout.jsonl")
        self.assertEqual(forwarded["turn_id"], "turn-7")

    def test_stop_omits_empty_or_nonstring_transcript_path(self):
        for path in (None, "", "  ", False, 7, [], {"path": "/session.jsonl"}):
            with self.subTest(path=path):
                forwarded = self.send(json.dumps(dict(hook_event_name="Stop", session_id="thread-123",
                                                      transcript_path=path)))
                self.assertNotIn("transcript_path", forwarded)
        forwarded = self.send(json.dumps(dict(hook_event_name="Stop", session_id="thread-123")))
        self.assertNotIn("transcript_path", forwarded)

    def test_nonstop_events_omit_transcript_path(self):
        for event in ("SessionStart", "SessionEnd", "PermissionRequest"):
            with self.subTest(event=event):
                forwarded = self.send(json.dumps(dict(hook_event_name=event, session_id="thread-123",
                                                      transcript_path="/session.jsonl")))
                self.assertNotIn("transcript_path", forwarded)

    def test_only_question_tools_match_the_new_registrations(self):
        hooks = json.loads(BRIDGE.with_name('hooks.json').read_text())['hooks']
        for event, expected in [('PreToolUse', ['request_user_input']),
                                ('PostToolUse', ['request_user_input', 'request_user_input_async'])]:
            names = ['request_user_input', 'request_user_input_async', 'send_message_to_user_async',
                     'mcp__demo__request_user_input', 'request_user_input_later', 'Bash']
            groups = hooks[event]
            self.assertEqual([n for n in names if any(re.search(g['matcher'], n) for g in groups)], expected)

    def test_codex_question_events_strip_choices_and_answers(self):
        payload = dict(session_id='thread-123', turn_id='t', tool_use_id='call_1',
                       tool_name='request_user_input', hook_event_name='PreToolUse',
                       tool_input={'questions':[{'id':'q', 'question':'private question'}]})
        sync = self.send(json.dumps(payload))
        self.assertEqual((sync['hook_event_name'], sync['notification_type']), ('Notification', 'elicitation_dialog'))
        payload.update(hook_event_name='PostToolUse', tool_response='{"answers":{"q":"private answer"}}')
        answered = self.send(json.dumps(payload))
        self.assertEqual(answered['hook_event_name'], 'QuestionAnswered')
        payload.update(tool_name='request_user_input_async', tool_response='{"accepted":true}',
                       tool_input={'questions':[{'title':'private question'}]})
        sent = self.send(json.dumps(payload))
        self.assertEqual((sent['hook_event_name'], sent['notification_type']), ('Notification', 'elicitation_dialog'))
        for notice in (sync, answered, sent):
            self.assertEqual(notice['session_id'], 'codex-thread-123')
            self.assertEqual(notice['turn_id'], 't')
            self.assertEqual(notice['question_id'], 'call_1')
            self.assertNotIn('private question', str(notice))
            self.assertNotIn('private answer', str(notice))
            self.assertNotIn('tool_input', notice)
            self.assertNotIn('tool_response', notice)

    def test_codex_rejected_questions_and_progress_messages_stay_quiet(self):
        payload = dict(session_id='thread-123', turn_id='t', tool_use_id='call_1',
                       tool_name='request_user_input_async', hook_event_name='PostToolUse',
                       tool_input={'questions':[{'title':'private question'}]}, tool_response='{"accepted":true}')
        for changes in [dict(hook_event_name='PreToolUse'), dict(tool_response='{"accepted":false}'),
                        dict(tool_response='failed'), dict(tool_name='send_message_to_user_async'),
                        dict(agent_id='worker'), dict(tool_use_id='')]:
            with self.subTest(changes=changes):
                self.assertIsNone(self.send(json.dumps(dict(payload, **changes))))
        self.make_classified_database('thread-123', dict(thread_source='subagent'))
        self.assertIsNone(self.send(json.dumps(payload)))

    def test_malformed_or_nonobject_json_never_reaches_peon(self):
        for payload in ("{invalid", "", "[]", "null", '"string"'):
            with self.subTest(payload=payload):
                self.assertIsNone(self.send(payload))

    def test_agent_id_presence_suppresses_even_empty_values(self):
        for event in ("SessionStart", "Stop", "PermissionRequest"):
            for agent_id in ("child-agent", "", None):
                with self.subTest(event=event, agent_id=agent_id):
                    self.assertIsNone(self.send(json.dumps(dict(hook_event_name=event,
                                                                session_id="thread-123",
                                                                source="startup", agent_id=agent_id))))

    def test_untracked_starts_and_stops_without_context_never_reach_peon(self):
        self.make_database()
        self.process_cwd = "/"
        for event in ("SessionStart", "Stop"):
            for cwd in ("/", ""):
                with self.subTest(event=event, cwd=cwd):
                    self.assertIsNone(self.send_context(event=event, cwd=cwd))

    def test_known_root_thread_still_reaches_peon(self):
        self.make_database(ids=("11111111-2222-4333-8444-555555555555",))
        for sid in ("11111111-2222-4333-8444-555555555555", "codex-11111111-2222-4333-8444-555555555555"):
            with self.subTest(sid=sid):
                self.assertIsNotNone(self.send_context(sid=sid))

    def test_untracked_completion_with_project_context_stays_quiet_but_start_can_precede_persistence(self):
        self.make_database()
        for cwd in ("/repo", ""):
            with self.subTest(cwd=cwd):
                self.assertIsNone(self.send_context(event="Stop", cwd=cwd))
                self.assertIsNotNone(self.send_context(event="SessionStart", cwd=cwd))

    def test_saved_subagent_without_payload_agent_id_stays_quiet(self):
        sid = "11111111-2222-4333-8444-555555555555"
        fields = dict(source=json.dumps({"subagent": {"thread_spawn": {
            "parent_thread_id": "parent", "depth": 1}}}),
            thread_source="subagent", agent_path="/root/worker")
        self.make_classified_database(sid, fields)
        for event in ("SessionStart", "Stop", "PermissionRequest"):
            with self.subTest(event=event):
                self.assertIsNone(self.send_context(event=event, cwd="/repo", sid=sid))

    def test_each_persisted_subagent_marker_works_with_older_schemas(self):
        sid = "11111111-2222-4333-8444-555555555555"
        cases = [dict(thread_source="subagent"), dict(agent_path="/root/worker"), dict(source="subagent"),
                 dict(source=json.dumps({"subagent": "memory_consolidation"})),
                 dict(source=json.dumps({"subagent": {"other": "guardian"}}))]
        for fields in cases:
            with self.subTest(fields=fields):
                path = self.make_classified_database(sid, fields)
                self.assertIsNone(self.send_context(cwd="/repo", sid=sid))
                path.unlink()

    def test_saved_main_chat_with_project_context_and_older_schema_still_reaches_peon(self):
        sid = "11111111-2222-4333-8444-555555555555"
        cases = [{}, dict(source="vscode", thread_source="user", agent_path=None),
                 dict(source="vscode", thread_source="agent_created_thread"),
                 dict(source="malformed JSON", agent_path="/root")]
        for fields in cases:
            with self.subTest(fields=fields):
                path = self.make_classified_database(sid, fields)
                for event in ("SessionStart", "Stop", "PermissionRequest"):
                    self.assertIsNotNone(self.send_context(event=event, cwd="/repo", sid=sid))
                path.unlink()

    def test_permission_and_session_end_bypass_untracked_context_filter(self):
        self.make_database()
        for event in ("PermissionRequest", "SessionEnd"):
            with self.subTest(event=event):
                self.assertIsNotNone(self.send_context(event=event))

    def test_missing_unreadable_or_incompatible_database_fails_open(self):
        self.assertIsNotNone(self.send_context())
        self.assertIsNotNone(self.send_context(cwd="/repo"))
        path = self.codex_dir / "state_5.sqlite"
        path.write_text("not a SQLite database")
        self.assertIsNotNone(self.send_context())
        self.assertIsNotNone(self.send_context(cwd="/repo"))
        path.unlink()
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE incompatible_schema (id TEXT)")
        self.assertIsNotNone(self.send_context())
        self.assertIsNotNone(self.send_context(cwd="/repo"))

    def test_locked_database_fails_open_without_blocking_hook(self):
        path = self.make_database()
        with sqlite3.connect(path) as lock:
            lock.execute("BEGIN EXCLUSIVE")
            self.assertIsNotNone(self.send_context())

    def test_mixed_database_results_do_not_confirm_absence(self):
        self.make_database()
        self.make_database(ids=("11111111-2222-4333-8444-555555555555",), name="state_4.sqlite")
        self.assertIsNotNone(self.send_context())
        (self.codex_dir / "state_4.sqlite").write_text("not a SQLite database")
        self.assertIsNotNone(self.send_context())

    def test_main_chat_in_another_database_wins_over_stale_subagent_classification(self):
        sid = "11111111-2222-4333-8444-555555555555"
        self.make_classified_database(sid, dict(thread_source="subagent"))
        self.make_database(ids=(sid,), name="state_4.sqlite")
        self.assertIsNotNone(self.send_context(cwd="/repo", sid=sid))

    def test_stop_hook_active_alone_does_not_suppress_a_saved_chat(self):
        sid = "11111111-2222-4333-8444-555555555555"
        self.make_database(ids=(sid,))
        self.assertIsNotNone(self.send(json.dumps(dict(hook_event_name="Stop",
                                                      session_id=sid, cwd="/repo",
                                                      stop_hook_active=True))))

    def test_slow_peon_delivers_payload_after_hook_returns(self):
        (self.root / "peon.sh").write_text(
            '#!/bin/bash\nsleep 2\ncat > "$BRIDGE_CAPTURE.tmp"\n'
            'mv "$BRIDGE_CAPTURE.tmp" "$BRIDGE_CAPTURE"\n'
        )
        payload = json.dumps(dict(hook_event_name="PermissionRequest",
                                  session_id="thread-123", cwd="/repo",
                                  tool_name="long tool " + "x" * 100_000))
        started = time.monotonic()
        process = subprocess.Popen(["bash", str(BRIDGE)], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, env=self.env, cwd=self.process_cwd,
                                   start_new_session=True)
        stdout, stderr = process.communicate(input=payload, timeout=1.5)
        self.assertEqual(process.returncode, 0, stderr)
        self.assertEqual(stdout, "")
        self.assertLess(time.monotonic() - started, 1.5)
        # Codex may terminate the timed-out hook process group. Notification work
        # must remain in its own session after the bridge exits.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + 4
        while not self.capture.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(self.capture.exists(), "Detached Peon must still receive the event")
        self.assertEqual(json.loads(self.capture.read_text())["tool_name"],
                         "long tool " + "x" * 100_000)

    def test_peon_uses_native_arm64_when_available(self):
        arch_capture = self.root / "peon-arch.txt"
        self.env["BRIDGE_ARCH_CAPTURE"] = str(arch_capture)
        (self.root / "peon.sh").write_text(
            '#!/bin/bash\nuname -m > "$BRIDGE_ARCH_CAPTURE"\n'
            'cat > "$BRIDGE_CAPTURE.tmp"\n'
            'mv "$BRIDGE_CAPTURE.tmp" "$BRIDGE_CAPTURE"\n'
        )
        native_arm = sys.platform == "darwin" and subprocess.run(
            ["/usr/sbin/sysctl", "-n", "hw.optional.arm64"],
            capture_output=True, text=True, check=False
        ).stdout.strip() == "1"
        expected = "arm64" if native_arm else subprocess.check_output(
            ["uname", "-m"], text=True
        ).strip()
        self.assertIsNotNone(self.start())
        self.assertEqual(arch_capture.read_text().strip(), expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
