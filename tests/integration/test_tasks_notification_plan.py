"""Replay the signed notification plans in a disposable board."""

from contextlib import closing
import json
import unittest
from unittest.mock import patch

from taskboard_server.inbox_wake import InboxWakeItem, inbox_event_summary
from taskboard_server.ready_raft import send_inbox_event
from tasks_core import release_due_deferrals
from tasks_projects import register
from tasks_ring1 import mark_private
from tasks_storage import open_sqlite, write
import test_tasks_service as fixtures


BOARD = fixtures.ORIGIN + fixtures.BASE
AT = "2030-04-01T18:00:00Z"
LATER = "2030-04-01T18:05:00Z"
PRIVATE_TITLE = "Fictional private task"


def replay_notification_plan(test, fixture, app, open_board):
    recipient, recipient_key = fixture.login(app, "Avery")
    other, other_key = fixture.login(app, "Blake")
    human, human_key = fixture.login(app, "Sam")
    anonymous = app.test_client()
    with closing(open_board()) as db, write(db):
        register(db, "LAB", "Restricted fixture", other_key)
        mark_private(db, "LAB", [recipient_key])

    def add(client=recipient, project="T", title="Fictional cue"):
        return fixture.action(client, "create-task", {"project": project, "title": title,
                                                        "step": "Check the cue."})["receipt"].split()[0]

    def advance(ticket, transition, client=recipient, **fields):
        return fixture.action(client, "advance-task", {
            "id": ticket, "transition": transition, "note": "Check the cue.", **fields,
        })

    def read(client=recipient, project="T", status=200, **query):
        result = fixture.action(client, "my-notification-plan", status=status,
                                query_string={"project": project, **query})
        if status == 200:
            test.assertEqual(result["version"], 1)
            return result["plan"]
        return result

    def plan(ticket, kind, raw_kind, title="Fictional cue"):
        event = fixture.task_event(recipient, ticket)["event"]
        key = f"{raw_kind}:{event}"
        expected_text = inbox_event_summary((InboxWakeItem(raw_kind, ticket, key, event, title),), project="T")
        expected = {"board": BOARD, "recipient": recipient_key, "project": "T", "kind": kind,
                    "cue_kind": raw_kind, "cue_key": key, "source_event_id": event,
                    "ticket": ticket, "ticket_url": f"{BOARD}/tickets/{ticket}", "text": expected_text}
        test.assertEqual(read(cue_key=key), expected)
        test.assertEqual(read(), expected)
        test.assertIsNone(read(other, cue_key=key))
        # Exercise the existing Raft App adapter with fictional transport, and a
        # fictional native adapter that consumes the same plan directly.
        raft_plan = read(cue_key=key)
        native_plan = json.loads(json.dumps(read(cue_key=key)))
        test.assertEqual(raft_plan, native_plan)

        def transport(request):
            sent = json.loads(request.data)
            test.assertEqual(sent["summary"], native_plan["text"])
            test.assertNotEqual(sent["externalEventId"], native_plan["cue_key"])
            return 202, {"status": "queued"}

        document = {"kind": "event", "summary": raft_plan["text"], "externalEventId": "fictional-envelope"}
        receipt = send_inbox_event(json.dumps(document).encode(), access_token="fixture-token", transport=transport)
        test.assertEqual(receipt.external_event_id, "fictional-envelope")
        return key

    clock = AT
    with patch("tasks_core.timestamp", side_effect=lambda: clock):
        ready = add()
        with closing(open_board()) as db:
            before = db.execute("SELECT COUNT(*) FROM inbox_wake_members").fetchone()[0]
        old_key = plan(ready, "ready", "ready")
        with closing(open_board()) as db:
            test.assertEqual(db.execute("SELECT COUNT(*) FROM inbox_wake_members").fetchone()[0], before)
        read(other, status=400, recipient=recipient_key)
        read(anonymous, status=401)
        advance(ready, "start")
        test.assertIsNone(read(cue_key=old_key))
        test.assertIsNone(read())
        clock = "2030-04-01T18:02:00Z"
        plan(ready, "stalled", "in_progress")
        advance(ready, "done")

        assignment = add(other)
        fixture.action(other, "handoff", {"id": assignment, "owner": recipient_key, "note": "Check the cue."})
        plan(assignment, "assignment", "ready")
        advance(assignment, "start")
        advance(assignment, "done")

        question = add()
        advance(question, "start")
        advance(question, "assign-human", on=human_key, options=json.dumps(["Confirm", "Recheck"]),
                selection_mode="single")
        request_id = fixture.task_event(recipient, question)["event"]
        fixture.call(human, f"/api/v1/tasks/{question}/decision", method="POST",
                     json={"request_id": request_id, "choice": "Confirm"})
        plan(question, "answered-question", "ready")
        advance(question, "start")
        advance(question, "done")

        parked = add()
        advance(parked, "park", defer_until=LATER)
        test.assertIsNone(read())
        with closing(open_board()) as db, write(db):
            test.assertEqual(release_due_deferrals(db, LATER), [parked])
        with patch("tasks_core.timestamp", return_value=LATER):
            plan(parked, "parked-wake", "ready")
            advance(parked, "start")
            advance(parked, "done")

        add(project="LAB", title=PRIVATE_TITLE)
        read(other, project="LAB", status=404)
        test.assertIsNone(read(project="LAB"))
        test.assertIsNone(read())
        read(human, status=403)


class NotificationPlanTest(unittest.TestCase):
    def test_signed_plan(self):
        fixture = fixtures.TasksServiceTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        replay_notification_plan(self, fixture, fixture.app(portal_reader=True), lambda: open_sqlite(fixture.database))
