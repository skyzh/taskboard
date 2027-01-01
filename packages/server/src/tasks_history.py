"""Reconstruct available record fields at a recorded Activity event."""

import tasks_storage
import tasks_activity_deletions as activity_deletions
import tasks_core as ledger
import tasks_knowledge as knowledge
import tasks_peer_asks as peer_asks
import tasks_projects as projects
import watches


BRIEF_CHANGE_SQL = f"""(
    events.action = 'log'
    AND {tasks_storage.json_value('events.context', 'audit.action')} = 'edit-task-details'
    AND {tasks_storage.json_kind('events.context', 'audit.previous.brief')} = 'text'
    AND {tasks_storage.json_kind('events.context', 'audit.current.brief')} = 'text'
    AND {tasks_storage.json_value('events.context', 'audit.previous.brief')} <> {tasks_storage.json_value('events.context', 'audit.current.brief')}
)"""

def public_knowledge_sql(db):
    return f"events.action IN ('add', 'log', 'done') AND {knowledge.public_stage_activity_sql(db)}"


def previous_content(db, task, event_id, *, has_backfill=False):
    fields = {"title": task["title"], "brief": task["brief"]}
    if not ledger.has_event_context(db):
        if event_id != task["event_id"]:
            return dict.fromkeys(fields)
        return fields

    live = "AND NOT backfill" if has_backfill else ""
    changes = db.execute(
        f"""
        SELECT id, note, context FROM events
        WHERE task_id = ? AND id > ? AND action = 'log' {live}
          AND ({tasks_storage.json_value('context', 'audit.action')} = 'edit-task-details' OR note = 'Updated this goal.')
        ORDER BY id DESC
        """,
        (task["id"], event_id),
    )
    changes = list(changes)
    deleted = activity_deletions.deleted_ids(db, (change["id"] for change in changes))
    goal = ledger.task_goal_kind(db, task["id"])
    for change in changes:
        audit = ledger.event_context(change).get("audit", {})
        if audit.get("action") == "edit-task-details":
            previous = audit.get("previous", {})
            for field in fields.keys() & previous.keys():
                fields[field] = None if change["id"] in deleted else previous[field]
        elif goal:
            # Older goal edits replaced the title without recording its previous value.
            fields["title"] = None

    if watches.has_table(db, "peer_asks") and peer_asks.find(db, task["id"]) is not None:
        # Generated peer-request titles could change before the first explicit title edit.
        authored_title = db.execute(
            f"""
            SELECT 1 FROM events WHERE task_id = ? AND id <= ? AND action = 'log'
              AND {tasks_storage.json_value('context', 'audit.action')} = 'edit-task-details'
              AND {tasks_storage.json_kind('context', 'audit.current.title')} = 'text'
            LIMIT 1
            """,
            (task["id"], event_id),
        ).fetchone()
        if authored_title is None:
            fields["title"] = None
    return fields


def neighbor(db, task_id, event_id, *, newer, chronological, brief_changes=False, event_scope=None):
    comparison, order = (">", "ASC") if newer else ("<", "DESC")
    brief_filter = (f"AND {BRIEF_CHANGE_SQL} AND {activity_deletions.visible_sql(db)}" if brief_changes else "")
    scope, scope_args = event_scope or (None, ())
    if scope:
        brief_filter += f" AND ({scope})"
    if chronological:
        effective_at = "COALESCE(occurred_at, at)"
        event_time = ledger.event_time_sql(effective_at, trim_fractional_zeros=True)
        row = db.execute(f"""
            SELECT id, {effective_at} AS at FROM events WHERE task_id = ? {brief_filter}
              AND ({event_time}, id) {comparison} (SELECT {event_time}, id FROM events WHERE id = ?)
            ORDER BY {event_time} {order}, id {order} LIMIT 1
        """, (task_id, *scope_args, event_id)).fetchone()
    else:
        row = db.execute(
            f"SELECT id, at FROM events WHERE task_id = ? {brief_filter} AND id {comparison} ? ORDER BY id {order} LIMIT 1",
            (task_id, *scope_args, event_id),
        ).fetchone()
    return dict(row) if row is not None else None


def version(db, task, event_id, *, brief_changes=False, answer_projection=None,
            public_knowledge=False, public_reader=False, principal=None):
    if public_knowledge:
        event_scope = (public_knowledge_sql(db), ())
    elif public_reader or principal is not None:
        event_scope = knowledge.stage_activity_scope(db, principal)
    else:
        event_scope = (None, ())
    event_filter, scope_args = event_scope
    scope = f" AND ({event_filter})" if event_filter else ""
    event = db.execute(f"SELECT * FROM events WHERE task_id = ? AND id = ?{scope}",
                       (task["id"], event_id, *scope_args)).fetchone()
    if event is None:
        return None
    has_backfill = "backfill" in event.keys()
    historic = has_backfill and event["backfill"]
    chronological = brief_changes or historic or (has_backfill and db.execute(
        "SELECT 1 FROM events WHERE task_id = ? AND backfill LIMIT 1", (task["id"],),
    ).fetchone() is not None)
    snapshot = event_id
    if historic:
        occurred = event["occurred_at"].removesuffix("Z")
        if "." in occurred:
            occurred = occurred.rstrip("0").rstrip(".")
        snapshot = db.execute(f"""
            SELECT COALESCE(MAX(id), 0) FROM events WHERE task_id = ? AND NOT backfill
              AND {ledger.event_time_sql('at', trim_fractional_zeros=True)} <= ?
        """, (task["id"], occurred)).fetchone()[0]
    state = None if public_knowledge else db.execute(
        """
        SELECT * FROM events WHERE task_id = ? AND id <= ? AND action NOT IN ('source-event', 'log')
        ORDER BY id DESC LIMIT 1
        """,
        (task["id"], snapshot),
    ).fetchone()
    deleted = activity_deletions.deleted_ids(db, (event_id,) if state is None else (event_id, state["id"]))
    visible = watches.display_event(event)
    result = {
        "key": projects.row_reference(task),
        **previous_content(db, task, snapshot, has_backfill=has_backfill),
        "event": {
            "id": event_id,
            "at": visible["occurred_at"] if historic else visible["at"],
            "actor": visible["actor"],
            "label": ledger.event_label(visible["action"], ledger.event_context(visible)),
        },
        "previous": neighbor(db, task["id"], event_id, newer=False, chronological=chronological,
                             brief_changes=brief_changes, event_scope=event_scope),
        "next": neighbor(db, task["id"], event_id, newer=True, chronological=chronological,
                         brief_changes=brief_changes, event_scope=event_scope),
    }
    if event_id in deleted:
        result["event"].update(actor="", action="deleted", label="Deleted", note=activity_deletions.MESSAGE)
    if state is not None:
        if answer_projection is not None:
            state, = answer_projection.events((state,))
        result.update(
            state="closed" if state["state"] == "done" and isinstance(
                ledger.event_context(state).get("closure"), dict,
            ) else state["state"],
            note="" if state["id"] in deleted else state["note"],
        )
    return result
