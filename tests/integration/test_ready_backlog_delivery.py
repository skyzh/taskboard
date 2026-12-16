"""Exercise Ready backlog delivery with the existing ledger and a fictional transport."""

from argparse import Namespace
from contextlib import closing
import json
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import tasks_app_wake_activity as app_wake_activity
import tasks_core as ledger
import tasks_projects as projects
from taskboard_server.ready_backlog_delivery import ReadyBacklogDelivery
from tasks_queries import BoardQueries
from tasks_ring1 import mark_private
from tasks_storage import write
import test_tasks_service as fixtures


class ReadyBacklogDeliveryTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        case = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(case.doCleanups)
        case.setUp()
        app = case.app(portal_reader=True)
        _, self.agent = case.login(app, "Avery")
        _, outsider = case.login(app, "Blake")
        self.db = self.enterContext(closing(case.connect()))
        with write(self.db):
            projects.register(self.db, "OPS", "Visible Operations", self.agent)
            projects.register(self.db, "LAB", "Restricted Operations", outsider)
            mark_private(self.db, "LAB", [outsider])
        self.state = self.enterContext(closing(sqlite3.connect(":memory:")))
        self.saved = {"board": fixtures.ORIGIN + fixtures.BASE, "owner": self.agent}
        self.now = 1_900_000_000
        self.config = {"T": {"ready_backlog_enabled": True, "ready_backlog_threshold": 3}}
        self.grant = Mock()
        self.grant.token.return_value = "fictional-token"
        self.grant.event_transport.return_value = (202, {"status": "queued"})
        self.sender = SimpleNamespace(
            db=self.db, state=self.state, scope=SimpleNamespace(board_wide=True), grant=self.grant,
            clock=lambda: self.now, stop_requested=lambda: False, app_delivery="inbox",
            idle_gate=Mock(), paused_project=Mock(return_value=None),
            _check_subscription=Mock(), _check_history=Mock(), _check_app_delivery_pause=Mock(),
        )
        self.delivery = ReadyBacklogDelivery(self.sender, self.effective)

    def effective(self, db, project):
        self.assertIs(db, self.db)
        return self.config.get(project, {"ready_backlog_enabled": True, "ready_backlog_threshold": 3})

    def ticket(self, project):
        with write(self.db):
            return ledger.create_task_record(
                self.db, Namespace(title="Fictional work", dri=self.agent, brief="", project=project,
                                   by=self.agent, step="Check the fixture."), [], state="ready",
                at="2030-01-02T03:04:06Z",
            )

    def wire(self, index):
        call = self.grant.event_transport.call_args_list[index]
        self.assertTrue(call.kwargs["isolated_retry"])
        return json.loads(call.args[0].data)

    def test_project_pause_after_selection_preserves_other_backlogs(self):
        for _ in range(4):
            self.ticket("T")
        def pause_during_exchange(**kwargs):
            self.sender.paused_project.return_value = "T"
            return "fictional-token"

        self.grant.token.side_effect = pause_during_exchange
        self.delivery.tick(self.saved)
        self.grant.event_transport.assert_not_called()
        self.grant.token.side_effect = None
        for _ in range(4):
            self.ticket("OPS")
        self.delivery.tick(self.saved)
        self.assertEqual(self.grant.event_transport.call_count, 1)
        self.assertEqual(self.state.execute(
            "SELECT project FROM ready_backlog_episodes WHERE accepted = 1"
        ).fetchall(), [("OPS",)])
        self.sender.paused_project.return_value = None
        self.delivery.tick(self.saved)
        self.delivery.tick(self.saved)
        self.assertEqual(self.grant.event_transport.call_count, 2)

    def test_default_boundary_again_after_rearm_and_working_recipient(self):
        for _ in range(3):
            self.ticket("T")
        self.delivery.tick(self.saved)
        self.grant.event_transport.assert_not_called()

        fourth = self.ticket("T")
        self.delivery.tick(self.saved)
        self.delivery.tick(self.saved)
        self.assertEqual(self.grant.event_transport.call_count, 1)
        first = self.wire(0)
        self.assertEqual(first["delivery"], "wake")
        self.assertIn("batch related tickets", first["summary"])
        self.sender.idle_gate.assert_not_called()

        with write(self.db):
            ledger.record(self.db, fourth, "start", self.agent, "in_progress", "Working.", None, [],
                          at="2030-01-02T03:05:00Z")
        self.sender.paused_project.return_value = "T"
        self.delivery.tick(self.saved)
        self.assertEqual(self.grant.event_transport.call_count, 1)
        self.sender.paused_project.return_value = None
        self.ticket("T")
        self.delivery.tick(self.saved)
        self.assertEqual(self.grant.event_transport.call_count, 2)
        self.assertNotEqual(self.wire(1)["externalEventId"], first["externalEventId"])

    def test_transport_retry_keeps_the_exact_episode_document_and_settings_are_rechecked(self):
        for _ in range(4):
            self.ticket("T")
        self.grant.event_transport.side_effect = [OSError, (200, {"deduped": True})]
        self.delivery.tick(self.saved)
        self.now += 300
        self.config["T"]["ready_backlog_enabled"] = False
        self.delivery.tick(self.saved)
        self.assertEqual(self.grant.event_transport.call_count, 1)
        self.config["T"]["ready_backlog_enabled"] = True
        self.delivery.tick(self.saved)
        self.assertEqual(self.wire(0), self.wire(1))
        self.assertEqual(self.grant.event_transport.call_count, 2)

    def test_delivery_rechecks_enabled_after_acquiring_a_grant(self):
        for _ in range(4):
            self.ticket("T")

        def change_settings(**_options):
            self.config["T"]["ready_backlog_enabled"] = False
            return "fictional-token"

        self.grant.token.side_effect = change_settings
        self.delivery.tick(self.saved)
        self.grant.event_transport.assert_not_called()

    def test_existing_project_pause_holds_the_episode_until_recovery(self):
        for _ in range(4):
            self.ticket("T")
        with write(self.db):
            for number in range(app_wake_activity.LIMIT):
                app_wake_activity.record_acceptance(
                    self.db, self.agent, "T", f"fixture-wake-{number}", "2030-01-02T03:05:00Z",
                )
        self.delivery.tick(self.saved)
        self.grant.event_transport.assert_not_called()
        with write(self.db):
            self.assertTrue(app_wake_activity.operator_resume(
                self.db, self.agent, "T", "2030-01-02T03:05:01Z",
            ))
        self.delivery.tick(self.saved)
        self.grant.event_transport.assert_called_once()

    def test_count_has_no_page_truncation_and_respects_project_visibility(self):
        for _ in range(52):
            self.ticket("T")
        for _ in range(4):
            self.ticket("LAB")
        board = BoardQueries(self.db, self.saved["board"], principal=self.agent)
        self.assertEqual(board.owned_ready_counts(self.agent, at="2030-01-02T03:06:00Z"), {"T": 52})
        self.assertEqual(board.owned_ready_counts(self.agent, at="2030-01-02T03:06:00Z", project="LAB"), {})
        self.delivery.tick(self.saved)
        self.assertEqual(self.grant.event_transport.call_count, 1)
