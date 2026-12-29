"""Exercise the service's private board selection without live delivery."""

from contextlib import nullcontext
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

from taskboard_server import managed_ready_service as service
from tasks_storage import ScheduleBoard


SERVER = "12345678-1234-4123-8123-123456789abc"


class ServiceBoardTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.config = self.root / "service"
        self.scope = dict(project=None, recipient=SERVER, client="app", secret=None,
                          goals=True, batches=True, state=str(self.root / "journal"))
        self.enterContext(patch.dict(os.environ, {"TASKS_POSTGRES_DSN": "fixture-dsn"}, clear=True))

    def configure(self, ledger="postgres"):
        self.config.write_text(json.dumps(dict(ledger=ledger, server=SERVER, slug="test",
                                               board_wide=True, scopes=[self.scope])))
        self.config.chmod(0o600)

    def test_direct_service_checks_board_before_starting_workers(self):
        self.configure()
        with patch("tasks_storage.verify_job_ledger") as verify:
            ledger, server, _, _ = service._config(self.config)
            self.assertEqual(ledger, ScheduleBoard(self.config, "fixture-dsn"))
            verify.assert_called_once_with(ledger, server)
            verify.side_effect = ValueError("wrong server")
            with self.assertRaisesRegex(ValueError, "wrong server"):
                service._config(self.config)
            del os.environ["TASKS_POSTGRES_DSN"]
            with self.assertRaises(ValueError):
                service._config(self.config)
        self.config.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "private"):
            service._config(self.config)

    def test_direct_service_stops_all_jobs_when_only_stats_loses_ownership(self):
        self.configure()
        selected = []

        def ownership(ledger, job):
            selected.append(job)
            return nullcontext(lambda: job != "stats")

        def verify(*args, runtime, stats, scheduled_work):
            self.assertIs(runtime, args[6])
            self.assertIs(stats.keywords["runtime"], runtime)
            self.assertIs(scheduled_work.issue.keywords["runtime"], runtime)
            self.assertTrue(runtime.is_set())

        with (patch("tasks_storage.verify_job_ledger"),
              patch("taskboard_server.scheduled_work.ownership", ownership),
              patch.object(service, "worker_runtime"),
              patch.object(service, "require_current_jobs"),
              patch.object(service, "_read_slot_credential"),
              patch.object(service, "serve", side_effect=verify) as serve):
            code = service.command(["--config", str(self.config), "--status", str(self.root / "status"),
                                    "--scheduled-work", "--shared-stats"])
            serve.assert_called_once()
            self.assertEqual(selected, ["schedule", "delivery", "stats"])
            self.assertEqual(code, 1)

    def test_scope_uses_common_host_plan_and_rejects_drift(self):
        self.configure()
        plan = self.root / "plan"
        plan.touch(mode=0o600)
        target = ScheduleBoard(plan, "fixture-dsn")
        self.assertEqual(service._config(self.config, job_board=target)[0], target)
        for different in (plan, ScheduleBoard(plan, "changed")):
            with self.assertRaises(ValueError):
                service._config(self.config, job_board=different)
        self.configure(str(plan))
        self.assertEqual(service._config(self.config)[0], plan)

    def test_board_changed_under_existing_journal_stops_before_delivery(self):
        self.configure()
        with patch("tasks_storage.verify_job_ledger"):
            ledger, server, slug, (enrolled,) = service._config(self.config)
        report, transport = Mock(), Mock()
        saved = dict(ledger="old", board="board", server=server, recipient=SERVER, owner="owner",
                     app="app", stopped="subscription_stopped")
        state = Mock()
        state.execute.return_value.fetchone.return_value = saved
        with (
            patch.object(service, "sender_board", return_value=nullcontext((MagicMock(), "new"))),
            patch.object(service, "locked_state", return_value=nullcontext(state)) as lock,
            patch.object(service.SenderScope, "binding", lambda scope, db: (
                scope.ledger_path, "board", server, SERVER, "owner", "app",
            )),
        ):
            service._run_scope(ledger, server, slug, enrolled, Event(), report, transport, "fixture", Mock())
            lock.assert_called_once_with(enrolled.state, self.config)
            report.assert_called_once_with("failed", reason="journal_setup_failed")
            saved["ledger"] = "new"
            service._run_scope(ledger, server, slug, enrolled, Event(), report, transport, "fixture", Mock())
            report.assert_called_with("subscription_stopped")
        transport.assert_not_called()
