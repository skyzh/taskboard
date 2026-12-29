"""Reuse one fixed board's SQLite handles across non-overlapping HTTP requests."""

from contextlib import closing
import sqlite3
from threading import Condition, Lock, TIMEOUT_MAX, current_thread

from tasks_storage import open_sqlite


class _Connection(sqlite3.Connection):
    def __init__(self, *args, **kwargs):
        # Different worker threads may borrow this connection in succession.
        super().__init__(*args, check_same_thread=False, **kwargs)
        self.owner = None
        self.functions = set()

    def create_function(self, name, narg, func, /, *, deterministic=False):
        super().create_function(name, narg, func, deterministic=deterministic)
        self.functions.add((name, narg))

    def close(self):
        if self.owner is None:
            return
        if self.owner is not current_thread():
            raise sqlite3.ProgrammingError("Only the borrowing thread can return a board connection.")
        self.owner = None
        reusable = False
        try:
            self.set_authorizer(None)
            self.set_progress_handler(None, 0)
            self.set_trace_callback(None)
            self.rollback()
            for name, narg in self.functions:
                super().create_function(name, narg, None)
            self.functions.clear()
            self.row_factory = sqlite3.Row
            self.text_factory = str
            self.isolation_level = ""
            self.execute("PRAGMA busy_timeout = 5000")
            self.execute("PRAGMA foreign_keys = ON")
            reusable = True
        except sqlite3.Error:
            # An unfinished statement can prevent function removal. Never reuse
            # that handle or leak the callback to the next request.
            pass
        finally:
            self.runtime.release(self, reusable)


class SQLiteRuntime:
    """Keep a bounded idle cache. Active requests retain their own connection."""

    def __init__(self, path, *, max_active=8, max_idle=8, timeout=2):
        if max_active < 1 or max_idle < 0 or not 0 <= timeout <= TIMEOUT_MAX:
            raise ValueError("Supply a positive capacity and nonnegative idle count and timeout.")
        self.path = path
        self.max_active = max_active
        self.max_idle = max_idle
        self.timeout = timeout
        self.writer_lock = Lock()
        self.available = Condition()
        self.active = 0
        self.idle = []
        self.closed = False

    def acquire(self):
        with self.available:
            if not self.available.wait_for(lambda: self.closed or self.active < self.max_active, self.timeout):
                raise sqlite3.OperationalError("SQLite connection pool exhausted.")
            if self.closed:
                raise RuntimeError("The SQLite runtime is closed.")
            self.active += 1
            db = self.idle.pop() if self.idle else None
        try:
            if db is None:
                db = open_sqlite(self.path, factory=_Connection)
            db.runtime = self
            db.writer_lock = self.writer_lock
            db.owner = current_thread()
            return db
        except BaseException:
            self.release(db, False)
            raise

    def connection(self):
        return closing(self.acquire())

    def release(self, db, reusable):
        with self.available:
            self.active -= 1
            self.available.notify()
            if reusable and not self.closed and len(self.idle) < self.max_idle:
                self.idle.append(db)
                return
        if db is not None:
            sqlite3.Connection.close(db)

    def close(self):
        with self.available:
            self.closed = True
            idle, self.idle = self.idle, []
            self.available.notify_all()
        for db in idle:
            sqlite3.Connection.close(db)
