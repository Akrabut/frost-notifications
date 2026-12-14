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

function frostRecentText(row) {
  var names = {complete: 'Response ready', permission: 'Approval requested', question: 'Input requested',
    limit: 'Limit reached', idle: 'Waiting'};
  var app = row.platform === 'Codex' || row.platform === 'Claude' ? row.platform : 'Application';
  var title = row.chat || row.project || 'Chat details unavailable';
  var project = row.project && row.project !== title && row.project !== app + ' chat' ? row.project : '';
  var context = [app, project, names[row.status] || 'Notification'].filter(Boolean).join(' · ');
  return {title: title, context: context};
}

function run(argv) {
  if (!argv[0]) throw new Error('A private history snapshot is required');
  var raw = $.NSString.stringWithContentsOfFileEncodingError($(argv[0]), 4, null);
  var parsed = JSON.parse(ObjC.unwrap(raw));
  if (!Array.isArray(parsed)) throw new Error('History must be a JSON array');
  var rows = parsed.filter(function(row) { return row && typeof row === 'object' && !Array.isArray(row); }).slice(0, 20);
  var app = $.NSApplication.sharedApplication;
  app.setActivationPolicy(0 /* regular: explicit user invocation may focus */);
  // A top-origin document keeps the newest row in place on resize.
  ObjC.registerSubclass({name:'FrostRecentList', superclass:'NSView', methods:{
    'isFlipped': {types:['bool', []], implementation:function() { return true; }}
  }});
  ObjC.registerSubclass({name: 'FrostRecentHandler', superclass: 'NSObject', protocols: ['NSWindowDelegate'], methods: {
    'windowWillClose:': {types: ['void', ['id']], implementation: function() {
      $.NSTimer.scheduledTimerWithTimeIntervalTargetSelectorUserInfoRepeats(0.05, app, 'terminate:', null, false);
    }},
    'focusRecent:': {types: ['void', ['id']], implementation: function() {
      app.activateIgnoringOtherApps(true);
      win.makeKeyAndOrderFront(null);
      win.orderFrontRegardless;
      win.makeFirstResponder(search);
    }},
    'filterRecent:': {types: ['void', ['id']], implementation: function() {
      filterRows(ObjC.unwrap(search.stringValue));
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
  var width = 720, height = 610, rowHeight = 72, headerHeight = 62;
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
    field.setFont($.NSFont.systemFontOfSizeWeight(font, supporting ? $.NSFontWeightRegular : $.NSFontWeightSemibold));
    field.setTextColor(supporting ? $.NSColor.secondaryLabelColor : $.NSColor.labelColor);
    field.setLineBreakMode(4 /* truncate tail */);
    parent.addSubview(field);
    rowFields.push(field);
    return field;
  }
  var heading = label(content, 'Recent notifications', $.NSMakeRect(20, height - 43, 320, 25), 18, false);
  heading.setAutoresizingMask($.NSViewMinYMargin);
  var search = $.NSSearchField.alloc.initWithFrame($.NSMakeRect(width - 302, height - 45, 280, 28));
  search.setPlaceholderString($('Search chats, projects or status'));
  search.setAccessibilityLabel($('Search recent notifications'));
  search.setAutoresizingMask($.NSViewMinXMargin | $.NSViewMinYMargin);
  search.setSendsSearchStringImmediately(true);
  search.setTarget(handler); search.setAction('filterRecent:');
  content.addSubview(search);
  var scroll = $.NSScrollView.alloc.initWithFrame($.NSMakeRect(0, 0, width, height - headerHeight));
  scroll.setHasVerticalScroller(true); scroll.setAutohidesScrollers(true);
  scroll.setAutoresizingMask($.NSViewWidthSizable | $.NSViewHeightSizable);
  var document = $.FrostRecentList.alloc.initWithFrame($.NSMakeRect(0, 0, scroll.contentSize.width, rowHeight));
  document.setAutoresizingMask($.NSViewWidthSizable);
  scroll.setDocumentView(document); content.addSubview(scroll);
  var formatter = $.NSDateFormatter.alloc.init;
  formatter.setDateStyle(2); formatter.setTimeStyle(1); formatter.setDoesRelativeDateFormatting(true);
  var icons = {};
  var entries = rows.map(function(row, index) {
    var info = frostRecentText(row), destination = frostRecentDestination(row);
    var w = document.bounds.size.width;
    var item = $.NSView.alloc.initWithFrame($.NSMakeRect(0, index*rowHeight, w, rowHeight));
    item.setAutoresizingMask($.NSViewWidthSizable);
    document.addSubview(item);
    if (destination.bundle && !icons[destination.bundle]) {
      var workspace = $.NSWorkspace.sharedWorkspace;
      var url = workspace.URLForApplicationWithBundleIdentifier($(destination.bundle));
      if (url && !url.isNil()) icons[destination.bundle] = workspace.iconForFile(url.path);
    }
    if (icons[destination.bundle]) {
      var icon = $.NSImageView.alloc.initWithFrame($.NSMakeRect(20, 18, 36, 36));
      icon.setImage(icons[destination.bundle]); icon.setImageScaling($.NSImageScaleProportionallyUpOrDown);
      item.addSubview(icon);
    }
    var title = label(item, info.title, $.NSMakeRect(66, 36, w - 206, 22), 15, false);
    title.setAutoresizingMask($.NSViewWidthSizable); title.setToolTip($(info.title));
    var timestamp = Number(row.timestamp);
    var date = isFinite(timestamp) && timestamp > 0 ? ObjC.unwrap(formatter.stringFromDate($.NSDate.dateWithTimeIntervalSince1970(timestamp))) : 'Time unavailable';
    var when = label(item, date, $.NSMakeRect(0, 14, 210, 19), 12, true);
    var timeWidth = Math.min(210, Math.ceil(when.cell.cellSize.width) + 4);
    when.setFrame($.NSMakeRect(w - 140 - timeWidth, 14, timeWidth, 19));
    when.setAlignment($.NSTextAlignmentRight); when.setAutoresizingMask($.NSViewMinXMargin);
    var context = label(item, info.context, $.NSMakeRect(66, 14, w - 222 - timeWidth, 19), 12, true);
    context.setAutoresizingMask($.NSViewWidthSizable); context.setToolTip($(info.context));
    var separator = $.NSBox.alloc.initWithFrame($.NSMakeRect(66, 0, w - 88, 1));
    separator.setBoxType($.NSBoxSeparator); separator.setAutoresizingMask($.NSViewWidthSizable);
    item.addSubview(separator);
    var button = $.NSButton.alloc.initWithFrame($.NSMakeRect(w - 122, 20, 104, 32));
    button.setAutoresizingMask($.NSViewMinXMargin);
    button.setTitle($(destination.url ? 'Open chat' : 'Open app'));
    button.setAccessibilityLabel($(ObjC.unwrap(button.title) + ', ' + info.title));
    button.setBezelStyle(1); button.setTarget(handler); button.setAction('openRecent:'); button.setTag(index);
    button.setEnabled(!!(destination.url || destination.bundle)); item.addSubview(button);
    return {view: item, text: (info.title + ' ' + info.context).toLowerCase()};
  });
  var empty = label(document, rows.length ? 'No matching notifications' : 'No notifications have been shown yet.',
                    $.NSMakeRect(20, 24, width - 64, 24), 14, true);
  function filterRows(query) {
    var terms = query.toLowerCase().trim().split(/\s+/), count = 0;
    entries.forEach(function(entry) {
      var show = terms.every(function(term) { return entry.text.indexOf(term) >= 0; });
      entry.view.setHidden(!show);
      if (show) entry.view.setFrameOrigin($.NSMakePoint(0, rowHeight * count++));
    });
    empty.setHidden(count > 0);
    document.setFrameSize($.NSMakeSize(scroll.contentSize.width, Math.max(1, count) * rowHeight));
    scroll.contentView.scrollToPoint($.NSMakePoint(0, 0));
    scroll.reflectScrolledClipView(scroll.contentView);
  }
  filterRows('');
  win.center;
  app.finishLaunching;
  win.makeKeyAndOrderFront(null);
  $.NSTimer.scheduledTimerWithTimeIntervalTargetSelectorUserInfoRepeats(0.05, handler, 'focusRecent:', null, false);
  $.NSApp.run;
}
