"""Check an explicitly required wake member table before service preparation."""
import os

from taskboard_server import storage_schema

REQUIRE = 'TASKS_REQUIRE_MEMBER_SCHEMA'
BASE = 'id recipient project task_id ticket cue_kind cue_key source_event_id receipt_ref acceptance observed_at'.split()
LINKS = {('recipient', 'board_principals', 'ledger_key'), ('project', 'projects', 'prefix'), ('task_id', 'tasks', 'id')}


def need(value):
    if not value:
        raise ValueError(
            f"{REQUIRE} requires an existing inbox_wake_members table. Stop and verify the ledger and schema."
        )


def schema():
    expected = os.environ.get(REQUIRE)
    if expected is not None:
        need(expected.strip() and expected == expected.strip())
    return expected


def require(db, expected, *, locked=False):
    sqlite, cols, links, identity = storage_schema.wake_member_layout(db, expected, locked=locked, need=need)
    need(LINKS <= links)
    shape = {name: (kind, bool(required), bool(pk), bool(hidden))
             for name, kind, required, pk, hidden in cols}
    for key in BASE:
        kind = 'bigint' if key in ('task_id', 'source_event_id') else 'text'
        required = key != 'source_event_id' and not (key == 'id' and sqlite)
        need(shape.get(key) == (kind, required, key == 'id', False))
    for key in ('presence_gate', 'presence_observed_at'):
        if key in shape:
            need(shape[key] == ('text', False, False, False))
    return identity
