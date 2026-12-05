"""Verify personal ticket watch delivery through the signed board."""

from contextlib import closing

from tasks_projects import register, resolve
from tasks_ring1 import mark_private
from tasks_storage import write
import test_tasks_service as fixture


class TicketWatchModesTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)

    def test_modes_keep_summary_membership_and_scope_while_muting_ticket_delivery(self):
        board = self.board
        app = board.app(portal_reader=True)
        author, author_id = board.login(app, "Avery")
        agent, _ = board.login(app, "Blake")
        sam, sam_id = board.login(app, "Sam")
        quinn, _ = board.login(app, "Quinn")
        summary = {"watching": True, "watch_mode": "summary_only"}
        inbox = {"watching": True, "watch_mode": "summary_and_inbox"}
        off = {"watching": False, "watch_mode": "off"}
        with closing(board.connect()) as db, write(db):
            register(db, "LAB", "Restricted fixture", author_id)
            mark_private(db, "LAB", [author_id, sam_id])
        for project in ("T", "LAB"):
            board.action(author, "create-task", {
                "project": project, "title": "Follow a sample", "step": "Open the sample.",
            })

        def route(ticket):
            return f"/api/v1/tasks/{ticket}/watch"

        def mode(viewer, ticket, value):
            return board.call(viewer, route(ticket), method="POST", json={"watch_mode": value}).json

        def activity(note):
            board.action(author, "record-activity", {"id": "T-1", "note": note})
            event, = board.action(author, "task-activity", query_string={"id": "T-1", "limit": 1})["items"]
            return event["id"]

        def notifications(viewer=sam, state="active", **filters):
            return board.call(viewer, "/api/v1/notifications/inbox", query_string={
                "view": "unified", "scope": "all", "state": state, **filters,
            }).json["items"]

        def watched(viewer=sam, state="active"):
            return {row["id"] for row in notifications(viewer, state, type="watched")}

        def report_modes(viewer, **scope):
            rows = board.call(viewer, "/api/v1/reports/watched-tickets", query_string={
                "owner": author_id, **scope,
            }).json["items"]
            return {row["key"]: row["watch_mode"] for row in rows}

        self.assertEqual(board.call(sam, route("T-1")).json, off)
        self.assertEqual(mode(sam, "LAB-1", "summary_only"), summary)
        board.call(quinn, route("LAB-1"), method="POST", json={"watch_mode": "summary_only"}, status=404)
        board.call(sam, route("T-1"), method="POST", json={"watch_mode": "other"}, status=400)
        board.call(sam, route("T-1"), method="POST", json={"watch_mode": "off", "watch": True}, status=400)
        for viewer in (sam, quinn):
            self.assertEqual(board.call(viewer, route("T-1"), method="POST", json={"watch": True}).json,
                             {"watching": True})
            self.assertEqual(board.call(viewer, route("T-1")).json, inbox)
        board.action(agent, "watch-task", {"id": "T-1", "watch_mode": "summary_only"})
        self.assertEqual(board.call(agent, route("T-1")).json, summary)

        read_event = activity("A read sample.")
        ack = f"/api/v1/notifications/watched/{read_event}/acknowledge?view=unified"
        board.call(sam, ack, method="POST")
        deferred = activity("A deferred sample.")
        board.call(sam, f"/api/v1/notifications/watched/{deferred}/reminder",
                   method="PUT", json={"date": "2099-01-01"})
        extension = activity("A separate delivery for the same ticket.")
        with closing(board.connect()) as db, write(db):
            db.execute("INSERT INTO extension_notifications (event_id, recipient) VALUES (?, ?)", (extension, sam_id))
        self.assertEqual(watched(state="deferred"), {deferred})
        self.assertEqual(watched(), {deferred, extension})
        self.assertEqual(len(notifications(type="watched")), 2)

        self.assertEqual(mode(sam, "T-1", "summary_only"), summary)
        self.assertEqual(board.call(sam, route("T-1"), method="POST", json={"watch": True}).json, {"watching": True})
        self.assertEqual(board.call(sam, route("T-1")).json, summary)
        during = activity("An update during the mute.")
        ask_id = board.action(author, "raise-attention", {
            "id": "T-1", "recipient": sam_id, "intent": "ask", "reason": "Which sample?",
            "options": '["CSV","JSON"]',
        })["id"]
        self.assertEqual(watched(), {extension})
        self.assertEqual(watched(state="deferred"), set())
        self.assertEqual(watched(state="history"), {read_event})
        self.assertEqual(watched(quinn), {read_event, deferred, extension, during})
        self.assertEqual([row["id"] for row in notifications(type="question")], [ask_id])
        self.assertEqual(board.action(agent, "my-watches")["items"], [])
        related = board.action(agent, "my-activity")["items"]
        self.assertIn(during, {event["id"] for event in related})
        board.call(sam, f"/api/v1/notifications/watched/{deferred}/acknowledge?view=unified",
                   method="POST", status=404)

        self.assertEqual(report_modes(sam, project="T"), {"T-1": "summary_only"})
        self.assertEqual(report_modes(sam, scope="all"), {"T-1": "summary_only", "LAB-1": "summary_only"})
        self.assertEqual(report_modes(quinn, scope="all"), {"T-1": "summary_and_inbox"})
        embedded, = board.call(sam, "/api/v1/reports", query_string={
            "scope": "all", "view": "watching",
        }).json["items"]
        self.assertEqual({row["key"]: row["watch_mode"] for row in embedded["watched_tickets"]["items"]},
                         {"T-1": "summary_only", "LAB-1": "summary_only"})

        self.assertEqual(mode(sam, "T-1", "summary_and_inbox"), inbox)
        resumed = activity("A new update after resuming.")
        self.assertEqual(mode(sam, "T-1", "summary_and_inbox"), inbox)
        self.assertEqual(watched(), {extension, resumed})
        self.assertEqual(watched(state="history"), {read_event})
        self.assertEqual(mode(sam, "T-1", "off"), off)
        self.assertEqual(watched(), {extension})
        self.assertEqual(watched(state="history"), {read_event})
        self.assertEqual(report_modes(sam, project="T"), {})

        board.action(agent, "watch-task", {"id": "T-1", "watch_mode": "summary_and_inbox"})
        self.assertEqual(board.action(agent, "my-watches")["items"], [])
        related = board.action(agent, "my-activity")["items"]
        self.assertIn(during, {event["id"] for event in related})

    def test_prepared_watch_schema_keeps_existing_cutoff_and_delivery(self):
        board = self.board
        app = board.app(portal_reader=True)
        author, _ = board.login(app, "Avery")
        sam, sam_id = board.login(app, "Sam")
        board.action(author, "create-task", {"title": "Legacy sample", "step": "Open the sample."})
        board.action(author, "record-activity", {"id": "T-1", "note": "Before the watch."})
        route = "/api/v1/tasks/T-1/watch"
        board.call(sam, route, method="POST", json={"watch": True})
        board.action(author, "record-activity", {"id": "T-1", "note": "After the watch."})
        with closing(board.connect()) as db, write(db):
            task_id = resolve(db, "T-1")
            db.execute("ALTER TABLE task_watches DROP COLUMN watch_mode")
            db.execute("ALTER TABLE task_watches DROP COLUMN inbox_after_event")
            cutoff = db.execute("SELECT after_event FROM task_watches WHERE task_id = ? AND watcher = ?",
                                (task_id, sam_id)).fetchone()["after_event"]

        with self.assertRaisesRegex(ValueError, r"Taskboard schema is missing task_watches\.inbox_after_event"):
            board.app(schema_operation="check")
        receipt = board.app(schema_operation="upgrade")
        self.assertEqual(receipt["applied_revision"], receipt["target_revision"])
        board.provider.issued.discard("Sam")
        reloaded = board.app(portal_reader=True, schema_startup="validate-only")
        sam, _ = board.login(reloaded, "Sam")
        self.assertEqual(board.call(sam, route).json, {"watching": True, "watch_mode": "summary_and_inbox"})
        updates = board.call(sam, "/api/v1/notifications/watched").json["items"]
        self.assertEqual([row["note"] for row in updates], ["After the watch."])
        with closing(board.connect()) as db:
            existing = db.execute("SELECT after_event FROM task_watches WHERE task_id = ? AND watcher = ?",
                                  (task_id, sam_id)).fetchone()["after_event"]
        self.assertEqual(existing, cutoff)
