#!/bin/bash
# Exercise only temporary installs. osascript is always stubbed: no live banners.
set -euo pipefail
TEST_PACKAGE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
python3 - "$TEST_PACKAGE" <<'PY'
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SOURCE = Path(sys.argv.pop())


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="frost-install-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.package = self.root / "package with spaces"
        self.package.mkdir()
        shutil.copy2(SOURCE / "install.sh", self.package / "install.sh")
        (self.package / "mac-overlay-frost.js").write_text("function run(argv) { return 0; }\n")
        (self.package / "peon-label.sh").write_text("#!/bin/bash\nprintf 'fixture label'\n")
        self.peon = self.root / "peon"
        (self.peon / "scripts").mkdir(parents=True)
        (self.peon / "VERSION").write_text("2.37.0\n")
        self.config = self.peon / "config.json"
        self.config.write_text(json.dumps({"overlay_theme": "jarvis", "notification_title_script": "custom-title --flag", "keep": 42}))
        self.dst = self.peon / "scripts/mac-overlay-glass.js"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.stub("osascript", "exit 0")
        self.env = dict(os.environ, CLAUDE_PEON_DIR=str(self.peon), PATH=f"{self.bin}:{os.environ['PATH']}")

    def stub(self, name, body):
        path = self.bin / name
        path.write_text(f"#!/bin/bash\n{body}\n")
        path.chmod(0o755)

    def run_install(self, *args):
        return subprocess.run(["bash", str(self.package / "install.sh"), *args], env=self.env, cwd=self.root, text=True, capture_output=True)

    def successful_install(self):
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.dst.resolve(), self.package / "mac-overlay-frost.js")

    def read_config(self):
        return json.loads(self.config.read_text())

    def test_doctor_returns_failure_for_failed_checks(self):
        result = self.run_install("--doctor")
        self.assertIn("FAIL", result.stdout)
        self.assertNotEqual(result.returncode, 0, result.stdout)

    def test_doctor_returns_success_for_healthy_install(self):
        self.successful_install()
        result = self.run_install("--doctor")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("FAIL", result.stdout)

    def test_doctor_does_not_launch_a_window(self):
        self.successful_install()
        marker = self.root / "renderer-was-called"
        self.stub("osascript", 'touch "' + str(marker) + '"; exit 17')
        result = self.run_install("--doctor")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(marker.exists(), "ordinary health checks must never start a GUI process")
        self.assertIn("visual test skipped", result.stdout)

    def test_doctor_renders_only_when_explicitly_requested(self):
        self.successful_install()
        marker = self.root / "renderer-was-called"
        self.stub("osascript", 'touch "' + str(marker) + '"; exit 0')
        result = self.run_install("--doctor", "--render")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(marker.exists())
        self.assertIn("test banner rendered", result.stdout)

    def test_doctor_rejects_unknown_options_without_a_window(self):
        self.successful_install()
        marker = self.root / "renderer-was-called"
        self.stub("osascript", 'touch "' + str(marker) + '"; exit 0')
        result = self.run_install("--doctor", "--unknown")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertFalse(marker.exists())

    def test_doctor_returns_failure_when_banner_fails(self):
        self.successful_install()
        self.stub("osascript", "exit 17")
        result = self.run_install("--doctor", "--render")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("test banner failed", result.stdout)

    def test_malformed_config_fails_before_overlay_changes(self):
        self.dst.write_text("original overlay")
        self.config.write_text("{INVALID")
        result = self.run_install()
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("installed frost", result.stdout)
        self.assertFalse(self.dst.is_symlink())
        self.assertEqual(self.dst.read_text(), "original overlay")
        self.assertEqual(self.config.read_text(), "{INVALID")

    def test_link_failure_stops_without_false_success_or_losing_overlay(self):
        self.dst.write_text("original overlay")
        self.stub("ln", "exit 23")
        result = self.run_install()
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("installed frost", result.stdout)
        self.assertEqual(self.dst.read_text(), "original overlay")
        self.assertEqual(self.read_config()["overlay_theme"], "jarvis")

    def test_uninstall_restores_original_regular_file_after_reinstall(self):
        self.dst.write_text("original custom overlay")
        self.successful_install()
        self.successful_install()
        result = self.run_install("--uninstall")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.dst.is_symlink())
        self.assertEqual(self.dst.read_text(), "original custom overlay")

    def test_uninstall_refuses_unrelated_overlay(self):
        for as_link in (False, True):
            with self.subTest(as_link=as_link):
                if self.dst.exists() or self.dst.is_symlink():
                    self.dst.unlink()
                if as_link:
                    other = self.root / "third-party.js"
                    other.write_text("third party overlay")
                    self.dst.symlink_to(other)
                else:
                    self.dst.write_text("third party overlay")
                before = self.config.read_text()
                result = self.run_install("--uninstall")
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertEqual(self.dst.is_symlink(), as_link)
                self.assertEqual(self.dst.read_text(), "third party overlay")
                self.assertEqual(self.config.read_text(), before)

    def test_uninstall_restores_prior_title_script_after_reinstall(self):
        self.successful_install()
        self.successful_install()
        result = self.run_install("--uninstall")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.read_config()["notification_title_script"], "custom-title --flag")
        self.assertEqual(self.read_config()["keep"], 42)

    def test_uninstall_restores_absent_title_key(self):
        self.config.write_text('{"keep": 42}')
        self.successful_install()
        result = self.run_install("--uninstall")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("notification_title_script", self.read_config())

    def test_uninstall_preserves_title_changed_after_install(self):
        self.successful_install()
        cfg = self.read_config()
        cfg["notification_title_script"] = "new-custom-title"
        self.config.write_text(json.dumps(cfg))
        result = self.run_install("--uninstall")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.read_config()["notification_title_script"], "new-custom-title")

    def test_title_command_works_when_package_path_contains_spaces(self):
        self.successful_install()
        result = subprocess.run(["bash", "-c", self.read_config()["notification_title_script"]], text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "fixture label")


unittest.main(verbosity=2)
PY
