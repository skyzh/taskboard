"""Organize maintained ticket briefs and reconcile explicit, source-backed changes."""

import tasks_storage
from argparse import Namespace

import tasks_activity_deletions as activity_deletions
import tasks_core as ledger
import tasks_goal_cadence as goal_cadence
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_recurring as recurring
import tasks_workflow_settings as workflow_settings
from tasks_storage import table_columns
import watches


DECISION_TAG = "decision-record"
SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS knowledge_areas (
        project TEXT NOT NULL REFERENCES projects (prefix),
        path TEXT NOT NULL,
        index_id BIGINT NOT NULL UNIQUE REFERENCES tasks (id),
        PRIMARY KEY (project, path)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS knowledge_entries (
        task_id BIGINT PRIMARY KEY REFERENCES tasks (id),
        project TEXT NOT NULL,
        path TEXT NOT NULL,
        FOREIGN KEY (project, path) REFERENCES knowledge_areas (project, path)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS knowledge_stages (
        entry_id BIGINT NOT NULL REFERENCES tasks (id),
        source_id BIGINT NOT NULL REFERENCES tasks (id),
        base_brief TEXT NOT NULL,
        proposed_brief TEXT,
        source_event_id BIGINT REFERENCES events (id),
        staged_at TEXT NOT NULL,
        staged_event_id BIGINT REFERENCES events (id),
        applied_event_id BIGINT REFERENCES events (id),
        conflict TEXT,
        PRIMARY KEY (entry_id, source_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS knowledge_recurring_stages (
        entry_id BIGINT NOT NULL REFERENCES tasks (id),
        source_id BIGINT NOT NULL REFERENCES tasks (id),
        review_event_id BIGINT NOT NULL REFERENCES events (id),
        base_brief TEXT NOT NULL,
        proposed_brief TEXT NOT NULL,
        source_event_id BIGINT NOT NULL REFERENCES events (id),
        staged_at TEXT NOT NULL,
        staged_event_id BIGINT REFERENCES events (id),
        applied_event_id BIGINT REFERENCES events (id),
        conflict TEXT,
        PRIMARY KEY (entry_id, source_id, review_event_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS knowledge_maintenance_assignments (
        task_id BIGINT PRIMARY KEY REFERENCES tasks (id),
        dri TEXT NOT NULL REFERENCES board_principals (ledger_key)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS knowledge_archive_state (
        task_id BIGINT PRIMARY KEY REFERENCES tasks (id),
        archived INTEGER NOT NULL CHECK (archived IN (0, 1)),
        event_id BIGINT NOT NULL REFERENCES events (id),
        previous_event_id BIGINT REFERENCES events (id)
    )
    """,
)


def ensure_schema(db):
    for statement in SCHEMA:
        db.execute(statement)
    columns = table_columns(db, "knowledge_stages")
    if "staged_event_id" not in columns:
        db.execute("ALTER TABLE knowledge_stages ADD COLUMN staged_event_id BIGINT REFERENCES events (id)")
    if "review_event_id" not in columns:
        db.execute("ALTER TABLE knowledge_stages ADD COLUMN review_event_id BIGINT REFERENCES events (id)")


STAGE_FIELDS = """entry_id, source_id, base_brief, proposed_brief, source_event_id, staged_at,
                  staged_event_id, applied_event_id, conflict"""
RECURRING_REVIEW = f"""source_event.action = 'park'
    AND CAST({tasks_storage.json_value('source_event.context', 'recurring_review_completed')} AS TEXT) IN ('1', 'true')"""
GOAL_REVIEW = f"""source_event.action = 'log' AND (
    substr({tasks_storage.json_value('source_event.context', 'goal_occurrence')}, 1, 7) = 'review:'
    OR (substr({tasks_storage.json_value('source_event.context', 'goal_run.key')}, 1, 7) = 'review:'
        AND {tasks_storage.json_value('source_event.context', 'goal_run.action')} = 'review'
        AND {tasks_storage.json_value('source_event.context', 'goal_run.stage')} = 'complete')
)"""
REVIEW_MARKER = f"({RECURRING_REVIEW}) OR ({GOAL_REVIEW})"
# A stage saved before exact Review support can already reference its completion.
REVIEW_EVENT = f"COALESCE(stage.review_event_id, CASE WHEN {REVIEW_MARKER} THEN stage.source_event_id END)"
APPLIED_STAGE = "knowledge_stage_application"
SOURCE_REOPENED = f"""EXISTS (SELECT 1 FROM events AS later WHERE later.task_id = stage.source_id
    AND later.id > stage.source_event_id
    AND {tasks_storage.json_value('later.context', 'ownership_action')} = 'reopen')"""
ACKNOWLEDGMENT = "knowledge_stage_acknowledgment"
WITHDRAWAL = "knowledge_stage_withdrawal"

NON_STAGE_ACTIVITY_SQL = " AND ".join(
    f"{tasks_storage.json_kind('events.context', field)} IS NULL"
    for field in ("knowledge_stage", APPLIED_STAGE, ACKNOWLEDGMENT, WITHDRAWAL, "knowledge_source_event")
)
ACKNOWLEDGED = f"CASE WHEN resolution.action = 'log' THEN {tasks_storage.json_kind('resolution.context', ACKNOWLEDGMENT)} = 'object' ELSE FALSE END"


def stage_rows(db):
    """Read both stage identities, including snapshots from before recurring staging."""
    legacy = f"SELECT {STAGE_FIELDS}, NULL AS review_event_id, FALSE AS recurring_stage FROM knowledge_stages"
    if not watches.has_table(db, "knowledge_recurring_stages"):
        return legacy
    return f"""
        SELECT {STAGE_FIELDS}, review_event_id, FALSE AS recurring_stage FROM knowledge_stages
        UNION ALL
        SELECT {STAGE_FIELDS}, review_event_id, TRUE AS recurring_stage FROM knowledge_recurring_stages
    """


def public_stage_activity_sql(db):
    return stage_activity_scope(db)[0]


def stage_activity_scope(db, principal=None):
    """A stage Activity item is visible only when both records are visible."""
    if principal is None:
        source_scope = "NOT EXISTS (SELECT 1 FROM project_ring1 WHERE project = source.project_prefix)"
        entry_scope = "NOT EXISTS (SELECT 1 FROM project_ring1 WHERE project = entry.project_prefix)"
        source_args = entry_args = ()
    else:
        source_scope, source_args = ring1.visibility(db, "source.project_prefix", principal)
        entry_scope, entry_args = ring1.visibility(db, "entry.project_prefix", principal)
    return f"""({NON_STAGE_ACTIVITY_SQL} OR EXISTS (
        SELECT 1 FROM ({stage_rows(db)}) AS stage
        JOIN tasks AS source ON source.id = stage.source_id
        JOIN tasks AS entry ON entry.id = stage.entry_id
        WHERE (stage.staged_event_id = events.id OR stage.applied_event_id = events.id)
          AND {source_scope} AND {entry_scope}
    ) OR EXISTS (
        SELECT 1 FROM events AS staged
        JOIN tasks AS source ON source.id = staged.task_id
        WHERE staged.id = CAST({tasks_storage.json_value('events.context', f'{WITHDRAWAL}.staged_event_id')} AS BIGINT)
          AND {source_scope}
    ) OR (
        {tasks_storage.json_kind('events.context', 'knowledge_stage')} IS NOT NULL AND EXISTS (
            SELECT 1 FROM tasks AS entry WHERE {entry_scope} AND (
                entry.id = CAST({tasks_storage.json_value('events.context', 'knowledge_stage_entry_id')} AS BIGINT)
                OR ({tasks_storage.json_kind('events.context', 'knowledge_stage_entry_id')} IS NULL AND (
                    events.note = 'Staged work for Knowledge entry ' || entry.project_prefix || '-' ||
                                  COALESCE(entry.project_number, entry.id) || '.'
                    OR EXISTS (
                        SELECT 1 FROM task_project_aliases AS alias WHERE alias.task_id = entry.id
                          AND events.note = 'Staged work for Knowledge entry ' || alias.project_prefix || '-' ||
                                            alias.project_number || '.'
                    )
                ))
            )
        )
    ))""", (*source_args, *entry_args, *source_args, *entry_args)


def exact_stage(db, entry, staged_event):
    return db.execute(f"""
        SELECT stage.*, source.id, source.project_prefix, source.project_number,
               {REVIEW_EVENT} AS exact_review, resolution.context AS resolution_context,
               {SOURCE_REOPENED} AS source_reopened,
               source_event.id AS exact_source_event
        FROM ({stage_rows(db)}) AS stage
        JOIN tasks AS source ON source.id = stage.source_id
        JOIN events AS staged ON staged.id = stage.staged_event_id AND staged.task_id = stage.source_id
        LEFT JOIN events AS source_event ON source_event.id = stage.source_event_id AND source_event.task_id = stage.source_id
        LEFT JOIN events AS resolution ON resolution.id = stage.applied_event_id
        WHERE stage.entry_id = ? AND stage.staged_event_id = ?
    """, (entry, staged_event)).fetchone()


CONTENT_EVENT = f"(action = 'add' OR (action = 'log' AND {tasks_storage.json_value('context', 'audit.action')} = 'edit-task-details'))"


def entry_revision(db, entry):
    # State events omit content edits. Using their Activity IDs also detects a
    # brief that changed and then returned to the same text.
    revision = db.execute(f"""
        SELECT id FROM events WHERE task_id = ? AND {CONTENT_EVENT}
        ORDER BY id DESC LIMIT 1
    """, (entry["id"],)).fetchone()
    return revision[0] if revision is not None else entry["event_id"]


def can_reconcile_stage(db, entry, actor):
    return ledger.may_tag(db, entry, actor) or db.execute(
        "SELECT 1 FROM knowledge_maintenance_assignments WHERE task_id = ? AND dri = ?",
        (entry["id"], actor),
    ).fetchone() is not None


def archive_states(db, numbers):
    numbers = tuple(numbers)
    if not numbers or not watches.has_table(db, "knowledge_archive_state"):
        return {}
    marks = ", ".join("?" for _ in numbers)
    return {row["task_id"]: row for row in db.execute(
        f"SELECT * FROM knowledge_archive_state WHERE task_id IN ({marks})", numbers,
    )}


def is_archived(db, number):
    state = archive_states(db, (number,)).get(number)
    return state is not None and bool(state["archived"])


def active_sql(db, task_id):
    if not watches.has_table(db, "knowledge_archive_state"):
        return "TRUE"
    return f"""NOT EXISTS (SELECT 1 FROM knowledge_archive_state AS archive
                           WHERE archive.task_id = {task_id} AND archive.archived = 1)"""


def require_unarchived(db, number):
    if is_archived(db, number):
        raise ValueError("This Knowledge entry is archived. Unarchive it before editing.")


def set_archived(db, entry, actor, archived, expected_revision):
    if not can_reconcile_stage(db, entry, actor):
        raise PermissionError("Only the Knowledge entry owner, assigned maintainer, or project manager can archive it.")
    number = entry["id"]
    current = archive_states(db, (number,)).get(number)
    revision = current["event_id"] if current else 0
    prior = bool(current["archived"]) if current else False
    note = "Knowledge entry archived." if archived else "Knowledge entry unarchived."
    replay = prior == archived and (expected_revision == revision
                                    or (current and expected_revision == (current["previous_event_id"] or 0)))
    if not replay:
        if revision != expected_revision:
            raise ValueError("The archive state changed. Read the current Knowledge entry before trying again.")
        revision = ledger.record(db, number, "log", actor, entry["state"], note, None, [],
                                {"audit": {"action": "knowledge-archive", "archived": archived}})
        db.execute("""
            INSERT INTO knowledge_archive_state (task_id, archived, event_id, previous_event_id)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (task_id) DO UPDATE SET archived = excluded.archived, event_id = excluded.event_id,
                previous_event_id = excluded.previous_event_id
        """, (number, int(archived), revision, expected_revision or None))
        ledger.bump_revision(db, projects.row_project(entry))
    return {"id": projects.row_reference(entry), "archived": archived, "archive_revision": revision,
            "receipt": note if revision else "Knowledge entry is already active."}


def stage_withdrawal(db, entry, staged_event):
    return db.execute(f"""
        SELECT withdrawal.id, withdrawal.context, staged.task_id AS source_id
        FROM events AS withdrawal JOIN events AS staged ON staged.id = ?
        WHERE withdrawal.task_id = ? AND withdrawal.action = 'log'
          AND CAST({tasks_storage.json_value('withdrawal.context', f'{WITHDRAWAL}.staged_event_id')} AS TEXT) = ?
    """, (staged_event, entry, str(staged_event))).fetchone()


def withdraw_stage(db, entry, stage, previous, actor, staged_event, reviewed_revision, base):
    if not can_reconcile_stage(db, entry, actor):
        raise PermissionError("Only a current Knowledge maintainer or authorized entry owner can withdraw this proposal.")
    review = {"staged_event_id": staged_event, "entry_revision": reviewed_revision}
    note = "Knowledge proposal withdrawn."
    if previous is not None:
        if ledger.event_context(previous).get(WITHDRAWAL) != review:
            raise ValueError("This stage has already been withdrawn. Read its Activity receipt.")
        return {"receipt": note, **review, "event_id": previous["id"]}
    require_unarchived(db, entry["id"])
    if stage["applied_event_id"] is not None:
        raise ValueError("This stage has already been resolved. Read its current receipt.")
    if reviewed_revision != entry_revision(db, entry):
        raise ValueError("The Knowledge entry changed after review. Read the current proposal and brief.")
    table, identity, values = stage_storage(stage)
    db.execute(f"DELETE FROM {table} WHERE {identity} AND staged_event_id = ?", (*values, staged_event))
    evidence = [("Staged Knowledge proposal", f"{base}/#event-{staged_event}-log")]
    if stage["exact_source_event"] is not None:
        evidence.append(("Proposal evidence", f"{base}/#event-{stage['exact_source_event']}-log"))
    event = ledger.record(db, entry["id"], "log", actor, entry["state"], note, None, evidence,
                          {WITHDRAWAL: review})
    for project in {projects.row_project(entry), projects.row_project(stage)}:
        ledger.bump_revision(db, project)
    return {"receipt": note, **review, "event_id": event}


def stage_review(db, entry, stage, actor, *, writer=False, shared_read=False):
    maintainer = actor is not None and can_reconcile_stage(db, entry, actor)
    if not (writer or maintainer or shared_read):
        raise PermissionError("You need project write access or maintenance permission to review the proposal.")
    resolution = stage["applied_event_id"]
    acknowledgment = stage_acknowledgment(stage)
    entry_project, source_project = projects.row_project(entry), projects.row_project(stage)
    archived = (is_archived(db, entry["id"]) or projects.archived_at(db, entry_project) is not None
                or (source_project != entry_project and projects.archived_at(db, source_project) is not None))
    return {
        "entry": projects.row_reference(entry),
        "source": projects.row_reference(stage),
        "staged_event_id": stage["staged_event_id"],
        "source_event_id": stage["source_event_id"],
        "review_event_id": stage["exact_review"],
        "entry_revision": entry_revision(db, entry),
        "current_brief": entry["brief"],
        "base_brief": stage["base_brief"],
        "proposed_brief": stage["proposed_brief"],
        "conflict": stage["conflict"],
        "applied_event_id": resolution if acknowledgment is None else None,
        "acknowledged_event_id": resolution if acknowledgment is not None else None,
        "can_withdraw": maintainer and not archived and resolution is None,
        "can_acknowledge": actor is not None and not archived and ledger.may_tag(db, entry, actor)
        and resolution is None and stage["proposed_brief"] is not None,
        "can_reconcile": (writer or maintainer) and not archived and resolution is None
        and stage["proposed_brief"] is not None and stage["exact_source_event"] is not None
        and not stage_settlement_error(db, stage, allow_active_source=True) and not stage_conflict(entry, stage),
    }


def stage_settlement_error(db, stage, *, allow_active_source=False):
    review = stage["exact_review"]
    if activity_deletions.deleted_ids(db, (stage["source_event_id"], review)):
        return "The exact source Activity is no longer available."
    if review is not None:
        if not valid_review(db, stage, stage["source_id"], review, stage["source_event_id"]):
            return "The exact Review or its evidence is no longer current."
    else:
        if (stage["proposed_brief"] is None or stage["exact_source_event"] is None
                or ledger.has_live_ticket_recurrence(db, stage["source_id"])):
            return "Awaiting a settled source and proposed brief."
        state = ledger.get_task(db, stage["source_id"])["display_state"]
        if state == "closed" or (state != "done" and not allow_active_source):
            return "Awaiting a settled source and proposed brief."
    return None


def stage_conflict(entry, stage):
    if stage["exact_review"] is None and stage["source_reopened"]:
        return "The source reopened after this evidence. Stage its current conclusion."
    if stage["proposed_brief"] != entry["brief"] and stage["base_brief"] != entry["brief"]:
        return "The current brief changed after staging."
    return None


def reconcile_stage(db, entry, stage, actor, reviewed_revision, base, *, writer=False):
    if not (writer or can_reconcile_stage(db, entry, actor)):
        raise PermissionError("You need project write access or maintenance permission to apply the proposal.")
    require_unarchived(db, entry["id"])
    staged_event = stage["staged_event_id"]
    review = {"staged_event_id": staged_event, "entry_revision": reviewed_revision}
    if stage["applied_event_id"] is not None:
        context = stage["resolution_context"]
        if not context or ledger.event_context({"context": context}).get(APPLIED_STAGE) != review:
            raise ValueError("This stage has already been resolved. Read its current receipt.")
        event = stage["applied_event_id"]
    else:
        if reviewed_revision != entry_revision(db, entry):
            raise ValueError("The Knowledge entry changed after review. Read the current proposal and brief.")
        if stage["proposed_brief"] is None or stage["exact_source_event"] is None:
            raise ValueError("Choose a staged proposal with exact source evidence.")
        error = stage_settlement_error(db, stage, allow_active_source=True) or stage_conflict(entry, stage)
        if error:
            raise ValueError(error)
        event = apply_stage(db, entry, stage, actor, base, writer=writer, exact_review=review)
    return {
        "receipt": "Settled knowledge change applied.",
        **review,
        "event_id": event,
        "source_event_id": stage["source_event_id"],
        "review_event_id": stage["exact_review"],
    }


def stage_acknowledgment(stage):
    if stage["resolution_context"] is not None:
        return ledger.event_context({"context": stage["resolution_context"]}).get(ACKNOWLEDGMENT)
    return None


def acknowledge_stage(db, entry, stage, actor, reviewed_revision, note, base):
    if not ledger.may_tag(db, entry, actor):
        raise PermissionError("Only the Knowledge entry owner or project manager can acknowledge a proposal.")
    require_unarchived(db, entry["id"])
    staged_event = stage["staged_event_id"]
    receipt = {"receipt": "Knowledge proposal acknowledged as already covered.",
               "staged_event_id": staged_event, "entry_revision": reviewed_revision}
    if stage["applied_event_id"] is not None:
        previous = stage_acknowledgment(stage)
        if previous == {"staged_event_id": staged_event, "entry_revision": reviewed_revision}:
            return {**receipt, "event_id": stage["applied_event_id"]}
        raise ValueError("This stage has already been resolved. Read its current receipt.")
    if reviewed_revision != entry_revision(db, entry):
        raise ValueError("The Knowledge entry changed after review. Read the current proposal and brief.")
    source_event = stage["source_event_id"]
    review_event = stage["exact_review"]
    if stage["proposed_brief"] is None or source_event is None or db.execute(
        "SELECT 1 FROM events WHERE id = ? AND task_id = ?", (source_event, stage["source_id"]),
    ).fetchone() is None:
        raise ValueError("Choose a staged proposal with exact source evidence.")
    if review_event is not None and not valid_review(db, stage, stage["source_id"], review_event, source_event):
        raise ValueError("The exact Review or its evidence is no longer current.")

    evidence = [("Staged Knowledge source", f"{base}/#event-{source_event}-log")]
    context = {ACKNOWLEDGMENT: {"staged_event_id": staged_event, "entry_revision": reviewed_revision},
               "knowledge_source_event": source_event}
    if review_event is not None:
        context["knowledge_review_event"] = review_event
        if review_event != source_event:
            evidence.append(("Review completion", f"{base}/#event-{review_event}-log"))
    if note is not None:
        context["activity_details"] = note
    event = ledger.record(db, entry["id"], "log", actor, entry["state"], receipt["receipt"], None, evidence, context)
    # Preserve the existing terminal fence so a predecessor's sweep also skips
    # this resolution. The Activity marker distinguishes it from applying text.
    table = "knowledge_recurring_stages" if stage["recurring_stage"] else "knowledge_stages"
    db.execute(f"UPDATE {table} SET applied_event_id = ?, conflict = NULL WHERE entry_id = ? AND staged_event_id = ?",
               (event, entry["id"], staged_event))
    ledger.bump_revision(db, projects.row_project(entry))
    return {**receipt, "event_id": event}


def migrate_records(db):
    """Recognize published legacy notes without rewriting their history or links."""
    current = ledger.current_tasks_sql(db, include_knowledge=True)
    db.execute(
        f"""
        WITH current AS ({current})
        UPDATE tasks SET record_kind = 'knowledge'
        WHERE id IN (
            SELECT current.id FROM current JOIN task_tags ON task_tags.task_id = current.id
            WHERE current.record_kind = 'work' AND current.display_state = 'done' AND task_tags.tag = ?
        )
        """, (DECISION_TAG,),
    )


def create(db, actor, project, title, brief, *, area=None, force_text=False):
    ledger.check_text_length("brief", brief, force_text=force_text,
                             recommendation=workflow_settings.writing_recommendation(db, project, knowledge=True))
    if area is not None:
        area = area_path(area)
        choices = directory(db, project=project, principal=actor, path=area)
        if not choices or not choices[0]["available"]:
            raise ValueError("Choose an available area in this project.")
    args = Namespace(
        project=project, title=ledger.task_title(title), brief=brief, by=actor, dri="",
        step="Knowledge entry created.",
    )
    # Keep the legacy completed-tagged representation readable after rollback.
    number = ledger.create_task_record(db, args, [], state="done", context={"record_kind": "knowledge"})
    db.execute("UPDATE tasks SET record_kind = 'knowledge' WHERE id = ?", (number,))
    db.execute("INSERT INTO task_tags (task_id, tag) VALUES (?, ?)", (number, DECISION_TAG))
    ledger.bump_revision(db, project)
    ticket = projects.for_task(db, number)
    result = {"id": ticket, "record_kind": "knowledge", "receipt": f"{ticket} · Knowledge entry created."}
    if area is None:
        result["placement_advisory"] = "This entry is unfiled. Use File in a Knowledge area to place it later."
    else:
        place(db, ledger.get_task(db, number), actor, area, writer=True)
        result["area"] = area
    return result


def is_maintained(db, task):
    state = task["display_state"] if "display_state" in task.keys() else task["state"]
    return ledger.is_knowledge(task) or (
        state == "done" and DECISION_TAG in ledger.task_tags(db, task["id"])
    )


def maintained(db, number):
    task = ledger.get_task(db, number)
    if not is_maintained(db, task):
        raise ValueError("Choose a completed ticket tagged decision-record.")
    return task


def maintenance_assignments(db, numbers):
    if not numbers:
        return {}
    marks = ", ".join("?" for _ in numbers)
    return {row["task_id"]: {"id": row["dri"], "name": row["name"]} for row in db.execute(
        f"""SELECT assignment.task_id, assignment.dri,
                   COALESCE(NULLIF(principal.name, ''), NULLIF(principal.username, ''), assignment.dri) AS name
            FROM knowledge_maintenance_assignments AS assignment
            JOIN board_principals AS principal ON principal.ledger_key = assignment.dri
            WHERE assignment.task_id IN ({marks})""", numbers,
    )}


def set_maintenance_dri(db, note, actor, dri):
    number = note["id"]
    require_unarchived(db, number)
    prior = maintenance_assignments(db, (number,)).get(number)
    previous = prior["id"] if prior else None
    change = {"previous_knowledge_dri": previous, "knowledge_dri": dri}
    result = {"id": projects.row_reference(note), **change}
    if previous == dri:
        return {**result, "maintenance_dri": prior, "receipt": "Knowledge DRI unchanged."}
    if dri is None:
        db.execute("DELETE FROM knowledge_maintenance_assignments WHERE task_id = ?", (number,))
    else:
        db.execute(
            """INSERT INTO knowledge_maintenance_assignments (task_id, dri) VALUES (?, ?)
               ON CONFLICT (task_id) DO UPDATE SET dri = excluded.dri""", (number, dri),
        )
    current = maintenance_assignments(db, (number,)).get(number)
    if current and prior:
        message = f"Changed Knowledge maintenance from {prior['name']} to {current['name']}."
        if previous != actor:
            result["assignment_advisory"] = (
                "This entry is maintained by someone else. Reassigning it changes its maintenance DRI."
            )
    elif current:
        message = f"Assigned Knowledge maintenance to {current['name']}."
    else:
        message = "Cleared the Knowledge DRI."
    ledger.record(db, number, "log", actor, note["state"], message, None, [], change)
    ledger.bump_revision(db, projects.row_project(note))
    return {**result, "maintenance_dri": current, "receipt": message}


def area_path(area):
    parts = [part.strip() for part in area.split("/")]
    if any(not part or part in (".", "..") or not part.isprintable() for part in parts):
        raise ValueError("Provide named areas separated by a slash, such as Storage performance/Latency.")
    return "/".join(parts)


def creator(db, number):
    creation = db.execute(
        "SELECT actor FROM events WHERE task_id = ? AND action = 'add' ORDER BY id LIMIT 1", (number,),
    ).fetchone()
    return creation["actor"] if creation else None


def placement_advisory(db, note, actor, assignment):
    owner = assignment["id"] if assignment else note["dri"]
    if not owner and ledger.is_knowledge(note):
        owner = creator(db, note["id"])
    if owner and owner != actor:
        return "Someone else owns this entry. Saving changes its Knowledge area."
    return None


def place(db, note, actor, area, *, index=False, writer=False):
    number = note["id"]
    if not (writer or ledger.may_tag(db, note, actor)):
        raise PermissionError("You need project write access to organize this entry.")
    require_unarchived(db, number)
    project, path = projects.row_project(note), area_path(area)
    existing = db.execute(
        "SELECT index_id FROM knowledge_areas WHERE project = ? AND path = ?", (project, path),
    ).fetchone()
    index_area = db.execute("SELECT path FROM knowledge_areas WHERE index_id = ?", (number,)).fetchone()
    if index_area and index_area["path"] != path:
        raise ValueError("This entry is the index of another area.")
    if index and existing and existing["index_id"] != number:
        previous = ledger.get_task(db, existing["index_id"])
        if projects.row_project(previous) == project and is_maintained(db, previous):
            raise ValueError("This area already has an index entry.")
        if not (writer or projects.manages(db, project, actor)):
            raise PermissionError("You need project write access to replace an inactive area index.")
        db.execute("UPDATE knowledge_areas SET index_id = ? WHERE project = ? AND path = ?", (number, project, path))
    if existing is None:
        if not index:
            raise ValueError("Create the area's index before placing other entries in it.")
        parent, separator, _ = path.rpartition("/")
        if separator and db.execute(
            "SELECT 1 FROM knowledge_areas WHERE project = ? AND path = ?", (project, parent),
        ).fetchone() is None:
            raise ValueError("Create the parent area's index first.")
        db.execute("INSERT INTO knowledge_areas VALUES (?, ?, ?)", (project, path, number))
    old = db.execute("SELECT project, path FROM knowledge_entries WHERE task_id = ?", (number,)).fetchone()
    assigned_index = index and (existing is None or existing["index_id"] != number)
    if not assigned_index and old is not None and (old["project"], old["path"]) == (project, path):
        return {"receipt": "Knowledge area unchanged.", "project": project, "area": path}
    db.execute(
        """INSERT INTO knowledge_entries VALUES (?, ?, ?)
           ON CONFLICT (task_id) DO UPDATE SET project = excluded.project, path = excluded.path""",
        (number, project, path),
    )
    purpose = "Set as index for" if assigned_index else "Placed in"
    ledger.record(db, number, "log", actor, note["state"], f"{purpose} Knowledge area {path}.", None, [])
    ledger.bump_revision(db, project)
    result = {"receipt": "Knowledge area saved.", "project": project, "area": path}
    assignment = maintenance_assignments(db, (number,)).get(number)
    if advisory := placement_advisory(db, note, actor, assignment):
        result["placement_advisory"] = advisory
    return result


def valid_review(db, source, source_id, review_event, source_event):
    event = db.execute("SELECT action, context FROM events WHERE id = ? AND task_id = ?",
                       (review_event, source_id)).fetchone()
    if event is None:
        return False
    project = projects.row_project(source)
    if event["action"] == "park":
        return recurring.valid_knowledge_review(db, source_id, project, review_event, source_event)
    if event["action"] != "log" or source_event != review_event:
        return False
    context = ledger.event_context(event)
    key = context.get("goal_occurrence")
    if isinstance(key, str):
        prefix = f"review:{projects.row_reference(source)}:"
        if not key.startswith(prefix) or key == prefix or db.execute(
            "SELECT 1 FROM task_goals WHERE task_id = ?", (source_id,),
        ).fetchone() is None:
            return False
        receipt = goal_cadence.occurrence_receipt(db, source_id, key)
        return receipt is not None and receipt["id"] == review_event

    run = context.get("goal_run")
    if not isinstance(run, dict) or (run.get("action"), run.get("stage")) != ("review", "complete"):
        return False
    key, goal = run.get("key"), run.get("goal_id")
    if not isinstance(key, str) or not key.startswith("review:") or not isinstance(goal, str):
        return False
    return db.execute(
        """SELECT 1 FROM goal_outcome_runs AS run
           JOIN goal_outcomes AS goal ON goal.goal_id = run.goal_id
           JOIN goal_outcome_schedules AS schedule
             ON schedule.goal_id = run.goal_id AND schedule.schedule_id = run.schedule_id
           WHERE goal.goal_id = ? AND goal.legacy_task_id = ? AND goal.project = ? AND run.key = ?
             AND run.action = 'review' AND schedule.legacy = 0
             AND run.due_at IS NOT NULL AND run.started_event_id IS NOT NULL AND run.missed_at IS NULL
             AND run.completed_at IS NOT NULL AND run.completed_event_id = ?""",
        (goal, source_id, project, key, review_event),
    ).fetchone() is not None


def stage(db, number, source_id, actor, brief, source_event, review_event=None, *, force_text=False):
    note = maintained(db, number)
    if number == source_id:
        raise ValueError("Link the separate work ticket that could change the Knowledge entry.")
    source = ledger.get_work_task(db, source_id)
    if not ledger.may_tag(db, source, actor):
        raise PermissionError("Only the source ticket owner or project manager can stage its work.")
    require_unarchived(db, number)
    require_unarchived(db, source_id)
    if review_event is not None and source_event is None:
        source_event = review_event
    if (brief is None) != (source_event is None):
        raise ValueError("Provide both the proposed brief and its exact source event, or stage the link alone.")
    if source_event is not None:
        proof = db.execute(
            f"""SELECT source_event.action, source_event.context, {GOAL_REVIEW} AS is_goal_review
                FROM events AS source_event WHERE id = ? AND task_id = ?""",
            (source_event, source_id),
        ).fetchone()
        if proof is None:
            raise ValueError("Choose an Activity event on the source ticket.")
        recurring_review = (proof["action"] == "park" and
                            ledger.event_context(proof).get("recurring_review_completed") is True)
        if review_event is None and (recurring_review or proof["is_goal_review"]):
            review_event = source_event
        if review_event is None and ledger.has_live_ticket_recurrence(db, source_id):
            raise ValueError("Choose the exact completed recurring Review Activity on the source ticket.")
        if review_event is not None and not valid_review(db, source, source_id, review_event, source_event):
            raise ValueError("Choose an exact recurring or scheduled Goal Review completion and its matching evidence.")
    legacy = db.execute(
        f"""SELECT stage.*, {REVIEW_EVENT} AS exact_review FROM knowledge_stages AS stage
            LEFT JOIN events AS source_event ON source_event.id = stage.source_event_id
            WHERE stage.entry_id = ? AND stage.source_id = ?""", (number, source_id),
    ).fetchone()
    anchor = (number, source_id)
    legacy_matches = legacy is not None and (legacy["exact_review"] == review_event or (
        legacy["proposed_brief"] is None and legacy["applied_event_id"] is None
    ))
    table, identity, old = "knowledge_stages", "entry_id, source_id", legacy
    if review_event is not None:
        exact = db.execute(
            """SELECT * FROM knowledge_recurring_stages
               WHERE entry_id = ? AND source_id = ? AND review_event_id = ?""", (*anchor, review_event),
        ).fetchone()
        if exact is not None or not legacy_matches:
            table, identity, old = "knowledge_recurring_stages", "entry_id, source_id, review_event_id", exact
    elif legacy is not None and legacy["exact_review"] is not None:
        if brief is None:
            return {"receipt": "Knowledge stage unchanged."}
        # A link-only or older source-only stage may have used the legacy slot. Keep its
        # proposal and receipts under the occurrence key before staging ordinary work.
        db.execute(
            f"""INSERT INTO knowledge_recurring_stages ({STAGE_FIELDS}, review_event_id)
                SELECT {STAGE_FIELDS}, ? FROM knowledge_stages WHERE entry_id = ? AND source_id = ?""",
            (legacy["exact_review"], *anchor),
        )
        db.execute("DELETE FROM knowledge_stages WHERE entry_id = ? AND source_id = ?", anchor)
        old = None
    elif brief is None and legacy is None and db.execute(
        "SELECT 1 FROM knowledge_recurring_stages WHERE entry_id = ? AND source_id = ?", anchor,
    ).fetchone() is not None:
        return {"receipt": "Knowledge stage unchanged."}
    if old and (old["proposed_brief"], old["source_event_id"]) == (brief, source_event):
        return {"receipt": "Knowledge stage unchanged."}
    if old and old["applied_event_id"] is not None:
        resolution = db.execute("SELECT context FROM events WHERE id = ?", (old["applied_event_id"],)).fetchone()
        if resolution is not None and ACKNOWLEDGMENT in ledger.event_context(resolution):
            if review_event is not None:
                raise ValueError("This Review's staged change was acknowledged. Choose another completed Review.")
            raise ValueError("This ticket's staged change was acknowledged. Link a new work ticket for its successor.")
        if review_event is not None:
            raise ValueError("This Review's staged change was applied. Choose another completed Review.")
        raise ValueError("This ticket's staged change was applied. Link a new work ticket for its successor.")
    if brief is not None:
        recommendation = workflow_settings.writing_recommendation(db, projects.row_project(note), knowledge=True)
        ledger.check_text_length("brief", brief, force_text=force_text, recommendation=recommendation)
    staged_at = ledger.timestamp()
    event = ledger.record(db, source_id, "log", actor, source["state"],
                          f"Staged work for Knowledge entry {projects.row_reference(note)}.", None, [],
                          {"knowledge_stage": True, "knowledge_stage_entry_id": number})
    db.execute(
        f"""
        INSERT INTO {table}
            (entry_id, source_id, review_event_id, base_brief, proposed_brief, source_event_id, staged_at, staged_event_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT ({identity}) DO UPDATE SET base_brief = excluded.base_brief,
            proposed_brief = excluded.proposed_brief, source_event_id = excluded.source_event_id,
            review_event_id = excluded.review_event_id, staged_at = excluded.staged_at,
            staged_event_id = excluded.staged_event_id, conflict = NULL
        """,
        (*anchor, review_event, old["base_brief"] if old and not old["conflict"] else note["brief"],
         brief, source_event, staged_at, event),
    )
    ledger.bump_revision(db, projects.row_project(source))
    return {"receipt": "Knowledge change staged."}


def directory(db, *, project=None, principal=None, path=None):
    visibility, bindings = ring1.visibility(db, "areas.project", principal)
    exact_path = " AND areas.path = ?" if path is not None else ""
    params = (DECISION_TAG, project, project, *bindings)
    if path is not None:
        params += (path,)
    return [{
        "project": row["project"], "path": row["path"], "index": projects.row_reference(row),
        "title": row["title"], "available": bool(row["available"]),
    } for row in db.execute(
        f"""WITH current AS ({ledger.current_tasks_sql(db, include_knowledge=True)})
            SELECT areas.project, areas.path, current.*,
                (current.record_kind = 'knowledge' OR (current.display_state = 'done' AND EXISTS (
                    SELECT 1 FROM task_tags WHERE task_id = current.id AND tag = ?
                ))) AS available
            FROM knowledge_areas AS areas
            JOIN current ON current.id = areas.index_id AND current.project_prefix = areas.project
            WHERE (? IS NULL OR areas.project = ?) AND {visibility} AND {active_sql(db, 'current.id')}{exact_path}
            ORDER BY areas.project, areas.path""", params,
    )]


def directory_entry_counts(db, *, project=None, principal):
    visibility, bindings = ring1.visibility(db, "current.project_prefix", principal)
    return [{
        "project": row["project"], "path": row["path"], "count": row["count"],
    } for row in db.execute(
        f"""WITH current AS ({ledger.current_tasks_sql(db, include_knowledge=True)})
            SELECT current.project_prefix AS project, placement.path, COUNT(*) AS count
            FROM current
            LEFT JOIN knowledge_entries AS placement
              ON placement.task_id = current.id AND placement.project = current.project_prefix
            WHERE (? IS NULL OR current.project_prefix = ?) AND {visibility} AND {active_sql(db, 'current.id')}
              AND (current.record_kind = 'knowledge' OR (current.display_state = 'done' AND EXISTS (
                SELECT 1 FROM task_tags WHERE task_id = current.id AND tag = ?
              )))
            GROUP BY current.project_prefix, placement.path""",
        (project, project, *bindings, DECISION_TAG),
    )]


def links(db, number, *, principal, include_source=False):
    where = "(stage.entry_id = ? OR stage.source_id = ?)" if include_source else "stage.entry_id = ?"
    args = (number, number) if include_source else (number,)
    source_scope, source_bindings = ring1.visibility(db, "source.project_prefix", principal)
    entry_scope, entry_bindings = ring1.visibility(db, "entry.project_prefix", principal)
    records = db.execute(f"""
        SELECT stage.*, source.id, source.title AS source_title, source.project_prefix, source.project_number,
               source_event.at AS source_at, {REVIEW_EVENT} AS exact_review, entry.title AS entry_title,
               entry.project_prefix AS entry_project, COALESCE(entry.project_number, entry.id) AS entry_number,
               {ACKNOWLEDGED} AS acknowledged
        FROM ({stage_rows(db)}) AS stage
        JOIN tasks AS source ON source.id = stage.source_id
        JOIN tasks AS entry ON entry.id = stage.entry_id
        LEFT JOIN events AS source_event ON source_event.id = stage.source_event_id
        LEFT JOIN events AS resolution ON resolution.id = stage.applied_event_id
        WHERE {where} AND {source_scope} AND {entry_scope}
        ORDER BY stage.staged_at DESC, stage.source_id DESC, stage.staged_event_id DESC
    """, (*args, *source_bindings, *entry_bindings)).fetchall()
    return [{
        "source": projects.row_reference(row), "source_title": row["source_title"],
        "entry": f"{row['entry_project']}-{row['entry_number']}", "entry_title": row["entry_title"],
        "staged_at": row["staged_at"], "source_at": row["source_at"], "source_event_id": row["source_event_id"],
        "staged_event_id": row["staged_event_id"],
        "applied_event_id": None if row["acknowledged"] else row["applied_event_id"], "conflict": row["conflict"],
        **({"acknowledged_event_id": row["applied_event_id"]} if row["acknowledged"] else {}),
        **({"review_event_id": row["exact_review"]} if row["exact_review"] is not None else {}),
    } for row in records]


def unapplied_stage_activity(db, source_scope):
    return f"""
        SELECT staged.id, staged.at FROM ({stage_rows(db)}) AS stage
        JOIN tasks AS source ON source.id = stage.source_id
        JOIN events AS staged ON staged.id = stage.staged_event_id
        WHERE stage.entry_id = tasks.id AND stage.applied_event_id IS NULL AND {source_scope}
    """


def metadata(db, number, *, principal, include_stages=True):
    area = db.execute(
        """SELECT entries.project, entries.path, areas.index_id FROM knowledge_entries AS entries
           JOIN tasks AS note ON note.id = entries.task_id AND note.project_prefix = entries.project
           JOIN knowledge_areas AS areas ON areas.project = entries.project AND areas.path = entries.path
           WHERE entries.task_id = ?""", (number,),
    ).fetchone()
    result = {"area": area["path"]} if area is not None else {}
    if area is not None and area["index_id"] == number:
        staged, bindings = None, ()
        if include_stages:
            source_scope, bindings = ring1.visibility(db, "source.project_prefix", principal)
            staged = unapplied_stage_activity(db, source_scope)
        current = ledger.current_tasks_sql(
            db, include_knowledge=True, include_activity=include_stages, staged_activity=staged,
        )
        timestamp_field = "activity_at" if include_stages else "at"
        result["area_entries"] = [
            {"key": projects.row_reference(row), "title": row["title"], "updated_at": row[timestamp_field]}
            for row in db.execute(
                current + f"""
                WHERE tasks.id IN (SELECT task_id FROM knowledge_entries WHERE project = ? AND path = ?)
                  AND tasks.project_prefix = ? AND tasks.id <> ? AND {active_sql(db, 'tasks.id')} AND (
                      tasks.record_kind = 'knowledge' OR tasks.id IN (SELECT task_id FROM task_tags WHERE tag = ?)
                  )
                ORDER BY tasks.title, tasks.id
                """, (*bindings, area["project"], area["path"], area["project"], number, DECISION_TAG),
            ) if ledger.is_knowledge(row) or row["display_state"] == "done"
        ]
    if include_stages and (staged := links(db, number, principal=principal)):
        result["staged_work"] = staged
    return result


def stage_storage(row):
    identity = "entry_id = ? AND source_id = ?"
    values = (row["entry_id"], row["source_id"])
    if row["recurring_stage"]:
        return "knowledge_recurring_stages", identity + " AND review_event_id = ?", (*values, row["review_event_id"])
    return "knowledge_stages", identity, values


def apply_stage(db, entry, stage, actor, base, *, writer=False, exact_review=None):
    number = entry["id"]
    source_event = stage["source_event_id"]
    review_event = stage["exact_review"]
    evidence = [("Settled knowledge source", f"{base}/#event-{source_event}-log")]
    context = {"knowledge_source_event": source_event}
    if review_event is not None:
        context["knowledge_review_event"] = review_event
        if review_event != source_event:
            evidence.append(("Recurring Review completion", f"{base}/#event-{review_event}-log"))
    edit = Namespace(
        id=number, by=actor, title=None, brief=stage["proposed_brief"], note="Applied a settled Knowledge correction.",
        # stage() already checked the length of this exact stored brief, including any confirmation.
        force_text=True,
    )
    if exact_review is not None:
        context[APPLIED_STAGE] = exact_review
    if writer or exact_review is not None:
        edit.can_edit_content = lambda connection, task: writer or can_reconcile_stage(connection, task, actor)
    ledger.edit_task_details(db, edit, evidence)
    if evidence:
        watches.require_links(db, number)
    for label, url in evidence:
        if db.execute("SELECT 1 FROM task_references WHERE task_id = ? AND url = ?",
                      (number, url)).fetchone() is None:
            watches.link_reference(db, number, url, label)
    event = ledger.record(db, number, "log", actor, entry["state"], "Settled knowledge change applied.",
                          None, evidence, context)
    table, identity, values = stage_storage(stage)
    db.execute(f"UPDATE {table} SET applied_event_id = ?, conflict = NULL WHERE {identity}", (event, *values))
    ledger.bump_revision(db, projects.row_project(entry))
    return event


def reconcile(db, project, actor, base, *, dri=None, writer=False):
    visibility, bindings = ring1.visibility(db, "source.project_prefix", actor)
    pending = db.execute(
        f"""
        SELECT stage.*, source.id, source.project_prefix, source.project_number, {REVIEW_EVENT} AS exact_review,
            {SOURCE_REOPENED} AS source_reopened, source_event.id AS exact_source_event
        FROM ({stage_rows(db)}) AS stage
        JOIN tasks ON tasks.id = stage.entry_id
        JOIN tasks AS source ON source.id = stage.source_id
        LEFT JOIN events AS source_event ON source_event.id = stage.source_event_id AND source_event.task_id = source.id
        WHERE tasks.project_prefix = ? AND applied_event_id IS NULL AND {active_sql(db, 'tasks.id')} AND {visibility}
          AND {projects.active_sql('source.project_prefix')}
          AND (tasks.project_prefix = source.project_prefix OR NOT EXISTS (
              SELECT 1 FROM project_ring1 WHERE project IN (tasks.project_prefix, source.project_prefix)
          ))
          AND (? IS NULL OR EXISTS (
              SELECT 1 FROM knowledge_maintenance_assignments AS assignment
              WHERE assignment.task_id = stage.entry_id AND assignment.dri = ?
          ))
        ORDER BY entry_id, source_id, COALESCE(stage.review_event_id, 0)
        """, (project, *bindings, dri, dri),
    ).fetchall()
    entries = {}
    for row in pending:
        entries.setdefault(row["entry_id"], []).append(row)

    applied, unresolved = [], []
    authorized = writer
    for number, changes in entries.items():
        note = ledger.get_task(db, number)
        if not (writer or ledger.may_tag(db, note, actor)):
            continue
        authorized = True
        entry = projects.row_reference(note)
        contact = actor if ledger.is_knowledge(note) else note["dri"]
        settled = []
        for row in changes:
            review_event = row["exact_review"]
            item = {"entry": entry, "source": projects.row_reference(row), "owner": contact}
            if review_event is not None:
                item["review_event_id"] = review_event
            if error := stage_settlement_error(db, row):
                unresolved.append({**item, "reason": error})
                continue
            reopened = review_event is None and row["source_reopened"]
            settled.append((row, item, reopened))
        current = note["brief"]
        candidates = {row["proposed_brief"] for row, _, reopened in settled if not reopened and row["base_brief"] == current}
        # A proposal from an older baseline can agree with the current brief.
        # Reapplying it alongside a replacement would restore the old text in source-ID order.
        replacing = len(candidates) == 1 and current not in candidates
        keep_entry = is_maintained(db, note)
        for row, item, _ in settled:
            proposal = row["proposed_brief"]
            conflict = None
            if not keep_entry:
                conflict = "The entry is no longer a maintained decision."
            else:
                conflict = stage_conflict(note, row)
                if conflict is None and replacing and proposal == current:
                    conflict = "The current brief changed after staging."
                if conflict is None and proposal != current and len(candidates) > 1:
                    conflict = "Settled sources propose different replacements."
            if conflict:
                unresolved.append({**item, "reason": conflict})
                if row["conflict"] != conflict:
                    table, identity, values = stage_storage(row)
                    db.execute(f"UPDATE {table} SET conflict = ? WHERE {identity}", (conflict, *values))
                    ledger.bump_revision(db, project)
                continue
            event = apply_stage(db, note, row, actor, base, writer=writer)
            applied.append({"entry": entry, "event_id": event, "source_event_id": row["source_event_id"],
                            **({"review_event_id": row["exact_review"]} if row["exact_review"] is not None else {})})
    if not authorized:
        raise PermissionError("You need project write access to apply Knowledge proposals in this project.")
    return {"receipt": f"Applied {len(applied)} Knowledge changes.", "applied": applied, "unresolved": unresolved}
