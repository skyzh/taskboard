"""Delivery evidence for visible team work, independent of its dependency status."""

from datetime import datetime, timedelta
import json

from tasks_agent_delivery import RUNTIME_FRESHNESS
import tasks_projects as projects


# Allow a sender poll and one runtime readback after the configured retry.
GRACE = timedelta(seconds=10 + 30)


def read(board, current, args, now, limit):
    result = {"status": "unknown", "observed_at": None, "exceptions": []}
    # Scope first, including in the all-project view. Do not use the public
    # owner lanes: they are ranked and truncated before the response is built.
    observations = board.db.execute(f"""
        WITH visible AS ({current}), owners AS (
            SELECT DISTINCT dri FROM visible
            WHERE NOT EXISTS (SELECT 1 FROM project_ring1 WHERE project = visible.project_prefix)
               OR EXISTS (SELECT 1 FROM project_ring1_members
                          WHERE project = visible.project_prefix AND principal = visible.dri)
        )
        SELECT owners.dri, runtime.state, runtime.observed_at, runtime.scan
        FROM owners JOIN board_principals AS p ON p.ledger_key = owners.dri AND p.kind = 'agent'
        LEFT JOIN agent_delivery_enrollments AS e ON e.owner = owners.dri
        LEFT JOIN agent_delivery_runtime AS runtime ON runtime.owner = owners.dri
            AND runtime.enrollment_revision = COALESCE(e.revision, 0)
        WHERE COALESCE(e.mechanism, 'raft_app') = 'raft_app'
        """, args).fetchall()
    scans = {}
    stopped = []
    times = []
    for row in observations:
        if not row["observed_at"]:
            continue
        checked = datetime.fromisoformat(row["observed_at"])
        if checked > now:
            continue
        times.append(checked)
        if now - checked > RUNTIME_FRESHNESS:
            continue
        if row["state"] == "stopped":
            stopped.append(checked)
        elif row["scan"]:
            scan = json.loads(row["scan"])
            at = datetime.fromisoformat(scan["at"])
            if now - RUNTIME_FRESHNESS <= at <= now:
                scans[row["dri"]] = scan
                times.append(at)

    # Match a receipt to the exact current Ready episode. A later Ready
    # return must never inherit an earlier receipt or signed pickup.
    rows = board.db.execute(f"""
        WITH visible AS ({current} AND events.state = 'ready')
        SELECT v.id, v.project_prefix, v.project_number, v.dri, v.event_id, v.at,
               w.observed_at AS receipt_at, w.ticket, w.acceptance, offer.start_event_id
        FROM visible AS v
        LEFT JOIN inbox_wake_members AS w ON w.recipient = v.dri AND w.task_id = v.id
            AND w.project = v.project_prefix AND w.source_event_id = v.event_id
            AND w.cue_kind = 'ready'
        LEFT JOIN inbox_wake_ready_offers AS offer ON offer.member_id = w.id
        ORDER BY v.event_id DESC, w.acceptance, w.observed_at DESC
        """, args)
    complete = bool(scans) and len(scans) == len(observations)
    seen = set()
    for row in rows:
        event = row["event_id"]
        if event in seen:
            continue
        ticket = projects.row_reference(row)
        if row["ticket"] and row["ticket"] != ticket:
            complete = False
            continue
        seen.add(event)
        scan = scans.get(row["dri"])
        if not scan or datetime.fromisoformat(row["at"]) > datetime.fromisoformat(scan["at"]):
            complete = False
        retry = None
        if row["acceptance"] == "accepted":
            if row["start_event_id"] is not None:
                continue
            status, observed = "accepted_awaiting_start", row["receipt_at"]
        elif row["acceptance"] == "unknown":
            # The sender settled a submitted journal without confirmation.
            # Its retry window has ended and there is no scheduled retry.
            if now <= datetime.fromisoformat(row["receipt_at"]) + GRACE:
                complete = False
                continue
            status, observed = "acceptance_unconfirmed", row["receipt_at"]
        else:
            attempt = next((a for a in scan["attempts"] if a["ticket"] == ticket and a["event_id"] == event), None) if scan else None
            if not attempt:
                continue
            # The initial retry includes provider backoff. Allow one poll
            # and one runtime readback before displaying a late attempt.
            deadline = datetime.fromisoformat(attempt["first_retry_at"]) + GRACE
            if now <= deadline:
                complete = False
                continue
            status, observed, retry = "acceptance_unconfirmed", attempt["at"], attempt["retry_at"]
        result["exceptions"].append({"ticket": ticket, "event_id": event, "status": status,
                                     "observed_at": observed, "retry_at": retry})
        if len(result["exceptions"]) == limit:
            break
    if stopped:
        result.update(status="stopped", observed_at=max(stopped).isoformat())
    elif times:
        result["observed_at"] = min(times).isoformat()
        if complete and result["exceptions"]:
            result["status"] = "exceptions"
        elif complete and all(scan["empty"] for scan in scans.values()):
            result["status"] = "no_delivery_due"
    return result
