"""Exercise Goal owner transfer through the signed and browser routes."""

from contextlib import closing
import json

from tasks_projects import register
from tasks_ring1 import mark_private
from tasks_storage import write
import test_tasks_service as fixture


class GoalOwnerTransferRoutesTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)

    def test_project_writer_transfers_goal_through_both_routes(self):
        board = self.board
        board.provider.people["Quinn"]["type"] = "agent"
        app = board.app(portal_reader=True, project_roster={
            board.provider.people[name]["sub"]: name for name in ("Avery", "Blake")
        })
        creator, creator_id = board.login(app, "Avery")
        writer, writer_id = board.login(app, "Blake")
        reader, reader_id = board.login(app, "Quinn")
        recipient, recipient_id = board.login(app, "Sam")
        with closing(board.connect()) as connection, write(connection):
            register(connection, "LAB", "Restricted Goals", creator_id)
            mark_private(connection, "LAB", [creator_id])

        action = board.action
        work = action(creator, "create-task", {
            "title": "Check sample exports", "step": "Verify the next export.",
        })["receipt"].split()[0]
        goal = action(creator, "save-goal", {
            "kind": "dated", "summary": "Keep exports reliable", "deadline": "2030-04-02",
            "tickets": json.dumps([work]),
        })["ticket"]
        action(creator, "set-goal-review-time", {"id": goal, "time": "09:00"})
        private_goal = action(creator, "save-goal", {
            "project": "LAB", "kind": "standing", "summary": "Check the private export",
        })["ticket"]

        reference = {"ticket": goal}
        before = action(writer, "goal-outcome", query_string=reference)
        self.assertTrue(before["can_transfer_owner"])
        self.assertTrue(before["owner_transfer_advisory"])
        self.assertFalse(action(reader, "goal-outcome", query_string=reference)["can_transfer_owner"])
        self.assertFalse(action(creator, "goal-outcome", query_string=reference)["owner_transfer_advisory"])
        change = {"owner": recipient_id, "expected_owner": creator_id, "note": "Sam takes the weekly review."}
        action(reader, "transfer-goal-owner", {**reference, **change}, status=403)
        action(writer, "transfer-goal-owner", {"ticket": private_goal, **change}, status=404)
        action(creator, "transfer-goal-owner", {"ticket": private_goal, **change}, status=404)
        action(writer, "transfer-goal-owner", {**reference, **change, "owner": reader_id}, status=400)
        action(writer, "transfer-goal-owner", {**reference, **change, "goal_id": before["goal_id"]}, status=400)
        action(writer, "transfer-goal-owner", {**reference, **change, "expected_owner": writer_id}, status=409)

        path = f"/api/v1/tasks/{goal}/goal/ownership"
        board.call(app.test_client(), path, method="POST", json=change, status=401)
        saved = board.call(writer, path, method="POST", json=change).json
        self.assertTrue(saved["changed"])
        self.assertEqual(saved["receipt"], f"{goal} · Goal owner transferred")
        self.assertEqual((saved["previous_owner"], saved["owner"]), (creator_id, recipient_id))
        self.assertEqual(saved["advisory"], before["owner_transfer_advisory"])

        retry = action(writer, "transfer-goal-owner", {"goal_id": before["goal_id"], **change})
        self.assertFalse(retry["changed"])
        self.assertEqual(retry["event_id"], saved["event_id"])
        action(writer, "transfer-goal-owner", {**reference, **change, "note": "A stale form."}, status=409)

        after = board.call(recipient, f"/api/v1/tasks/{goal}/goal").json
        self.assertEqual(after["owner"], recipient_id)
        for key in ("goal_id", "title", "deadline", "linked_work", "schedules"):
            self.assertEqual(after[key], before[key], key)
        self.assertFalse(after["owner_transfer_advisory"])
        self.assertEqual(action(writer, "task", query_string={"id": goal})["task"]["dri"], recipient_id)
