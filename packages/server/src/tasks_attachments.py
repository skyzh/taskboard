"""Private object storage for ticket attachment metadata and bytes."""

import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Protocol
from uuid import UUID


class Storage(Protocol):
    """The caller authorizes access and owns the metadata transaction."""

    kind: str
    delete_in_transaction: bool

    def write(self, db, key: str, contents: bytes) -> None: ...
    def read(self, db, key: str) -> bytes: ...
    def delete(self, db, key: str) -> None: ...


class FilesystemStorage:
    """Use an operator-owned directory outside the served application tree."""

    kind = "filesystem"
    delete_in_transaction = False

    def __init__(self, root: Path):
        self.root = root.resolve(strict=True)
        if not self.root.is_dir():
            raise NotADirectoryError(root)

    def _path(self, key: str) -> Path:
        if UUID(key).hex != key:
            raise ValueError("Expected an opaque attachment key.")
        return self.root / key

    def _sync_directory(self) -> None:
        if os.name == "posix":
            fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def write(self, _db, key: str, contents: bytes) -> None:
        path = self._path(key)
        with NamedTemporaryFile(dir=self.root, prefix=".upload-", delete=False) as handle:
            staged = Path(handle.name)
            try:
                handle.write(contents)
                handle.flush()
                os.fsync(handle.fileno())
                handle.close()
                # Publish a complete object without overwriting an existing one.
                os.link(staged, path)
                try:
                    self._sync_directory()
                except OSError:
                    path.unlink()
                    raise
            finally:
                staged.unlink(missing_ok=True)

    def read(self, _db, key: str) -> bytes:
        return self._path(key).read_bytes()

    def delete(self, _db, key: str) -> None:
        self._path(key).unlink(missing_ok=True)
        self._sync_directory()


class PostgresStorage:
    """Store bytes in the same transaction as the ticket metadata."""

    kind = "postgres"
    delete_in_transaction = True

    def write(self, db, key: str, contents: bytes) -> None:
        db.execute("INSERT INTO ticket_attachment_bytes (attachment_id, contents) VALUES (?, ?)", (key, contents))

    def read(self, db, key: str) -> bytes:
        row = db.execute("SELECT contents FROM ticket_attachment_bytes WHERE attachment_id = ?", (key,)).fetchone()
        if row is None:
            raise FileNotFoundError("Attachment bytes are unavailable.")
        return bytes(row["contents"])

    def delete(self, db, key: str) -> None:
        db.execute("DELETE FROM ticket_attachment_bytes WHERE attachment_id = ?", (key,))


MAX_UPLOAD_BYTES = 1024 * 1024


def configured_storage(backend, directory, *, postgres):
    if backend in ("", None) and directory is None:
        return None
    if backend == "filesystem" and directory:
        root = Path(directory)
        if root.is_absolute():
            return FilesystemStorage(root)
    if backend == "postgres" and postgres and directory is None:
        return PostgresStorage()
    raise ValueError("Set TASKS_ATTACHMENT_BACKEND to filesystem with an absolute private directory, or postgres with a PostgreSQL ledger.")
