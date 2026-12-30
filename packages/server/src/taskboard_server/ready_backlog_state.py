"""Keep exact Ready backlog episodes in the locked recipient sender journal."""

from dataclasses import dataclass
from hashlib import sha256
import json

from taskboard_server.sender_journal import Journal
import tasks_audit
import tasks_storage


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


def event_key(saved, project, episode):
    identity = f"{saved['board']}\n{saved['owner']}\n{project}\n{episode}"
    return "taskboard-ready-backlog-" + sha256(identity.encode()).hexdigest()


def initialize(state):
    """The board migration owns the hosted table. The standalone file keeps its original layout."""
    if not isinstance(state, Journal):
        with state:
            state.execute(_SCHEMA)


def _binding(state):
    if isinstance(state, Journal):
        return state.db, "sender_ready_backlog", "scope = ? AND ", (state.scope,)
    return state, "ready_backlog_episodes", "", ()


def _write(state):
    if not isinstance(state, Journal):
        return state
    if state.db.in_transaction:
        raise ValueError("Commit other work before reserving a Ready backlog episode.")
    return tasks_storage.write(state.db)


def pending(state):
    db, table, where, params = _binding(state)
    return db.execute(f"SELECT 1 FROM {table} WHERE {where}active = 1 AND accepted = 0 LIMIT 1",
                      params).fetchone() is not None


def read(state, project):
    """Read the current episode, including its disposition if it has closed."""
    db, table, where, params = _binding(state)
    row = db.execute(
        f"""SELECT project, episode, active, document, accepted, retry_at
            FROM {table} WHERE {where}project = ?""",
        (*params, project),
    ).fetchone()
    if row is None:
        return None
    return Episode(row[0], row[1], bool(row[2]), row[3], bool(row[4]), row[5])


def observe(state, project, above, *, make_document):
    """Serialize threshold crossings and reuse the exact JSON bytes until the episode closes."""
    current = read(state, project)
    if bool(current and current.active) == above:
        return current
    db, table, where, params = _binding(state)
    with _write(state):
        # Another service may have persisted this crossing since our read.
        current = read(state, project)
        if bool(current and current.active) == above:
            return current
        if above:
            number = 1 if current is None else current.episode + 1
            document = make_document(number)
            if not isinstance(document, bytes) or not isinstance(json.loads(document), dict):
                raise ValueError("Supply the exact Ready backlog event as a JSON object encoded in bytes.")
            if current:
                db.execute(f"""UPDATE {table} SET episode = ?, active = 1, document = ?, accepted = 0, retry_at = 0
                               WHERE {where}project = ?""", (number, document, *params, project))
            else:
                values = (*params, project, number, 1, document, 0, 0)
                db.execute(f"INSERT INTO {table} VALUES ({', '.join('?' for _ in values)})", values)
        else:
            db.execute(f"UPDATE {table} SET active = 0, retry_at = 0 WHERE {where}project = ?", (*params, project))
        return read(state, project)


def claim(state, candidate, now, retry_at):
    """Reserve exactly one attempt, committing its deadline before touching the carrier."""
    if not retry_at > now:
        raise ValueError("Choose a future retry deadline.")
    db, table, where, params = _binding(state)
    with _write(state):
        if isinstance(state, Journal) and state._sender()["stopped"]:
            return False
        result = db.execute(f"""
            UPDATE {table} SET retry_at = ? WHERE {where}project = ? AND episode = ?
            AND active = 1 AND accepted = 0 AND retry_at = ? AND retry_at <= ?
        """, (retry_at, *params, candidate.project, candidate.episode, candidate.retry_at, now))
        return result.rowcount == 1


def _record(db, owner, key, at):
    # Distinct from accept-app-wake. This receipt never spends a recovery attempt.
    tasks_audit.record(db, scope="operator", actor=owner, operation="accept-ready-backlog",
                       record_type="ready-backlog", record_id=key, at=at)


def _accepted_at(db, owner, key):
    row = db.execute("""SELECT at FROM audit_events WHERE operation = 'accept-ready-backlog'
                        AND actor = ? AND record_id = ? ORDER BY id DESC LIMIT 1""", (owner, key)).fetchone()
    return row[0] if row else None


def snapshot(state, saved):
    """Read the latest episode per project without exposing the envelope or journal binding."""
    db, table, where, params = _binding(state)
    rows = db.execute(f"SELECT project, episode, active, accepted FROM {table} WHERE {where}1=1", params)
    result = []
    for project, episode, active, accepted in rows:
        if not active and not accepted:
            continue
        at = None
        if accepted and tasks_storage.has_table(db, "audit_events"):
            at = _accepted_at(db, saved["owner"], event_key(saved, project, episode))
        result.append(dict(project=project, episode=episode, active=bool(active),
                           accepted=bool(accepted), accepted_at=at))
    return result


def _finish(state, project, episode, retry_at, expected, receipt=None):
    db, table, where, params = _binding(state)
    with _write(state):
        row = read(state, project)
        if not row or not row.pending or row.episode != episode or (expected is not None and row.retry_at != expected):
            return False
        deadline = 0 if retry_at is None else max(retry_at, row.retry_at)
        result = db.execute(f"""
            UPDATE {table} SET accepted = ?, retry_at = ?
            WHERE {where}project = ? AND episode = ? AND active = 1 AND accepted = 0 AND retry_at = ?
        """, (int(retry_at is None), deadline, *params, project, episode, row.retry_at))
        if result.rowcount and receipt:
            owner, at = receipt
            _record(db, owner, json.loads(row.document)["externalEventId"], at)
        return result.rowcount == 1


def accept(state, project, episode, *, expected=None, receipt=None):
    return _finish(state, project, episode, None, expected, receipt)


def retry(state, project, episode, retry_at, *, expected=None):
    return _finish(state, project, episode, retry_at, expected)


def import_in_transaction(db, scope, source):
    """Copy and verify the stopped sender's episodes beside its imported journal."""
    if not tasks_storage.has_table(source, "ready_backlog_episodes"):
        return 0
    saved = Journal(db, scope)._sender()
    if db.execute("SELECT 1 FROM sender_ready_backlog WHERE scope = ?", (scope,)).fetchone():
        raise ValueError("Cannot merge into existing Ready backlog episodes.")
    expected = 0
    for row in source.execute("SELECT project, episode, active, document, accepted, retry_at FROM ready_backlog_episodes"):
        project, episode, _, document, _, _ = row
        if not isinstance(document, bytes) or json.loads(document).get("externalEventId") != event_key(saved, project, episode):
            raise ValueError("Ready backlog document does not match this recipient and episode.")
        db.execute("INSERT INTO sender_ready_backlog VALUES (?, ?, ?, ?, ?, ?, ?)", (scope, *row))
        if row[4] and tasks_storage.has_table(source, "audit_events"):
            key = event_key(saved, project, episode)
            if at := _accepted_at(source, saved["owner"], key):
                _record(db, saved["owner"], key, at)
        expected += 1
    if db.execute("SELECT COUNT(*) FROM sender_ready_backlog WHERE scope = ?", (scope,)).fetchone()[0] != expected:
        raise ValueError("Ready backlog episode count differs from the original.")
    return expected
