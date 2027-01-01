"""Measure latency from exact, visible wake evidence in the Stats window."""

import tasks_storage
from datetime import datetime
from math import ceil

from tasks_core import event_time_sql
from tasks_projects import MANAGED_BY
import tasks_ring1 as ring1
from tasks_storage import has_table


def _scope(db, source_project, recipient, project, principal, shared):
    source, source_args = ring1.visibility(db, source_project, principal)
    current, current_args = ring1.visibility(db, "task.project_prefix", principal)
    filters = [source, current]
    args = [*source_args, *current_args]
    if not shared:
        filters.append(f"({recipient} = ? OR {source_project} IN ({MANAGED_BY}))")
        args.extend((principal, principal, principal))
    elif principal is not None:
        # A signed reader receives the same public aggregate even if they can see Ring 1.
        for column in (source_project, "task.project_prefix"):
            public, public_args = ring1.visibility(db, column, None)
            filters.append(public)
            args.extend(public_args)
    if project is not None:
        filters.append(f"{source_project} = ?")
        args.append(project)
    return " AND ".join(filters), args


def _app_members(db, bounds, project, principal, shared=False):
    scope, args = _scope(db, "member.project", "member.recipient", project, principal, shared)
    observed = event_time_sql("member.observed_at")
    # Ready Starts name the exact App member. Other signed outcomes name the
    # cue only, so they cannot distinguish two accepted envelopes for that cue.
    return db.execute(
        f"""
        WITH selected AS (
            SELECT member.*, CASE WHEN member.cue_kind <> 'ready' THEN NOT EXISTS (
                SELECT 1 FROM inbox_wake_members AS other
                WHERE other.recipient = member.recipient AND other.project = member.project
                  AND other.task_id = member.task_id AND other.cue_kind = member.cue_kind
                  AND other.cue_key = member.cue_key AND other.acceptance = 'accepted'
                  AND other.receipt_ref <> member.receipt_ref
            ) ELSE FALSE END AS only_envelope
            FROM inbox_wake_members AS member
            JOIN tasks AS task ON task.id = member.task_id
            WHERE {scope} AND {observed} >= ? AND {observed} < ?
        ), recovery_receipts AS MATERIALIZED (
            -- Audit has no receipt lookup index. Read recovery pairs once rather than rescanning it per member.
            SELECT DISTINCT actor, record_id FROM audit_events
            WHERE record_type = 'app-wake:board' AND operation = 'accept-idle-recovery'
        )
        SELECT member.project, member.recipient, member.cue_kind AS kind, member.cue_key AS cue,
               'raft_app' AS carrier, member.acceptance, member.observed_at AS observed_at,
               CASE WHEN member.cue_kind = 'ready'
                     AND member.cue_key = 'ready:' || CAST(source.id AS TEXT) THEN source.at
                    WHEN member.cue_kind LIKE 'goal_%' THEN run.due_at END AS eligible_at,
               COALESCE(started.at, legacy_start.at, CASE WHEN member.only_envelope THEN
                   COALESCE(stalled.acknowledged_at, legacy_stalled.acknowledged_at, run.started_at)
               END) AS pickup_at,
               CASE WHEN mirror.delivery = 'delivered' THEN mirror.delivery_at
                    WHEN member.only_envelope THEN run.delivered_at END AS delivered_at,
               CASE WHEN mirror.delivery = 'suppressed' THEN 1 ELSE 0 END AS suppressed,
               CASE WHEN delivery.requested_delivery = 'inbox' AND delivery.effective_delivery = 'wake'
                      OR recovery.actor IS NOT NULL THEN 1 ELSE 0 END AS fallback
        FROM selected AS member
        LEFT JOIN events AS source ON source.id = member.source_event_id AND source.task_id = member.task_id
        LEFT JOIN inbox_wake_ready_offers AS offer ON offer.member_id = member.id
        LEFT JOIN events AS started ON started.id = offer.start_event_id
        LEFT JOIN inbox_wake_delivery AS delivery ON delivery.receipt_ref = member.receipt_ref
            AND delivery.recipient = member.recipient
        LEFT JOIN recovery_receipts AS recovery ON recovery.actor = member.recipient
            AND recovery.record_id = member.receipt_ref
        LEFT JOIN wake_log AS mirror ON member.cue_kind = 'ready' AND mirror.source_event_id = source.id
            AND mirror.recipient = member.recipient AND mirror.carrier = 'raft_app'
            AND member.receipt_ref = 'taskboard-inbox-' || mirror.receipt_ref
        LEFT JOIN events AS legacy_start ON legacy_start.id = mirror.start_event_id AND mirror.next_result = 'offered'
        LEFT JOIN inbox_wake_stalled_dispositions AS stalled ON member.cue_kind = 'in_progress'
            AND stalled.recipient = member.recipient AND stalled.task_id = member.task_id
            AND stalled.source_event_id = member.source_event_id
        LEFT JOIN stalled_cue_acknowledgments AS legacy_stalled ON member.cue_kind = 'in_progress'
            AND legacy_stalled.owner = member.recipient AND legacy_stalled.task_id = member.task_id
            AND legacy_stalled.source_event_id = member.source_event_id
        LEFT JOIN goal_outcomes AS goal ON member.cue_kind LIKE 'goal_%' AND goal.legacy_task_id = member.task_id
            AND goal.owner = member.recipient AND goal.project = member.project
        LEFT JOIN goal_outcome_runs AS run ON run.goal_id = goal.goal_id AND run.key = member.cue_key
        """,
        (*args, *bounds),
    )


def _legacy_ready(db, bounds, project, principal, shared):
    scope, args = _scope(db, "task.project_prefix", "wake.recipient", project, principal, shared)
    observed = event_time_sql("COALESCE(wake.acceptance_at, source.at)")
    mirror_at = event_time_sql("member.observed_at", trim_fractional_zeros=True)
    wake_at = event_time_sql("wake.acceptance_at", trim_fractional_zeros=True)
    # A legacy wake does not record its original project. When the task has
    # moved since the Ready event, today's project cannot safely stand in for it.
    # Anchor SQLite's join on the wake log so a project filter does not start
    # by looking for a wake across all its unrelated task events.
    return db.execute(
        f"""
        SELECT task.project_prefix AS project, wake.recipient, 'ready' AS kind,
               'ready:' || CAST(source.id AS TEXT) AS cue, COALESCE(wake.carrier, 'unknown') AS carrier,
               wake.acceptance, COALESCE(wake.acceptance_at, source.at) AS observed_at, source.at AS eligible_at,
               started.at AS pickup_at, CASE WHEN wake.delivery = 'delivered' THEN wake.delivery_at END AS delivered_at,
               CASE WHEN wake.delivery = 'suppressed' THEN 1 ELSE 0 END AS suppressed, 0 AS fallback
        FROM wake_log AS wake
        CROSS JOIN events AS source
        CROSS JOIN tasks AS task
        LEFT JOIN events AS started ON started.id = wake.start_event_id AND wake.next_result = 'offered'
        WHERE source.id = wake.source_event_id AND task.id = source.task_id
          AND {scope} AND {observed} >= ? AND {observed} < ?
          AND NOT EXISTS (
            SELECT 1 FROM events AS move WHERE move.task_id = task.id AND move.id > source.id
              AND {tasks_storage.json_value('move.context', 'audit.action')} = 'move-project'
          )
          AND NOT EXISTS (
            SELECT 1 FROM inbox_wake_members AS member WHERE wake.carrier = 'raft_app'
              AND member.recipient = wake.recipient AND member.source_event_id = wake.source_event_id
              AND member.cue_kind = 'ready'
              AND (member.receipt_ref = 'taskboard-inbox-' || wake.receipt_ref OR
                   (wake.acceptance = 'unknown' AND wake.receipt_ref IS NULL
                    AND member.acceptance = 'unknown' AND {mirror_at} = {wake_at}))
          )
        """,
        (*args, *bounds),
    )


def _external_ready(db, bounds, project, principal, shared):
    if not has_table(db, "external_wake_reports"):
        return ()
    scope, args = _scope(db, "report.project", "report.recipient", project, principal, shared)
    at = "COALESCE(report.acceptance_at, report.delivery_at)"
    observed = event_time_sql(at)
    return db.execute(
        f"""
        SELECT report.project, report.recipient, 'ready' AS kind,
               'ready:' || CAST(source.id AS TEXT) AS cue, report.carrier,
               COALESCE(report.acceptance, 'unknown') AS acceptance,
               {at} AS observed_at, source.at AS eligible_at,
               NULL AS pickup_at, report.delivery_at AS delivered_at, 0 AS suppressed, 0 AS fallback
        FROM external_wake_reports AS report
        JOIN events AS source ON source.id = report.source_event
        JOIN tasks AS task ON task.id = source.task_id
        WHERE {scope} AND {observed} >= ? AND {observed} < ?
        """,
        (*args, *bounds),
    )


def _legacy_goals(db, bounds, project, principal, shared):
    scope, args = _scope(db, "task.project_prefix", "receipt.recipient", project, principal, shared)
    observed = event_time_sql("receipt.observed_at")
    # The legacy goal receipt has no source project. A later move makes attribution ambiguous.
    if shared:
        scope += f""" AND NOT EXISTS (
            SELECT 1 FROM events AS move WHERE move.task_id = task.id
              AND {event_time_sql('move.at')} >= {observed}
              AND {tasks_storage.json_value('move.context', 'audit.action')} = 'move-project'
        )"""
    return db.execute(
        f"""
        SELECT task.project_prefix AS project, receipt.recipient,
               CASE WHEN run.action = 'review' OR receipt.occurrence_key LIKE 'review:%'
                        OR receipt.occurrence_key LIKE 'final-review:%'
                    THEN 'goal_review' WHEN receipt.occurrence_key LIKE 'advance:%' THEN 'goal_advance'
                    ELSE 'goal_explore' END AS kind,
               receipt.occurrence_key AS cue, 'raft_app' AS carrier,
               CASE WHEN receipt.acceptance = 'unsendable' THEN 'unknown' ELSE receipt.acceptance END AS acceptance,
               receipt.observed_at, run.due_at AS eligible_at, run.started_at AS pickup_at, run.delivered_at,
               CASE WHEN receipt.acceptance = 'unsendable' THEN 1 ELSE 0 END AS suppressed, 0 AS fallback
        FROM goal_wake_receipts AS receipt
        JOIN tasks AS task ON task.id = receipt.task_id
        LEFT JOIN goal_outcomes AS goal ON goal.legacy_task_id = task.id
            AND goal.project = task.project_prefix AND goal.owner = receipt.recipient
        LEFT JOIN goal_outcome_runs AS run ON run.goal_id = goal.goal_id AND run.key = receipt.occurrence_key
        WHERE {scope} AND {observed} >= ? AND {observed} < ?
          AND NOT EXISTS (
            SELECT 1 FROM inbox_wake_members AS member WHERE member.task_id = receipt.task_id
              AND member.recipient = receipt.recipient AND member.cue_key = receipt.occurrence_key
          )
        """,
        (*args, *bounds),
    )


def _time(value):
    return datetime.fromisoformat(value) if value else None


def _milliseconds(start, end, cutoff):
    stop = _time(end)
    if start is not None and stop is not None and start <= stop < cutoff:
        return round((stop - start).total_seconds() * 1000, 3)
    return None


def _distribution(values):
    values.sort()
    count = len(values)
    return {
        "samples": count,
        "p50_ms": values[ceil(count / 2) - 1] if count else None,
        "p95_ms": values[ceil(count * 0.95) - 1] if count else None,
    }


_INTERVALS = ("eligible_to_acceptance", "acceptance_to_pickup", "acceptance_to_delivery")
_ACCEPTANCE = ("accepted", "rejected", "pending", "unknown")


def snapshot(db, start, end, *, project, principal, shared=False, bucket_seconds=None):
    """Use one logical cue per carrier, and only pair timestamps from one receipt."""
    bounds = (start[:-1], end[:-1])
    cutoff = _time(end)
    origin = _time(start)
    cues = {}
    for source in (_app_members, _legacy_ready, _external_ready, _legacy_goals):
        shared_external = shared and source is _external_ready
        for row in source(db, bounds, project, principal, shared):
            # Keep the source carrier through retry deduplication before grouping the response.
            group_carrier = "external" if shared_external else row["carrier"]
            key = (row["project"], row["recipient"], row["kind"], row["cue"], row["carrier"], group_carrier)
            cues.setdefault(key, []).append(row)

    groups = {}
    for (_, _, kind, _, _, carrier), observations in cues.items():
        group = groups.setdefault((carrier, kind), {
            "carrier": carrier, "kind": kind, "cues": 0, "suppressed": 0, "delivery_observed": 0,
            "acceptance": dict.fromkeys(_ACCEPTANCE, 0),
            "pickup": {"linked": 0, "manual": None, "fallback": 0, "unknown": 0},
            "intervals": {name: [] for name in _INTERVALS},
        })
        observations.sort(key=lambda row: _time(row["observed_at"]))
        accepted = [row for row in observations if row["acceptance"] == "accepted"]
        group["cues"] += 1
        group["acceptance"]["accepted" if accepted else observations[-1]["acceptance"]] += 1
        group["delivery_observed"] += int(any(row["delivered_at"] for row in observations))
        group["suppressed"] += int(any(row["suppressed"] for row in observations)
                                   and not any(row["delivered_at"] or row["pickup_at"] for row in observations))

        eligible = pickup = delivery = None
        accepted_at = {}
        pickup_mode = "unknown"
        for row in accepted:
            at = _time(row["observed_at"])
            if eligible is None:
                accepted_at["eligible_to_acceptance"] = at
                eligible = _milliseconds(_time(row["eligible_at"]), row["observed_at"], cutoff)
            if pickup is None:
                accepted_at["acceptance_to_pickup"] = at
                pickup = _milliseconds(at, row["pickup_at"], cutoff)
                if pickup is not None:
                    pickup_mode = "fallback" if row["fallback"] else "linked"
            if delivery is None:
                accepted_at["acceptance_to_delivery"] = at
                delivery = _milliseconds(at, row["delivered_at"], cutoff)
        group["pickup"][pickup_mode] += 1
        for name, sample in zip(_INTERVALS, (eligible, pickup, delivery), strict=True):
            if sample is not None:
                group["intervals"][name].append(sample)
                if bucket_seconds:
                    index = int((accepted_at[name] - origin).total_seconds() // bucket_seconds)
                    series = group.setdefault("series", {}).setdefault(name, {})
                    series.setdefault(index, []).append(sample)

    if bucket_seconds:
        for group in groups.values():
            for name, buckets in group.get("series", {}).items():
                group["series"][name] = [
                    {"index": index, **_distribution(values)} for index, values in sorted(buckets.items())
                ]

    return {"groups": [
        {**group, "intervals": {name: _distribution(values) for name, values in group["intervals"].items()}}
        for _, group in sorted(groups.items())
    ]}
