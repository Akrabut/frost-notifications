#!/usr/bin/env python3
"""Inspect real AppKit banners in a temporary renderer; never activate or click."""
import json
import os
from pathlib import Path
import runpy
import struct
import subprocess
import tempfile
import time
import unittest
import zlib

SOURCE = Path(__file__).resolve().parents[1] / 'mac-overlay-frost.js'
SOURCE_TEXT = SOURCE.read_text()  # Every case in a run inspects the same candidate.
JXA = runpy.run_path(str(SOURCE.parent / 'frost'))['native_jxa']()
PROBE = r"""
  var fields = [], icons = [];
  function visit(v) {
    if (v.isKindOfClass($.NSTextField) && !v.isHidden && ObjC.unwrap(v.stringValue)) {
      var f = v.convertRectToView(v.bounds, card), font = v.font;
      var ink = v.cell.drawingRectForBounds(v.bounds);
      var color = v.textColor.colorUsingColorSpace($.NSColorSpace.sRGBColorSpace);
      fields.push({text: ObjC.unwrap(v.stringValue), x: f.origin.x, y: f.origin.y,
        w: f.size.width, h: f.size.height, font: font.pointSize,
        metricHeight: font.ascender - font.descender + font.leading,
        naturalWidth: v.cell.cellSize.width, contentHeight: ink.size.height,
        rgb: [color.redComponent, color.greenComponent, color.blueComponent]});
    }
    if (v.isKindOfClass($.NSImageView)) {
      var imageFrame = v.convertRectToView(v.bounds, card);
      icons.push({x: imageFrame.origin.x, y: imageFrame.origin.y,
        w: imageFrame.size.width, h: imageFrame.size.height});
    }
    var children = v.subviews;
    for (var i = 0; i < children.count; i++) visit(children.objectAtIndex(i));
  }
  visit(win.contentView);
  var stroke = progress ? $.NSColor.colorWithCGColor(progress.strokeColor).colorUsingColorSpace($.NSColorSpace.sRGBColorSpace) : null;
  var report = {fields: fields, icons: icons, width: card.bounds.size.width, height: card.bounds.size.height, scale: S,
    slot: slotLease.slot, dismissName: dismissName, source: sourceText,
    headlineFont: titleFont.pointSize, isDark: isDark, panelKey: !!win.isKeyWindow,
    appActive: !!$.NSApp.isActive, neutralAlpha: neutralFill.alphaComponent,
    pattern: typeof patternName === 'undefined' ? null : patternName, tint: tintName,
    artwork: !!illustration && illustration.some(function(path) { return path.elementCount > 0; }),
    feature: feature,
    reduceTransparency: typeof reduceTransparency === 'undefined' ? false : reduceTransparency,
    increaseContrast: typeof increaseContrast === 'undefined' ? false : increaseContrast,
    reduceMotion: typeof reduceMotion === 'undefined' ? false : reduceMotion,
    progress: progress ? {strokeEnd: progress.strokeEnd, width: progress.lineWidth,
      rgb: [stroke.redComponent, stroke.greenComponent, stroke.blueComponent], alpha: $.CGColorGetAlpha(progress.strokeColor)} : null};
  $(JSON.stringify(report)).writeToFileAtomicallyEncodingError($(envStr('FROST_TEST_REPORT')), true, 4, null);
  function finalReport() {
    if (envStr('FROST_TEST_LAST_REPORT')) {
      fields = []; icons = []; visit(win.contentView);
      $(JSON.stringify(fields)).writeToFileAtomicallyEncodingError($(envStr('FROST_TEST_LAST_REPORT')), true, 4, null);
    }
  }
  var originalClose = closeOverlay;
  closeOverlay = function() {
    $(JSON.stringify({expired: anim.expired})).writeToFileAtomicallyEncodingError($(envStr('FROST_TEST_CLOSE_INTENT')), true, 4, null);
    originalClose.apply(null, arguments);
  };
  var originalFinish = finishClose;
  finishClose = function() {
    finalReport();
    originalFinish.apply(null, arguments);
    $(JSON.stringify({expired: anim.expired, fd: slotLease.fd})).writeToFileAtomicallyEncodingError($(envStr('FROST_TEST_EXPIRY')), true, 4, null);
  };
  if (envStr('FROST_TEST_DISMISS')) $.NSTimer.scheduledTimerWithTimeIntervalTargetSelectorUserInfoRepeats(0.4, handler, 'justClose:', null, false);
"""
MOTION_PROBE = r"""
  var samples = [];
  function motionSample(event) {
    samples.push({event: event || 'tick', t: $.NSProcessInfo.processInfo.systemUptime - anim.born,
      alpha: win.alphaValue, y: win.frame.origin.y, fd: slotLease.fd,
      expired: !!anim.expired, closing: anim.closingAt !== null,
      remaining: progress ? progress.strokeEnd : null, tickInterval: tickInterval,
      ack: !!$.NSFileManager.defaultManager.fileExistsAtPath($(envStr('PEON_FROST_ACK_PATH')))});
  }
  var originalClose = closeOverlay;
  closeOverlay = function() {
    motionSample('close-request');
    originalClose.apply(null, arguments);
    motionSample('close-return');
  };
  var originalFinish = finishClose;
  finishClose = function() {
    motionSample('before-finish');
    originalFinish.apply(null, arguments);
    motionSample('finished');
    $(JSON.stringify({samples: samples, reduceMotion: reduceMotion, progress: !!progress})).writeToFileAtomicallyEncodingError($(envStr('FROST_MOTION_REPORT')), true, 4, null);
  };
  ObjC.registerSubclass({name: 'FrostMotionProbe', superclass: 'NSObject', methods: {
    'sample:': {types: ['void', ['id']], implementation: function(timer) {motionSample();}},
    'dismiss:': {types: ['void', ['id']], implementation: function(timer) {closeOverlay();}}
  }});
  var motionProbe = $.FrostMotionProbe.alloc.init;
  motionSample('initial');
  $.NSTimer.scheduledTimerWithTimeIntervalTargetSelectorUserInfoRepeats(0.01, motionProbe, 'sample:', null, true);
  var closeDelay = Number(envStr('FROST_MOTION_CLOSE'));
  if (closeDelay > 0) $.NSTimer.scheduledTimerWithTimeIntervalTargetSelectorUserInfoRepeats(closeDelay, motionProbe, 'dismiss:', null, false);
"""
TITLE = 'Review the release summary and refine the export workflow for the next iteration'
CASES = [
    ('codex-light', 'Codex', 'light', 'doodles', TITLE, None),
    ('codex-dark', 'Codex', 'dark', 'contours', TITLE, None),
    ('claude-light', 'Claude', 'light', 'grain', TITLE, None),
    ('claude-dark', 'Claude', 'dark', 'doodles', TITLE, None),
    ('word-emoji', 'Codex', 'dark', 'grain', 'Antidisestablishmentarianism' * 4 + ' 👩🏽‍💻✨', None),
    ('short-title', 'Codex', 'dark', 'studio', 'Check audio sync', None),
    ('cjk-title', 'Claude', 'dark', 'garden', '最新のプロジェクトの字幕を確認して正しいタイミングで配置する', None),
    ('missing-metadata', None, 'light', 'none', '', None),
    ('reduce-transparency', 'Codex', 'dark', 'studio', TITLE, 'ReduceTransparency'),
    ('increase-contrast', 'Claude', 'light', 'illustrated', TITLE, 'IncreaseContrast'),
    ('random-dark', 'Codex', 'dark', 'waves', TITLE, None),
    ('random-light', 'Codex', 'light', 'prism', TITLE, None),
    ('repeated-completion', 'Codex', 'dark', 'none', TITLE, None),
    ('duration-codex', 'Codex', 'dark', 'orbit', TITLE, None),
    ('duration-claude', 'Claude', 'light', 'garden', 'Check the updated captions', None),
    ('question', 'Claude', 'dark', 'doodles', TITLE, None),
    ('rate-limit', 'Claude', 'dark', 'doodles', TITLE, None),
    ('output-limit', 'Claude', 'light', 'doodles', TITLE, None),
    ('duration-input', 'Claude', 'dark', 'doodles', TITLE, None),
]


class NativeUI(unittest.TestCase):
    def test_ordinary_card_is_visible_promptly(self):
        with tempfile.TemporaryDirectory(prefix='frost-prompt-native-') as temporary:
            root=Path(temporary)
            env={key:value for key,value in os.environ.items() if not key.startswith('PEON_') and key!='__CFBundleIdentifier'}
            env.update(PEON_DIR=str(root),PEON_SESSION_ID='prompt-native',
                       PEON_FROST_ACK_PATH=str(root/'ack.json'),PEON_FROST_ATTEMPT='ordinary-seven')
            child=subprocess.Popen(JXA+[str(SOURCE),'Codex','blue','','903','7','com.openai.codex','0','','',
                                        'top-right','complete','false','','true'],env=env,
                                   stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
            try:
                deadline=time.monotonic()+3
                while not (root/'ack.json').exists() and child.poll() is None and time.monotonic()<deadline:time.sleep(.01)
                self.assertTrue((root/'ack.json').exists(),'ordinary seven-second card must appear before the final fade-out')
                ack=json.loads((root/'ack.json').read_text())
                self.assertTrue(ack['visible'])
                self.assertGreaterEqual(ack['alpha'],.99)
            finally:
                if child.poll() is None:child.terminate()
                child.communicate(timeout=5)

    def test_owned_ack_and_frozen_metadata(self):
        with tempfile.TemporaryDirectory(prefix='frost-owned-native-') as temporary:
            root=Path(temporary)
            (root/'.label-parts').mkdir()
            (root/'.label-parts/codex-owned.json').write_text('{"platform":"Codex","chat":"Later sidecar title"}')
            (root/'frozen.json').write_text(json.dumps(dict(platform='Codex', chat='Frozen accepted title',
                project='Fixture', recent_styles={'pattern':['doodles', 'orbit', 'garden', 'studio'],
                                                   'tint':['slate', 'plum', 'forest', 'ocean']})))
            (root/'frost.json').write_text('{"appearance":"dark","tint":"random","pattern":"illustrated"}')
            marker='  $.NSApp.run;'
            renderer=root/'renderer.js'
            probe="\n  $(JSON.stringify({title:titleText,key:!!win.isKeyWindow,active:!!$.NSApp.isActive})).writeToFileAtomicallyEncodingError($(envStr('FROST_OWNED_REPORT')),true,4,null);\n"
            # Roll zero would repeat both values without the worker's prior style.
            source = SOURCE_TEXT.replace('\n', '\nMath.random = function() { return 0; };\n', 1)
            renderer.write_text(source.replace(marker,probe+marker))
            env=dict({k:v for k,v in os.environ.items() if not k.startswith('PEON_')},PEON_DIR=str(root),PEON_SESSION_ID='codex-owned',
                     PEON_FROST_METADATA=str(root/'frozen.json'),PEON_FROST_ACK_PATH=str(root/'ack.json'),
                     PEON_FROST_ATTEMPT='fixture-token',FROST_OWNED_REPORT=str(root/'report.json'))
            started=time.time()
            child=subprocess.Popen(JXA+[str(renderer),'Codex','blue','','901','.5','com.openai.codex','0','','',
                                        'top-right','complete','false','','true'],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            try:out,err=child.communicate(timeout=15)
            finally:
                if child.poll() is None:child.kill();child.communicate()
            self.assertEqual(child.returncode,0,out+err)
            self.assertTrue((root/'ack.json').exists(),'native renderer must acknowledge actual display')
            ack=json.loads((root/'ack.json').read_text())
            self.assertEqual(ack['attempt'],'fixture-token')
            self.assertEqual((ack['pattern'], ack['tint']), ('waves', 'ember'))
            self.assertEqual(ack['pid'],child.pid)
            self.assertTrue(ack['visible'])
            self.assertGreater(ack['alpha'],0)
            self.assertGreaterEqual(ack['shown_at'],started)
            report=json.loads((root/'report.json').read_text())
            self.assertEqual(report['title'],'Frozen accepted title')
            self.assertFalse(report['key'] or report['active'])

    def probe(self, name, platform, appearance, pattern, title, accessibility, sibling_duration=None, explicit_dismiss=False):
        with tempfile.TemporaryDirectory(prefix='frost-ui-test-') as temporary:
            root = Path(temporary)
            for directory in ['.label-parts', '.frost-slots']:
                (root / directory).mkdir()
            session = '00000000-0000-4000-8000-000000000001'
            (root / 'frost.json').write_text(json.dumps({'appearance': appearance, 'pattern': pattern, 'tint': 'aurora'}))
            if platform:
                metadata = {'platform': platform, 'project': 'Example workspace with a long descriptive project name', 'chat': title}
                if name.startswith('duration-'):
                    metadata['duration_seconds'] = 134.4
                    settings = json.loads((root / 'frost.json').read_text())
                    settings['scale'] = 1.1
                    settings['accents'] = {platform: [.22, .53, .75]}
                    (root / 'frost.json').write_text(json.dumps(settings))
                (root / '.label-parts' / (session + '.json')).write_text(json.dumps(metadata))
            source = SOURCE_TEXT
            if name.startswith('random-'):
                (root / 'frost.json').write_text(json.dumps({'appearance': appearance, 'pattern': pattern, 'tint': 'random'}))
                source = source.replace('\n', '\nMath.random = function() { return 0.999; };\n', 1)
            marker = '  $.NSApp.run;'
            self.assertEqual(source.count(marker), 1, 'native inspection requires one unambiguous run-loop insertion point')
            if accessibility:
                property_read = '$.NSWorkspace.sharedWorkspace.accessibilityDisplayShould' + accessibility
                self.assertLessEqual(source.count(property_read), 1, 'simulate only the single native property read')
                source = source.replace(property_read, 'true')
            renderer = root / 'renderer.js'
            renderer.write_text(source.replace(marker, PROBE + '\n' + marker))
            report, snapshot, expiry, intent = root / 'report.json', root / 'snapshot.png', root / 'expiry.json', root / 'close-intent.json'
            env = {key: value for key, value in os.environ.items() if not key.startswith('PEON_') and key != '__CFBundleIdentifier'}
            env.update(PEON_DIR=str(root), PEON_SESSION_ID=session, PEON_FROST_DEBUG='1',
                       PEON_FROST_SNAPSHOT=str(snapshot), FROST_TEST_REPORT=str(report), FROST_TEST_EXPIRY=str(expiry),
                       FROST_TEST_CLOSE_INTENT=str(intent),
                       FROST_TEST_DISMISS='1' if explicit_dismiss else '')
            if name == 'codex-dark':  # The environment override must beat the file.
                env['PEON_FROST_PATTERN'] = pattern
                (root / 'frost.json').write_text(json.dumps({'appearance': 'light', 'pattern': 'none', 'tint': 'none'}))
                env['PEON_FROST_APPEARANCE'] = appearance
            args = ['Codex', 'yellow' if platform == 'Claude' else 'blue', '', '0', '1', '', '0', '',
                    'Sanitized local preview with useful detail' if platform else '', 'bottom-left',
                    'permission' if platform == 'Claude' else 'complete', 'false', '0', 'true']
            if name in ('duration-codex', 'duration-claude'):
                args[10] = 'complete'
            if name == 'question':
                args[10] = 'question'
            if name in ('rate-limit', 'output-limit'):
                args[8] = 'Rate limit' if name == 'rate-limit' else 'Output token cap'
                args[10] = 'limit'
            if name == 'repeated-completion':
                args[0] = '(100000000000000000000) Codex'
                sibling_duration = 3.5
            processes = []
            try:
                if sibling_duration:
                    sibling_report, sibling_expiry = root / 'sibling-report.json', root / 'sibling-expiry.json'
                    sibling_env = dict(env, FROST_TEST_REPORT=str(sibling_report), FROST_TEST_EXPIRY=str(sibling_expiry),
                                       FROST_TEST_CLOSE_INTENT=str(root / 'sibling-close-intent.json'),
                                       FROST_TEST_LAST_REPORT=str(root / 'sibling-last.json'),
                                       PEON_FROST_SNAPSHOT=str(root / 'sibling.png'), FROST_TEST_DISMISS='')
                    sibling_args = args.copy()
                    sibling_args[4] = str(sibling_duration)
                    sibling = subprocess.Popen(JXA + [str(renderer)] + sibling_args, env=sibling_env,
                                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                    processes.append(sibling)
                    deadline = time.monotonic() + 15
                    while not sibling_report.exists() and sibling.poll() is None and time.monotonic() < deadline:
                        time.sleep(.01)
                    self.assertTrue(sibling_report.exists(), 'matching sibling must register its observer before the short banner starts')
                process = subprocess.Popen(JXA + [str(renderer)] + args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                processes.insert(0, process)
                outputs = [child.communicate(timeout=15) for child in processes]
            except subprocess.TimeoutExpired:
                self.fail('native banner exceeded 15 seconds')
            finally:
                for child in processes:
                    if child.poll() is None:
                        child.kill()
                    child.communicate()
            stdout, stderr = outputs[0]
            self.assertEqual(process.returncode, 0, stdout + stderr)
            self.assertTrue(report.exists(), stdout + stderr)
            if explicit_dismiss:
                self.assertTrue(intent.exists(), 'explicit dismissal must enter the actual close path')
                self.assertEqual(json.loads(intent.read_text()), {'expired': False})
            else:
                self.assertTrue(expiry.exists(), 'countdown expiry must finish the close path, not rely on the safety timer')
                self.assertEqual(json.loads(expiry.read_text()), {'expired': True, 'fd': -1})
            if sibling_duration:
                self.assertEqual(processes[1].returncode, 0, ''.join(outputs[1]))
                self.assertTrue(sibling_report.exists(), ''.join(outputs[1]))
                first, second = json.loads(report.read_text()), json.loads(sibling_report.read_text())
                self.assertNotEqual(first['slot'], second['slot'], 'both native banners must own independent concurrent slots')
                self.assertEqual(first['dismissName'], second['dismissName'])
                self.assertFalse(second['panelKey'] or second['appActive'])
                if explicit_dismiss:
                    self.assertTrue(sibling_expiry.exists(), 'matching sibling must finish its dismissal fade')
                    self.assertEqual(json.loads(sibling_expiry.read_text()), {'expired': False, 'fd': -1})
                else:
                    self.assertTrue(sibling_expiry.exists(), 'the longer banner must reach its own expiry instead of siblingDismiss')
                    self.assertEqual(json.loads(sibling_expiry.read_text()), {'expired': True, 'fd': -1})
                    initial_text = [field['text'] for field in first['fields']]
                    final_text = [field['text'] for field in json.loads((root / 'sibling-last.json').read_text())]
                    self.assertFalse(any('notifications' in text for text in initial_text), 'concurrent cards must not replace useful detail with a stack count')
                    self.assertFalse(any('notifications' in text for text in final_text))
                    if name != 'repeated-completion':
                        self.assertIn(args[8], initial_text, 'useful detail stays visible while another card is present')
                        self.assertIn(args[8], final_text, 'useful detail stays unchanged after the sibling expires')
            self.assertTrue(snapshot.exists(), stdout + stderr)
            data = snapshot.read_bytes()
            self.assertEqual(data[:8], b'\x89PNG\r\n\x1a\n')
            offset, types = 8, []
            while offset < len(data):
                size = struct.unpack('>I', data[offset:offset + 4])[0]
                kind, payload = data[offset + 4:offset + 8], data[offset + 8:offset + 8 + size]
                crc = struct.unpack('>I', data[offset + 8 + size:offset + 12 + size])[0]
                self.assertEqual(zlib.crc32(kind + payload), crc, 'invalid PNG chunk')
                types.append(kind)
                if kind == b'IHDR':
                    self.assertTrue(all(struct.unpack('>II', payload[:8])), 'empty PNG')
                offset += 12 + size
            self.assertEqual((types[0], types[-1]), (b'IHDR', b'IEND'))
            self.assertIn(b'IDAT', types)
            if os.environ.get('FROST_TEST_OUTPUT_DIR'):
                output = Path(os.environ['FROST_TEST_OUTPUT_DIR'])
                output.mkdir(parents=True, exist_ok=True)
                (output / (name + '.png')).write_bytes(data)
                (output / (name + '.json')).write_bytes(report.read_bytes())
                if expiry.exists():
                    (output / (name + '-expiry.json')).write_bytes(expiry.read_bytes())
                if explicit_dismiss:
                    (output / (name + '-close-intent.json')).write_bytes(intent.read_bytes())
            return json.loads(report.read_text())

    def test_notification_hierarchy_and_progress(self):
        result = self.probe('ui-contract', 'Codex', 'dark', 'none', TITLE, None)
        platform = next((f for f in result['fields'] if f['text'] == 'Codex'), None)
        self.assertIsNotNone(platform, 'app name needs its own readable label')
        project = next(f for f in result['fields'] if 'Example workspace' in f['text'])
        self.assertGreater(sum(platform['rgb']), sum(project['rgb']), 'app name must be more pronounced than project context')
        self.assertTrue(result['icons'], 'real installed app icon must render')
        self.assertGreaterEqual(result['icons'][0]['w'], 26 * result['scale'] - .1)
        icon = result['icons'][0]
        self.assertAlmostEqual(icon['y'] + icon['h']/2, platform['y'] + platform['h']/2, delta=.5)
        self.assertTrue(result['progress'], 'timed cards need a visible TTL stroke')
        self.assertGreaterEqual(result['progress']['width'], 1.5 * result['scale'] - .1)
        self.assertGreaterEqual(result['progress']['alpha'], .5, 'TTL stroke must stay legible on the material')

    def motion_probe(self, *, reduce_motion=False, ttl=1, close_delay=0):
        with tempfile.TemporaryDirectory(prefix='frost-motion-native-') as temporary:
            root = Path(temporary)
            source = SOURCE_TEXT
            if reduce_motion:
                property_read = '$.NSWorkspace.sharedWorkspace.accessibilityDisplayShouldReduceMotion'
                self.assertEqual(source.count(property_read), 1, 'simulate the actual native accessibility preference')
                source = source.replace(property_read, 'true')
            # Keep timing deterministic without moving the real mouse or changing hover logic.
            mouse_read = '          var mouse = $.NSEvent.mouseLocation;'
            self.assertEqual(source.count(mouse_read), 1)
            source = source.replace(mouse_read, 'var mouse = {x: -1000000, y: -1000000};')
            marker = '  $.NSApp.run;'
            renderer = root / 'renderer.js'
            renderer.write_text(source.replace(marker, MOTION_PROBE + '\n' + marker))
            (root / 'frost.json').write_text('{"appearance":"dark","pattern":"none","tint":"none"}')
            env = {key: value for key, value in os.environ.items() if not key.startswith('PEON_') and key != '__CFBundleIdentifier'}
            env.update(PEON_DIR=str(root), PEON_SESSION_ID='native-motion-test',
                       PEON_FROST_ACK_PATH=str(root / 'ack.json'), PEON_FROST_ATTEMPT='native-motion-attempt',
                       FROST_MOTION_REPORT=str(root / 'motion.json'), FROST_MOTION_CLOSE=str(close_delay))
            child = subprocess.Popen(JXA + [str(renderer), 'Codex', 'blue', '', '0', str(ttl),
                                           'com.openai.codex', '0', '', '', 'top-right', 'complete', 'false', '', 'true'],
                                     env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                out, err = child.communicate(timeout=8)
            finally:
                if child.poll() is None:
                    child.kill(); child.communicate()
            self.assertEqual(child.returncode, 0, out + err)
            self.assertTrue((root / 'motion.json').exists(), 'animated exit must finish and release its slot')
            result = json.loads((root / 'motion.json').read_text())
            self.assertTrue((root / 'ack.json').exists(), 'visible cards need an owned ACK even when dismissed during entrance')
            result['ack'] = json.loads((root / 'ack.json').read_text())
            if os.environ.get('FROST_TEST_OUTPUT_DIR'):
                output = Path(os.environ['FROST_TEST_OUTPUT_DIR'])
                output.mkdir(parents=True, exist_ok=True)
                (output / ('motion-rm%s-ttl%s-close%s.json' % (reduce_motion, ttl, close_delay))).write_text(json.dumps(result, indent=2))
            return result

    def assert_animated_exit_holds_lease(self, result):
        samples = result['samples']
        close = next(s for s in samples if s['event'] == 'close-request')
        finished = next(s for s in samples if s['event'] == 'finished')
        # Automatic expiry fades during the final TTL segment; manual dismissal
        # starts that fade at the close request, including during entrance.
        manual = close['t'] < finished['t'] - .05
        if manual:
            start = close
        else:
            start = max((s for s in samples if s['alpha'] >= .999), key=lambda s: s['t'])
        fading = [s for s in samples if s['event'] == 'tick' and s['t'] > start['t']
                  and .01 < s['alpha'] < start['alpha'] - .01]
        self.assertTrue(fading, 'exit must show real intermediate opacity rather than disappearing immediately')
        self.assertGreaterEqual(start['fd'], 0, 'a fading card must still own its slot')
        self.assertTrue(all(s['fd'] >= 0 for s in samples if s['event'] != 'finished'))
        self.assertEqual(finished['fd'], -1, 'release happens only after the fade finishes')
        self.assertLessEqual(finished['alpha'], .01)
        self.assertGreater(finished['t'] - start['t'], .10, 'exit should remain visible long enough to read as motion')
        self.assertLess(finished['t'] - start['t'], .25, 'exit must finish promptly')

    def test_native_motion_and_visible_ack(self):
        for reduced in [False, True]:
            with self.subTest(reduce_motion=reduced):
                result = self.motion_probe(reduce_motion=reduced)
                samples = result['samples']
                opening = [s for s in samples if not s['closing'] and 0 < s['alpha'] < .99]
                self.assertTrue(opening, 'entrance must animate actual native window opacity')
                settled = [s for s in samples if not s['closing'] and s['alpha'] >= .999]
                self.assertTrue(settled, 'entrance must settle fully opaque')
                self.assertTrue(any(s['tickInterval'] >= 1/30 for s in settled))
                first_ack = next(s for s in samples if s['ack'])
                self.assertGreaterEqual(first_ack['t'], .17, 'delivery ACK waits for entrance completion')
                self.assertGreaterEqual(result['ack']['alpha'], .999)
                self.assert_animated_exit_holds_lease(result)
                if reduced:
                    self.assertLess(max(s['y'] for s in samples) - min(s['y'] for s in samples), .1,
                                    'Reduce Motion keeps fade but prevents all window translation')
                else:
                    self.assertGreater(abs(opening[0]['y'] - settled[0]['y']), 2,
                                       'ordinary entrance adds a small native slide')
                finished = samples[-1]
                self.assertTrue(finished['expired'])
                self.assertGreaterEqual(finished['t'], .98)
                self.assertLess(finished['t'], 1.15, 'entrance and exit fit inside the requested TTL')
                self.assertTrue(result['progress'])
                self.assertGreater(samples[0]['remaining'], samples[-1]['remaining'], 'native TTL stroke must visibly drain')
                self.assertLessEqual(samples[-1]['remaining'], .01)

    def test_fractional_ttl_still_acknowledges_visible_card(self):
        result = self.motion_probe(ttl=.1)
        samples = result['samples']
        self.assertGreaterEqual(result['ack']['alpha'], .999, 'short TTL still reaches full opacity before ACK')
        first_ack = next(s for s in samples if s['ack'])
        self.assertLess(first_ack['t'], .09, 'short TTL must acknowledge before it disappears')
        self.assertTrue(samples[-1]['expired'])
        self.assertEqual(samples[-1]['fd'], -1)
        self.assertLessEqual(samples[-1]['alpha'], .01)
        self.assertGreaterEqual(samples[-1]['t'], .09)
        self.assertLess(samples[-1]['t'], .17, 'short TTL includes its entrance and exit')
        self.assertTrue(all(s['fd'] >= 0 for s in samples if s['event'] != 'finished'))

    def test_persistent_and_early_dismissal_animate(self):
        for delay in [.55, .06]:
            with self.subTest(close_delay=delay):
                result = self.motion_probe(ttl=0, close_delay=delay)
                self.assertFalse(result['progress'], 'persistent cards must not show a countdown')
                self.assertFalse(result['samples'][-1]['expired'])
                self.assertGreater(result['ack']['alpha'], 0)
                if delay > .18:
                    self.assertGreaterEqual(result['ack']['alpha'], .999)
                    self.assertEqual(next(s for s in result['samples'] if s['event']=='close-request')['tickInterval'], 0)
                self.assert_animated_exit_holds_lease(result)

    def test_matching_banners_expire_independently(self):
        self.probe('independent-expiry', 'Codex', 'dark', 'none', TITLE, None, sibling_duration=3.5)

    def test_explicit_dismissal_closes_matching_banners(self):
        self.probe('explicit-dismissal', 'Codex', 'dark', 'none', TITLE, None, sibling_duration=2.5, explicit_dismiss=True)

    def test_native_readability_appearance_and_accessibility(self):
        for case in CASES:
            name, platform, appearance, pattern, title, accessibility = case
            result = None
            with self.subTest(case=name, check='native-render'):
                result = self.probe(*case)
            if result is None:
                continue
            with self.subTest(case=name, check='nonactivation-and-appearance'):
                self.assertFalse(result['panelKey'])
                self.assertFalse(result['appActive'])
                self.assertEqual(result['isDark'], appearance == 'dark')
            with self.subTest(case=name, check='readable-headline'):
                self.assertGreaterEqual(result['headlineFont'], 18 * result['scale'] - .01)
                headlines = [field for field in result['fields'] if abs(field['font'] - result['headlineFont']) < .01 and field['text'] != '×']
                self.assertIn(len(headlines), [1, 2])
                if title == TITLE:
                    self.assertEqual(len(headlines), 2, 'long example title should use both available lines')
                status = next(field for field in result['fields'] if field not in headlines and any(
                    text in field['text'] for text in ['Response ready', 'Needs approval', 'Input needed', 'Rate limit reached', 'Response length limit', 'Chat details unavailable']))
                action = next(field for field in result['fields'] if field['text'] in ['Open chat ›', 'Open app ›', 'Dismiss'])
                if name == 'missing-metadata':
                    self.assertEqual([f['text'] for f in headlines], ['Response ready'])
                if name == 'short-title':
                    self.assertEqual([f['text'] for f in headlines], [title])
                    title_center = headlines[0]['y'] + headlines[0]['h']/2
                    self.assertAlmostEqual(title_center, result['height']/2, delta=7*result['scale'])
                if name == 'cjk-title':
                    self.assertEqual(''.join(f['text'] for f in headlines), title)
                for f in headlines + [status, action]:
                    self.assertLessEqual(f['naturalWidth'], f['w'] + 1, f['text'])
                self.assertAlmostEqual(status['y'], action['y'], delta=.5)
                self.assertLessEqual(status['y'] + status['h'], min(field['y'] for field in headlines),
                                     'status must leave both title lines clear')
                self.assertTrue(all(field['font'] < result['headlineFont'] for field in result['fields']
                                    if field not in headlines and field['text'] != '×'))
            if platform == 'Claude' and name != 'duration-claude':
                with self.subTest(case=name, check='action-countdown-matches-status'):
                    for actual, expected in zip(result['progress']['rgb'], status['rgb']):
                        self.assertAlmostEqual(actual, expected, delta=.01)
                    self.assertGreaterEqual(result['progress']['alpha'], .85)
            elif name in ('duration-codex', 'duration-claude'):
                with self.subTest(case=name, check='completion-countdown-keeps-app-accent'):
                    for actual, expected in zip(result['progress']['rgb'], [.22, .53, .75]):
                        self.assertAlmostEqual(actual, expected, delta=.01)
                    self.assertAlmostEqual(result['progress']['alpha'], .65, delta=.01)
            elif platform == 'Codex' and not accessibility:
                for actual, expected in zip(result['progress']['rgb'], status['rgb']):
                    self.assertAlmostEqual(actual, expected, delta=.01)
            with self.subTest(case=name, check='native-font-bounds-and-nonoverlap'):
                fields = result['fields']
                self.assertTrue(fields)
                for field in fields:
                    self.assertGreaterEqual(field['contentHeight'] + .5, field['metricHeight'], field['text'])
                    self.assertGreaterEqual(min(field['x'], field['y']), -.5, field['text'])
                    self.assertLessEqual(field['x'] + field['w'], result['width'] + .5, field['text'])
                    self.assertLessEqual(field['y'] + field['h'], result['height'] + .5, field['text'])
                for index, a in enumerate(fields):
                    for b in fields[index + 1:]:
                        overlap_x = min(a['x'] + a['w'], b['x'] + b['w']) - max(a['x'], b['x'])
                        overlap_y = min(a['y'] + a['h'], b['y'] + b['h']) - max(a['y'], b['y'])
                        self.assertFalse(overlap_x > .5 and overlap_y > .5, (a['text'], b['text']))
            with self.subTest(case=name, check='patterns-and-accessibility'):
                self.assertEqual(result['pattern'], 'none' if accessibility else pattern)
                self.assertEqual(result['artwork'], result['pattern'] in ('doodles', 'orbit', 'studio', 'garden', 'waves', 'prism'))
                if accessibility:
                    self.assertEqual(result['tint'], '')
                if name in ('short-title', 'duration-claude'):
                    self.assertTrue(result['feature'])
                if title == TITLE:
                    self.assertFalse(result['feature'], 'a drawing must yield to the longer title line')
            if name in ('rate-limit', 'output-limit'):
                expected = 'Rate limit reached' if name == 'rate-limit' else 'Response length limit'
                self.assertIn(expected, status['text'])
                self.assertNotIn('Output token cap', [field['text'] for field in result['fields']])
            if name.startswith('duration-'):
                with self.subTest(case=name, check='completion-duration'):
                    texts = [field['text'] for field in result['fields']]
                    if name == 'duration-input':
                        self.assertFalse(any(text.startswith('Took ') for text in texts))
                    else:
                        self.assertIn('Took 2m 14s', texts)
                        elapsed = next(f for f in result['fields'] if f['text']=='Took 2m 14s')
                        self.assertGreater(elapsed['y'], max(f['y'] for f in headlines))
                        self.assertGreaterEqual(elapsed['w'], elapsed['naturalWidth'] + 2)
                        self.assertNotIn('Sanitized local preview with useful detail', texts)
            if not accessibility:
                with self.subTest(case=name, check='supporting-text-theme'):
                    header = next(f for f in result['fields'] if f['text'] == result['source'].split(' · ')[0])
                    icon = result['icons'][0]
                    self.assertAlmostEqual(icon['y'] + icon['h']/2, header['y'] + header['h']/2, delta=.5)
                    brightness = sum(header['rgb']) / 3
                    if appearance == 'dark':
                        self.assertGreater(brightness, .5)
                    else:
                        self.assertLess(brightness, .45, 'supporting text must stay dark on a light surface')
            if name.startswith('random-'):
                with self.subTest(case=name, check='random-tint-has-color'):
                    self.assertNotIn(result['tint'], ['graphite', 'pearl', ''])
            with self.subTest(case=name, check='neutral-surface-and-accessibility'):
                if accessibility == 'ReduceTransparency':
                    self.assertTrue(result['reduceTransparency'])
                    self.assertEqual(result['neutralAlpha'], 1)
                elif accessibility == 'IncreaseContrast':
                    self.assertTrue(result['increaseContrast'])
                else:
                    self.assertGreater(result['neutralAlpha'], 0)
                    self.assertLess(result['neutralAlpha'], 1)
            if not platform:
                with self.subTest(case=name, check='missing-metadata'):
                    self.assertIn('Chat details unavailable', [field['text'] for field in result['fields']])


if __name__ == '__main__':
    unittest.main()
