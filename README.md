# Frost Notifications

Native macOS notification banners for **Codex and Claude**, built on [peon-ping](https://github.com/PeonPing/peon-ping).

See which chat finished or needs your attention, even when its app is in focus. Frost pairs readable titles with illustrated glass that follows the system appearance.

| Orbit · Twilight (dark) | Garden · Aurora (light) |
| --- | --- |
| ![Codex completion with a ringed planet and elapsed time](docs/images/dark.png) | ![Claude question with a flower on mint and lilac glass](docs/images/light.png) |

- Aligned app icon and name, project context, and a chat title that wraps to two lines. Hover over a shortened title to see the full available label.
- Six illustrated backgrounds, two subtle textures, and 13 random color choices in each appearance. Large drawings give way to long titles.
- Short entrance and exit animations, a status-colored countdown, and a bounded hover pause.
- Elapsed time in the header when available. Approvals can show a short action such as **Run a command** without exposing the command or its arguments.
- Click to open the matching chat when a local mapping exists, otherwise focus its app.
- Optional durable delivery: five visible cards, queued overflow, priority for input, and one completion sound per burst.
- Search your last 20 notifications by chat, project, app, or status. Search runs locally.
- Respects Reduce Motion, Reduce Transparency, and Increase Contrast.

## Requirements

- macOS 13+; Apple silicon and Intel paths are supported. Native UI testing has been performed on Apple silicon.
- [peon-ping](https://github.com/PeonPing/peon-ping) installed and working. Frost was developed against **2.37.0**; run the compatibility doctor after upgrades.
- Python **3.9+** with the standard-library `sqlite3` module and SQLite JSON support. No Python packages or standalone SQLite CLI are required.
- Compatible Codex/Claude lifecycle hooks. App metadata and hook formats can change between releases.

Frost is a Peon extension. It does not include Peon, app binaries, or sound packs. Your existing Peon sound and volume choices are retained.

## Install

Choose a checkout location you can keep: the installation links to its source files.

```sh
git clone https://github.com/Akrabut/frost-notifications.git "$HOME/.local/share/frost-notifications"
cd "$HOME/.local/share/frost-notifications"
bash install.sh
```

This selects the glass overlay, top-right position, and one display. It preserves your dismiss time and sound settings. Keep the checkout in place while installed.

**Claude:** install Peon's Claude hooks first, then redirect those existing commands through Frost's bridge:

```sh
python3 claude/install-hook.py
```

The helper preserves unrelated hooks, matchers, timeouts, and asynchronous execution. When it finds a Peon compaction hook and no existing Peon or Frost failure hook, it adds a `StopFailure` hook for rate limits and output-length limits. It leaves base Peon registration to Peon.

**Shared delivery and history:**

```sh
python3 install-delivery.py
```

This installs the dispatcher and Codex bridge, adds **Frost Recent Notifications** to macOS Services, and enables delivery after installation succeeds. The default Services shortcut is Control–Option–Command–N; app shortcuts can conflict.

**Codex** uses a bridge installed at `$CODEX_HOME/peon-hook.sh` (default `~/.codex/peon-hook.sh`). Merge the entries from [`codex/hooks.json`](codex/hooks.json) into your Codex `hooks.json`. Keep existing entries and add each Frost hook only once. Review and trust the new commands in Codex. The installer leaves hook registrations and trust settings to you.

| Event | What it does |
| --- | --- |
| `SessionStart`, `Stop`, `PermissionRequest` | Set up the session and handle completions and approvals. |
| `PreToolUse` | Alert when `request_user_input` pauses work for a question. |
| `PostToolUse` | Close that question when answered. Alert when `request_user_input_async` successfully sends a question while work continues. |

Keep the two tool matchers exactly as shown in the template. They restrict the bridge to question calls. Avoid duplicate Peon `notify` or subagent registrations.

Verify compatibility, then finish a real turn in each app you use:

```sh
bash install.sh --doctor
```

The doctor opens no windows. `bash install.sh --doctor --render` explicitly shows a short visual preview. A successful process exit cannot prove click-to-chat navigation; test that with a real banner.

### Updating from v0.2.0 or v0.2.1

1. Run `git pull --ff-only` in the checkout you installed from. The next shared delivery worker picks up the Claude fix without changing Claude hooks.
2. For Codex, rerun `python3 install-delivery.py` to refresh the installed copy of the bridge. Use the same checkout and environment as before.
3. Add only the `PreToolUse` and `PostToolUse` groups from [`codex/hooks.json`](codex/hooks.json) to your existing Codex hooks and review them in Codex. If those events already exist, append the groups to their arrays.
4. Run `bash install.sh --doctor` and check a question in a new chat.

### Updating from v0.1.0

Follow the v0.2.x update steps above. If you use the Claude bridge, also rerun `python3 claude/install-hook.py` to pick up the limit hook, using the same settings path and environment as before.

### Custom locations

`CLAUDE_PEON_DIR` overrides Peon's directory. Otherwise Frost uses `${CLAUDE_CONFIG_DIR:-$HOME/.claude}/hooks/peon-ping`. `CLAUDE_CONFIG_DIR` and `CODEX_HOME` select the corresponding app data locations. `claude/install-hook.py --settings /absolute/path/settings.json` can target a particular Claude settings file.

Those environment overrides must also reach the desktop app's hook processes. Exporting them only in the installation shell does not configure an app launched from Finder. Generated installation records and the history Service contain resolved local paths; keep those private. Before moving an installed checkout, uninstall from its old location, then move it and install again. Ownership records intentionally reject a different source path. If the Python interpreter used during installation is replaced or removed, rerun the delivery installer to refresh the history Service.

## Appearance and lifetime

| Studio · Sunset | Prism · Iris |
| --- | --- |
| ![Headphones and musical notes on warm glass](docs/images/studio.png) | ![Two-line approval on faceted lilac glass](docs/images/prism.png) |
| **Waves · Reef** | **Doodles · Sorbet** |
| ![A two-line approval against teal and blue curves](docs/images/waves.png) | ![Chat bubbles and stars on peach and pink glass](docs/images/doodles.png) |

For the illustrated rotation above, merge these settings into `frost.json` inside Peon's directory. Keep your other keys, including `delivery_enabled` if you use shared delivery.

```json
{
  "scale": 1.1,
  "tint": "random",
  "appearance": "system",
  "pattern": "illustrated"
}
```

| Setting | Choices |
| --- | --- |
| `pattern` | `illustrated` rotates through `orbit`, `garden`, `studio`, `prism`, `waves`, and `doodles`. The default `random` also includes `contours` and `grain`. Choose a single name to keep it, or `none` to hide the artwork. |
| `tint` | `random` picks a color per banner. `session` keeps each chat's original stable shade. Use `none` for untinted glass or pick a name below. |
| Two-tone tints | `aurora`, `sorbet`, `citrus`, `twilight`, `sunset`, `reef`, `iris`, and `lagoon` each have dark and light versions. |
| Single tints | Dark mode supports `slate`, `plum`, `forest`, `ocean`, `ember`, and `graphite`. Light mode supports `mist`, `lilac`, `sage`, `sand`, `rose`, and `pearl`. Random selection skips the neutral graphite and pearl. |
| `appearance` | `system`, `light`, or `dark`. |

Shared delivery skips the four most recently shown patterns and tints when picking at random. This gives five consecutive cards in a burst distinct backgrounds. Fixed names stay fixed. Reduce Transparency and Increase Contrast use a plain surface.

At scale 1 a card measures 440×128 pt. Large scales shrink as needed to fit five slots. Optional `margin` and `edge_anchor: "visible"` adjust placement.

`PEON_FROST_SCALE`, `PEON_FROST_TINT`, `PEON_FROST_PATTERN`, `PEON_FROST_APPEARANCE`, `PEON_FROST_MARGIN`, and `PEON_FROST_EDGE_ANCHOR` override those preferences for a process.

Peon controls ordinary lifetime; for example, `peon notifications dismiss 8` selects eight seconds (`0` stays until dismissed). Frost's owned delivery gives input/approval cards thirteen seconds. Hover can pause a card for up to 1.5 seconds total. The renderer itself does not play audio; delivery uses your configured Peon pack and volume.

## History and recovery

From the checkout:

```sh
python3 frost recent
python3 frost resume
```

Open history with **Control–Option–Command–N** or `python3 frost recent`. Type words from the chat title, project, app, or status to narrow the list. For example, `Claude approval` finds recent Claude approval requests. History records what was shown, so a request there may already be resolved. Opening history is silent.

Delivery runs on demand. A later eligible hook or `resume` recovers queued work. Pending items expire after ten minutes. A resolved request can disappear early when Frost observes the matching turn end or work resume. Sound follows a confirmed visible banner. A crash immediately before audio launch can lose a reserved sound.

## Privacy and limitations

Frost reads local chat metadata to resolve names and navigation. An unnamed chat can use a shortened opening-prompt label. Labels, links, pending records, and recent history remain on your machine. Debug logs and screenshots can contain chat text: see [privacy and stored data](docs/privacy.md) before sharing diagnostics.

- **Response ready** means the main turn ended. Frost waits briefly for Claude to settle and checks activity in the same chat when available. Reported ongoing work, compaction, and idle reminders stay quiet. A chat can still resume after an alert has sounded.
- **Input needed** covers question dialogs, confirmed Claude Desktop next-step questions, and Codex questions sent while work continues. Shared delivery gives these banners priority, the input sound, and 13 seconds on screen. A blocking Codex question closes when answered. A background question times out or closes at turn end. A question mark alone never triggers an alert.
- **Needs approval** uses the live Claude session when shared delivery is enabled. Frost checks whether the same chat is waiting for permission, so automatic denials stay quiet. If the live status is unavailable, Frost falls back to the hook and a false alert is still possible.
- Claude duration runs from the observed prompt to the final response, including waits. Codex uses the exact completed turn in its local history index or a matching completion in the verified session log. Missing or invalid timing stays hidden. Time spent waiting for a banner slot is excluded.
- Saved names take priority. Codex can show a generated UI name that has not been saved; its local description fallback may differ. Unknown chats never borrow another chat's label.
- Chat navigation depends on private app metadata and routes; app upgrades can require adjustments. CLI-only or ambiguous sessions may open the app instead of a chat.
- The durable route supports desktop glass delivery. Terminal origins, non-glass/sound-only modes, active Focus/headphone/meeting controls, custom label preemptors, and advanced pack features use stock Peon behavior and its delivery limits.

## Uninstall

From the same checkout, disable delivery before removing the overlay:

```sh
python3 install-delivery.py --uninstall
python3 claude/install-hook.py --uninstall
bash install.sh --uninstall
```

Remove only the Codex hook entries you added. The uninstallers restore owned unchanged artifacts and preserve later edits. They do not erase notification history or your remaining preferences. See [privacy and stored data](docs/privacy.md) for private data locations.

## Contributing

Run `bash scripts/test.sh` for the nonvisual fixture suite. It does not install Peon or edit your app settings. Native UI and Services checks are separate, explicit opt-ins; see [contributing](CONTRIBUTING.md).

## License

[MIT](LICENSE). Upstream attribution is retained in [NOTICE](NOTICE). This is an independent project, unaffiliated with OpenAI or Anthropic.
