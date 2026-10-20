#!/usr/bin/env python3
"""Exercise the production JXA slot allocator; no Cocoa windows are created."""
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest

SOURCE = Path(__file__).resolve().parents[1] / 'mac-overlay-frost.js'
JXA = ['/usr/bin/osascript', '-l', 'JavaScript']
# A translated parent Python must not make the Cocoa probe run under Rosetta.
if subprocess.run(['/usr/sbin/sysctl', '-n', 'hw.optional.arm64'],
                  capture_output=True, text=True).stdout.strip() == '1':
    JXA = ['/usr/bin/arch', '-arm64'] + JXA

class NativeSlots(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='frost-slot-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        source = SOURCE.read_text()
        source = source[:source.index('function run(argv)')]
        self.probe = self.root / 'probe.js'
        self.probe.write_text(source + r"""
function run(argv) {
  var action = argv[3];
  if (argv[6]) $('ready').writeToFileAtomicallyEncodingError($(argv[6]), true, 4, null);
  var started = Date.now();
  var lease = action === 'count' ? null : action === 'wait'
    ? frostWaitForSlot(argv[0], argv[1], Number(argv[4]))
    : frostClaimSlot(argv[0], argv[1]);
  var result = JSON.stringify({slot: lease ? lease.slot : null,
    count: action === 'count' || action === 'count-own'
      ? frostActiveSlotCount(argv[0], argv[1], lease) : null,
    elapsed: (Date.now() - started) / 1000});
  $(result).writeToFileAtomicallyEncodingError($(argv[2]), true, 4, null);
  if (argv[5] === 'hold') $.NSThread.sleepForTimeInterval(20);
  frostReleaseSlot(lease);
}
""")
        self.processes = []
        self.addCleanup(self.stop_processes)

    def stop_processes(self):
        for process in self.processes:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=3)

    def start_probe(self, action='claim', scope='display-1-top-right', hold=False,
                    wait_seconds=0, ready=False):
        result = self.root / ('result-' + str(len(self.processes)) + '.json')
        ready_path = result.with_suffix('.ready') if ready else None
        process = subprocess.Popen(JXA + [str(self.probe), str(self.root / 'slots'),
            scope, str(result), action, str(wait_seconds), 'hold' if hold else 'release',
            str(ready_path) if ready_path else ''],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.processes.append(process)
        if ready_path:
            self.await_file(process, ready_path)
        return process, result

    def await_file(self, process, path, timeout=3):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not path.exists() and process.poll() is None:
            time.sleep(.02)
        self.assertTrue(path.exists(), process.communicate(timeout=3)
            if process.poll() is not None else 'slot probe timed out')

    def probe_result(self, process, result, timeout=3):
        self.await_file(process, result, timeout)
        return json.loads(result.read_text())

    def claim(self, scope='display-1-top-right', hold=True):
        process, result = self.start_probe(scope=scope, hold=hold)
        return process, self.probe_result(process, result)['slot']

    def active_count(self, scope='display-1-top-right'):
        process, result = self.start_probe(action='count', scope=scope)
        count = self.probe_result(process, result)['count']
        process.communicate(timeout=3)
        self.assertEqual(process.returncode, 0)
        return count

    def test_concurrency_scope_and_crash_release(self):
        owners = []
        for expected in range(5):
            process, slot = self.claim()
            self.assertEqual(slot, expected)
            owners.append(process)
        _, overflow = self.claim()
        self.assertIsNone(overflow)
        _, other_screen = self.claim('display-2-top-right')
        self.assertEqual(other_screen, 0)
        _, other_corner = self.claim('display-1-bottom-left')
        self.assertEqual(other_corner, 0)
        owners[0].kill()
        owners[0].communicate(timeout=3)
        _, reclaimed = self.claim()
        self.assertEqual(reclaimed, 0, 'kernel must release slot zero even after SIGKILL')

    def test_normal_release_reuses_slot_without_removing_lock_file(self):
        first, slot = self.claim(hold=False)
        self.assertEqual(slot, 0)
        first.communicate(timeout=3)
        self.assertTrue(list((self.root / 'slots').glob('*.lock')))
        _, slot = self.claim()
        self.assertEqual(slot, 0, 'leftover lock files must not count as live windows')

    def test_active_count_excludes_stale_files_and_releases_probe_locks(self):
        first, _ = self.claim(hold=False)
        first.communicate(timeout=3)
        self.assertEqual(self.active_count(), 0)
        _, slot = self.claim()
        self.assertEqual(slot, 0, 'counting must leave an unused slot available')
        self.assertEqual(self.active_count(), 1)
        _, slot = self.claim()
        self.assertEqual(slot, 1, 'counting must release probes on all unoccupied slots')
        self.assertEqual(self.active_count(), 2)

    def test_active_count_includes_own_lease_once_and_isolates_scopes(self):
        own, result = self.start_probe(action='count-own', hold=True)
        self.assertEqual(self.probe_result(own, result)['count'], 1,
                         'the caller must count its own occupied descriptor exactly once')
        _, second_slot = self.claim()
        self.assertEqual(second_slot, 1, 'counting must not release the caller\'s own lease')
        self.claim('display-2-top-right')
        self.claim('display-1-bottom-left')
        self.assertEqual(self.active_count(), 2)
        self.assertEqual(self.active_count('display-2-top-right'), 1)
        self.assertEqual(self.active_count('display-1-bottom-left'), 1)
        own.kill()
        own.communicate(timeout=3)
        self.assertEqual(self.active_count(), 1, 'a crashed owner must disappear from the live count')

    def test_wait_claims_a_slot_released_during_its_deadline(self):
        owners = [self.claim()[0] for _ in range(5)]
        waiting, result = self.start_probe(action='wait', wait_seconds=1.5, ready=True)
        self.assertFalse(result.exists(), 'all occupied slots must initially make the caller wait')
        release = threading.Timer(.3, owners[2].kill)
        release.start()
        self.addCleanup(release.cancel)
        outcome = self.probe_result(waiting, result)
        release.join(timeout=1)
        owners[2].communicate(timeout=3)
        self.assertEqual(outcome['slot'], 2)
        self.assertGreaterEqual(outcome['elapsed'], .25)
        self.assertLess(outcome['elapsed'], 1.5)
        waiting.communicate(timeout=3)
        self.assertEqual(self.active_count(), 4)

    def test_wait_timeout_leaves_existing_owners_and_probes_unchanged(self):
        owners = [self.claim()[0] for _ in range(5)]
        for requested, minimum, maximum in [(.35, .3, .8), (50, 1.9, 2.8)]:
            with self.subTest(wait_seconds=requested):
                waiting, result = self.start_probe(action='wait', wait_seconds=requested)
                outcome = self.probe_result(waiting, result)
                self.assertIsNone(outcome['slot'])
                self.assertGreaterEqual(outcome['elapsed'], minimum)
                self.assertLess(outcome['elapsed'], maximum,
                                'even a long requested wait must respect the two-second cap')
                waiting.communicate(timeout=3)
                self.assertEqual(self.active_count(), 5)
        owners[3].kill()
        owners[3].communicate(timeout=3)
        _, slot = self.claim()
        self.assertEqual(slot, 3, 'timed-out waiters must leave no held probe locks behind')

if __name__ == '__main__': unittest.main()
