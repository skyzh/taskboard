"""Verify the signed, token-only daily report on a disposable board."""

from argparse import Namespace
from contextlib import closing
import json
import unittest
from unittest.mock import patch
from uuid import UUID

import test_tasks_service as service
import tasks_agent_usage as usage
import tasks_core as ledger
import workers
from tasks_storage import write


REPORT = "/api/v1/reports/agent-usage"
ACTION = "/api/v1/raft/agent-usage-report"
TOKENS = {
    "input_tokens": 800, "cached_input_tokens": 600,
    "output_tokens": 200, "reasoning_output_tokens": 50,
}
ESTIMATE = {"amount": "0.0125", "currency": "USD", "basis": "Fictional rate card"}


class AgentUsageTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.snapshot = self.fixture.scratch / "development.json"
        self.document = {
            "version": 1, "server_id": service.SERVER, "day": "2026-11-23",
            "agents": [
                {"subject": self.fixture.provider.people["Avery"]["sub"], "tokens": TOKENS, "estimated_cost": ESTIMATE},
                {"subject": self.fixture.provider.people["Sam"]["sub"], "tokens": TOKENS},
                {"subject": str(UUID(int=423)), "tokens": TOKENS},
            ],
        }
        self.save()
        self.app = self.fixture.app(
            portal_reader=True, agent_usage_snapshot=self.snapshot,
            personal_agent_tailnet_subject=self.fixture.provider.people["Sam"]["sub"],
        )

    def save(self):
        self.snapshot.write_text(json.dumps(self.document), encoding="utf-8")

    def test_stats_advertises_usage_only_to_signed_members_without_loading_the_snapshot(self):
        reader, _ = self.fixture.login(self.app, "Sam")
        agent, _ = self.fixture.login(self.app, "Avery")
        portal = self.app.test_client()
        trusted = {"X-Taskboard-Personal-Agent": "1", "X-Portal-Auth-Method": "tailscale"}
        with patch.object(usage, "load", side_effect=AssertionError("Stats must not load the snapshot.")):
            for client in (reader, agent):
                stats = self.fixture.call(client, "/api/v1/stats?project=T&period=hour").json
                self.assertIs(stats["can_read_agent_usage"], True)
                self.assertNotIn("total_tokens", json.dumps(stats))
            self.assertNotIn("can_read_agent_usage", self.fixture.call(portal, "/api/v1/stats").json)
            self.assertNotIn("can_read_agent_usage", self.fixture.call(portal, "/api/v1/stats", headers=trusted).json)

    def test_signed_summary_keeps_cost_and_worker_time_unknown_when_measured(self):
        author, owner = self.fixture.login(self.app, "Avery")
        reader, _ = self.fixture.login(self.app, "Sam")
        _, worker = self.fixture.login(self.app, "Blake")
        self.fixture.action(author, "create-task", {"title": "Check work", "step": "Prepare a fixture."})

        with closing(self.fixture.connect()) as db, write(db):
            def change(command, actor, at, **fields):
                with patch.object(workers, "timestamp", return_value=at):
                    return ledger.change_worker_run(db, Namespace(command=command, by=actor, **fields), [])

            start = "2026-11-29T09:00:00Z"
            end = "2026-11-29T09:30:00Z"
            receipt = change("delegate", owner, start, id=1, worker=worker,
                             role="implementation", brief="Run the check.", effort="high")
            run = int(receipt.split()[0].removeprefix("W-"))
            change("worker-start", owner, start, run=run, handle="fictional-runtime")
            change("worker-report", worker, end, run=run, result="completed", note="Checked.")
            saved = db.execute("SELECT started_at, reported_at FROM worker_runs WHERE id = ?", (run,)).fetchone()
            self.assertEqual((saved["started_at"], saved["reported_at"]), (start, end))

        self.document["day"] = "2026-11-29"
        self.save()

        anonymous = self.app.test_client()
        with patch.object(usage, "load", side_effect=AssertionError("Portal readers must not read the snapshot.")):
            self.fixture.call(anonymous, REPORT, status=401)
            self.fixture.call(anonymous, ACTION, status=401)
        response = self.fixture.call(reader, REPORT)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        expected = {
            "scope": "board",
            "window": {"start": "2026-11-29T08:00:00Z", "end": "2026-11-30T08:00:00Z",
                       "time_zone": "America/Los_Angeles"},
            "coverage": {"tokens": "local_codex", "worker_time": "unavailable"},
            "items": [{
                "owner": owner, "name": "Avery", "tokens": {**TOKENS, "total_tokens": 1000},
                "estimated_cost": None,
                "worker_time": {"elapsed_seconds": None, "counted_runs": 0, "incomplete_runs": 0},
            }],
        }
        action = self.fixture.call(author, ACTION)
        self.assertEqual(action.headers["Cache-Control"], "no-store")
        with self.subTest(reader="web"):
            self.assertEqual(response.json, expected)
            self.assertEqual(self.fixture.call(author, REPORT).json, expected)
        with self.subTest(reader="raft"):
            self.assertEqual({key: value for key, value in action.json.items() if key != "next_step"}, expected)

    def test_tailnet_only_access_is_denied_before_loading_aggregate(self):
        reader, _ = self.fixture.login(self.app, "Sam")
        self.fixture.login(self.app, "Avery")
        anonymous = self.app.test_client()
        trusted = {"X-Taskboard-Personal-Agent": "1", "X-Portal-Auth-Method": "tailscale"}
        context = self.fixture.action(anonymous, "context", headers=trusted)
        self.assertEqual(context["personal_agent_access"], "tailnet")
        with patch.object(usage, "load", side_effect=AssertionError("Tailnet access must not read the snapshot.")):
            self.fixture.call(anonymous, REPORT, status=403, headers=trusted)
            self.fixture.call(anonymous, ACTION, status=403, headers=trusted)
            self.fixture.call(anonymous, ACTION, status=401)
        self.assertEqual(len(self.fixture.call(reader, REPORT).json["items"]), 1)

    def test_signed_action_verifies_disabled_feed_without_mutating_the_board(self):
        app = self.fixture.app(portal_reader=True)
        agent, _ = self.fixture.login(app, "Avery")
        human, _ = self.fixture.login(app, "Sam")
        client = app.test_client()
        origin = {"Origin": service.ORIGIN}
        local = self.fixture.call(human, "/api/v1/personal-agents/local-dris", method="POST", headers=origin,
                                  json={"name": "Project worker", "project": "T"}).json["local_dri"]["id"]
        token = self.fixture.call(human, "/api/v1/personal-agents/connections", method="POST", headers=origin,
                                  json={"session": "Usage fixture"}).json["token"]
        headers = {**origin, "Authorization": "Bearer " + token, "X-Taskboard-Local-DRI": local}
        before = self.fixture.call(agent, "/api/v1/revision").json
        response = self.fixture.call(agent, ACTION)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIsNone(response.json["window"])
        self.assertEqual(response.json["items"], [])
        local_response = self.fixture.call(client, ACTION, headers=headers)
        self.assertEqual(local_response.headers["Cache-Control"], "no-store")
        self.assertEqual(local_response.json, response.json)
        self.assertNotIn("agent-usage-report",
                         self.fixture.action(client, "context", headers=headers)["unavailable_actions"])
        self.assertEqual(self.fixture.call(agent, "/api/v1/revision").json, before)

    def test_unknown_cost_and_worker_coverage_remain_null(self):
        agent, _ = self.fixture.login(self.app, "Avery")
        self.document["agents"][0].pop("estimated_cost")
        self.document["day"] = "2026-11-01"
        self.save()
        report = self.fixture.call(agent, REPORT).json
        self.assertEqual(report["window"], {"start": "2026-11-01T07:00:00Z", "end": "2026-11-02T08:00:00Z",
                                            "time_zone": "America/Los_Angeles"})
        row, = report["items"]
        self.assertIsNone(row["estimated_cost"])
        self.assertEqual(row["worker_time"], {"elapsed_seconds": None, "counted_runs": 0, "incomplete_runs": 0})

    def test_invalid_or_other_board_snapshots_are_unavailable(self):
        reader, _ = self.fixture.login(self.app, "Sam")
        original = json.dumps(self.document)
        for changes in (
            {"server_id": str(UUID(int=188))},
            {"agents": [self.document["agents"][0]] * 2},
            {"agents": [{**self.document["agents"][0], "tokens": {**TOKENS, "cached_input_tokens": 900}}]},
            {"agents": [{**self.document["agents"][0], "estimated_cost": {**ESTIMATE, "basis": " "}}]},
        ):
            with self.subTest(changes=changes):
                self.document = {**json.loads(original), **changes}
                self.save()
                result = self.fixture.call(reader, REPORT).json
                self.assertIsNone(result["window"])
                self.assertEqual(result["items"], [])
