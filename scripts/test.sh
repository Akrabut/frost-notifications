#!/bin/bash
# Safe local/CI checks: no native banners, Services registration, or live Peon.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

for requirement in python3 node bash; do
  command -v "$requirement" >/dev/null 2>&1 || {
    echo "Missing requirement: $requirement (Python 3.9+ and Node 18+ are required)." >&2
    exit 1
  }
done
python3 - <<'PY'
import os
from pathlib import Path
import subprocess
import sys
import tempfile

if sys.version_info < (3, 9):
    raise SystemExit('Python 3.9 or newer is required.')
try:
    import sqlite3
except ImportError:
    raise SystemExit('Python sqlite3 support is required.')
source = Path.cwd()
with tempfile.TemporaryDirectory(prefix='frost-tests-') as temporary:
    root = Path(temporary)
    home = root / 'home'
    home.mkdir(mode=0o700)
    env = {
        'PATH': os.environ['PATH'], 'HOME': str(home), 'TMPDIR': str(root),
        'CLAUDE_CONFIG_DIR': str(home / '.claude'),
        'CLAUDE_PEON_DIR': str(home / '.claude/hooks/peon-ping'),
        'CODEX_HOME': str(home / '.codex'),
        'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUTF8': '1', 'LC_ALL': 'C',
    }
    commands = [
        ['node', '-e', "if (Number(process.versions.node.split('.')[0]) < 18) { console.error('Node 18 or newer is required.'); process.exit(1); }"],
        ['node', '--check', 'mac-overlay-frost.js'],
        ['node', '--check', 'mac-recent-frost.js'],
        ['node', '--check', 'tests/test-overlay.js'],
        ['node', 'tests/test-overlay.js'],
    ]
    commands += [['bash', '-n', name] for name in (
        'install.sh', 'peon-label.sh', 'claude/peon-hook.sh', 'codex/peon-hook.sh',
        'tests/test-install.sh', 'scripts/test.sh')]
    commands += [[sys.executable, 'tests/' + name] for name in (
        'test-label.py', 'test-delivery.py', 'test-claude-install.py',
        'test-codex-hook.py', 'test-claude-hook.py', 'test-recent.py')]
    commands += [['bash', 'tests/test-install.sh']]
    for command in commands:
        print('+ ' + ' '.join(command), flush=True)
        subprocess.run(command, cwd=source, env=env, check=True)
print('Safe checks passed. Native UI and Services probes are opt-in.')
PY
