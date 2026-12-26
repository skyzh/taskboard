"""Exercise optional watcher grants against populated projects and signed Starts."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from threading import Barrier

from taskboard_server import board_watcher_config
from tasks_projects import register
from tasks_storage import write
from tasks_wake_subscriptions import OWNED_READY
import test_tasks_service as fixtures
from test_tasks_watcher_config import PILOT


WORK = ("watcher-create", "watcher-annotate", "watcher-reassign", "watcher-wake")


class WatcherWorkTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        app = self.board.app(portal_reader=True, external_agent_pilot=True,
                             project_admin_subject=self.board.provider.people["Sam"]["sub"])
        self.manager, self.manager_id = self.board.login(app, "Sam")
        self.owner, self.owner_id = self.board.login(app, "Avery")
        self.peer, self.peer_id = self.board.login(app, "Blake")
        self.watcher = app.test_client()
        with closing(self.board.connect()) as db, write(db):
            register(db, "T", "Fixture team", self.manager_id)
            register(db, "LAB", "Fixture lab", self.manager_id)
        self.selected = self.add("Selected ticket")
        self.unselected = self.add("Other ticket")
        self.outside = self.add("Other project", project="LAB")
        self.approved = [self.owner_id, self.peer_id]
        self.create = {"title": "Watch the fixture", "step": "Check the fixture.", "dri": self.owner_id}

    def add(self, title, project="T"):
        return self.board.action(self.owner, "create-task", {
            "project": project, "title": title, "step": "Check the sample.",
        })["receipt"].split()[0]

    def task(self, ticket):
        return self.board.call(self.manager, f"/api/v1/tasks/{ticket}").json["task"]

    def target(self, ticket):
        task = self.task(ticket)
        return {"id": ticket, "expected_event": task["event_id"], "expected_owner": task["dri"]}

    def enroll(self, actions=WORK, *, status=201, **scope):
        enrollment = self.board.call(self.manager, PILOT, method="POST", status=status, json={
            "project": "T", "name": "Fixture watcher", "actions": sorted(board_watcher_config.ACTIONS) + list(actions),
            **scope,
        }).json
        if status == 201:
            self.enrollment_id = enrollment["id"]
            session = self.board.call(self.watcher, PILOT + "/claim", method="POST", json={"claim": enrollment["claim"]})
            self.headers = {"Authorization": "Bearer " + session.json["token"]}

    def revoke(self):
        self.board.call(self.manager, f"{PILOT}/{self.enrollment_id}", method="DELETE")

    def act(self, name, data, status=200):
        result = self.board.call(self.watcher, f"{PILOT}/actions/watcher-{name}", method="POST",
                                 headers=self.headers, json=data, status=status).json
        if status == 200:
            self.assertEqual(set(result), {"ticket", "event_id", "wake"} if name == "wake" else {"ticket", "event_id"})
            self.assertIs(type(result["event_id"]), int)
            if "id" in data:
                self.assertEqual(result["ticket"], data["id"])
        return result

    def start(self, client, ticket):
        self.board.action(client, "advance-task", {"id": ticket, "transition": "start", "note": "Review the sample."})

    def subscribe(self):
        self.board.action(self.owner, "set-wake-subscription", {"event_type": OWNED_READY, "enabled": "true"})

    def test_configuration_alone_grants_no_work_and_revocation_is_immediate(self):
        self.enroll(())
        self.act("create", self.create, 403)
        self.revoke()
        self.enroll(("watcher-annotate",), agent_allowlist=self.approved, ticket_allowlist=[self.selected])
        self.act("create", self.create, 403)
        request = {**self.target(self.selected), "note": "Reviewed the fixture."}
        self.act("annotate", request)
        self.revoke()
        self.act("annotate", {**request, "note": "After revocation."}, 401)

    def test_work_requires_explicit_agent_scope_and_valid_project_tickets(self):
        self.enroll(status=400)
        self.enroll(status=400, agent_allowlist=[])
        self.enroll(status=400, agent_allowlist=self.approved, ticket_allowlist=self.selected)
        self.enroll(status=403, agent_allowlist=[self.manager_id])
        self.enroll(status=403, agent_allowlist=self.approved, ticket_allowlist=[self.outside])
        self.assertIsNone(self.board.call(self.manager, "/api/v1/board-watcher-config").json["watcher"])

    def test_project_ticket_and_agent_limits(self):
        self.enroll(agent_allowlist=[self.owner_id], ticket_allowlist=[self.selected])
        target = self.target(self.selected)
        for ticket in (self.outside, self.unselected):
            self.act("annotate", {**self.target(ticket), "note": "Outside selection."}, 403)
        for agent in (self.peer_id, self.manager_id):
            self.act("create", {**self.create, "dri": agent}, 403)
            self.act("reassign", {**target, "dri": agent}, 403)
        self.assertEqual(self.target(self.selected), target)

    def test_removed_agent_cannot_receive_work_under_existing_grant(self):
        self.enroll(agent_allowlist=self.approved, ticket_allowlist=[self.selected])
        path = "/api/v1/projects/T/dris/removal"
        preview = self.board.call(self.manager, path, query_string={"principal": self.peer_id}).json
        self.board.call(self.manager, path, method="POST", json={
            "principal": self.peer_id, "destination": None, "preview": preview["preview"],
        })
        target = self.target(self.selected)
        self.act("create", {**self.create, "dri": self.peer_id}, 403)
        self.act("reassign", {**target, "dri": self.peer_id}, 403)
        self.assertEqual(self.target(self.selected), target)

    def test_created_work_is_scoped_to_its_watcher_and_annotation_preserves_handoff(self):
        self.enroll(agent_allowlist=self.approved, ticket_allowlist=[self.selected])
        created = self.act("create", self.create)
        ticket = created["ticket"]
        self.assertTrue(ticket.startswith("T-"))
        target = self.target(ticket)
        self.assertEqual(target, {"id": ticket, "expected_event": created["event_id"], "expected_owner": self.owner_id})
        saved = self.act("annotate", {**target, "note": "Reviewed the sample."})
        self.assertEqual(saved, created)
        self.assertEqual(self.target(ticket), target)
        with closing(self.board.connect()) as db:
            row = db.execute(
                "SELECT action, note FROM events WHERE task_id = ? ORDER BY id DESC LIMIT 1",
                (self.task(ticket)["id"],),
            ).fetchone()
            self.assertEqual((row["action"], row["note"]), ("log", "Reviewed the sample."))
        self.revoke()
        self.enroll(agent_allowlist=self.approved, ticket_allowlist=[self.selected])
        self.act("annotate", {**target, "note": "Previous enrollment."}, 403)

    def test_reassignment_checks_owner_and_event_before_new_owner_starts(self):
        self.enroll(agent_allowlist=self.approved, ticket_allowlist=[self.selected])
        target = self.target(self.selected)
        self.act("annotate", {**target, "expected_owner": self.peer_id, "note": "Wrong owner."}, 409)
        saved = self.act("reassign", {**target, "dri": self.peer_id})
        current = self.target(self.selected)
        self.assertEqual(current, {**target, "expected_owner": self.peer_id, "expected_event": saved["event_id"]})
        self.act("annotate", {**current, "expected_event": target["expected_event"], "note": "Stale handoff."}, 409)
        self.board.action(self.owner, "advance-task", {
            "id": self.selected, "transition": "start", "note": "Previous assignment.",
        }, status=409)
        self.start(self.peer, self.selected)
        self.assertEqual(self.task(self.selected)["state"], "in_progress")

    def test_start_prevents_stale_wake_and_reassignment(self):
        self.enroll(agent_allowlist=self.approved, ticket_allowlist=[self.selected])
        self.subscribe()
        target = self.target(self.selected)
        self.start(self.owner, self.selected)
        active = self.target(self.selected)
        self.act("wake", target, 409)
        self.act("reassign", {**target, "dri": self.peer_id}, 409)
        self.assertEqual(self.target(self.selected), active)
        self.assertEqual(self.task(self.selected)["state"], "in_progress")

    def test_wake_queues_one_cue_without_replacing_ready_before_start(self):
        self.enroll(agent_allowlist=self.approved, ticket_allowlist=[self.selected])
        target = self.target(self.selected)
        self.assertEqual(self.act("wake", target)["wake"], "not_subscribed")
        self.subscribe()
        for _ in range(2):
            saved = self.act("wake", target)
            self.assertEqual((saved["wake"], saved["event_id"]), ("pending", target["expected_event"]))
        self.assertEqual(self.target(self.selected), target)
        ready = self.task(self.selected)
        self.assertEqual(ready["state"], "ready")
        with closing(self.board.connect()) as db:
            logs = db.execute(
                "SELECT context FROM events WHERE task_id = ? AND action = 'log' AND id > ?",
                (ready["id"], target["expected_event"]),
            )
            self.assertEqual([json.loads(row["context"])["ready_source_event"] for row in logs], [target["expected_event"]])
            rows = db.execute("SELECT recipient FROM wake_log WHERE source_event_id = ?", (target["expected_event"],))
            self.assertEqual([row["recipient"] for row in rows], [self.owner_id])
        self.start(self.owner, self.selected)
        self.assertEqual(self.task(self.selected)["state"], "in_progress")

    def race_start(self, action, **fields):
        self.enroll(agent_allowlist=self.approved, ticket_allowlist=[self.selected])
        self.subscribe()
        target = self.target(self.selected)
        barrier = Barrier(2, timeout=10)

        def watcher_action():
            barrier.wait()
            return self.watcher.post(
                fixtures.BASE + PILOT + "/actions/watcher-" + action, base_url=fixtures.ORIGIN, json={**target, **fields},
                headers={fixtures.PORTAL_HEADER: fixtures.PORTAL_FIXTURE, **self.headers},
            ).status_code

        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(watcher_action)
            barrier.wait()
            start = self.owner.post(
                fixtures.BASE + "/api/v1/raft/advance-task", base_url=fixtures.ORIGIN,
                json={"id": self.selected, "transition": "start", "note": "Review the sample."},
                headers={fixtures.PORTAL_HEADER: fixtures.PORTAL_FIXTURE},
            )
            return start.status_code, pending.result()

    def test_simultaneous_wake_never_overwrites_start(self):
        self.assertIn(self.race_start("wake"), ((200, 200), (200, 409)))
        task = self.task(self.selected)
        self.assertEqual((task["dri"], task["state"]), (self.owner_id, "in_progress"))

    def test_simultaneous_reassignment_and_start_have_one_winner(self):
        statuses = self.race_start("reassign", dri=self.peer_id)
        self.assertIn(statuses, ((200, 409), (409, 200)))
        task = self.task(self.selected)
        expected = (self.owner_id, "in_progress") if statuses[0] == 200 else (self.peer_id, "ready")
        self.assertEqual((task["dri"], task["state"]), expected)
