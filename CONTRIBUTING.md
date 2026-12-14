# Contributing

Keep changes focused. Frost is a native macOS Peon extension, with Python's standard library, Bash, and JXA/AppKit; no package manager or build step is needed.

## Safe checks

Install Python 3.9+ (including SQLite JSON support) and Node 18+, then run:

```sh
bash scripts/test.sh
```

The suite uses temporary fixture directories and does not install Peon, alter live hooks, show banners, or play sounds. It covers labels, bridges, installers, durable delivery, history, geometry, and countdown behavior. Tests have hyphenated filenames, so plain `unittest discover` will miss them. GitHub Actions runs the same nonvisual command on macOS.

## Native checks

On an unlocked macOS desktop, these explicitly create temporary native windows:

```sh
python3 tests/test-native-slots.py
python3 tests/test-native-ui.py
FROST_TEST_NATIVE_RECENT=1 FROST_TEST_NATIVE_SERVICES=1 python3 tests/test-recent.py
```

The recent-history test briefly opens a viewer with synthetic conversations and checks filtering and resizing. The Services opt-in additionally requires a functioning user Automator/Services environment. These tests use fixture state. Verify a real event and click when changing integrations.

Use the existing native JXA launcher when adding subprocesses: Python itself may run under Rosetta on Apple silicon. Keep token-bound shown acknowledgements, session ownership, input priority, and graceful omission of unavailable timing intact.

## Privacy

Use synthetic names, IDs, paths, and transcript records. Do not commit `.label-parts`, `.frost-delivery`, settings, logs, databases, screenshots of real chats, sound packs, or installation backups. See [stored data](docs/privacy.md) before attaching diagnostics to an issue.

## License

Contributions are provided under this project's MIT license. Preserve required upstream attribution.
