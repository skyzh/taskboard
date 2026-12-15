"""Replay an explicit Ready pickup through the recipient's signed Inbox."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from unittest.mock import patch

from taskboard_server.inbox_batch import BatchMember
from taskboard_server.inbox_wake import inbox_wake_items
import tasks_core as ledger
import tasks_notification_log as notifications
import tasks_projects as projects
from tasks_queries import BoardQueries
import tasks_ring1 as ring1
from tasks_storage import Postgres, write
import tasks_wake_members as members
import test_tasks_service as fixtures


def replay_ready_pickup(test, board, app, connect):
    owner_client, owner = board.login(app, "Avery")
    other_client, other = board.login(app, "Blake")
    human_client, _ = board.login(app, "Sam")
    board.provider.issued.discard("Avery")
    retry_client, retry_owner = board.login(app, "Avery")
    test.assertEqual(retry_owner, owner)
    with closing(connect()) as db, write(db):
        projects.register(db, "LAB", "Restricted work", owner)
        projects.register(db, "OPS", "Other project", owner)
        projects.set_owner(db, "T", owner, True)
        ring1.mark_private(db, "LAB", (owner,))

    guidance = "Review the assigned fixture before starting."
    expected_prompt = {"key": "ready-pickup", "project": "T", "source": "project", "prompt": guidance}
    board.call(owner_client, "/api/v1/projects/T/field-guidance", method="PUT",
               json={"prompt": "ready-pickup", "guidance": guidance})

    def create(project="T"):
        receipt = board.action(owner_client, "create-task", {
            "title": "Review the example", "step": "Read the fixture.", "project": project,
        })
        return receipt["receipt"].split()[0]

    def accept(ticket, marker, *, canonical=True, acceptance="accepted", accepted_at=None, presence=None):
        with closing(connect()) as db, write(db):
            task = ledger.get_work_task(db, projects.resolve(db, ticket))
            source, at = task["event_id"], task["at"]
            envelope = "taskboard-inbox-" + marker * 64
            receipt = BatchMember("ready", ticket, f"ready:{source}", task["id"], source, at)
            if canonical:
                notifications.record_wake(db, {
                    "schema": notifications.WAKE_SCHEMA, "recipient": owner,
                    "source": {"task": ticket, "event": source, "at": at},
                    "observations": {"carrier": "raft_app", "receipt_ref": marker * 64,
                                     "acceptance": {"status": "accepted", "at": accepted_at or at}},
                })
            members.record(db, recipient=owner, envelope=envelope, members=[receipt],
                           acceptance=acceptance, at=accepted_at or at, presence=presence)
            return members.member_id(envelope, 0), source

    def open_offer(reference, client=owner_client, *, status=200, **fields):
        return board.action(client, "open-ready-wake", {"wake_member": reference, **fields}, status=status)

    def start(ticket, client=owner_client, *, status=200, **fields):
        return board.action(client, "advance-task", {
            "id": ticket, "transition": "start", "note": "Check the example.", **fields,
        }, status=status)

    def histories(client=owner_client, **query):
        scope = query or {"scope": "all"}
        main = board.call(client, "/api/v1/activity", query_string={"action": "wake", "wake_status": "all",
                                                                   "limit": 30, **scope}).json["items"]
        exact = board.call(client, "/api/v1/notifications/wake-members",
                           query_string={"limit": 30, **scope}).json["items"]
        return main, {row["id"]: row for row in exact}

    def own_history(ticket, client=owner_client, *, project="T", status=200, **params):
        return board.action(client, "my-ready-wake-history", status=status, query_string={
            "id": ticket, "project": project, **params,
        })

    def pickup_state():
        with closing(connect()) as db:
            tables = ("inbox_wake_members", "inbox_wake_ready_offers", "events", "audit_events")
            return [[tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY 1")] for table in tables]

    def agent_report(project="T"):
        rows = board.call(human_client, "/api/v1/reports/watchers", query_string={"project": project}).json["items"]
        return next(row for row in rows if row["agent"] == owner)

    ticket = create()
    observed = "2030-04-01T16:00:30.123456Z"
    reference, source = accept(ticket, "1", presence=("idle", observed))
    unknown, _ = accept(ticket, "9", canonical=False, acceptance="unknown")
    unopened, _ = accept(ticket, "a", canonical=False)
    with closing(connect()) as db, write(db):
        task = ledger.get_work_task(db, projects.resolve(db, ticket))
        for recipient, marker, kind in ((other, "b", "ready"), (owner, "c", "in_progress")):
            member = BatchMember(kind, ticket, f"{kind}:{source}", task["id"], source, task["at"])
            members.record(db, recipient=recipient, envelope="taskboard-inbox-" + marker * 64,
                           members=[member], acceptance="accepted", at=task["at"])
    open_offer(reference, other_client, status=404)
    open_offer(reference, human_client, status=403)
    open_offer(reference, project="OPS", status=404)
    open_offer("invalid", status=400)
    start(ticket, wake_member=reference, status=409)
    test.assertEqual(board.action(owner_client, "my-next")["work"]["key"], ticket)

    initial = open_offer(reference, project="T")
    test.assertEqual(open_offer(reference), initial)
    test.assertEqual((initial["work"]["key"], initial["source_event_id"]), (ticket, source))
    test.assertEqual(initial["workflow_prompt"], expected_prompt)
    test.assertEqual(board.action(owner_client, "my-next")["workflow_prompt"], expected_prompt)
    test.assertEqual(board.action(owner_client, "task", query_string={"id": ticket})["workflow_prompt"], expected_prompt)
    code, output, error = board.shared_cli(owner_client, "next", "--wake-member", reference)
    test.assertEqual((code, error), (0, ""))
    test.assertEqual(output.count(guidance), 1)
    test.assertIn(f"--wake-member {reference}", output)
    test.assertIn(guidance, board.shared_cli(owner_client, "show", ticket)[1])
    main, exact = histories()
    row = next(row for row in main if row["id"] == source)
    test.assertEqual((row["next_result"], row["next_at"], row["start_event_id"], row["delivery"]),
                     ("offered", initial["offered_at"], None, None))
    test.assertEqual(exact[reference]["offered_at"], initial["offered_at"])
    test.assertEqual((exact[reference]["presence_gate"], exact[reference]["presence_observed_at"]), ("idle", observed))
    state_before_read = pickup_state()
    first_page = own_history(ticket, limit=1)
    test.assertEqual([row["id"] for row in first_page["items"]], [unopened])
    test.assertIsNotNone(first_page["next_cursor"])
    second_page = own_history(ticket, before=first_page["next_cursor"])
    test.assertEqual([row["id"] for row in second_page["items"]], [unknown, reference])
    test.assertIsNone(second_page["next_cursor"])
    rows = {row["id"]: row for row in first_page["items"] + second_page["items"]}
    test.assertEqual(set(rows[reference]), {
        "id", "project", "ticket", "source_event_id", "source_at", "receipt_ref", "acceptance",
        "observed_at", "accepted_at", "offered_at", "start_event_id", "started_at",
        "presence_gate", "presence_observed_at",
    })
    test.assertEqual(rows[reference]["offered_at"], initial["offered_at"])
    test.assertEqual(rows[unopened]["source_at"], rows[reference]["source_at"])
    test.assertIsNone(rows[unopened]["offered_at"])
    test.assertEqual(rows[unknown]["acceptance"], "unknown")
    test.assertIsNone(rows[unknown]["accepted_at"])
    test.assertIsNone(rows[unknown]["start_event_id"])
    test.assertEqual((rows[reference]["presence_gate"], rows[reference]["presence_observed_at"]), ("idle", observed))
    test.assertIsNone(rows[unopened]["presence_gate"])
    test.assertIsNone(rows[unopened]["presence_observed_at"])
    own_history(ticket, human_client, status=403)
    own_history(ticket, app.test_client(), status=401)
    own_history(ticket, before="invalid", status=400)
    own_history(ticket, limit=101, status=400)
    own_history(ticket.split("-")[1], status=400)
    own_history(ticket, recipient=other, status=400)
    own_history(ticket, other_client, project="OPS", status=404)
    board.action(owner_client, "my-ready-wake-history", status=400, query_string={"id": ticket})
    test.assertEqual(pickup_state(), state_before_read)

    simultaneous = Barrier(2)

    def sign(client):
        simultaneous.wait(timeout=5)
        return start(ticket, client, wake_member=reference)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.map(sign, (owner_client, retry_client))
    test.assertEqual(first, second)
    start_id = first["start_event_id"]
    test.assertEqual(open_offer(reference)["start_event_id"], start_id)
    test.assertEqual(start(ticket, wake_member=reference)["start_event_id"], start_id)
    main, exact = histories()
    row = next(row for row in main if row["id"] == source)
    test.assertEqual((row["id"], row["start_event_id"], row["delivery"]), (source, start_id, None))
    test.assertEqual((exact[reference]["start_event_id"], exact[reference]["started_at"]), (start_id, row["started_at"]))
    test.assertIsNone(exact[reference]["disposition_at"])
    summary = agent_report()["app_delivery"]
    test.assertEqual((summary["latest"]["start_event_id"], summary["latest"]["delivery"]), (start_id, None))
    test.assertEqual(summary["last_signed_activity"],
                     {"at": row["started_at"], "event_id": start_id, "ticket": ticket})
    with closing(connect()) as db:
        test.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE task_id = ? AND action = 'start'",
                                    (initial["work"]["id"],)).fetchone()[0], 1)

    manual = create()
    manual_ref, manual_source = accept(manual, "2")
    open_offer(manual_ref)
    manual_start = start(manual)
    test.assertNotIn("start_event_id", manual_start)
    test.assertEqual(manual_start["workflow_prompt"], expected_prompt)
    start(manual, wake_member=manual_ref, status=409)
    main, exact = histories()
    test.assertIsNone(next(row for row in main if row["id"] == manual_source)["start_event_id"])
    test.assertIsNone(exact[manual_ref]["start_event_id"])
    manual_row, = own_history(manual)["items"]
    test.assertEqual(manual_row["id"], manual_ref)
    test.assertIsNotNone(manual_row["offered_at"])
    test.assertIsNone(manual_row["start_event_id"])
    test.assertIsNone(manual_row["started_at"])
    test.assertEqual(own_history(create()), {"items": [], "next_cursor": None})
    report = agent_report()
    test.assertIsNone(report["app_delivery"]["latest"]["start_event_id"])
    test.assertEqual(report["pickup"]["event_id"], start_id)

    stale = create()
    stale_ref, _ = accept(stale, "3", canonical=False)
    open_offer(stale_ref)
    start(stale, wake_member=reference, status=409)
    board.action(owner_client, "handoff", {"id": stale, "owner": other, "note": "Pass it on."})
    test.assertEqual([row["id"] for row in own_history(stale)["items"]], [stale_ref])
    test.assertEqual(own_history(stale, other_client), {"items": [], "next_cursor": None})
    other_row, = own_history(ticket, other_client)["items"]
    test.assertEqual(other_row["id"], members.member_id("taskboard-inbox-" + "b" * 64, 0))
    board.action(other_client, "handoff", {"id": stale, "owner": owner, "note": "Return the new offer."})
    open_offer(stale_ref, status=409)
    start(stale, wake_member=stale_ref, status=409)
    unknown_ref, _ = accept(stale, "4", canonical=False, acceptance="unknown")
    open_offer(unknown_ref, status=404)

    private = create("LAB")
    private_ref, _ = accept(private, "5", canonical=False)
    private_prompt = open_offer(private_ref)["workflow_prompt"]
    default = board.action(owner_client, "field-guidance", query_string={"project": "LAB"})["prompts"]["ready-pickup"]
    test.assertEqual(private_prompt, {"key": "ready-pickup", "project": "LAB", **default})
    test.assertEqual(private_prompt["source"], "default")
    with closing(connect()) as db, write(db):
        ring1.set_member(db, "LAB", owner, False)
    open_offer(private_ref, status=404)
    start(private, wake_member=private_ref, status=404)
    test.assertNotIn(private_ref, histories()[1])

    first_source = "2026-11-28T00:00:00Z"
    first_acceptance = "2026-11-28T00:03:00Z"
    later_source = "2026-11-28T00:01:00Z"
    with patch("tasks_core.timestamp", return_value=first_source):
        repeated = create()
    with patch("tasks_core.timestamp", return_value=later_source):
        later = create()
    old_ref, repeated_source = accept(repeated, "6")
    new_ref, _ = accept(repeated, "7", canonical=False, accepted_at=first_acceptance)
    later_ref, _ = accept(later, "8", canonical=False, accepted_at="2026-11-28T00:02:00Z")
    open_offer(new_ref)
    open_offer(later_ref)
    picked_up = start(repeated, wake_member=new_ref)["start_event_id"]
    main, exact = histories()
    extra = next(row for row in main if row["id"] == f"member:{new_ref}")
    test.assertEqual((extra["start_event_id"], extra["source_at"]), (picked_up, first_source))
    test.assertEqual(extra["acceptance_at"], "2026-11-28T00:03:00.000000Z")
    test.assertEqual(exact[new_ref]["source_at"], extra["source_at"])
    test.assertIsNone(next(row for row in main if row["id"] == repeated_source)["start_event_id"])
    test.assertEqual(exact[new_ref]["start_event_id"], picked_up)
    test.assertIsNone(exact[old_ref].get("start_event_id"))

    with closing(connect()) as db, write(db):
        source_at = db.execute("SELECT at FROM events WHERE id = ?", (source,)).fetchone()["at"]
        notifications.record_wake(db, {
            "schema": notifications.WAKE_SCHEMA, "recipient": owner,
            "source": {"task": ticket, "event": source, "at": source_at},
            "observations": {"delivery": {"status": "delivered", "at": ledger.timestamp()}},
        })
    pickup_history = own_history(ticket)
    picked = next(row for row in pickup_history["items"] if row["id"] == reference)
    test.assertEqual((picked["source_event_id"], picked["start_event_id"], picked["started_at"]),
                     (source, start_id, exact[reference]["started_at"]))
    moved = board.action(owner_client, "move-task", {"id": ticket, "project": "OPS"})["key"]
    board.action(owner_client, "advance-task", {
        "id": moved, "transition": "done", "note": "The fixture is complete.",
    })
    test.assertEqual(own_history(ticket), pickup_history)
    test.assertEqual(own_history(moved), pickup_history)
    test.assertEqual(own_history(moved, project="OPS"), {"items": [], "next_cursor": None})
    test.assertNotEqual(moved, ticket)

    def moved_rows(client=owner_client, **query):
        return [row for row in histories(client, **query)[0]
                if (row.get("receipt_ref") or "").removeprefix("taskboard-inbox-") == "1" * 64]

    moved_row, = moved_rows()
    test.assertEqual((moved_row["task"], moved_row["start_event_id"]), (moved, start_id))
    test.assertEqual(moved_row["delivery"], "delivered")
    test.assertEqual(moved_rows(project="T"), [moved_row])
    test.assertEqual(moved_rows(project="OPS"), [])
    test.assertIsNone(agent_report(project="OPS")["app_delivery"]["latest"])

    pages, cursor = [], None
    for _ in range(len(main) + 2):
        params = {"action": "wake", "wake_status": "all", "scope": "all", "limit": 1}
        if cursor is not None:
            params["before"] = cursor
        page = board.call(owner_client, "/api/v1/activity", query_string=params).json
        pages.extend(page["items"])
        if (cursor := page["next_cursor"]) is None:
            break
    test.assertIsNone(cursor)
    test.assertEqual([row["id"] for row in pages], [row["id"] for row in histories()[0]])
    paged_members = [row["id"] for row in pages if row["id"] in (f"member:{later_ref}", f"member:{new_ref}")]
    test.assertEqual(paged_members, [f"member:{later_ref}", f"member:{new_ref}"])

    with closing(connect()) as db, write(db):
        ring1.mark_private(db, "T", (owner,))
    test.assertEqual(moved_rows(other_client), [])
    test.assertNotIn(reference, histories(other_client)[1])
    own_history(moved, other_client, status=404)
    with closing(connect()) as db, write(db):
        ring1.mark_private(db, "OPS", (other,))
    test.assertEqual(moved_rows(), [])
    test.assertNotIn(reference, histories()[1])
    own_history(ticket, status=404)


def replay_resumed_ready_order(test, board, app, connect):
    owner_client, owner = board.login(app, "Avery")
    reviewer_client, reviewer = board.login(app, "Blake")
    now = "2030-04-01T17:00:00Z"

    def create(title, at):
        with patch("tasks_core.timestamp", return_value=at):
            return board.action(owner_client, "create-task", {
                "title": title, "step": "Check the example.",
            })["receipt"].split()[0]

    def change(client, key, transition, **kwargs):
        return board.action(client, "advance-task", {
            "id": key, "transition": transition, "note": "Check the example.", **kwargs,
        })

    aged = create("Ready long enough to go first in its priority", "2030-04-01T16:30:00Z")
    fresh = create("New Ready work", "2030-04-01T16:40:00Z")
    parked = create("Scheduled parked return", "2030-04-01T16:45:00Z")
    manual = create("Manual return without a schedule", "2030-04-01T16:45:00Z")
    reviewed = create("Peer-reviewed work", "2030-04-01T16:45:00Z")
    asked = create("Ordinary peer request", "2030-04-01T16:45:00Z")
    urgent = create("Higher priority", "2030-04-01T16:50:00Z")
    with patch("tasks_core.timestamp", return_value="2030-04-01T16:51:00Z"):
        board.action(owner_client, "set-priority", {"id": urgent, "priority": "high"})
        change(owner_client, parked, "park", defer_until="2030-04-01T16:55:00Z")
        change(owner_client, manual, "park", defer_until="2030-04-01T17:30:00Z")
        change(owner_client, manual, "unpark")
        change(owner_client, reviewed, "start")
        pr = "https://github.com/example/board/pull/221"
        board.action(owner_client, "link-reference", {"id": reviewed, "label": "PR", "url": pr})
        pin = {"review_pr": pr, "review_head": "a" * 40, "review_base": "b" * 40}
        result = board.action(owner_client, "peer-ask", {
            "id": reviewed, "transition": "manual-create", "recipient": reviewer, "note": "Review the sample.", **pin,
        })
        request = result["receipt"].split()[0]
        change(reviewer_client, request, "start")
        board.action(reviewer_client, "peer-ask", {
            "id": request, "transition": "manual-result", "note": "Verified sample output.",
            "url": pr + "#pullrequestreview-1", **pin,
        })
        change(owner_client, asked, "start")
        ordinary = board.action(owner_client, "peer-ask", {
            "id": asked, "transition": "create", "force_delivery": True, "force_delivery_reason": "Deliver this fixture request.",
            "recipient": reviewer, "note": "Send an ordinary update.",
        })["receipt"].split()[0]
        change(reviewer_client, ordinary, "start")
        board.action(reviewer_client, "peer-ask", {
            "id": ordinary, "transition": "result", "note": "Here is the update.",
        })

    with closing(connect()) as db, write(db):
        test.assertEqual(ledger.release_due_deferrals(db, "2030-04-01T16:55:00Z"), [parked])
    with patch("tasks_core.timestamp", return_value="2030-04-01T16:57:00Z"):
        board.action(owner_client, "peer-ask", {"id": ordinary, "transition": "acknowledge", "note": "Read update."})
    with patch("tasks_core.timestamp", return_value="2030-04-01T16:58:00Z"):
        board.action(owner_client, "peer-ask", {"id": request, "transition": "acknowledge", "note": "Apply result."})
    extra = [create(f"Additional Ready work {i}", "2030-04-01T16:59:00Z") for i in range(51)]

    def ranked(at):
        with patch("tasks_core.timestamp", return_value=at):
            result = board.action(owner_client, "my-next")
        ready = [item["key"] for item in result["ranked_items"] if item["kind"] == "ready"]
        test.assertEqual(result["work"]["key"], ready[0])
        return ready

    recent = [*reversed(extra), asked, manual, fresh]
    expected = [urgent, aged, parked, reviewed, *recent]
    test.assertEqual(ranked(now), expected)
    test.assertEqual(ranked(now), expected)

    queue_args = {"state": "ready", "order": "priority", "project": "T", "limit": 4}
    with patch("tasks_core.timestamp", return_value=now):
        first = board.action(owner_client, "my-queue", query_string=queue_args)
        work = board.call(owner_client, "/api/v1/notifications/work", query_string={"project": "T"}).json
        test.assertEqual(next(item["key"] for item in work["items"] if item["kind"] == "ready"), expected[0])
        test.assertEqual([row["key"] for row in first["items"]], expected[:4])
        test.assertTrue(first["next_cursor"].startswith("ready1:"))
        old_cursor = f"high:{first['items'][0]['event_id']}"
        old_page = board.action(owner_client, "my-queue", query_string={**queue_args, "before": old_cursor})
        test.assertEqual([row["key"] for row in old_page["items"][:2]], [aged, fresh])
        board.action(owner_client, "my-queue", query_string={**queue_args, "before": "ready1:invalid"}, status=400)
    with patch("tasks_core.timestamp", return_value="2030-04-01T17:28:00Z"):
        cursor = first["next_cursor"]
        remaining = []
        while cursor is not None:
            result = board.action(owner_client, "my-queue", query_string={**queue_args, "before": cursor})
            remaining.extend(row["key"] for row in result["items"])
            cursor = result["next_cursor"]
        test.assertEqual(remaining, expected[4:])
    with closing(connect()) as db:
        query = BoardQueries(db, fixtures.ORIGIN + fixtures.BASE, principal=owner)
        app_items = inbox_wake_items(query, owner, project="T", wake_at=now)
        test.assertEqual([item.ticket for item in app_items if item.kind == "ready"], expected)
    with patch("tasks_core.timestamp", return_value=now):
        change(owner_client, urgent, "start")
        change(owner_client, aged, "start")
        # With statistics PostgreSQL can scan non-JSON settings before filtering keys.
        with closing(connect()) as db:
            if isinstance(db, Postgres):
                db.execute("ANALYZE board_settings")
        wake = board.action(owner_client, "my-inbox-wake", query_string={"include_occurrences": "true"})["work"]
        test.assertEqual(wake["key"], parked)
        envelope = "taskboard-inbox-" + "a" * 64
        with closing(connect()) as db, write(db):
            source = ledger.get_work_task(db, wake["id"])
            test.assertEqual(wake["source_event"], source["event_id"])
            member = BatchMember("ready", parked, f"ready:{source['event_id']}", source["id"],
                                 source["event_id"], source["at"])
            members.record(db, recipient=owner, envelope=envelope, members=[member], acceptance="accepted", at=now)
        reference = members.member_id(envelope, 0)
        exact = board.action(owner_client, "open-ready-wake", {"wake_member": reference})
        test.assertEqual((exact["work"]["key"], exact["source_event_id"]), (parked, wake["source_event"]))
        change(owner_client, parked, "start", wake_member=reference)

    test.assertEqual(ranked(now), [reviewed, *recent])
    test.assertEqual(ranked("2030-04-01T17:10:00Z"), [fresh, reviewed, *reversed(extra), asked, manual])
    with patch("tasks_core.timestamp", return_value="2030-04-01T17:10:00Z"):
        change(owner_client, fresh, "start")
        change(owner_client, fresh, "done")
    test.assertEqual(ranked("2030-04-01T17:28:00Z"), [manual, asked, reviewed, *reversed(extra)])


class ReadyPickupTest(fixtures.BackendTestCase):
    def test_signed_ready_pickup(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)
        replay_ready_pickup(self, board, board.app(portal_reader=True), board.connect)

    def test_resumed_ready_work_precedes_new_work_without_starving_it(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)
        replay_resumed_ready_order(self, board, board.app(portal_reader=True), board.connect)
