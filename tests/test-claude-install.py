#!/usr/bin/env python3
"""Exercise Claude hook installation only against temporary settings files."""
import copy
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "claude/install-hook.py"


class ClaudeInstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="frost-claude-install-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.package = self.root / "package with spaces"
        self.package.mkdir()
        self.helper = self.package / "install-hook.py"
        shutil.copy2(SOURCE, self.helper)
        self.wrapper = self.package / "peon-hook.sh"
        self.wrapper.write_text("#!/bin/bash\nexit 0\n")
        self.peon = self.root / "peon dir" / "peon.sh"
        self.settings = self.root / "settings.json"
        self.backup = self.root / ".frost-claude-hooks-backup.json"
        self.original_command = "bash " + shlex.quote(str(self.peon))
        self.original = {
            "enabledPlugins": {"keep-plugin": True},
            "hooks": {
                "SessionStart": [{"matcher": "startup|resume", "hooks": [
                    {"type": "command", "command": self.original_command,
                     "timeout": 17, "async": True, "custom": {"keep": 1}},
                    {"type": "command", "command": "bash /other/hook-handle.sh", "timeout": 9},
                ]}],
                "Stop": [{"hooks": [{"type": "command", "command": self.original_command}]}],
            },
        }
        self.write_settings(self.original)
        self.settings.chmod(0o640)
        self.env = dict(os.environ, CLAUDE_CONFIG_DIR=str(self.root),
                        CLAUDE_PEON_DIR=str(self.peon.parent))

    def write_settings(self, value):
        self.settings.write_text(json.dumps(value, indent=2) + "\n")

    def run_helper(self, *args, explicit_settings=True):
        command = [sys.executable, str(self.helper), *args]
        if explicit_settings:
            command += ["--settings", str(self.settings)]
        return subprocess.run(command, capture_output=True, text=True, env=self.env, timeout=3)

    def install(self):
        result = self.run_helper()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(self.settings.read_text())

    def test_install_changes_only_known_commands_preserving_metadata_and_mode(self):
        updated = self.install()
        expected = copy.deepcopy(self.original)
        wrapper_command = "bash " + shlex.quote(str(self.wrapper))
        expected["hooks"]["SessionStart"][0]["hooks"][0]["command"] = wrapper_command
        expected["hooks"]["Stop"][0]["hooks"][0]["command"] = wrapper_command
        self.assertEqual(updated, expected)
        self.assertNotIn("SubagentStop", updated["hooks"])
        self.assertEqual(stat.S_IMODE(self.settings.stat().st_mode), 0o640)
        self.assertTrue(self.backup.exists())
        self.assertEqual(stat.S_IMODE(self.backup.stat().st_mode), 0o600)

    def test_install_is_idempotent_and_keeps_original_backup(self):
        self.install()
        before = self.settings.read_bytes(), self.backup.read_bytes()
        self.install()
        self.assertEqual((self.settings.read_bytes(), self.backup.read_bytes()), before)

    def test_upgrades_existing_install_and_restores_unrelated_failure_hooks(self):
        original = copy.deepcopy(self.original)
        original["hooks"]["PreCompact"] = [{"hooks": [{"type": "command", "command": self.original_command}]}]
        original["hooks"]["StopFailure"] = [{"matcher":"authentication_failed","hooks":[{"type":"command","command":"unrelated"}]}]
        wrapper = "bash " + shlex.quote(str(self.wrapper))
        previous = copy.deepcopy(original)
        for groups in previous["hooks"].values():
            for group in groups:
                for hook in group["hooks"]:
                    if hook.get("command") == self.original_command:
                        hook["command"] = wrapper
        self.write_settings(previous)
        self.backup.write_text(json.dumps(dict(settings_path=str(self.settings),wrapper_command=wrapper,
                                               original_command=self.original_command,settings=original)))
        updated = self.install()
        self.assertEqual(updated["hooks"]["StopFailure"][0],original["hooks"]["StopFailure"][0])
        added = updated["hooks"]["StopFailure"][1]
        self.assertEqual(added["matcher"],"^(rate_limit|max_output_tokens)$")
        self.assertEqual(added["hooks"][0]["command"],wrapper)
        self.assertEqual(self.install(),updated)
        self.assertEqual(self.run_helper("--uninstall").returncode,0)
        self.assertEqual(json.loads(self.settings.read_text()),original)

    def test_retry_after_recording_ownership_finishes_settings_update(self):
        original = copy.deepcopy(self.original)
        original["hooks"]["PreCompact"] = [{"hooks": [{"type":"command","command":self.original_command}]}]
        self.write_settings(original)
        updated = self.install()
        # Emulate the interruption between publishing the ledger and settings.
        del updated["hooks"]["StopFailure"]
        self.write_settings(updated)
        recovered = self.install()
        self.assertEqual(len(recovered["hooks"]["StopFailure"]),1)
        self.assertEqual(self.run_helper("--uninstall").returncode,0)
        self.assertEqual(json.loads(self.settings.read_text()),original)

    def test_uninstall_keeps_user_edits_to_added_failure_group(self):
        original = copy.deepcopy(self.original)
        original["hooks"]["PreCompact"] = [{"hooks": [{"type":"command","command":self.original_command}]}]
        self.write_settings(original)
        installed = self.install()
        installed["hooks"]["StopFailure"][0]["hooks"][0]["timeout"] = 30
        self.write_settings(installed)
        self.assertEqual(self.run_helper("--uninstall").returncode,0)
        original["hooks"]["StopFailure"] = installed["hooks"]["StopFailure"]
        self.assertEqual(json.loads(self.settings.read_text()),original)

    def test_direct_and_quoted_bash_commands_are_recognized(self):
        for command in (str(self.peon), shlex.quote(str(self.peon)),
                        "bash " + shlex.quote(str(self.peon)), "/bin/bash " + shlex.quote(str(self.peon))):
            with self.subTest(command=command):
                self.backup.unlink(missing_ok=True)
                value = copy.deepcopy(self.original)
                for event in ("SessionStart", "Stop"):
                    value["hooks"][event][0]["hooks"][0]["command"] = command
                self.write_settings(value)
                updated = self.install()
                actual = updated["hooks"]["Stop"][0]["hooks"][0]["command"]
                self.assertEqual(shlex.split(actual), ["bash", str(self.wrapper)])
                result = self.run_helper("--uninstall")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(self.settings.read_text()), value)

    def test_default_settings_respects_claude_config_directory(self):
        result = self.run_helper(explicit_settings=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        command = json.loads(self.settings.read_text())["hooks"]["Stop"][0]["hooks"][0]["command"]
        self.assertEqual(shlex.split(command), ["bash", str(self.wrapper)])

    def test_known_peon_path_is_recognized_when_script_is_a_symlink(self):
        self.peon.parent.mkdir()
        target = self.root / "brew-peon.sh"
        target.write_text("#!/bin/bash\nexit 0\n")
        self.peon.symlink_to(target)
        updated = self.install()
        command = updated["hooks"]["Stop"][0]["hooks"][0]["command"]
        self.assertEqual(shlex.split(command), ["bash", str(self.wrapper)])

    def test_malformed_missing_or_nonobject_settings_fail_without_mutation(self):
        for raw in ("{invalid", "[]", "null"):
            with self.subTest(raw=raw):
                self.settings.write_text(raw)
                result = self.run_helper()
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.settings.read_text(), raw)
                self.assertFalse(self.backup.exists())
        self.settings.unlink()
        self.assertNotEqual(self.run_helper().returncode, 0)
        self.assertFalse(self.settings.exists())

    def test_unrelated_commands_and_absent_events_are_noops(self):
        commands = ["bash /other/hook-handle.sh " + shlex.quote(str(self.peon)),
                    "bash " + shlex.quote(str(self.peon)) + " --option",
                    "echo " + shlex.quote(str(self.peon))]
        value = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": command}
                                                for command in commands]}]}, "keep": True}
        self.write_settings(value)
        before = self.settings.read_bytes()
        self.install()
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertFalse(self.backup.exists())

    def test_uninstall_preserves_new_metadata_reordering_and_custom_commands(self):
        updated = self.install()
        start = updated["hooks"]["SessionStart"][0]
        start["matcher"] = "changed matcher"
        start["hooks"][0]["timeout"] = 91
        start["hooks"].reverse()
        updated["hooks"]["Stop"][0]["hooks"][0]["command"] = "bash /new/custom.sh"
        updated["new-setting"] = {"keep": True}
        self.write_settings(updated)
        expected = copy.deepcopy(updated)
        expected["hooks"]["SessionStart"][0]["hooks"][1]["command"] = self.original_command
        result = self.run_helper("--uninstall")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.settings.read_text()), expected)
        self.assertEqual(stat.S_IMODE(self.settings.stat().st_mode), 0o640)
        before = self.settings.read_bytes()
        self.assertEqual(self.run_helper("--uninstall").returncode, 0)
        self.assertEqual(self.settings.read_bytes(), before)

    def test_ambiguous_original_commands_are_refused_before_mutation(self):
        self.original["hooks"]["Stop"][0]["hooks"][0]["command"] = str(self.peon)
        self.write_settings(self.original)
        before = self.settings.read_bytes()
        self.assertNotEqual(self.run_helper().returncode, 0)
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertFalse(self.backup.exists())

    def test_uninstall_without_restore_record_does_not_guess(self):
        self.install()
        self.backup.unlink()
        before = self.settings.read_bytes()
        self.assertNotEqual(self.run_helper("--uninstall").returncode, 0)
        self.assertEqual(self.settings.read_bytes(), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
