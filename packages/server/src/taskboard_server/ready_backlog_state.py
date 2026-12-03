"""Keep exact Ready backlog episodes in the locked recipient sender journal."""

from dataclasses import dataclass
import json


_SCHEMA = """
    CREATE TABLE IF NOT EXISTS ready_backlog_episodes (
        project TEXT PRIMARY KEY NOT NULL,
        episode INTEGER NOT NULL CHECK (episode > 0),
        active INTEGER NOT NULL CHECK (active IN (0, 1)),
        document BLOB NOT NULL,
        accepted INTEGER NOT NULL DEFAULT 0 CHECK (accepted IN (0, 1)),
        retry_at REAL NOT NULL DEFAULT 0
    )
"""


@dataclass(frozen=True)
class Episode:
    project: str
    episode: int
    active: bool
    document: bytes
    accepted: bool
    retry_at: float

    @property
    def pending(self):
        return self.active and not self.accepted


def initialize(state):
    """Ensure the local table exists under the recipient's existing journal lock."""
    with state:
        state.execute(_SCHEMA)


def read(state, project):
    """Read the current episode, including its disposition if it has closed."""
    row = state.execute(
        """SELECT project, episode, active, document, accepted, retry_at
           FROM ready_backlog_episodes WHERE project = ?""",
        (project,),
    ).fetchone()
    if row is None:
        return None
    return Episode(row[0], row[1], bool(row[2]), row[3], bool(row[4]), row[5])


def observe(state, project, above, *, make_document):
    """Persist a crossing before dispatch and reuse its exact JSON bytes until it closes."""
    current = read(state, project)
    if above:
        if current is not None and current.active:
            return current
        number = 1 if current is None else current.episode + 1
        document = make_document(number)
        if not isinstance(document, bytes) or not isinstance(json.loads(document), dict):
            raise ValueError("Supply the exact Ready backlog event as a JSON object encoded in bytes.")
        with state:
            state.execute(
                """INSERT INTO ready_backlog_episodes (project, episode, active, document)
                   VALUES (?, ?, 1, ?)
                   ON CONFLICT (project) DO UPDATE SET episode = excluded.episode, active = 1,
                       document = excluded.document, accepted = 0, retry_at = 0""",
                (project, number, document),
            )
    else:
        if current is None or not current.active:
            return current
        with state:
            state.execute(
                "UPDATE ready_backlog_episodes SET active = 0, retry_at = 0 WHERE project = ?",
                (project,),
            )
    return read(state, project)


def accept(state, project, episode):
    """Confirm only the exact, still-pending episode."""
    with state:
        result = state.execute(
            """UPDATE ready_backlog_episodes SET accepted = 1, retry_at = 0
               WHERE project = ? AND episode = ? AND active = 1 AND accepted = 0""",
            (project, episode),
        )
    return result.rowcount == 1


def retry(state, project, episode, retry_at):
    """Save a retry deadline without shortening a previously saved deadline."""
    with state:
        result = state.execute(
            """UPDATE ready_backlog_episodes SET retry_at = MAX(retry_at, ?)
               WHERE project = ? AND episode = ? AND active = 1 AND accepted = 0""",
            (retry_at, project, episode),
        )
    return result.rowcount == 1
