# Privacy and stored data

Frost's runtime contains no analytics, remote logging, or hosted backend. It reads local Codex and Claude metadata to choose notification labels and chat navigation targets. Clicking a chat dispatches a local app URL. Peon and the agent apps have their own behavior and policies.

For Claude desktop, Frost checks the local session record and process start time before using a live host ID. It verifies the saved conversation mapping and checks whether work has resumed. For Codex, Frost reads saved names, the active account's cached descriptions and workspace assignments, and per-turn timing. If the timing index is unavailable, it can read the last 256 KiB of a verified session log for a matching completion.

## What stays on disk

Frost runtime state lives inside the configured Peon directory unless a diagnostic output path is explicitly selected. Hook-installation backups and the generated Services workflow are exceptions described below:

| Location | Contents |
| --- | --- |
| `.label-parts/` | The stock Peon path writes platform, project, chat labels, and validated links here. It prunes files older than two days. Frost's desktop dispatcher receives labels directly for each event. |
| `.frost-delivery/queue.sqlite` | Pending delivery records, completion identities, timing state, pending input turn IDs, and up to twenty shown-history labels, timestamps, statuses, and links. Pending Claude approvals can carry the start time of the permission wait. This time is excluded from history. Pending Codex records may temporarily include their rollout path until timing is resolved. |
| `.frost-delivery/recent.json` | The most recently opened history window's snapshot. |
| `.frost-delivery/*.meta.json` and `*.ack.json` | Temporary display details and acknowledgements for a delivery attempt. These can include labels, a chat link, elapsed time, and pattern and tint names. The worker removes the files after a successful display. Notification history excludes the artwork choices. |
| `.frost-slots/` | Empty per-display/corner lock files. Do not remove while banners are visible. |
| Installation backups and ledgers | Previous hook commands/configuration and resolved installation paths, used for ownership-aware rollback. |

The Claude hook helper also creates `.frost-claude-hooks-backup.json` **beside the selected Claude settings file**, including when `--settings` selects another location. It contains the original full settings object and hook command, which can include sensitive settings, not just notification preferences. Keep this backup private and retain it until you no longer need hook restoration.

A chat without a saved name may use a shortened prompt as its display label. Treat labels, history, hook backups, and pending records as private. History excludes response bodies and tool inputs. The viewer filters its snapshot in memory. Frost does not record search queries.

The generated macOS Services workflow lives in your user Services directory and includes the resolved checkout, interpreter, and configuration locations. It is a machine-specific installed artifact, not a file to redistribute.

## Diagnostics and screenshots

`PEON_FROST_DEBUG=1` can log project names, title excerpts, and local paths. `PEON_FROST_SNAPSHOT` writes the visible card, including its labels, to the selected file. Ordinary banners are also visible on screen and may appear in recordings.

Use invented labels and temporary app-data directories when reporting a bug. Do not upload settings files, transcripts, databases, hook backups, generated Services workflows, or a copy of your installed Peon directory. The screenshots in this repository use synthetic labels and contain only the banner.

## Removing private state

Uninstalling preserves history and preferences. To remove them, first uninstall Frost and wait for active banners/workers to exit. Then remove the specific Frost state directories from the Peon directory you configured. Retain any backups you still need for restoration; avoid deleting shared Peon state or sound packs. Deleting a history row or file is not a secure-erasure guarantee for backups or filesystem snapshots.
