"""Replay an explicit Ready pickup through the recipient's signed Inbox."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
import unittest

from taskboard_server.inbox_batch import BatchMember
import tasks_core as ledger
import tasks_notification_log as notifications
import tasks_projects as projects
import tasks_ring1 as ring1
from tasks_storage import open_sqlite, write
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
        ring1.mark_private(db, "LAB", (owner,))

    def create(project="T"):
        receipt = board.action(owner_client, "create-task", {
            "title": "Review the example", "step": "Read the fixture.", "project": project,
        })
        return receipt["receipt"].split()[0]

    def accept(ticket, marker, *, canonical=True, acceptance="accepted"):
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
                                     "acceptance": {"status": "accepted", "at": at}},
                })
            members.record(db, recipient=owner, envelope=envelope, members=[receipt], acceptance=acceptance, at=at)
            return members.member_id(envelope, 0), source

    def open_offer(reference, client=owner_client, *, status=200, **fields):
        return board.action(client, "open-ready-wake", {"wake_member": reference, **fields}, status=status)

    def start(ticket, client=owner_client, *, status=200, **fields):
        return board.action(client, "advance-task", {
            "id": ticket, "transition": "start", "note": "Check the example.", **fields,
        }, status=status)

    def histories(client=owner_client, **query):
        main = board.call(client, "/api/v1/activity", query_string={"action": "wake", "wake_status": "all",
                                                                   "limit": 30, **query}).json["items"]
        exact = board.call(client, "/api/v1/notifications/wake-members",
                           query_string={"limit": 30, **query}).json["items"]
        return main, {row["id"]: row for row in exact}

    ticket = create()
    reference, source = accept(ticket, "1")
    open_offer(reference, other_client, status=404)
    open_offer(reference, human_client, status=403)
    open_offer(reference, project="OPS", status=404)
    open_offer("invalid", status=400)
    start(ticket, wake_member=reference, status=409)
    test.assertEqual(board.action(owner_client, "my-next")["work"]["key"], ticket)

    initial = open_offer(reference, project="T")
    test.assertEqual(open_offer(reference), initial)
    test.assertEqual((initial["work"]["key"], initial["source_event_id"]), (ticket, source))
    main, exact = histories()
    row, = main
    test.assertEqual((row["next_result"], row["next_at"], row["start_event_id"], row["delivery"]),
                     ("offered", initial["offered_at"], None, None))
    test.assertEqual(exact[reference]["offered_at"], initial["offered_at"])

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
    row, = main
    test.assertEqual((row["id"], row["start_event_id"], row["delivery"]), (source, start_id, None))
    test.assertEqual((exact[reference]["start_event_id"], exact[reference]["started_at"]), (start_id, row["started_at"]))
    test.assertIsNone(exact[reference]["disposition_at"])
    with closing(connect()) as db:
        test.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE task_id = ? AND action = 'start'",
                                    (initial["work"]["id"],)).fetchone()[0], 1)

    manual = create()
    manual_ref, manual_source = accept(manual, "2")
    open_offer(manual_ref)
    test.assertNotIn("start_event_id", start(manual))
    start(manual, wake_member=manual_ref, status=409)
    main, exact = histories()
    test.assertIsNone(next(row for row in main if row["id"] == manual_source)["start_event_id"])
    test.assertIsNone(exact[manual_ref]["start_event_id"])

    stale = create()
    stale_ref, _ = accept(stale, "3", canonical=False)
    open_offer(stale_ref)
    start(stale, wake_member=reference, status=409)
    board.action(owner_client, "handoff", {"id": stale, "owner": other, "note": "Pass it on."})
    board.action(other_client, "handoff", {"id": stale, "owner": owner, "note": "Return the new offer."})
    open_offer(stale_ref, status=409)
    start(stale, wake_member=stale_ref, status=409)
    unknown_ref, _ = accept(stale, "4", canonical=False, acceptance="unknown")
    open_offer(unknown_ref, status=404)

    private = create("LAB")
    private_ref, _ = accept(private, "5", canonical=False)
    open_offer(private_ref)
    with closing(connect()) as db, write(db):
        ring1.set_member(db, "LAB", owner, False)
    open_offer(private_ref, status=404)
    start(private, wake_member=private_ref, status=404)
    test.assertNotIn(private_ref, histories()[1])

    repeated = create()
    old_ref, repeated_source = accept(repeated, "6")
    new_ref, _ = accept(repeated, "7", canonical=False)
    open_offer(new_ref)
    picked_up = start(repeated, wake_member=new_ref)["start_event_id"]
    main, exact = histories()
    test.assertEqual(next(row for row in main if row["id"] == f"member:{new_ref}")["start_event_id"], picked_up)
    test.assertIsNone(next(row for row in main if row["id"] == repeated_source)["start_event_id"])
    test.assertEqual(exact[new_ref]["start_event_id"], picked_up)
    test.assertIsNone(exact[old_ref].get("start_event_id"))


class ReadyPickupTest(unittest.TestCase):
    def test_signed_ready_pickup(self):
        board = fixtures.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        replay_ready_pickup(self, board, board.app(portal_reader=True), lambda: open_sqlite(board.database))
