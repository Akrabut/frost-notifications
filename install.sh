#!/bin/bash
# frost — install / check / remove the custom peon-ping overlay theme.
#
#   bash install.sh              install or update (idempotent)
#   bash install.sh --status     show what is wired
#   bash install.sh --doctor     status + compatibility checks (no windows)
#   bash install.sh --doctor --render  also display an explicit 1 s test banner
#   bash install.sh --uninstall  restore the previous overlay and label script
#
# What install does
#   1. links mac-overlay-frost.js as $PEON_DIR/scripts/mac-overlay-glass.js
#      (peon only accepts theme names jarvis|glass|sakura and resolves
#      $PEON_DIR/scripts/ before its own copy; Homebrew upgrades only repair
#      dangling links, so this survives them)
#   2. wires peon-label.sh as notification_title_script
#   3. pins config: overlay_theme=glass, notification_all_screens=false,
#      notification_position=top-right (dismiss time is left to you)
#   4. seeds $PEON_DIR/frost.json (scale / tint / appearance) if absent
set -Eeuo pipefail
trap 'rc=$?; printf "frost: command failed at line %s (exit %s)\n" "$LINENO" "$rc" >&2; exit "$rc"' ERR

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$HERE/mac-overlay-frost.js"
LABEL="$HERE/peon-label.sh"
printf -v LABEL_COMMAND 'bash %q' "$LABEL"
PEON_DIR="${CLAUDE_PEON_DIR:-${CLAUDE_CONFIG_DIR:-$HOME/.claude}/hooks/peon-ping}"
SCRIPTS="$PEON_DIR/scripts"
DST="$SCRIPTS/mac-overlay-glass.js"
CONFIG="$PEON_DIR/config.json"
LABEL_BACKUP="$PEON_DIR/.frost-label-backup.json"
OVERLAY_BACKUP="$DST.pre-frost.bak"
STOCK_GLASS=""
for c in "/opt/homebrew/opt/peon-ping/libexec/scripts/mac-overlay-glass.js" "/usr/local/opt/peon-ping/libexec/scripts/mac-overlay-glass.js"; do [ -f "$c" ] && STOCK_GLASS="$c" && break; done

ok()   { printf '  ok    %s\n' "$*"; }
warn() { printf '  WARN  %s\n' "$*"; }
FAILURES=0
fail() { FAILURES=$((FAILURES + 1)); printf '  FAIL  %s\n' "$*"; }

cfg_get() { python3 -c 'import json,sys;c=json.load(open(sys.argv[1]));v=c.get(sys.argv[2]);print("" if v is None else json.dumps(v))' "$CONFIG" "$1" 2>/dev/null || true; }
cfg_update() {  # validate | install | uninstall
  python3 - "$CONFIG" "$LABEL_BACKUP" "$LABEL_COMMAND" "$1" <<'PY'
import json, os, sys, tempfile
p, backup, command, mode = sys.argv[1:]
key = 'notification_title_script'

def read_object(path):
    with open(path) as f:
        value = json.load(f)
    if not isinstance(value, dict):
        raise ValueError(f'{path} must contain a JSON object')
    return value

def write_object(path, value):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.frost.', suffix='.json')
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(value, f, indent=2)
            f.write('\n')
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

cfg = read_object(p)
previous = read_object(backup) if os.path.exists(backup) else None
if previous is not None and set(previous) - {key}:
    raise ValueError(f'{backup} contains unexpected settings')
if mode == 'validate':
    sys.exit(0)
if mode == 'install':
    # Reinstalling must not replace the original label backup with our own hook.
    if previous is None and cfg.get(key) != command:
        write_object(backup, {key: cfg[key]} if key in cfg else {})
    cfg.update(overlay_theme='glass', notification_all_screens=False,
               notification_position='top-right', notification_title_script=command)
    write_object(p, cfg)
elif mode == 'uninstall':
    if cfg.get(key) == command:
        cfg.pop(key, None)
        # Legacy installs have no saved label; retain their empty-label fallback.
        cfg.update(previous if previous is not None else {key: ''})
        write_object(p, cfg)
        print('label script restored' if previous is not None else 'label script unwired')
    else:
        print('label script changed since install; preserving current setting')
    if os.path.exists(backup):
        os.unlink(backup)
PY
}

replace_link() {
  local staging rc
  staging="$(mktemp -d "$SCRIPTS/.frost-link.XXXXXX")"
  if ln -s "$1" "$staging/overlay" && mv -f "$staging/overlay" "$DST"; then
    rmdir "$staging"
  else
    rc=$?
    rm -f "$staging/overlay"
    rmdir "$staging"
    return "$rc"
  fi
}

status() {
  echo "peon-ping : $(tr -d '[:space:]' < "$PEON_DIR/VERSION" 2>/dev/null || echo unknown) at $PEON_DIR"
  echo "theme     : $SRC"
  if [ -L "$DST" ]; then echo "link      : $DST -> $(readlink "$DST")"; elif [ -f "$DST" ]; then echo "link      : $DST is a regular file (not ours)"; else echo "link      : $DST missing"; fi
  echo "label     : $(cfg_get notification_title_script)"
  echo "config    : theme=$(cfg_get overlay_theme) position=$(cfg_get notification_position) all_screens=$(cfg_get notification_all_screens) dismiss=$(cfg_get notification_dismiss_seconds)s"
  echo "settings  : $( [ -f "$PEON_DIR/frost.json" ] && tr -d '\n ' < "$PEON_DIR/frost.json" || echo '(none: defaults)')"
}

doctor() {
  local render="${1:-}"
  status; echo; echo "checks:"
  cfg_update validate >/dev/null 2>&1 && ok "configuration is valid" || fail "configuration or saved label backup is invalid"
  local ver; ver="$(tr -d '[:space:]' < "$PEON_DIR/VERSION" 2>/dev/null || echo 0)"
  if [ "$(printf '%s\n2.37.0\n' "$ver" | sort -V | head -1)" = "2.37.0" ]; then ok "peon $ver >= 2.37.0"; else warn "peon $ver < 2.37.0: styled themes ignored position before 2.20 and lacked the close-button arg; expect degraded layout"; fi
  local notify="$SCRIPTS/notify.sh"
  if [ -f "$notify" ]; then
    grep -q 'jarvis|glass|sakura' "$notify" && ok "notify.sh still whitelists glass" || warn "notify.sh theme whitelist changed: check _resolve_overlay_theme"
    grep -q 'PEON_DIR/scripts/mac-overlay-\${theme}.js' "$notify" && ok "notify.sh prefers \$PEON_DIR/scripts/ (our link wins)" || warn "notify.sh lookup order changed: our link may be ignored"
    grep -q '"\$notif_position" "\$notify_type" "\$all_screens"' "$notify" && ok "overlay argv contract unchanged" || warn "overlay argv order changed upstream: frost self-locates on the position token, but re-check layout"
  else warn "cannot find $notify"; fi
  [ -L "$DST" ] && [ "$(readlink "$DST")" = "$SRC" ] && ok "link points at frost" || fail "link does not point at frost (run install)"
  if command -v node >/dev/null; then node --check "$SRC" >/dev/null 2>&1 && ok "theme syntax" || fail "theme has a syntax error (banners would silently vanish)"; else warn "node not found: syntax not checked"; fi
  [ "$(cfg_get overlay_theme)" = '"glass"' ] && ok "overlay_theme=glass" || fail "overlay_theme is $(cfg_get overlay_theme)"
  local expected_label
  expected_label="$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$LABEL_COMMAND")"
  [ "$(cfg_get notification_title_script)" = "$expected_label" ] && ok "label script wired" || warn "notification_title_script is $(cfg_get notification_title_script)"
  # label-chain pre-emptors: if any is set, peon skips the label script entirely
  local pre; pre="$(python3 -c 'import json,sys
try: d=json.load(open(sys.argv[1]))
except Exception: d={}
print(" ".join(k for k in ("session_names","tty_names") if d.get(k)))' "$PEON_DIR/.state.json" 2>/dev/null)"
  [ -z "$pre" ] && ok "no label-chain pre-emptors in .state.json" || warn "pre-emptors set ($pre): label script is skipped for those sessions"
  [ -z "${CLAUDE_SESSION_NAME:-}" ] && ok "CLAUDE_SESSION_NAME unset" || warn "CLAUDE_SESSION_NAME set: label script skipped"
  local label_cwd="${PEON_CWD:-$PWD}"
  [ ! -f "$label_cwd/.peon-label" ] && ok "no .peon-label in checked directory (other projects may differ)" || warn "$label_cwd/.peon-label exists: label script skipped for this project"
  python3 -c 'import sqlite3' >/dev/null 2>&1 && ok "Python sqlite3 present (Codex thread names)" || fail "Python sqlite3 missing: label script cannot run"
  # Normal health checks must not create a Cocoa process/window while the user
  # types. The foreground diagnostic launch has caused transient input focus loss.
  if [ "$render" = '--render' ]; then
    if command -v osascript >/dev/null; then
      PEON_FROST_TINT=none PEON_DIR="$PEON_DIR" osascript -l JavaScript "$SRC" "frost doctor" blue "" 0 1 "" 0 "" "test banner" top-right complete false "" true >/dev/null 2>&1 && ok "test banner rendered and exited cleanly" || fail "test banner failed (exit $?) — see ~/Library/Logs/DiagnosticReports/osascript-*.ips"
    else
      fail "osascript missing: cannot run requested visual test"
    fi
  else
    echo "  info  visual test skipped (use --doctor --render to display a test banner)"
  fi
  exit "$((FAILURES > 0))"
}

case "${1:-}" in
  --status) status ;;
  --doctor)
    if [ "$#" -gt 2 ] || { [ "$#" -eq 2 ] && [ "$2" != '--render' ]; }; then
      echo "usage: $0 --doctor [--render]" >&2
      exit 2
    fi
    doctor "${2:-}" ;;
  --uninstall)
    [ -L "$DST" ] && [ "$(readlink "$DST")" = "$SRC" ] || { fail "refusing to uninstall: $DST does not point at this frost package"; exit 1; }
    cfg_update validate
    if [ -f "$OVERLAY_BACKUP" ] && [ ! -L "$OVERLAY_BACKUP" ]; then
      mv -f "$OVERLAY_BACKUP" "$DST"
      echo "restored previous overlay from $OVERLAY_BACKUP"
    elif [ -n "$STOCK_GLASS" ]; then
      replace_link "$STOCK_GLASS"
      echo "restored stock glass link -> $STOCK_GLASS"
    else
      rm -f "$DST"
      echo "stock glass not found; peon will fall back to its default overlay"
    fi
    cfg_update uninstall
    echo "note: overlay_theme/position/all_screens left as they are"; status ;;
  ""|--install)
    [ -f "$SRC" ] && [ -f "$LABEL" ] || { echo "package incomplete in $HERE" >&2; exit 1; }
    [ -d "$SCRIPTS" ] && [ -f "$CONFIG" ] || { echo "peon-ping not found at $PEON_DIR (set CLAUDE_PEON_DIR)" >&2; exit 1; }
    cfg_update validate
    if command -v node >/dev/null; then node --check "$SRC" || { echo "refusing to install: syntax error in $SRC" >&2; exit 1; }; fi
    [ ! -d "$DST" ] || { fail "refusing to replace directory $DST"; exit 1; }
    if [ -e "$DST" ] && [ ! -L "$DST" ] && [ ! -e "$OVERLAY_BACKUP" ] && [ ! -L "$OVERLAY_BACKUP" ]; then
      cp "$DST" "$OVERLAY_BACKUP"
      echo "backed up regular file to $OVERLAY_BACKUP"
    fi
    replace_link "$SRC"
    chmod +x "$LABEL" 2>/dev/null || true
    mkdir -p "$PEON_DIR/.label-parts"
    [ -f "$PEON_DIR/frost.json" ] || printf '{\n  "scale": 1,\n  "tint": "random",\n  "appearance": "system"\n}\n' > "$PEON_DIR/frost.json"
    cfg_update install
    echo "installed frost"; status ;;
  *) echo "usage: $0 [--install|--status|--doctor [--render]|--uninstall]" >&2; exit 2 ;;
esac
