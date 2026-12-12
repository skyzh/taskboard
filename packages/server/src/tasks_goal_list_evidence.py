"""Project original, visible Goal receipts for the Goals list and activity panel."""

import tasks_activity_deletions as activity_deletions
import tasks_core as ledger
import tasks_goals as goals
import tasks_profiles as profiles
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage


def ensure_indexes(db):
    # Review and Explore receipts share their original occurrence keys. Keep
    # deduplication lookups independent of the volume of other ticket Activity.
    db.execute("""
        CREATE INDEX IF NOT EXISTS events_goal_occurrence ON events
            (task_id, actor, json_extract(context, '$.goal_occurrence'), id)
        WHERE action = 'log' AND json_extract(context, '$.goal_occurrence') IS NOT NULL
    """)
    db.execute(f"""
        CREATE INDEX IF NOT EXISTS events_goal_assessment ON events
            (task_id, actor, {ledger.event_time_sql('at')} DESC, id DESC)
        WHERE action = 'log' AND json_type(context, '$.goal_assessment') = 'object'
    """)


def _receipt_query(db, project, principal, *, owner=None, watched_ids=None, originals=False, reviews_only=False,
                   goal_id=None, task_id=None, native_assessment=False, completion_window=None,
                   pending_before=None, goal_ids=None, portal_roster=None):
    goal_scope, goal_args = ring1.visibility(db, "goal.project", principal)
    anchor_scope, anchor_args = ring1.visibility(db, "anchor.project_prefix", principal)
    scope_args = []
    scope = []
    if project is not None:
        scope.append("subject.project = ?")
        scope_args.append(project)
    if owner is not None:
        scope.append("subject.owner = ?")
        scope_args.append(owner)
    if portal_roster is not None:
        roster_filter = "subject.project <> ?"
        scope_args.append(projects.DEFAULT)
        if portal_roster:
            marks = ", ".join("?" for _ in portal_roster)
            roster_filter += f" OR subject.owner IN ({marks})"
            scope_args.extend(portal_roster)
        scope.append(roster_filter)
    if native_assessment:
        goal_scope += " AND goal.legacy_task_id IS NULL"
    if goal_id is not None:
        goal_scope += " AND goal.goal_id = ?"
        goal_args += (goal_id,)
    elif goal_ids is not None:
        goal_scope += f" AND goal.goal_id IN ({', '.join('?' for _ in goal_ids)})"
        goal_args += tuple(goal_ids)
    elif task_id is not None:
        anchor_scope += " AND anchor.id = ?"
        anchor_args += (task_id,)
        scope.append("subject.legacy_source")
    if watched_ids is not None:
        if not watched_ids:
            scope.append("FALSE")
        else:
            scope.append(f"subject.legacy_source AND subject.task_id IN ({', '.join('?' for _ in watched_ids)})")
            scope_args.extend(watched_ids)
    occurrence = "json_extract(events.context, '$.goal_occurrence')"
    typed_key = "json_extract(events.context, '$.goal_run.key')"
    # The exact completion endpoint checked ownership when the receipt was
    # written. A later transfer can preserve its original actor.
    original_actor = completion_window is not None or pending_before is not None
    legacy_owner = "AND events.actor <> ''" if original_actor else "AND events.actor = subject.owner"
    subject_filter = " AND ".join(f"({clause})" for clause in scope) or "TRUE"
    scope = []
    if completion_window is not None:
        completed_at = ledger.event_time_sql("events.at", trim_fractional_zeros=True)
        scope.extend((
            "events.action = 'log'",
            f"({occurrence} IS NOT NULL OR json_extract(events.context, '$.goal_run.stage') = 'complete')",
            f"{completed_at} > ?",
            f"{completed_at} <= ?",
        ))
        scope_args.extend(completion_window)
    standalone = (
        "OR json_extract(events.context, '$.goal_assessment_submission.subject') = 'goal:' || subject.goal_id"
        if native_assessment else ""
    )
    if reviews_only:
        scope.append(f"""events.action = 'log' AND (
            {occurrence} LIKE 'review:%' OR json_extract(events.context, '$.goal_run.action') = 'review'
            {standalone}
        )""")
    else:
        scope.append("(events.action IN ('add', 'done', 'reopen', 'log') OR events.state IN ('closed', 'done'))")
    sources = "SELECT * FROM native_subjects"
    original_args = ()
    original_exclusion = "FROM native_subjects WHERE native_subjects.task_id = anchor.id AND native_subjects.legacy_source"
    original_exclusion_args = ()
    original_deadline = ""
    if pending_before is not None:
        goal_scope += " AND goal.state = 'open' AND goal.deadline < ? AND goal.project = anchor.project_prefix"
        goal_args += (pending_before,)
        original_exclusion = "FROM goal_outcomes WHERE goal_outcomes.legacy_task_id = anchor.id"
        original_deadline = " AND original.deadline < ?"
    elif completion_window is not None:
        # The outer legacy branch already checked the anchor's visibility.
        # Seek the visible migrated Goal directly by its unique legacy ticket.
        original_exclusion = f"FROM goal_outcomes AS goal WHERE goal.legacy_task_id = anchor.id AND {goal_scope}"
        original_exclusion_args = goal_args
    if originals:
        sources += f"""
            UNION ALL
            SELECT NULL, anchor.project_prefix, anchor.dri, anchor.title, anchor.id, NULL, NULL, TRUE
            FROM task_goals AS original JOIN tasks AS anchor ON anchor.id = original.task_id
            WHERE original.retired = 0 AND {anchor_scope}{original_deadline} AND NOT EXISTS (
                SELECT 1 {original_exclusion}
            )
        """
        if pending_before is not None:
            original_args = (*anchor_args, pending_before)
        else:
            original_args = (*anchor_args, *original_exclusion_args)
    return f"""
        WITH native_subjects AS (
            SELECT goal.goal_id, goal.project, goal.owner, goal.title, anchor.id AS task_id,
                   goal.creation_event_id, goal.legacy_disposition_event_id,
                   goal.legacy_task_id IS NOT NULL AS legacy_source
            FROM goal_outcomes AS goal
            LEFT JOIN events AS creation ON creation.id = goal.creation_event_id AND goal.legacy_task_id IS NULL
            JOIN tasks AS anchor ON anchor.id = COALESCE(goal.legacy_task_id, creation.task_id)
            WHERE {goal_scope} AND {anchor_scope}
        ), sources AS ({sources}), subjects AS (
            SELECT * FROM sources AS subject WHERE {subject_filter}
        ), candidates AS (
            SELECT events.*, subject.goal_id, subject.project, subject.owner, subject.title,
                   CASE WHEN subject.legacy_source
                        THEN anchor.project_prefix || '-' || COALESCE(anchor.project_number, anchor.id)
                   END AS legacy_ticket,
                   run.due_at, run.schedule_id, run.key AS run_key, {typed_key} AS typed_key,
                   CASE
                       WHEN events.action = 'log' AND run.completed_event_id = events.id
                         AND run.completed_at IS NOT NULL
                         AND json_extract(events.context, '$.goal_run.goal_id') = subject.goal_id
                         AND {typed_key} = run.key
                         AND json_extract(events.context, '$.goal_run.action') = run.action
                         AND json_extract(events.context, '$.goal_run.stage') = 'complete'
                       THEN CASE run.action WHEN 'review' THEN 'review' ELSE 'explore' END
                       WHEN subject.legacy_source AND events.action = 'log' AND subject.project = anchor.project_prefix
                         AND (
                            {occurrence} LIKE 'review:' || anchor.project_prefix || '-' ||
                                COALESCE(anchor.project_number, anchor.id) || ':_%'
                            OR {occurrence} LIKE 'explore:' || anchor.project_prefix || '-' ||
                                COALESCE(anchor.project_number, anchor.id) || ':_%'
                         )
                         AND (
                            (run.completed_event_id = events.id AND run.completed_at IS NOT NULL AND run.due_at IS NULL)
                            OR (run.key IS NULL {legacy_owner} AND events.id = (
                                SELECT MIN(original.id) FROM events AS original
                                WHERE original.task_id = anchor.id AND original.action = 'log'
                                  AND original.actor = events.actor
                                  AND json_extract(original.context, '$.goal_occurrence') = {occurrence}
                            ))
                         )
                       THEN CASE WHEN {occurrence} LIKE 'review:%' THEN 'review' ELSE 'explore' END
                   END AS run_kind,
                   CASE
                       WHEN events.id = subject.creation_event_id OR events.action = 'add' THEN 'open'
                       WHEN events.action = 'log'
                         AND json_extract(events.context, '$.goal_final_report_answer.choice') = 'Stop'
                         AND EXISTS (
                            SELECT 1 FROM goal_outcome_runs AS final
                            WHERE final.goal_id = subject.goal_id AND final.decision_task_id = anchor.id
                              AND final.key = json_extract(events.context, '$.goal_final_report_answer.key')
                              AND final.decision_answered_event_id = events.id
                         ) THEN 'stopped'
                       WHEN subject.legacy_source AND (subject.legacy_disposition_event_id IS NULL
                            OR events.id <= subject.legacy_disposition_event_id)
                       THEN CASE
                           WHEN events.action = 'reopen' THEN 'open'
                           WHEN events.action = 'close' OR (
                               events.action = 'update' AND events.state = 'done'
                                 AND json_type(events.context, '$.closure') = 'object'
                           ) THEN 'stopped'
                           WHEN events.action = 'done' AND events.state = 'done' THEN 'completed'
                       END
                   END AS goal_state
            FROM subjects AS subject
            JOIN tasks AS anchor ON anchor.id = subject.task_id
            JOIN events ON events.task_id = anchor.id
                AND (subject.legacy_source OR events.id = subject.creation_event_id OR (
                    events.action = 'log' AND json_extract(events.context, '$.goal_run.goal_id') = subject.goal_id
                    AND events.id IN (
                        SELECT completed.completed_event_id FROM goal_outcome_runs AS completed
                        WHERE completed.goal_id = subject.goal_id AND completed.completed_at IS NOT NULL
                    )
                ) {standalone})
            LEFT JOIN goal_outcome_runs AS run ON run.goal_id = subject.goal_id
                AND run.key = COALESCE({typed_key}, {occurrence})
            WHERE {' AND '.join(f"({clause})" for clause in scope)}
        )
    """, (*goal_args, *anchor_args, *original_args, *scope_args)


def recent_completion_actors_sql(db, project, principal, window):
    """Select agents with valid completion receipts in the visible project and time window."""
    query, args = _receipt_query(db, project, principal, originals=True, completion_window=window)
    return f"""
        {query}
        SELECT DISTINCT candidates.actor AS dri
        FROM candidates JOIN board_principals AS person ON person.ledger_key = candidates.actor
        WHERE candidates.run_kind IS NOT NULL AND person.kind = 'agent'
    """, args


def _latest_reviews(db, project, principal, *, owner=None, goal_id=None, task_id=None, native_assessment=False,
                    goal_ids=None):
    query, args = _receipt_query(db, project, principal, owner=owner, reviews_only=True, originals=task_id is not None,
                                 goal_id=goal_id, task_id=task_id, native_assessment=native_assessment, goal_ids=goal_ids)
    order = ledger.event_time_sql("at")
    kind = "run_kind = 'review'"
    if native_assessment:
        kind += " OR json_extract(context, '$.goal_assessment_submission.subject') = 'goal:' || goal_id"
    owner_evidence = goals.activity_owner("candidates", "candidates.owner", "candidates.goal_id")
    allowed = (f"{owner_evidence} AND json_type(context, '$.goal_assessment') = 'object'" if native_assessment else f"""
        {activity_deletions.visible_sql(db, 'candidates.id')} AND (typed_key IS NULL
         OR (due_at IS NOT NULL AND schedule_id IS NOT NULL AND run_key NOT LIKE 'final-review:%'))
    """)
    return db.execute(f"""
        {query}, ranked AS (
            SELECT candidates.*,
                   ROW_NUMBER() OVER (PARTITION BY goal_id ORDER BY {order} DESC, id DESC) AS position
            FROM candidates WHERE ({kind}) AND {allowed}
        )
        SELECT * FROM ranked WHERE position = 1
    """, args).fetchall()


def latest_reviews(db, project, principal, *, event_evidence, owner=None, goal_ids=None):
    rows = _latest_reviews(db, project, principal, owner=owner, goal_ids=goal_ids)
    evidence = event_evidence(rows)
    return {row["goal_id"]: evidence[row["id"]] for row in rows}


def pending_first_review_ids(db, project, principal, today, *, owner=None, goal_id=None, task_id=None, originals=False):
    """Return Goal and legacy task IDs for visible overdue Goals awaiting their first Review."""
    if not tasks_storage.has_table(db, "goal_outcomes"):
        return set(), set()
    query, args = _receipt_query(
        db, project, principal, owner=owner, goal_id=goal_id, task_id=task_id, originals=originals,
        reviews_only=True, pending_before=today,
    )
    # Keep overdue if a completion may exist but its exact receipt cannot be
    # resolved here (for example, an import with a redacted source ticket).
    rows = db.execute(f"""
        {query}
        SELECT subject.goal_id, CASE WHEN subject.legacy_source THEN subject.task_id END AS legacy_task_id
        FROM subjects AS subject
        WHERE NOT EXISTS (
            SELECT 1 FROM candidates AS completed
            WHERE completed.run_kind = 'review'
              AND (completed.goal_id = subject.goal_id OR (
                  subject.goal_id IS NULL AND completed.goal_id IS NULL AND completed.task_id = subject.task_id
              ))
        ) AND NOT EXISTS (
            SELECT 1 FROM goal_outcome_runs AS run
            WHERE run.goal_id = subject.goal_id AND run.action = 'review'
              AND (run.completed_at IS NOT NULL OR run.completed_event_id IS NOT NULL)
        )
    """, args).fetchall()
    legacy_ids = tuple(row["legacy_task_id"] for row in rows if row["legacy_task_id"] is not None)
    if legacy_ids:
        # Recognize older Review transitions the same way as signed ticket
        # progression. Exact log receipts were validated separately above.
        reviewed = {
            event["id"] for event, review in goals.review_events(goals.review_history(db, legacy_ids))
            if review == "completed" and event["action"] != "log"
        }
        rows = [row for row in rows if row["legacy_task_id"] not in reviewed]
    return (
        {row["goal_id"] for row in rows if row["goal_id"] is not None},
        {row["legacy_task_id"] for row in rows if row["legacy_task_id"] is not None},
    )


def native_assessments(db, project, principal, *, goal_id=None, owner=None, goal_ids=None):
    # Historical Goals can share a creation anchor. Scope each assessment to
    # its own Review completion or signed submission.
    rows = _latest_reviews(db, project, principal, owner=owner, goal_id=goal_id, native_assessment=True, goal_ids=goal_ids)
    deleted = activity_deletions.deleted_ids(db, (row["id"] for row in rows))
    return {
        row["goal_id"]: goals.present_event_assessment(ledger.event_context(row), row["at"], row["id"], deleted=deleted)
        for row in rows
    }


def goal_health(db, goal, principal, today):
    project, source = goal["project"], goal["legacy_task_id"]
    scope = {"task_id": source} if "legacy_work_ids" in goal.keys() else {"goal_id": goal["goal_id"]}
    if source is not None:
        visibility, args = ring1.visibility(db, "anchor.project_prefix", principal)
        assessment_row = db.execute(f"""
            SELECT assessment.id AS assessment_event_id, assessment.at AS assessment_at,
                   assessment.context AS assessment_context
            FROM tasks AS anchor {goals.assessment_join("anchor")}
            WHERE anchor.id = ? AND anchor.project_prefix = ? AND {visibility}
        """, (source, project, *args)).fetchone()
        if assessment_row is None:
            return {}
        event_id = assessment_row["assessment_event_id"]
        deleted = activity_deletions.deleted_ids(db, (event_id,)) if event_id is not None else ()
        assessment = goals.present_assessment(assessment_row, deleted=deleted)
    else:
        goal_id = goal["goal_id"]
        assessment = native_assessments(db, project, principal, goal_id=goal_id).get(goal_id)
    review = next(iter(_latest_reviews(db, project, principal, **scope)), None)
    health = goals.health_status(assessment, goal["deadline"], open_goal=goal["state"] == "open", today=today)
    if health == "overdue" and principal is not None:
        native, legacy = pending_first_review_ids(db, project, principal, today, **scope, originals="task_id" in scope)
        if goal["goal_id"] in native or source in legacy:
            health = "pending_done"
    return {
        "health_status": health,
        "assessment": assessment,
        "latest_review": {"event_id": review["id"], "at": review["at"]} if review is not None else None,
    }


def recent_activity(db, project, principal, *, owner, watched_ids, limit, base, event_evidence, portal_roster=None):
    query, args = _receipt_query(db, project, principal, owner=owner, watched_ids=watched_ids, originals=True,
                                 portal_roster=portal_roster)
    order = ledger.event_time_sql("at")
    rows = db.execute(f"""
        {query} SELECT * FROM candidates WHERE run_kind IS NOT NULL OR goal_state IS NOT NULL
        ORDER BY {order} DESC, id DESC LIMIT ?
    """, (*args, limit)).fetchall()
    # A portal can see that the Goal stopped without receiving the signed Decision receipt.
    state_only = {row["id"] for row in rows
                  if principal is None and row["action"] == "log" and row["goal_state"] == "stopped"}
    evidence = event_evidence(row for row in rows if row["id"] not in state_only)
    for row in rows:
        if row["id"] in state_only:
            evidence[row["id"]] = {
                "event_id": None, "actor": None, "actor_profile": None, "at": row["at"], "note": "", "url": None,
            }
    owners = profiles.visible_by_keys(db, (row["owner"] for row in rows if row["owner"]), base)
    return [
        {
            "kind": row["run_kind"] or "state",
            **{key: row[key] for key in ("goal_id", "legacy_ticket", "project", "owner", "title")},
            "owner_profile": owners.get(row["owner"]),
            "state": row["goal_state"] if row["run_kind"] is None else None,
            **{key: evidence[row["id"]][key] for key in ("event_id", "actor", "actor_profile", "at", "note", "url")},
        }
        for row in rows
    ]
