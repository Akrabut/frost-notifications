#!/usr/bin/env python3
"""Exercise the real Claude bridge with a capture-only Peon sink."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


BRIDGE = Path(__file__).resolve().parents[1] / "claude/peon-hook.sh"


class ClaudeHookTests(unittest.TestCase):
    def test_owned_dispatch_consumes_visible_event_and_preserves_passthrough_bytes(self):
        scripts=self.peon_dir/'scripts'; scripts.mkdir()
        dispatcher=scripts/'frost-dispatch.py'
        dispatcher.write_text('import os,sys\nfrom pathlib import Path\n'
                              'Path(os.environ["BRIDGE_CAPTURE"]+".owned").write_bytes(sys.stdin.buffer.read())\n'
                              'sys.exit(0)\n')
        payload=' {"hook_event_name":"PermissionRequest", "session_id":"s", "tool_input":{"x":7}} '
        self.assertIsNone(self.send(payload))
        self.assertEqual(Path(str(self.capture)+'.owned').read_text(),payload)
        dispatcher.write_text('import sys\nsys.exit(10)\n')
        self.assertIsNotNone(self.send(payload))
        dispatcher.write_text('import sys\nsys.exit(1)\n')
        self.assertIsNotNone(self.send(payload))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="frost-claude-hook-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.peon_dir = self.root / "peon with spaces"
        self.peon_dir.mkdir()
        self.capture = self.root / "forwarded.json"
        (self.peon_dir / "peon.sh").write_text(
            '#!/bin/bash\n'
            'cat > "$BRIDGE_CAPTURE"\n'
            'printf "peon output must stay hidden"\n'
            'exit "${BRIDGE_SINK_EXIT:-0}"\n'
        )
        self.env = dict(os.environ, CLAUDE_PEON_DIR=str(self.peon_dir),
                        BRIDGE_CAPTURE=str(self.capture))
        self.env.pop("PEON_DEBUG", None)

    def send(self, payload):
        self.capture.unlink(missing_ok=True)
        raw = payload if isinstance(payload, bytes) else payload.encode()
        result = subprocess.run(["bash", str(BRIDGE)], input=raw, capture_output=True,
                                env=self.env, cwd=self.root, timeout=3)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(result.stdout, b"", "Peon stdout must not become Claude hook instructions")
        self.last_stderr = result.stderr.decode()
        return self.capture.read_bytes() if self.capture.exists() else None

    def event(self, name="Stop", **fields):
        return self.send(json.dumps(dict(
            hook_event_name=name, session_id="session-123", cwd="/repo",
            transcript_path="/repo/session-123.jsonl", **fields)))

    def test_background_tasks_suppress_stop_before_any_peon_side_effect(self):
        self.assertIsNone(self.event(background_tasks=[{
            "id": "agent-1", "type": "agent", "description": "Review source"
        }]))
        self.assertEqual(self.last_stderr, "")

    def test_scheduled_session_crons_suppress_stop(self):
        self.assertIsNone(self.event(session_crons=[{
            "id": "cron-1", "cron": "*/5 * * * *", "prompt": "Check task"
        }]))

    def test_routine_compaction_and_idle_do_not_reach_either_notification_path(self):
        scripts = self.peon_dir / "scripts"
        scripts.mkdir()
        marker = self.root / "routed"
        (scripts / "frost-dispatch.py").write_text(
            "from pathlib import Path\nPath(" + repr(str(marker)) + ").touch()\nraise SystemExit(10)")
        for name, fields in [("PreCompact", {"trigger": "auto"}), ("PreCompact", {"trigger": "manual"}),
                             ("PostCompact", {}), ("Notification", {"notification_type": "idle_prompt"})]:
            with self.subTest(name=name, fields=fields):
                self.assertIsNone(self.event(name, **fields))
                self.assertFalse(marker.exists())
        self.assertIsNotNone(self.event("Notification", notification_type="elicitation_dialog"))
        self.assertTrue(marker.exists())

    def test_final_stop_forwards_with_empty_or_absent_task_lists(self):
        self.assertIsNotNone(self.event())
        self.assertIsNotNone(self.event(background_tasks=[], session_crons=[]))

    def test_malformed_task_fields_fail_open(self):
        for field in ("background_tasks", "session_crons"):
            for value in (None, False, True, 1, "running", {"id": "task-1"}):
                with self.subTest(field=field, value=value):
                    self.assertIsNotNone(self.event(**{field: value}))

    def test_stop_hook_active_does_not_hide_a_final_response(self):
        self.assertIsNotNone(self.event(stop_hook_active=True, background_tasks=[], session_crons=[]))
        self.assertIsNone(self.event(stop_hook_active=True, background_tasks=[{"id": "agent-1"}]))

    def test_subagent_stop_and_explicit_agent_stop_are_quiet(self):
        self.assertIsNone(self.event("SubagentStop"))
        for agent_id in ("child-agent", "", None):
            with self.subTest(agent_id=agent_id):
                self.assertIsNone(self.event(agent_id=agent_id))

    def test_subagent_transcript_stop_is_quiet(self):
        self.assertIsNone(self.send(json.dumps({
            "hook_event_name": "Stop", "session_id": "session-123",
            "transcript_path": "/repo/session-123/subagents/agent-456.jsonl"
        })))
        # A project or filename containing the word is not a child transcript.
        self.assertIsNotNone(self.send(json.dumps({
            "hook_event_name": "Stop", "session_id": "session-123",
            "transcript_path": "/repo/my-subagents-project/session-123.jsonl"
        })))

    def test_subagent_start_forwards_for_pack_bookkeeping(self):
        self.assertIsNotNone(self.event("SubagentStart", agent_id="child-agent",
                                        background_tasks=[{"id": "agent-1"}]))

    def test_non_stop_events_forward_even_when_work_is_active(self):
        for event in ("PermissionRequest", "Notification", "StopFailure", "SessionStart",
                      "SessionEnd", "PostToolUseFailure", "FutureHookEvent"):
            with self.subTest(event=event):
                self.assertIsNotNone(self.event(event, background_tasks=[{"id": "agent-1"}],
                                                session_crons=[{"id": "cron-1"}]))

    def test_debug_reason_does_not_expose_payload_or_prompt(self):
        self.env["PEON_DEBUG"] = "1"
        self.assertIsNone(self.event(background_tasks=[{"id": "private-agent-id"}],
                                     last_assistant_message="private response text"))
        self.assertEqual(self.last_stderr, "peon-claude: suppressed Stop (background tasks remain)\n")
        self.assertIsNone(self.event(session_crons=[{"prompt": "private scheduled prompt"}]))
        self.assertEqual(self.last_stderr, "peon-claude: suppressed Stop (session crons remain)\n")

    def test_debug_identifies_subagent_suppression_only_when_enabled(self):
        self.env["PEON_DEBUG"] = "1"
        self.assertIsNone(self.event("SubagentStop"))
        self.assertEqual(self.last_stderr, "peon-claude: suppressed SubagentStop (child agent)\n")
        self.assertIsNone(self.event(agent_id="private-agent-id"))
        self.assertEqual(self.last_stderr, "peon-claude: suppressed Stop (child agent)\n")
        self.env["PEON_DEBUG"] = "true"
        self.assertIsNone(self.event("SubagentStop"))
        self.assertEqual(self.last_stderr, "")

    def test_large_payload_and_unknown_fields_are_forwarded_byte_for_byte(self):
        raw = json.dumps({
            "hook_event_name": "Stop", "session_id": "session-123", "cwd": "/repo",
            "permission_mode": "default", "stop_hook_active": False,
            "background_tasks": [], "session_crons": [],
            "last_assistant_message": "Task finished. " + "x" * 300_000,
            "future_metadata": {"nested": [1, None, "quoted \"text\"", "שלום"]},
        }, ensure_ascii=False, indent=2).encode() + b"\n\n"
        self.assertEqual(self.send(raw), raw)

    def test_invalid_or_nonobject_payloads_are_ignored(self):
        for raw in (b"{invalid", b"", b"[]", b"null", b'"string"', b"\xff"):
            with self.subTest(raw=raw):
                self.assertIsNone(self.send(raw))

    def test_downstream_failure_is_nonblocking_and_stdout_stays_hidden(self):
        self.env["BRIDGE_SINK_EXIT"] = "42"
        self.assertIsNotNone(self.event())

    def test_missing_peon_is_nonblocking(self):
        (self.peon_dir / "peon.sh").unlink()
        self.assertIsNone(self.event())

    def test_default_path_honors_claude_config_dir(self):
        config_dir = self.root / "custom config"
        default_peon = config_dir / "hooks/peon-ping"
        default_peon.mkdir(parents=True)
        (self.peon_dir / "peon.sh").rename(default_peon / "peon.sh")
        self.env.pop("CLAUDE_PEON_DIR")
        self.env["CLAUDE_CONFIG_DIR"] = str(config_dir)
        self.assertIsNotNone(self.event())


if __name__ == "__main__":
    unittest.main(verbosity=2)
