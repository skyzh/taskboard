"""Exercise signed browser push category preferences on a disposable board."""

from base64 import urlsafe_b64encode
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

import tasks_browser_push as push
from tasks_goal_outcomes import record_due
from tasks_storage import write
import test_tasks_service as fixture


SETTINGS = "/api/v1/notifications/browser-push"
ORIGIN = {"Origin": fixture.ORIGIN}


def replay_browser_push_categories(test, board, make_app, open_board):
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
    except ImportError:
        test.skipTest("Install the Web Push extra to test browser push.")
    delivered = []

    def send(row, _ttl):
        delivered.append((row["recipient"], row["kind"], row["ask_id"]))
        return 201

    app = make_app(push.Configuration("fixture-public-key", send))
    author, author_id = board.login(app, "Avery")
    sam, sam_id = board.login(app, "Sam")
    quinn, quinn_id = board.login(app, "Quinn")
    device_key = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint,
    )
    keys = {"p256dh": urlsafe_b64encode(device_key).decode(), "auth": urlsafe_b64encode(bytes(16)).decode()}

    def enroll(client, endpoint, **fields):
        return board.call(client, SETTINGS, method="PUT", headers=ORIGIN, json={
            "endpoint": f"https://fcm.googleapis.com/fcm/send/{endpoint}", "keys": keys, **fields,
        }).json

    def preferences(client, selected, status=200):
        return board.call(client, SETTINGS, method="PATCH", headers=ORIGIN, status=status, json={
            "categories": selected,
        }).json

    def add(project="T"):
        return board.action(author, "create-task", {
            "project": project, "title": "Fictional sample", "step": "Review the sample.",
        })["receipt"].split()[0]

    def advance(ticket, transition, **fields):
        return board.action(author, "advance-task", {
            "id": ticket, "transition": transition, "note": "Check the sample.", **fields,
        })

    def attention(ticket, intent, key):
        return board.action(author, "raise-attention", {
            "id": ticket, "recipient": sam_id, "reason": "Read the sample.", "intent": intent, "request_key": key,
            **({"options": '["Accept","Decline"]'} if intent == "ask" else {}),
        })["id"]

    def follow(client, ticket, selected=True):
        board.call(client, f"/api/v1/tasks/{ticket}/watch", method="POST", json={"watch": selected})

    def current_event(ticket):
        return board.action(author, "task", query_string={"id": ticket})["task"]

    def preview(client, kind, task_id, request_id):
        response = board.call(client, SETTINGS, query_string={"kind": kind, "ticket": task_id, "ask_id": request_id})
        test.assertIn("no-store", response.headers["Cache-Control"])
        return response.json

    def activity(ticket, headline):
        board.action(author, "record-activity", {"id": ticket, "note": headline})
        event, = board.action(author, "task-activity", query_string={"id": ticket, "limit": "1"})["items"]
        return event["id"]

    test.assertEqual(board.call(sam, SETTINGS).json["categories"], push.DEFAULT_CATEGORIES)
    test.assertFalse(board.call(sam, SETTINGS).json["display_allowed"])
    preferences(sam, {"watched": True}, status=409)
    test.assertEqual(enroll(sam, "fictional-sam", include_details=True)["categories"], push.DEFAULT_CATEGORIES)
    test.assertEqual(enroll(quinn, "fictional-quinn", categories={"watched": True})["categories"], {
        **push.DEFAULT_CATEGORIES, "watched": True,
    })
    for invalid in ({}, {"unrelated": True}, {"fyi": 1}, None):
        preferences(sam, invalid, status=400)
    ticket = add()
    follow(sam, ticket)

    with patch.object(push.Delivery, "submit", push.Delivery.deliver):
        advance(ticket, "start")
        test.assertEqual(delivered, [])
        first_fyi = attention(ticket, "fyi", "initial-fyi")
        first_ask = attention(ticket, "ask", "initial-ask")
        test.assertEqual(delivered, [(sam_id, "attention", first_fyi), (sam_id, "attention", first_ask)])
        delivered.clear()
        decision_ticket = add()
        advance(decision_ticket, "start")
        advance(decision_ticket, "assign-human", on=sam_id, options='["Accept","Decline"]')
        decision = current_event(decision_ticket)
        task_id = current_event(ticket)["id"]
        test.assertEqual(delivered, [(sam_id, "decision", decision["event_id"])])
        test.assertTrue(preview(sam, "decision", decision["id"], decision["event_id"])["display_allowed"])
        test.assertTrue(preview(sam, "attention", task_id, first_ask)["display_allowed"])
        test.assertTrue(preview(sam, "attention", task_id, first_fyi)["display_allowed"])
        test.assertTrue(board.call(sam, SETTINGS).json["display_allowed"])
        test.assertFalse(preview(quinn, "attention", task_id, first_fyi)["display_allowed"])
        test.assertFalse(preview(sam, "attention", decision["id"], first_fyi)["display_allowed"])
        delivered.clear()

        test.assertEqual(preferences(sam, {"watched": True, "question": False})["categories"], {
            "watched": True, "question": False, "fyi": True,
        })
        for kind, source, request_id in (
            ("decision", decision["id"], decision["event_id"]), ("attention", task_id, first_ask),
        ):
            queued = preview(sam, kind, source, request_id)
            test.assertFalse(queued["display_allowed"])
            test.assertNotIn("notification", queued)
            test.assertIsNone(queued["enrollment"])
        test.assertTrue(preview(sam, "attention", task_id, first_fyi)["display_allowed"])
        test.assertFalse(board.call(sam, SETTINGS).json["display_allowed"])
        advance(ticket, "assign-human", on=sam_id, options='["Accept","Decline"]',
                force=True, force_reason="Check how the preference applies while another Question is open.")
        skipped_ticket = add()
        skipped_ask = attention(skipped_ticket, "ask", "opted-out-ask")
        second_fyi = attention(add(), "fyi", "still-enabled-fyi")
        test.assertEqual(delivered, [(sam_id, "attention", second_fyi)])
        delivered.clear()

        # An activity update and its exact browser receipt survive the signed mutation.
        event_id = activity(ticket, "Fictional watched update")
        task_id = current_event(ticket)["id"]
        test.assertEqual(delivered, [(sam_id, "watched", event_id)])
        query = {"kind": "watched", "ticket": task_id, "ask_id": event_id}
        test.assertEqual(board.call(sam, SETTINGS, query_string=query).json["notification"], {
            "title": "Fictional sample", "body": "Fictional watched update", "href": f"#event-{event_id}-log",
        })
        test.assertNotIn("notification", board.call(quinn, SETTINGS, query_string=query).json)
        request_query = {"kind": "attention", "ticket": current_event(skipped_ticket)["id"], "ask_id": skipped_ask}
        test.assertNotIn("notification", board.call(sam, SETTINGS, query_string=request_query).json)
        delivered.clear()

        # An extension-only Inbox delivery is not an explicit follow. Replaying
        # the original event delivers neither a duplicate nor an unsolicited alert.
        with closing(open_board()) as db, write(db):
            db.execute("INSERT INTO extension_notifications (event_id, recipient) VALUES (?, ?)", (event_id, quinn_id))
        with closing(open_board()) as db:
            auth = SimpleNamespace(human_session_remaining=lambda _session: 200)
            push_service = push.Delivery(app, lambda: db, auth, push.Configuration("test", send))
            test.addCleanup(push_service.executor.shutdown)
            push_service.deliver("watched", task_id, event_id)
        test.assertEqual(delivered, [])

        reminder = f"/api/v1/notifications/watched/{event_id}/reminder"
        board.call(sam, reminder, method="PUT", json={"date": "2099-01-01"})
        test.assertNotIn("notification", board.call(sam, SETTINGS, query_string=query).json)
        board.call(sam, reminder, method="PUT", json={"date": None})
        test.assertIn("notification", board.call(sam, SETTINGS, query_string=query).json)

        watch_path = f"/api/v1/tasks/{ticket}/watch"
        board.call(sam, watch_path, method="POST", json={"watch_mode": "summary_only"})
        muted_event = activity(ticket, "A muted watched update.")
        test.assertEqual(delivered, [])
        test.assertNotIn("notification", board.call(sam, SETTINGS, query_string=query).json)
        test.assertTrue(preview(sam, "attention", task_id, first_fyi)["display_allowed"])
        board.call(sam, watch_path, method="POST", json={"watch_mode": "summary_and_inbox"})
        test.assertFalse(preview(sam, "watched", task_id, muted_event)["display_allowed"])
        resumed_event = activity(ticket, "A watched update after delivery resumes.")
        test.assertEqual(delivered, [(sam_id, "watched", resumed_event)])
        delivered.clear()

        test.assertEqual(preferences(sam, {"fyi": False, "question": True})["categories"], {
            "watched": True, "question": True, "fyi": False,
        })
        queued = preview(sam, "attention", task_id, first_fyi)
        test.assertFalse(queued["display_allowed"])
        test.assertNotIn("notification", queued)
        test.assertIsNone(queued["enrollment"])
        test.assertTrue(preview(sam, "attention", task_id, first_ask)["display_allowed"])
        test.assertTrue(preview(sam, "decision", decision["id"], decision["event_id"])["display_allowed"])
        test.assertFalse(board.call(sam, SETTINGS).json["display_allowed"])
        attention(add(), "fyi", "opted-out-fyi")
        next_ask = attention(add(), "ask", "still-enabled-ask")
        test.assertEqual(delivered, [(sam_id, "attention", next_ask)])
        delivered.clear()

        follow(sam, ticket, False)
        activity(ticket, "Fictional update after unfollow")
        test.assertEqual(delivered, [])
        test.assertNotIn("notification", board.call(sam, SETTINGS, query_string=query).json)

        due = "2030-04-01T18:00:00Z"
        with patch("tasks_core.timestamp", return_value="2030-04-01T17:00:00Z"):
            goal_ticket = board.action(author, "save-goal", {
                "project": "T", "kind": "standing", "summary": "Fictional watched Goal",
            })["ticket"]
            goal = board.action(author, "goal-outcome", query_string={"ticket": goal_ticket})["goal_id"]
            board.action(author, "save-goal-schedule", {
                "goal_id": goal, "action": "advance", "state": "active", "cadence": "interval",
                "time_zone": "UTC", "cadence_hours": 4, "anchor_at": due,
            })
        follow(quinn, goal_ticket)
        board.call(sam, f"/api/v1/goals/{goal_ticket}/watch", method="POST",
                   json={"watch_mode": "inbox_only"})
        with closing(open_board()) as db, write(db):
            run, = record_due(db, due, recorded_at=due, project="T")
        args = {"goal_id": goal, "key": run["key"]}
        with patch("tasks_core.timestamp", return_value=due):
            board.action(author, "start-goal-run", args)
            test.assertEqual(delivered, [])
            outcome = {**args, "note": "Checked the sample outcome."}
            saved = board.action(author, "complete-goal-run", outcome)
            test.assertEqual(board.action(author, "complete-goal-run", outcome), saved)
        event_id = saved["event_id"]
        test.assertEqual(delivered, [(sam_id, "watched", event_id)])
        delivered.clear()
        goal_task_id = current_event(goal_ticket)["id"]
        shown = preview(sam, "watched", goal_task_id, event_id)
        test.assertEqual(shown["notification"], {
            "title": "Fictional watched Goal", "body": "Checked the sample outcome.",
            "href": f"#task-{goal_ticket}?view=goal&project=T&goal-event={event_id}",
        })
        test.assertFalse(preview(quinn, "watched", goal_task_id, event_id)["display_allowed"])

        board.call(sam, "/api/v1/projects", method="POST", json={
            "prefix": "LAB", "title": "Fictional private project", "visibility": "ring1",
        })
        board.call(sam, "/api/v1/projects/LAB/ring1", method="PUT", json={"principal": author_id, "allowed": True})
        def team(ticket, key):
            return board.action(author, "raise-attention", {
                "id": ticket, "audience": "team", "reason": "Review the sample.", "request_key": key,
            })["id"]

        private = add("LAB")
        team(private, "private-team")
        follow(sam, private)
        activity(private, "Fictional private watched update")
        test.assertEqual(delivered, [])

        shared = add()
        source = current_event(shared)["id"]
        request = team(shared, "team")
        test.assertEqual(team(shared, "team"), request)
        test.assertCountEqual(delivered, [(owner, "attention", request) for owner in (sam_id, quinn_id)])
        delivered.clear()
        shown = preview(sam, "attention", source, request)
        test.assertEqual(shown["notification"]["href"], f"#task-{source}?attention-request={request}")
        test.assertEqual(shown["notification"]["body"], "Review the sample.")
        test.assertEqual(preview(quinn, "attention", source, request)["notification"]["title"], "Taskboard")
        with closing(open_board()) as db:
            replay = push.Delivery(app, lambda: db, auth, push.Configuration("test", send))
            test.addCleanup(replay.executor.shutdown)
            replay.deliver("attention", source, request)
        test.assertEqual(delivered, [])
        board.call(sam, f"/api/v1/tasks/{shared}/requests/{request}/resolve", method="POST", json={"answer": "Approved."})
        test.assertFalse(preview(quinn, "attention", source, request)["display_allowed"])
        preferences(quinn, {"question": False})
        with closing(open_board()) as db, write(db):
            db.execute("INSERT INTO project_dri_removals (project, principal, preview, receipt) VALUES (?, ?, ?, ?)",
                       ("T", sam_id, "sample", "{}"))
        team(shared, "removed-and-muted")
        test.assertEqual(delivered, [])

    # Simulate a rollback-era writer rotating the browser enrollment without
    # touching its new fields. The old categories must not apply to that browser.
    with closing(open_board()) as db, write(db):
        db.execute("UPDATE browser_push_subscriptions SET enrollment = ? WHERE recipient = ?", ("old-carrier", sam_id))
    test.assertEqual(board.call(sam, SETTINGS).json["categories"], push.DEFAULT_CATEGORIES)


class BrowserPushCategoriesTest(fixture.BackendTestCase):
    def test_signed_preferences_gate_committed_browser_push(self):
        board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)
        replay_browser_push_categories(self, board, lambda config: board.app(
            portal_reader=True, browser_push_config=config, project_admin_subject=board.provider.people["Sam"]["sub"],
        ), board.connect)
