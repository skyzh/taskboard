"""Replay real answer registration and editing in a disposable fixed board."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import unittest
from unittest.mock import patch

import tasks_decision_edits as answers
from tasks_storage import open_sqlite
from test_tasks_decision_edits import DecisionHttpFixture, personal_agents_bearer
import test_tasks_service as service


def receipt_path(ticket, request_id):
    return f"/api/v1/tasks/{ticket}/decision/{request_id}"


def correction(answer_id, note, generation=1):
    return {"answer_event_id": answer_id, "generation": generation, "choice": "JSON", "note": note}


def answer_question(fixture, ticket, request_id):
    return fixture.board.call(fixture.responder, f"/api/v1/tasks/{ticket}/decision", method="POST", json={
        "request_id": request_id, "choice": "CSV", "note": "Original submitted answer.",
    })


def open_question(fixture, ticket, *, owner=None):
    owner = fixture.owner if owner is None else owner
    board = fixture.board
    board.action(owner, "advance-task", {"id": ticket, "transition": "start", "note": "Check the options."})
    board.action(owner, "advance-task", {
        "id": ticket, "transition": "assign-human", "note": "Which format?",
        "on": fixture.responder_id, "options": '["CSV", "JSON"]', "selection_mode": "single",
    })
    return board.call(fixture.responder, f"/api/v1/tasks/{ticket}").json["task"]["decision_request_id"]


def replay_activated_answer_races(test, fixture):
    board = fixture.board
    test.assertFalse(fixture.app.testing)
    opened_first = fixture.decision(tracked=False)
    ticket, _, request_id, event_id = opened_first
    path = receipt_path(ticket, request_id)
    saved = board.call(fixture.responder, path).json["answer"]
    test.assertEqual((saved["event_id"], saved["generation"], saved["can_edit"]), (event_id, 1, True))

    unrelated, _ = board.login(fixture.app, "Quinn")
    data = correction(event_id, "Use JSON.")
    board.call(unrelated, path, method="PATCH", json=data, status=404)
    board.call(fixture.owner, path, method="PATCH", json=data, status=403)
    board.call(fixture.app.test_client(), path, method="PATCH", json=data, status=401)
    board.call(fixture.responder, path, method="PATCH", json=data, status=403,
               headers={"Origin": "https://invalid.example.test"})
    test.assertEqual(fixture.saved(opened_first)["generation"], 1)
    board.call(fixture.owner, fixture.path(opened_first, "activity"))
    test.assertEqual(fixture.saved(opened_first)["lock_reason"], "disclosure")
    board.call(fixture.responder, path, method="PATCH", json=data, status=409)

    edited_first = fixture.decision(tracked=False)
    ticket, _, request_id, event_id = edited_first
    path = receipt_path(ticket, request_id)
    payload = correction(event_id, "Use JSON after discussion.")
    authorize = answers.authorize_disclosure
    observations = []

    def edit_in_flight(connection, generations, **options):
        if not observations:
            result = executor.submit(board.call, fixture.responder, path, method="PATCH", json=payload).result(5).json
            test.assertEqual((result["answer"]["event_id"], result["answer"]["generation"]), (event_id, 2))
        accepted = authorize(connection, generations, **options)
        observations.append((generations, accepted))
        return accepted

    with ThreadPoolExecutor(max_workers=1) as executor:
        with patch.object(answers, "authorize_disclosure", side_effect=edit_in_flight):
            event = board.call(fixture.owner, fixture.path(edited_first, "activity")).json
    test.assertEqual(observations, [({event_id: 1}, False), ({event_id: 2}, True)])
    test.assertEqual((event["id"], event["note"], event["context"]["choice"]), (event_id, payload["note"], "JSON"))
    board.call(fixture.responder, path, method="PATCH", json=correction(event_id, "Too late.", 2), status=409)

    started = fixture.decision(tracked=False)
    ticket, _, request_id, event_id = started
    board.action(fixture.owner, "advance-task", {"id": ticket, "transition": "start", "note": "Use the answer."})
    test.assertEqual(fixture.saved(started)["lock_reason"], "pickup")
    board.call(fixture.responder, receipt_path(ticket, request_id), method="PATCH",
               json=correction(event_id, "After pickup."), status=409)


def replay_delegated_answer_writes(test, fixture):
    board = fixture.board
    delegated = fixture.app.test_client()
    bearer = personal_agents_bearer(fixture, fixture.responder)
    tracked = fixture.decision(tracked=False)
    ticket, _, request_id, event_id = tracked
    path = receipt_path(ticket, request_id)
    payload = correction(event_id, "Native correction.")
    board.call(delegated, path, method="PATCH", headers=bearer, json=payload, status=404)
    own = board.call(fixture.responder, path, query_string={"history": "true"}).json["answer"]
    test.assertEqual((own["event_id"], own["generation"], own["can_edit"]), (event_id, 1, True))
    test.assertIsNone(fixture.saved(tracked)["locked_at"])
    corrected = board.call(fixture.responder, path, method="PATCH", json=payload).json["answer"]
    test.assertEqual((corrected["note"], corrected["generation"], corrected["can_edit"]),
                     (payload["note"], 2, True))
    delegated_receipt = board.call(delegated, path, headers=bearer).json["answer"]
    test.assertEqual((delegated_receipt["note"], delegated_receipt["generation"], delegated_receipt["can_edit"]),
                     (payload["note"], 2, False))
    test.assertEqual(fixture.saved(tracked)["lock_reason"], "disclosure")

    ticket = board.action(fixture.owner, "create-task", {
        "title": "Delegated answer fixture", "step": "Check the options.",
    })["receipt"].split()[0]
    request_id = open_question(fixture, ticket)
    board.call(delegated, f"/api/v1/tasks/{ticket}/decision", method="POST", headers=bearer, json={
        "request_id": request_id, "choice": "CSV", "note": "Ordinary delegated answer.",
    })
    path = receipt_path(ticket, request_id)
    item = board.call(fixture.responder, path).json["answer"]
    test.assertEqual(item["note"], "Ordinary delegated answer.")
    test.assertNotIn("generation", item)
    board.call(fixture.responder, path, method="PATCH", json=correction(item["event_id"], "Ineligible."), status=404)


class DecisionEditActivationTest(unittest.TestCase):
    def setUp(self):
        self.board = service.TasksServiceTest()
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)

    def app(self, *, enabled=False):
        self.board.provider = service.FixtureRaft()
        app = self.board.app(portal_reader=True, decision_answer_edits=enabled)
        return DecisionHttpFixture(self.board, app, lambda: open_sqlite(self.board.database))

    def test_real_registration_and_signed_http_edit_races(self):
        replay_activated_answer_races(self, self.app(enabled=True))

    def test_delegated_writes_preserve_ordinary_answers_without_edit_authorization(self):
        replay_delegated_answer_writes(self, self.app(enabled=True))

    def test_only_new_answers_register_and_disabled_edits_keep_their_reads(self):
        disabled = self.app()
        old = disabled.decision(tracked=False)
        ticket, _, request_id, event_id = old
        old_path = receipt_path(ticket, request_id)
        old_receipt = self.board.call(disabled.responder, old_path).json

        # A question can predate the opt-in. Its first answer is saved after the cutoff.
        ticket = self.board.action(disabled.owner, "create-task", {
            "title": "Previously opened question", "step": "Check the options.",
        })["receipt"].split()[0]
        pending_request = open_question(disabled, ticket)

        enabled = self.app(enabled=True)
        self.assertEqual(self.board.call(enabled.responder, old_path).json, old_receipt)
        self.board.call(enabled.responder, old_path, method="PATCH", json=correction(event_id, "Retroactive."), status=404)
        answer_question(enabled, ticket, pending_request)
        new_path = receipt_path(ticket, pending_request)
        new = self.board.call(enabled.responder, new_path).json["answer"]
        with_patch = self.board.call(enabled.responder, new_path, method="PATCH",
                                     json=correction(new["event_id"], "One correction.")).json
        self.assertEqual(with_patch["answer"]["generation"], 2)
        self.assertTrue(with_patch["answer"]["can_edit"])

        disabled = self.app()
        self.board.call(disabled.responder, new_path, method="PATCH",
                        json=correction(new["event_id"], "Disabled.", 2), status=404)
        receipt = self.board.call(disabled.responder, new_path, query_string={"history": "true"}).json
        self.assertEqual((receipt["answer"]["note"], receipt["answer"]["can_edit"]), ("One correction.", False))
        self.assertEqual([version["generation"] for version in receipt["history"]["versions"]["items"]], [2, 1])
        event = self.board.call(disabled.owner, f"/api/v1/activity/{new['event_id']}").json
        self.assertEqual(event["note"], "One correction.")
        later = disabled.decision(tracked=False)
        with closing(disabled.connect()) as connection:
            tracked = answers.current_answers(connection, (old[3], new["event_id"], later[3]))
        self.assertEqual(list(tracked), [new["event_id"]])
        self.assertEqual(tracked[new["event_id"]]["lock_reason"], "disclosure")

    def test_answer_and_registration_commit_or_rollback_together(self):
        fixture = self.app(enabled=True)
        ticket = self.board.action(fixture.owner, "create-task", {
            "title": "Transaction fixture", "step": "Check the options.",
        })["receipt"].split()[0]
        request_id = open_question(fixture, ticket)
        body = {"request_id": request_id, "choice": "CSV"}
        with patch.object(answers, "track_new_answer", side_effect=ValueError("Registration failed.")):
            self.board.call(fixture.responder, f"/api/v1/tasks/{ticket}/decision", method="POST", status=409, json=body)
        path = receipt_path(ticket, request_id)
        self.assertEqual(self.board.call(fixture.responder, path).json, {"status": "open", "answer": None})
        self.board.call(fixture.responder, f"/api/v1/tasks/{ticket}/decision", method="POST", json=body)
        self.assertEqual(self.board.call(fixture.responder, path).json["answer"]["generation"], 1)

    def test_goal_question_answer_stays_outside_ordinary_editing(self):
        fixture = self.app(enabled=True)
        self.board.action(fixture.owner, "save-goal", {"kind": "standing", "summary": "Fixture goal"})
        request_id = open_question(fixture, "T-1")
        answer_question(fixture, "T-1", request_id)
        receipt = self.board.call(fixture.responder, receipt_path("T-1", request_id)).json["answer"]
        self.assertEqual(set(receipt), {"event_id", "at", "note", "choice"})
        self.board.call(fixture.responder, receipt_path("T-1", request_id), method="PATCH",
                        json=correction(receipt["event_id"], "Unsupported."), status=404)


    def test_peer_request_answer_stays_outside_ordinary_editing(self):
        fixture = self.app(enabled=True)
        reviewer, reviewer_id = self.board.login(fixture.app, "Blake")
        source = self.board.action(fixture.owner, "create-task", {
            "title": "Source work", "step": "Prepare the export.",
        })["receipt"].split()[0]
        ticket = self.board.action(fixture.owner, "peer-ask", {
            "id": source, "transition": "create", "force_delivery": True, "recipient": reviewer_id,
            "note": "Review the export.",
        })["receipt"].split()[0]
        request_id = open_question(fixture, ticket, owner=reviewer)
        answer_question(fixture, ticket, request_id)
        path = receipt_path(ticket, request_id)
        receipt = self.board.call(fixture.responder, path).json["answer"]
        self.assertEqual(set(receipt), {"event_id", "at", "note", "choice"})
        self.board.call(fixture.responder, path, method="PATCH",
                        json=correction(receipt["event_id"], "Unsupported."), status=404)
