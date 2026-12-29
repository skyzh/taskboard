"""Local action records for explicitly identified CLI ticket creations."""

from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3


UNKNOWN = "Ticket creation outcome unknown. Check recent tickets before creating another."


def digest(value):
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def create(board, context, fields, action_id, *, legacy=False):
    # Reserve durably before invoking either transport. Interruption leaves
    # the action unresolved, including if the server committed but never replied.
    identity = digest([context["board"].rstrip("/"), context["actor"]["id"], action_id])
    payload = digest(fields)
    base = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    folder = Path(base) / "taskboard" / "create-actions"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with closing(sqlite3.connect(folder / "actions.sqlite")) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS actions (
                identity TEXT PRIMARY KEY, payload TEXT NOT NULL, ticket TEXT
            )""")
            # An earlier CLI used --request-key for local actions. Never
            # resend one of those reservations through the legacy wire path.
            if legacy and not db.execute("SELECT 1 FROM actions WHERE identity=?", (identity,)).fetchone():
                return board.invoke("create-task", dict(fields, request_key=action_id), write=True)
            return send_once(db, identity, payload, board, fields)
    except sqlite3.Error as error:
        raise RuntimeError("Cannot read or reserve the local creation action. Check recent tickets.") from error


def send_once(db, identity, payload, board, fields):
    with db:
        inserted = db.execute("INSERT OR IGNORE INTO actions VALUES (?, ?, NULL)", (identity, payload))
        if not inserted.rowcount:
            saved, ticket = db.execute("SELECT payload, ticket FROM actions WHERE identity=?", (identity,)).fetchone()
            if saved != payload:
                raise ValueError("This local action already refers to a different ticket creation.")
            if not ticket:
                raise ValueError(UNKNOWN)
            return {"key": ticket, "receipt": f"{ticket} previously confirmed locally. No new ticket sent."}
    result = board.invoke("create-task", fields, write=True)
    if not (isinstance(result, dict) and isinstance(result.get("key"), str) and result["key"]
            and isinstance(result.get("receipt"), str) and result["receipt"]):
        raise RuntimeError(UNKNOWN)
    try:
        with db:
            db.execute("UPDATE actions SET ticket=? WHERE identity=?", (result["key"], identity))
    except sqlite3.Error:
        # The server confirmed creation. Keep the reservation unresolved.
        return dict(result, receipt=result["receipt"] + " Local confirmation could not be saved.")
    return result
