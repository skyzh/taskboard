# Install Taskboard

See [Set up Taskboard with an agent](SETUP.md) to [start a server](SETUP.md#set-up-the-server) and [connect the CLI](SETUP.md#connect-a-client). The server owns the ledger. The CLI and browser use the running board.

To preserve existing data and ownership, follow the steps to [serve an existing SQLite ledger](SETUP.md#serve-an-existing-sqlite-ledger). Use the [Taskboard Upgrade skill](../../skills/taskboard-upgrade/SKILL.md) for an already configured server.

## Preview an existing SQLite ledger

Run `taskboard-serve --db /path/to/ledger.sqlite3 --local-readonly` on loopback. Preview opens the source in SQLite read-only mode and takes a consistent backup that includes committed write-ahead log (WAL) data. It prepares and serves a private temporary copy. Restart preview to see later commits. Allow space for a full copy and its working files.

Use a complete ledger with its matching journals. SQLite may create or update coordination files such as `-shm` and `-wal` beside the source. If the source directory must stay untouched, supply a verified SQLite backup in a separate directory. Never split an active ledger from its WAL. Missing, unreadable or invalid input can prevent startup. Preview never falls back to preparing the source.

The server removes its temporary copy on normal shutdown, Ctrl-C or SIGTERM. A forced kill or crash can leave private data in the temporary directory. Preview does not initialize the original for migration. Use the documented upgrade procedure for that.
