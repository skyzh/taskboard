"""Verify personal ticket watch delivery through the signed board."""

from contextlib import closing
from unittest.mock import patch

from tasks_goal_outcomes import record_due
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

    def test_summary_and_inbox_can_change_independently_without_replaying_activity(self):
        board = self.board
        app = board.app(portal_reader=True)
        author, owner = board.login(app, "Avery")
        viewer, _ = board.login(app, "Blake")
        board.action(author, "create-task", {"title": "Follow a sample", "step": "Open the sample."})
        path = "/api/v1/tasks/T-1/watch"

        def set_mode(mode):
            expected = {"watching": mode != "off", "watch_mode": mode}
            self.assertEqual(board.call(viewer, path, method="POST", json={"watch_mode": mode}).json, expected)
            self.assertEqual(board.call(viewer, path).json, expected)

        def record(note):
            board.action(author, "record-activity", {"id": "T-1", "note": note})

        def activity():
            return {item["note"] for item in board.action(viewer, "my-activity")["items"]}

        def inbox():
            signed = {item["id"]: item["note"] for item in board.action(viewer, "my-watches")["items"]}
            visible = board.call(viewer, "/api/v1/notifications/inbox", query_string={
                "view": "unified", "state": "active", "type": "watched", "scope": "all",
            }).json["items"]
            self.assertEqual({item["id"] for item in visible}, signed.keys())
            return set(signed.values())

        def report():
            result = board.call(viewer, "/api/v1/reports/watched-tickets", query_string={"owner": owner}).json
            return {item["key"]: item["watch_mode"] for item in result["items"]}

        record("Before either watch.")
        self.assertEqual(board.call(viewer, path, method="POST", json={"watch": True}).json, {"watching": True})
        record("Both were enabled.")
        self.assertEqual(activity(), {"Both were enabled."})
        self.assertEqual(inbox(), {"Both were enabled."})

        set_mode("inbox_only")
        record("Only Inbox was enabled.")
        self.assertEqual(activity(), set())
        self.assertEqual(inbox(), {"Both were enabled.", "Only Inbox was enabled."})
        self.assertEqual(report(), {"T-1": "inbox_only"})

        set_mode("summary_and_inbox")
        self.assertEqual(activity(), set())
        self.assertEqual(inbox(), {"Both were enabled.", "Only Inbox was enabled."})
        record("Both were enabled again.")
        self.assertEqual(activity(), {"Both were enabled again."})
        self.assertEqual(inbox(), {"Both were enabled.", "Only Inbox was enabled.", "Both were enabled again."})

        set_mode("summary_only")
        record("Only Summary was enabled.")
        self.assertEqual(activity(), {"Both were enabled again.", "Only Summary was enabled."})
        self.assertEqual(inbox(), set())
        set_mode("inbox_only")
        self.assertEqual(activity(), set())
        self.assertEqual(inbox(), set())
        record("Only Inbox was enabled again.")
        self.assertEqual(inbox(), {"Only Inbox was enabled again."})
        set_mode("off")
        self.assertEqual(report(), {})
        self.assertEqual(inbox(), set())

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
            db.execute("ALTER TABLE task_watches DROP COLUMN summary_enabled")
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

    def test_goal_watch_modes_preserve_signed_runs_and_private_scope(self):
        board = self.board
        app = board.app(portal_reader=True)
        owner, owner_id = board.login(app, "Avery")
        watcher, watcher_id = board.login(app, "Blake")
        outsider, _ = board.login(app, "Quinn")
        with closing(board.connect()) as db, write(db):
            register(db, "LAB", "Restricted Goals", owner_id)
            mark_private(db, "LAB", [owner_id, watcher_id])

        with patch("tasks_core.timestamp", return_value="2030-04-01T17:00:00Z"):
            ticket = board.action(owner, "save-goal", {
                "project": "LAB", "kind": "standing", "summary": "Check the private sample",
            })["ticket"]
            goal_path = f"/api/v1/tasks/{ticket}/goal"
            goal_id = board.call(owner, goal_path).json["goal_id"]
            for action, minute in (("advance", "00"), ("review", "30")):
                board.action(owner, "save-goal-schedule", {
                    "goal_id": goal_id, "action": action, "state": "active", "cadence": "interval",
                    "time_zone": "UTC", "cadence_hours": 1, "anchor_at": f"2030-04-01T18:{minute}:00Z",
                })

        watch_path = f"/api/v1/goals/{ticket}/watch"
        ticket_watch_path = f"/api/v1/tasks/{ticket}/watch"

        def watch(mode):
            return board.call(watcher, watch_path, method="POST", json={"watch_mode": mode}).json

        def check_detail(mode):
            for result in (
                board.call(watcher, goal_path).json,
                board.call(watcher, f"/api/v1/goals/{goal_id}").json,
            ):
                self.assertEqual(result["ticket"], ticket)
                self.assertEqual((result["watching"], result["watch_mode"]), (mode != "off", mode))

        def report(viewer, **scope):
            return board.call(viewer, "/api/v1/reports", query_string={
                "view": "watching", "summary": "true", **scope,
            }).json["items"]

        def inbox(viewer, state="active"):
            return board.call(viewer, "/api/v1/notifications/inbox", query_string={
                "view": "unified", "scope": "all", "type": "watched", "state": state,
            }).json["items"]

        def activity():
            return board.action(watcher, "my-activity", query_string={"project": "LAB"})["items"]

        def complete(action, at, *, combined=False):
            with closing(board.connect()) as db, write(db):
                run, = record_due(db, at, recorded_at=at, project="LAB")
            self.assertTrue(run["key"].startswith(f"{action}:{goal_id}:"))
            args = {"goal_id": goal_id, "key": run["key"]}
            with patch("tasks_core.timestamp", return_value=at):
                board.call(watcher, f"/api/v1/goals/{goal_id}/runs/start", method="POST",
                           json={"key": run["key"]}, status=403)
                started = board.action(owner, "start-goal-run", args)["event_id"]
                outcome = {**args, "note": f"Completed the signed {action}."}
                if action == "review":
                    outcome["force_without_assessment"] = True
                    outcome["force_without_assessment_reason"] = "Verify watching a Review completed without an assessment."
                saved = board.action(owner, "complete-goal-run", outcome)
                self.assertEqual(board.action(owner, "complete-goal-run", outcome), saved)
            detail = board.call(owner, goal_path).json
            run_detail, = (row for row in detail["runs"] if row["key"] == run["key"])
            self.assertEqual(run_detail["completed_event_id"], saved["event_id"])
            self.assertIs(run_detail["includes_advance"], combined)
            return started, saved["event_id"]

        before = board.call(owner, goal_path).json
        board.call(outsider, goal_path, status=404)
        board.call(outsider, watch_path, status=404)
        board.call(outsider, watch_path, method="POST", json={"watch_mode": "summary_only"}, status=404)
        board.call(watcher, watch_path, method="POST", json={"watch_mode": "unexpected"}, status=400)
        board.call(watcher, ticket_watch_path, method="POST", json={"watch_mode": "summary_only"})
        check_detail("off")
        board.call(watcher, ticket_watch_path, method="POST", json={"watch_mode": "off"})
        self.assertEqual(watch("summary_only"), {"watching": True, "watch_mode": "summary_only"})
        self.assertEqual(board.call(watcher, ticket_watch_path).json["watch_mode"], "off")
        self.assertEqual(before, board.call(owner, goal_path).json)
        summary_events = {
            complete("advance", "2030-04-01T18:00:00Z")[1],
            complete("review", "2030-04-01T18:30:00Z")[1],
        }
        self.assertCountEqual([item["id"] for item in activity()], summary_events)
        self.assertEqual(inbox(watcher), [])
        self.assertEqual(report(outsider, scope="all"), [])
        self.assertEqual(report(watcher, project="T"), [])
        member, = report(watcher, scope="all")
        self.assertEqual(member["owner"], owner_id)
        row, = member["watched_tickets"]["items"]
        self.assertEqual((row["key"], row["goal_kind"], row["watch_mode"], row["goal_watch_mode"]),
                         (ticket, "standing", "off", "summary_only"))
        self.assertEqual(row["last_activity_at"], "2030-04-01T18:30:00Z")
        watched_row, = board.call(watcher, "/api/v1/reports/watched-tickets", query_string={
            "owner": owner_id, "scope": "all",
        }).json["items"]
        self.assertEqual(watched_row, row)
        check_detail("summary_only")

        self.assertEqual(watch("summary_and_inbox"), {"watching": True, "watch_mode": "summary_and_inbox"})
        check_detail("summary_and_inbox")
        self.assertEqual(inbox(watcher), [])
        board.call(watcher, ticket_watch_path, method="POST", json={"watch_mode": "summary_and_inbox"})
        self.assertEqual(len(report(watcher, scope="all")[0]["watched_tickets"]["items"]), 1)
        with patch("tasks_core.timestamp", return_value="2030-04-01T18:45:00Z"):
            board.action(owner, "record-activity", {"id": ticket, "note": "An ordinary Ticket Watch update."})
        ordinary = board.action(owner, "task-activity", query_string={"id": ticket, "limit": 1})["items"][0]["id"]
        advance_start, advance = complete("advance", "2030-04-01T19:00:00Z")
        with patch("tasks_core.timestamp", return_value="2030-04-01T19:15:00Z"):
            board.action(owner, "save-goal-work-setup", {
                "ticket": ticket, "advance_mode": "with_review",
                "review": {"local_time": "19:30", "time_zone": "UTC"},
            })
        # Editing the clock cannot repeat the daily Review completed at 18:30.
        with closing(board.connect()) as db, write(db):
            same_day = "2030-04-01T19:30:00Z"
            self.assertFalse(record_due(db, same_day, recorded_at=same_day, project="LAB"))
        review_start, combined = complete("review", "2030-04-02T19:30:00Z", combined=True)
        with closing(board.connect()) as db, write(db):
            db.execute("INSERT INTO extension_notifications (event_id, recipient) VALUES (?, ?)", (combined, watcher_id))
        delivered = {ordinary, advance_start, advance, review_start, combined}
        items = inbox(watcher)
        self.assertCountEqual([item["id"] for item in items], delivered)
        self.assertFalse(summary_events.intersection(delivered))
        self.assertEqual(inbox(outsider), [])
        self.assertEqual([item["id"] for item in activity()].count(combined), 1)
        outcomes = {advance, combined}
        for item in items:
            event, event_id = item["item"], item["id"]
            self.assertEqual((event["task_key"], event["id"]), (ticket, event_id))
            if event_id in outcomes:
                self.assertEqual(event.pop("goal_outcome_href"), f"#task-{ticket}?view=goal&project=LAB&goal-event={event_id}")
            self.assertEqual(board.call(watcher, f"/api/v1/activity/{event_id}").json, event)

        board.call(watcher, ticket_watch_path, method="POST", json={"watch_mode": "off"})
        self.assertCountEqual([item["id"] for item in inbox(watcher)], outcomes)
        self.assertCountEqual([item["id"] for item in activity()], outcomes | summary_events)
        watch("inbox_only")
        self.assertEqual(activity(), [])
        self.assertCountEqual([item["id"] for item in inbox(watcher)], outcomes)
        board.call(watcher, f"/api/v1/notifications/watched/{advance}/acknowledge?view=unified", method="POST")
        final = board.call(owner, goal_path).json
        self.assertEqual(final["owner"], owner_id)
        self.assertEqual(watch("off"), {"watching": False, "watch_mode": "off"})
        check_detail("off")
        self.assertEqual(final, board.call(owner, goal_path).json)
        self.assertEqual([item["id"] for item in inbox(watcher)], [combined])
        history, = inbox(watcher, "history")
        self.assertEqual(history["id"], advance)
        self.assertIn(f"goal-event={advance}", history["item"]["goal_outcome_href"])
        self.assertEqual(report(watcher, scope="all"), [])

    def test_legacy_goal_uses_personal_watch_without_materializing(self):
        board = self.board
        app = board.app(portal_reader=True)
        owner, _ = board.login(app, "Avery")
        watcher, _ = board.login(app, "Blake")
        with patch("tasks_goal_outcomes.materialize_created_goal"):
            ticket = board.action(owner, "save-goal", {
                "kind": "standing", "summary": "Check the legacy sample",
            })["ticket"]

        board.action(watcher, "watch-task", {"id": ticket, "watch_mode": "summary_and_inbox"})
        signed = board.action(watcher, "goal-outcome", query_string={"ticket": ticket})
        self.assertEqual((signed["goal_id"], signed["ticket"]), (ticket, ticket))
        self.assertEqual((signed["watching"], signed["watch_mode"]), (False, "off"))
        board.call(watcher, f"/api/v1/goals/{ticket}/watch", method="POST", json={"watch_mode": "summary_and_inbox"})
        signed = board.action(watcher, "goal-outcome", query_string={"ticket": ticket})
        self.assertEqual((signed["watching"], signed["watch_mode"]), (True, "summary_and_inbox"))
        public = board.call(app.test_client(), f"/api/v1/tasks/{ticket}/goal").json
        self.assertNotIn("watching", public)
        self.assertNotIn("watch_mode", public)
        with closing(board.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM goal_outcomes").fetchone()[0], 0)

    def test_goal_watch_delivers_existing_legacy_completion_types(self):
        board = self.board
        app = board.app(portal_reader=True)
        owner, _ = board.login(app, "Avery")
        watcher, _ = board.login(app, "Blake")
        now = "2030-04-01T17:00:00Z"
        with patch("tasks_core.timestamp", return_value=now):
            ticket = board.action(owner, "save-goal", {
                "kind": "dated", "summary": "Publish the sample", "deadline": "2030-04-10",
            })["ticket"]
            board.action(owner, "set-goal-review-time", {"id": ticket, "time": "09:00"})
            board.call(watcher, f"/api/v1/goals/{ticket}/watch", method="POST",
                       json={"watch_mode": "summary_and_inbox"})
            board.action(owner, "record-activity", {"id": ticket, "note": "An unrelated ticket update."})
            events = []
            for action in ("explore", "review"):
                data = {"id": ticket, "occurrence_key": f"{action}:{ticket}:2030-04-01",
                        "note": f"Recorded the scheduled {action}."}
                if action == "review":
                    data["force_without_assessment"] = True
                    data["force_without_assessment_reason"] = "Verify delivery of a legacy Review without an assessment."
                saved = board.action(owner, "complete-goal-occurrence", data)
                self.assertEqual(board.action(owner, "complete-goal-occurrence", data), saved)
                events.append(saved["event_id"])

        watched = board.action(watcher, "my-watches")["items"]
        summary = board.action(watcher, "my-activity")["items"]
        detail = board.call(watcher, f"/api/v1/tasks/{ticket}/goal").json
        self.assertCountEqual([run["completed_event_id"] for run in detail["runs"]], events)
        for items in (watched, summary):
            self.assertCountEqual([item["id"] for item in items], events)
            for item in items:
                self.assertEqual(item["goal_outcome_href"],
                                 f"#task-{ticket}?view=goal&project=T&goal-event={item['id']}")
