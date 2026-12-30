"""Match a completed deployment to the running release and its board-wide workers."""

from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID

from taskboard_server.completed_release import consume, observation
from tasks_release_info import METADATA_NAME


SHA = "a" * 40
OTHER = "b" * 40
DEPLOYED = "2026-12-01T10:01:00Z"
NOW = "2026-12-01T10:01:10Z"


class CompletedReleaseTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.directory = root / "receipts"
        self.directory.mkdir()
        manifest = b"fixture release"
        digest = sha256(manifest).hexdigest()
        self.release = root / "releases" / digest
        self.release.mkdir(parents=True)
        (self.release / "SHA256SUMS").write_bytes(manifest)
        self.active = dict(manifest=digest, commit=SHA, built_at="2026-12-01T10:00:10Z", deployed_at=DEPLOYED)
        self.outcome = dict(status="released", release_id="release-main-" + SHA, commit=SHA,
                            candidate=digest, active=digest, at=DEPLOYED)
        self.hosted = dict(github=dict(repo="example/board", commit=SHA, main_tip=SHA),
                           build=dict(commit=SHA, candidate=digest),
                           preparation_started_at="2026-12-01T10:00:00+00:00")
        self.now = datetime.fromisoformat(NOW)
        states = ("idle", "awaiting_idle", "accepted", "already_accepted")
        rows = [dict(recipient=str(UUID(int=n)), scope="board", status=state, reason=None,
                     observed_at=self.now.isoformat()) for n, state in enumerate(states, 1)]
        self.recipients = {row["recipient"] for row in rows}
        self.status = dict(pid=os.getpid(), manifest=digest, commit=SHA, enrolled=len(rows), active=len(rows),
                           scopes=rows, scheduled_work={"full": {"status": "completed"}})

    def observe(self):
        (self.release.parent / METADATA_NAME).write_text(json.dumps(self.active))
        (self.directory / "outcome.json").write_text(json.dumps(self.outcome))
        (self.directory / "hosted.json").write_text(json.dumps(self.hosted))
        return observation(self.directory, self.release, self.status, self.recipients, self.now)

    def test_exact_deployment_and_normalized_start(self):
        item, started_at = self.observe()
        self.assertEqual(started_at, "2026-12-01T10:00:00Z")
        self.assertEqual(item, dict(repo="example/board", commit=SHA, main_tip=SHA, condition="deployed",
                                    attempt="release-main-" + SHA, ancestors=[], deployed_at=DEPLOYED,
                                    observed_at=NOW))

    def reject_changes(self, record, **changes):
        for field, value in changes.items():
            with self.subTest(field=field, value=value), patch.dict(record, {field: value}), self.assertRaises(ValueError):
                self.observe()

    def test_receipts_must_describe_the_same_successful_release(self):
        self.reject_changes(self.outcome, status="fix_forward", release_id="release-main-" + OTHER,
                            commit=OTHER, candidate="d" * 64, active="d" * 64, at=NOW)
        self.reject_changes(self.hosted["github"], commit=OTHER, main_tip=OTHER)
        self.reject_changes(self.hosted["build"], commit=OTHER, candidate="d" * 64)
        self.reject_changes(self.hosted, preparation_started_at=self.now.isoformat())
        self.reject_changes(self.active, commit=OTHER, deployed_at=NOW)
        (self.release / "SHA256SUMS").write_bytes(b"changed release")
        with self.assertRaises(ValueError):
            self.observe()

    def test_all_enrolled_recipients_must_be_healthy_on_the_running_owner(self):
        rows = self.status["scopes"]
        self.reject_changes(self.status, pid=os.getpid() + 1, manifest="d" * 64, commit=OTHER,
                            enrolled=3, active=3, scopes=rows[:-1])
        self.reject_changes(self.status["scheduled_work"]["full"], status="failed")
        self.reject_changes(rows[0], recipient=str(UUID(int=99)), scope="project", reason="journal_setup_failed")
        for state in ("starting", "retrying", "failed", "subscription_stopped"):
            self.reject_changes(rows[0], status=state)
        for at in ("2026-12-01T10:00:59+00:00", "2026-12-01T10:01:11+00:00"):
            self.reject_changes(rows[0], observed_at=at)
        self.reject_changes(rows[0], recipient=rows[1]["recipient"])

    def test_consumer_retries_missing_evidence_then_stops_after_one_transaction(self):
        self.observe()
        path = self.directory / "status"
        stop, runtime = MagicMock(), MagicMock()
        stop.is_set.return_value = False

        def wait(seconds):
            if stop.wait.call_count == 2:
                path.write_text(json.dumps(self.status))
            return stop.wait.call_count > 2

        stop.wait.side_effect = wait
        with (patch("taskboard_server.completed_release.write") as write,
              patch("tasks_release_watches.apply_completed") as apply):
            consume(self.directory, self.release, path, self.recipients, runtime, stop)
        db = runtime.connection.return_value.__enter__.return_value
        write.assert_called_once_with(db)
        apply.assert_called_once()
        self.assertEqual(apply.call_args.args[2]["commit"], SHA)
        self.assertEqual(apply.call_args.kwargs["started_at"], "2026-12-01T10:00:00Z")
        self.assertEqual(stop.wait.call_count, 2)
