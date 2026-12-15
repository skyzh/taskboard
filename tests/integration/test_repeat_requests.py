"""Signed human request logs and automatic priority changes on an isolated board."""

from hashlib import sha256

import test_tasks_service as fixtures


class RepeatRequestsTest(fixtures.BackendTestCase):
    session = "session:fixture-42:turn-7"
    raft = "raft:00000000-0000-0000-0000-000000000017"

    def setUp(self):
        fixture = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.action = fixture.action
        self.call = fixture.call
        app = fixture.app(portal_reader=True)
        self.owner, _ = fixture.login(app, "Avery")
        self.peer, _ = fixture.login(app, "Blake")
        self.ticket = self.action(self.owner, "create-task", {
            "title": "Export the report", "step": "Check the requested columns.",
        })["key"]

    def current(self):
        return self.action(self.owner, "task", query_string={"id": self.ticket})["task"]

    def history(self):
        return self.action(self.owner, "task-activity", query_string={"id": self.ticket})["items"]

    def log(self, key):
        self.action(self.owner, "record-activity", {
            "id": self.ticket, "note": "The user requested the export.", "human_request": key,
        })

    def test_distinct_requests_promote_once_without_changing_the_handoff(self):
        before = self.current()
        self.assertEqual(before["priority"], "normal")
        self.log(self.session)
        first = self.history()
        self.assertTrue(any(item["note"] == "The user requested the export." for item in first))
        self.log(self.session)
        self.assertEqual(self.history(), first)
        self.assertEqual(self.current()["priority"], "normal")

        self.log(self.raft)
        promoted = self.current()
        self.assertEqual(promoted["priority"], "high")
        for field in ("event_id", "state", "dri", "note"):
            self.assertEqual(promoted[field], before[field], field)
        second = self.history()
        self.assertEqual(sum(item["note"].endswith("The user requested the export.") for item in second), 2)
        self.log(self.raft)
        self.log(self.session)
        self.assertEqual(self.history(), second)

    def test_ordinary_activity_never_counts_as_a_human_request(self):
        for note in ("The user requested the export.", "The user requested the export again."):
            self.action(self.owner, "record-activity", {"id": self.ticket, "note": note})
        self.log(self.session)
        self.assertEqual(self.current()["priority"], "normal")

    def test_peer_override_and_missing_note_cannot_record_a_request(self):
        before = self.history()
        self.action(self.peer, "record-activity", {
            "id": self.ticket, "note": "The user requested the export.", "human_request": self.session,
            "force": True, "force_reason": "Attach the independent report review.",
        }, status=409)
        self.action(self.owner, "record-activity", {"id": self.ticket, "human_request": self.session}, status=400)
        self.assertEqual(self.history(), before)
        self.log(self.raft)
        self.assertEqual(self.current()["priority"], "normal")

    def test_manual_low_priority_survives_repeated_requests(self):
        self.log(self.session)
        self.action(self.owner, "set-priority", {"id": self.ticket, "priority": "low"})
        self.log(self.raft)
        self.assertEqual(self.current()["priority"], "low")

    def test_one_notice_and_no_change_to_parked_handoff(self):
        self.action(self.owner, "advance-task", {"id": self.ticket, "transition": "park",
                                               "note": "Check later.", "defer_minutes": 15})
        before = self.current()
        for key in (self.session, self.raft, self.raft, "session:next"):
            self.log(key)
        after = self.current()
        self.assertEqual((after["priority"], after["state"], after["event_id"]), ("high", "parked", before["event_id"]))
        updates = self.call(self.owner, "/api/v1/notifications/inbox?scope=all&view=updates").json["items"]
        self.assertEqual(len(updates), 1)
        self.assertIn("Raised priority to High", updates[0]["item"]["note"])
        self.assertNotIn(self.session, str(self.history()))
        self.assertNotIn(self.raft, str(self.history()))
        peer = self.action(self.peer, "task-activity", query_string={"id": self.ticket})["items"]
        for key in (self.raft, self.session):
            self.assertNotIn(sha256(key.encode()).hexdigest(), str(peer))

    def test_manually_confirmed_normal_is_an_override(self):
        self.action(self.owner, "set-priority", {"id": self.ticket, "priority": "normal"})
        self.log(self.session)
        self.log(self.raft)
        self.assertEqual(self.current()["priority"], "normal")

    def test_reopen_requires_two_new_requests(self):
        self.log(self.session)
        self.action(self.owner, "close-task", {"id": self.ticket, "reason": "Export canceled."})
        self.action(self.owner, "change-ownership", {
            "id": self.ticket, "action": "reopen", "reason": "Resume the export.",
        })
        self.log(self.session)
        self.log(self.raft)
        self.assertEqual(self.current()["priority"], "normal")
        self.log("session:later")
        self.assertEqual(self.current()["priority"], "high")
