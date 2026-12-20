"""Verify atomic Goal owner transfer on both supported ledgers."""

from contextlib import closing
import json
from unittest.mock import patch

import tasks_core as ledger
import tasks_goal_cadence as cadence
import tasks_goal_offers as offers
import tasks_goal_outcomes as outcomes
import tasks_goal_wake_receipts as wake_receipts
import tasks_goals as goals
import tasks_projects as projects
import tasks_storage
from tasks_recurring import utc
from test_tasks_goal_outcomes import set_up_board
from test_tasks_service import BackendTestCase


FIRST = "2030-04-01T17:00:00Z"
TRANSFERRED = "2030-04-01T17:05:00Z"
AFTER = "2030-04-01T17:07:00Z"
ASSESSMENT = {"status": "on_track", "reason": "The check passed.", "next_action": "Repeat the signed replay."}


class GoalOwnerTransferTest(BackendTestCase):
    def setUp(self):
        self.fixture = set_up_board(self)
        app = self.fixture.app(portal_reader=True)
        self.owner, self.owner_id = self.fixture.login(app, "Avery")
        self.peer, self.peer_id = self.fixture.login(app, "Blake")
        self.human, self.human_id = self.fixture.login(app, "Sam")
        clock = patch("tasks_core.timestamp", return_value=FIRST)
        clock.start()
        self.addCleanup(clock.stop)

    def transfer(self, db, goal, *, actor=None, previous=None, note="Hand over the replay."):
        return outcomes.transfer_owner(
            db, goal, actor or self.human_id, self.peer_id, expected_owner=previous or self.owner_id, note=note,
            at=TRANSFERRED,
        )

    def test_moved_summary_uses_first_exact_receipt_across_owners(self):
        ticket = self.fixture.action(self.owner, "save-goal", {
            "kind": "standing", "summary": "Keep receipts after reassignment",
        })["ticket"]
        target, following = "2030-04-02T02:00:00Z", "2030-04-02T17:00:00Z"
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            number = projects.resolve(db, ticket)
            moves = {f"legacy:{number}": {"target": target, "following": following}}

            def due(kind, at):
                schedule = {"state": "active", "cadence": kind, "next_at": "unchanged"}
                cadence.apply_move(db, number, schedule, utc(at), moves=moves)
                return schedule["next_at"]

            def log(actor, key):
                return db.execute(
                    """INSERT INTO events (task_id, action, actor, at, state, note, links, context)
                       VALUES (?, 'log', ?, ?, 'ready', 'Reviewed', '[]', ?) RETURNING id""",
                    (number, actor, FIRST, json.dumps({"goal_occurrence": key})),
                ).fetchone()["id"]

            key = f"review:{ticket}:2030-04-01"
            log(self.owner_id, key + "0")
            self.assertEqual(due("daily", target), target)
            self.assertEqual(due("daily", "2030-04-02T07:00:00Z"), following)
            first = log(self.owner_id, key)
            self.transfer(db, outcomes.read_for_ticket(db, number, self.owner_id))
            log(self.peer_id, key)
            self.assertEqual(cadence.occurrence_receipt(db, number, key, summary=True)["id"], first)
            self.assertEqual(due("daily", target), following)
            self.assertEqual(due("interval", target), target)
            log(self.peer_id, f"review:{ticket}:{target}")
            self.assertEqual(due("interval", target), following)
            self.assertEqual(due("interval", following), "unchanged")

    def test_legacy_transfer_keeps_linked_work_review_assessment_and_saved_occurrence(self):
        self.fixture.action(self.owner, "create-task", {"title": "Linked effort", "step": "Check the result."})
        with patch.object(outcomes, "materialize_created_goal"):
            saved = self.fixture.action(self.owner, "save-goal", {
                "kind": "dated", "summary": "Review the recorded evidence",
                "deadline": "2030-04-04", "tickets": json.dumps(["T-1"]),
            })
        ticket = saved["ticket"]
        self.fixture.action(self.owner, "set-goal-review-time", {"id": ticket, "time": "09:00"})
        key = f"review:{ticket}:2030-04-01"
        completed = self.fixture.action(self.owner, "complete-goal-occurrence", {
            "id": ticket, "occurrence_key": key, "note": "Keep the original signed assessment.", "assessment": ASSESSMENT,
        })
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            number = projects.resolve(db, ticket)
            wake_receipts.record_in_transaction(
                db, self.owner_id, key, number, acceptance="accepted", attempts=1,
                first_attempt=utc(FIRST).timestamp(), retry_at=utc(AFTER).timestamp(), renewed=False, observed_at=FIRST,
            )
            pending_source = outcomes.read_for_ticket(db, number, self.owner_id)
            self.assertIn("legacy_work_ids", pending_source)
            receipt = self.transfer(db, pending_source)
            current = outcomes.read_for_ticket(db, number, self.peer_id)
            self.assertEqual(current["goal_id"], receipt["goal_id"])
            self.assertEqual((current["author"], current["owner"]), (self.owner_id, self.peer_id))
            anchor, linked = ledger.get_task(db, number), ledger.get_task(db, projects.resolve(db, "T-1"))
            self.assertEqual((anchor["dri"], linked["dri"]), (self.peer_id, self.owner_id))
            self.assertEqual(cadence.schedule_times(db, number)[0], "09:00")
            self.assertEqual(goals.ticket_details(db, anchor)["tickets"][0]["key"], "T-1")
            [review] = outcomes.presented_runs(db, current, self.peer_id, legacy_ticket=ticket)
            self.assertEqual((review["completed_event_id"], review["app_accepted_at"]), (completed["event_id"], FIRST))
            def review_keys(owner, at):
                return [offer["key"] for offer in cadence.occurrences(db, owner, "T", utc(at).astimezone(goals.PACIFIC))
                        if offer["kind"] == "review"]

            next_day = "2030-04-02T17:00:00Z"
            self.assertEqual(review_keys(self.peer_id, AFTER), [])
            self.assertEqual(review_keys(self.owner_id, next_day), [])
            self.assertEqual(review_keys(self.peer_id, next_day), [f"review:{ticket}:2030-04-02"])
            with self.assertRaisesRegex(ValueError, "owner changed"):
                self.transfer(db, current, note="A different reason.")
            ledger.record(db, number, "log", self.owner_id, anchor["state"], "An unrelated later log.", None, [],
                          {"goal_occurrence": f"review:{ticket}:2030-04-02"}, at=AFTER)
            reviews = cadence.completed_schedule_reviews(db, (number,), limit=2)
            self.assertEqual([row["id"] for row in reviews], [completed["event_id"]])
        exact = self.fixture.action(self.peer, "goal-outcome", query_string={"ticket": ticket})
        self.assertEqual(exact["assessment"]["event_id"], completed["event_id"])
        self.assertEqual(exact["linked_work"][0]["ticket"], "T-1")

    def test_transfer_preserves_typed_picked_up_run_and_final_report_decision(self):
        saved = self.fixture.action(self.owner, "save-goal", {
            "kind": "standing", "summary": "Review the signed timer fixture",
        })
        ticket = saved["ticket"]
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            number = projects.resolve(db, ticket)
            goal = outcomes.bound_to_ticket(db, number)
            schedule_id, _ = outcomes.save_schedule(db, goal["goal_id"], None, {
                "action": "review", "state": "active", "cadence": "interval", "time_zone": "UTC",
                "local_time": None, "cadence_hours": 1, "anchor_at": FIRST, "stop_after": None, "prompt": None,
            }, utc(FIRST))
            schedule = db.execute("SELECT * FROM goal_outcome_schedules WHERE schedule_id = ?", (schedule_id,)).fetchone()
            review_key = "review:" + schedule_id + ":" + FIRST
            outcomes.issue_run(db, schedule, review_key, "review", FIRST, FIRST)
            wake_receipts.record_in_transaction(
                db, self.owner_id, review_key, number, acceptance="accepted", attempts=1,
                first_attempt=utc(FIRST).timestamp(), retry_at=utc(AFTER).timestamp(), renewed=False, observed_at=FIRST,
            )
            started, _ = outcomes.record_run_transition(db, goal, review_key, "start", FIRST, None, None, [])
            final_key = "final-review:" + schedule_id + ":" + FIRST
            outcomes.issue_run(db, schedule, final_key, "review", FIRST, FIRST)
            outcomes.record_run_transition(db, goal, final_key, "start", FIRST, None, None, [])
            report, _ = outcomes.record_run_transition(db, goal, final_key, "complete", FIRST, "Final report.", None, [],
                                                       assessment=ASSESSMENT)
            outcomes.request_final_decision(db, goal, final_key, report["event_id"], self.human_id, FIRST)
            decision = outcomes.final_decision(db, goal, final_key, self.human_id)
            handoff = "e8dc35f7-8185-4f3d-a32f-e508217071ea"
            offers.record(db, self.owner_id, handoff, number, FIRST)
            self.assertIsNotNone(offers.read_offer(db, self.owner_id, handoff))
            receipt = self.transfer(db, goal)
            current = outcomes.bound_to_ticket(db, number)
            self.assertEqual(
                {key: value for key, value in self.transfer(db, current).items() if key != "changed"},
                {key: value for key, value in receipt.items() if key != "changed"},
            )
            self.assertFalse(self.transfer(db, current)["changed"])
            self.assertIsNotNone(receipt["advisory"])
            self.assertEqual(outcomes.final_decision(db, current, final_key, self.human_id), decision)
            with self.assertRaisesRegex(ValueError, "owner changed"):
                offers.read_offer(db, self.owner_id, handoff)
            self.assertFalse(outcomes.actionable_runs(db, self.owner_id, project="T", principal=self.owner_id, at=AFTER))
            [actionable] = outcomes.actionable_runs(db, self.peer_id, project="T", principal=self.peer_id, at=AFTER)
            self.assertEqual((actionable["key"], actionable["started_at"]), (review_key, FIRST))
            self.assertFalse(outcomes.actionable_runs(db, self.peer_id, project="T", principal=self.peer_id,
                                                      at=AFTER, delivery=True))
            settled, _ = outcomes.record_run_transition(
                db, current, review_key, "complete", AFTER, "New owner completed the same run.", None, [],
                assessment=ASSESSMENT,
            )
            self.assertEqual(db.execute("SELECT actor FROM events WHERE id = ?", (started["event_id"],)).fetchone()[0],
                             self.owner_id)
            self.assertEqual(db.execute("SELECT actor FROM events WHERE id = ?", (settled["event_id"],)).fetchone()[0],
                             self.peer_id)
            review = next(run for run in outcomes.presented_runs(db, current, self.peer_id, legacy_ticket=ticket)
                          if run["key"] == review_key)
            self.assertEqual(review["app_accepted_at"], FIRST)
            self.assertTrue(outcomes.answer_final_decision(db, current, final_key, decision["requested_event_id"],
                                                           self.human_id, "Continue", AFTER))
            self.assertEqual(tuple(db.execute("SELECT * FROM goal_outcome_schedules WHERE schedule_id = ?",
                                              (schedule_id,)).fetchone()), tuple(schedule))

    def test_standing_goal_collision_keeps_both_owners_and_current_state(self):
        source = self.fixture.action(self.owner, "save-goal", {"kind": "standing", "summary": "Source Goal"})
        other = self.fixture.action(self.peer, "save-goal", {"kind": "standing", "summary": "Other standing Goal"})
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            first = projects.resolve(db, source["ticket"])
            second = projects.resolve(db, other["ticket"])
            originals = [(dict(outcomes.bound_to_ticket(db, number)), ledger.get_task(db, number)["event_id"])
                         for number in (first, second)]
            with self.assertRaisesRegex(ValueError, "already has a standing Goal"):
                self.transfer(db, outcomes.bound_to_ticket(db, first))
            unchanged = [(dict(outcomes.bound_to_ticket(db, number)), ledger.get_task(db, number)["event_id"])
                         for number in (first, second)]
            self.assertEqual(unchanged, originals)

    def test_native_goal_uses_creation_anchor_without_transferring_the_ticket(self):
        self.fixture.action(self.owner, "create-task", {"title": "Separate Activity anchor", "step": "Check."})
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            source = ledger.get_task(db, projects.resolve(db, "T-1"))
            db.execute("""
                INSERT INTO goal_outcomes (goal_id, project, owner, author, creation_event_id, title, state)
                VALUES ('G-100', 'T', ?, ?, ?, 'Native Goal', 'open')
            """, (self.owner_id, self.owner_id, source["event_id"]))
            goal = outcomes.read(db, "G-100", self.owner_id)
            original, _ = outcomes.record_assessment(db, goal, ASSESSMENT, [], "prior", FIRST)
            receipt = self.transfer(db, goal, actor=self.owner_id)
            current = outcomes.read(db, "G-100", self.peer_id)
            self.assertIsNone(receipt["advisory"])
            self.assertEqual((current["author"], current["owner"]), (self.owner_id, self.peer_id))
            self.assertEqual(ledger.get_task(db, source["id"])["dri"], self.owner_id)
        profile = self.fixture.action(self.peer, "goal-outcome", query_string={"goal_id": "G-100"})
        self.assertEqual(profile["assessment"]["event_id"], original["event_id"])

    def test_activity_write_failure_rolls_back_both_owner_bindings(self):
        saved = self.fixture.action(self.owner, "save-goal", {"kind": "standing", "summary": "Keep this Goal intact"})
        with closing(self.fixture.connect()) as db:
            number = projects.resolve(db, saved["ticket"])
            original = outcomes.bound_to_ticket(db, number)
            with self.assertRaisesRegex(RuntimeError, "Activity unavailable"), tasks_storage.write(db):
                with patch.object(ledger, "record", side_effect=RuntimeError("Activity unavailable")):
                    self.transfer(db, original)
            self.assertEqual(outcomes.bound_to_ticket(db, number)["owner"], self.owner_id)
            self.assertEqual(ledger.get_task(db, number)["dri"], self.owner_id)

    def test_accepted_legacy_interval_rolls_forward_after_transfer(self):
        saved = self.fixture.action(self.owner, "save-goal", {"kind": "standing", "summary": "Check the interval"})
        ticket = saved["ticket"]
        next_slot = "2030-04-01T18:00:00Z"
        self.fixture.call(self.owner, f"/api/v1/tasks/{ticket}/recurrence", method="POST",
                          json={"change": "enable", "cadence_hours": 1, "next_at": FIRST})
        first_key = f"review:{ticket}:{FIRST}"
        next_key = f"review:{ticket}:{next_slot}"
        with closing(self.fixture.connect()) as db, tasks_storage.write(db):
            number = projects.resolve(db, ticket)
            goal = outcomes.bound_to_ticket(db, number)
            wake_receipts.record_in_transaction(
                db, self.owner_id, first_key, number, acceptance="accepted", attempts=1,
                first_attempt=utc(FIRST).timestamp(), retry_at=utc(AFTER).timestamp(), renewed=False, observed_at=FIRST,
            )
            self.transfer(db, goal)
        with patch("tasks_core.timestamp", return_value=next_slot):
            self.fixture.action(self.peer, "complete-goal-occurrence", {
                "id": ticket, "occurrence_key": next_key, "note": "New owner completes the next Review.",
                "assessment": ASSESSMENT,
            })
            items = self.fixture.action(self.peer, "goal-reviews", query_string={"ticket": ticket})["items"]
        self.assertEqual([(item["key"], item["state"]) for item in items],
                         [(next_key, "completed"), (first_key, "missed")])
        self.assertEqual(items[1]["app_accepted_at"], FIRST)
