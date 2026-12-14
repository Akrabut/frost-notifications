const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const ctx = { ObjC: { import() {} } };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(require('node:path').join(__dirname, '../mac-overlay-frost.js'), 'utf8'), ctx);
const frame = { x: 0, y: 0, w: 1728, h: 1117 };
function geometry(frame, position = 'top-right', slot = 0, scale = 1) {
  assert.equal(typeof ctx.frostGeometry, 'function', 'screen-edge geometry must be independently checkable');
  return ctx.frostGeometry(frame, position, slot, scale, 8);
}
let g = geometry(frame);
assert.equal(frame.w - g.x - g.w, 8, 'right edge uses the physical display');
assert.equal(frame.h - g.y - g.h, 8, 'top edge uses the physical display');
for (const f of [frame, { x: -2560, y: 300, w: 2560, h: 1440 }, { x: 0, y: -1080, w: 1920, h: 1080 }]) {
  for (const pos of ['top-right','top-left','top-center','bottom-right','bottom-left','bottom-center']) {
    for (const scale of [1, 1.5, 0.7, -3, Infinity, NaN]) {
      g = geometry(f, pos, 500, scale);
      assert.ok(g.x >= f.x && g.x + g.w <= f.x + f.w, 'card stays within horizontal edges');
      assert.ok(g.y >= f.y && g.y + g.h <= f.y + f.h, 'card stays within vertical edges');
    }
  }
}
console.log('overlay geometry regression checks passed');
const tid = '12345678-1234-1234-1234-123456789abc';
assert.equal(ctx.frostChatURL('Codex', 'codex-' + tid, 'codex://threads/' + tid), 'codex://threads/' + tid);
assert.equal(ctx.frostChatURL('Codex', 'codex-other', 'codex://threads/' + tid), '');
assert.equal(ctx.frostChatURL('Claude', 'cli-session', 'claude://claude.ai/epitaxy/local_' + tid), 'claude://claude.ai/epitaxy/local_' + tid);
for (const url of ['claude://code/continue?session=local_' + tid, 'https://example.com', 'file:///tmp/private', 'claude://resume?session=unsafe', 'claude://claude.ai/epitaxy/local_abc&prompt=send', 'codex://threads/' + tid + '?action=delete']) {
  assert.equal(ctx.frostChatURL('Claude', '', url), '');
  assert.equal(ctx.frostChatURL('Codex', 'codex-' + tid, url), '');
}
console.log('chat URI allowlist and session binding checks passed');
const stacked = Array.from({length: 5}, (_, slot) => geometry(frame, 'top-right', slot, 1.8));
for (let slot = 1; slot < stacked.length; slot++) {
  assert.ok(stacked[slot].y + stacked[slot].h < stacked[slot - 1].y, 'all five large notifications remain separately clickable');
}
console.log('five-slot enlarged notification stack stays separate');
assert.notEqual(ctx.frostDismissName('chat-a', 0, 11), ctx.frostDismissName('chat-b', 0, 22), 'reused upstream slots must not dismiss unrelated chats');
assert.equal(ctx.frostDismissName('chat-a', 0, 11), ctx.frostDismissName('chat-a', 0, 22), 'the same notification on two screens dismisses together');
assert.notEqual(ctx.frostDismissName('', 0, 11), ctx.frostDismissName('', 0, 22), 'unidentified previews cannot dismiss each other');
console.log('session-scoped dismissal checks passed');

assert.equal(ctx.frostHeadline('Codex', '', '', 'Codex', 'Task finished'), 'Task finished');
assert.equal(ctx.frostHeadline('Claude', '', '', 'Claude', 'Needs approval'), 'Needs approval');
assert.equal(ctx.frostHeadline('Codex', '', '', '', 'Task finished'), 'Task finished');
assert.equal(ctx.frostHeadline('Codex', 'project', 'Task title', 'Codex project', 'Task finished'), 'Task title');
assert.equal(ctx.frostHeadline('Codex', 'project', '', 'Codex project', 'Task finished'), 'project');
assert.equal(ctx.frostHeadline('', '', '', 'A useful custom label', 'Task finished'), 'A useful custom label');
console.log('metadata-free headline checks passed');

const graphemes = new Intl.Segmenter(undefined, {granularity: 'grapheme'});
const size = s => Array.from(graphemes.segment(s)).length;
function lines(text, width) {
  const result = Array.from(ctx.frostTitleLines(text, width, size));
  assert.ok(result.length <= 2 && result.every(line => size(line) <= width && line.trim() === line));
  return result;
}
assert.deepEqual(lines('Check    audio sync', 16), ['Check audio sync']);
assert.deepEqual(lines('review this example today', 19), ['review this', 'example today']);
assert.deepEqual(lines('字幕を確認して配置する', 6), ['字幕を確認し', 'て配置する']);
assert.deepEqual(lines('abcd👩🏽‍💻efghijkl', 5), ['abcd👩🏽‍💻', 'efgh…']);
assert.deepEqual(lines('ABCD éfghijkl', 5), ['ABCD', 'éfgh…']);
assert.deepEqual(lines('123456789012345 🎧', 9), ['123456789', '012345 🎧']);
assert.deepEqual(lines('Check the final episode cut and confirm the new captions', 42),
  ['Check the final episode cut', 'and confirm the new captions']);
console.log('grapheme wrapping, balancing and ellipsis checks passed');

assert.equal(typeof ctx.frostDurationLabel, 'function');
for (const [seconds, expected] of [[0, 'Took <1s'], [.7, 'Took <1s'], [8, 'Took 8s'],
  [134.4, 'Took 2m 14s'], [120, 'Took 2m'], [3723, 'Took 1h 2m'], [3600, 'Took 1h']]) {
  assert.equal(ctx.frostDurationLabel(seconds), expected, 'elapsed time stays compact and readable');
}
for (const invalid of [undefined, null, '', '134', true, {}, -1, NaN, Infinity]) {
  assert.equal(ctx.frostDurationLabel(invalid), '', 'unknown timing is omitted rather than invented');
}
console.log('compact duration labels and missing timing checks passed');

const illustrated = ['doodles', 'orbit', 'garden', 'studio', 'waves', 'prism'];
const patterns = [...illustrated, 'contours', 'grain'];
const rolls = Array.from({length: 120}, (_, i) => i / 120);
for (const mode of ['illustrated', 'random', 'unsupported']) {
  const expected = mode === 'illustrated' ? illustrated : patterns;
  for (const recent of [[], ...expected.map(name => [name]), expected.slice(0, 4)]) {
    const selected = new Set(rolls.map(r => ctx.frostPatternChoice(mode, r, recent)));
    assert.deepEqual(selected, new Set(expected.filter(name => !recent.includes(name))));
  }
}
for (const name of [...patterns, 'none']) {
  assert.equal(ctx.frostPatternChoice(name, 0.5, [name]), name, 'explicit preferences may repeat');
}
for (const r of [-1, Infinity, NaN]) assert.equal(ctx.frostPatternChoice('random', r), 'doodles');
assert.equal(ctx.frostPatternChoice('random', 1), 'grain');
const paired = ['aurora', 'sorbet', 'citrus', 'twilight', 'sunset', 'reef', 'iris', 'lagoon'];
for (const dark of [false, true]) {
  const names = dark ? ['slate', 'plum', 'forest', 'ocean', 'ember'] : ['mist', 'lilac', 'sage', 'sand', 'rose'];
  const tint = (choice, roll, previous) => ctx.frostTintChoice(dark, choice, 'example-chat', roll, previous);
  const all = [...names, ...paired];
  for (const recent of [[], ...all.map(name => [name]), all.slice(-4)]) {
    assert.deepEqual(new Set(rolls.map(r => tint('random', r, recent))), new Set(all.filter(name => !recent.includes(name))));
  }
  for (const name of [...all, dark ? 'graphite' : 'pearl']) assert.equal(tint(name, 1, [name]), name);
  for (const name of ['constructor', '__proto__', 'invalid']) assert.ok(all.includes(tint(name, 1)));
  assert.equal(tint('none', .7), '');
  const fixed = tint('session', .25);
  assert.equal(fixed, dark ? 'ocean' : 'sand');
  [...names, dark ? 'graphite' : 'pearl'].forEach((name, index) => {
    assert.equal(ctx.frostTintChoice(dark, 'session', String(index), 0, [name]), name);
  });
  assert.equal(tint('session', .75, [fixed]), fixed);
}
console.log('pattern families, paired colors, session stability and burst variety passed');

assert.equal(typeof ctx.frostCountdownTick, 'function', 'hover must pause the real countdown with one cumulative budget');
function clock(duration = 7) { return { duration, lastTime: 0, elapsed: 0, paused: 0 }; }
let time = clock();
ctx.frostCountdownTick(time, 3, false);
assert.equal(time.remaining, 4);
assert.equal(time.expired, false);
ctx.frostCountdownTick(time, 7, false);
assert.equal(time.remaining, 0);
assert.equal(time.expired, true);
time = clock();
ctx.frostCountdownTick(time, .5, true);
assert.equal(time.elapsed, 0);
assert.equal(time.paused, .5);
ctx.frostCountdownTick(time, 1, false);
assert.equal(time.remaining, 6.5, 'leaving hover resumes remaining time');
ctx.frostCountdownTick(time, 2, true);
assert.equal(time.paused, 1.5);
ctx.frostCountdownTick(time, 3, true);
assert.equal(time.paused, 1.5, 're-entry never replenishes pause budget');
assert.equal(time.remaining, 5.5, 'after the pause cap time advances while hovered');
ctx.frostCountdownTick(time, 8.5, true);
assert.equal(time.expired, true);
time = clock();
ctx.frostCountdownTick(time, 1, false);
ctx.frostCountdownTick(time, .5, false);
ctx.frostCountdownTick(time, 2, false);
assert.equal(time.elapsed, 2, 'a backwards clock never increases remaining time or double-counts a later interval');
for (const duration of [.1, .99, 7, 7.99]) {
  time = clock(duration);
  ctx.frostCountdownTick(time, 1.5, true);
  assert.equal(time.elapsed, 0);
  ctx.frostCountdownTick(time, 1.5 + duration / 2, true);
  assert.ok(Math.abs(time.remaining - duration / 2) < 1e-9);
  assert.equal(time.expired, false);
  ctx.frostCountdownTick(time, 1.5 + duration + 1e-9, true);
  assert.equal(time.expired, true, 'fractional TTL expires even under continuous hover');
}
time = clock(0);
ctx.frostCountdownTick(time, 100, true);
assert.equal(time.expired, false, 'TTL zero remains persistent');
assert.equal(time.remaining, Infinity);
console.log('hover pause, monotonic time and fractional/persistent countdown checks passed');
