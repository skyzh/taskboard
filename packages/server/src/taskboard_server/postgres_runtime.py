"""Bounded connection leases and startup recovery for PostgreSQL HTTP serving."""

from contextlib import closing, contextmanager
from threading import Event, Thread
from time import monotonic

from psycopg import ClientCursor, Error, generators
from psycopg.conninfo import make_conninfo
from psycopg.pq import ExecStatus
from psycopg_pool import ConnectionPool, PoolTimeout

from tasks_storage import Postgres, PostgresCommitUnknown, PostgresUnavailable, postgres_disconnected


CONNECT_TIMEOUT = 3
ACQUIRE_TIMEOUT = 2
PROBE_QUERY = b"SELECT 1"


class PostgresRuntime:
    def __init__(self, dsn):
        self.dsn = make_conninfo(dsn, connect_timeout=CONNECT_TIMEOUT)
        self.pool = None
        self.stopping = Event()
        self.initialized = Event()
        self.worker = None

    def attempt(self, prepare):
        try:
            prepare(self.dsn)
            with closing(Postgres(self.dsn)) as database:
                max_connections = int(database.execute("SHOW max_connections").fetchone()[0])
        except PostgresCommitUnknown:
            # Startup only checks and prepares schema, so a fresh attempt can inspect the result.
            raise PostgresUnavailable from None
        except Error as error:
            if postgres_disconnected(error):
                raise PostgresUnavailable from None
            raise
        if not self.stopping.is_set():
            self.pool = ConnectionPool(
                self.dsn, kwargs={"autocommit": True, "cursor_factory": ClientCursor},
                min_size=1, max_size=max_connections,
                timeout=ACQUIRE_TIMEOUT, reconnect_timeout=15, open=False,
            )
            self.pool.open()
            self.initialized.set()

    def initialize(self, prepare, logger):
        try:
            self.attempt(prepare)
        except PostgresUnavailable:
            logger.warning("Taskboard is waiting for PostgreSQL to finish startup.")
            self.worker = Thread(target=self.retry_startup, args=(prepare, logger),
                                 name="taskboard-postgres-startup", daemon=True)
            self.worker.start()

    def retry_startup(self, prepare, logger):
        from taskboard_server.notification_history import Refused

        delay = 1
        while not self.stopping.wait(delay):
            try:
                self.attempt(prepare)
            except PostgresUnavailable:
                delay = min(delay * 2, 8)
            except Refused:
                logger.error(
                    "TASKS_REQUIRE_NOTIFICATION_SCHEMA could not verify extension_notifications. "
                    "Stop setup and verify the ledger, schema and known history before retrying."
                )
                return
            except Exception as error:
                logger.error("Taskboard PostgreSQL startup requires operator attention (%s).", type(error).__name__)
                return
            else:
                logger.info("Taskboard PostgreSQL startup finished.")
                return

    def acquire(self):
        if not self.initialized.is_set():
            raise PostgresUnavailable
        deadline = monotonic() + ACQUIRE_TIMEOUT
        while (remaining := deadline - monotonic()) > 0:
            try:
                connection = self.pool.getconn(timeout=remaining)
            except PoolTimeout:
                break
            healthy = False
            try:
                # psycopg_pool runs its optional check outside the pool wait timeout.
                # Send only a read-only probe here, before handing out the connection.
                connection.pgconn.send_query(PROBE_QUERY)
                results = connection.wait(generators.execute(connection.pgconn),
                                          timeout=max(0, deadline - monotonic()))
                healthy = (
                    monotonic() < deadline and len(results) == 1
                    and results[0].status == ExecStatus.TUPLES_OK
                )
            except Error:
                pass
            finally:
                if not healthy:
                    # A timed-out probe may still have unread results.
                    connection.close()
                    self.pool.putconn(connection)
            if healthy:
                return Postgres(connection=connection, release=self.pool.putconn)
        raise PostgresUnavailable from None

    @contextmanager
    def connection(self):
        """Return worker leases without carrying deadlines into web requests."""
        with closing(self.acquire()) as db:
            try:
                yield db
            finally:
                if not db.connection.closed:
                    try:
                        db.connection.rollback()
                        db.execute("RESET lock_timeout")
                        db.execute("RESET statement_timeout")
                    except Error:
                        db.connection.close()

    def close(self):
        self.stopping.set()
        if self.worker is not None:
            self.worker.join(timeout=CONNECT_TIMEOUT)
        if self.pool is not None:
            self.pool.close()
