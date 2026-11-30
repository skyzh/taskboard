"""Prove exact decision disclosure through the existing Personal Codex ticket read."""

from contextlib import closing
import unittest
from unittest.mock import patch

from taskboard_server.personal_codex import Pilot
import tasks_core as ledger
import tasks_decision_edits as answers
from tasks_storage import open_sqlite, write
import test_tasks_service as service


def replay_personal_codex_decision_answer(test, board, app, connect):
    owner, owner_id = board.login(app, "Sam")
    responder, responder_id = board.login(app, "Quinn")
    agent, _ = board.login(app, "Avery")
    caller = app.test_client()
    board.action(agent, "create-task", {
        "title": "Pick a format", "brief": "Export the report.", "step": "Review the options.",
    })
    board.action(agent, "handoff", {"id": "T-1", "owner": owner_id, "note": "Review the options."})
    token = board.call(
        owner, "/api/v1/personal-codex/connections", method="POST", headers={"Origin": service.ORIGIN},
        json={"session": "Synthetic terminal"},
    ).json["token"]
    headers = {"Authorization": f"Bearer {token}"}
    endpoint = "/api/v1/personal-codex/tickets/T-1"
    path = "/api/v1/tasks/T-1"
    browser = {"Origin": service.ORIGIN}
    board.call(owner, path + "/transition", method="POST", headers=browser, json={
        "transition": "start", "note": "Review the options.",
    })
    board.call(owner, path + "/needs-you", method="POST", headers=browser, json={
        "kind": "decision", "note": "Which format?", "on": responder_id, "options": ["CSV", "JSON"],
    })
    request_id = board.call(responder, path).json["task"]["decision_request_id"]
    board.call(responder, path + "/decision", method="POST", json={
        "request_id": request_id, "choice": "CSV", "note": "Original Codex answer.",
    })

    def saved():
        with closing(connect()) as connection:
            return answers.current_answers(connection, (answer_id,))[answer_id]

    def edit(generation, note):
        with closing(connect()) as connection:
            return answers.edit_answer(
                connection, task_id=1, request_id=request_id, answer_id=answer_id,
                actor=responder_id, generation=generation, note=note, choice="JSON",
                other=False, details=None, at=ledger.timestamp(),
            )

    with closing(connect()) as connection, write(connection):
        answer_id = ledger.get_task(connection, 1)["event_id"]
        test.assertTrue(answers.track_new_answer(connection, 1, request_id, answer_id))
    edit(1, "First correction.")
    board.call(caller, endpoint, status=401)
    board.call(caller, endpoint.replace("T-1", "T-2"), headers=headers, status=404)
    test.assertEqual(board.call(caller, endpoint, headers=headers, method="HEAD").get_data(), b"")
    progress = board.call(caller, endpoint + "/progress", method="POST", headers=headers, json={
        "replay_key": "checkpoint:1", "headline": "Prepared the export.",
    })
    test.assertEqual((progress.json["ticket"], set(progress.json)), ("T-1", {"ticket", "event_id"}))
    test.assertIsNone(saved()["locked_at"])

    authorize = answers.authorize_disclosure
    observations = []

    def race(connection, generations, **options):
        if not observations:
            edit(2, "Latest correction.")
        allowed = authorize(connection, generations, **options)
        observations.append((generations, allowed))
        return allowed

    with patch.object(answers, "authorize_disclosure", side_effect=race):
        response = board.call(caller, endpoint, headers=headers)
    test.assertEqual(response.json, {
        "ticket": "T-1", "title": "Pick a format", "status": "ready",
        "brief": "Export the report.", "next_step": "Latest correction.",
    })
    test.assertEqual(response.headers["Cache-Control"], "no-store")
    test.assertEqual(observations, [({answer_id: 2}, False), ({answer_id: 3}, True)])
    test.assertEqual((saved()["generation"], saved()["lock_reason"]), (3, "disclosure"))
    with test.assertRaises(answers.EditConflict):
        edit(3, "Too late.")


class PersonalCodexDecisionAnswerTest(unittest.TestCase):
    def test_ticket_bearer_reprojects_and_fences_the_answer_it_returns(self):
        board = service.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        app = board.app(portal_reader=True, personal_codex_pilot=Pilot("T-1", board.provider.people["Sam"]["sub"]))
        replay_personal_codex_decision_answer(self, board, app, lambda: open_sqlite(board.database))
