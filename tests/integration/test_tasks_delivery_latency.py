"""Verify delivery and pickup counts from exact signed evidence on both ledgers."""

from contextlib import closing
from datetime import datetime
from unittest.mock import patch

from taskboard_server.inbox_batch import BatchMember
import tasks_audit as audit
from tasks_core import import_notification_on
from tasks_delivery_latency import _app_members
import tasks_goal_wake_receipts as goal_receipts
from tasks_notification_log import WAKE_SCHEMA
import tasks_projects as projects
import tasks_ring1 as ring1
from tasks_storage import write
import tasks_wake_members as members
import test_tasks_service as service


def replay_delivery_latency(test, board, app, connect):
    owner, owner_id = board.login(app, "Avery")
    viewer, _ = board.login(app, "Blake")
    manager, manager_id = board.login(app, "Sam")
    now = "2030-04-01T19:00:00Z"
    endpoint = "/api/v1/stats"

    def ready(project):
        ticket = board.action(owner, "create-task", {
            "project": project, "title": "Verify sample delivery", "step": "Read the receipt.",
        })["receipt"].split()[0]
        return board.task_event(owner, ticket)

    def batch(db, envelope, sources, at, acceptance="accepted", delivery=None):
        members.record(db, recipient=owner_id, envelope=envelope, acceptance=acceptance, at=at, delivery=delivery,
                       members=[BatchMember("ready", source["task"], f"ready:{source['event']}",
                                            projects.resolve(db, source["task"]), source["event"], source["at"])
                                for source in sources])

    def read(client, project=None, status=200, through="2030-04-01T19:10:00Z"):
        with patch("tasks_stats.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime.fromisoformat(through)
            return board.call(client, endpoint, query_string={
                "period": "hour", **({"project": project} if project else {}),
            }, status=status).json

    with patch("tasks_core.timestamp", side_effect=lambda: now):
        with closing(connect()) as db, write(db):
            projects.register(db, "LAB", "Restricted fixture", owner_id)
            projects.set_owner(db, "T", manager_id, True)
            ring1.mark_private(db, "LAB", [owner_id])
        first, unknown, hidden, external, delivered_only = (
            ready(project) for project in ("T", "T", "LAB", "T", "T")
        )
        standing = board.action(owner, "save-goal", {
            "kind": "standing", "summary": "Verify sample goal waits.",
        })["ticket"]
        reference = "a" * 64
        envelope = "taskboard-inbox-" + reference
        retry = "taskboard-inbox-" + "b" * 64
        accepted = "2030-04-01T19:00:16.258592Z"
        later = "2030-04-01T19:00:30.000000Z"
        with closing(connect()) as db, write(db):
            batch(db, envelope, (first, hidden), accepted)
            batch(db, retry, (first,), later, delivery=("inbox", "wake", "[]"))
            for _ in range(2):
                audit.record(db, scope="private", actor=owner_id, operation="accept-idle-recovery",
                             record_type="app-wake:board", record_id=envelope, at=accepted)
            members.record(db, recipient=owner_id, envelope="taskboard-inbox-" + "c" * 64,
                           acceptance="unknown", at=later, members=[
                BatchMember("ready", unknown["task"], f"ready:{unknown['event']}:99:100",
                            projects.resolve(db, unknown["task"]), unknown["event"], unknown["at"]),
            ])
            members.open_ready_offer(db, members.ready_member(db, members.member_id(retry, 0), owner_id), later)
            for source, attempt, carrier, sent, delivered_at in (
                (external, "fixture-1", "fixture_carrier", later, "2030-04-01T19:00:40Z"),
                (delivered_only, "fixture-2", "fixture_carrier", None, "2030-04-01T19:00:40Z"),
                (external, "fixture-3", "other_carrier", "2030-04-01T19:00:44Z", "2030-04-01T19:00:55Z"),
                (external, "fixture-4", "fixture_carrier", "2030-04-01T19:00:53Z", "2030-04-01T19:01:05Z"),
            ):
                db.execute("""INSERT INTO external_wake_reports
                              (recipient, attempt_id, project, ticket, source_event, carrier,
                               acceptance, acceptance_at, delivery_at)
                              VALUES (?, ?, 'T', ?, ?, ?, ?, ?, ?)""",
                           (owner_id, attempt, source["task"], source["event"], carrier,
                            "accepted" if sent else None, sent, delivered_at))
            goal = projects.resolve(db, standing)
            goal_receipts.record_in_transaction(
                db, owner_id, f"final-review:{standing}:2030-04-01", goal, acceptance="unsendable",
                attempts=1, first_attempt=1, retry_at=1, renewed=False, observed_at=later,
            )
        now = "2030-04-01T19:01:07Z"
        board.action(owner, "advance-task", {
            "id": first["task"], "transition": "start", "note": "Check the exact wake.",
            "wake_member": members.member_id(retry, 0),
        })
        with closing(connect()) as db:
            import_notification_on(db, {
                "schema": WAKE_SCHEMA, "recipient": owner_id, "source": first, "observations": {
                    "acceptance": {"status": "accepted", "at": accepted},
                    "delivery": {"status": "delivered", "at": "2030-04-01T19:00:20Z"},
                    "receipt_ref": reference, "carrier": "raft_app",
                },
            })
            import_notification_on(db, {
                "schema": WAKE_SCHEMA, "recipient": owner_id, "source": unknown, "observations": {
                    "acceptance": {"status": "unknown", "at": "2030-04-01T19:00:30Z"},
                    "carrier": "raft_app",
                },
            })
        started = board.task_event(owner, first["task"])
        with closing(connect()) as db, write(db):
            stalled = BatchMember("in_progress", first["task"], f"in_progress:{started['event']}",
                                  projects.resolve(db, first["task"]), started["event"], None)
            for receipt, time, delivery in (
                ("d", "2030-04-01T19:03:10Z", None),
                ("e", "2030-04-01T19:05:00Z", ("inbox", "wake", "[]")),
            ):
                members.record(db, recipient=owner_id, envelope="taskboard-inbox-" + receipt * 64,
                               acceptance="accepted", at=time, members=[stalled], delivery=delivery)
        now = "2030-04-01T19:06:01Z"
        board.action(owner, "acknowledge-stalled-cue", {
            "id": first["task"], "event": str(started["event"]),
        })

    with closing(connect()) as db:
        matching = [row for row in _app_members(
            db, ("2030-04-01T18:10:00", "2030-04-01T19:10:00"), "T", owner_id,
        ) if row["cue"] == f"ready:{first['event']}" and row["observed_at"] == accepted]
    test.assertEqual([row["fallback"] for row in matching], [1])

    overview = read(owner, "T")
    data = overview["delivery_latency"]
    bounds = {"from": overview["from"], "to": overview["to"]}

    def signed(client, status=200, **scope):
        result = board.action(client, "stats-delivery-latency", query_string={**bounds, **scope}, status=status)
        return {key: value for key, value in result.items() if key != "next_step"}

    test.assertEqual(signed(owner, project="T"), {"project": "T", **bounds, **data})
    test.assertEqual(signed(owner, scope="all"), {"project": None, **bounds, **read(owner)["delivery_latency"]})
    test.assertEqual(signed(viewer, project="T"), {"project": "T", **bounds, "groups": []})
    signed(viewer, project="LAB", status=404)
    signed(owner, project="T", scope="all", status=400)
    signed(app.test_client(), project="T", status=401)
    board.action(owner, "stats-delivery-latency", query_string={**bounds, "from": bounds["to"]}, status=400)
    groups = {(group["carrier"], group["kind"]): group for group in data["groups"]}
    app_ready = groups["raft_app", "ready"]
    test.assertEqual(app_ready["cues"], 2)
    test.assertEqual(app_ready["acceptance"], {"accepted": 1, "unknown": 1, "pending": 0, "rejected": 0})
    test.assertEqual(app_ready["pickup"], {"linked": 0, "manual": None, "fallback": 1, "unknown": 1})
    test.assertEqual(app_ready["delivery_observed"], 1)
    test.assertEqual(app_ready["intervals"], {
        "eligible_to_acceptance": {"samples": 1, "p50_ms": 16258.592, "p95_ms": 16258.592},
        "acceptance_to_pickup": {"samples": 1, "p50_ms": 37000.0, "p95_ms": 37000.0},
        "acceptance_to_delivery": {"samples": 1, "p50_ms": 3741.408, "p95_ms": 3741.408},
    })
    provider = groups["fixture_carrier", "ready"]
    test.assertEqual(provider["cues"], 2)
    test.assertEqual(provider["delivery_observed"], 2)
    test.assertEqual(provider["intervals"]["acceptance_to_delivery"]["samples"], 1)
    test.assertEqual(provider["intervals"]["acceptance_to_pickup"], {"samples": 0, "p50_ms": None, "p95_ms": None})
    test.assertEqual(groups["other_carrier", "ready"]["cues"], 1)
    test.assertEqual(groups["raft_app", "goal_review"]["suppressed"], 1)
    stalled = groups["raft_app", "in_progress"]
    test.assertEqual(stalled["cues"], 1)
    test.assertEqual(stalled["pickup"], {"linked": 0, "manual": None, "fallback": 0, "unknown": 1})
    test.assertEqual(stalled["intervals"]["acceptance_to_pickup"]["samples"], 0)
    test.assertEqual(read(manager)["delivery_latency"], data)
    test.assertEqual(read(viewer)["delivery_latency"], {"groups": []})
    test.assertEqual(read(owner, "LAB")["delivery_latency"]["groups"][0]["cues"], 1)
    read(viewer, "LAB", status=404)
    public_viewer = app.test_client()
    public = read(public_viewer, "T")
    test.assertNotIn("delivery_latency", public)
    shared = {"groups": [
        {
            "carrier": "external", "kind": "ready", "cues": 3, "suppressed": 0, "delivery_observed": 3,
            "acceptance": {"accepted": 2, "unknown": 1, "pending": 0, "rejected": 0},
            "pickup": {"linked": 0, "manual": None, "fallback": 0, "unknown": 3},
            "intervals": {
                "eligible_to_acceptance": {"samples": 2, "p50_ms": 30000.0, "p95_ms": 44000.0},
                "acceptance_to_pickup": {"samples": 0, "p50_ms": None, "p95_ms": None},
                "acceptance_to_delivery": {"samples": 2, "p50_ms": 10000.0, "p95_ms": 11000.0},
            },
        },
        groups["raft_app", "goal_review"],
        stalled,
        app_ready,
    ]}
    test.assertEqual(public["shared_delivery_latency"], shared)

    def readings(client, series, project="T", status=200, period="hour"):
        return board.call(client, endpoint + "/readings", query_string={
            **bounds, "project": project, "period": period, "series": series,
        }, status=status).json

    for client, series, expected in ((public_viewer, "shared", shared), (owner, "scoped", data)):
        expanded = readings(client, series)
        for group in expanded["groups"]:
            buckets = group.pop("series", {})
            for name, interval in group["intervals"].items():
                points = buckets.get(name, [])
                test.assertEqual(sum(point["samples"] for point in points), interval["samples"])
                for point in points:
                    test.assertIn(point.pop("index"), range(12))
                    if len(points) == 1:
                        test.assertEqual(point, interval)
        test.assertEqual(expanded, expected)
    readings(public_viewer, "scoped", status=404)
    readings(owner, "shared", project="LAB", status=404)
    readings(viewer, "scoped", project="LAB", status=404)
    readings(owner, "scoped", period="week", status=400)
    for client in (owner, viewer, manager):
        test.assertEqual(read(client, "T")["shared_delivery_latency"], shared)
        test.assertEqual(read(client)["shared_delivery_latency"], shared)
    test.assertEqual(read(public_viewer)["shared_delivery_latency"], shared)
    test.assertEqual(read(public_viewer, "T", through="2030-04-01T20:10:00Z")["shared_delivery_latency"],
                     {"groups": []})
    test.assertNotIn("shared_delivery_latency", read(owner, "LAB"))
    read(public_viewer, "LAB", status=404)


class DeliveryLatencyTest(service.BackendTestCase):
    def test_stats_scope_and_exact_latency_pairs(self):
        board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)
        app = board.app(portal_reader=True, external_agent_pilot=True,
                        project_admin_subject=board.provider.people["Sam"]["sub"])
        replay_delivery_latency(self, board, app, board.connect)
