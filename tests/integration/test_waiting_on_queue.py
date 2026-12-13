"""Signed queue filtering must use visible dependencies before pagination."""

from contextlib import closing
from types import SimpleNamespace
from uuid import UUID

import tasks_core as ledger
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage
from test_tasks_goal_outcomes import set_up_board
from test_tasks_service import BackendTestCase, SERVER


class WaitingOnQueueTest(BackendTestCase):
    def setUp(self):
        self.board = set_up_board(self)
        app = self.board.app(portal_reader=True)
        self.owner, self.owner_id = self.board.login(app, "Avery")
        _, self.peer_id = self.board.login(app, "Blake")

    def wait(self, db, dri, dependency, project="T"):
        args = SimpleNamespace(title="Review fixture", dri=dri, project=project, brief="",
                               by=self.owner_id, step="Inspect fixture.")
        number = ledger.create_task_record(db, args, [])
        ledger.record(db, number, "wait", self.owner_id, "waiting", "Review pending.", dependency, [])
        return number

    def test_signed_list_fetches_only_one_page_for_last_of_101_recipients(self):
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            projects.register(db, "LAB", "Private fixture", self.peer_id)
            ring1.mark_private(db, "LAB", [self.peer_id])
            for i in range(101):
                subject = str(UUID(int=10000 + i))
                key = f"human:{subject}"
                db.execute(
                    "INSERT INTO board_principals (server_id, kind, subject, ledger_key, username, name) "
                    "VALUES (?, 'human', ?, ?, ?, ?)",
                    (SERVER, subject, key, f"reader{i}", f"Straße {i}"),
                )
                if i == 0:
                    first = key
                self.wait(db, self.owner_id, key)
            self.wait(db, self.owner_id, first, "LAB")
            self.wait(db, self.peer_id, first)

        def listing(*filters):
            actions = []
            status, output, errors = self.board.shared_cli(self.owner, "list", *filters, actions=actions)
            self.assertEqual((status, errors), (0, ""))
            return output, actions

        baseline, calls = listing()
        self.assertLess(baseline.index("T-101 ·"), baseline.index("T-1 ·"))
        self.assertEqual(calls.count("my-queue"), 6)
        for selector in ("@READER0", "STRASSE 0", "@" + first.upper(), first):
            with self.subTest(selector=selector):
                output, calls = listing("--waiting-on", selector)
                self.assertIn("T-1 ·", output)
                self.assertNotIn("LAB-1", output)
                self.assertEqual(output.count("Review fixture"), 1)
                self.assertEqual(calls, ["context", "my-queue"])

    def test_signed_selector_precedes_limit_and_cursor_in_both_queues(self):
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            for dri in (self.owner_id, ""):
                for dependency in ("Fixture host", "Fixture", "Fixture host", "fixture host"):
                    self.wait(db, dri, dependency)

            for _ in range(20):
                self.wait(db, "", "Another fixture")

        calls = []
        status, output, errors = self.board.shared_cli(
            self.owner, "list", "--unassigned", "--waiting-on", "Fixture host", actions=calls,
        )
        self.assertEqual((status, errors), (0, ""))
        self.assertEqual(output.count("Review fixture"), 2)
        self.assertLess(output.index("T-7 ·"), output.index("T-5 ·"))
        self.assertEqual(calls, ["context", "unassigned-tasks"])

        for action, expected in (("my-queue", ["T-3", "T-1"]), ("unassigned-tasks", ["T-7", "T-5"])):
            with self.subTest(action=action):
                filters = {"waiting_on": "Fixture host", "limit": "1", "state": "waiting"}
                page = self.board.action(self.owner, action, query_string=filters)
                self.assertEqual([item["key"] for item in page["items"]], expected[:1])
                self.assertIsNotNone(page["next_cursor"])
                page = self.board.action(self.owner, action, query_string={**filters, "before": page["next_cursor"]})
                self.assertEqual([item["key"] for item in page["items"]], expected[1:])
                self.assertIsNone(page["next_cursor"])

    def test_hidden_dependency_cannot_match_its_stored_label(self):
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            projects.register(db, "LAB", "Private fixture", self.peer_id)
            target = self.wait(db, self.peer_id, "Fixture host", "LAB")
            source = self.wait(db, self.owner_id, "Fixture host")
            ledger.record(db, source, "wait", self.owner_id, "waiting",
                          "Check dependency.", "LAB-1", [], {"blocked_by": target})
            ring1.mark_private(db, "LAB", [self.peer_id])
        row, = self.board.action(self.owner, "my-queue")["items"]
        self.assertIsNone(row["waiting_on"])
        page = self.board.action(self.owner, "my-queue", query_string={"waiting_on": "LAB-1"})
        self.assertEqual(page["items"], [])
        self.assertIsNone(page["next_cursor"])

    def test_team_dri_queue_still_rejects_waiting_selector(self):
        board = self.board
        app = board.app(portal_reader=True, external_agent_pilot=True,
                        project_admin_subject=board.provider.people["Sam"]["sub"])
        manager, _ = board.login(app, "Sam")
        api = "/api/v1/external-agents"
        grant = board.call(manager, api, method="POST", status=201, json={
            "project": "T", "name": "Fixture team", "actions": ["context", "my-queue"],
        }).json
        client = app.test_client()
        session = board.call(client, api + "/claim", method="POST", json={"claim": grant["claim"]}).json
        headers = {"Authorization": "Bearer " + session["token"]}
        queue = api + "/actions/my-queue"
        board.call(client, queue, headers=headers)
        board.call(client, queue, headers=headers, query_string={"waiting_on": "Fixture host"}, status=403)
