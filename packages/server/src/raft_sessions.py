"""Store established Raft sessions outside the Tasks ledger."""

from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
from time import time
from typing import Literal

import tasks_storage


@dataclass(frozen=True)
class Session:
    token: str = field(repr=False)
    expires: float
    subject: str
    kind: Literal["human", "agent"]
    server_id: str | None = None


class MemorySessions:
    def __init__(self):
        self.sessions = {}

    def get(self, key, now):
        return self.get_digest(session_digest(key), now)

    def get_digest(self, digest, now):
        session = self.sessions.get(digest)
        if session is not None and session.expires <= now:
            self.discard_digest(digest)
            return None
        return session

    def discard(self, key):
        if key:
            self.discard_digest(session_digest(key))

    def discard_digest(self, digest):
        self.sessions.pop(digest, None)

    def replace(self, old_key, key, session, now):
        self.sessions = {item: value for item, value in self.sessions.items() if value.expires > now}
        self.discard(old_key)
        self.sessions[session_digest(key)] = session


def session_digest(key):
    return sha256(key.encode()).hexdigest()


def _filename(marketplace, filename):
    return filename or ("raft-marketplace-sessions.sqlite3" if marketplace else "raft-sessions.sqlite3")


class PrivateSessionStore:
    """Lease connections from an isolated private runtime, never the board or its backups."""

    def __init__(self, connection):
        self.connection = connection

    def initialize(self):
        """Run once before starting any services, independently of ledger migrations."""
        from taskboard_server import private_session_migration

        with self.connection() as db:
            private_session_migration.initialize(db)

    def import_legacy(self, directory, *, marketplace=False, filename=None):
        """Cut over a stopped legacy writer. Never restore a previously imported file."""
        name = _filename(marketplace, filename)
        folder = Path(directory)
        if not folder.is_absolute() or Path(name).name != name:
            raise ValueError("Choose a private directory and session filename.")
        path = folder / name
        with self.connection() as db, tasks_storage.write(db):
            prior = db.execute("SELECT location FROM session_imports WHERE source = ?", (name,)).fetchone()
            if prior:
                if prior[0] != str(path):
                    raise ValueError("A different session file was already imported for this provider.")
                return 0
            DurableSessions._check_private(folder, stat.S_ISDIR, 0o700)
            DurableSessions._check_private(path, stat.S_ISREG, 0o600)
            server = "server_id" if marketplace else "NULL"
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source:
                source.execute("BEGIN")
                if ("server_id" in tasks_storage.table_columns(source, "sessions")) != marketplace:
                    raise ValueError("Choose the matching session provider for this source.")
                now = time()
                expected, = source.execute("SELECT COUNT(*) FROM sessions WHERE expires > ?", (now,)).fetchone()
                rows = source.execute(f"""
                    SELECT audience, cookie_digest, token, expires, subject, kind, {server} FROM sessions
                    WHERE expires > ?
                """, (now,))
                count = 0
                for audience, *values in rows:
                    inserted = db.execute("""
                        INSERT INTO private_sessions VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT (audience, cookie_digest) DO NOTHING
                    """, (json.dumps([name, audience]), *values))
                    if not inserted.rowcount:
                        raise ValueError("A private session conflicts with an existing entry.")
                    count += 1
            if count != expected:
                raise ValueError("Session import count differs from the source.")
            db.execute("INSERT INTO session_imports VALUES (?, ?, ?)", (name, str(path), count))
            return count


class DurableSessions:
    def __init__(self, directory, audience, *, marketplace=False, filename=None, retained=None):
        name = _filename(marketplace, filename)
        self._marketplace = marketplace
        self._store = directory if isinstance(directory, PrivateSessionStore) else None
        if self._store:
            if retained is not None:
                raise ValueError("Retained file checks require legacy session storage.")
            self._table = "private_sessions"
            self.audience = json.dumps([name, audience])
            with self._connect() as db:
                self._prune(db, time())
            return
        self._table = "sessions"
        folder = Path(directory)
        if not folder.is_absolute() or not hasattr(os, "geteuid"):
            raise ValueError("Board session storage requires an absolute private directory on Unix.")
        if retained is None:
            folder.mkdir(mode=0o700, exist_ok=True)
            self._check_private(folder, stat.S_ISDIR, 0o700)
        # Keep the existing fixed-server database readable by older deployments.
        self.path = folder / name
        if retained is not None:
            self.validate_retained(retained)
            self.audience = audience
            return
        try:
            descriptor = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(descriptor)
        self._check_private(self.path, stat.S_ISREG, 0o600)
        self.audience = audience
        server_column = "server_id TEXT NOT NULL," if marketplace else ""
        with self._connect() as db:
            db.execute(
                f"""
                CREATE TABLE IF NOT EXISTS sessions (
                    audience TEXT NOT NULL,
                    cookie_digest TEXT NOT NULL,
                    token TEXT NOT NULL,
                    expires REAL NOT NULL,
                    subject TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    {server_column}
                    PRIMARY KEY (audience, cookie_digest)
                )
                """
            )
            self._prune(db, time())

    def validate_retained(self, expected):
        from taskboard_server import retained_guard
        self._check_private(self.path.parent, stat.S_ISDIR, 0o700)
        pin, layout = expected
        retained_guard.identity(self.path, pin)
        self._check_private(self.path, stat.S_ISREG, 0o600)
        retained_guard.check_session(self.path, pin, layout)

    @staticmethod
    def _check_private(path, expected_type, mode):
        info = path.lstat()
        if (not expected_type(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != mode):
            raise ValueError("Board session storage must be owned by the service user with directory mode 0700 and file mode 0600.")

    @contextmanager
    def _connect(self, *, read=False):
        if self._store:
            transaction = tasks_storage.read if read else tasks_storage.write
            with self._store.connection() as db, transaction(db):
                yield db
            return
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True)) as db, db:
            yield db

    def _prune(self, db, now):
        db.execute(f"DELETE FROM {self._table} WHERE audience = ? AND expires <= ?", (self.audience, now))

    def get(self, key, now):
        return self.get_digest(session_digest(key), now)

    def get_digest(self, digest, now):
        server_column = ", server_id" if self._marketplace else ""
        with self._connect(read=True) as db:
            row = db.execute(
                f"""
                SELECT token, expires, subject, kind{server_column} FROM {self._table}
                WHERE audience = ? AND cookie_digest = ? AND expires > ?
                """, (self.audience, digest, now),
            ).fetchone()
        return Session(*row) if row else None

    def discard(self, key):
        if key:
            self.discard_digest(session_digest(key))

    def discard_digest(self, digest):
        with self._connect() as db:
            self._discard(db, digest)

    def _discard(self, db, digest):
        db.execute(
            f"DELETE FROM {self._table} WHERE audience = ? AND cookie_digest = ?",
            (self.audience, digest),
        )

    def replace(self, old_key, key, session, now):
        values = (self.audience, session_digest(key), session.token, session.expires, session.subject, session.kind)
        if self._marketplace:
            if session.server_id is None:
                raise ValueError("Marketplace sessions require a server.")
            values += (session.server_id,)
        elif self._store:
            values += (None,)
        placeholders = ", ".join("?" for _ in values)
        with self._connect() as db:
            self._prune(db, now)
            if old_key:
                self._discard(db, session_digest(old_key))
            db.execute(f"INSERT INTO {self._table} VALUES ({placeholders})", values)
