"""Signed FYI acknowledgments and private follow-up requests."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest.mock import patch

import test_tasks_service as fixture
from tasks_storage import write


class FyiSuggestionTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.app = self.board.app(portal_reader=True, project_admin_subject=self.board.provider.people["Sam"]["sub"])
        self.sender, self.owner = self.board.login(self.app, "Avery")
        self.reader, self.recipient = self.board.login(self.app, "Quinn")
        self.other, self.peer = self.board.login(self.app, "Sam")
        self.board.action(self.sender, "create-task", {"title": "Release review", "step": "Review the changes."})
        self.number = self.board.action(self.sender, "raise-attention", {
            "id": "T-1", "recipient": self.recipient, "intent": "fyi", "reason": "Reviewed the new chart.",
        })["id"]
        self.path = f"/api/v1/notifications/requests/{self.number}/handled?include=read_receipt"
        self.note = "Check counts.\nInclude zero values."

    def message(self, state="open"):
        page = self.board.call(self.reader, "/api/v1/notifications/inbox",
                               query_string={"view": "unified", "type": "fyi", "state": state}).json
        return page["items"][0]["item"]

    def body(self):
        item = self.message()
        return dict(expected_revision=item["revision"], fyi_target=item["fyi_target"],
                    ticket_event=item["ticket_event"], suggestion=self.note)

    def post(self, body, status=200):
        return self.board.call(self.reader, self.path, method="POST", json=body, status=status).json

    def advance(self, transition, **fields):
        self.board.action(self.sender, "advance-task", dict(id="T-1", transition=transition,
                                                          note="Check the totals.", **fields))

    def detail(self, client):
        return self.board.call(client, "/api/v1/tasks/T-1").json

    def test_ready_retry_privacy_and_history(self):
        body = self.body()
        self.board.call(self.other, self.path, method="POST", json=body, status=404)
        first = self.post(body)
        self.assertTrue(first["newly_acknowledged"])
        self.assertEqual(self.post(body), dict(first, newly_acknowledged=False))
        self.post(dict(body, suggestion="Different."), 409)
        detail = self.detail(self.sender)
        self.assertEqual(detail["task"]["state"], "ready")
        self.assertEqual(detail["task"]["event_id"], first["ready_event_id"])
        saved, = detail["fyi_suggestions"]
        self.assertEqual((saved["author"], saved["text"], saved["revision"]), (self.recipient, self.note, 0))
        for client in self.other, self.app.test_client():
            self.assertNotIn("Check counts.", str(self.detail(client)))
        history = self.message("history")
        self.assertEqual(history["suggestion"], self.note)
        self.assertNotIn("answer", history)
        self.assertNotIn("choices", history)

    def test_done_and_whitespace(self):
        self.advance("start")
        self.advance("done")
        body = self.body()
        self.post(dict(body, suggestion=" \n  "))
        self.assertEqual(self.detail(self.sender)["task"]["event_id"], body["ticket_event"])
        self.post(body, 409)

    def test_reopen_done_once(self):
        self.advance("start")
        self.advance("done")
        body = self.body()
        self.board.provider.issued.discard("Quinn")
        second, _ = self.board.login(self.app, "Quinn")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda client: self.board.call(
                client, self.path, method="POST", json=body).json, [self.reader, second]))
        self.assertEqual(len({row["ready_event_id"] for row in results}), 1)
        self.assertCountEqual([row["newly_acknowledged"] for row in results], [True, False])
        self.assertEqual(self.detail(self.sender)["task"]["state"], "ready")

    def test_changed_state_and_human_decision(self):
        old = self.body()
        self.advance("start")
        self.post(old, 409)
        started = self.body()
        self.advance("assign-human", on=self.peer, options='["CSV", "JSON"]')
        self.post(started, 409)
        self.post(self.body(), 409)
        self.post(dict(old, suggestion=""))
        self.assertIn("ticket_question", self.detail(self.other))

    def test_edit_and_missing_revision(self):
        old = self.body()
        self.board.action(self.sender, "edit-fyi", {"id": "T-1", "request_id": self.number,
                                                    "expected_revision": 0, "reason": "Revised chart."})
        self.post(old, 409)
        with closing(self.board.connect()) as db, write(db):
            db.execute("DELETE FROM attention_fyi_revisions WHERE request_id = ?", (self.number,))
        self.post(old, 409)
        self.post(self.body(), 409)
        self.assertIsNone(self.message()["handled_at"])

    def test_rollback(self):
        body = self.body()
        with patch("tasks_notification_log.queue_owned_ready", side_effect=ValueError("failed wake")):
            with self.assertLogs(self.app.logger, level="ERROR"):
                self.post(body, 500)
        self.assertEqual(self.body(), body)
        self.assertNotIn("fyi_suggestions", self.detail(self.sender))
        self.post(body)

    def test_deferred_fyi_and_independent_question(self):
        question = self.board.action(self.sender, "raise-attention", {
            "id": "T-1", "recipient": self.recipient, "reason": "Which format?",
            "intent": "ask", "options": '["CSV", "JSON"]',
        })
        body = self.body()
        self.board.call(self.reader, f"/api/v1/notifications/requests/{self.number}/reminder",
                        method="PUT", json={"date": "2040-04-03"})
        self.assertEqual(self.message("deferred")["remind_on"], "2040-04-03")
        self.post(body)
        with closing(self.board.connect()) as db:
            row = db.execute("SELECT handled_at, answer FROM attention_requests WHERE id = ?",
                             (question["id"],)).fetchone()
            self.assertEqual(tuple(row), (None, None))

    def test_race_with_sender(self):
        body = self.body()
        def submit(editing):
            client = self.sender if editing else self.reader
            path = f"/api/v1/tasks/T-1/requests/{self.number}/edit" if editing else self.path
            payload = {"expected_revision": 0, "reason": "Second report."} if editing else body
            return client.post(fixture.BASE + path, base_url=fixture.ORIGIN, json=payload,
                               headers={fixture.PORTAL_HEADER: fixture.PORTAL_FIXTURE}).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            edit, suggest = pool.map(submit, [True, False])
        self.assertCountEqual([edit, suggest], [200, 409])
        if edit == 200:
            self.assertEqual(self.message()["revision"], 1)
            self.assertNotIn("fyi_suggestions", self.detail(self.sender))
        else:
            self.assertEqual(self.message("history")["suggestion"], self.note)

    def test_stale_revision_after_paired_loss(self):
        body = self.body()
        self.board.action(self.sender, "edit-fyi", {"id": "T-1", "request_id": self.number,
                                                    "expected_revision": 0, "reason": "Changed."})
        with closing(self.board.connect()) as db, write(db):
            db.execute("DELETE FROM attention_fyi_revisions WHERE request_id = ?", (self.number,))
            db.execute("DELETE FROM audit_events WHERE operation = 'edit-fyi'")
        self.post(body, 409)
        self.post(dict(body, suggestion=""), 409)
        self.assertIsNone(self.message()["handled_at"])

    def test_revoked_recipient(self):
        self.board.call(self.other, "/api/v1/projects", method="POST", json={
            "prefix": "LAB", "title": "Restricted", "visibility": "ring1",
        })
        path = "/api/v1/projects/LAB/ring1"
        for key in self.owner, self.recipient:
            self.board.call(self.other, path, method="PUT", json={"principal": key, "allowed": True})
        self.board.action(self.sender, "create-task", {"project": "LAB", "title": "Trial", "step": "Review."})
        number = self.board.action(self.sender, "raise-attention", {
            "id": "LAB-1", "recipient": self.recipient, "intent": "fyi", "reason": "Review ready.",
        })["id"]
        row, = self.board.call(self.reader, "/api/v1/notifications/inbox",
                               query_string={"view": "unified", "project": "LAB"}).json["items"]
        item = row["item"]
        self.board.call(self.other, path, method="PUT", json={"principal": self.recipient, "allowed": False})
        self.board.call(self.reader, f"/api/v1/notifications/requests/{number}/handled", method="POST", status=404,
                        json=dict(expected_revision=0, suggestion=self.note, fyi_target=item["fyi_target"],
                                  ticket_event=item["ticket_event"]))
        with closing(self.board.connect()) as db:
            self.assertIsNone(db.execute("SELECT handled_at FROM attention_requests WHERE id = ?", (number,)).fetchone()[0])
        self.assertNotIn("fyi_suggestions", self.board.call(self.sender, "/api/v1/tasks/LAB-1").json)

    def test_latest_ten_and_retained_history(self):
        original = self.body()
        self.post(original)
        for i in range(10):
            number = self.board.action(self.sender, "raise-attention", {
                "id": "T-1", "recipient": self.recipient, "intent": "fyi", "reason": f"Check {i}",
            })["id"]
            self.board.call(self.reader, f"/api/v1/notifications/requests/{number}/handled",
                            method="POST", json=dict(self.body(), suggestion=f"Comment {i}"))
        entries = self.detail(self.sender)["fyi_suggestions"]
        self.assertEqual([item["text"] for item in entries], [f"Comment {i}" for i in reversed(range(10))])
        self.assertFalse(self.post(original)["newly_acknowledged"])
        with closing(self.board.connect()) as db:
            self.assertIsNone(db.execute("SELECT key FROM board_settings WHERE key LIKE 'fyi_suggestion:%'").fetchone())
            self.assertEqual(tuple(db.execute("SELECT answer, resolved_by FROM attention_requests WHERE id = ?",
                                              (self.number,)).fetchone()), (None, None))

    def test_import_retains_private_receipt(self):
        if not self.postgres_dsn:
            self.skipTest("Requires a disposable PostgreSQL target")
        import tasks_storage_import

        source = FyiSuggestionTest()
        self.addCleanup(source.doCleanups)
        source.setUp()
        body = source.body()
        receipt = source.post(body)
        target = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(target.doCleanups)
        target.setUp()
        tasks_storage_import.import_snapshot(source.board.database, target.postgres_dsn)
        app = target.app(portal_reader=True)
        sender, _ = target.login(app, "Avery")
        reader, _ = target.login(app, "Quinn")
        other, _ = target.login(app, "Sam")
        detail = target.call(sender, "/api/v1/tasks/T-1").json
        self.assertEqual(detail["fyi_suggestions"][0]["text"], self.note)
        self.assertNotIn("Check counts.", str(target.call(other, "/api/v1/tasks/T-1").json))
        history = target.call(reader, "/api/v1/notifications/inbox",
                              query_string={"view": "unified", "state": "history"}).json
        self.assertEqual(history["items"][0]["item"]["suggestion"], self.note)
        replay = target.call(reader, source.path, method="POST", json=body).json
        self.assertEqual(replay, dict(receipt, newly_acknowledged=False))
