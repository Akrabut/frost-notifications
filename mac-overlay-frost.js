#!/usr/bin/env osascript -l JavaScript
// "frost" — a custom peon-ping overlay theme for macOS.
//
// Installed by ~/.claude/peon-overlay/install.sh as
//   ~/.claude/hooks/peon-ping/scripts/mac-overlay-glass.js
// because peon (2.37.0) only accepts the theme names jarvis|glass|sakura and
// looks in $PEON_DIR/scripts/ before its own Cellar copy.
//
// argv contract (notify.sh 2.37.0):
//   0 message  1 color  2 icon_path  3 slot  4 dismiss_seconds  5 bundle_id
//   6 ide_pid  7 session_tty  8 subtitle  9 position  10 notify_type
//   11 all_screens  12 screen_index  13 close_button
// env: PEON_SESSION_ID, PEON_DIR, PEON_CLICK_COMMAND, __CFBundleIdentifier
//      PEON_FROST_SCALE=1.2         scale everything
//      PEON_FROST_TINT=random|session|none|<name>   background wash (default random)
//      PEON_FROST_PATTERN=random|illustrated|doodles|orbit|garden|studio|waves|prism|contours|grain|none
//      PEON_FROST_APPEARANCE=light|dark     force appearance (default: system)
//      PEON_FROST_EDGE_ANCHOR=screen|visible   physical edge or usable desktop
//      PEON_FROST_MARGIN=8          edge inset in points, independent of scale
//      PEON_FROST_DEBUG=1           log geometry/decisions to stderr
//      PEON_FROST_SNAPSHOT=/p.png   also write the rendered card to a PNG
//
// Owned delivery supplies per-event metadata. Stock Peon uses peon-label.sh's
// session sidecar, then the plain "Platform project - chat" message.

ObjC.import('Cocoa');
ObjC.import('QuartzCore');

// Use screen coordinates (including negative display origins), in points.
function frostGeometry(frame, position, slot, scale, margin) {
  scale = Number(scale);
  if (!isFinite(scale) || scale <= 0) scale = 1;
  scale = Math.max(0.65, Math.min(1.8, scale));
  margin = Number(margin);
  if (!isFinite(margin) || margin < 0) margin = 8;
  margin = Math.min(64, margin);
  // Peon allocates five simultaneous slots. Fit them at one consistent scale
  // so later slots cannot collapse onto earlier, still-clickable banners.
  scale = Math.min(scale, (frame.w - margin * 2) / 440, (frame.h - margin * 2) / (5 * 128 + 4 * 10));
  var w = Math.floor(440 * scale), h = Math.floor(128 * scale), gap = Math.floor(10 * scale);
  slot = Math.max(0, Math.min(4, Math.floor(Number(slot) || 0)));
  var x = frame.x + frame.w - margin - w;
  if (position.indexOf('left') >= 0) x = frame.x + margin;
  if (position.indexOf('center') >= 0) x = frame.x + (frame.w - w) / 2;
  var y = position.indexOf('bottom') === 0 ? frame.y + margin + slot * (h + gap)
    : frame.y + frame.h - margin - h - slot * (h + gap);
  return { x: x, y: y, w: w, h: h, scale: scale };
}

// The kernel owns these leases. Empty files may remain forever: only an active
// flock counts, and SIGKILL releases it automatically. Never unlink lock files.
function frostClaimSlot(directory, scope) {
  ObjC.bindFunction('creat', ['int', ['char *', 'unsigned short']]);
  ObjC.bindFunction('open', ['int', ['char *', 'int']]);
  ObjC.bindFunction('flock', ['int', ['int', 'int']]);
  ObjC.bindFunction('close', ['int', ['int']]);
  var fm = $.NSFileManager.defaultManager;
  if (!fm.createDirectoryAtPathWithIntermediateDirectoriesAttributesError($(directory), true,
      $({NSFilePosixPermissions: 448 /* 0700 */}), null)) throw new Error('Cannot create Frost slot directory');
  var safeScope = String(scope).replace(/[^A-Za-z0-9._-]/g, '_');
  for (var i = 0; i < 5; i++) {
    var path = directory + '/' + safeScope + '-' + i + '.lock';
    // creat is nonvariadic; open's optional mode argument is unsafe to bind as
    // a fixed third parameter on arm64. Truncation preserves the empty inode.
    var created = $.creat(path, 384 /* 0600 */);
    if (created < 0) throw new Error('Cannot create Frost slot file');
    $.close(created);
    var fd = $.open(path, 2 | 0x01000000 | 0x100 /* RDWR | CLOEXEC | NOFOLLOW */);
    if (fd < 0) throw new Error('Cannot open Frost slot file');
    if ($.flock(fd, 2 | 4 /* LOCK_EX | LOCK_NB */) === 0) return { slot: i, fd: fd };
    $.close(fd);
  }
  return null; // All five visible slots are occupied.
}

function frostReleaseSlot(lease) {
  if (lease && lease.fd >= 0) { $.close(lease.fd); lease.fd = -1; }
}

// Count live owners, not leftover files. Probe descriptors are closed immediately
// and our own descriptor is counted explicitly so it is never accidentally freed.
function frostActiveSlotCount(directory, scope, ownLease) {
  ObjC.bindFunction('open', ['int', ['char *', 'int']]);
  ObjC.bindFunction('flock', ['int', ['int', 'int']]);
  ObjC.bindFunction('close', ['int', ['int']]);
  var safeScope = String(scope).replace(/[^A-Za-z0-9._-]/g, '_');
  var count = 0;
  for (var i = 0; i < 5; i++) {
    if (ownLease && ownLease.fd >= 0 && ownLease.slot === i) { count++; continue; }
    var fd = $.open(directory + '/' + safeScope + '-' + i + '.lock',
      2 | 0x01000000 | 0x100 /* RDWR | CLOEXEC | NOFOLLOW */);
    if (fd < 0) continue;
    if ($.flock(fd, 2 | 4 /* LOCK_EX | LOCK_NB */) !== 0) count++;
    $.close(fd);
  }
  return count;
}

// A short grace period absorbs near-expiry overlap. Keep it below Peon's
// dismiss+5s watchdog budget, and start the visible countdown only after claiming.
function frostWaitForSlot(directory, scope, waitSeconds) {
  var lease = frostClaimSlot(directory, scope);
  var deadline = $.NSProcessInfo.processInfo.systemUptime + Math.max(0, Math.min(2, Number(waitSeconds) || 0));
  while (!lease && $.NSProcessInfo.processInfo.systemUptime < deadline) {
    $.NSThread.sleepForTimeInterval(0.1);
    lease = frostClaimSlot(directory, scope);
  }
  return lease;
}

function frostDismissName(sessionId, slot, pid) {
  var owner = sessionId ? 'session-' + encodeURIComponent(sessionId) : 'process-' + pid;
  return 'com.peonping.dismiss.frost.' + owner + '.' + slot;
}

function frostHeadline(platform, project, chat, message, status) {
  if (chat) return chat;
  if (project) return project;
  var text = String(message || '').trim();
  return !text || text.toLowerCase() === String(platform || '').toLowerCase() || text === 'peon-ping' ? status : text;
}

// Fit two lines using actual font metrics. Prefer word boundaries, but let
// identifiers and scripts without spaces continue across the line break.
function frostTitleLines(text, width, measure) {
  text = text.trim().replace(/\s+/g, ' ');
  if (measure(text) <= width) return [text];
  var chunks = typeof Intl.Segmenter === 'function'
    ? Array.from(new Intl.Segmenter(undefined, {granularity: 'grapheme'}).segment(text), function(part) { return part.segment; })
    : Array.from(text);
  function prefix(parts, suffix, limit) {
    var lo = 0, hi = parts.length;
    while (lo < hi) {
      var mid = Math.ceil((lo + hi) / 2);
      if (measure(parts.slice(0, mid).join('') + suffix) <= limit) lo = mid;
      else hi = mid - 1;
    }
    return lo;
  }
  var fit = Math.max(1, prefix(chunks, '', width));
  var split = chunks.lastIndexOf(' ', fit);
  if (split <= 0 || measure(chunks.slice(split + 1).join('').split(' ')[0]) > width) split = fit;
  var first = chunks.slice(0, split).join('').trim();
  var rest = chunks.slice(split);
  if (rest[0] === ' ') rest.shift();
  var second = rest.join('');
  if (measure(second) > width) {
    second = rest.slice(0, prefix(rest, '…', width)).join('').trim() + '…';
  } else if (chunks[split] === ' ' && measure(second) < width * .5) {
    // Balance a short tail without hiding words that would otherwise fit.
    var midpoint = prefix(chunks, '', measure(text) * .5);
    var before = chunks.lastIndexOf(' ', midpoint), after = chunks.indexOf(' ', midpoint);
    var boundary = (before > 0 && midpoint - before < after - midpoint) ? before : after;
    if (boundary > 0 && boundary < split && measure(chunks.slice(boundary + 1).join('')) <= width) {
      first = chunks.slice(0, boundary).join('');
      second = chunks.slice(boundary + 1).join('');
    }
  }
  return [first, second];
}

function frostDurationLabel(seconds) {
  if (typeof seconds !== 'number' || !isFinite(seconds) || seconds < 0) return '';
  if (seconds < 1) return 'Took <1s';
  var total = Math.floor(seconds), hours = Math.floor(total / 3600);
  var minutes = Math.floor(total / 60) % 60, rest = total % 60;
  if (hours) return 'Took ' + hours + 'h' + (minutes ? ' ' + minutes + 'm' : '');
  if (minutes) return 'Took ' + minutes + 'm' + (rest ? ' ' + rest + 's' : '');
  return 'Took ' + rest + 's';
}

var FROST_MOTIFS = ['doodles', 'orbit', 'garden', 'studio'];
var FROST_ILLUSTRATIONS = FROST_MOTIFS.concat(['waves', 'prism']);
// The first color lights the upper right. The optional second color is a
// softer reflection from the opposite corner. Paired names work in both modes.
var FROST_TINTS = {
  dark: {
    slate: [0x39588d], plum: [0x70378b], forest: [0x186a4e], ocean: [0x14648b], ember: [0x8f4725], graphite: [0x2d2f37],
    aurora: [0x007974, 0x5534ae], sorbet: [0xa02c6b, 0x994923], citrus: [0x766513, 0x086553],
    twilight: [0x563bbd, 0x005993], sunset: [0xad4628, 0x76205b],
    reef: [0x0467be, 0x057760], iris: [0x8736a6, 0x334fb2], lagoon: [0x15705a, 0x214591]
  },
  light: {
    mist: [0x99d1f7], lilac: [0xccadf5], sage: [0x99dbba], sand: [0xfad485], rose: [0xfcb8c2], pearl: [0xedf0f7],
    aurora: [0x69dfd3, 0xb9adff], sorbet: [0xfc89b7, 0xffbf81], citrus: [0xead75c, 0x80dcb3],
    twilight: [0xa89afa, 0x7ac5fd], sunset: [0xff975b, 0xe991be],
    reef: [0x64baff, 0x63e4be], iris: [0xea94f2, 0x94aafa], lagoon: [0x67d69c, 0x8ac8ff]
  }
};

function frostPick(names, randomValue, recent) {
  var pool = Array.isArray(recent) ? names.filter(function(name) { return recent.indexOf(name) < 0; }) : names;
  if (!pool.length) pool = names;
  var value = Number(randomValue);
  if (!isFinite(value)) value = 0;
  return pool[Math.min(pool.length - 1, Math.floor(Math.max(0, value) * pool.length))];
}

function frostPatternChoice(choice, randomValue, recent) {
  var patterns = FROST_ILLUSTRATIONS.concat(['contours', 'grain']);
  if (choice === 'none' || patterns.indexOf(choice) >= 0) return choice;
  return frostPick(choice === 'illustrated' ? FROST_ILLUSTRATIONS : patterns, randomValue, recent);
}

function frostTintChoice(dark, choice, seed, randomValue, recent) {
  if (choice === 'none') return '';
  var names = Object.keys(dark ? FROST_TINTS.dark : FROST_TINTS.light);
  if (names.indexOf(choice) >= 0) return choice;
  if (choice === 'session') {
    // Preserve existing chat colors when the random palette grows.
    var legacy = dark ? ['slate', 'plum', 'forest', 'ocean', 'ember', 'graphite']
                      : ['mist', 'lilac', 'sage', 'sand', 'rose', 'pearl'];
    var hash = 0;
    for (var i = 0; i < seed.length; i++) hash = (hash * 31 + seed.charCodeAt(i)) >>> 0;
    return legacy[hash % legacy.length];
  }
  return frostPick(names.filter(function(name) { return name !== 'graphite' && name !== 'pearl'; }),
    randomValue, recent);
}

// Draw each small illustration once in local coordinates, then place copies
// across the glass. Nothing is generated on the animation timer.
function frostMotifs(family) {
  var shapes = [], p;
  function begin() { p = $.NSBezierPath.bezierPath; shapes.push(p); }
  function move(x,y) { p.moveToPoint($.NSMakePoint(x,y)); }
  function line(x,y) { p.lineToPoint($.NSMakePoint(x,y)); }
  function curve(x1,y1,x2,y2,x,y) {
    p.curveToPointControlPoint1ControlPoint2($.NSMakePoint(x,y), $.NSMakePoint(x1,y1), $.NSMakePoint(x2,y2));
  }
  function oval(x,y,rx,ry) { p.appendBezierPathWithOvalInRect($.NSMakeRect(x-rx,y-ry,rx*2,ry*2)); }
  function sparkle() {
    move(0,8); line(2,2); line(8,0); line(2,-2); line(0,-8); line(-2,-2); line(-8,0); line(-2,2); p.closePath;
  }
  if (family === 'orbit') {
    begin(); oval(0,0,6,6); oval(0,0,10,2.3);
    begin(); sparkle();
    begin(); move(3,7); curve(-10,8,-10,-10,5,-6); curve(-1,-5,-3,3,3,7); p.closePath;
    move(5,2); line(9,2); move(7,0); line(7,4);
    begin(); oval(-8,-3,1.5,1.5); oval(-1,5,1.5,1.5); oval(7,1,1.5,1.5);
    move(-7,-2); line(-2,4); move(.5,4.3); line(5.5,1.7);
  } else if (family === 'garden') {
    begin(); move(-6,-6); curve(-10,5,-1,5,7,8); curve(7,-2,5,-8,-6,-6); p.closePath;
    move(-8,-8); line(3,4); move(-2,-2); line(-2,2);
    begin(); oval(0,0,1.8,1.8);
    for (var i = 0; i < 6; i++) {
      var a = Math.PI*i/3, x = Math.cos(a), y = Math.sin(a);
      move(2*x+1.4*y,2*y-1.4*x);
      curve(10*x+5*y,10*y-5*x,10*x-5*y,10*y+5*x,2*x-1.4*y,2*y+1.4*x);
    }
    begin(); move(-3,-8); curve(-1,-4,0,0,1,6);
    move(0,-1); curve(-5,-1,-7,3,-8,6); curve(-2,6,0,3,0,-1);
    move(-1,-4); curve(3,-4,8,-2,8,3); curve(2,3,0,1,-1,-4);
    begin(); move(-6,1); curve(-4,8,3,8,6,2); curve(8,-3,2,-8,-3,-5);
    curve(-8,-2,-3,5,1,2); curve(4,0,1,-3,-1,-1);
  } else if (family === 'studio') {
    begin(); oval(-6,-5,3,2.3); oval(4,-3,3,2.3);
    move(-3,-5); line(-3,5); line(7,8); line(7,-3); move(-3,2); line(7,5);
    begin(); oval(0,0,7.5,7.5); oval(0,0,2,2);
    move(-5,1); curve(-5,3,-3,5,-1,5); move(5,-1); curve(5,-3,3,-5,1,-5);
    begin(); move(-7,-4); line(-7,0); curve(-7,10,7,10,7,0); line(7,-4);
    [-7,3].forEach(function(x) {
      p.appendBezierPathWithRoundedRectXRadiusYRadius($.NSMakeRect(x,-6,4,7),1.8,1.8);
    });
    begin(); [1,4,7,3,5,2].forEach(function(h,i) { move(i*3-7.5,-h); line(i*3-7.5,h); });
  } else {
    begin(); oval(0,0,7,4); oval(1,0,4,7);
    begin(); sparkle();
    begin(); p.appendBezierPathWithRoundedRectXRadiusYRadius($.NSMakeRect(-8,-4,16,10),3,3);
    move(-3,-4); line(-4,-8); line(1,-4);
    begin(); move(-10,0); curve(-7,7,-3,-7,0,0); curve(3,7,7,-7,10,0);
  }
  return shapes;
}

function frostIllustration(family, scale, variant, feature) {
  var shapes = frostMotifs(family);
  var layers = [$.NSBezierPath.bezierPath, $.NSBezierPath.bezierPath, $.NSBezierPath.bezierPath];
  function place(shape, tier, x, y, size, degrees) {
    var transform = $.NSAffineTransform.transform;
    transform.translateXByYBy(x*scale, y*scale);
    transform.rotateByDegrees(degrees);
    transform.scaleBy(size*scale);
    layers[tier].appendBezierPath(transform.transformBezierPath(shapes[shape]));
  }
  if (feature) {
    var focus = family === 'orbit' ? 0 : family === 'garden' ? 1 : 2;
    place(focus, 2, 380, 63, 3.1, family === 'orbit' ? 22 : -12);
    place((focus+1)%4, 1, 415, 77, 1.05, -5);
    place((focus+3)%4, 2, 345, 51, 0.91, 17);
  }
  // Irregular spacing and a softer center keep both lines of a long title legible.
  var positions = [[20,115],[77,92],[127,117],[166,85],[213,108],[258,91],[307,116],
    [352,82],[395,111],[425,73],[18,49],[65,27],[105,64],[151,43],[191,67],
    [228,22],[275,53],[319,31],[362,60],[410,37],[44,84],[84,120],[115,89],
    [148,103],[188,121],[234,78],[283,108],[327,95],[372,121],[421,120],
    [37,18],[75,56],[115,27],[151,16],[180,44],[221,56],[262,14],[307,68],
    [346,18],[386,26]];
  positions.forEach(function(pos, i) {
    var x = pos[0], y = pos[1], edge = Math.min(x, 440-x, y, 128-y);
    var layer = edge < 14 ? 2 : edge < 35 ? 1 : 0;
    if ((y > 86 && y < 111) || (y > 12 && y < 30)) layer = 0;
    if (feature && x >= 335 && y > 31 && y < 94) return;
    var j = i + variant;
    place(j % shapes.length, layer, x, y, 0.81 + (j*7 % 5)*0.1, (j*37 % 49) - 24);
  });
  return layers;
}

function frostGeometryPattern(family, scale, variant) {
  // Coordinates are in the unscaled 440 x 128 card. Paths deliberately
  // continue past the edges and are clipped by the same rounded outline.
  var layers = [$.NSBezierPath.bezierPath, $.NSBezierPath.bezierPath, $.NSBezierPath.bezierPath];
  function point(x,y) { return $.NSMakePoint(x*scale, y*scale); }
  if (family === 'waves') {
    for (var i = 0; i < 14; i++) {
      var y = i*5 + variant*4, wave = layers[i % 4 === 0 ? 1 : 0];
      wave.moveToPoint(point(-12,12+y));
      wave.curveToPointControlPoint1ControlPoint2(point(216,y-18), point(92,y+98), point(154,y-101));
      wave.curveToPointControlPoint1ControlPoint2(point(460,128+y*.2), point(290,y+76), point(360,y-42));
    }
  } else {
    // Interlocking kites with a soft highlight on alternating faces.
    for (var col = -1; col < 9; col++) {
      var x = col*62 + variant*12;
      for (var row = -1; row < 3; row++) {
        var base = row*60 + (col % 2 ? 30 : 0), facet = layers[0];
        facet.moveToPoint(point(x,base));
        facet.lineToPoint(point(x+18,base+35));
        facet.lineToPoint(point(x,base+60));
        facet.lineToPoint(point(x+62,base+30));
        facet.lineToPoint(point(x,base));
        if ((col+row+variant) % 3 !== 0) {
          layers[1].moveToPoint(point(x+18,base+35));
          layers[1].lineToPoint(point(x+62,base+30));
          layers[2].moveToPoint(point(x+18,base+35));
          layers[2].lineToPoint(point(x+62,base+30));
          layers[2].lineToPoint(point(x,base + ((col+variant) % 2 ? 60 : 0)));
          layers[2].closePath;
        }
      }
    }
  }
  return layers;
}

function frostCountdownTick(state, now, hovered) {
  var delta = Math.max(0, now - state.lastTime);
  state.lastTime = Math.max(state.lastTime, now);
  var pause = hovered && state.duration > 0 ? Math.min(delta, Math.max(0, 1.5 - state.paused)) : 0;
  state.paused += pause;
  state.elapsed += delta - pause;
  state.remaining = state.duration > 0 ? Math.max(0, state.duration - state.elapsed) : Infinity;
  state.expired = state.duration > 0 && state.elapsed >= state.duration;
  return state;
}

function frostChatURL(platform, sessionId, candidate) {
  if (typeof candidate !== 'string') return '';
  var uuid = '[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}';
  if (platform === 'Codex' && new RegExp('^codex://threads/' + uuid + '$').test(candidate) &&
      candidate === 'codex://threads/' + sessionId.replace(/^codex-/, '')) return candidate;
  if (platform === 'Claude' && /^claude:\/\/claude\.ai\/epitaxy\/local_[A-Za-z0-9-]{1,64}$/.test(candidate)) return candidate;
  return '';
}

function run(argv) {
  var message   = argv[0] || 'peon-ping';
  var color     = argv[1] || 'blue';
  var slot      = parseInt(argv[3], 10) || 0;
  var dismiss   = argv[4] !== undefined && argv[4] !== '' ? parseFloat(argv[4]) : 5;
  if (!isFinite(dismiss) || dismiss < 0) dismiss = 5;
  // Fields after the fixed head are located relative to the position token,
  // which notify.sh always passes and which is always one of six known values.
  // That keeps the theme working if upstream inserts an argument.
  var POSITIONS = { 'top-right': 1, 'top-left': 1, 'top-center': 1, 'bottom-right': 1, 'bottom-left': 1, 'bottom-center': 1 };
  var TYPES = { complete: 1, permission: 1, limit: 1, idle: 1, question: 1 };
  var pi = -1;
  for (var ai = 5; ai < argv.length; ai++) { if (POSITIONS[argv[ai]]) { pi = ai; break; } }
  if (pi < 0) pi = 9;
  function at(i) { return (i >= 0 && i < argv.length && argv[i] !== undefined) ? String(argv[i]) : ''; }
  var argBundle = at(pi - 4);
  var idePid    = parseInt(at(pi - 3), 10) || 0;
  var subtitle  = at(pi - 1);
  var position  = POSITIONS[at(pi)] ? at(pi) : 'top-right';
  var notifType = TYPES[at(pi + 1)] ? at(pi + 1) : '';
  var screenIdx = /^\d+$/.test(at(pi + 3)) ? parseInt(at(pi + 3), 10) : -1;
  var showClose = (at(pi + 4) || 'true') === 'true';

  var env = $.NSProcessInfo.processInfo.environment;
  function envStr(k) { var v = env.objectForKey(k); return (v && !v.isNil()) ? ObjC.unwrap(v) : ''; }
  var sessionId    = envStr('PEON_SESSION_ID');
  var peonDir      = envStr('PEON_DIR') || (envStr('HOME') + '/.claude/hooks/peon-ping');
  var clickCommand = envStr('PEON_CLICK_COMMAND');
  var hostBundle   = envStr('__CFBundleIdentifier');

  // Optional user settings: $PEON_DIR/frost.json, e.g.
  //   {"scale": 1.1, "tint": "random", "appearance": "system",
  //    "accents": {"Claude": [0.85,0.47,0.34], "Codex": [0.06,0.64,0.50]}}
  // Environment variables (PEON_FROST_*) override the file.
  var cfg = {};
  try {
    var cfgRaw = $.NSString.stringWithContentsOfFileEncodingError($(peonDir + '/frost.json'), 4, null);
    if (cfgRaw && !cfgRaw.isNil()) cfg = JSON.parse(ObjC.unwrap(cfgRaw)) || {};
  } catch (e) { cfg = {}; }
  function setting(envName, key, dflt) { var v = envStr(envName); if (v) return v; if (cfg[key] !== undefined && cfg[key] !== null && cfg[key] !== '') return String(cfg[key]); return dflt; }
  var S = parseFloat(setting('PEON_FROST_SCALE', 'scale', '1')) || 1;

  // ── Structured text: owned metadata or legacy sidecar, then plain message ──
  var count = 1;
  var m = message.match(/^\((\d+)\)\s+(.*)$/);
  if (m) { count = parseInt(m[1], 10) || 1; message = m[2]; }

  var platform = '', project = '', chat = '', clickURL = '', durationSeconds, recentStyles = {};
  if (sessionId) {
    try {
      var path = envStr('PEON_FROST_METADATA') || peonDir + '/.label-parts/' + sessionId.replace(/[^A-Za-z0-9._-]/g, '_').slice(0, 120) + '.json';
      var raw = $.NSString.stringWithContentsOfFileEncodingError($(path), 4, null);
      if (raw && !raw.isNil()) {
        var j = JSON.parse(ObjC.unwrap(raw));
        platform = String(j.platform || ''); project = String(j.project || ''); chat = String(j.chat || '');
        clickURL = frostChatURL(platform, sessionId, j.click_url);
        durationSeconds = j.duration_seconds;
        recentStyles = j.recent_styles || {};
      }
    } catch (e) {}
  }
  if (!platform && !project) {
    var pm = message.match(/^(Codex|Claude)(?:\s+(\S+))?(?:\s+-\s+(.*))?$/);
    if (pm) { platform = pm[1]; project = pm[2] || ''; chat = pm[3] || ''; }
    else { project = message; }
  }

  // ── Semantics ──
  var typeKey = notifType;
  if (!typeKey) typeKey = (color === 'red') ? 'attention' : (color === 'yellow') ? 'idle' : 'complete';
  var STATUS = {
    complete:   { text: 'Response ready', tone: 'green'   },
    permission: { text: 'Needs approval', tone: 'amber'   },
    question:   { text: 'Input needed',   tone: 'amber'   },
    idle:       { text: 'Standing by',    tone: 'neutral' },
    limit:      { text: 'Limit reached',  tone: 'red'     },
    attention:  { text: 'Attention',      tone: 'red'     }
  };
  var st = STATUS[typeKey] || STATUS.complete;
  if (typeKey === 'limit' && (subtitle === 'Rate limit' || subtitle === 'Output token cap')) {
    st = {text: subtitle === 'Rate limit' ? 'Rate limit reached' : 'Response length limit', tone: 'red'};
    subtitle = '';
  }
  var statusGlyph = { complete: 'checkmark.circle.fill', permission: 'hand.raised.fill', question: 'questionmark.circle.fill',
    idle: 'pause.circle.fill', limit: 'exclamationmark.triangle.fill', attention: 'exclamationmark.circle.fill' };
  var chipText = st.text + (count > 1 ? '  ×' + count : '');

  var GENERIC = { 'done':1, 'complete':1, 'completed':1, 'task complete':1, 'needs approval':1,
                  'approval needed':1, 'waiting':1, 'idle':1, 'standing by':1, 'limit reached':1,
                  'input required':1, 'input needed':1, 'error':1, 'needs input':1 };
  var timeLabel = typeKey === 'complete' ? frostDurationLabel(durationSeconds) : '';
  var detail = timeLabel ? '' : subtitle.trim();
  if (GENERIC[detail.toLowerCase()] || detail.toLowerCase() === st.text.toLowerCase()) detail = '';

  // Platform accent
  var ACCENT = {
    Claude: [0.851, 0.467, 0.341],   // terracotta
    Codex:  [0.063, 0.639, 0.498]    // green
  };
  if (cfg.accents && typeof cfg.accents === 'object') {
    for (var ak in cfg.accents) { var av = cfg.accents[ak]; if (av && av.length === 3) ACCENT[ak] = [Number(av[0]), Number(av[1]), Number(av[2])]; }
  }
  var accent = ACCENT[platform] || (color === 'red' ? [0.95, 0.30, 0.30] : color === 'yellow' ? [0.95, 0.70, 0.20] : [0.40, 0.60, 0.99]);

  // ── Click target ──
  var PLATFORM_BUNDLE = { Codex: 'com.openai.codex', Claude: 'com.anthropic.claudefordesktop' };
  var targetBundle = argBundle || hostBundle || PLATFORM_BUNDLE[platform] || '';
  var canFocus = !!(clickURL || targetBundle || idePid > 0 || clickCommand);

  // ── Geometry (points) ──
  $.NSApplication.sharedApplication;
  $.NSApp.setActivationPolicy($.NSApplicationActivationPolicyAccessory);
  var dismissName = frostDismissName(sessionId, slot, $.NSProcessInfo.processInfo.processIdentifier);

  var screens = $.NSScreen.screens, target = null;
  if (screenIdx >= 0 && screenIdx < screens.count) target = screens.objectAtIndex(screenIdx);
  if (!target) {
    var mouse = $.NSEvent.mouseLocation; target = screens.objectAtIndex(0);
    for (var s = 0; s < screens.count; s++) {
      var f = screens.objectAtIndex(s).frame;
      if (mouse.x >= f.origin.x && mouse.x <= f.origin.x + f.size.width &&
          mouse.y >= f.origin.y && mouse.y <= f.origin.y + f.size.height) { target = screens.objectAtIndex(s); break; }
    }
  }
  // visibleFrame can reserve a side Dock / menu bar and move a corner banner
  // far inward on the built-in screen. Anchor the visible card to the display;
  // transparent shadow padding must never become an extra edge inset.
  var edgeAnchor = setting('PEON_FROST_EDGE_ANCHOR', 'edge_anchor', 'screen');
  var vf = edgeAnchor === 'visible' ? target.visibleFrame : target.frame;
  var displayId = ObjC.unwrap(target.deviceDescription.objectForKey($('NSScreenNumber')));
  var slotDirectory = peonDir + '/.frost-slots', slotScope = displayId + '-' + position;
  var slotLease = frostWaitForSlot(slotDirectory, slotScope, 2);
  if (!slotLease) { console.log('[frost] all five display slots are occupied'); return; }
  var displaySlot = slotLease.slot;
  var geometry = frostGeometry({x: vf.origin.x, y: vf.origin.y, w: vf.size.width, h: vf.size.height},
    position, displaySlot, S, setting('PEON_FROST_MARGIN', 'margin', '8'));
  S = geometry.scale;
  var cardW = geometry.w, cardH = geometry.h, cx = geometry.x, cy = geometry.y;
  var pad = Math.round(18 * S), radius = 18 * S, shadowPad = Math.round(28 * S);
  var winW = cardW + shadowPad * 2, winH = cardH + shadowPad * 2;

  var DEBUG = !!envStr('PEON_FROST_DEBUG');
  function dlog(m) { if (DEBUG) console.log('[frost] ' + m); }
  dlog('anchor=' + edgeAnchor + ' screen=' + JSON.stringify({x: vf.origin.x, y: vf.origin.y, w: vf.size.width, h: vf.size.height}) + ' card=' + cx + ',' + cy + ' ' + cardW + 'x' + cardH + ' pos=' + position + ' upstreamSlot=' + slot + ' displaySlot=' + displaySlot + ' dismiss=' + dismiss);
  dlog('text platform=' + platform + ' project=' + project + ' chat=' + chat.slice(0, 40) + ' type=' + typeKey + ' target=' + targetBundle + ' canFocus=' + canFocus + ' chatLink=' + !!clickURL);
  var nonActivating = 1 << 7;
  var win = $.NSPanel.alloc.initWithContentRectStyleMaskBackingDefer(
    $.NSMakeRect(cx - shadowPad, cy - shadowPad, winW, winH),
    $.NSWindowStyleMaskBorderless | nonActivating, $.NSBackingStoreBuffered, false);
  win.setBackgroundColor($.NSColor.clearColor);
  win.setOpaque(false); win.setHasShadow(false); win.setAlphaValue(0.0);
  win.setLevel($.NSStatusWindowLevel);
  win.setCollectionBehavior($.NSWindowCollectionBehaviorCanJoinAllSpaces | $.NSWindowCollectionBehaviorStationary | $.NSWindowCollectionBehaviorFullScreenAuxiliary);
  win.contentView.wantsLayer = true;

  var isDark = true;
  var appearanceOverride = setting('PEON_FROST_APPEARANCE', 'appearance', ''); // light | dark | system
  if (appearanceOverride === 'light' || appearanceOverride === 'dark') {
    isDark = appearanceOverride === 'dark';
    try { win.setAppearance($.NSAppearance.appearanceNamed($(isDark ? 'NSAppearanceNameDarkAqua' : 'NSAppearanceNameAqua'))); } catch (e) {}
  }
  try {
    isDark = ObjC.unwrap(win.effectiveAppearance.bestMatchFromAppearancesWithNames(
      $(['NSAppearanceNameAqua', 'NSAppearanceNameDarkAqua']))) === 'NSAppearanceNameDarkAqua';
  } catch (e) {}
  var reduceTransparency = false, increaseContrast = false, reduceMotion = false;
  try { reduceTransparency = !!$.NSWorkspace.sharedWorkspace.accessibilityDisplayShouldReduceTransparency; } catch (e) {}
  try { increaseContrast = !!$.NSWorkspace.sharedWorkspace.accessibilityDisplayShouldIncreaseContrast; } catch (e) {}
  try { reduceMotion = !!$.NSWorkspace.sharedWorkspace.accessibilityDisplayShouldReduceMotion; } catch (e) {}
  var plainSurface = reduceTransparency || increaseContrast;
  var patternName = plainSurface ? 'none' : frostPatternChoice(
    setting('PEON_FROST_PATTERN', 'pattern', 'random'), Math.random(), recentStyles.pattern);
  if (!(cfg.accents && cfg.accents[platform])) {
    try {
      var systemAccent = $.NSColor.controlAccentColor.colorUsingColorSpace($.NSColorSpace.sRGBColorSpace);
      accent = [systemAccent.redComponent, systemAccent.greenComponent, systemAccent.blueComponent];
    } catch (e) {}
  }

  var tintPalette = isDark ? FROST_TINTS.dark : FROST_TINTS.light;
  var tintName = plainSurface ? '' : frostTintChoice(isDark, setting('PEON_FROST_TINT', 'tint', 'random'),
    sessionId || platform + ':' + project, Math.random(), recentStyles.tint);
  var colors = (tintPalette[tintName] || []).map(function(rgb) {
    return [(rgb >> 16) / 255, ((rgb >> 8) & 255) / 255, (rgb & 255) / 255];
  });

  function rgba(r, g, b, a) { return $.NSColor.colorWithSRGBRedGreenBlueAlpha(r, g, b, a); }
  // CoreGraphics colors for CALayer properties. Never hand a layer the CGColor of
  // a temporary NSColor: its backing object can be freed before the layer retains
  // it (EXC_ARM_PAC_FAIL in CFRetain, surfaced as SIGKILL).
  function cg(r, g, b, a) { return $.CGColorCreateSRGB(r, g, b, a); }
  var accentColor = rgba(accent[0], accent[1], accent[2], 1.0);

  // ── Card: shadow container → vibrancy (or solid fallback) ──
  var cardRect = $.NSMakeRect(shadowPad, shadowPad, cardW, cardH);
  var container = $.NSView.alloc.initWithFrame(cardRect);
  container.setWantsLayer(true);
  container.layer.masksToBounds = false;
  container.layer.shadowColor = cg(0, 0, 0, 1);
  container.layer.shadowOpacity = isDark ? 0.24 : 0.12;
  container.layer.shadowRadius = 16 * S;
  container.layer.shadowOffset = $.CGSizeMake(0, -5 * S);
  container.layer.shadowPath = $.CGPathCreateWithRoundedRect($.CGRectMake(0, 0, cardW, cardH), radius, radius, null);
  win.contentView.addSubview(container);

  var surface = null;
  try { if (!plainSurface) {
    surface = $.NSVisualEffectView.alloc.initWithFrame($.NSMakeRect(0, 0, cardW, cardH));
    surface.setMaterial(typeof $.NSVisualEffectMaterialPopover === 'number' ? $.NSVisualEffectMaterialPopover : 6);
    surface.setBlendingMode(0);   // behind window
    surface.setState(1);          // active
  }
  } catch (e) { surface = null; }
  if (!surface || surface.isNil()) {
    surface = $.NSView.alloc.initWithFrame($.NSMakeRect(0, 0, cardW, cardH));
    surface.setWantsLayer(true);
    surface.layer.backgroundColor = isDark ? cg(0.11, 0.11, 0.13, 1) : cg(0.97, 0.97, 0.98, 1);
  }
  surface.setWantsLayer(true);
  surface.layer.cornerRadius = radius;
  surface.layer.masksToBounds = true;
  surface.layer.borderWidth = increaseContrast ? 1.5 : 1;
  surface.layer.borderColor = isDark ? cg(1, 1, 1, increaseContrast ? 0.4 : 0.10)
    : cg(0, 0, 0, increaseContrast ? 0.3 : 0.09);
  container.addSubview(surface);

  // Let the native behind-window blur show through the background wash.
  // Text, icons, and controls stay fully opaque on the separate card view.
  var neutralFill = isDark ? rgba(0.085, 0.095, 0.135, plainSurface ? 1 : 0.74)
    : rgba(0.978, 0.985, 1, plainSurface ? 1 : 0.78);
  var gradients = colors.map(function(tc) {
    return $.NSGradient.alloc.initWithStartingColorEndingColor(
      rgba(tc[0], tc[1], tc[2], isDark ? 0.54 : 0.40), rgba(tc[0], tc[1], tc[2], 0));
  });
  var variant = Math.floor(Math.random() * 4);
  var illustration = null;  // Prepared once the available space beside the title is known.
  // Inherit drawRect: type encoding; explicit struct types mismatch on macOS 26.
  ObjC.registerSubclass({ name: 'FrostWash', superclass: 'NSView', methods: {
    'drawRect:': { implementation: function(_rect) {
      $.NSGraphicsContext.saveGraphicsState;
      var path = $.NSBezierPath.bezierPathWithRoundedRectXRadiusYRadius(this.bounds, radius, radius);
      path.addClip;
      neutralFill.setFill; path.fill;
      if (gradients.length) {
        var center = $.NSMakePoint(cardW - 12 * S, cardH * 0.62);
        gradients[0].drawFromCenterRadiusToCenterRadiusOptions(center, 0, center, 310 * S, 0);
        center = $.NSMakePoint(8 * S, -42 * S);
        var reflection = gradients[1] || gradients[0];
        reflection.drawFromCenterRadiusToCenterRadiusOptions(center, 0, center, (gradients[1] ? 255 : 168) * S, 0);
      }
      // Family is selected once above; redraws never reshuffle the decoration.
      if (patternName !== 'none') {
        var ink = colors[0] || accent;
        var lift = isDark ? 0.55 : 0;
        var mix = isDark ? 0.45 : 0.65;
        function inkColor(alpha) {
          return rgba(lift + ink[0]*mix, lift + ink[1]*mix, lift + ink[2]*mix, alpha);
        }
        function stroke(texture, alpha) {
          inkColor(alpha).setStroke;
          texture.setLineWidth(0.9 * S);
          texture.setLineCapStyle(1); texture.setLineJoinStyle(1);
          texture.stroke;
        }
        if (illustration) {
          var opacity = isDark ? [0.038,0.086,0.20] : [0.033,0.078,0.17];
          stroke(illustration[0], opacity[0]);
          stroke(illustration[1], opacity[1]);
          if (patternName === 'prism') {
            inkColor(0.043).setFill;
            illustration[2].fill;
          } else stroke(illustration[2], opacity[2]);
        } else {
          var texture = $.NSBezierPath.bezierPath;
          if (patternName === 'contours') {
            for (var curve = 0; curve < 5; curve++) {
              var offset = curve * 13*S;
              texture.moveToPoint($.NSMakePoint(cardW - 210*S + offset, -8*S));
              texture.curveToPointControlPoint1ControlPoint2($.NSMakePoint(cardW + 10*S, 105*S + offset),
                $.NSMakePoint(cardW - 20*S, 10*S + offset), $.NSMakePoint(cardW - 110*S + offset, 76*S));
            }
          } else {
            for (var speck = 0; speck < 48; speck++) {
              var sx = (12 + (speck % 12)*36 + (Math.floor(speck/12)%2)*12)*S;
              var sy = (8 + Math.floor(speck/12)*34)*S;
              texture.moveToPoint($.NSMakePoint(sx, sy));
              texture.lineToPoint($.NSMakePoint(sx + 2*S, sy + 2*S));
            }
          }
          stroke(texture, isDark ? 0.07 : 0.055);
        }
      }
      $.NSGraphicsContext.restoreGraphicsState;
    }}
  }});
  var wash = $.FrostWash.alloc.initWithFrame($.NSMakeRect(0, 0, cardW, cardH));
  container.addSubview(wash);

  // Everything visual lives in `card` (plain view over the surface) so it stays
  // crisp regardless of vibrancy tinting.
  var card = $.NSView.alloc.initWithFrame(cardRect);
  card.setWantsLayer(true);
  win.contentView.addSubview(card);

  // ── Text helpers ──
  function sysFont(size, weight) { return $.NSFont.systemFontOfSizeWeight(size * S, weight); }
  function label(text, x, y, w, h, font, nsColor, align) {
    var tf = $.NSTextField.alloc.initWithFrame($.NSMakeRect(x, y, w, h));
    tf.setStringValue($(text)); tf.setBezeled(false); tf.setDrawsBackground(false);
    tf.setEditable(false); tf.setSelectable(false);
    tf.setFont(font); tf.setTextColor(nsColor);
    tf.setAlignment(align === 'right' ? $.NSTextAlignmentRight : align === 'center' ? $.NSTextAlignmentCenter : $.NSTextAlignmentLeft);
    tf.cell.setLineBreakMode(4); // truncate tail
    return tf;
  }
  var ruler = label('', 0, 0, 2000, 40, sysFont(12, $.NSFontWeightRegular), $.NSColor.labelColor, 'left');
  function measure(text, font) {
    ruler.setFont(font);
    ruler.setStringValue($(text));
    // Allow for NSTextField's focus inset and fractional backing pixels.
    return Math.ceil(ruler.cell.cellSize.width) + 3;
  }

  var labelColor = $.NSColor.labelColor;
  // Resolve supporting colors from the panel theme; dynamic color copies can
  // resolve against the host app's appearance before the view is attached.
  var secondary = increaseContrast ? labelColor : isDark ? rgba(0.79, 0.81, 0.85, 1) : rgba(0.285, 0.31, 0.36, 1);
  var tertiary = increaseContrast ? labelColor : isDark ? rgba(0.65, 0.68, 0.73, 1) : rgba(0.38, 0.41, 0.46, 1);
  var innerW = cardW - pad * 2;

  // ── Header: native app icon + quiet platform/project context ──
  var headerCenter = cardH - pad - 10.5 * S;
  var headerHeight = 17 * S, headerY = headerCenter - headerHeight / 2;
  var closeSize = 22 * S;
  var rightEdge = cardW - pad + 4 * S;
  if (showClose) rightEdge -= closeSize;

  var iconSize = 26 * S;
  var iconX = pad, iconY = headerCenter - iconSize / 2;
  var appIcon = null;
  try {
    var iconBundle = PLATFORM_BUNDLE[platform] || targetBundle;
    var appURL = iconBundle ? $.NSWorkspace.sharedWorkspace.URLForApplicationWithBundleIdentifier($(iconBundle)) : null;
    if (appURL && !appURL.isNil()) appIcon = $.NSWorkspace.sharedWorkspace.iconForFile(appURL.path);
  } catch (e) {}
  if (appIcon && !appIcon.isNil()) {
    var appImage = $.NSImageView.alloc.initWithFrame($.NSMakeRect(iconX, iconY, iconSize, iconSize));
    appImage.setImage(appIcon); appImage.setImageScaling($.NSImageScaleProportionallyUpOrDown);
    appImage.setAccessibilityLabel($((platform || 'Application') + ' icon'));
    card.addSubview(appImage);
  } else {
    card.addSubview(label(platform ? platform.charAt(0) : '•', iconX, iconY + 2 * S, iconSize, 24 * S,
      sysFont(18, $.NSFontWeightSemibold), accentColor, 'center'));
  }
  // Keep symbol sizing consistent across Mac system fonts. The adjacent
  // label or button carries the accessible name, even on older systems.
  function symbol(name, x, y, size, tint) {
    try {
      var icon = $.NSImage.imageWithSystemSymbolNameAccessibilityDescription($(name), $(''));
      if (!icon || icon.isNil()) return false;
      var view = $.NSImageView.alloc.initWithFrame($.NSMakeRect(x, y, size, size));
      view.setImage(icon);
      view.setImageScaling($.NSImageScaleProportionallyUpOrDown);
      view.setContentTintColor(tint);
      view.setAccessibilityElement(false);
      card.addSubview(view);
      return true;
    } catch (e) { dlog('symbol unavailable: ' + e); return false; }
  }
  var headerX = pad + 31 * S, headerW = Math.max(0, rightEdge - headerX - 8 * S);
  if (timeLabel) {
    var timeFont = sysFont(11.5, $.NSFontWeightRegular), timeWidth = measure(timeLabel, timeFont) + 3 * S;
    var timeX = headerX + headerW - timeWidth;
    card.addSubview(label(timeLabel, timeX, headerY - S, timeWidth, headerHeight, timeFont, secondary, 'right'));
    headerW -= timeWidth + 12 * S;
  }
  var platformText = platform || 'Peon';
  var showProject = chat && project && project !== chat && project !== platformText + ' chat';
  var sourceText = platformText + (showProject ? ' · ' + project : '');
  var appFont = sysFont(13, $.NSFontWeightSemibold);
  var appW = Math.min(measure(platformText, appFont), headerW);
  var appColor = increaseContrast ? labelColor : isDark ? rgba(0.90, 0.92, 0.95, 1) : rgba(0.22, 0.24, 0.28, 1);
  card.addSubview(label(platformText, headerX, headerY, appW, headerHeight, appFont, appColor, 'left'));
  if (showProject) card.addSubview(label(' · ' + project, headerX + appW, headerY,
    Math.max(0, headerW - appW), headerHeight, sysFont(12, $.NSFontWeightRegular), secondary, 'left'));

  // ── Headline: chat title (≤ 2 lines), or project when unnamed ──
  // Designed for the shared 128 pt card. The footer stays clear even at 2 lines.
  var titleFont = sysFont(18.5, $.NSFontWeightSemibold);
  var titleText = frostHeadline(platform, project, chat, message, st.text);
  var eventHeadline = !chat && !project && titleText === st.text;
  if (eventHeadline) chipText = 'Chat details unavailable';
  var titleLines = frostTitleLines(titleText, innerW, function(value) { return measure(value, titleFont); });
  // Measure both lines at their full width before adding a large drawing.
  var feature = false;
  if (FROST_MOTIFS.indexOf(patternName) >= 0) {
    var longest = Math.max.apply(null, titleLines.map(function(line) { return measure(line, titleFont); }));
    feature = patternName !== 'doodles' && innerW - longest >= 100 * S;
    illustration = frostIllustration(patternName, S, variant, feature);
  } else if (patternName === 'waves' || patternName === 'prism') {
    illustration = frostGeometryPattern(patternName, S, variant);
  }
  var lineH = 23 * S, titleTop = cardH - pad - 27 * S;
  if (titleLines.length === 1) titleTop -= lineH / 2;
  for (var li = 0; li < titleLines.length; li++) {
    card.addSubview(label(titleLines[li], pad, titleTop - lineH * (li + 1), innerW, lineH, titleFont, labelColor, 'left'));
  }

  // ── Footer: colored status, optional detail, and a clear destination ──
  var footFont = sysFont(11.5, $.NSFontWeightRegular);
  var footY = 14 * S;
  var hint = clickURL && !clickCommand ? 'Open chat ›' : canFocus ? 'Open app ›' : 'Dismiss';
  var hintFont = sysFont(11.5, $.NSFontWeightMedium);
  var hintW = measure(hint, hintFont) + 4 * S;
  card.addSubview(label(hint, cardW - pad - hintW, footY, hintW, 16 * S, hintFont, secondary, 'right'));
  var statusColor = secondary;
  if (st.tone === 'green') statusColor = isDark ? rgba(0.54, 0.88, 0.74, 1) : rgba(0.035, 0.38, 0.27, 1);
  else if (st.tone === 'amber') statusColor = isDark ? rgba(1, 0.79, 0.48, 1) : rgba(0.49, 0.284, 0.025, 1);
  else if (st.tone === 'red') statusColor = isDark ? rgba(0.99, 0.69, 0.65, 1) : rgba(0.635, 0.145, 0.128, 1);
  // A CALayer keeps a fixed CGColor; resolve high contrast against this panel.
  if (increaseContrast) statusColor = isDark ? rgba(1, 1, 1, 1) : rgba(0, 0, 0, 1);
  var statusX = pad;
  if (!eventHeadline) {
    if (symbol(statusGlyph[typeKey] || statusGlyph.complete, pad + S, footY + 0.5*S, 15*S, statusColor)) statusX += 19*S;
    else chipText = ({complete:'✓', question:'?', idle:'Ⅱ'}[typeKey] || '!') + '  ' + chipText;
  }
  var statusW = Math.min(measure(chipText, hintFont), innerW - hintW - 32 * S);
  var statusLabel = label(chipText, statusX, footY, statusW, 16 * S, hintFont, eventHeadline ? secondary : statusColor, 'left');
  statusLabel.setAccessibilityLabel($(chipText));
  card.addSubview(statusLabel);
  if (detail && detail !== titleText) {
    var detailX = statusX + statusW + 14 * S;
    var detailW = Math.max(0, cardW - pad - hintW - 12 * S - detailX);
    if (detailW >= 88 * S) {
      card.addSubview(label('·', detailX - 14*S, footY, 14*S, 16*S, footFont, tertiary, 'center'));
      card.addSubview(label(detail, detailX, footY, detailW, 16 * S, footFont, secondary, 'left'));
    }
  }

  // ── Progress line (drains toward dismiss) ──
  var progress = null;
  if (dismiss > 0) {
    var pth = $.CGPathCreateMutable();
    $.CGPathMoveToPoint(pth, null, pad + 2 * S, 7 * S);
    $.CGPathAddLineToPoint(pth, null, cardW - pad - 2 * S, 7 * S);
    var track = $.CAShapeLayer.layer;
    track.setPath(pth); track.setFillColor(null);
    track.setStrokeColor(isDark ? cg(1, 1, 1, 0.10) : cg(0, 0, 0, 0.08));
    track.setLineWidth(1.5 * S); track.setLineCap('round');
    card.layer.addSublayer(track);
    progress = $.CAShapeLayer.layer;
    progress.setPath(pth); progress.setFillColor(null);
    var actionCue = st.tone === 'amber' || st.tone === 'red';
    var strokeColor = actionCue || increaseContrast || (st.tone === 'green' && !(cfg.accents && cfg.accents[platform]))
      ? statusColor : accentColor;
    progress.setStrokeColor(cg(strokeColor.redComponent, strokeColor.greenComponent,
      strokeColor.blueComponent, actionCue ? 1 : 0.65));
    progress.setLineWidth(1.5 * S); progress.setLineCap('round'); progress.setStrokeEnd(1.0);
    card.layer.addSublayer(progress);
  }

  // ── Click handling ──
  function activateBundle(bid) {
    if (!bid) return false;
    var apps = $.NSWorkspace.sharedWorkspace.runningApplications;
    for (var i = 0; i < apps.count; i++) {
      var app = apps.objectAtIndex(i), b = app.bundleIdentifier;
      if (!b.isNil() && ObjC.unwrap(b) === bid) { app.activateWithOptions($.NSApplicationActivateIgnoringOtherApps); return true; }
    }
    return false;
  }
  function runClickCommand(cmd) {
    if (!cmd) return false;
    try { var t = $.NSTask.alloc.init; t.setLaunchPath($('/bin/bash')); t.setArguments($(['-lc', cmd])); t.launch; t.waitUntilExit; return t.terminationStatus === 0; }
    catch (e) { return false; }
  }
  var enterDuration = dismiss > 0 ? Math.min(0.18, dismiss / 3) : 0.18;
  var exitDuration = dismiss > 0 ? Math.min(0.16, dismiss / 3) : 0.16;
  var shownAcknowledged = false;
  function acknowledgeShown(allowPartial) {
    if (shownAcknowledged) return true;
    if (!win.isVisible || win.alphaValue <= 0) return false;
    if (!allowPartial && (win.alphaValue < 0.999 || anim.closingAt !== null ||
        $.NSProcessInfo.processInfo.systemUptime - anim.born < enterDuration)) return false;
    var path = envStr('PEON_FROST_ACK_PATH'), attempt = envStr('PEON_FROST_ATTEMPT');
    if (!path || !attempt) return false;
    var ack = {attempt: attempt, pid: $.NSProcessInfo.processInfo.processIdentifier,
      shown_at: Date.now() / 1000, display: displayId, slot: displaySlot,
      visible: true, alpha: win.alphaValue, pattern: patternName, tint: tintName};
    shownAcknowledged = !!$(JSON.stringify(ack)).writeToFileAtomicallyEncodingError($(path), true, 4, null);
    return shownAcknowledged;
  }
  function finishClose() {
    if (anim.finished) return;
    anim.finished = true;
    win.setAlphaValue(0); anim.alpha = 0;
    var ws = $.NSApp.windows;
    for (var w = 0; w < ws.count; w++) ws.objectAtIndex(w).orderOut(null);
    frostReleaseSlot(slotLease);
    $.NSTimer.scheduledTimerWithTimeIntervalTargetSelectorUserInfoRepeats(0.05, $.NSApp, 'terminate:', null, false);
  }
  function closeOverlay(broadcast) {
    if (anim.finished || anim.closingAt !== null) return;
    // A user click during entrance proves display, even before the normal ACK.
    // Record it once so delivery cannot replay an already dismissed banner.
    if (broadcast !== false) acknowledgeShown(true);
    anim.closingAt = $.NSProcessInfo.processInfo.systemUptime;
    anim.closeAlpha = win.alphaValue; anim.closeOffset = anim.offset;
    // Set the guard before broadcasting, because our own observer also receives it.
    if (broadcast !== false) $.NSDistributedNotificationCenter.defaultCenter.postNotificationNameObject($(dismissName), $.NSString.string);
    if (anim.expired) finishClose();
    else setTickRate(frameInterval);
  }
  ObjC.registerSubclass({
    name: 'FrostHandler', superclass: 'NSObject',
    methods: {
      'focusAndClose:': { types: ['void', ['id']], implementation: function(_s) {
        var ok = false;
        if (clickCommand) { activateBundle(targetBundle); ok = runClickCommand(clickCommand); }
        else if (clickURL) {
          try { ok = $.NSWorkspace.sharedWorkspace.openURL($.NSURL.URLWithString($(clickURL))); }
          catch (e) { dlog('chat navigation failed: ' + e); }
        }
        if (!ok) ok = activateBundle(targetBundle);
        if (!ok && idePid > 0) {
          var ide = $.NSRunningApplication.runningApplicationWithProcessIdentifier(idePid);
          if (ide && !ide.isNil()) { ide.activateWithOptions($.NSApplicationActivateIgnoringOtherApps); ok = true; }
        }
        closeOverlay();
      }},
      'justClose:': { types: ['void', ['id']], implementation: function(_s) { closeOverlay(); }},
      'snapshot:': { types: ['void', ['id']], implementation: function(_timer) { writeSnapshot(); }},
      'acknowledge:': { types: ['void', ['id']], implementation: function(timer) {
        if (acknowledgeShown(false)) timer.invalidate;
      }},
      'tick:': { types: ['void', ['id']], implementation: function(timer) {
        if (anim.finished) { timer.invalidate; return; }
        var now = $.NSProcessInfo.processInfo.systemUptime, alpha, offset;
        if (anim.closingAt !== null) {
          var exit = Math.min(1, Math.max(0, (now - anim.closingAt) / exitDuration));
          var leave = exit * exit;
          alpha = anim.closeAlpha * (1 - leave);
          offset = anim.closeOffset + (6 * S - anim.closeOffset) * leave;
          if (exit >= 1) { timer.invalidate; finishClose(); return; }
        } else {
          var mouse = $.NSEvent.mouseLocation;
          var hovered = mouse.x >= cx && mouse.x <= cx + cardW && mouse.y >= cy && mouse.y <= cy + cardH;
          frostCountdownTick(anim, now, hovered);
          if (progress) progress.setStrokeEnd(Math.max(0, 1 - anim.elapsed / anim.duration));
          var enter = Math.min(1, Math.max(0, (now - anim.born) / enterDuration));
          // Leave enough movement after AppKit draws the first frame, even
          // when the first tick is delayed by a busy display.
          var arrive = enter * enter * (3 - 2 * enter);
          var fade = Math.max(0, 1 - anim.remaining / exitDuration);
          fade *= fade;
          alpha = Math.min(arrive, 1 - fade);
          offset = Math.min(1, 1 - arrive + fade) * 6 * S;
        }
        if (reduceMotion) offset = 0;
        if (alpha !== anim.alpha) { win.setAlphaValue(alpha); anim.alpha = alpha; }
        if (offset !== anim.offset) {
          win.setFrameOrigin($.NSMakePoint(cx - shadowPad,
            cy - shadowPad + (position.indexOf('bottom') === 0 ? -offset : offset)));
          anim.offset = offset;
        }
        if (anim.expired) { timer.invalidate; closeOverlay(false); }
        else if (anim.closingAt === null && enter >= 1) {
          // The only moving part after entrance is the countdown. Persistent
          // banners need no animation timer at all until a click or dismissal.
          setTickRate(!progress ? 0 : anim.remaining > exitDuration + .05 ? 1/30 : frameInterval);
        }
      }},
      'siblingDismiss:': { types: ['void', ['id']], implementation: function(_n) { closeOverlay(false); }}
    }
  });
  var handler = $.FrostHandler.alloc.init;

  var hit = $.NSButton.alloc.initWithFrame($.NSMakeRect(0, 0, cardW, cardH));
  hit.setTitle($('')); hit.setBordered(false); hit.setTransparent(true);
  var actionLabel = clickURL && !clickCommand ? 'Open ' + platform + ' chat' : canFocus ? 'Focus ' + (platform || 'application') : 'Dismiss notification';
  hit.setAccessibilityLabel($([actionLabel, titleText, sourceText, chipText, timeLabel || detail].filter(Boolean).join(', ')));
  if (titleLines[titleLines.length - 1].endsWith('…')) hit.setToolTip($(titleText));
  hit.setTarget(handler); hit.setAction(canFocus ? 'focusAndClose:' : 'justClose:');
  card.addSubview(hit);

  if (showClose) {
    var xX = cardW - pad - closeSize + 3 * S, xY = headerCenter - closeSize / 2;
    if (!symbol('xmark', xX + 4*S, xY + 4*S, 14*S, secondary))
      card.addSubview(label('×', xX, xY, closeSize, closeSize, sysFont(17, $.NSFontWeightRegular), secondary, 'center'));
    var xb = $.NSButton.alloc.initWithFrame($.NSMakeRect(xX - 6 * S, xY - 6 * S, closeSize + 12 * S, closeSize + 12 * S));
    xb.setTitle($('')); xb.setBordered(false); xb.setTransparent(true);
    xb.setAccessibilityLabel($('Dismiss notification'));
    xb.setTarget(handler); xb.setAction('justClose:');
    card.addSubview(xb);
  }

  // ── Show + timers ──
  var born = $.NSProcessInfo.processInfo.systemUptime;
  var anim = { duration: dismiss, lastTime: born, elapsed: 0, paused: 0, born: born,
    closingAt: null, closeAlpha: 1, closeOffset: 0, offset: reduceMotion ? 0 : 6 * S,
    alpha: 0, expired: false, finished: false };
  win.setFrameOrigin($.NSMakePoint(cx - shadowPad,
    cy - shadowPad + (position.indexOf('bottom') === 0 ? -anim.offset : anim.offset)));
  win.orderFrontRegardless;
  // Drive nonactivating panels directly: the animator proxy can stall at alpha 0.
  var frameInterval = dismiss > 0 ? Math.min(1 / 60, dismiss / 6) : 1 / 60;
  var tickTimer, tickInterval;
  function setTickRate(interval) {
    if (interval === tickInterval) return;
    if (tickTimer) tickTimer.invalidate;
    tickInterval = interval;
    tickTimer = interval ? $.NSTimer.scheduledTimerWithTimeIntervalTargetSelectorUserInfoRepeats(
      interval, handler, 'tick:', null, true) : null;
  }
  setTickRate(frameInterval);
  if (envStr('PEON_FROST_ACK_PATH') && envStr('PEON_FROST_ATTEMPT'))
    $.NSTimer.scheduledTimerWithTimeIntervalTargetSelectorUserInfoRepeats(Math.min(0.05, enterDuration / 2), handler, 'acknowledge:', null, true);
  // PEON_FROST_SNAPSHOT=/path.png writes the rendered card (minus the live blur)
  // to a PNG — display-independent proof of layout for debugging and docs.
  var snapPath = envStr('PEON_FROST_SNAPSHOT');
  function writeSnapshot() {
    try {
      var sv = win.contentView;
      var rep = sv.bitmapImageRepForCachingDisplayInRect(sv.bounds);
      sv.cacheDisplayInRectToBitmapImageRep(sv.bounds, rep);
      var png = rep.representationUsingTypeProperties(4 /* NSBitmapImageFileTypePNG */, $.NSDictionary.dictionary);
      png.writeToFileAtomically($(snapPath), true);
      dlog('snapshot written ' + snapPath);
    } catch (e) { dlog('snapshot failed ' + e); }
  }
  if (snapPath) $.NSTimer.scheduledTimerWithTimeIntervalTargetSelectorUserInfoRepeats(0.2, handler, 'snapshot:', null, false);
  dlog('shown tint=' + (tintName || 'none') + ' posIdx=' + pi + ' isDark=' + isDark + ' vibrancy=' + (surface.className ? ObjC.unwrap(surface.className) : '?') + ' frame=' + JSON.stringify({x: win.frame.origin.x, y: win.frame.origin.y, w: win.frame.size.width, h: win.frame.size.height}) + ' visible=' + win.isVisible + ' key=' + win.isKeyWindow + ' active=' + $.NSApp.isActive);

  if (dismiss > 0 && isFinite(dismiss)) {
    // Includes the cumulative hover grace, while staying within Peon's watchdog.
    $.NSTimer.scheduledTimerWithTimeIntervalTargetSelectorUserInfoRepeats(dismiss + 1.5 + 0.3, $.NSApp, 'terminate:', null, false);
  }
  $.NSDistributedNotificationCenter.defaultCenter.addObserverSelectorNameObject(handler, 'siblingDismiss:', $(dismissName), $.NSString.string);

  $.NSApp.run;
}
