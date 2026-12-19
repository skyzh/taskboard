---
name: taskboard-pull-brain
description: Download, refresh or search a private read-only Markdown copy of Taskboard Knowledge with pull-brain. Use for offline lookup or searching across visible entries.
---

# Search a local copy of Knowledge

Use a private directory dedicated to one board and signed identity. Keep it
outside published sites, shared folders and repositories. To download all
visible active entries or refresh an existing copy, run

```sh
./tasks --shared pull-brain "$HOME/.taskboard/brain"
```

To refresh just one project, add `--project OPS`. Other projects in that
directory stay as they were. Search only the refreshed scope. For example,

```sh
rg -n -i --max-depth 1 -g 'OPS-*.md' 'release checklist' "$HOME/.taskboard/brain"
```

Each file links to the authoritative entry. The TOML header records the
server content event in `version`, its time in `modified_at` and the last
download in `synced_at`. A refresh reads one index and downloads only missing
or changed entries. Unchanged files retain their download time.

**Treat this copy as read-only.** The command never uploads edits. If it
warns about a local change, preserve that file separately and refresh the
missing entry. Use Taskboard's authorized API workflow for corrections.

A successful refresh moves unchanged copies of archived or newly inaccessible
entries into `.withdrawn` as private text files. Exclude those from searches.
An interrupted refresh, a denied project or a warning can leave stale files.
Check current access and the live entry before relying on or sharing a result.
