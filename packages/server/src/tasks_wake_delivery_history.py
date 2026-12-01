"""Project accepted Raft App envelopes with their authorized evidence."""

import json
from datetime import timedelta

from tasks_goal_wake_receipts import outcome_key_matches
from tasks_notification_log import observed_time
import tasks_projects as projects
import tasks_ring1 as ring1


def _cursor(before):
    if before is None:
        return None
    try:
        cursor = json.loads(before)
        if not isinstance(cursor, list) or len(cursor) != 2:
            raise ValueError
        at, sequence = cursor
        if observed_time(at) != at or type(sequence) is not int or not 0 < sequence < 2**63:
            raise ValueError
        return at, sequence
    except ValueError:
        raise ValueError("Use the cursor returned by App delivery history.") from None


def _member_access(db, project, principal):
    source, source_args = ring1.visibility(db, "member.project", principal)
    current, current_args = ring1.visibility(db, "task.project_prefix", principal)
    filters, args = ["member.acceptance = 'accepted'", source, current], [*source_args, *current_args]
    if project is not None:
        filters.append("member.project = ?")
        args.append(project)
    return " AND ".join(filters), args


def _visible_acceptances(db, project, recipient, principal, *, member_access, member_args):
    scoped, scoped_args = ring1.visibility(db, "substr(accepted.record_type, 10)", principal)
    current, current_args = ring1.visibility(db, "legacy_task.project_prefix", principal)
    filters, args = ["operation = 'accept-app-wake'", "record_type LIKE 'app-wake:%'"], []
    if recipient is not None:
        filters.append("actor = ?")
        args.append(recipient)
    if project is not None:
        filters.append("record_type IN ('app-wake:board', ?)")
        args.append(f"app-wake:{project}")

    # The original Ready sender retained the exact source event in its App ID.
    # Older Goal sends have opaque IDs and no recorded member mapping. Show
    # those receipts only to their recipient, in the original visible scope.
    return (
        f"""WITH distinct_acceptances AS (
                SELECT MIN(id) AS id FROM audit_events WHERE {' AND '.join(filters)}
                GROUP BY actor, record_id
            ), visible_acceptances AS (
                SELECT accepted.id, accepted.record_id, accepted.actor,
                       principal.name,
                       substr(accepted.at, 1, 19) || CASE WHEN substr(accepted.at, 20, 1) = '.'
                         THEN substr(substr(accepted.at, 20, length(accepted.at) - 20) || '000000', 1, 7)
                         ELSE '.000000' END || 'Z' AS accepted_at,
                       substr(accepted.record_type, 10) AS receipt_project,
                       legacy_task.id AS task_id, legacy_task.project_prefix, legacy_task.project_number,
                       legacy.source_event_id,
                       legacy.delivery, legacy.delivery_at, legacy.next_result, legacy.next_at,
                       receipt.requested_delivery, receipt.effective_delivery,
                       legacy_start.id AS start_event_id, legacy_start.at AS started_at
                FROM distinct_acceptances
                JOIN audit_events AS accepted ON accepted.id = distinct_acceptances.id
                JOIN board_principals AS principal ON principal.ledger_key = accepted.actor
                LEFT JOIN inbox_wake_delivery AS receipt ON receipt.receipt_ref = accepted.record_id
                    AND receipt.recipient = accepted.actor
                LEFT JOIN wake_log AS legacy ON accepted.record_id LIKE 'taskboard-ready-%'
                    AND substr(accepted.record_id, 81, 1) = '-'
                    AND CAST(legacy.source_event_id AS TEXT) = substr(accepted.record_id, 82)
                    AND legacy.recipient = accepted.actor AND legacy.acceptance = 'accepted'
                    AND legacy.carrier = 'raft_app' AND legacy.receipt_ref IS NULL
                LEFT JOIN events AS legacy_source ON legacy_source.id = legacy.source_event_id
                LEFT JOIN tasks AS legacy_task ON legacy_task.id = legacy_source.task_id AND {current}
                LEFT JOIN events AS legacy_start ON legacy_start.id = legacy.start_event_id
                    AND legacy.next_result = 'offered'
                WHERE (accepted.record_type = 'app-wake:board' OR {scoped})
                  AND (EXISTS (
                        SELECT 1 FROM inbox_wake_members AS member
                        JOIN tasks AS task ON task.id = member.task_id
                        WHERE member.receipt_ref = accepted.record_id AND member.recipient = accepted.actor
                          AND {member_access}
                    ) OR (legacy_task.id IS NOT NULL AND accepted.record_type <> 'app-wake:board')
                      OR (accepted.actor = ? AND accepted.record_type <> 'app-wake:board'
                          AND accepted.record_id LIKE 'taskboard-goal-%' AND length(accepted.record_id) = 79))
            )""",
        (*args, *current_args, *scoped_args, *member_args, principal),
    )


def _accepted(db, project, recipient, *, limit, cursor, principal, member_access, member_args):
    accepted, args = _visible_acceptances(
        db, project, recipient, principal, member_access=member_access, member_args=member_args,
    )
    window = "WHERE (accepted_at, id) < (?, ?)" if cursor else ""
    return db.execute(
        f"""{accepted}
            SELECT * FROM visible_acceptances {window}
            ORDER BY accepted_at DESC, id DESC LIMIT ?""",
        (*args, *(cursor or ()), limit + 1),
    ).fetchall()


def summary(db, project, recipient, *, principal, now):
    """Count recorded acceptances with the same scope and deduplication as history."""
    member_access, member_args = _member_access(db, project, principal)
    accepted, args = _visible_acceptances(
        db, project, recipient, principal, member_access=member_access, member_args=member_args,
    )
    windows = tuple((label, observed_time((now - timedelta(hours=hours)).isoformat()))
                    for label, hours in (("1h", 1), ("24h", 24), ("7d", 168)))
    as_of = observed_time(now.isoformat())
    row = db.execute(
        f"""{accepted}
            SELECT COUNT(*) FILTER (WHERE accepted_at >= ?) AS hour,
                   COUNT(*) FILTER (WHERE accepted_at >= ?) AS day,
                   COUNT(*) AS week
            FROM visible_acceptances WHERE accepted_at BETWEEN ? AND ?""",
        (*args, *(start for _, start in windows), as_of),
    ).fetchone()
    return [{"window": label, "from": start, "accepted": row[column]}
            for (label, start), column in zip(windows, ("hour", "day", "week"), strict=True)]


def _members(db, page, member_access, member_args):
    placeholders = ", ".join("(?, ?)" for _ in page)
    identifiers = [value for row in page for value in (row["record_id"], row["actor"])]
    return db.execute(
        f"""WITH selected(receipt_ref, recipient) AS (VALUES {placeholders}),
            visible_members AS MATERIALIZED (
                SELECT member.*, task.project_prefix, task.project_number
                FROM selected
                JOIN inbox_wake_members AS member ON member.receipt_ref = selected.receipt_ref
                    AND member.recipient = selected.recipient
                JOIN tasks AS task ON task.id = member.task_id
                WHERE {member_access}
            )
            SELECT member.*, offer.offered_at, started.id AS start_event_id, started.at AS started_at,
                   goal.id AS goal_event_id, goal.at AS goal_at,
                   COALESCE(stalled.acknowledged_at, legacy_stalled.acknowledged_at) AS acknowledged_at,
                   ready.delivery, ready.delivery_at, ready.next_result, ready.next_at,
                   legacy_start.id AS legacy_start_id, legacy_start.at AS legacy_started_at
            FROM visible_members AS member
            LEFT JOIN inbox_wake_ready_offers AS offer ON offer.member_id = member.id
            LEFT JOIN events AS started ON started.id = offer.start_event_id
            LEFT JOIN wake_log AS ready ON member.cue_kind = 'ready' AND ready.source_event_id = member.source_event_id
                AND ready.recipient = member.recipient AND ready.acceptance = 'accepted' AND ready.carrier = 'raft_app'
                AND member.receipt_ref = 'taskboard-inbox-' || ready.receipt_ref
            LEFT JOIN events AS legacy_start ON legacy_start.id = ready.start_event_id AND ready.next_result = 'offered'
            LEFT JOIN inbox_wake_stalled_dispositions AS stalled ON member.cue_kind = 'in_progress'
                AND stalled.recipient = member.recipient AND stalled.task_id = member.task_id
                AND stalled.source_event_id = member.source_event_id
            LEFT JOIN stalled_cue_acknowledgments AS legacy_stalled ON member.cue_kind = 'in_progress'
                AND legacy_stalled.owner = member.recipient AND legacy_stalled.task_id = member.task_id
                AND legacy_stalled.source_event_id = member.source_event_id
            LEFT JOIN events AS goal ON goal.id = (
                SELECT id FROM events WHERE member.cue_kind LIKE 'goal_%' AND task_id = member.task_id
                AND actor = member.recipient AND action = 'log'
                AND {outcome_key_matches("context", "member.cue_key")}
                AND substr(at, 1, 19) >= substr(member.observed_at, 1, 19)
                ORDER BY id LIMIT 1
            )
            ORDER BY member.id""",
        (*identifiers, *member_args),
    ).fetchall()


def _evidence(kind, at, event_id=None):
    return {"kind": kind, "at": at, "event_id": event_id} if at is not None else None


def _ready_pickup(started_at, event_id, offered_at):
    return _evidence("started", started_at, event_id) or _evidence("opened", offered_at)


def _ticket_ref(row):
    return projects.row_reference({
        "id": row["task_id"], "project_prefix": row["project_prefix"], "project_number": row["project_number"],
    })


def _member(row):
    pickup = (
        _ready_pickup(row["started_at"] or row["legacy_started_at"], row["start_event_id"] or row["legacy_start_id"],
                      row["offered_at"] or (row["next_at"] if row["next_result"] == "offered" else None))
        or _evidence("goal_completed", row["goal_at"], row["goal_event_id"])
        or _evidence("acknowledged", row["acknowledged_at"])
    )
    return {
        "id": row["id"], "project": row["project"], "ticket": row["ticket"],
        "ticket_ref": _ticket_ref(row), "source_event_id": row["source_event_id"],
        "cue_kind": row["cue_kind"], "pickup": pickup,
    }


def listing(db, project, recipient, *, before, limit, principal):
    """Read a page of accepted App deliveries without inferring missing evidence."""
    cursor = _cursor(before)
    member_access, member_args = _member_access(db, project, principal)
    rows = _accepted(db, project, recipient, limit=limit, cursor=cursor, principal=principal,
                     member_access=member_access, member_args=member_args)
    page = rows[:limit]
    if not page:
        return {"items": [], "next_cursor": None}

    envelopes = {}
    for row in page:
        members = []
        if row["task_id"] is not None:
            ticket = _ticket_ref(row)
            members.append({
                "id": None, "project": row["receipt_project"], "ticket": ticket, "ticket_ref": ticket,
                "source_event_id": row["source_event_id"], "cue_kind": "ready",
                "pickup": _ready_pickup(row["started_at"], row["start_event_id"],
                                        row["next_at"] if row["next_result"] == "offered" else None),
            })
        envelopes[row["record_id"], row["actor"]] = {
            "id": row["record_id"], "recipient": {"id": row["actor"], "name": row["name"]},
            "carrier": "raft_app", "accepted_at": row["accepted_at"],
            "requested_delivery": row["requested_delivery"], "effective_delivery": row["effective_delivery"],
            "delivered_at": row["delivery_at"] if members and row["delivery"] == "delivered" else None,
            "member_evidence": "partial", "members": members,
        }
    for row in _members(db, page, member_access, member_args):
        envelope = envelopes[row["receipt_ref"], row["recipient"]]
        envelope["member_evidence"] = "recorded"
        envelope["members"].append(_member(row))
        if row["delivery"] == "delivered" and row["delivery_at"] is not None:
            at = row["delivery_at"]
            envelope["delivered_at"] = min(envelope["delivered_at"] or at, at)
    next_cursor = json.dumps([page[-1]["accepted_at"], page[-1]["id"]], separators=(",", ":"))
    return {"items": list(envelopes.values()), "next_cursor": next_cursor if len(rows) > limit else None}
