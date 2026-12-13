"""Check the Team briefing independently of status pagination."""

from contextlib import closing
from unittest.mock import patch

import tasks_agent_delivery as delivery
import tasks_core
from tasks_storage import write

import test_tasks_service as service


PATH = "/api/v1/team-briefing"


class TeamBriefingTest(service.BackendTestCase):
    def setUp(self):
        self.fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.app = self.fixture.app(portal_reader=True, project_admin_subject=self.fixture.provider.people["Sam"]["sub"])
        self.first, self.owner = self.fixture.login(self.app, "Avery")
        self.second, self.other = self.fixture.login(self.app, "Blake")
        self.human, self.recipient = self.fixture.login(self.app, "Sam")
        self.action = self.fixture.action

    def create(self, actor, title, project="T"):
        return self.action(actor, "create-task", {
            "project": project, "title": title, "step": "Check the sample.",
        })["receipt"].split()[0]

    def read(self, actor, **scope):
        response = self.fixture.call(actor, PATH, query_string=scope)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        return response.json

    def advance(self, ticket, transition, **options):
        self.action(self.first, "advance-task", {
            "id": ticket, "transition": transition, "note": "Check the decision.", **options,
        })

    def test_high_work_is_visible_beyond_owner_and_action_limits(self):
        tickets = [self.create(self.first, f"Urgent {i}") for i in range(4)]
        for key in tickets:
            self.action(self.first, "set-priority", {"id": key, "priority": "high"})
        self.create(self.second, "Ordinary")
        self.advance(tickets[0], "start")
        for actor in (self.human, self.app.test_client()):
            result = self.read(actor, project="T")
            self.assertCountEqual([row["ticket"] for row in result["urgent"]], tickets)
            self.assertEqual(result["urgent"][0]["stage"], "in_progress")

    def test_full_scope_inbox_order_and_ties(self):
        with patch("tasks_core.timestamp", return_value="2030-04-01T12:00:00Z"):
            first = self.create(self.first, "Oldest urgent")
            self.create(self.second, "Other work")
            for i in range(21):
                self.create(self.first, f"Another task {i}")
            result = self.read(self.first)
            self.assertTrue(all(item["order_unset"] for item in result["actions"]))
            self.action(self.first, "set-priority", {"id": first, "priority": "high"})
            result = self.read(self.first, project="T")
            self.assertEqual(result["actions"][0]["ticket"], first)
            self.assertFalse(result["actions"][0]["order_unset"])
            lane = result["owners"][0]
            self.assertEqual(lane["owner"], self.owner)
            expected = self.action(self.first, "my-next", query_string={"project": "T"})["ranked_items"]
            self.assertEqual([lane[key]["ticket"] for key in ("now", "next")], [x["key"] for x in expected[:2]])
            self.assertEqual(lane["owner_profile"]["name"], "Avery")

    @patch("tasks_core.timestamp", return_value="2098-12-31T21:00:00Z")
    def test_asks_and_waits_are_separate(self, _clock):
        parent = self.create(self.first, "Await prerequisite")
        blocker = self.create(self.second, "Unblock parent")
        self.advance(parent, "start")
        self.advance(parent, "wait", blocked_by=blocker)
        parked = self.create(self.first, "Scheduled review")
        self.advance(parked, "park", defer_until="2099-01-01T00:00:00Z")
        decision = self.create(self.first, "Decision")
        self.advance(decision, "start")
        self.advance(decision, "assign-human", on=self.recipient, options='["CSV", "JSON"]', selection_mode="single")
        question = self.action(self.first, "raise-attention", {
            "id": parked, "recipient": self.recipient, "intent": "ask", "reason": "Which format?",
            "options": '["CSV"]',
        })
        result = self.read(self.human)
        self.assertEqual(result["decisions"][0]["releases"], [decision])
        self.assertEqual(result["questions"][0]["ask_id"], question["id"])
        self.assertEqual(result["actions"][0]["releases"], [parent])
        self.assertEqual(result["conditional"][0]["waiting_for"], [blocker])
        self.assertEqual(result["timed"][0]["return_at"], "2099-01-01T00:00:00Z")
        for viewer in (self.second, self.app.test_client()):
            other = self.read(viewer)
            self.assertEqual((other["decisions"], other["questions"]), ([], []))
            self.assertNotIn("Which format?", str(other))

    def test_visibility_precedes_ranking(self):
        self.fixture.call(self.human, "/api/v1/projects", method="POST", json={
            "prefix": "LAB", "title": "Restricted project", "visibility": "ring1",
        })
        self.fixture.call(self.human, "/api/v1/projects/LAB/ring1", method="PUT",
                          json={"principal": self.owner, "allowed": True})
        private = self.create(self.first, "Restricted work", "LAB")
        self.action(self.first, "set-priority", {"id": private, "priority": "high"})
        self.ranked("Private goal", 1, private, project="LAB")
        public = self.create(self.second, "Public work")
        self.ranked("Public goal", 1, public, actor=self.second)
        visible = self.read(self.first, scope="all")["handoffs"]
        self.assertEqual(len(visible), 2)
        self.assertTrue(all(card["tied"] for card in visible))
        with closing(self.fixture.connect()) as db, write(db):
            delivery.report(db, self.owner, 0, revision="a"*40, state="stopped",
                            observed_at=tasks_core.timestamp())
        self.assertEqual(self.read(self.first, scope="all")["delivery"]["status"], "stopped")
        self.assertEqual(self.read(self.first, scope="all")["actions"][0]["ticket"], private)
        for viewer in (self.second, self.app.test_client()):
            result = self.read(viewer, scope="all")
            self.assertNotIn("Restricted", str(result))
            self.assertNotIn("Private goal", str(result))
            card, = result["handoffs"]
            self.assertEqual((card["ticket"], card["tied"]), (public, False))
            self.assertEqual(result["delivery"]["status"], "unknown")
            self.assertEqual([row["ticket"] for row in result["actions"]], [public])
        self.fixture.call(self.first, PATH, query_string={"project": "T", "scope": "all"}, status=400)

    def test_review_precedes_active_and_deleted_steps_stay_hidden(self):
        ticket = self.create(self.first, "Review this")
        self.advance(ticket, "start")
        event = self.action(self.first, "task", query_string={"id": ticket})["task"]["event_id"]
        self.action(self.first, "delete-activity", {"id": ticket, "event": event})
        self.assertNotIn("Check the decision.", str(self.read(self.second)))
        self.action(self.first, "delegate", {
            "id": ticket, "worker": self.other, "role": "review", "brief": "Review the sample.",
        })
        active = self.create(self.second, "Another task")
        self.action(self.second, "advance-task", {"id": active, "transition": "start", "note": "In progress."})
        expected = self.action(self.second, "my-next", query_string={"project": "T"})["ranked_items"]
        self.assertEqual([item["key"] for item in expected[:2]], [ticket, active])
        for viewer in (self.first, self.second, self.app.test_client()):
            lane = next(item for item in self.read(viewer)["owners"] if item["owner"] == self.other)
            self.assertEqual([lane[key]["ticket"] for key in ("now", "next")], [ticket, active])
            self.assertIsNone(lane["now"]["ready_since"])

    @patch("tasks_core.timestamp", return_value="2030-04-01T12:00:00Z")
    def test_delivery_requires_real_scan_and_exact_ready_episode(self, clock):
        ticket = self.create(self.first, "Check the cue")
        task = self.action(self.first, "task", query_string={"id": ticket})["task"]
        event = task["event_id"]
        now = clock.return_value

        def report(at, state, scan=None):
            with closing(self.fixture.connect()) as db, write(db):
                delivery.report(db, self.owner, 0, revision="a"*40, state=state, observed_at=at, scan=scan)

        def health():
            return self.read(self.first, project="T")["delivery"]

        self.assertEqual(health()["status"], "unknown")
        report("2030-04-01T11:56:59Z", "stopped")
        self.assertEqual(health()["status"], "unknown")
        report(now, "stopped")
        self.assertEqual(health()["status"], "stopped")
        report(now, "running")
        self.assertEqual(health()["status"], "unknown")
        scan = {"at": now, "empty": True, "attempts": []}
        report(now, "running", scan)
        self.assertEqual(health()["status"], "no_delivery_due")
        clock.return_value = "2030-04-01T12:01:00Z"
        attempt = {"ticket": ticket, "event_id": event, "at": now,
                   "first_retry_at": "2030-04-01T12:00:20Z", "retry_at": "2030-04-01T12:01:12Z"}
        scan.update(at=clock.return_value, empty=False, attempts=[attempt])
        report(clock.return_value, "running", scan)
        self.assertEqual(health()["exceptions"], [])
        clock.return_value = "2030-04-01T12:01:01Z"
        self.assertEqual(health()["exceptions"], [{
            "ticket": ticket, "event_id": event, "status": "acceptance_unconfirmed",
            "observed_at": now, "retry_at": attempt["retry_at"],
        }])
        with closing(self.fixture.connect()) as db, write(db):
            db.execute("""INSERT INTO inbox_wake_members
                (id, recipient, project, task_id, ticket, cue_kind, cue_key, source_event_id,
                 receipt_ref, acceptance, observed_at)
                SELECT 'sample', ?, 'T', task_id, ?, 'ready', ?, id, 'ref', 'accepted', ?
                FROM events WHERE id = ?""", (self.owner, ticket, f"ready:{event}", now, event))
        for viewer in (self.first, self.app.test_client()):
            item, = self.read(viewer, scope="all")["delivery"]["exceptions"]
            self.assertEqual(item["status"], "accepted_awaiting_start")
            self.assertIsNone(item["retry_at"])
        self.advance(ticket, "start")
        self.assertEqual(health()["exceptions"], [])

    def ranked(self, title, rank, *tickets, project="T", actor=None):
        actor = actor or self.first
        goal = self.action(actor, "save-goal", {"project": project, "kind": "standing",
                           "summary": title, "keep_exploring": True,
                           "stopping_criterion": "Stop when verified."})["ticket"]
        self.action(actor, "task-tag", {"id": goal, "action": "add", "tag": f"team-rank-{rank}"})
        for ticket in tickets:
            self.action(actor, "change-goal-work", {"goal_ticket": goal, "ticket": ticket, "change": "link"})
        return goal

    @patch("tasks_core.timestamp", return_value="2030-04-01T12:00:00Z")
    def test_ranked_handoffs_follow_visible_dependencies_and_advance(self, clock):
        parent = self.create(self.first, "Coordinate the fix")
        child = self.create(self.second, "Implement the fix")
        self.advance(parent, "start")
        self.advance(parent, "wait", blocked_by=child)
        self.action(self.second, "advance-task", {"id": child, "transition": "start", "note": "Run the checks."})
        other = self.create(self.first, "Next task")
        self.assertEqual(self.read(self.first)["handoffs"], [])
        goal = self.ranked("Delivery", 1, parent, child, other)
        card, = self.read(self.app.test_client())["handoffs"]
        self.assertEqual((card["goal_ticket"], card["ticket"], card["next_step"]), (goal, child, "Run the checks."))
        self.assertEqual([(x["stage"], x["owner"]) for x in card["stages"]],
                         [("requested", self.owner), ("in_progress", self.other)])
        self.assertTrue(card["stages"][-1]["live"])
        clock.return_value = "2030-04-01T12:03:01Z"
        stale = self.read(self.first)["handoffs"][0]
        self.assertEqual(stale["event_id"], card["event_id"])
        self.assertFalse(stale["stages"][-1]["live"])
        self.action(self.second, "advance-task", {"id": child, "transition": "done", "note": "Checks passed."})
        card, = self.read(self.first)["handoffs"]
        self.assertEqual(card["ticket"], other)
        self.assertEqual(card["completed"]["ticket"], child)
        self.assertEqual(card["completed"]["title"], "Implement the fix")
        self.assertTrue(card["completed"]["event_id"])
        self.assertEqual(card["completed"]["note"], "Checks passed.")
        self.assertNotIn("note", self.read(self.app.test_client())["handoffs"][0]["completed"])

    def test_only_recipient_sees_ranked_decision(self):
        ticket = self.create(self.first, "Choose the landing route")
        self.ranked("Onboarding", 2, ticket)
        self.advance(ticket, "start")
        self.action(self.first, "advance-task", {"id": ticket, "transition": "assign-human",
                    "note": "Choose the private preview.", "on": self.recipient,
                    "options": '["A","B"]', "selection_mode": "single"})
        item, = self.read(self.human)["needs_you"]["items"]
        self.assertEqual((item["kind"], item["ticket"]), ("decision", ticket))
        for viewer in (self.second, self.app.test_client()):
            result = self.read(viewer)
            self.assertNotIn("Choose the private preview", str(result))
            self.assertIsNone(result["handoffs"][0]["event_id"])
            self.assertEqual(result["needs_you"]["items"], [])

    @patch("tasks_core.timestamp", return_value="2030-04-01T12:00:00Z")
    def test_working_uses_latest_scoped_sample_and_expires(self, clock):
        import tasks_runtime_observations as runtime
        subject = self.fixture.provider.people["Avery"]["sub"]
        app = self.fixture.app(runtime_enrollments={"T": {subject}}, project_roster={subject: "Avery"}, portal_reader=True)
        viewer = app.test_client()
        ticket = self.create(self.first, "Verify the route")
        self.advance(ticket, "start")
        self.assertEqual(self.read(viewer)["working"]["status"], "unknown")
        with closing(self.fixture.connect()) as db, write(db):
            runtime.record(db, "T", self.owner, clock.return_value, "fixture", "working", "active; working")
        worker, = self.read(viewer)["working"]["items"]
        self.assertEqual((worker["owner"], worker["ticket"], worker["observed_at"]), (self.owner, ticket, clock.return_value))
        clock.return_value = "2030-04-01T12:01:00Z"
        with closing(self.fixture.connect()) as db, write(db):
            runtime.record(db, "T", self.owner, clock.return_value, "fixture", "idle")
        self.assertEqual(self.read(viewer)["working"], {"status": "available", "items": []})
        clock.return_value = "2030-04-01T12:04:01Z"
        self.assertEqual(self.read(viewer)["working"]["status"], "unknown")

    def test_empty_ranked_goal_never_substitutes_unlinked_work(self):
        self.create(self.first, "Unrelated")
        goal = self.ranked("No work yet", 3)
        card, = self.read(self.first)["handoffs"]
        self.assertEqual((card["goal_ticket"], card["stage"], card["ticket"]), (goal, "unknown", None))
