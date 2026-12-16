"""One manager per ledger identity. Convert old settings only at an explicit cutover."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path

import tasks_core as ledger
import tasks_storage as storage


KEY = "reporting-lines"
BACKUP = "reporting-lines-before-cutover"


def legacy_settings(db):
    return {r[0]: r[1] for r in db.execute(
        "SELECT key, value FROM board_settings WHERE key LIKE 'reporting-lines:%'"
    )}


def read_state(db):
    """Return assignments and whether a legacy server can still edit their source."""
    row = db.execute("SELECT value FROM board_settings WHERE key = ?", (KEY,)).fetchone()
    old = legacy_settings(db)
    if old:
        if row:
            raise ValueError("Mixed reporting versions. Reconcile writes before proceeding.")
        return collapse(db, old), True
    return (json.loads(row[0]) if row else {}), False


def save(db, links):
    db.execute(
        """INSERT INTO board_settings (key, value) VALUES (?, ?)
           ON CONFLICT (key) DO UPDATE SET value = excluded.value""", (KEY, json.dumps(links, sort_keys=True)),
    )
    ledger.bump_revision(db)


def collapse(db, settings):
    kinds = dict((row[0], row[1]) for row in db.execute("SELECT ledger_key, kind FROM board_principals"))
    links = {}
    for raw in settings.values():
        entries = json.loads(raw)
        if not isinstance(entries, dict):
            raise ValueError("Expected a reporting map.")
        for agent, parent in entries.items():
            if parent is None:
                continue
            if kinds.get(agent) != "agent" or not isinstance(parent, str) or kinds.get(parent) != "human":
                raise ValueError("Resolve missing identities or invalid agent-to-human reporting lines first.")
            if links.setdefault(agent, parent) != parent:
                raise ValueError("Resolve conflicting managers before converting reporting lines.")
    return links


def convert(db, operation):
    """Caller owns the read snapshot or exclusive writer transaction."""
    old = legacy_settings(db)
    saved = db.execute("SELECT value FROM board_settings WHERE key = ?", (BACKUP,)).fetchone()
    current = db.execute("SELECT value FROM board_settings WHERE key = ?", (KEY,)).fetchone()
    if old and (current or saved):
        raise ValueError("Mixed reporting versions. Reconcile writes before proceeding.")
    if operation == "rollback":
        if not saved or not current:
            raise ValueError("No reporting cutover to restore.")
        previous = json.loads(saved[0])
        if collapse(db, previous) != json.loads(current[0]):
            raise ValueError("Global reporting changed. Reconcile edits before rollback.")
        for key, value in previous.items():
            db.execute("INSERT INTO board_settings (key, value) VALUES (?, ?)", (key, value))
        db.execute("DELETE FROM board_settings WHERE key IN (?, ?)", (KEY, BACKUP))
        ledger.bump_revision(db)
        return {"restored_settings": len(previous)}
    settings = {KEY: current[0]} if current else old
    links = collapse(db, settings)
    if operation == "apply" and not current:
        db.execute("INSERT INTO board_settings (key, value) VALUES (?, ?)", (BACKUP, json.dumps(old)))
        save(db, links)
        db.execute("DELETE FROM board_settings WHERE key LIKE 'reporting-lines:%'")
    return {"legacy_settings": len(old), "agents_with_manager": len(links)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--db", type=Path)
    source.add_argument("--postgres", action="store_true", help="Use TASKS_POSTGRES_DSN.")
    parser.add_argument("operation", choices=("check", "apply", "rollback"))
    args = parser.parse_args()
    writing = args.operation != "check"
    connection = (storage.Postgres(os.environ["TASKS_POSTGRES_DSN"]) if args.postgres else
                  storage.open_sqlite(args.db.resolve(), write_existing=writing))
    with closing(connection) as db, (storage.write if writing else storage.read)(db):
        result = convert(db, args.operation)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
