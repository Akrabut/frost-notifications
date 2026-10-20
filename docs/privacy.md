# Privacy and stored data

Frost's runtime contains no analytics, remote logging, or hosted backend. It reads local Codex/Claude metadata to choose notification labels and chat navigation targets. Clicking a chat dispatches a local app URL. Peon and the agent apps have their own behavior and policies.

## What stays on disk

Frost runtime state lives inside the configured Peon directory unless a diagnostic output path is explicitly selected. Hook-installation backups and the generated Services workflow are exceptions described below:

| Location | Contents |
| --- | --- |
| `.label-parts/` | Platform, project, chat labels, and validated navigation links. Old sidecars are pruned after two days. |
| `.frost-delivery/queue.sqlite` | Pending delivery records, completion identities, timing state, and up to twenty shown-history labels/timestamps/links. Pending Codex records may temporarily include their rollout path until timing is resolved. |
| `.frost-delivery/recent.json` | The most recently opened history window's snapshot. |
| `.frost-slots/` | Empty per-display/corner lock files. Do not remove while banners are visible. |
| Installation backups and ledgers | Previous hook commands/configuration and resolved installation paths, used for ownership-aware rollback. |

The Claude hook helper also creates `.frost-claude-hooks-backup.json` **beside the selected Claude settings file**, including when `--settings` selects another location. It contains the original full settings object and hook command, which can include sensitive settings, not just notification preferences. Keep this backup private and retain it until you no longer need hook restoration.

A chat without a saved name may use a shortened prompt as its display label. Treat labels, history, hook backups, and pending records as private. History does not store response bodies or tool input, but labels themselves can be sensitive.

The generated macOS Services workflow lives in your user Services directory and includes the resolved checkout, interpreter, and configuration locations. It is a machine-specific installed artifact, not a file to redistribute.

## Diagnostics and screenshots

`PEON_FROST_DEBUG=1` can log project names, title excerpts, and local paths. `PEON_FROST_SNAPSHOT` writes the visible card, including its labels, to the selected file. Ordinary banners are also visible on screen and may appear in recordings.

Use invented labels and temporary app-data directories when reporting a bug. Do not upload settings files, transcripts, databases, hook backups, generated Services workflows, or a copy of your installed Peon directory. The screenshots in this repository use synthetic labels and contain only the banner.

## Removing private state

Uninstalling preserves history and preferences. To remove them, first uninstall Frost and wait for active banners/workers to exit. Then remove the specific Frost state directories from the Peon directory you configured. Retain any backups you still need for restoration; avoid deleting shared Peon state or sound packs. Deleting a history row or file is not a secure-erasure guarantee for backups or filesystem snapshots.
