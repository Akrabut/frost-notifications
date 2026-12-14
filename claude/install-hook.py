#!/usr/bin/env python3
"""Wire existing Claude Peon command hooks to Frost, or restore those commands."""
import argparse
import json
import os
from pathlib import Path
import shlex
import stat
import sys
import tempfile


def read_object(path):
    with path.open() as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return value


def command_hooks(settings):
    events = settings.get("hooks", {})
    if not isinstance(events, dict):
        raise ValueError("hooks must be an object")
    for groups in events.values():
        if not isinstance(groups, list):
            raise ValueError("hook event entries must be lists")
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks", []), list):
                raise ValueError("hook groups must contain hook lists")
            for hook in group.get("hooks", []):
                if not isinstance(hook, dict):
                    raise ValueError("hook entries must be objects")
                if hook.get("type") == "command" and isinstance(hook.get("command"), str):
                    yield hook


def is_peon_command(command, peon_path):
    if command == peon_path:
        return True
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    return words in ([peon_path], ["bash", peon_path], ["/bin/bash", peon_path])


def atomic_json(path, value, mode, exclusive=False):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".frost-hooks.", suffix=".json")
    try:
        with os.fdopen(fd, "w") as stream:
            os.fchmod(stream.fileno(), mode)
            json.dump(value, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        if exclusive:
            os.link(temporary, path)  # Publish a complete private backup without replacing one.
        else:
            os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main():
    claude_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings", type=Path, default=claude_dir / "settings.json")
    parser.add_argument("--uninstall", action="store_true")
    args = parser.parse_args()
    if not args.settings.is_absolute():
        parser.error("--settings must be an absolute path")
    settings_path = args.settings.resolve()
    settings = read_object(settings_path)
    mode = stat.S_IMODE(settings_path.stat().st_mode)
    hooks = list(command_hooks(settings))
    wrapper = Path(__file__).resolve().with_name("peon-hook.sh")
    wrapper_command = "bash " + shlex.quote(str(wrapper))
    backup_path = settings_path.parent / ".frost-claude-hooks-backup.json"
    # Match the configured entrypoint, even when Homebrew owns its symlink target.
    peon_path = str((Path(os.environ.get("CLAUDE_PEON_DIR") or claude_dir / "hooks/peon-ping") / "peon.sh").expanduser().absolute())
    ours = [hook for hook in hooks if hook["command"] == wrapper_command]
    targets = ours if args.uninstall else [hook for hook in hooks if is_peon_command(hook["command"], peon_path)]
    # Existing installations need the new failure matcher even when all
    # original Peon commands already point at the bridge.
    failure_group = {"matcher": "^(rate_limit|max_output_tokens)$", "hooks": [
        {"type": "command", "command": wrapper_command, "timeout": 10, "async": True}
    ]}

    record = read_object(backup_path) if backup_path.exists() else None
    if record is not None and (record.get("settings_path") != str(settings_path) or
                               record.get("wrapper_command") != wrapper_command or
                               not isinstance(record.get("original_command"), str)):
        raise ValueError("saved hook backup does not match this settings file and wrapper")
    groups = settings.get("hooks", {}).get("StopFailure", [])
    group_changed = False
    if args.uninstall:
        if record and record.get("added_failure_group"):
            if failure_group in groups:
                removed = groups.pop(groups.index(failure_group))
                targets = [h for h in targets if not any(h is item for item in removed["hooks"])]
                group_changed = True
                if not groups and not record.get("had_failure_event"):
                    settings["hooks"].pop("StopFailure", None)
            # Preserve a later edit to the failure hook. Stock Peon never
            # owned it, so do not convert it to a Peon shell invocation.
            failure_hooks = [h for group in groups for h in group.get("hooks", [])]
            targets = [h for h in targets if not any(h is item for item in failure_hooks)]
        if not targets and not (record and record.get("added_failure_group")):
            print("No Claude Peon hook commands need changing.")
            return
        if record is None:
            raise ValueError("cannot restore wrapper hooks without their original-command backup")
        replacement = record["original_command"]
    else:
        if not wrapper.is_file():
            raise ValueError(f"wrapper is missing: {wrapper}")
        originals = {hook["command"] for hook in targets}
        if not targets and (not ours or record is None):
            print("No Claude Peon hook commands need changing.")
            return
        if originals and (len(originals) != 1 or (record is not None and record["original_command"] not in originals)):
            raise ValueError("multiple original Peon command forms make restoration ambiguous")
        if record is None:
            if ours:
                raise ValueError("existing wrapper hooks have no original-command backup")
            record = dict(settings_path=str(settings_path), wrapper_command=wrapper_command,
                          original_command=next(iter(originals)), settings=settings)
            atomic_json(backup_path, record, 0o600, exclusive=True)
        replacement = wrapper_command
        compact_hooks = (h for group in settings["hooks"].get("PreCompact", []) for h in group["hooks"])
        owned_compact = any(h.get("command") in (wrapper_command, record["original_command"]) for h in compact_hooks)
        failure_owned = any(h.get("command") in (wrapper_command, record["original_command"])
                            for group in groups for h in group["hooks"])
        if owned_compact and not failure_owned:
            if not record.get("added_failure_group"):
                record["had_failure_event"] = "StopFailure" in settings["hooks"]
                record["added_failure_group"] = True
                atomic_json(backup_path, record, 0o600)
            # The ledger is published first. Retry the settings write if it
            # failed after recording ownership but before adding the group.
            settings["hooks"].setdefault("StopFailure", []).append(failure_group)
            group_changed = True
        elif not targets:
            print("No Claude Peon hook commands need changing.")
            return

    for hook in targets:
        hook["command"] = replacement
    atomic_json(settings_path, settings, mode)
    if args.uninstall:
        backup_path.unlink()
    if group_changed:
        print("Removed the Claude limit-failure hook." if args.uninstall else "Installed the Claude limit-failure hook.")
    if targets:
        print(f"{'Restored' if args.uninstall else 'Updated'} {len(targets)} Claude Peon hook commands.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        print(f"frost Claude hooks: {error}", file=sys.stderr)
        sys.exit(1)
