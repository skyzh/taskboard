"""Preserve the original event and receipt that prevent a second active clock."""

import json

from sqlalchemy import inspect, text

from taskboard_server.migrations.checklist import tokens
from tasks_storage import postgres_ddl


SCHEMA = """
    CREATE TABLE review_clock_handoffs (
        definition_id BIGINT PRIMARY KEY REFERENCES recurring_definitions (id),
        due_at TEXT NOT NULL,
        goal_id TEXT NOT NULL REFERENCES goal_outcomes (goal_id),
        schedule_id TEXT NOT NULL UNIQUE REFERENCES goal_outcome_schedules (schedule_id),
        request_digest TEXT NOT NULL,
        event_id BIGINT NOT NULL UNIQUE REFERENCES events (id),
        FOREIGN KEY (definition_id, due_at) REFERENCES recurring_occurrences (definition_id, due_at)
    )
"""


INVALID = "Invalid review_clock_handoffs storage. Restore a verified backup."


def sqlite_present(connection):
    rows = connection.exec_driver_sql("""
        SELECT type, sql FROM main.sqlite_schema WHERE lower(name) = 'review_clock_handoffs'
    """).all()
    if not rows:
        return False
    if len(rows) != 1 or rows[0][0] != "table" or tokens(rows[0][1] or "") != tokens(SCHEMA):
        raise ValueError(INVALID)
    if any(row[2] and row[3] == "c" for row in connection.exec_driver_sql("PRAGMA main.index_list(review_clock_handoffs)")):
        raise ValueError(INVALID)
    return True


def postgres_present(connection):
    kind = connection.exec_driver_sql("""
        SELECT relkind FROM pg_class WHERE relnamespace = current_schema()::regnamespace AND relname = 'review_clock_handoffs'
    """).scalar()
    if kind is None:
        return False
    if kind != "r":
        raise ValueError(INVALID)
    columns = connection.exec_driver_sql("""
        SELECT attname, format_type(atttypid, atttypmod), attnotnull, atthasdef OR attidentity <> ''
        FROM pg_attribute WHERE attrelid = 'review_clock_handoffs'::regclass
          AND attnum > 0 AND NOT attisdropped ORDER BY attnum
    """).all()
    if columns != [
        ("definition_id", "bigint", True, False), ("due_at", "text", True, False),
        ("goal_id", "text", True, False), ("schedule_id", "text", True, False),
        ("request_digest", "text", True, False), ("event_id", "bigint", True, False),
    ]:
        raise ValueError(INVALID)
    constraints = connection.exec_driver_sql("""
        SELECT pg_get_constraintdef(oid) FROM pg_constraint
        WHERE conrelid = 'review_clock_handoffs'::regclass AND contype <> 'n'
    """).scalars()
    if sorted(constraints) != [
        "FOREIGN KEY (definition_id) REFERENCES recurring_definitions(id)",
        "FOREIGN KEY (definition_id, due_at) REFERENCES recurring_occurrences(definition_id, due_at)",
        "FOREIGN KEY (event_id) REFERENCES events(id)",
        "FOREIGN KEY (goal_id) REFERENCES goal_outcomes(goal_id)",
        "FOREIGN KEY (schedule_id) REFERENCES goal_outcome_schedules(schedule_id)",
        "PRIMARY KEY (definition_id)", "UNIQUE (event_id)", "UNIQUE (schedule_id)",
    ]:
        raise ValueError(INVALID)
    if connection.exec_driver_sql("""
        SELECT 1 FROM pg_index WHERE indrelid = 'review_clock_handoffs'::regclass
          AND (NOT indisvalid OR (indisunique AND NOT EXISTS (
              SELECT 1 FROM pg_constraint WHERE conindid = indexrelid AND contype IN ('p', 'u')
          )))
    """).first():
        raise ValueError(INVALID)
    return True


def original_events(connection):
    # The writer stores the plan under this top-level key. Ignore unrelated
    # context, including a mention of the key in an ordinary activity note.
    locate = "instr" if connection.dialect.name == "sqlite" else "strpos"
    events = {}
    for event, action, actor, state, task, raw in connection.exec_driver_sql(f"""
        SELECT id, action, actor, state, task_id, context FROM events
        WHERE {locate}(context, '"review_clock_handoff"') > 0
    """):
        try:
            context = json.loads(raw)
        except ValueError as error:
            raise ValueError(INVALID) from error
        if not isinstance(context, dict) or "review_clock_handoff" not in context:
            continue
        plan = context["review_clock_handoff"]
        if (state != "parked" or not isinstance(plan, dict) or plan.get("correction_action") != action
                or plan.get("correction_actor") != actor or plan.get("disposition") != "superseded"):
            raise ValueError(INVALID)
        events[event] = task, plan
    return events


def matches_ticket(connection, task, ticket):
    # Project moves retain the old reference as an alias.
    return connection.execute(text("""
        SELECT 1 FROM tasks
        WHERE id = :task AND project_prefix || '-' || CAST(COALESCE(project_number, id) AS TEXT) = :ticket
        UNION ALL
        SELECT 1 FROM task_project_aliases
        WHERE task_id = :task AND project_prefix || '-' || CAST(project_number AS TEXT) = :ticket
    """), {"task": task, "ticket": ticket}).first() is not None


def present(connection, *, seed):
    from tasks_review_clock_handoff import digest

    exists = sqlite_present if connection.dialect.name == "sqlite" else postgres_present
    installed = exists(connection)
    if seed and not installed:
        catalog = inspect(connection)
        if not catalog.has_table("events") or "context" not in {c["name"] for c in catalog.get_columns("events")}:
            return False
    events = original_events(connection)
    if not installed:
        if events:
            raise ValueError(INVALID)
        return False
    parents = {"events", "recurring_definitions", "recurring_occurrences", "goal_outcomes", "goal_outcome_schedules"}
    if events:
        parents.update(("recurring_review_runs", "tasks", "task_project_aliases"))
    if not parents.issubset(inspect(connection).get_table_names()):
        raise ValueError(INVALID)
    if not events:
        if connection.exec_driver_sql("SELECT 1 FROM review_clock_handoffs LIMIT 1").first():
            raise ValueError(INVALID)
        return True
    # Compare the immutable plan. The current owner, prompt, cadence and
    # schedule state may legitimately have changed after the transfer.
    for event, definition, due, goal, schedule, saved, issued, ready in connection.exec_driver_sql("""
        SELECT h.event_id, d.id, o.due_at, g.goal_id, s.schedule_id, h.request_digest,
               CASE WHEN r.ready_event_id IS NOT NULL THEN e.task_id
                    WHEN o.issued_at IS NOT NULL THEN o.task_id END, r.ready_event_id
        FROM review_clock_handoffs h
        LEFT JOIN recurring_definitions d ON d.id = h.definition_id AND d.state IN ('paused', 'canceled')
        LEFT JOIN recurring_occurrences o ON o.definition_id = h.definition_id AND o.due_at = h.due_at
        LEFT JOIN recurring_review_runs r ON r.definition_id = o.definition_id AND r.due_at = o.due_at
        LEFT JOIN events e ON e.id = r.ready_event_id
        LEFT JOIN goal_outcomes g ON g.goal_id = h.goal_id
        LEFT JOIN goal_outcome_schedules s ON s.schedule_id = h.schedule_id AND s.goal_id = h.goal_id
    """):
        task, plan = events.pop(event, (None, None))
        if (plan is None or None in (definition, due, goal, schedule, issued)
                or task != issued or (ready is not None and ready != plan.get("original_event_id"))
                or (definition, due, goal, schedule) != tuple(plan.get(k) for k in ("definition_id", "due_at", "goal_id", "schedule_id"))
                or saved != digest(plan) or not matches_ticket(connection, task, plan.get("source_ticket"))):
            raise ValueError(INVALID)
    if events:
        raise ValueError(INVALID)
    return True


def install(connection):
    connection.exec_driver_sql(postgres_ddl(SCHEMA) if connection.dialect.name == "postgresql" else SCHEMA)
