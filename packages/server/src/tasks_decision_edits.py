"""Version and serialize disclosures for explicitly tracked decision answers.

The service must establish coverage before registering an answer. Legacy answers
have no row here, and the presence of this schema alone grants no edit access.
"""

from argparse import Namespace
import json

import tasks_activity_deletions as activity_deletions
import tasks_storage


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS decision_answer_tracking (
        answer_event_id BIGINT PRIMARY KEY REFERENCES events (id),
        request_event_id BIGINT NOT NULL UNIQUE REFERENCES events (id),
        project TEXT NOT NULL,
        generation INTEGER NOT NULL DEFAULT 1 CHECK (generation >= 1),
        locked_at TEXT,
        lock_reason TEXT CHECK (lock_reason IN ('disclosure', 'pickup')),
        CHECK ((locked_at IS NULL) = (lock_reason IS NULL))
    )""",
    """CREATE TABLE IF NOT EXISTS decision_answer_corrections (
        answer_event_id BIGINT NOT NULL REFERENCES decision_answer_tracking (answer_event_id),
        generation INTEGER NOT NULL CHECK (generation > 1),
        actor TEXT NOT NULL,
        at TEXT NOT NULL,
        note TEXT NOT NULL,
        context TEXT NOT NULL,
        PRIMARY KEY (answer_event_id, generation)
    )""",
)


def ensure_schema(db):
    for statement in SCHEMA:
        db.execute(statement)


def has_tracked_answers(db):
    return db.execute("SELECT 1 FROM decision_answer_tracking LIMIT 1").fetchone() is not None


class EditConflict(ValueError):
    pass


def track_new_answer(db, task_id, request_id, answer_id):
    """Register an eligible answer within its original ledger write transaction."""
    return bool(db.execute(
        f"""
        INSERT INTO decision_answer_tracking (answer_event_id, request_event_id, project)
        SELECT answer.id, original.id, tasks.project_prefix
        FROM events AS answer
        JOIN events AS original ON original.task_id = answer.task_id
        JOIN tasks ON tasks.id = answer.task_id
        WHERE answer.task_id = ? AND original.id = ? AND answer.id = ?
          AND original.action IN ('assign-human', 'redirect-decision')
          AND answer.action = 'decide' AND answer.state = 'ready' AND answer.id > original.id
          AND (answer.actor = original.waiting_on OR {tasks_storage.json_value('answer.context', 'routed_to')} = original.waiting_on)
          AND tasks.record_kind = 'work'
          AND {tasks_storage.json_value('answer.context', 'request_event_id')} = original.id
          AND NOT EXISTS (
              SELECT 1 FROM events AS newer
              WHERE newer.task_id = answer.task_id AND newer.id > answer.id
                AND newer.action NOT IN ('log', 'source-event')
          )
          AND NOT EXISTS (
              SELECT 1 FROM events AS prior
              WHERE prior.task_id = answer.task_id AND prior.action = 'decide'
                AND prior.id > original.id AND prior.id < answer.id
                AND (prior.actor = original.waiting_on OR {tasks_storage.json_value('prior.context', 'routed_to')} = original.waiting_on)
                AND {tasks_storage.json_value('prior.context', 'request_event_id')} = original.id
          )
        ON CONFLICT DO NOTHING
        """, (task_id, request_id, answer_id),
    ).rowcount)


def current_answers(db, answer_ids):
    """Return effective fields and exact generations from the caller's snapshot."""
    if not answer_ids:
        return {}
    slots = ", ".join("?" for _ in answer_ids)
    return {row["answer_event_id"]: dict(row) for row in db.execute(
        f"""
        SELECT tracking.*, answer.task_id, answer.actor AS responder, answer.at AS answered_at,
               COALESCE(correction.note, answer.note) AS note,
               COALESCE(correction.context, answer.context) AS context, correction.at AS corrected_at
        FROM decision_answer_tracking AS tracking
        JOIN events AS answer ON answer.id = tracking.answer_event_id
        LEFT JOIN decision_answer_corrections AS correction
          ON correction.answer_event_id = tracking.answer_event_id AND correction.generation = tracking.generation
        WHERE tracking.answer_event_id IN ({slots})
        """, tuple(answer_ids),
    )}


def answer_history(db, answer, *, before, limit):
    """Read the immutable history of a tracked answer after its responder check."""
    question = db.execute("SELECT id, at, note, context FROM events WHERE id = ?",
                          (answer["request_event_id"],)).fetchone()
    deleted = activity_deletions.deleted_ids(db, (answer["request_event_id"], answer["answer_event_id"]))
    context = {} if question["id"] in deleted else json.loads(question["context"])
    cursor = "WHERE generation < ?" if before is not None else ""
    page = db.execute(
        f"""
        WITH versions AS (
            SELECT 1 AS generation, at, note, context FROM events WHERE id = ?
            UNION ALL
            SELECT generation, at, note, context FROM decision_answer_corrections WHERE answer_event_id = ?
        )
        SELECT generation, at, note, context FROM versions {cursor}
        ORDER BY generation DESC LIMIT ?
        """, (answer["answer_event_id"], answer["answer_event_id"],
              *((before,) if before is not None else ()), limit + 1),
    ).fetchall()
    items = []
    answer_deleted = answer["answer_event_id"] in deleted
    for row in page[:limit]:
        fields = {} if answer_deleted else json.loads(row["context"])
        items.append({
            "event_id": answer["answer_event_id"], "generation": row["generation"], "at": row["at"],
            "note": "" if answer_deleted else row["note"],
            "choice": fields.get("choice"), "details": fields.get("activity_details"),
            "other": bool(fields.get("other_answer")),
            **({"selected_choices": fields["selected_choices"]} if "selected_choices" in fields else {}),
        })
    return {
        "question": {
            "event_id": question["id"], "at": question["at"], "note": "" if question["id"] in deleted else question["note"],
            "choices": context.get("choices", []), "details": context.get("activity_details"),
            **({"selection_mode": context["selection_mode"]} if "selection_mode" in context else {}),
        },
        "versions": {"items": items, "next_cursor": items[-1]["generation"] if len(page) > limit else None},
    }


def has_request_reference(row, event_id):
    """Only a reply to an earlier request can have tracked corrections."""
    if "context" not in row.keys():
        return False
    try:
        context = json.loads(row["context"])
    except (TypeError, ValueError):
        return False
    request_id = context.get("request_event_id") if isinstance(context, dict) else None
    return type(request_id) is int and 0 < request_id < row[event_id]


class AnswerProjection:
    """Use one exact answer generation throughout a typed response."""

    def __init__(self, db):
        self.db = db
        self.generations = {}
        self._loaded = set()
        self._answers = {}

    def task(self, row, *, disclose=True):
        return self.tasks((row,), disclose=disclose)[0]

    def tasks(self, rows, *, disclose=True):
        return self._rows(rows, action="current_action", event_id="event_id", disclose=disclose)

    def events(self, rows, *, disclose=True):
        return self._rows(rows, action="action", event_id="id", disclose=disclose)

    def answers(self, answer_ids, *, disclose=True):
        missing = answer_ids - self._loaded
        if missing:
            self._answers.update(current_answers(self.db, missing))
            self._loaded.update(missing)
        if disclose:
            self.disclose_loaded(answer_ids)
        return {answer_id: self._answers[answer_id] for answer_id in answer_ids if answer_id in self._answers}

    def disclose_loaded(self, answer_ids):
        self.generations.update(
            (answer_id, self._answers[answer_id]["generation"])
            for answer_id in answer_ids
            if answer_id in self._answers and self._answers[answer_id]["locked_at"] is None
        )

    def _rows(self, rows, *, action, event_id, disclose):
        candidates = {row[event_id] for row in rows if row[action] == "decide" and has_request_reference(row, event_id)}
        answers = self.answers(candidates, disclose=disclose)
        result = []
        for row in rows:
            answer = answers.get(row[event_id]) if row[action] == "decide" else None
            if answer is not None:
                row = {**dict(row), "note": answer["note"], "context": answer["context"]}
            result.append(row)
        return result


def effective_handoff(db, row):
    """Copy the current answer in a ledger writer without recording a read."""
    if row["current_action"] == "decide" and tasks_storage.has_table(db, "decision_answer_tracking"):
        row = AnswerProjection(db).task(row, disclose=False)
    return activity_deletions.redact_handoff(db, row)


def freeze_answers(db, answer_ids, *, reason, at):
    """Freeze exact answers inside the existing writer transaction."""
    if answer_ids:
        slots = ", ".join("?" for _ in answer_ids)
        db.execute(
            f"""UPDATE decision_answer_tracking SET locked_at = ?, lock_reason = ?
                WHERE locked_at IS NULL AND answer_event_id IN ({slots})""",
            (at, reason, *answer_ids),
        )


def freeze_ready_pickup(db, ready, *, at):
    """Freeze the exact pre-Start answer in the caller's writer transaction."""
    if ready["state"] == "ready" and ready["current_action"] == "decide":
        db.execute(
            """UPDATE decision_answer_tracking SET locked_at = ?, lock_reason = 'pickup'
               WHERE answer_event_id = ? AND project = ? AND locked_at IS NULL""",
            (at, ready["event_id"], ready["project_prefix"]),
        )


def authorize_disclosure(db, generations, *, viewer, at):
    """Validate a typed response before sending it. False requires reprojection."""
    if not generations:
        return True
    with tasks_storage.write(db):
        answers = current_answers(db, generations)
        if any(answer_id not in answers or answers[answer_id]["generation"] != generation
               for answer_id, generation in generations.items()):
            return False
        freeze_answers(
            db, [answer_id for answer_id, answer in answers.items() if answer["responder"] != viewer],
            reason="disclosure", at=at,
        )
    return True


def can_edit_answer(db, answer):
    import tasks_core as ledger

    if answer["locked_at"] is not None:
        return False
    if activity_deletions.deleted_ids(db, (answer["answer_event_id"], answer["request_event_id"])):
        return False
    task = ledger.find_task(db, answer["task_id"])
    return task is not None and (task["event_id"], task["state"], task["project_prefix"]) == (
        answer["answer_event_id"], "ready", answer["project"],
    )


def edit_answer(db, **fields):
    with tasks_storage.write(db):
        return edit_answer_in_transaction(db, **fields)


def edit_answer_in_transaction(db, *, task_id, request_id, answer_id, generation, actor, note, choice, other,
                               details, at, selected_choices=None):
    """Append a correction inside the caller's ledger write transaction."""
    import tasks_core as ledger

    answer = current_answers(db, (answer_id,)).get(answer_id)
    if answer is None or (answer["task_id"], answer["request_event_id"], answer["responder"]) != (
        task_id, request_id, actor,
    ):
        raise LookupError("This decision answer is unavailable.")
    if not can_edit_answer(db, answer):
        raise EditConflict("This decision answer can no longer be edited.")
    if answer["generation"] != generation:
        raise EditConflict("This decision answer has changed. Read the current receipt.")
    if type(other) is not bool or (choice is not None and not isinstance(choice, str)):
        raise ValueError("Use a listed choice or select Other.")
    if not isinstance(note, str) or (details is not None and not isinstance(details, str)):
        raise ValueError("Enter the answer and details as text.")
    original = db.execute("SELECT context FROM events WHERE id = ?", (request_id,)).fetchone()
    fields = ledger.transition_context(
        Namespace(command="decide", choice=choice, other=other, selected_choices=selected_choices),
        {"event_id": request_id, "context": original["context"]},
    )
    note = ledger.question_answer_note(note.strip(), fields.get("selected_choices"))
    if not note:
        if choice is None or other:
            raise ValueError("Enter an answer.")
        note = choice
    context = json.loads(answer["context"])
    updated = {key: value for key, value in context.items()
               if key not in ("choice", "selected_choices", "other_answer", "activity_details")}
    updated.update(fields)
    if details is not None:
        updated["activity_details"] = details.strip()
    if (note, updated) == (answer["note"], context):
        return answer
    db.execute(
        """INSERT INTO decision_answer_corrections (answer_event_id, generation, actor, at, note, context)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (answer_id, generation + 1, actor, at, note, json.dumps(updated)),
    )
    db.execute(
        "UPDATE decision_answer_tracking SET generation = ? WHERE answer_event_id = ?",
        (generation + 1, answer_id),
    )
    ledger.bump_revision(db, answer["project"])
    return current_answers(db, (answer_id,))[answer_id]
