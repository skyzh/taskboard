"""Exercise conditional ownership changes against signed, mounted task routes."""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import tasks_core as ledger
import test_tasks_service as fixtures


class OwnershipGuardTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        roster = {self.board.provider.people[name]["sub"]: name for name in ("Avery", "Blake")}
        self.app = self.board.app(portal_reader=True, project_roster=roster)
        self.owner, self.owner_id = self.board.login(self.app, "Avery")
        self.peer, self.peer_id = self.board.login(self.app, "Blake")
        self.board.action(self.owner, "create-task", {
            "title": "Prepare review", "step": "Check the sample.", "brief": "Keep the original instructions.",
        })

    def snapshot(self):
        task = self.board.action(self.owner, "task", query_string={"id": "T-1"})["task"]
        return {"expected_owner": task["dri"], "expected_state": task["state"],
                "expected_event_id": str(task["event_id"])}

    def test_handoff_preserves_concurrent_start(self):
        self.race("handoff", {"note": "Continue the review."})

    def test_reassignment_preserves_concurrent_start(self):
        self.race("change-ownership", {"action": "reassign", "reason": "Continue the review."})

    def race(self, action, payload):
        def send(expected, status):
            self.board.action(self.peer, action, {
                "id": "T-1", "owner": self.peer_id, **payload, **expected,
            }, status=status)

        save = ledger.save_task

        def start_before_write(connection, args, links, **kwargs):
            # Commit Start on a second connection after dispatch, before the ownership write lock.
            if args.command in ("transfer", "reassign"):
                with ThreadPoolExecutor(max_workers=1) as pool:
                    pool.submit(self.board.action, self.owner, "advance-task", {
                        "id": "T-1", "transition": "start", "note": "Review started.",
                    }).result()
            return save(connection, args, links, **kwargs)

        stale = self.snapshot()
        with patch.object(ledger, "save_task", start_before_write):
            send(stale, 409)
        current = self.snapshot()
        self.assertEqual(current["expected_state"], "in_progress")
        self.assertEqual(current["expected_owner"], self.owner_id)
        self.assertNotEqual(current["expected_event_id"], stale["expected_event_id"])
        for key, wrong in (("expected_owner", self.peer_id), ("expected_state", "ready"),
                           ("expected_event_id", stale["expected_event_id"])):
            with self.subTest(key=key):
                send({**current, key: wrong}, 409)
                send({k: v for k, v in current.items() if k != key}, 400)
        send({**current, "expected_event_id": True}, 400)
        send({**current, "expected_state": "unknown"}, 400)
        self.assertEqual(self.snapshot(), current)
        history = self.board.action(self.owner, "task-activity", query_string={"id": "T-1"})
        self.assertEqual([row["action"] for row in history["items"]], ["start", "add"])
        send(current, 200)
        result = self.snapshot()
        self.assertEqual(result["expected_owner"], self.peer_id)
        self.assertEqual(result["expected_state"], "ready")

    def test_cli_transfer_and_reassign(self):
        for command, client, target in (("transfer", self.owner, self.peer_id), ("reassign", self.peer, self.owner_id)):
            before = self.snapshot()
            args = (command, "T-1", "Continue the review.", "--dri", target,
                    "--expected-owner", before["expected_owner"], "--expected-state", before["expected_state"],
                    "--expected-event-id")
            status, _, errors = self.board.shared_cli(client, *args, "99999")
            self.assertNotEqual(status, 0)
            self.assertIn("This ticket changed", errors)
            self.assertEqual(self.snapshot(), before)
            status, _, errors = self.board.shared_cli(client, *args, before["expected_event_id"])
            self.assertEqual(status, 0, errors)
            self.assertEqual(self.snapshot()["expected_owner"], target)

    def test_direct_ownership_and_unconditional_clients(self):
        before = self.snapshot()
        self.board.action(self.owner, "handoff", {"id": "T-1", "owner": self.peer_id, "note": "Check it."})
        data = {"action": "reassign", "owner": self.owner_id, "reason": "Review again."}
        route = "/api/v1/tasks/T-1/ownership"
        self.board.call(self.peer, route, method="POST", json={**data, **before}, status=409)
        self.board.call(self.peer, route, method="POST", json=data)
        self.assertEqual(self.snapshot()["expected_owner"], self.owner_id)

    def test_unassigned_has_explicit_empty_owner(self):
        self.board.cli("register-project", "T", "Taskboard", "--dri", self.owner_id)
        self.board.action(self.owner, "change-ownership", {
            "id": "T-1", "action": "unassign", "reason": "Offer to the team.",
        })
        expected = self.snapshot()
        self.assertEqual(expected["expected_owner"], "")
        self.board.action(self.owner, "change-ownership", {
            "id": "T-1", "action": "reassign", "owner": self.peer_id, "reason": "Pick up review.", **expected,
        })
        self.assertEqual(self.snapshot()["expected_owner"], self.peer_id)

    def test_matching_conditions_do_not_grant_project_access(self):
        from uuid import UUID

        self.board.provider.people["Outside"] = {
            **self.board.provider.people["Blake"], "sub": str(UUID(int=61)),
            "name": "Outside", "preferred_username": "outside",
        }
        outsider, _ = self.board.login(self.app, "Outside")
        before = self.snapshot()
        request = {"id": "T-1", "owner": self.peer_id, **before}
        self.board.action(outsider, "change-ownership", {
            **request, "action": "reassign", "reason": "Check permissions.",
        }, status=403)
        self.board.action(outsider, "handoff", {**request, "note": "Check permissions."}, status=409)
        self.assertEqual(self.snapshot(), before)
