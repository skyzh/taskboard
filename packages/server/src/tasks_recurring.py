"""Recurring definitions and Ready task occurrences in one SQLite ledger."""

from taskboard_client.work import EDITS, recurrence_id, task_title

from datetime import datetime, timedelta, timezone
import json

import tasks_audit as audit
import tasks_projects as projects
import tasks_storage


def state_note_hint(change):
    return (
        f"Recurrence {change} does not accept a note. Add the explanation in the ticket's Activity "
        "or use tasks log. To change the cadence for recurring work, pause it and use "
        "ticket-recurrence resume with --cadence-hours and --next-at."
    )


SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS recurring_definitions (
        id INTEGER PRIMARY KEY,
        owner TEXT NOT NULL,
        schedule_key TEXT NOT NULL,
        title TEXT NOT NULL,
        step TEXT NOT NULL,
        cadence_hours INTEGER NOT NULL CHECK (cadence_hours > 0),
        first_at TEXT NOT NULL,
        next_at TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('active', 'paused', 'canceled')),
        UNIQUE (owner, schedule_key)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS recurring_occurrences (
        definition_id INTEGER NOT NULL REFERENCES recurring_definitions (id),
        due_at TEXT NOT NULL,
        deadline_at TEXT NOT NULL,
        task_id INTEGER UNIQUE REFERENCES tasks (id),
        issued_at TEXT,
        PRIMARY KEY (definition_id, due_at),
        CHECK ((task_id IS NULL) = (issued_at IS NULL))
    )
    """,
)
REVIEW_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS recurring_review_tickets (
        definition_id BIGINT PRIMARY KEY REFERENCES recurring_definitions (id) NOT NULL,
        task_id BIGINT UNIQUE REFERENCES tasks (id)
    )""",
    """CREATE TABLE IF NOT EXISTS recurring_review_runs (
        definition_id BIGINT NOT NULL REFERENCES recurring_review_tickets (definition_id),
        due_at TEXT NOT NULL,
        ready_event_id BIGINT NOT NULL UNIQUE REFERENCES events (id),
        completed_event_id BIGINT UNIQUE REFERENCES events (id),
        PRIMARY KEY (definition_id, due_at),
        FOREIGN KEY (definition_id, due_at) REFERENCES recurring_occurrences (definition_id, due_at)
    )""",
)
SERIES_TICKET_SCHEMA = """
    CREATE TABLE IF NOT EXISTS recurring_series_tickets (
        definition_id BIGINT PRIMARY KEY NOT NULL REFERENCES recurring_definitions (id),
        task_id BIGINT NOT NULL UNIQUE REFERENCES tasks (id),
        request_digest TEXT NOT NULL
    )
"""
RETIREMENT_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS recurring_review_retirements (
        definition_id BIGINT PRIMARY KEY REFERENCES recurring_definitions (id) NOT NULL,
        task_id BIGINT NOT NULL REFERENCES tasks (id),
        event_id BIGINT NOT NULL UNIQUE REFERENCES events (id),
        due_at TEXT,
        FOREIGN KEY (definition_id, due_at) REFERENCES recurring_occurrences (definition_id, due_at)
    )""",
    """CREATE INDEX IF NOT EXISTS recurring_review_retirements_task
       ON recurring_review_retirements (task_id, event_id DESC)""",
)
HISTORY_LIMIT = 25


def ensure_project_binding(db):
    if "project_prefix" not in tasks_storage.table_columns(db, "recurring_definitions"):
        db.execute("ALTER TABLE recurring_definitions ADD COLUMN project_prefix TEXT REFERENCES projects (prefix)")


def review_ticket(db, definition_id):
    return db.execute("SELECT task_id FROM recurring_review_tickets WHERE definition_id = ?", (definition_id,)).fetchone()


def last_ticket_retirement(db, task_id):
    return db.execute(
        """SELECT event_id FROM recurring_review_retirements
           WHERE task_id = ? ORDER BY event_id DESC LIMIT 1""", (task_id,),
    ).fetchone()


def retire_review_ticket(db, definition_id, task_id, event_id, run):
    db.execute(
        "INSERT INTO recurring_review_retirements (definition_id, task_id, event_id, due_at) VALUES (?, ?, ?, ?)",
        (definition_id, task_id, event_id, run["due_at"] if run else None),
    )
    db.execute("UPDATE recurring_review_tickets SET task_id = NULL WHERE definition_id = ?", (definition_id,))


def enable_reviews(db, definition_id):
    return db.execute(
        "INSERT INTO recurring_review_tickets (definition_id) VALUES (?) ON CONFLICT (definition_id) DO NOTHING",
        (definition_id,),
    ).rowcount > 0


def review_start_sql():
    """Select the first Start in an issued Review's saved half-open due window."""
    return """(
        SELECT at FROM events
        WHERE events.task_id = history.task_id AND action = 'start'
          AND (history.ready_event_id IS NULL OR (
              events.id > history.ready_event_id
              AND events.at >= history.due_at AND events.at < history.deadline_at
          ))
          AND (history.next_ready_event_id IS NULL OR events.id < history.next_ready_event_id)
          AND (history.completed_event_id IS NULL OR events.id < history.completed_event_id)
          AND (history.retired_event_id IS NULL OR events.id < history.retired_event_id)
        ORDER BY id LIMIT 1
    )"""


def active_review(db, definition_id):
    row = db.execute(
        f"""SELECT history.task_id, history.due_at, history.deadline_at, history.ready_event_id,
                   history.completed_event_id, history.retired_event_id, {review_start_sql()} AS started_at
            FROM ({history_sql(db)}) AS history
            WHERE history.definition_id = ? AND history.ready_event_id IS NOT NULL AND history.retirement_at IS NULL
            ORDER BY history.due_at DESC LIMIT 1""", (definition_id,),
    ).fetchone()
    return row if row is not None and row["completed_event_id"] is None and row["retired_event_id"] is None else None


def started_review_for_task(run, task):
    return (run is not None and run["task_id"] == task["id"] and run["started_at"] is not None
            and run["ready_event_id"] < task["event_id"])


def ready_after_peer_handback(task):
    return (task["state"] == "ready" and task["current_action"] == "update"
            and bool(json.loads(task["context"]).get("peer_ask_ticket")))


def completable_review(run, task):
    if not started_review_for_task(run, task):
        return False
    if task["state"] == "in_progress" or ready_after_peer_handback(task):
        return True
    if task["state"] == "parked":
        return task["current_action"] in ("park", "update")
    if task["state"] == "ready" and task["current_action"] == "unpark":
        context = json.loads(task["context"])
        return (context.get("deferred_event_id", 0) > run["ready_event_id"]
                and not context.get("wait_recheck"))
    return False


def last_review_at(db, definition_id):
    return db.execute(
        """SELECT MAX(event.at) FROM recurring_review_runs AS run
           JOIN events AS event ON event.id = run.completed_event_id WHERE run.definition_id = ?""", (definition_id,),
    ).fetchone()[0]


def valid_knowledge_review(db, task_id, project, review_event, source_event):
    """Confirm the saved completion and supporting Activity belong to the same Review."""
    retired_join = ("LEFT JOIN recurring_review_retirements AS retired ON retired.definition_id = series.definition_id"
                    if tasks_storage.has_table(db, "recurring_review_retirements") else "")
    anchor = "COALESCE(series.task_id, retired.task_id)" if retired_join else "series.task_id"
    return db.execute(
        f"""SELECT 1
           FROM recurring_review_runs AS run
           JOIN recurring_review_tickets AS series ON series.definition_id = run.definition_id
           {retired_join}
           JOIN recurring_definitions AS definition ON definition.id = run.definition_id
           JOIN events AS ready ON ready.id = run.ready_event_id AND ready.task_id = {anchor}
           JOIN events AS review ON review.id = run.completed_event_id AND review.task_id = ready.task_id
           JOIN events AS proof ON proof.id = ? AND proof.task_id = ready.task_id
           WHERE run.completed_event_id = ? AND ready.task_id = ? AND definition.project_prefix = ?
             AND review.action = 'park' AND review.state = 'parked' AND ready.id < review.id
             AND CAST({tasks_storage.json_value('review.context', 'recurring_review_completed')} AS TEXT) IN ('1', 'true')
             AND {tasks_storage.json_value('review.context', 'recurring')} = 'R-' || run.definition_id
             AND {tasks_storage.json_value('review.context', 'due_at')} = run.due_at
             AND proof.id BETWEEN ready.id AND review.id AND NOT proof.backfill""",
        (source_event, review_event, task_id, project),
    ).fetchone() is not None


def utc(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            raise ValueError("Use a UTC date and time such as 2026-11-20T12:00:00Z.") from None
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0) or value.microsecond:
        raise ValueError("Use a UTC date and time with whole seconds.")
    return value


def utc_text(value):
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def checked_slot(at, hours):
    try:
        at + timedelta(hours=hours)
    except OverflowError:
        raise ValueError("The next slot plus cadence must fit within the UTC calendar.") from None


def owned(db, number, actor):
    row = db.execute("SELECT * FROM recurring_definitions WHERE id = ? AND owner = ?", (number, actor)).fetchone()
    if row is None:
        raise ValueError(f"No recurring definition R-{number} for this owner.")
    return row


def create_definition(db, owner, key, title, step, hours, next_at, as_of, *, authored=False,
                      project=None, explicit_project=False):
    first = utc(next_at)
    if type(hours) is not int or hours <= 0:
        raise ValueError("Cadence must be a positive whole number of hours.")
    checked_slot(first, hours)
    fields = (title, step, hours, utc_text(first))
    current = db.execute(
        "SELECT id, title, step, cadence_hours, first_at, project_prefix FROM recurring_definitions WHERE owner = ? AND schedule_key = ?",
        (owner, key),
    ).fetchone()
    if current is not None:
        if tuple(current)[1:5] != fields or (explicit_project and current["project_prefix"] != project):
            raise ValueError("This owner already uses that recurrence key with different settings.")
        return current["id"], False
    if first < utc(as_of):
        raise ValueError("Choose a first slot at or after the current UTC time.")
    if authored:
        fields = (task_title(title), *fields[1:])
    number = tasks_storage.insert_id(
        db, """
        INSERT INTO recurring_definitions (owner, schedule_key, title, step, cadence_hours, first_at, next_at, state, project_prefix)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?)
        """, (owner, key, *fields, fields[-1], project),
    )
    return number, True


def moved_slots(db, keys):
    params = tuple("next-run:" + key for key in keys)
    if not params:
        return {}
    marks = ", ".join("?" for _ in params)
    rows = db.execute(f"SELECT key, value FROM board_settings WHERE key IN ({marks})", params)
    return {row["key"].removeprefix("next-run:"): json.loads(row["value"]) for row in rows}


def moved_slot(db, key, moves=None):
    if moves is not None:
        return moves.get(key)
    row = db.execute("SELECT value FROM board_settings WHERE key = ?", ("next-run:" + key,)).fetchone()
    return json.loads(row["value"]) if row else None


def save_move(db, key, original, target, following):
    db.execute("""
        INSERT INTO board_settings (key, value) VALUES (?, ?)
        ON CONFLICT (key) DO UPDATE SET value = excluded.value
    """, ("next-run:" + key, json.dumps({"original": original, "target": target, "following": following})))


def clear_move(db, key):
    db.execute("DELETE FROM board_settings WHERE key = ?", ("next-run:" + key,))


def due_slots(row, as_of, move=None):
    start = utc(row["next_at"])
    spacing = timedelta(hours=row["cadence_hours"])
    total = (as_of - start) // spacing + 1 if start <= as_of else 0
    if total and move:
        total = 1 + max(0, (as_of - utc(move["following"])) // spacing + 1)
    return start, spacing, total


def record_due(db, definition, as_of, make_task=None, *, make_review=None):
    reference = f"R-{definition['id']}"
    move = moved_slot(db, reference)
    start, spacing, count = due_slots(definition, as_of, move)
    result = {"expected": count, "issued": 0, "unissued": 0}
    if not count:
        return result
    # Only the most recent due slot can still be done on time.
    latest = count - 1
    due = start
    for offset in range(count):
        deadline = utc(move["following"]) if move and offset == 0 else due + spacing
        ready = make_review(definition, utc_text(due)) if make_review is not None and offset == latest else None
        task_id = make_task(definition, utc_text(due)) if make_task is not None and offset == latest else None
        db.execute(
            """
            INSERT INTO recurring_occurrences (definition_id, due_at, deadline_at, task_id, issued_at)
            VALUES (?, ?, ?, ?, ?)
            """, (definition["id"], utc_text(due), utc_text(deadline), task_id,
                   utc_text(as_of) if task_id is not None else None),
        )
        if ready is not None:
            db.execute(
                "INSERT INTO recurring_review_runs (definition_id, due_at, ready_event_id) VALUES (?, ?, ?)",
                (definition["id"], utc_text(due), ready),
            )
        result["issued" if task_id is not None or ready is not None else "unissued"] += 1
        due = deadline
    if move:
        clear_move(db, reference)
    db.execute("UPDATE recurring_definitions SET next_at = ? WHERE id = ?",
               (utc_text(due), definition["id"]))
    return result


def edit(db, args, as_of, *, attach_review=None, receipt_reference=None):
    if args.command == "recurring-add":
        project = getattr(args, "project", None)
        number, created = create_definition(
            db, args.dri, args.key, args.title, args.step, args.cadence_hours, args.next_at, as_of, authored=True,
            project=projects.require(db, project) if project is not None else None,
            explicit_project=getattr(args, "explicit_project", project is not None),
        )
        if created:
            enable_reviews(db, number)
            audit.record(db, scope="private", actor=args.dri, operation="recurring-add",
                         record_type="recurrence", record_id=f"R-{number}", at=as_of)
            if attach_review is not None and review_ticket(db, number) is not None:
                attach_review(owned(db, number, args.dri))
        result = "Recurrence created" if created else "Existing recurrence"
        receipt = f"R-{number} · {result} · {args.title}"
        series = review_ticket(db, number)
        if series is not None and series["task_id"] is not None:
            args.recurring_ticket = projects.for_task(db, series["task_id"])
            receipt += f" · {args.recurring_ticket}"
        return receipt
    row = owned(db, args.id, args.by)
    now = utc(as_of)
    state = row["state"]
    change = args.command.removeprefix("recurring-")
    reference = f"R-{row['id']}"
    receipt_reference = receipt_reference or reference
    if change == "move":
        target = utc(args.next_at)
        if state != "active" or target <= now or utc(row["next_at"]) <= now:
            raise ValueError("Move an active future slot to a future UTC time.")
        move = moved_slot(db, reference)
        original = move["original"] if move else row["next_at"]
        first = utc(original)
        hours = row["cadence_hours"]
        checked_slot(target, hours)
        spacing = timedelta(hours=hours)
        following = first + max(1, (target - first) // spacing + 1) * spacing
        save_move(db, reference, original, utc_text(target), utc_text(following))
        db.execute("UPDATE recurring_definitions SET next_at = ? WHERE id = ?", (utc_text(target), row["id"]))
        audit.record(db, scope="private", actor=args.by, operation=args.command,
                     record_type="recurrence", record_id=reference, at=as_of)
        return f"{receipt_reference} · Next run {utc_text(target)} · Following {utc_text(following)}"
    if change == "resume":
        if state != "paused":
            raise ValueError("Resume a paused definition.")
        if tasks_storage.has_table(db, "review_clock_handoffs") and db.execute(
            "SELECT 1 FROM review_clock_handoffs WHERE definition_id = ?", (row["id"],),
        ).fetchone() is not None:
            raise ValueError("This review clock was handed off to a native schedule.")
        next_at = utc(args.next_at)
        if next_at < now:
            raise ValueError("Choose a resumed slot at or after the current UTC time.")
        previous = db.execute(
            "SELECT MAX(due_at) FROM recurring_occurrences WHERE definition_id = ?", (row["id"],),
        ).fetchone()[0]
        if previous is not None and utc(previous) >= next_at:
            raise ValueError("Choose a resumed slot after the last recorded occurrence.")
        hours = getattr(args, "cadence_hours", None)
        if hours is None:
            hours = row["cadence_hours"]
        checked_slot(next_at, hours)
        db.execute("UPDATE recurring_definitions SET state = 'active', next_at = ?, cadence_hours = ? WHERE id = ?",
                   (utc_text(next_at), hours, row["id"]))
        audit.record(db, scope="private", actor=args.by, operation=args.command,
                     record_type="recurrence", record_id=reference, at=as_of)
        return f"{receipt_reference} · Active"
    target = "paused" if change == "pause" else "canceled"
    if state == target:
        return f"{receipt_reference} · {target.capitalize()}"
    if state == "canceled":
        raise ValueError("A canceled definition cannot be restarted.")
    if state == "active":
        record_due(db, row, now)
        clear_move(db, reference)
    db.execute("UPDATE recurring_definitions SET state = ? WHERE id = ?", (target, row["id"]))
    audit.record(db, scope="private", actor=args.by, operation=args.command,
                 record_type="recurrence", record_id=reference, at=as_of)
    return f"{receipt_reference} · {target.capitalize()}"


def tick(db, as_of, make_task, *, recorded_at, make_review=None, project=None, actor=None, touched=None):
    now = utc(as_of)
    totals = {"expected": 0, "issued": 0, "unissued": 0}
    local_project = ("(SELECT project FROM local_dris WHERE actor = definition.owner)"
                     if tasks_storage.has_table(db, "local_dris") else "NULL")
    default_project = projects.default_project(db) if tasks_storage.has_table(db, "board_settings") else projects.DEFAULT
    bound_project = f"""COALESCE(
        (SELECT project FROM project_maintenance WHERE definition_id = definition.id),
        definition.project_prefix, {local_project}, ?
    )"""
    args = [utc_text(now)]
    scope = ""
    if tasks_storage.has_table(db, "board_settings"):
        scope = f"AND {projects.active_sql(bound_project)}"
        args.append(default_project)
    if project is not None:
        scope += f" AND {bound_project} = ?"
        args.extend((default_project, project))
    due = db.execute(
        f"""SELECT definition.*, EXISTS (
                SELECT 1 FROM project_maintenance WHERE definition_id = definition.id
            ) AS managed_maintenance
            FROM recurring_definitions AS definition
            WHERE state = 'active' AND next_at <= ? {scope} ORDER BY id""", args,
    ).fetchall()
    for definition in due:
        if touched is not None:
            touched.append(definition)
        if make_review is not None and definition["managed_maintenance"]:
            enable_reviews(db, definition["id"])
        reusable = make_review is not None and review_ticket(db, definition["id"]) is not None
        for field, amount in record_due(db, definition, now, None if reusable else make_task,
                                        make_review=make_review if reusable else None).items():
            totals[field] += amount
        audit.record(db, scope="private" if actor is not None else "operator", actor=actor, operation="recurring-tick",
                     record_type="recurrence", record_id=f"R-{definition['id']}", at=recorded_at)
    return {"as_of": utc_text(now), **totals}


def history_sql(db):
    if not tasks_storage.has_table(db, "recurring_review_runs"):
        return """SELECT occurrence.*, NULL AS ready_event_id, NULL AS next_ready_event_id,
                         CAST(NULL AS BIGINT) AS completed_event_id, NULL AS reviewed_at, NULL AS outcome,
                         NULL AS outcome_context, CAST(NULL AS BIGINT) AS retired_event_id, NULL AS retired_at,
                         NULL AS retirement_at
                  FROM recurring_occurrences AS occurrence"""
    retirement = tasks_storage.has_table(db, "recurring_review_retirements")
    retirement_join = """
        LEFT JOIN recurring_review_retirements AS retired ON retired.definition_id = occurrence.definition_id
        LEFT JOIN events AS retirement_event ON retirement_event.id = retired.event_id
    """ if retirement else ""
    retired = ("""CASE WHEN retired.due_at = run.due_at THEN retired.event_id END AS retired_event_id,
                  CASE WHEN retired.due_at = run.due_at THEN retirement_event.at END AS retired_at,
                  retirement_event.at AS retirement_at""" if retirement
               else "CAST(NULL AS BIGINT) AS retired_event_id, NULL AS retired_at, NULL AS retirement_at")
    return f"""
        SELECT occurrence.definition_id, occurrence.due_at, occurrence.deadline_at,
               COALESCE(ready.task_id, occurrence.task_id) AS task_id,
               COALESCE(ready.at, occurrence.issued_at) AS issued_at,
               run.ready_event_id, run.completed_event_id,
               (SELECT next_run.ready_event_id FROM recurring_review_runs AS next_run
                WHERE next_run.definition_id = run.definition_id AND next_run.due_at > run.due_at
                ORDER BY next_run.due_at LIMIT 1) AS next_ready_event_id,
               reviewed.at AS reviewed_at, reviewed.note AS outcome, reviewed.context AS outcome_context,
               {retired}
        FROM recurring_occurrences AS occurrence
        LEFT JOIN recurring_review_runs AS run ON run.definition_id = occurrence.definition_id
                                             AND run.due_at = occurrence.due_at
        LEFT JOIN events AS ready ON ready.id = run.ready_event_id
        LEFT JOIN events AS reviewed ON reviewed.id = run.completed_event_id
        {retirement_join}
    """


def review_fields(db, row, viewer, project, task_scope):
    empty = {"reusable_ticket": None, "last_reviewed_at": None, "can_complete_review": False}
    if not tasks_storage.has_table(db, "recurring_review_tickets"):
        return empty
    visibility, bindings = task_scope
    retired_join = ("LEFT JOIN recurring_review_retirements AS retired ON retired.definition_id = series.definition_id"
                    if tasks_storage.has_table(db, "recurring_review_retirements") else "")
    anchor = "COALESCE(series.task_id, retired.task_id)" if retired_join else "series.task_id"
    task = db.execute(
        f"""SELECT ticket.id, ticket.project_prefix, ticket.project_number, ticket.dri,
                   events.id AS event_id, events.action AS current_action, events.state, events.context,
                   series.task_id IS NULL AS retired
            FROM recurring_review_tickets AS series
            {retired_join}
            JOIN tasks AS ticket ON ticket.id = {anchor}
            JOIN events ON events.id = (SELECT MAX(id) FROM events WHERE task_id = ticket.id
                                       AND action NOT IN ('source-event', 'log'))
            WHERE series.definition_id = ? AND ({visibility})""", (row["id"], *bindings),
    ).fetchone()
    if task is None:
        return empty
    reference = {"id": task["id"], "key": projects.row_reference(task)}
    last_reviewed = last_review_at(db, row["id"])
    if task["retired"]:
        return {**empty, "former_ticket": reference, "last_reviewed_at": last_reviewed}
    run = None
    if viewer == row["owner"] == task["dri"] and task["project_prefix"] == project:
        run = active_review(db, row["id"])
    can_complete = completable_review(run, task)
    return {
        "reusable_ticket": reference,
        "last_reviewed_at": last_reviewed,
        "can_complete_review": can_complete,
        **({"review_ready_event_id": run["ready_event_id"]} if can_complete else {}),
    }


def series_ticket_reference(db, number, project, task_scope):
    if project is None or not tasks_storage.has_table(db, "recurring_series_tickets"):
        return None
    visibility, bindings = task_scope
    ticket = db.execute(
        f"""SELECT ticket.id, ticket.project_prefix, ticket.project_number
            FROM recurring_series_tickets AS series JOIN tasks AS ticket ON ticket.id = series.task_id
            WHERE series.definition_id = ? AND ticket.project_prefix = ? AND ({visibility})
              AND NOT EXISTS (
                  SELECT 1 FROM recurring_review_tickets AS reusable
                  WHERE reusable.task_id = ticket.id AND reusable.definition_id <> series.definition_id
              )""", (number, project, *bindings),
    ).fetchone()
    return projects.row_reference(ticket) if ticket is not None else None


def report(db, number, owner, as_of, *, task_scope=("1 = 1", ()), viewer=None, project=None,
           include_completion_actor=False):
    row = owned(db, number, owner)
    now = utc(as_of)
    cutoff = utc_text(now)
    counts = {"expected": 0, "completed": 0, "completed_on_time": 0, "completed_late": 0, "missed": 0, "pending": 0}
    recent = []
    visibility, bindings = task_scope
    completion_actor = (
        ", CASE WHEN completion.task_id = o.task_id THEN completion.actor END AS completion_actor"
        if include_completion_actor else ""
    )
    for occurrence in db.execute(
        f"""
        SELECT o.due_at, o.deadline_at, CASE WHEN o.issued_at <= ? THEN o.task_id END AS task_id,
               completion.at AS completed_at, o.retired_at, o.retirement_at {completion_actor}
        FROM ({history_sql(db)}) AS o
        LEFT JOIN tasks AS ticket ON ticket.id = o.task_id
        LEFT JOIN events AS completion ON completion.at <= ? AND completion.id = CASE
            WHEN o.ready_event_id IS NOT NULL THEN o.completed_event_id
            ELSE (SELECT e.id FROM events AS e WHERE e.task_id = o.task_id AND e.action = 'done'
                  AND e.at >= o.issued_at ORDER BY e.at, e.id LIMIT 1)
        END
        WHERE o.definition_id = ? AND o.due_at <= ?
          AND (o.task_id IS NULL OR ({visibility}))
        ORDER BY o.due_at DESC
        """, (cutoff, cutoff, number, cutoff, *bindings),
    ):
        item = dict(occurrence)
        completed = item["completed_at"]
        retired = item.pop("retired_at")
        archived = item.pop("retirement_at")
        counts["expected"] += 1
        if completed is not None:
            counts["completed"] += 1
            on_time = completed < item["deadline_at"]
            counts["completed_on_time" if on_time else "completed_late"] += 1
            state = "completed_on_time" if on_time else "completed_late"
        elif retired is not None and cutoff >= retired:
            counts["canceled"] = counts.get("canceled", 0) + 1
            state = "canceled"
        else:
            state = "missed" if cutoff >= item["deadline_at"] or (archived is not None and cutoff >= archived) else "pending"
        counts["missed"] += state in ("missed", "completed_late")
        counts["pending"] += state == "pending"
        if len(recent) < HISTORY_LIMIT:
            if item["task_id"] is not None:
                reference = projects.for_task(db, item["task_id"])
                if not reference.startswith(f"{projects.DEFAULT}-"):
                    item["task_key"] = reference
            recent.append({**item, "status": state})
    unmaterialized = due_slots(row, now, moved_slot(db, f"R-{number}"))[2] if row["state"] == "active" else 0
    if unmaterialized:
        counts["expected"] += unmaterialized
        counts["missed"] += unmaterialized - 1
        counts["pending"] += 1
    review = review_fields(db, row, viewer, project, task_scope)
    if "former_ticket" not in review:
        if reference := series_ticket_reference(db, number, project, task_scope):
            review["ticket"] = reference
        elif ticket := review["reusable_ticket"]:
            review["ticket"] = ticket["key"]
    return {
        "id": f"R-{number}", "title": row["title"], "key": row["schedule_key"],
        "step": row["step"], "first_at": row["first_at"],
        "owner": row["owner"], "state": row["state"], "cadence_hours": row["cadence_hours"],
        **({"project": row["project_prefix"]} if "project_prefix" in row.keys() and row["project_prefix"] is not None else {}),
        "next_at": row["next_at"] if row["state"] == "active" else None,
        "as_of": cutoff, **counts, "unmaterialized": unmaterialized, "recent_occurrences": recent,
        **review,
    }
