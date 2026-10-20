#!/usr/bin/env osascript -l JavaScript
// Explicitly invoked history viewer. Shown labels only; never replay or sound.
ObjC.import('Cocoa');

function frostChatURL(platform, sessionId, candidate) {
  if (typeof candidate !== 'string') return '';
  sessionId = typeof sessionId === 'string' ? sessionId : '';
  var uuid = '[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}';
  if (platform === 'Codex' && new RegExp('^codex://threads/' + uuid + '$').test(candidate) &&
      candidate === 'codex://threads/' + sessionId.replace(/^codex-/, '')) return candidate;
  if (platform === 'Claude' && /^claude:\/\/claude\.ai\/epitaxy\/local_[A-Za-z0-9-]{1,64}$/.test(candidate)) return candidate;
  return '';
}

function frostRecentDestination(row) {
  var bundle = row.platform === 'Codex' ? 'com.openai.codex' : row.platform === 'Claude' ? 'com.anthropic.claudefordesktop' : '';
  return {url: frostChatURL(row.platform, row.session_id, row.click_url), bundle: bundle};
}

function run(argv) {
  if (!argv[0]) throw new Error('A private history snapshot is required');
  var raw = $.NSString.stringWithContentsOfFileEncodingError($(argv[0]), 4, null);
  var parsed = JSON.parse(ObjC.unwrap(raw));
  if (!Array.isArray(parsed)) throw new Error('History must be a JSON array');
  var rows = parsed.filter(function(row) { return row && typeof row === 'object' && !Array.isArray(row); }).slice(0, 20);
  var app = $.NSApplication.sharedApplication;
  app.setActivationPolicy(0 /* regular: explicit user invocation may focus */);
  ObjC.registerSubclass({name: 'FrostRecentHandler', superclass: 'NSObject', protocols: ['NSWindowDelegate'], methods: {
    'windowWillClose:': {types: ['void', ['id']], implementation: function() {
      $.NSTimer.scheduledTimerWithTimeIntervalTargetSelectorUserInfoRepeats(0.05, app, 'terminate:', null, false);
    }},
    'focusRecent:': {types: ['void', ['id']], implementation: function() {
      app.activateIgnoringOtherApps(true);
      win.makeKeyAndOrderFront(null);
      win.orderFrontRegardless;
    }},
    'openRecent:': {types: ['void', ['id']], implementation: function(sender) {
      var target = frostRecentDestination(rows[Number(sender.tag)] || {}), workspace = $.NSWorkspace.sharedWorkspace;
      if (target.url && workspace.openURL($.NSURL.URLWithString($(target.url)))) return;
      if (target.bundle) {
        var applicationURL = workspace.URLForApplicationWithBundleIdentifier($(target.bundle));
        if (applicationURL) workspace.openURL(applicationURL);
      }
    }}
  }});
  var handler = $.FrostRecentHandler.alloc.init;
  var width = 720, height = 610, rowHeight = 92;
  var win = $.NSWindow.alloc.initWithContentRectStyleMaskBackingDefer($.NSMakeRect(0, 0, width, height),
    1 | 2 | 4 | 8 /* titled, closable, miniaturizable, resizable */, 2, false);
  win.setTitle($('Frost Recent Notifications'));
  win.setDelegate(handler);
  win.setReleasedWhenClosed(false);
  win.setMinSize($.NSMakeSize(width, 380));
  var content = win.contentView;
  var rowFields = [];
  function label(parent, text, frame, font, supporting) {
    var field = $.NSTextField.alloc.initWithFrame(frame);
    field.setStringValue($(String(text || '')));
    field.setEditable(false); field.setSelectable(false); field.setBordered(false); field.setDrawsBackground(false);
    field.setFont($.NSFont.systemFontOfSize(font));
    field.setTextColor(supporting ? $.NSColor.secondaryLabelColor : $.NSColor.labelColor);
    field.setLineBreakMode(4 /* truncate tail */);
    parent.addSubview(field);
    rowFields.push(field);
    return field;
  }
  label(content, 'Recently shown · ' + rows.length + ' of 20', $.NSMakeRect(22, height - 43, width - 44, 24), 16, false);
  var scroll = $.NSScrollView.alloc.initWithFrame($.NSMakeRect(0, 0, width, height - 60));
  scroll.setHasVerticalScroller(true); scroll.setAutohidesScrollers(true);
  scroll.setAutoresizingMask(2 | 16);
  var documentHeight = Math.max(height - 60, rows.length * rowHeight + 20);
  var document = $.NSView.alloc.initWithFrame($.NSMakeRect(0, 0, width - 20, documentHeight));
  scroll.setDocumentView(document); content.addSubview(scroll);
  var formatter = $.NSDateFormatter.alloc.init;
  formatter.setDateStyle(2); formatter.setTimeStyle(2);
  var names = {complete: 'Completed', permission: 'Needs approval', question: 'Needs input', limit: 'Limit reached', idle: 'Waiting'};
  rows.forEach(function(row, index) {
    var y = documentHeight - 14 - (index + 1) * rowHeight;
    var platform = row.platform === 'Codex' || row.platform === 'Claude' ? row.platform : 'Application';
    var headline = row.chat || row.project || names[row.status] || 'Notification';
    label(document, headline, $.NSMakeRect(22, y + 52, width - 190, 26), 17, false);
    label(document, [platform, row.project, names[row.status] || 'Notification'].filter(Boolean).join(' · '),
      $.NSMakeRect(22, y + 28, width - 190, 22), 12, true);
    var timestamp = Number(row.timestamp);
    var date = isFinite(timestamp) && timestamp > 0 ? ObjC.unwrap(formatter.stringFromDate($.NSDate.dateWithTimeIntervalSince1970(timestamp))) : 'Time unavailable';
    label(document, date, $.NSMakeRect(22, y + 6, width - 190, 22), 12, true);
    var destination = frostRecentDestination(row);
    var button = $.NSButton.alloc.initWithFrame($.NSMakeRect(width - 140, y + 25, 102, 32));
    button.setTitle($(destination.url ? 'Open chat' : 'Open app'));
    button.setBezelStyle(1); button.setTarget(handler); button.setAction('openRecent:'); button.setTag(index);
    button.setEnabled(!!(destination.url || destination.bundle)); document.addSubview(button);
  });
  if (!rows.length) label(document, 'No notifications have been shown yet.', $.NSMakeRect(22, documentHeight - 58, width - 70, 28), 15, false);
  scroll.contentView.scrollToPoint($.NSMakePoint(0, documentHeight - scroll.contentView.bounds.size.height));
  scroll.reflectScrolledClipView(scroll.contentView);
  win.center;
  app.finishLaunching;
  win.makeKeyAndOrderFront(null);
  $.NSTimer.scheduledTimerWithTimeIntervalTargetSelectorUserInfoRepeats(0.05, handler, 'focusRecent:', null, false);
  $.NSApp.run;
}
