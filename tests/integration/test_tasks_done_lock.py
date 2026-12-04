"""Check terminal ticket edit permissions through both shared interfaces."""

from contextlib import closing
from io import BytesIO
from uuid import uuid4

import test_tasks_service as fixtures
from tasks_attachments import FilesystemStorage, PostgresStorage
from tasks_core import record
from tasks_storage import write


TICKET = "/api/v1/tasks/T-1"
ATTACHMENTS = TICKET + "/attachments"
SOURCE = "https://example.test/completed-work"


class DoneLockTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        if self.postgres_dsn:
            storage = PostgresStorage()
        else:
            files = self.board.scratch / "attachments"
            files.mkdir()
            storage = FilesystemStorage(files)
        self.app = self.board.app(
            portal_reader=True,
            project_roster={self.board.provider.people["Avery"]["sub"]: "Avery"},
            attachment_storage=storage,
        )
        self.agent, self.agent_id = self.board.login(self.app, "Avery")
        self.human, manager_id = self.board.login(self.app, "Quinn")
        self.reader, _ = self.board.login(self.app, "Blake")
        self.board.cli("register-project", "T", "Taskboard", "--dri", manager_id)
        self.board.action(self.agent, "create-task", {
            "title": "Inspect the completed work", "brief": "Read the verified evidence.",
            "step": "Check the result.",
        })
        self.board.action(self.agent, "edit-checklist", {
            "id": "T-1", "action": "add", "label": "Preserve this step.",
        })
        self.board.action(self.agent, "link-reference", {
            "id": "T-1", "label": "Original link", "url": SOURCE,
        })

    def detail(self, client):
        return self.board.call(client, TICKET).json

    def test_done_ticket_blocks_new_attention_but_keeps_exact_replays_and_answers(self):
        board = self.board
        recipient, recipient_id = board.login(self.app, "Sam")
        question = {
            "kind": "attention", "recipient": recipient_id, "reason": "Choose the evidence.",
            "request_key": "before-done-question", "options": ["Activity", "File"],
            "selection_mode": "single",
        }
        fyi = {
            "id": "T-1", "intent": "fyi", "recipient": recipient_id, "reason": "The fixture is ready.",
            "request_key": "before-done-fyi",
        }
        path = TICKET + "/needs-you"
        sent_question = board.call(self.agent, path, method="POST", json=question).json
        sent_fyi = board.action(self.agent, "raise-attention", fyi)
        edit = {"id": "T-1", "request_id": sent_fyi["id"], "expected_revision": 0, "reason": "The result is saved."}
        edited_fyi = board.action(self.agent, "edit-fyi", edit)
        with closing(board.connect()) as db, write(db):
            record(db, 1, "done", self.agent_id, "done", "Fixture complete.", None, [])
        replay = board.call(self.agent, path, method="POST", json=question).json
        self.assertEqual(replay["id"], sent_question["id"])
        self.assertEqual(board.action(self.agent, "raise-attention", fyi), sent_fyi)
        self.assertEqual(board.action(self.agent, "edit-fyi", edit), edited_fyi)
        sent = board.action(self.agent, "my-sent-requests", query_string={"id": "T-1"})["items"]
        fyi_row = next(row for row in sent if row["id"] == sent_fyi["id"])
        self.assertEqual((fyi_row["can_edit"], fyi_row["revision"], fyi_row["reason"]),
                         (False, 1, edit["reason"]))
        new_edit = {"expected_revision": 1, "reason": "The new text must not be stored."}
        responses = (
            board.call(self.agent, path, method="POST", status=409,
                       json={**question, "request_key": "after-done-question"}),
            board.action(self.agent, "raise-attention", {**fyi, "request_key": "after-done-fyi"}, status=409),
            board.action(self.agent, "edit-fyi", {**edit, **new_edit}, status=409),
            board.call(self.agent, f"{TICKET}/requests/{sent_fyi['id']}/edit",
                       method="POST", json=new_edit, status=409),
        )
        for response in responses:
            body = response if isinstance(response, dict) else response.json
            self.assertIn("read-only while Done", body["error"])
        pending = board.call(recipient, "/api/v1/notifications/requests").json["items"]
        self.assertEqual({row["id"] for row in pending}, {sent_question["id"], sent_fyi["id"]})
        answer = board.call(recipient, f"/api/v1/notifications/requests/{sent_question['id']}/answer",
                            method="POST", json={"choice": "Activity"}).json
        self.assertEqual(answer["answer_choice"], "Activity")
        acknowledged = board.call(recipient, f"/api/v1/notifications/requests/{sent_fyi['id']}/handled",
                                  method="POST", json={"expected_revision": 1}).json
        self.assertEqual(acknowledged["id"], sent_fyi["id"])
        self.assertEqual(self.detail(self.agent)["task"]["state"], "done")

    def test_legacy_done_ticket_rejects_writes_until_reopened(self):
        board = self.board
        with closing(board.connect()) as db, write(db):
            record(db, 1, "done", self.agent_id, "done", "Verified the original result.", None,
                   [("Original result", "https://example.test/evidence")])
        before = self.detail(self.human)
        history = board.call(self.human, TICKET + "/activity").json["items"]
        self.assertEqual(history[0]["note"], "Verified the original result.")
        self.assertEqual(history[0]["links"][0]["url"], "https://example.test/evidence")
        self.assertEqual(before["ownership_actions"], ["reopen"])
        self.assertEqual(self.detail(self.reader)["ownership_actions"], [])
        signed = board.action(self.agent, "task", query_string={"id": "T-1"})
        for detail in (before, signed):
            self.assertEqual(detail["task"]["state"], "done")
            self.assertTrue(detail["done_locked"])
            self.assertFalse(detail["can_edit_details"])
            self.assertFalse(detail["can_edit_checklist_text"])
            self.assertFalse(detail["tag_editable"])
            self.assertEqual([row["url"] for row in detail["sources"]], [SOURCE])
            self.assertNotIn("removal_key", detail["sources"][0])
        changes = {"title": "Unapproved change", "reason": "This ticket has not reopened."}
        board.call(self.human, TICKET + "/details", method="POST", json=changes, status=409)
        board.action(self.agent, "edit-task-details", {"id": "T-1", **changes}, status=409)
        board.call(self.human, TICKET + "/checklist", method="POST", status=409,
                   json={"action": "rename", "position": 1, "label": "Changed step."})
        board.call(self.human, TICKET + "/activity", method="POST", json={"note": "Browser edit."}, status=409)
        board.action(self.agent, "record-activity", {"id": "T-1", "note": "Signed edit."}, status=409)
        board.action(self.agent, "link-reference", {
            "id": "T-1", "label": "Changed link", "url": SOURCE,
        }, status=409)
        self.assertEqual(self.detail(self.human), before)
        self.assertEqual(board.call(self.human, TICKET + "/activity").json["items"], history)

        board.action(self.reader, "watch-task", {"id": "T-1", "watch": True})
        self.assertTrue(self.detail(self.reader)["watching"])
        board.call(self.reader, TICKET + "/ownership", method="POST", status=403,
                   json={"action": "reopen", "reason": "This reader cannot reopen it."})
        board.call(self.human, TICKET + "/ownership", method="POST",
                   json={"action": "reopen", "reason": "The evidence needs a follow-up."})
        reopened = self.detail(self.human)
        self.assertEqual(reopened["task"]["state"], "ready")
        self.assertFalse(reopened.get("done_locked", False))
        self.assertTrue(reopened["can_edit_details"])
        board.call(self.human, TICKET + "/details", method="POST",
                   json={**changes, "reason": "The ticket has reopened."})
        self.assertEqual(self.detail(self.human)["task"]["title"], changes["title"])
        events = board.call(self.human, TICKET + "/activity").json["items"]
        completion = next(event for event in events if event["id"] == history[0]["id"])
        for field in ("action", "state", "actor", "at", "note", "links"):
            self.assertEqual(completion[field], history[0][field])

    def test_closed_ticket_keeps_files_and_links_and_rejects_a_stale_selection(self):
        board = self.board
        contents = b"Original attachment bytes."
        upload_id = uuid4().hex

        def upload(data, key, status):
            response = board.call(self.human, ATTACHMENTS, method="POST", status=status, data={
                "file": (BytesIO(data), "result.txt", "text/plain"), "upload_id": key,
            })
            self.addCleanup(response.request.input_stream.close)
            return response.json

        item = upload(contents, upload_id, 201)["attachment"]
        download = item["download_url"].removeprefix(fixtures.BASE)
        file_path = ATTACHMENTS + "/" + item["id"]
        stale_key = self.detail(self.human)["sources"][0]["removal_key"]
        board.call(self.human, TICKET + "/closure", method="POST",
                   json={"reason": "The completed work was superseded."})
        closed = self.detail(self.human)
        self.assertEqual(closed["task"]["state"], "done")
        self.assertEqual(closed["task"]["display_state"], "closed")
        self.assertTrue(closed["done_locked"])
        self.assertNotIn("removal_key", closed["sources"][0])
        self.assertEqual(upload(contents, upload_id, 200)["attachment"], item)
        self.assertEqual(upload(b"Changed bytes.", upload_id, 409)["code"], "upload_id_conflict")
        self.assertEqual(upload(contents, uuid4().hex, 409)["code"], "ticket_done_locked")

        removal = {"removal_key": stale_key}
        browser_denial = board.call(self.human, TICKET + "/link-removals", method="POST",
                                    json=removal, status=409).json
        signed_denial = board.action(self.agent, "remove-ticket-link", {"id": "T-1", **removal}, status=409)
        self.assertEqual(browser_denial["error"], signed_denial["error"])
        self.assertIn("Reopen", browser_denial["error"])
        board.call(self.human, file_path, method="DELETE", status=409)
        board.action(self.agent, "remove-attachment", {"id": "T-1", "attachment_id": item["id"]}, status=409)
        attachments = board.call(self.human, ATTACHMENTS).json
        self.assertFalse(attachments["can_edit"])
        self.assertEqual(attachments["attachments"], [item])
        self.assertEqual(board.call(self.human, download).data, contents)
        self.assertEqual(self.detail(self.human)["sources"], closed["sources"])

        board.action(self.agent, "change-ownership", {
            "id": "T-1", "action": "reopen", "reason": "Review the disposition.",
            "force": True, "force_reason": "The owner is reopening the ticket.",
        })
        created = self.detail(self.human)
        self.assertEqual(created["task"]["state"], "ready")
        self.assertTrue(board.call(self.human, ATTACHMENTS).json["can_edit"])
        key = created["sources"][0]["removal_key"]
        self.assertNotEqual(key, stale_key)
        stale = board.call(self.human, TICKET + "/link-removals", method="POST", json=removal, status=409).json
        self.assertIn("Refresh", stale["error"])
        board.call(self.human, TICKET + "/link-removals", method="POST", json={"removal_key": key})
        self.assertEqual(self.detail(self.human)["sources"], [])
        board.call(self.human, file_path, method="DELETE", status=204)
