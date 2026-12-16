"""Durable, recipient-bound history of exact Inbox envelope members."""

from datetime import datetime, timezone
import json
import re

from tasks_goal_wake_receipts import outcome_key_matches
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage

READY_MEMBER = re.compile(r"taskboard-inbox-[0-9a-f]{64}:[0-9]{6}")
UNAVAILABLE_READY = "This exact Ready wake is unavailable. Check your signed Inbox or retry after acceptance is recorded."

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS inbox_wake_members (
        id TEXT PRIMARY KEY,
        recipient TEXT NOT NULL REFERENCES board_principals (ledger_key),
        project TEXT NOT NULL REFERENCES projects (prefix),
        task_id BIGINT NOT NULL REFERENCES tasks (id),
        ticket TEXT NOT NULL,
        cue_kind TEXT NOT NULL,
        cue_key TEXT NOT NULL,
        source_event_id BIGINT,
        receipt_ref TEXT NOT NULL,
        acceptance TEXT NOT NULL CHECK (acceptance IN ('accepted', 'unknown')),
        observed_at TEXT NOT NULL,
        presence_gate TEXT,
        presence_observed_at TEXT
    )""",
    """CREATE INDEX IF NOT EXISTS inbox_wake_members_recipient_history
       ON inbox_wake_members (recipient, project, observed_at, id)""",
    """CREATE INDEX IF NOT EXISTS inbox_wake_members_receipt
       ON inbox_wake_members (receipt_ref, recipient, source_event_id)""",
    """CREATE INDEX IF NOT EXISTS inbox_wake_members_ready_match
       ON inbox_wake_members (recipient, source_event_id, cue_kind)""",
    """CREATE INDEX IF NOT EXISTS inbox_wake_members_goal_match
       ON inbox_wake_members (recipient, task_id, cue_key)""",
    """CREATE TABLE IF NOT EXISTS inbox_wake_delivery (
        recipient TEXT NOT NULL REFERENCES board_principals (ledger_key),
        receipt_ref TEXT NOT NULL,
        requested_delivery TEXT,
        effective_delivery TEXT,
        delivery_warnings TEXT NOT NULL,
        PRIMARY KEY (recipient, receipt_ref)
    )""",
    """CREATE TABLE IF NOT EXISTS inbox_wake_ready_offers (
        member_id TEXT PRIMARY KEY REFERENCES inbox_wake_members (id),
        offered_at TEXT NOT NULL,
        start_event_id BIGINT UNIQUE REFERENCES events (id)
    )""",
    """CREATE TABLE IF NOT EXISTS inbox_wake_stalled_dispositions (
        recipient TEXT NOT NULL REFERENCES board_principals (ledger_key),
        task_id BIGINT NOT NULL REFERENCES tasks (id),
        source_event_id BIGINT NOT NULL REFERENCES events (id),
        acknowledged_at TEXT NOT NULL,
        PRIMARY KEY (recipient, task_id, source_event_id)
    )""",
)


def ensure_schema(db):
    for statement in SCHEMA:
        db.execute(statement)
    columns = tasks_storage.table_columns(db, "inbox_wake_members")
    for field in ("presence_gate", "presence_observed_at"):
        if field not in columns:
            db.execute(f"ALTER TABLE inbox_wake_members ADD COLUMN {field} TEXT")


def member_id(envelope, position):
    return f"{envelope}:{position:06d}"


def journal_delivery(state, envelope):
    if not tasks_storage.has_table(state, "inbox_batch_delivery"):
        return None
    row = state.execute(
        """SELECT requested_delivery, effective_delivery, delivery_warnings
           FROM inbox_batch_delivery WHERE event_key = ?""", (envelope,),
    ).fetchone()
    return tuple(row) if row is not None else None


def record(db, *, recipient, envelope, members, acceptance, at, presence=None, delivery=None):
    at = datetime.fromisoformat(at).astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    presence_gate, presence_observed_at = presence if presence is not None else (None, None)
    changed = False
    for position, member in enumerate(members):
        if member is None:
            continue
        project = projects.identifier(member.ticket)[0]
        result = db.execute(
            """INSERT INTO inbox_wake_members (
                id, recipient, project, task_id, ticket, cue_kind, cue_key, source_event_id, receipt_ref, acceptance,
                observed_at, presence_gate, presence_observed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (id) DO UPDATE SET
                presence_gate = excluded.presence_gate, presence_observed_at = excluded.presence_observed_at
            WHERE inbox_wake_members.presence_gate IS NULL AND excluded.presence_gate IS NOT NULL
              AND inbox_wake_members.acceptance = 'accepted' AND excluded.acceptance = 'accepted'
              AND inbox_wake_members.recipient = excluded.recipient AND inbox_wake_members.project = excluded.project
              AND inbox_wake_members.task_id = excluded.task_id AND inbox_wake_members.ticket = excluded.ticket
              AND inbox_wake_members.cue_kind = excluded.cue_kind AND inbox_wake_members.cue_key = excluded.cue_key
              AND inbox_wake_members.receipt_ref = excluded.receipt_ref
              AND COALESCE(inbox_wake_members.source_event_id, 0) = COALESCE(excluded.source_event_id, 0)""",
            (member_id(envelope, position), recipient, project, member.task_id, member.ticket, member.kind,
             member.key, member.source_event, envelope, acceptance, at, presence_gate, presence_observed_at),
        )
        changed |= bool(result.rowcount)
    if delivery is not None and acceptance == "accepted" and any(member is not None for member in members):
        result = db.execute(
            """INSERT INTO inbox_wake_delivery VALUES (?, ?, ?, ?, ?)
               ON CONFLICT (recipient, receipt_ref) DO NOTHING""",
            (recipient, envelope, *delivery),
        )
        changed |= bool(result.rowcount)
    return changed


def import_confirmed(db, state, scope, envelope):
    """Import one stopped sender journal only when an exact board acceptance exists."""
    from taskboard_server.inbox_batch import BatchMember
    import tasks_core as ledger

    journal = state.execute(
        "SELECT members, acceptance FROM inbox_batch_history WHERE event_key = ?", (envelope,),
    ).fetchone()
    saved = state.execute("SELECT * FROM sender WHERE singleton = 1").fetchone()
    if journal is None or journal["acceptance"] != "accepted" or saved is None:
        raise ValueError("Choose an existing accepted batch in the original sender journal.")
    with tasks_storage.write(db):
        current = scope.binding(db)
        fields = ("ledger", "board", "server", "recipient", "owner", "app")
        if current != tuple(saved[field] for field in fields):
            raise ValueError("The original sender journal has a different board or recipient binding.")
        owner = saved["owner"]
        receipt = db.execute(
            """SELECT at FROM audit_events WHERE actor = ? AND record_type = ?
               AND operation = 'accept-app-wake' AND record_id = ?""",
            (owner, f"app-wake:{scope.project}", envelope),
        ).fetchone()
        if receipt is None:
            raise ValueError("This sender journal has no exact board acceptance.")
        members = [BatchMember(**member) for member in json.loads(journal["members"])]
        for member in members:
            if projects.identifier(member.ticket)[0] != scope.project or not ring1.visible(db, scope.project, owner):
                raise ValueError("A journal member is outside the selected recipient and project.")
        presence = state.execute(
            "SELECT gate, observed_at FROM inbox_batch_presence WHERE event_key = ?", (envelope,),
        ).fetchone() if tasks_storage.has_table(state, "inbox_batch_presence") else None
        changed = record(db, recipient=owner, envelope=envelope, members=members, acceptance="accepted",
                         at=receipt["at"], presence=tuple(presence) if presence is not None else None,
                         delivery=journal_delivery(state, envelope))
        if changed:
            ledger.bump_revision(db, scope.project)
        return len(members), changed


def acknowledge_stalled(db, recipient, task_id, source_event, at):
    result = db.execute(
        """INSERT INTO inbox_wake_stalled_dispositions VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING""",
        (recipient, task_id, source_event, at),
    )
    return bool(result.rowcount)


def ready_member(db, reference, owner):
    source_visible, source_args = ring1.visibility(db, "w.project", owner)
    current_visible, current_args = ring1.visibility(db, "tasks.project_prefix", owner)
    member = db.execute(
        f"""SELECT w.*, offer.offered_at, offer.start_event_id
            FROM inbox_wake_members AS w
            JOIN tasks ON tasks.id = w.task_id
            LEFT JOIN inbox_wake_ready_offers AS offer ON offer.member_id = w.id
            WHERE w.id = ? AND w.recipient = ? AND w.cue_kind = 'ready'
              AND w.acceptance = 'accepted' AND {source_visible} AND {current_visible}""",
        (reference, owner, *source_args, *current_args),
    ).fetchone()
    return member if member is not None and projects.current_cue(
        db, member["project"], member["observed_at"], event=member["source_event_id"],
    ) else None


def matches_ready_ticket(member, task, owner):
    return (task is not None and task["id"] == member["task_id"] and task["dri"] == owner
            and projects.row_project(task) == member["project"] and projects.row_reference(task) == member["ticket"])


def require_current_ready(member, task, owner):
    if (not matches_ready_ticket(member, task, owner) or task["state"] != "ready"
            or task["event_id"] != member["source_event_id"]):
        raise ValueError("This Ready offer has changed. Check your signed Inbox for current work.")


def open_ready_offer(db, member, at):
    return bool(db.execute(
        """INSERT INTO inbox_wake_ready_offers (member_id, offered_at) VALUES (?, ?)
           ON CONFLICT (member_id) DO NOTHING""", (member["id"], at),
    ).rowcount)


def start_offer(db, reference, task, owner):
    member = ready_member(db, reference, owner)
    if member is None or not matches_ready_ticket(member, task, owner):
        raise ValueError(UNAVAILABLE_READY)
    if member["start_event_id"] is None:
        require_current_ready(member, task, owner)
        if member["offered_at"] is None:
            raise ValueError(f"Open this Ready offer before starting work. Run tasks --shared next --wake-member {reference}")
    return member


def record_ready_start(db, reference, event):
    db.execute("UPDATE inbox_wake_ready_offers SET start_event_id = ? WHERE member_id = ?", (event, reference))


def ready_history(db, project, recipient, task_id, *, before, limit):
    page = listing(db, project, recipient, before=before, limit=limit, principal=recipient,
                   cue_kinds=("ready",), task_id=task_id)
    fields = (
        "id", "project", "ticket", "source_event_id", "source_at", "receipt_ref",
        "acceptance", "observed_at", "accepted_at", "offered_at", "start_event_id", "started_at",
        "presence_gate", "presence_observed_at",
        "requested_delivery", "effective_delivery", "delivery_warnings",
    )
    return {**page, "items": [{key: row[key] for key in fields if key in row} for row in page["items"]]}


def listing(db, project, recipient, *, before, limit, principal, cue_kinds=(), hide_requests=False,
            ready_offers_only=False, task_id=None, dri_group=None):
    source_visible, source_args = ring1.visibility(db, "w.project", principal)
    current_visible, current_args = ring1.visibility(db, "tasks.project_prefix", principal)
    filters = [source_visible, current_visible]
    args = [*source_args, *current_args]
    projects.filter_dri_group(filters, args, dri_group, "w.project", "w.recipient")
    sort_at = "w.observed_at"
    if project is not None:
        filters.append("w.project = ?")
        args.append(project)
    if recipient is not None:
        filters.append("w.recipient = ?")
        args.append(recipient)
    if task_id is not None:
        filters.append("w.task_id = ?")
        args.append(task_id)
    if cue_kinds:
        filters.append(f"w.cue_kind IN ({', '.join('?' for _ in cue_kinds)})")
        args.extend(cue_kinds)
    if ready_offers_only:
        sort_at = "CASE WHEN w.cue_kind = 'ready' THEN COALESCE(source.at, w.observed_at) ELSE w.observed_at END"
        filters.append("""(w.cue_kind <> 'ready' OR (offer.member_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM wake_log AS legacy_wake
            WHERE legacy_wake.source_event_id = w.source_event_id AND legacy_wake.recipient = w.recipient
              AND legacy_wake.carrier = 'raft_app'
              AND w.receipt_ref = 'taskboard-inbox-' || legacy_wake.receipt_ref
        )))""")
    if hide_requests:
        filters.append("NOT EXISTS (SELECT 1 FROM peer_asks WHERE peer_asks.task_id = w.task_id)")
    if before is not None:
        try:
            cursor = json.loads(before)
            if not isinstance(cursor, list) or len(cursor) != 2 or not all(isinstance(part, str) for part in cursor):
                raise ValueError
        except ValueError:
            raise ValueError("Use the cursor returned by wake-member history.") from None
        filters.append(f"({sort_at}, w.id) < (?, ?)")
        args.extend(cursor)
    rows = db.execute(
        f"""SELECT w.*, p.name, p.subject, source.at AS source_at, {sort_at} AS sort_at,
                   offer.offered_at, started.id AS start_event_id, started.at AS started_at,
                   delivery.requested_delivery, delivery.effective_delivery, delivery.delivery_warnings,
                   COALESCE(stalled.acknowledged_at, legacy.acknowledged_at, goal.at) AS disposition_at,
                   goal.id AS disposition_event_id
            FROM inbox_wake_members AS w
            JOIN tasks ON tasks.id = w.task_id
            JOIN board_principals AS p ON p.ledger_key = w.recipient
            LEFT JOIN inbox_wake_delivery AS delivery
                ON delivery.recipient = w.recipient AND delivery.receipt_ref = w.receipt_ref
            LEFT JOIN events AS source ON source.id = w.source_event_id
            LEFT JOIN inbox_wake_ready_offers AS offer ON offer.member_id = w.id
            LEFT JOIN events AS started ON started.id = offer.start_event_id
            LEFT JOIN inbox_wake_stalled_dispositions AS stalled
                ON w.cue_kind = 'in_progress' AND stalled.recipient = w.recipient
                AND stalled.task_id = w.task_id AND stalled.source_event_id = w.source_event_id
            LEFT JOIN stalled_cue_acknowledgments AS legacy
                ON w.cue_kind = 'in_progress' AND legacy.owner = w.recipient
                AND legacy.task_id = w.task_id AND legacy.source_event_id = w.source_event_id
            LEFT JOIN events AS goal ON goal.id = (
                SELECT id FROM events WHERE w.cue_kind LIKE 'goal_%' AND task_id = w.task_id
                AND actor = w.recipient AND action = 'log' AND {outcome_key_matches("context", "w.cue_key")}
                ORDER BY id LIMIT 1
            )
            WHERE {' AND '.join(filters)}
            ORDER BY sort_at DESC, w.id DESC LIMIT ?""",
        (*args, limit + 1),
    ).fetchall()
    items = [{
        "id": row["id"], "project": row["project"], "ticket": row["ticket"],
        "recipient": {"id": row["subject"], "name": row["name"]},
        "carrier": "raft_app", "acceptance": row["acceptance"], "observed_at": row["observed_at"],
        "accepted_at": row["observed_at"] if row["acceptance"] == "accepted" else None,
        "presence_gate": row["presence_gate"], "presence_observed_at": row["presence_observed_at"],
        **({
            "requested_delivery": row["requested_delivery"], "effective_delivery": row["effective_delivery"],
            "delivery_warnings": json.loads(row["delivery_warnings"]),
        } if row["delivery_warnings"] is not None else {}),
        "receipt_ref": row["receipt_ref"], "cue_kind": row["cue_kind"], "cue_key": row["cue_key"],
        "source_event_id": row["source_event_id"], "source_ref": row["ticket"],
        "disposition_at": row["disposition_at"], "disposition_event_id": row["disposition_event_id"],
        **({"source_at": row["source_at"], "offered_at": row["offered_at"],
            "start_event_id": row["start_event_id"], "started_at": row["started_at"]}
           if row["offered_at"] is not None or task_id is not None else {}),
        "sort_key": [row["sort_at"], row["id"]],
    } for row in rows[:limit]]
    return {"items": items, "next_cursor": json.dumps(items[-1]["sort_key"]) if len(rows) > limit else None}
