"""Private GitHub REST credentials and request accounting."""

from contextlib import closing, contextmanager
from math import ceil, isfinite
import os
from pathlib import Path
import re
import sqlite3
import stat
import time


_BUDGET_DIRECTORY = Path(".local/state/taskboard")
_BUDGET_ENABLED = "github-rest-budget.enabled"
_BUDGET_FILE = "github-rest-budget.sqlite3"
_APPLICATION_ID = 0x54424748
_WINDOW_SECONDS = 3600
_ATTEMPT_LIMIT = 1000
_EVENTS_LIMIT = 480
_BUSY_TIMEOUT = 1
_EXHAUSTED = "github_shared_budget_exhausted"
_UNAVAILABLE = "github_shared_budget_unavailable"


class GitHubRequestBudgetDeferred(RuntimeError):
    def __init__(self, reason, retry_at=None):
        super().__init__(reason)
        self.reason = reason
        self.retry_at = retry_at


class _GitHubRequestBudget:
    """Account for both GitHub REST readers before starting provider requests."""

    def reserve(self, lane, *, authenticated):
        if lane not in ("deploy", "events") or type(authenticated) is not bool:
            raise ValueError("Choose deploy or events and supply the GitHub authentication mode.")
        deadlines = []
        try:
            with self._transaction() as db:
                now = self.clock()
                if not isfinite(now):
                    raise GitHubRequestBudgetDeferred(_UNAVAILABLE)
                db.execute("DELETE FROM github_rest_attempts WHERE started_at <= ?", (now - _WINDOW_SECONDS,))
                total, oldest, events, oldest_event = db.execute("""
                    SELECT COUNT(*), MIN(started_at), COUNT(CASE WHEN lane = 'events' THEN 1 END),
                           MIN(CASE WHEN lane = 'events' THEN started_at END)
                    FROM github_rest_attempts
                """).fetchone()
                if total >= _ATTEMPT_LIMIT:
                    deadlines.append(oldest + _WINDOW_SECONDS)
                if lane == "events" and events >= _EVENTS_LIMIT:
                    deadlines.append(oldest_event + _WINDOW_SECONDS)
                if not deadlines:
                    db.execute("INSERT INTO github_rest_attempts VALUES (?, ?, ?)", (now, lane, int(authenticated)))
        except GitHubRequestBudgetDeferred:
            raise
        except Exception:
            # A failed lease, transaction or uncertain commit must never spend a provider request.
            raise GitHubRequestBudgetDeferred(_UNAVAILABLE) from None
        if deadlines:
            raise GitHubRequestBudgetDeferred(_EXHAUSTED, ceil(max(deadlines)))


class LedgerGitHubRequestBudget(_GitHubRequestBudget):
    """Reserve from an upgraded board, sharing its writer lock across services."""

    def __init__(self, connection, *, clock=time.time):
        self.connection = connection
        self.clock = clock

    @contextmanager
    def _transaction(self):
        from tasks_storage import write

        with self.connection() as db:
            # A later rollback of the caller's work must not refund a transport attempt.
            if db.in_transaction:
                raise GitHubRequestBudgetDeferred(_UNAVAILABLE)
            with write(db):
                yield db


class SharedGitHubRequestBudget(_GitHubRequestBudget):
    """Retain the standalone private file for hosts without a shared board connection."""

    def __init__(self, path, *, clock=time.time):
        self.path = Path(path).absolute()
        self.clock = clock

    def _open(self):
        owner = os.geteuid()
        directory = self.path.parent.lstat()
        ledger = self.path.lstat()
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != owner or directory.st_mode & 0o022
                or not stat.S_ISREG(ledger.st_mode) or ledger.st_uid != owner or ledger.st_nlink != 1
                or stat.S_IMODE(ledger.st_mode) != 0o600):
            raise GitHubRequestBudgetDeferred(_UNAVAILABLE)
        return sqlite3.connect(f"{self.path.as_uri()}?mode=rw", uri=True, timeout=_BUSY_TIMEOUT)

    def _initialize(self, db):
        application_id, = db.execute("PRAGMA application_id").fetchone()
        if application_id == _APPLICATION_ID:
            return
        if application_id != 0 or self.path.stat().st_size != 0:
            raise GitHubRequestBudgetDeferred(_UNAVAILABLE)
        db.execute("""CREATE TABLE github_rest_attempts (
            started_at REAL NOT NULL,
            lane TEXT NOT NULL CHECK (lane IN ('deploy', 'events')),
            authenticated INTEGER NOT NULL CHECK (authenticated IN (0, 1))
        )""")
        db.execute("CREATE INDEX github_rest_attempts_started_at ON github_rest_attempts (started_at)")
        db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")

    @contextmanager
    def _transaction(self):
        with closing(self._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._initialize(db)
            yield db


def shared_github_rest_budget(*, connection=None):
    """Read hosted enablement independently of the rolling attempt ledger."""
    directory = Path.home() / _BUDGET_DIRECTORY
    try:
        enabled = (directory / _BUDGET_ENABLED).lstat()
    except FileNotFoundError:
        return None
    except OSError:
        raise GitHubRequestBudgetDeferred(_UNAVAILABLE) from None
    if (not stat.S_ISREG(enabled.st_mode) or enabled.st_uid != os.geteuid()
            or stat.S_IMODE(enabled.st_mode) != 0o600):
        raise GitHubRequestBudgetDeferred(_UNAVAILABLE)
    if connection is not None:
        return LedgerGitHubRequestBudget(connection)
    return SharedGitHubRequestBudget(directory / _BUDGET_FILE)


def read_github_token(path):
    if path is None:
        return None
    private = Path(path).expanduser()
    if not private.is_absolute():
        raise ValueError("Use an absolute path to the private GitHub token file.")
    try:
        fd = os.open(private, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as token_file:
            info = os.fstat(token_file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise ValueError("Use an operator-owned GitHub token file with mode 0600 or 0400.")
            raw = token_file.read(513)
    except OSError:
        raise ValueError("The private GitHub token file is unavailable.") from None
    token = raw.rstrip(b"\r\n")
    if len(raw) > 512 or not re.fullmatch(rb"[A-Za-z0-9_]+", token):
        raise ValueError("The private GitHub token file must contain one token.")
    return token.decode("ascii")
