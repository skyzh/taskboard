"""Replay consuming a tracked decision with the recipient's native signed Start."""

from contextlib import closing
from unittest.mock import patch

from taskboard_server.inbox_batch import BatchMember
import tasks_core as ledger
import tasks_decision_edits as answers
import tasks_notification_log as notifications
import tasks_projects as projects
import tasks_storage as storage
import tasks_wake_members as members
from test_tasks_decision_edits import DecisionHttpFixture
import test_tasks_service as fixtures


class DecisionPickupTest(fixtures.BackendTestCase):
    def setUp(self):
        self.fixture = self.create_fixture()
        self.board, self.owner = self.fixture.board, self.fixture.owner
        self.other, _ = self.board.login(self.fixture.app, "Blake")

    def create_fixture(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)
        return DecisionHttpFixture(board, board.app(portal_reader=True), board.connect)

    def new_ticket(self):
        receipt = self.board.action(self.owner, "create-task", {
            "title": "Check the export", "step": "Read the source.",
        })["receipt"]
        return receipt.split()[0]

    def answer_existing(self, ticket):
        self.board.action(self.owner, "advance-task", {
            "id": ticket, "transition": "assign-human", "note": "Choose a format.",
            "on": self.fixture.responder_id, "options": '["CSV", "JSON"]', "selection_mode": "single",
        })
        path = f"/api/v1/tasks/{ticket}"
        request_id = self.board.call(self.fixture.responder, path).json["task"]["decision_request_id"]
        self.board.call(self.fixture.responder, f"{path}/decision", method="POST", json={
            "request_id": request_id, "choice": "CSV", "note": "Original HTTP answer.",
        })
        with closing(self.fixture.connect()) as db, storage.write(db):
            number = projects.resolve(db, ticket)
            event = ledger.get_task(db, number)["event_id"]
            self.assertTrue(answers.track_new_answer(db, number, request_id, event))
        return ticket, number, request_id, event

    def accept(self, ticket, marker, *, canonical=True):
        with closing(self.fixture.connect()) as db, storage.write(db):
            task = ledger.get_work_task(db, projects.resolve(db, ticket))
            owner = self.fixture.owner_id
            envelope = "taskboard-inbox-" + marker * 64
            source_event, at = task["event_id"], task["at"]
            if canonical:
                notifications.record_wake(db, {
                    "schema": notifications.WAKE_SCHEMA, "recipient": owner,
                    "source": {"task": ticket, "event": source_event, "at": at},
                    "observations": {"carrier": "raft_app", "receipt_ref": marker * 64,
                                     "acceptance": {"status": "accepted", "at": at}},
                })
            member = BatchMember("ready", ticket, f"ready:{source_event}", task["id"], source_event, at)
            members.record(db, recipient=owner, envelope=envelope, members=[member], acceptance="accepted", at=at)
            return members.member_id(envelope, 0)

    def open_offer(self, wake_member):
        return self.board.action(self.owner, "open-ready-wake", {"wake_member": wake_member})

    def start(self, ticket, *, actor=None, status=200, **fields):
        return self.board.action(self.owner if actor is None else actor, "advance-task", {
            "id": ticket, "transition": "start", "note": "Use the selected export format.", **fields,
        }, status=status)

    def raw_state(self, key):
        with closing(self.fixture.connect()) as db:
            return ledger.get_task(db, key[1])

    def test_consuming_signed_start_wins_over_later_edit(self):
        self.fixture.enable()
        answer = self.fixture.decision()
        other = self.fixture.decision()
        result = self.start(answer[0])
        self.assertNotIn("start_event_id", result)
        current = self.raw_state(answer)
        frozen = self.fixture.saved(answer)
        self.assertEqual(current["state"], "in_progress")
        self.assertEqual((frozen["lock_reason"], frozen["locked_at"], frozen["generation"]),
                         ("pickup", current["at"], 1))
        with self.assertRaises(answers.EditConflict):
            self.fixture.edit(answer, 1)
        self.assertIsNone(self.fixture.saved(other)["locked_at"])
        self.assertEqual(self.fixture.edit(other, 1)["generation"], 2)

        disclosed = self.fixture.decision()
        self.board.call(self.owner, self.fixture.path(disclosed, "activity"))
        earlier = self.fixture.saved(disclosed)
        self.assertEqual(earlier["lock_reason"], "disclosure")
        self.start(disclosed[0])
        self.assertEqual(self.fixture.saved(disclosed), earlier)

    def test_edit_wins_and_accepted_offer_start_freezes_the_effective_answer(self):
        self.fixture.enable()
        answer = self.fixture.decision()
        wake = self.accept(answer[0], "1")
        self.assertIsNone(self.fixture.saved(answer)["locked_at"])
        offer = self.open_offer(wake)
        self.assertEqual(offer["source_event_id"], answer[3])
        self.assertNotIn("Original HTTP", str(offer))
        self.assertIsNone(self.fixture.saved(answer)["locked_at"])
        self.assertEqual(self.fixture.edit(answer, 1)["generation"], 2)

        with patch.object(members, "record_ready_start", side_effect=ValueError("Fixture rejects the Start receipt.")):
            self.start(answer[0], wake_member=wake, status=409)
        self.assertEqual(self.raw_state(answer)["event_id"], answer[3])
        self.assertIsNone(self.fixture.saved(answer)["locked_at"])
        self.assertNotIn("start_event_id", self.open_offer(wake))

        result = self.start(answer[0], wake_member=wake)
        self.assertEqual(self.start(answer[0], wake_member=wake), result)
        current = self.raw_state(answer)
        self.assertEqual(result["start_event_id"], current["event_id"])
        frozen = self.fixture.saved(answer)
        self.assertEqual((frozen["generation"], frozen["note"], frozen["lock_reason"], frozen["locked_at"]),
                         (2, "Corrected HTTP answer.", "pickup", current["at"]))
        with self.assertRaises(answers.EditConflict):
            self.fixture.edit(answer, 2)
        with closing(self.fixture.connect()) as db:
            original = db.execute("SELECT note, action FROM events WHERE id = ?", (answer[3],)).fetchone()
            self.assertEqual(tuple(original), ("Original HTTP answer.", "decide"))

    def test_unopened_offer_only_guides_the_current_recipient_for_the_exact_ticket(self):
        ticket = self.new_ticket()
        other_ticket = self.new_ticket()
        wake = self.accept(ticket, "1")
        command = f"tasks --shared next --wake-member {wake}"
        self.assertIn(command, self.start(ticket, wake_member=wake, status=409)["error"])
        for target, actor in ((other_ticket, self.owner), (ticket, self.other)):
            denied = self.start(target, actor=actor, wake_member=wake, status=409)
            self.assertNotIn(wake, str(denied))
        self.start(ticket)
        stale = self.start(ticket, wake_member=wake, status=409)
        self.assertNotIn(wake, str(stale))

    def test_denied_stale_and_unrelated_start_leave_current_answers_unlocked(self):
        self.fixture.enable()
        ticket = self.new_ticket()
        used = self.accept(ticket, "1")
        stale = self.accept(ticket, "2", canonical=False)
        self.open_offer(used)
        self.open_offer(stale)
        prior_start = self.start(ticket, wake_member=used)
        self.assertGreater(prior_start["start_event_id"], 0)
        answer = self.answer_existing(ticket)
        another = self.fixture.decision()

        self.start(ticket, actor=self.other, status=409)
        self.start(another[0], wake_member=used, status=409)
        self.start(ticket, wake_member=stale, status=409)
        self.assertEqual(self.start(ticket, wake_member=used), prior_start)
        for key in (answer, another):
            self.assertEqual(self.raw_state(key)["event_id"], key[3])
            self.assertIsNone(self.fixture.saved(key)["locked_at"])
            self.assertEqual(self.fixture.edit(key, 1)["generation"], 2)

    def test_compatible_native_start_consumes_when_editing_is_disabled(self):
        app = self.fixture.app
        for testing, enabled in ((False, True), (True, False)):
            with self.subTest(testing=testing, enabled=enabled):
                app.testing = testing
                app.extensions["decision_answer_replay"] = enabled
                answer = self.fixture.decision()
                self.start(answer[0])
                self.assertEqual(self.fixture.saved(answer)["lock_reason"], "pickup")

        self.fixture.enable()
        browser = self.fixture.decision()
        self.board.call(self.owner, f"/api/v1/tasks/{browser[0]}/transition", method="POST", json={
            "transition": "start", "note": "Open the export.",
        })
        self.assertIsNone(self.fixture.saved(browser)["locked_at"])
        legacy = self.fixture.decision(tracked=False)
        self.start(legacy[0])
        with closing(self.fixture.connect()) as db:
            self.assertEqual(answers.current_answers(db, (legacy[3],)), {})
