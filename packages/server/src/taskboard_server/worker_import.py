"""Explicit offline import of a stopped worker's private SQLite source.

Run after the board upgrade and before starting either host. No file discovery.
"""

from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat

import tasks_storage
from tasks_github_auth import _APPLICATION_ID
from taskboard_server import (
    goal_wake_state, managed_ready, merge_signal, ready_backlog_state, ready_signal, sender_journal,
)


def _copy(db, source, kind, binding):
    if kind == "goal":
        return goal_wake_state.import_in_transaction(db, source, **binding)
    if kind == "ready":
        return ready_signal.import_outbox(db, source, **binding)
    if kind == "merge":
        return merge_signal.import_outbox(db, source, **binding)
    if kind == "sender":
        saved = source.execute("SELECT * FROM sender WHERE singleton = 1").fetchone()
        scope = binding["scope"]
        expected = scope.binding(db)
        original = str(binding.get("ledger_path", expected[0]))
        if saved is None or managed_ready.saved_binding(saved) != (original, *expected[1:]):
            raise ValueError("Sender binding does not match the target enrollment.")
        key = sender_journal.scope_key(saved, scope.project)
        journal = sender_journal.Journal(db, key)
        count = journal.import_in_transaction(source, project=scope.project)
        rebound = journal._sender()
        marker = rebound["marker"]
        if isinstance(marker, int) and marker <= 0:
            if marker != scope.sampled_marker():
                raise ValueError("Sender journal belongs to a different sampled project.")
        elif scope.project != managed_ready.MANAGED_READY_PROJECT or scope.board_wide or scope.command_inbox:
            raise ValueError("Legacy and pilot journals require the original project.")
        if original != expected[0]:
            rebound["ledger"] = expected[0]
            journal._save(rebound)
        count += ready_backlog_state.import_in_transaction(db, key, source)
        if tasks_storage.has_table(source, "board_wide_handover"):
            for project, through in source.execute("SELECT project, through_event FROM board_wide_handover"):
                db.execute("INSERT INTO sender_handover VALUES (?, ?, ?)", (key, project, through))
        return count
    if kind == "budget":
        if source.execute("PRAGMA application_id").fetchone()[0] != _APPLICATION_ID:
            raise ValueError("Choose the GitHub REST allowance ledger.")
        table, select, values = "github_rest_attempts", "SELECT started_at, lane, authenticated FROM github_rest_attempts", "?, ?, ?"
    elif kind == "scans":
        table, select, values = "directory_scan_claims", "SELECT server, slot FROM scans", "?, ?"
    else:
        raise ValueError("Unknown worker store.")
    if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
        raise ValueError("Cannot merge into an active worker store.")
    expected = 0
    for row in source.execute(select):
        db.execute(f"INSERT INTO {table} VALUES ({values})", tuple(row))
        expected += 1
    if db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] != expected:
        raise ValueError("Worker import count differs from the original.")
    return expected


def import_worker(db, path, kind, **binding):
    """Return newly imported rows. A repeated receipt never replays consumed work."""
    path = Path(path)
    folder, info = path.parent.lstat(), path.lstat()
    if (not path.is_absolute() or not stat.S_ISDIR(folder.st_mode) or not stat.S_ISREG(info.st_mode)
            or folder.st_uid != os.geteuid() or info.st_uid != os.geteuid() or info.st_nlink != 1
            or folder.st_mode & 0o022 or info.st_mode & 0o022
            or (info.st_mode & 0o077 and (kind != "scans" or folder.st_mode & 0o077))):
        raise ValueError("Choose a private, operator-owned worker file.")
    if db.in_transaction:
        raise ValueError("Import on an idle connection before starting workers.")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source:
        source.row_factory = sqlite3.Row
        source.execute("BEGIN")
        digest = sha256()
        for line in source.iterdump():
            digest.update(line.encode())
            digest.update(b"\n")
        if kind in ("merge", "ready"):
            digest.update(json.dumps([str(binding["ledger_path"]), binding["board_url"]]).encode())
        fingerprint = digest.hexdigest()
        with tasks_storage.write(db):
            if kind == "sender":
                scope = binding["scope"]
                key = sender_journal.for_scope(db, scope).scope
            elif kind == "goal":
                key = goal_wake_state.scope_key(binding["board_url"], binding["actor"], binding["project"])
            else:
                key = binding.get("owner")
            identity = json.dumps([kind, key])
            prior = db.execute("SELECT fingerprint FROM worker_imports WHERE source = ?", (identity,)).fetchone()
            if prior:
                if prior[0] != fingerprint:
                    raise ValueError("A different worker source was already imported.")
                return 0
            count = _copy(db, source, kind, binding)
            db.execute("INSERT INTO worker_imports VALUES (?, ?, ?)", (identity, fingerprint, count))
            return count


def rebind_sender(db, scope, *, original_ledger):
    """Rebind one imported board snapshot before either sender starts."""
    if db.in_transaction:
        raise ValueError("Rebind on an idle connection with workers stopped.")
    with tasks_storage.write(db):
        journal = sender_journal.for_scope(db, scope)
        saved = journal._sender()
        expected = scope.binding(db)
        actual = managed_ready.saved_binding(saved)
        if actual[1:] != expected[1:]:
            raise ValueError("Sender binding does not match the target enrollment.")
        if actual == expected:
            return False
        if actual[0] != str(original_ledger):
            raise ValueError("Sender does not match the selected source ledger.")
        saved["ledger"] = expected[0]
        journal._save(saved)
        return True
