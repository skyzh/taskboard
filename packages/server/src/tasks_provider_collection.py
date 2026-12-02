"""Bounded collection and commit receipts for trusted in-process providers."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

import tasks_core as ledger
import tasks_extensions as extensions
import tasks_storage


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS provider_collection_cursors (
        project TEXT NOT NULL REFERENCES projects (prefix),
        provider TEXT NOT NULL,
        cursor TEXT,
        revision BIGINT NOT NULL,
        PRIMARY KEY (project, provider)
    )""",
    """CREATE TABLE IF NOT EXISTS provider_collection_attempts (
        project TEXT NOT NULL REFERENCES projects (prefix),
        provider TEXT NOT NULL,
        operation TEXT NOT NULL,
        cursor TEXT,
        revision BIGINT NOT NULL,
        deadline TEXT NOT NULL,
        max_events INTEGER NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('prepared', 'collecting', 'failed', 'committed')),
        failure TEXT,
        accepted_events INTEGER,
        next_cursor TEXT,
        committed_at TEXT,
        PRIMARY KEY (project, provider, operation)
    )""",
    """CREATE INDEX IF NOT EXISTS provider_collection_active
        ON provider_collection_attempts (project, provider, state, deadline)""",
)


class CollectionError(RuntimeError):
    """The operation cannot advance in its current state."""


@dataclass(frozen=True)
class Binding:
    project: str
    provider: str
    extension: str
    actor: str


@dataclass(frozen=True)
class Attempt:
    binding: Binding
    operation: str
    cursor: str | None
    revision: int
    deadline: datetime
    max_events: int
    state: str
    failure: str | None
    accepted_events: int | None
    next_cursor: str | None
    committed_at: str | None


@dataclass(frozen=True)
class Observation:
    task_id: int
    source_id: int
    event_id: str
    note: str
    links: tuple[tuple[str, str], ...] = ()
    metadata: dict | None = None


@dataclass(frozen=True)
class Page:
    """One fully collected page and its opaque resume cursor."""

    observations: tuple[Observation, ...]
    next_cursor: str | None


@dataclass(frozen=True)
class Collected:
    attempt: Attempt
    page: Page


def _utc_now():
    return datetime.now(timezone.utc)


class ProviderCollection:
    """Coordinate a configured provider on an idle board connection."""

    def __init__(self, db, binding, *, clock=_utc_now):
        if not extensions.ACTIVITY_TYPE.fullmatch(binding.provider):
            raise ValueError("Choose a stable provider identifier.")
        self.db = db
        self.binding = binding
        self.clock = clock
        self.scope = (binding.project, binding.provider)

    def _attempt(self, operation, now):
        row = self.db.execute(
            """SELECT * FROM provider_collection_attempts
               WHERE project = ? AND provider = ? AND operation = ?""",
            (*self.scope, operation),
        ).fetchone()
        if row is None:
            return None
        deadline = datetime.fromisoformat(row["deadline"])
        state = row["state"]
        if state in ("prepared", "collecting") and deadline <= now:
            state = "expired"
        return Attempt(self.binding, operation, row["cursor"], row["revision"], deadline, row["max_events"],
                       state, row["failure"], row["accepted_events"], row["next_cursor"], row["committed_at"])

    def _cursor(self):
        row = self.db.execute(
            "SELECT cursor, revision FROM provider_collection_cursors WHERE project = ? AND provider = ?",
            self.scope,
        ).fetchone()
        return (None, 0) if row is None else (row["cursor"], row["revision"])

    def _require_state(self, operation, now, state):
        attempt = self._attempt(operation, now)
        if attempt is None:
            raise CollectionError("Prepare this operation first.")
        if attempt.state != state:
            raise CollectionError(f"Expected {state}. The operation is {attempt.state}.")
        return attempt

    def inspect(self, operation):
        """Read the existing attempt and receipt without collecting or writing."""
        with tasks_storage.read(self.db):
            return self._attempt(operation, self.clock())

    def prepare(self, operation, *, timeout=timedelta(seconds=5), max_events=100):
        """Pin a cursor and budget. Reusing an operation ID reads its existing state."""
        if not isinstance(operation, str) or not operation.strip() or len(operation) > 128:
            raise ValueError("Choose an operation identifier of up to 128 characters.")
        if timeout <= timedelta(0) or type(max_events) is not int or max_events <= 0:
            raise ValueError("Collection time and event limits must be positive.")
        with tasks_storage.write(self.db):
            now = self.clock()
            previous = self._attempt(operation, now)
            if previous is not None:
                return previous
            active = self.db.execute(
                """SELECT 1 FROM provider_collection_attempts WHERE project = ? AND provider = ?
                   AND state IN ('prepared', 'collecting') AND deadline > ?""",
                (*self.scope, now.isoformat(timespec="microseconds")),
            ).fetchone()
            if active is not None:
                raise CollectionError("This provider already has an active attempt.")
            cursor, revision = self._cursor()
            self.db.execute(
                """INSERT INTO provider_collection_attempts
                   (project, provider, operation, cursor, revision, deadline, max_events, state)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'prepared')""",
                (*self.scope, operation, cursor, revision,
                 (now + timeout).isoformat(timespec="microseconds"), max_events),
            )
            return self._attempt(operation, now)

    def _fail(self, operation, reason):
        with tasks_storage.write(self.db):
            self.db.execute(
                """UPDATE provider_collection_attempts SET state = 'failed', failure = ?
                   WHERE project = ? AND provider = ? AND operation = ? AND state = 'collecting'""",
                (reason, *self.scope, operation),
            )

    def collect(self, operation, adapter):
        """Call a trusted adapter once outside a write, with the saved deadline and event limit."""
        with tasks_storage.write(self.db):
            attempt = self._require_state(operation, self.clock(), "prepared")
            self.db.execute(
                """UPDATE provider_collection_attempts SET state = 'collecting'
                   WHERE project = ? AND provider = ? AND operation = ?""",
                (*self.scope, operation),
            )
        attempt = replace(attempt, state="collecting")
        try:
            page = adapter(attempt)
            if self.clock() >= attempt.deadline:
                raise TimeoutError("Provider collection exceeded its deadline.")
        except OSError as error:
            self._fail(operation, "timeout" if isinstance(error, TimeoutError) else "unavailable")
            raise CollectionError("Provider collection failed. Inspect the attempt before retrying.") from None

        if len(page.observations) > attempt.max_events:
            self._fail(operation, "event_limit")
            raise CollectionError("Provider collection exceeded its event limit.")
        return Collected(attempt, page)

    def _record(self, observation):
        if not isinstance(observation.event_id, str) or not observation.event_id.strip():
            raise ValueError("A stable provider event ID is required.")
        linked = self.db.execute(
            """SELECT 1 FROM tasks JOIN task_sources ON task_sources.task_id = tasks.id
               WHERE tasks.id = ? AND tasks.project_prefix = ? AND task_sources.source_id = ?""",
            (observation.task_id, self.binding.project, observation.source_id),
        ).fetchone()
        if linked is None:
            raise CollectionError("The observation lacks a current source link in this project.")
        key = f"provider:{self.binding.provider}:{observation.event_id}"
        context = {"extension": self.binding.extension, "provider": self.binding.provider,
                   "provider_event_id": observation.event_id}
        if observation.metadata:
            context["provider_metadata"] = observation.metadata
        return extensions.record_observation(self.db, observation.task_id, observation.source_id, key,
                                             self.binding.actor, observation.note, observation.links, context) is not None

    def commit(self, collected):
        """Persist observations, exact count, cursor advancement and receipt together."""
        if collected.attempt.binding != self.binding:
            raise CollectionError("The collection belongs to a different provider binding.")
        operation = collected.attempt.operation
        with tasks_storage.write(self.db):
            now = self.clock()
            attempt = self._require_state(operation, now, "collecting")
            if self._cursor() != (attempt.cursor, attempt.revision):
                raise CollectionError("This collection started from a stale provider cursor.")
            if len(collected.page.observations) > attempt.max_events:
                raise CollectionError("Provider collection exceeded its event limit.")
            count = sum(self._record(observation) for observation in collected.page.observations)
            cursor = collected.page.next_cursor
            self.db.execute(
                """INSERT INTO provider_collection_cursors (project, provider, cursor, revision) VALUES (?, ?, ?, ?)
                   ON CONFLICT (project, provider) DO UPDATE SET cursor = excluded.cursor, revision = excluded.revision""",
                (*self.scope, cursor, attempt.revision + 1),
            )
            at = now.isoformat(timespec="seconds").replace("+00:00", "Z")
            extensions.report_success(self.db, self.binding.project, self.binding.extension, at)
            self.db.execute(
                """UPDATE provider_collection_attempts SET state = 'committed', accepted_events = ?,
                   next_cursor = ?, committed_at = ? WHERE project = ? AND provider = ? AND operation = ?""",
                (count, cursor, at, *self.scope, operation),
            )
            ledger.bump_revision(self.db, self.binding.project)
            return self._attempt(operation, now)
