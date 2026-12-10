"""Exercise the shared Ask read separately from personal Inbox actions."""

from contextlib import closing
from unittest.mock import patch

import test_tasks_service as service
from tasks_projects import register, resolve
from tasks_storage import write


SHARED_ASKS = "/api/v1/notifications/asks"
PERSONAL_REQUESTS = "/api/v1/notifications/requests"


class SharedAsksTest(service.BackendTestCase):
    def setUp(self):
        self.fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        admin = self.fixture.provider.people["Sam"]["sub"]
        self.app = self.fixture.app(portal_reader=True, project_admin_subject=admin)
        self.sender, self.sender_id = self.fixture.login(self.app, "Avery")
        self.recipient, self.recipient_id = self.fixture.login(self.app, "Sam")
        self.human, self.human_id = self.fixture.login(self.app, "Quinn")
        self.agent, _ = self.fixture.login(self.app, "Blake")
        self.call, self.action = self.fixture.call, self.fixture.action

    def ticket(self, title, project="T"):
        return self.action(self.sender, "create-task", {
            "project": project, "title": title, "step": "Check the fictional sample.",
        })["receipt"].split()[0]

    def question(self, ticket, question):
        return self.action(self.sender, "raise-attention", {
            "id": ticket, "recipient": self.recipient_id, "intent": "ask", "reason": question,
            "options": '["Use the sample"]',
        })["id"]

    def decision(self, ticket):
        self.action(self.sender, "advance-task", {
            "id": ticket, "transition": "start", "note": "Prepare the sample.",
        })
        self.action(self.sender, "advance-task", {
            "id": ticket, "transition": "assign-human", "note": "Which sample format?",
            "on": self.recipient_id, "options": '["CSV", "JSON"]', "selection_mode": "single",
        })
        return self.fixture.task_event(self.sender, ticket)["event"]

    def read(self, viewer, *, status=200, **params):
        browser = self.call(viewer, SHARED_ASKS, status=status, query_string=params)
        self.assertEqual(browser.headers["Cache-Control"], "no-store")
        signed = self.action(viewer, "shared-asks", status=status, query_string=params)
        signed.pop("next_step", None)
        self.assertEqual(signed, browser.json)
        return browser.json

    def membership(self, principal, allowed):
        self.call(self.recipient, "/api/v1/projects/LAB/ring1", method="PUT",
                  json={"principal": principal, "allowed": allowed})

    def test_live_visibility_filters_rows_exact_reads_counts_and_pages(self):
        self.call(self.recipient, "/api/v1/projects", method="POST", json={
            "prefix": "LAB", "title": "Fictional restricted project", "visibility": "ring1",
        })
        self.membership(self.sender_id, True)
        self.membership(self.human_id, True)
        with closing(self.fixture.connect()) as db, write(db):
            register(db, "EMPTY", "Empty fixture", self.sender_id)

        with patch("tasks_core.timestamp", return_value="2026-12-10T10:00:00Z"):
            public_ticket = self.ticket("Public export")
            public_question = self.question(public_ticket, "Which public export?")
        with patch("tasks_core.timestamp", return_value="2026-12-10T10:01:00Z"):
            decision_ticket = self.ticket("Public sample format")
            public_decision = self.decision(decision_ticket)
        with patch("tasks_core.timestamp", return_value="2026-12-10T10:02:00Z"):
            private_ticket = self.ticket("Private export", "LAB")
            private_question = self.question(private_ticket, "Which restricted export?")
        with patch("tasks_core.timestamp", return_value="2026-12-10T10:03:00Z"):
            linked_ticket = self.ticket("Legacy cross-project export")
            linked_question = self.question(linked_ticket, "Which linked export?")
        # An older stored relationship can predate the current same-Ring write checks.
        with closing(self.fixture.connect()) as db, write(db):
            db.execute("UPDATE attention_requests SET unblocks_task_id = ? WHERE id = ?",
                       (resolve(db, private_ticket), linked_question))

        anonymous = self.app.test_client()
        self.read(anonymous, status=401, scope="all")
        self.read(self.agent, status=404, project="LAB")
        for identifier in (private_question, linked_question):
            self.read(self.agent, status=404, scope="all", kind="question", request_id=identifier)

        all_projects = {"scope": "all", "count": "true"}
        member_page = self.read(self.human, limit=2, **all_projects)
        self.assertEqual(member_page["remaining_count"], 4)
        self.assertEqual([row["ticket"] for row in member_page["items"]], [linked_ticket, private_ticket])
        cursor = member_page["next_cursor"]
        self.assertIsNotNone(cursor)
        public_page = self.read(self.agent, **all_projects)
        self.assertEqual(public_page["remaining_count"], 2)
        self.assertEqual([(row["kind"], row["id"], row["ticket"]) for row in public_page["items"]], [
            ("decision", public_decision, decision_ticket), ("question", public_question, public_ticket),
        ])
        self.assertEqual(self.read(self.human, before=cursor, limit=2, **all_projects), public_page)
        self.assertEqual(self.read(self.agent, before=cursor, **all_projects), public_page)

        self.assertEqual(self.read(self.human, project="T", count="true")["remaining_count"], 3)
        private_page = self.read(self.human, project="LAB", count="true")
        exact = self.read(self.human, scope="all", kind="question", request_id=private_question, count="true")
        self.assertEqual(private_page, exact)
        self.assertEqual(self.read(self.human, limit=2, count="true"), member_page)
        self.assertEqual(self.read(self.human, kind="question", request_id=private_question, count="true"), exact)
        self.assertEqual(private_page["remaining_count"], 1)
        self.assertEqual(self.read(self.agent, kind="decision", **all_projects)["items"], public_page["items"][:1])
        self.assertEqual(self.read(self.agent, project="EMPTY", count="true"), {
            "items": [], "next_cursor": None, "remaining_count": 0,
        })
        self.read(self.agent, status=400, scope="all", request_id=public_question)

        self.membership(self.human_id, False)
        self.assertEqual(self.read(self.human, **all_projects), public_page)
        self.assertEqual(self.read(self.human, before=cursor, **all_projects), public_page)
        self.read(self.human, status=404, scope="all", kind="question", request_id=private_question)
        self.read(self.human, status=404, scope="all", kind="question", request_id=linked_question)
        self.call(self.human, f"/api/v1/tasks/{private_ticket}", status=404)

    def test_shared_metadata_keeps_existing_personal_authority_and_activity_deletion(self):
        ticket = self.ticket("Public sample access")
        question = self.question(ticket, "Which sample belongs in the report?")
        shared = {"kind": "question", "request_id": question}
        row, = self.read(self.human, **shared)["items"]
        self.assertEqual(set(row), {
            "id", "kind", "ticket", "ticket_title", "question", "sender", "recipient", "at", "state",
            "sender_profile", "recipient_profile",
        })
        self.assertEqual((row["sender"], row["recipient"], row["state"]),
                         (self.sender_id, self.recipient_id, "open"))
        answer = {"answer": "Use the sample.", "other": True}
        request = f"{PERSONAL_REQUESTS}/{question}"
        cancel = f"/api/v1/tasks/{ticket}/requests/{question}/cancel"
        self.call(self.human, SHARED_ASKS, method="POST", json=shared, status=405)
        self.action(self.agent, "shared-asks", shared, status=405)
        self.call(self.human, f"{request}/answer", method="POST", json=answer, status=404)
        self.call(self.agent, f"{request}/handled", method="POST", status=404)
        self.call(self.human, f"{request}/reminder", method="PUT", json={"date": "2099-01-01"}, status=404)
        self.call(self.human, cancel, method="POST", status=404)
        for outsider in (self.human, self.agent):
            self.assertEqual(self.call(outsider, PERSONAL_REQUESTS).json["items"], [])
        self.assertEqual([item["id"] for item in self.call(self.recipient, PERSONAL_REQUESTS).json["items"]], [question])
        self.call(self.recipient, f"{request}/answer", method="POST", json=answer)
        answered, = self.read(self.agent, **shared)["items"]
        self.assertEqual(answered["state"], "answered")
        self.assertNotIn("answer", answered)

        cancel_ticket = self.ticket("Cancelable sample")
        canceled = self.question(cancel_ticket, "Which sample should be held?")
        self.assertEqual(self.read(self.agent, kind="question", request_id=canceled)["items"][0]["state"], "open")
        self.call(self.sender, f"/api/v1/tasks/{cancel_ticket}/requests/{canceled}/cancel", method="POST")
        self.read(self.agent, kind="question", request_id=canceled, status=404)

        decision_ticket = self.ticket("Sample format")
        decision = self.decision(decision_ticket)
        self.call(self.recipient, f"/api/v1/tasks/{decision_ticket}/decision", method="POST",
                  json={"request_id": decision, "choice": "CSV", "note": "Use CSV."})
        self.assertEqual(self.read(self.human, kind="decision", request_id=decision)["items"][0]["state"], "answered")
        self.action(self.sender, "delete-activity", {"id": decision_ticket, "event": decision})
        self.read(self.human, status=404, kind="decision", request_id=decision)
