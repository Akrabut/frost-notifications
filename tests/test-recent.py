#!/usr/bin/env python3
"""History/installer contracts; every destination is a temporary fixture."""
import json
import os
from pathlib import Path
import plistlib
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from contextlib import contextmanager
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
JXA = runpy.run_path(str(SOURCE / 'frost'))['native_jxa']()
FIELDS = {'id', 'timestamp', 'platform', 'project', 'chat', 'status', 'session_id', 'click_url', 'bundle_id'}
SESSION = '12345678-1234-1234-1234-123456789abc'


def row(number=1, **changes):
    item = dict(id=number, timestamp=1700000000 + number, platform='Codex', project='Useful workspace',
                chat='Review the release summary', status='complete', session_id='codex-' + SESSION,
                click_url='codex://threads/' + SESSION, bundle_id='com.openai.codex')
    item.update(changes)
    return item


@contextmanager
def no_windows():
    """Replace only the viewer process: history subprocess must still execute."""
    native_calls = []
    original = subprocess.Popen
    def launch(command, *args, **kwargs):
        if any(str(part).endswith('mac-recent-frost.js') for part in command):
            native_calls.append(command)
            return None
        return original(command, *args, **kwargs)
    with patch.object(subprocess, 'Popen', side_effect=launch):
        yield native_calls


class RecentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='frost-recent-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / 'source with spaces'
        self.source.mkdir()
        for name in ('frost', 'install-delivery.py', 'mac-recent-frost.js'):
            self.assertTrue((SOURCE / name).is_file(), 'missing recent delivery implementation: ' + name)
            shutil.copy2(SOURCE / name, self.source / name)
        (self.source / 'codex').mkdir()
        self.new_bridge = self.source / 'codex/peon-hook.sh'
        self.new_bridge.write_text('#!/bin/bash\n# candidate bridge\nexit 0\n')
        self.new_bridge.chmod(0o751)
        self.producer = self.source / 'frost-dispatch.py'
        self.producer.write_text('''#!/usr/bin/env python3
import json, os, pathlib, sys
root = pathlib.Path(os.environ['CLAUDE_PEON_DIR'])
if sys.argv[1] == 'history':
    print((root / 'producer.json').read_text())
elif sys.argv[1] == 'worker':
    (root / 'resumed').write_text('worker')
else:
    sys.exit(9)
''')
        self.producer.chmod(0o755)
        self.peon = self.root / 'peon'
        (self.peon / 'scripts').mkdir(parents=True)
        self.codex = self.root / 'codex'
        self.codex.mkdir()
        self.services = self.root / 'Services'
        self.services.mkdir()
        self.workflow = self.services / 'Frost Recent Notifications.workflow'
        self.bridge = self.codex / 'peon-hook.sh'
        self.bridge.write_text('#!/bin/bash\n# original bridge\nexit 0\n')
        self.bridge.chmod(0o640)
        self.config = self.peon / 'frost.json'
        self.config.write_text(json.dumps({'scale': 1.2, 'tint': 'random', 'custom': {'keep': True}}))
        self.config.chmod(0o640)
        self.settings = self.codex / 'config.toml'
        self.settings.write_text('[hooks]\nkeep = "registration and trust bytes"\n')
        self.env = dict(os.environ, CLAUDE_PEON_DIR=str(self.peon), CODEX_HOME=str(self.codex))

    def install(self, *arguments):
        return subprocess.run([sys.executable, str(self.source / 'install-delivery.py'),
                               '--services-dir', str(self.services), '--no-register', *arguments],
                              env=self.env, capture_output=True, text=True, timeout=10)

    def require_install(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_install_preserves_preferences_modes_and_hook_registrations(self):
        self.require_install()
        self.assertEqual(json.loads(self.config.read_text()),
                         {'scale': 1.2, 'tint': 'random', 'custom': {'keep': True}, 'delivery_enabled': True})
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o640)
        self.assertEqual(self.bridge.read_bytes(), self.new_bridge.read_bytes())
        self.assertEqual(stat.S_IMODE(self.bridge.stat().st_mode), 0o640)
        self.assertEqual(self.settings.read_text(), '[hooks]\nkeep = "registration and trust bytes"\n')
        self.assertEqual((self.peon / 'scripts/frost-dispatch.py').resolve(), self.producer)
        info = plistlib.loads((self.workflow / 'Contents/Info.plist').read_bytes())
        service = info['NSServices'][0]
        self.assertEqual(service['NSMenuItem'], {'default': 'Frost Recent Notifications'})
        self.assertEqual(service.get('NSSendTypes', []), [])
        self.assertEqual(service.get('NSReturnTypes', []), [])
        self.assertEqual(service['NSKeyEquivalent'], {'default': '^~@n'})
        document = plistlib.loads((self.workflow / 'Contents/document.wflow').read_bytes())
        command = document['actions'][0]['action']['ActionParameters']['COMMAND_STRING']
        self.assertEqual(subprocess.run(['/bin/sh', '-n'], input=command, text=True).returncode, 0)
        self.assertEqual(document['workflowMetaData']['serviceInputTypeIdentifier'], 'com.apple.Automator.nothing')
        self.assertEqual(document['workflowMetaData']['serviceProcessesInput'], 0)

    def test_service_command_preserves_custom_directories_without_caller_environment(self):
        marker = self.root / 'service-environment.json'
        (self.source / 'frost').write_text('''#!/usr/bin/env python3
import json, os, pathlib, sys
pathlib.Path(MARKER).write_text(json.dumps({
    'arguments': sys.argv[1:], 'python': sys.executable,
    'directories': {name: os.environ.get(name) for name in
                    ('CLAUDE_PEON_DIR', 'CLAUDE_CONFIG_DIR', 'CODEX_HOME')}}))
'''.replace('MARKER', repr(str(marker))))
        empty_bin = self.root / 'empty-bin'
        empty_bin.mkdir()
        for explicit_peon in (True, False):
            with self.subTest(explicit_peon=explicit_peon):
                config_dir = self.root / ("Claude config's $HOME; " + str(explicit_peon))
                peon = self.root / "Peon's $HOME; directory" if explicit_peon else config_dir / 'hooks/peon-ping'
                codex = self.root / ("Codex's $HOME; " + str(explicit_peon))
                peon.mkdir(parents=True)
                codex.mkdir()
                (peon / 'frost.json').write_text('{}')
                self.services = self.root / ('Services ' + str(explicit_peon))
                self.services.mkdir()
                self.workflow = self.services / 'Frost Recent Notifications.workflow'
                self.env.update(CLAUDE_CONFIG_DIR=str(config_dir), CODEX_HOME=str(codex))
                self.env.pop('CLAUDE_PEON_DIR', None)
                if explicit_peon:
                    self.env['CLAUDE_PEON_DIR'] = str(peon)
                self.require_install()
                document = plistlib.loads((self.workflow / 'Contents/document.wflow').read_bytes())
                command = document['actions'][0]['action']['ActionParameters']['COMMAND_STRING']
                # Services does not inherit the shell that ran the installer.
                caller = {'HOME': str(self.root), 'PATH': str(Path(sys.executable).parent)}
                result = subprocess.run(['/bin/sh', '-c', command], env=caller,
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(json.loads(marker.read_text()), {
                    'arguments': ['recent'], 'python': sys.executable,
                    'directories': {'CLAUDE_PEON_DIR': str(peon),
                                    'CLAUDE_CONFIG_DIR': str(config_dir), 'CODEX_HOME': str(codex)}})
                # The installed interpreter must also work without python3 on PATH.
                marker.unlink()
                caller['PATH'] = str(empty_bin)
                result = subprocess.run(['/bin/sh', '-c', command], env=caller,
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue(marker.is_file())

    def test_uninstall_restores_original_artifacts_and_keeps_new_preferences(self):
        original = self.bridge.read_bytes()
        self.workflow.mkdir()
        (self.workflow / 'old').write_text('existing service')
        link = self.peon / 'scripts/frost-dispatch.py'
        link.symlink_to('previous-dispatch.py')
        self.require_install()
        preferences = json.loads(self.config.read_text())
        preferences['appearance'] = 'dark'
        self.config.write_text(json.dumps(preferences))
        result = self.install('--uninstall')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.bridge.read_bytes(), original)
        self.assertEqual(stat.S_IMODE(self.bridge.stat().st_mode), 0o640)
        self.assertEqual(os.readlink(link), 'previous-dispatch.py')
        self.assertEqual((self.workflow / 'old').read_text(), 'existing service')
        self.assertEqual(json.loads(self.config.read_text()),
                         {'scale': 1.2, 'tint': 'random', 'custom': {'keep': True}, 'appearance': 'dark', 'delivery_enabled': False})

    def test_reinstall_keeps_original_backup_and_is_idempotent(self):
        original = self.bridge.read_bytes()
        self.require_install()
        private = self.peon / '.frost-delivery'
        before = {str(path.relative_to(private)): path.read_bytes() for path in private.rglob('*') if path.is_file()}
        self.require_install()
        after = {str(path.relative_to(private)): path.read_bytes() for path in private.rglob('*') if path.is_file()}
        self.assertEqual(after, before, 'reinstall must never replace an original backup with installed bytes')
        self.assertEqual(self.install('--uninstall').returncode, 0)
        self.assertEqual(self.bridge.read_bytes(), original)

    def test_uninstall_preserves_artifacts_edited_after_install(self):
        self.require_install()
        self.bridge.write_text('new user bridge\n')
        link = self.peon / 'scripts/frost-dispatch.py'
        link.unlink()
        link.write_text('new dispatcher\n')
        (self.workflow / 'Contents/Info.plist').write_text('new service\n')
        data = self.peon / '.frost-delivery/queue.sqlite'
        data.write_bytes(b'keep queue and history')
        self.assertEqual(self.install('--uninstall').returncode, 0)
        self.assertEqual(self.bridge.read_text(), 'new user bridge\n')
        self.assertEqual(link.read_text(), 'new dispatcher\n')
        self.assertEqual((self.workflow / 'Contents/Info.plist').read_text(), 'new service\n')
        self.assertEqual(data.read_bytes(), b'keep queue and history')
        self.assertFalse(json.loads(self.config.read_text())['delivery_enabled'])

    def test_delivery_can_be_reinstalled_after_owned_uninstall(self):
        original = self.bridge.read_bytes()
        self.require_install()
        self.assertEqual(self.install('--uninstall').returncode, 0)
        self.require_install()
        self.assertTrue(json.loads(self.config.read_text())['delivery_enabled'])
        self.assertEqual(self.install('--uninstall').returncode, 0)
        self.assertEqual(self.bridge.read_bytes(), original)

    def test_reinstall_refuses_user_bridge_changes_after_owned_uninstall(self):
        self.require_install()
        self.assertEqual(self.install('--uninstall').returncode, 0)
        self.bridge.write_text('user edited restored bridge\n')
        before = self.bridge.read_bytes(), self.config.read_bytes()
        result = self.install()
        self.assertNotEqual(result.returncode, 0, 'reinstall must not overwrite a changed restored artifact')
        self.assertEqual((self.bridge.read_bytes(), self.config.read_bytes()), before)

    def test_install_preserves_preferences_edited_during_service_registration(self):
        installer = runpy.run_path(str(self.source / 'install-delivery.py'))
        def registration_boundary():
            preferences = json.loads(self.config.read_text())
            preferences.update(scale=1.6, new_preference={'keep': 'changed during install'})
            self.config.write_text(json.dumps(preferences))
            self.config.chmod(0o600)
        command = [str(self.source / 'install-delivery.py'), '--services-dir', str(self.services)]
        with patch.dict(os.environ, self.env), patch.object(sys, 'argv', command), \
                patch.dict(installer['main'].__globals__, {'register_services': registration_boundary}):
            installer['main']()
        self.assertEqual(json.loads(self.config.read_text()),
                         {'scale': 1.6, 'tint': 'random', 'custom': {'keep': True},
                          'new_preference': {'keep': 'changed during install'}, 'delivery_enabled': True})
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)

    def test_uninstall_preserves_preferences_edited_before_owned_disable(self):
        self.require_install()
        installer = runpy.run_path(str(self.source / 'install-delivery.py'))
        original_read = installer['object_json']
        def read_boundary(path):
            value = original_read(path)
            if Path(path).name == 'install-state.json':
                preferences = json.loads(self.config.read_text())
                preferences.update(scale=1.7, new_preference='changed before disable')
                self.config.write_text(json.dumps(preferences))
                self.config.chmod(0o600)
            return value
        command = [str(self.source / 'install-delivery.py'), '--services-dir', str(self.services), '--no-register', '--uninstall']
        with patch.dict(os.environ, self.env), patch.object(sys, 'argv', command), \
                patch.dict(installer['main'].__globals__, {'object_json': read_boundary}):
            installer['main']()
        self.assertEqual(json.loads(self.config.read_text()),
                         {'scale': 1.7, 'tint': 'random', 'custom': {'keep': True},
                          'new_preference': 'changed before disable', 'delivery_enabled': False})
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)

    def test_missing_source_fails_before_enabling_or_changing_bridge(self):
        self.producer.unlink()
        before = self.config.read_bytes(), self.bridge.read_bytes()
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.config.read_bytes(), self.bridge.read_bytes()), before)
        self.assertFalse(self.workflow.exists())

    def test_recent_snapshot_is_bounded_private_and_contains_no_commands(self):
        payload = [row(number, message='private assistant text', tool_input='private tool input',
                       click_command='touch /tmp/never') for number in range(1, 26)]
        (self.peon / 'producer.json').write_text(json.dumps(payload))
        with patch.dict(os.environ, self.env):
            launcher = runpy.run_path(str(self.source / 'frost'))
            with no_windows() as native:
                launcher['recent']()
                command = native[0]
        snapshot = Path(command[-1])
        history = json.loads(snapshot.read_text())
        self.assertEqual(len(history), 20)
        self.assertEqual([item['id'] for item in history], list(range(25, 5, -1)))
        self.assertTrue(all(set(item) == FIELDS for item in history))
        self.assertNotIn('private assistant', snapshot.read_text())
        self.assertNotIn('/tmp/never', snapshot.read_text())
        self.assertEqual(stat.S_IMODE(snapshot.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(snapshot.parent.stat().st_mode), 0o700)
        self.assertEqual(Path(command[-2]), self.source / 'mac-recent-frost.js')
        if sys.platform == 'darwin' and subprocess.check_output(['/usr/sbin/sysctl', '-n', 'hw.optional.arm64'], text=True).strip() == '1':
            self.assertEqual(command[:3], ['/usr/bin/arch', '-arm64', '/usr/bin/osascript'])

    def test_invalid_producer_json_does_not_replace_existing_snapshot(self):
        private = self.peon / '.frost-delivery'
        private.mkdir(mode=0o700)
        snapshot = private / 'recent.json'
        snapshot.write_text('previous snapshot')
        (self.peon / 'producer.json').write_text('{}')
        with patch.dict(os.environ, self.env):
            launcher = runpy.run_path(str(self.source / 'frost'))
            with no_windows() as native:
                with self.assertRaises(ValueError):
                    launcher['recent']()
                self.assertEqual(native, [])
        self.assertEqual(snapshot.read_text(), 'previous snapshot')

    def test_resume_runs_worker_from_resolved_source_path(self):
        link = self.root / 'launcher-link'
        link.symlink_to(self.source / 'frost')
        result = subprocess.run([sys.executable, str(link), 'resume'], env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.peon / 'resumed').read_text(), 'worker')

    def test_viewer_validates_exact_urls_and_uses_origin_app_fallback(self):
        script = r'''
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const ctx = {ObjC:{import(){}}}; vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
const sid = '12345678-1234-1234-1234-123456789abc', url = 'codex://threads/' + sid;
assert.equal(ctx.frostChatURL('Codex','codex-' + sid,url),url);
assert.equal(ctx.frostChatURL('Codex','codex-other',url),'');
assert.equal(ctx.frostChatURL('Claude','cli','claude://claude.ai/epitaxy/local_abc'),'claude://claude.ai/epitaxy/local_abc');
for (const bad of [url + '?delete=1','file:///tmp/private','https://example.com','claude://code/continue?session=local_abc','claude://claude.ai/epitaxy/local_abc&prompt=send']) {
 assert.equal(ctx.frostChatURL('Codex','codex-' + sid,bad),'');
 assert.equal(ctx.frostChatURL('Claude','cli',bad),'');
}
assert.equal(ctx.frostRecentDestination({platform:'Codex',session_id:'codex-other',click_url:url,bundle_id:'bad'}).bundle,'com.openai.codex');
assert.equal(ctx.frostRecentDestination({platform:'Claude',session_id:'cli',click_url:'file:///tmp/private',bundle_id:'bad'}).bundle,'com.anthropic.claudefordesktop');
assert.equal(ctx.frostRecentDestination({platform:'unknown',click_url:'file:///tmp/private',bundle_id:'evil'}).bundle,'');
const rendered = ctx.frostRecentText({platform:'Codex', chat:'Export', project:'Codex chat', status:'permission'});
assert.equal(rendered.title,'Export');
assert.equal(rendered.context,'Codex · Approval requested');
const fallback = ctx.frostRecentText({platform:'Claude', project:'Editor', status:'question'});
assert.equal(fallback.title,'Editor');
assert.equal(fallback.context,'Claude · Input requested');
'''
        result = subprocess.run(['node', '-e', script, str(self.source / 'mac-recent-frost.js')], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(sys.platform == 'darwin' and os.environ.get('FROST_TEST_NATIVE_SERVICES') == '1', 'explicit controlled native Automator probe')
    def test_owned_workflow_loads_in_public_automator_runtime(self):
        self.require_install()
        script = '''ObjC.import('Automator'); function run(argv) {
 var error = Ref(); var w = $.AMWorkflow.alloc.initWithContentsOfURLError($.NSURL.fileURLWithPath($(argv[0])),error);
 if (!w) throw new Error('workflow cannot load: ' + error[0]);
 return JSON.stringify({count:Number(w.actions.count), parameters:ObjC.deepUnwrap(w.actions.objectAtIndex(0).parameters)});
}'''
        probe = self.root / 'workflow-probe.js'
        probe.write_text(script)
        result = subprocess.run(JXA + [str(probe), str(self.workflow)],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        loaded = json.loads(result.stdout)
        self.assertEqual(loaded['count'], 1)
        self.assertIn(str(self.source / 'frost'), loaded['parameters']['COMMAND_STRING'])
        self.assertIn('recent', loaded['parameters']['COMMAND_STRING'])

    @unittest.skipUnless(sys.platform == 'darwin' and os.environ.get('FROST_TEST_NATIVE_SERVICES') == '1', 'explicit controlled native Automator execution')
    def test_owned_workflow_executes_recent_command_in_automator(self):
        self.require_install()
        marker = self.peon / 'service-activation.json'
        (self.source / 'frost').write_text('''#!/usr/bin/env python3
import json, pathlib, sys
pathlib.Path(MARKER).write_text(json.dumps({'command': sys.argv[1], 'source': str(pathlib.Path(__file__).resolve())}))
'''.replace('MARKER', repr(str(marker))))
        result = subprocess.run(['/usr/bin/automator', str(self.workflow)], env=self.env,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(marker.is_file(), 'loaded service action must actually execute frost recent: ' + result.stdout + result.stderr)
        self.assertEqual(json.loads(marker.read_text()), {'command': 'recent', 'source': str(self.source / 'frost')})

    @unittest.skipUnless(sys.platform == 'darwin' and os.environ.get('FROST_TEST_NATIVE_SERVICES') == '1', 'explicit controlled Services dispatch probe')
    def test_owned_workflow_dispatches_recent_through_services(self):
        self.require_install()
        marker = self.peon / 'service-dispatch.json'
        (self.source / 'frost').write_text('''#!/usr/bin/env python3
import json, pathlib, sys
pathlib.Path(MARKER).write_text(json.dumps({'command': sys.argv[1], 'source': str(pathlib.Path(__file__).resolve())}))
'''.replace('MARKER', repr(str(marker))))
        unique = uuid.uuid4().hex
        name = 'Frost Controlled Service Probe ' + unique
        destination = Path.home() / 'Library/Services' / (name + '.workflow')
        self.assertFalse(destination.exists())
        probe = self.root / 'services-probe.js'
        probe.write_text('''ObjC.import('Cocoa');
ObjC.bindFunction('NSUpdateDynamicServices',['void',[]]);
ObjC.bindFunction('NSPerformService',['bool',['id','id']]);
function run(argv) {
 $.NSApplication.sharedApplication;
 $.NSUpdateDynamicServices();
 if (!argv.length) return 'refreshed';
 $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(1));
 var accepted=!!$.NSPerformService($(argv[0]),$.NSPasteboard.pasteboardWithUniqueName);
 if (argv[2]==='exit') return JSON.stringify({accepted:accepted,executed:!!$.NSFileManager.defaultManager.fileExistsAtPath($(argv[1]))});
 var deadline=$.NSProcessInfo.processInfo.systemUptime+5;
 while (!$.NSFileManager.defaultManager.fileExistsAtPath($(argv[1])) && $.NSProcessInfo.processInfo.systemUptime<deadline) {
  $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.1));
 }
 return JSON.stringify({accepted:accepted,executed:!!$.NSFileManager.defaultManager.fileExistsAtPath($(argv[1]))});
}''')
        native = JXA + [str(probe)]
        try:
            shutil.copytree(self.workflow, destination)
            info_path = destination / 'Contents/Info.plist'
            info = plistlib.loads(info_path.read_bytes())
            info.update(CFBundleIdentifier='com.peonping.frost.controlled.' + unique, CFBundleName=name)
            info['NSServices'][0]['NSMenuItem'] = {'default': name}
            info['NSServices'][0].pop('NSKeyEquivalent', None)  # Temporary probe must not claim a user's shortcut.
            info_path.write_bytes(plistlib.dumps(info))
            immediate = subprocess.run(native + [name, str(marker), 'exit'], capture_output=True, text=True, timeout=30)
            self.assertEqual(immediate.returncode, 0, immediate.stdout + immediate.stderr)
            deadline = time.monotonic() + 2
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(.05)
            print('Services caller immediate-exit evidence: ' + immediate.stdout.strip() + '; marker after external wait=' + str(marker.exists()))
            marker.unlink(missing_ok=True)
            result = subprocess.run(native + [name, str(marker)], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            dispatch = json.loads(result.stdout)
            self.assertTrue(dispatch['accepted'], 'public Services must recognize the owned temporary workflow: ' + result.stdout)
            self.assertTrue(dispatch['executed'], 'recognized Services dispatch must execute frost recent: ' + result.stdout)
            self.assertEqual(json.loads(marker.read_text()), {'command': 'recent', 'source': str(self.source / 'frost')})
        finally:
            if destination.exists():
                shutil.rmtree(destination)
            refresh = subprocess.run(native, capture_output=True, text=True, timeout=15)
            self.assertEqual(refresh.returncode, 0, refresh.stdout + refresh.stderr)

    @unittest.skipUnless(sys.platform == 'darwin' and os.environ.get('FROST_TEST_NATIVE_RECENT') == '1', 'explicit controlled native viewer probe')
    def test_native_viewer_readable_rows_focus_and_close(self):
        snapshot, report = self.root / 'recent.json', self.root / 'native-report.json'
        items = [row(number) for number in range(20, 0, -1)]
        items[7].update(chat='Export checklist', project='Studio', status='permission', click_url='')
        snapshot.write_text(json.dumps(items))
        candidate = (self.source / 'mac-recent-frost.js').read_text()
        marker = '  $.NSApp.run;'
        self.assertEqual(candidate.count(marker), 1)
        probe = '''
  ObjC.registerSubclass({name:'FrostRecentTestProbe', superclass:'NSObject', methods:{'inspect:':{types:['void',['id']], implementation:function(){
    ObjC.bindFunction('CGWindowListCopyWindowInfo',['id',['unsigned int','unsigned int']]);
    var normalWindows=ObjC.deepUnwrap($.CGWindowListCopyWindowInfo(1,0)).filter(function(w){return w.kCGWindowLayer===0 && w.kCGWindowAlpha>0;});
    var frontRank=normalWindows.findIndex(function(w){return w.kCGWindowNumber===Number(win.windowNumber);});
    var fields = rowFields.map(function(v){ return {text:ObjC.unwrap(v.stringValue), font:v.font.pointSize,
      height:v.bounds.size.height, metric:v.font.ascender-v.font.descender+v.font.leading}; });
    function query(value) {
      search.setStringValue($(value));
      search.sendActionTo(search.action, handler);
      return entries.filter(function(entry){ return !entry.view.isHidden; });
    }
    win.setContentSize($.NSMakeSize(860,415));
    var visible=query('  CHECKlist  studio ApProVal ');
    var result={count:visible.length, aboveList:heading.frame.origin.y >= scroll.frame.size.height,
      resized:entries[0].view.frame.size.width, top:scroll.contentView.bounds.origin.y};
    if (visible.length===1) {
      var item=visible[0].view, button=item.subviews.lastObject;
      result.y=item.frame.origin.y; result.tag=Number(button.tag); result.label=ObjC.unwrap(button.title);
    }
    result.none=query('no-match').length; result.message=!empty.isHidden;
    result.restored=query('').length; result.hidden=!!empty.isHidden;
    $(JSON.stringify({filtered:result,count:rows.length,fields:fields,key:!!win.isKeyWindow,active:!!$.NSApp.isActive,visible:!!win.isVisible,alpha:Number(win.alphaValue),
      policy:Number($.NSApp.activationPolicy),runningActive:!!$.NSRunningApplication.currentApplication.isActive,
      finished:!!$.NSRunningApplication.currentApplication.isFinishedLaunching,canKey:!!win.canBecomeKeyWindow,
      frontRank:frontRank,documentHeight:document.bounds.size.height,viewportHeight:scroll.contentView.bounds.size.height})).writeToFileAtomicallyEncodingError($('REPORT'),true,4,null);
    win.performClose(null);
  }}}});
  var testProbe=$.FrostRecentTestProbe.alloc.init;
  $.NSTimer.scheduledTimerWithTimeIntervalTargetSelectorUserInfoRepeats(0.8,testProbe,'inspect:',null,false);
'''.replace('REPORT', str(report))
        viewer = self.root / 'controlled-viewer.js'
        viewer.write_text(candidate.replace(marker, probe + marker))
        try:
            result = subprocess.run(JXA + [str(viewer), str(snapshot)],
                                    capture_output=True, text=True, timeout=15)
        except subprocess.TimeoutExpired as error:
            self.fail('viewer did not exit after closing: ' + str(error.stderr) + '\n' + (report.read_text() if report.exists() else 'no native report'))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        shown = json.loads(report.read_text())
        self.assertEqual(shown['count'], 20)
        filtered = shown['filtered']
        self.assertTrue(filtered['aboveList'])
        self.assertGreater(filtered.pop('resized'), 800)
        self.assertEqual(filtered, {'count':1, 'aboveList':True, 'top':0, 'y':0, 'tag':7, 'label':'Open app',
                                    'none':0, 'message':True, 'restored':20, 'hidden':True})
        self.assertTrue(shown['visible'])
        self.assertGreater(shown['alpha'], 0)
        self.assertEqual(shown['frontRank'], 0, 'explicit history window must be in front of ordinary application windows')
        self.assertTrue(shown['canKey'], 'explicit viewer can accept focus when macOS grants activation')
        self.assertGreater(shown['documentHeight'], shown['viewportHeight'])
        self.assertTrue(any('2023' in field['text'] for field in shown['fields']), 'readable timestamps')
        for field in shown['fields']:
            self.assertGreaterEqual(field['font'], 12)
            self.assertGreaterEqual(field['height'] + .5, field['metric'], field['text'])
        print('native recent evidence: ' + json.dumps({key: value for key, value in shown.items() if key != 'fields'}, sort_keys=True))


if __name__ == '__main__':
    unittest.main()
