#!/usr/bin/env python3
"""Install the owned delivery link, Codex bridge and Recent Notifications service."""
import argparse
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parent
SERVICE_NAME = 'Frost Recent Notifications'


def object_json(path):
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError(str(path) + ' must contain a JSON object')
    return value


def atomic_bytes(path, data, mode):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.frost-install.')
    try:
        with os.fdopen(fd, 'wb') as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(data); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def atomic_json(path, value, mode=0o600):
    data = (json.dumps(value, indent=2, sort_keys=True) + '\n').encode()
    if path.is_file() and not path.is_symlink() and path.read_bytes() == data:
        return
    atomic_bytes(path, data, mode)


def fingerprint(path):
    if path.is_symlink():
        return 'link:' + os.readlink(path)
    if not path.exists():
        return 'absent'
    mode = str(stat.S_IMODE(path.stat().st_mode))
    if path.is_file():
        return 'file:' + mode + ':' + hashlib.sha256(path.read_bytes()).hexdigest()
    if path.is_dir():
        digest = hashlib.sha256(mode.encode())
        for child in sorted(path.iterdir()):
            digest.update(child.name.encode() + b'\0' + fingerprint(child).encode() + b'\0')
        return 'directory:' + digest.hexdigest()
    raise ValueError('unsupported install artifact: ' + str(path))


def save_original(path, backup):
    signature = fingerprint(path)
    if signature == 'absent':
        return {'kind': 'absent', 'fingerprint': signature}
    if path.is_symlink():
        return {'kind': 'link', 'target': os.readlink(path), 'fingerprint': signature}
    if path.is_dir():
        shutil.copytree(path, backup, symlinks=True)
        kind = 'directory'
    else:
        shutil.copy2(path, backup)
        kind = 'file'
    return {'kind': kind, 'backup': str(backup), 'mode': stat.S_IMODE(path.stat().st_mode), 'fingerprint': signature}


def remove(path):
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def replace_tree(staging, destination):
    # Darwin can exchange whole populated directories atomically.
    if destination.exists() or destination.is_symlink():
        if sys.platform == 'darwin':
            rename = ctypes.CDLL(None, use_errno=True).renameatx_np
            rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
            rename.restype = ctypes.c_int
            if rename(-2, os.fsencode(staging), -2, os.fsencode(destination), 2) != 0:  # RENAME_SWAP
                raise OSError(ctypes.get_errno(), 'cannot atomically exchange workflow')
            remove(staging)
            return
        previous = destination.with_name(destination.name + '.frost-old')
        if previous.exists():
            raise ValueError('previous workflow staging path already exists')
        os.replace(destination, previous)
        try:
            os.replace(staging, destination)
        except BaseException:
            os.replace(previous, destination)
            raise
        remove(previous)
    else:
        os.replace(staging, destination)


def atomic_link(path, target):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.frost-link.')
    os.close(fd); os.unlink(name)
    staging = Path(name)
    try:
        staging.symlink_to(target)
        os.replace(staging, path)
    finally:
        if staging.is_symlink():
            staging.unlink()


def workflow_files(peon, claude_config, codex):
    command = 'exec /usr/bin/env ' + ' '.join(shlex.quote(value) for value in (
        'CLAUDE_PEON_DIR=' + str(peon), 'CLAUDE_CONFIG_DIR=' + str(claude_config),
        'CODEX_HOME=' + str(codex), sys.executable, str(SOURCE / 'frost'), 'recent')) + '\n'
    action = {
        'ActionBundlePath': '/System/Library/Automator/Run Shell Script.action',
        'ActionName': 'Run Shell Script', 'BundleIdentifier': 'com.apple.RunShellScript',
        'AMActionVersion': '2.0.3', 'Class Name': 'RunShellScriptAction',
        'ActionParameters': {'CheckedForUserDefaultShell': True, 'COMMAND_STRING': command,
                             'inputMethod': 0, 'shell': '/bin/sh', 'source': ''},
        'AMAccepts': {'Container': 'List', 'Optional': True, 'Types': ['com.apple.cocoa.string']},
        'AMProvides': {'Container': 'List', 'Types': ['com.apple.cocoa.string']},
        'UUID': 'D528CB4C-99D3-499F-991D-165BB42C219F',
        'InputUUID': '58BEE186-6F24-42A7-858F-63B85A4F3604',
        'OutputUUID': '328A3936-15AD-4076-9B82-27A4B33262FD', 'isViewVisible': False,
    }
    document = {'AMDocumentVersion': '2', 'actions': [{'action': action, 'isViewVisible': False}],
                'connectors': {}, 'workflowMetaData': {'workflowTypeIdentifier': 'com.apple.Automator.servicesMenu',
                'serviceInputTypeIdentifier': 'com.apple.Automator.nothing',
                'serviceOutputTypeIdentifier': 'com.apple.Automator.nothing', 'serviceProcessesInput': 0,
                'serviceApplicationBundleID': '', 'serviceApplicationPath': ''}}
    info = {'CFBundleIdentifier': 'com.peonping.frost.recent', 'CFBundleName': SERVICE_NAME,
            'CFBundleVersion': '1', 'NSServices': [{'NSMenuItem': {'default': SERVICE_NAME},
            'NSMessage': 'runWorkflowAsService', 'NSKeyEquivalent': {'default': '^~@n'},
            'NSSendTypes': [], 'NSReturnTypes': []}]}
    return {'Contents/Info.plist': plistlib.dumps(info), 'Contents/document.wflow': plistlib.dumps(document)}


def install_workflow(path, peon, claude_config, codex):
    staging = Path(tempfile.mkdtemp(dir=path.parent, prefix='.frost-service.'))
    try:
        staging.chmod(0o755)
        (staging / 'Contents').mkdir(mode=0o755)
        for relative, data in workflow_files(peon, claude_config, codex).items():
            atomic_bytes(staging / relative, data, 0o644)
        replace_tree(staging, path)
    finally:
        if staging.exists():
            remove(staging)


def restore(path, original):
    if original['kind'] == 'absent':
        remove(path)
    elif original['kind'] == 'link':
        atomic_link(path, original['target'])
    elif original['kind'] == 'file':
        atomic_bytes(path, Path(original['backup']).read_bytes(), original['mode'])
    else:
        staging = Path(tempfile.mkdtemp(dir=path.parent, prefix='.frost-restore.'))
        staging.rmdir()
        try:
            shutil.copytree(original['backup'], staging, symlinks=True)
            replace_tree(staging, path)
        finally:
            if staging.exists():
                remove(staging)


def register_services():
    if sys.platform == 'darwin':
        subprocess.run(['/usr/bin/osascript', '-l', 'JavaScript', '-e',
                        "ObjC.import('AppKit'); ObjC.bindFunction('NSUpdateDynamicServices', ['void', []]); $.NSUpdateDynamicServices();"], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--uninstall', action='store_true')
    parser.add_argument('--services-dir', type=Path, default=Path.home() / 'Library/Services')
    parser.add_argument('--no-register', action='store_true', help='skip public service registration for controlled fixtures')
    args = parser.parse_args()
    claude_config = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude').expanduser().absolute()
    peon = Path(os.environ.get('CLAUDE_PEON_DIR') or claude_config / 'hooks/peon-ping').expanduser().absolute()
    codex = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex').expanduser().absolute()
    services = args.services_dir.expanduser().absolute()
    destinations = {'dispatcher': peon / 'scripts/frost-dispatch.py', 'bridge': codex / 'peon-hook.sh',
                    'workflow': services / (SERVICE_NAME + '.workflow')}
    config = peon / 'frost.json'
    object_json(config)  # Validate before installing any artifact; reread at flag mutation.
    private = peon / '.frost-delivery'
    if private.is_symlink():
        raise ValueError('private installation directory must not be a symlink')
    if not args.uninstall:
        for relative in ('frost-dispatch.py', 'codex/peon-hook.sh', 'frost', 'mac-recent-frost.js'):
            if not (SOURCE / relative).is_file():
                raise ValueError('missing source artifact: ' + relative)
    if args.uninstall and not (private / 'install-state.json').exists():
        print('No owned delivery installation to remove.'); return
    private.mkdir(mode=0o700, exist_ok=True); private.chmod(0o700)
    lockfd = os.open(private / 'install.lock', os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(lockfd, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        record_path = private / 'install-state.json'
        record = object_json(record_path) if record_path.exists() else None
        paths = {name: str(path) for name, path in destinations.items()}
        if record and (record.get('paths') != paths or record.get('source') != str(SOURCE)):
            raise ValueError('saved installation ownership belongs to different source or destinations')
        if args.uninstall:
            settings = object_json(config)
            config_mode = stat.S_IMODE(config.stat().st_mode)
            if settings.get('delivery_enabled') is True:
                settings['delivery_enabled'] = False
                atomic_json(config, settings, config_mode)  # Disable before restoring hooks/link/service.
            for name, path in destinations.items():
                installed = record['installed'].get(name)
                if installed and fingerprint(path) == installed:
                    restore(path, record['original'][name])
                    record['installed'].pop(name, None)
                    atomic_json(record_path, record)
                elif installed:
                    print('Preserving changed ' + name + ': ' + str(path))
            if not args.no_register:
                register_services()
            print('Frost delivery disabled; owned unchanged artifacts restored.'); return
        for path in destinations.values():
            path.parent.mkdir(parents=True, exist_ok=True)
        if record is None:
            backups = private / 'install-backups'
            backups.mkdir(mode=0o700, exist_ok=True)
            record = {'source': str(SOURCE), 'paths': paths, 'installed': {}, 'original': {}}
            for name, path in destinations.items():
                record['original'][name] = save_original(path, backups / name)
            atomic_json(record_path, record)
        for name, path in destinations.items():
            installed = record['installed'].get(name)
            expected = installed or record['original'][name]['fingerprint']
            if fingerprint(path) != expected:
                raise ValueError('refusing to overwrite ' + name + ' changed since installation')
        atomic_link(destinations['dispatcher'], SOURCE / 'frost-dispatch.py')
        record['installed']['dispatcher'] = fingerprint(destinations['dispatcher']); atomic_json(record_path, record)
        bridge_mode = record['original']['bridge'].get('mode', stat.S_IMODE((SOURCE / 'codex/peon-hook.sh').stat().st_mode))
        atomic_bytes(destinations['bridge'], (SOURCE / 'codex/peon-hook.sh').read_bytes(), bridge_mode)
        record['installed']['bridge'] = fingerprint(destinations['bridge']); atomic_json(record_path, record)
        install_workflow(destinations['workflow'], peon, claude_config, codex)
        record['installed']['workflow'] = fingerprint(destinations['workflow']); atomic_json(record_path, record)
        if not args.no_register:
            register_services()
        settings = object_json(config)
        config_mode = stat.S_IMODE(config.stat().st_mode)
        settings['delivery_enabled'] = True
        atomic_json(config, settings, config_mode)  # Activation is always the final mutation.
        print('Frost delivery installed; recent history service configured.')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print('frost delivery install: ' + str(error), file=sys.stderr)
        sys.exit(1)
