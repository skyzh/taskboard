"""Offline dry run using #1325's squash commit and synthetic GitHub and Pi responses."""

from datetime import datetime
import json
import os
import sys
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from deploy_hosted import deploy_once
from operator_deploy import deployment_layout, run_config
from release_plan import file_hash, write_json
from tasks_release_info import METADATA_NAME
from test_hosted_compatibility import qualify_run
from github_main import newest_checked_commit, require_protected_tip, verify_branch_policy
from release_observation import deployed, eligible


COMMIT = "e7364acd05d2546bff838c9508d57ff21c1b8fd6"
REPO = "skyzh/taskboard"
MANIFEST = "1" * 64
AT = "2026-12-14T00:00:00.125+00:00"
NOW = datetime.fromisoformat("2026-12-14T00:01:00Z")


def responses_for(tip=COMMIT, conclusion="success", check_id=31):
    required = {"Portable checks": 15368, "SQLite and PostgreSQL preference replay": 15368}
    settings = {"repo": REPO, "required_checks": required}
    repo = "/repos/" + REPO
    candidates = [COMMIT] if tip == COMMIT else [tip, COMMIT]
    responses = {
        repo + "/branches/main": {"name": "main", "protected": True, "commit": {"sha": tip}},
        repo + "/rules/branches/main": [
            {"type": "pull_request"},
            {"type": "required_status_checks", "parameters": {"required_status_checks": [
                {"context": name, "integration_id": app} for name, app in required.items()
            ]}},
        ],
        repo + "/actions/workflows/ci.yml/runs?branch=main&event=push&per_page=100": {"workflow_runs": [{
            "head_sha": COMMIT, "event": "push", "head_branch": "main", "head_repository": {"full_name": REPO},
            "id": 11, "status": "completed", "check_suite_id": 21,
        }]},
        repo + f"/commits/{COMMIT}/check-runs?filter=latest&per_page=100": {
            "total_count": 2, "check_runs": [
                {"name": name, "app": {"id": app}, "check_suite": {"id": 21}, "head_sha": COMMIT,
                 "status": "completed", "conclusion": conclusion, "id": check_id + i}
                for i, (name, app) in enumerate(required.items())
            ],
        },
    }
    run = responses[repo + "/actions/workflows/ci.yml/runs?branch=main&event=push&per_page=100"]["workflow_runs"][0]
    portable = responses[repo + f"/commits/{COMMIT}/check-runs?filter=latest&per_page=100"]["check_runs"][0]
    qualify_run(responses, run, portable, "b" * 40)
    return settings, candidates, responses.__getitem__


def select(tip=COMMIT, conclusion="success", check_id=31):
    settings, candidates, read = responses_for(tip, conclusion, check_id)
    gate = newest_checked_commit(settings, candidates, read)
    verify_branch_policy(settings, read, strict=False)
    require_protected_tip(settings, tip, read)
    return eligible(gate, main_tip=tip, candidates=candidates)


def receipt():
    return dict(
        outcome={"status": "released", "candidate": MANIFEST, "active": MANIFEST,
                 "commit": COMMIT, "at": AT, "release_id": f"release-main-{COMMIT}"},
        active={"commit": COMMIT, "manifest": MANIFEST, "deployed_at": AT},
        served={"commit": COMMIT, "deployed_at": AT},
        health={"status": "ok"},
        worker={"manifest": MANIFEST, "commit": COMMIT, "pid": 42, "enrolled": 1, "active": 1,
                "scopes": [{"scope": "board", "recipient": "demo", "status": "idle",
                            "observed_at": "2026-12-14T00:00:11+00:00"}]},
        pid=42, enrollment={(None, "demo")}, board_wide=True, now=NOW,
    )


class ReleaseObservationTest(unittest.TestCase):
    def test_1325_dry_run_separates_selection_from_serving_and_is_replayable(self):
        selected = select()
        self.assertEqual(selected, {"repo": REPO, "condition": "eligible", "commit": COMMIT,
                                    "main_tip": COMMIT, "attempt": "11:21:31:32"})
        proof = receipt()
        live = deployed(selected, **proof)
        self.assertEqual(live, {"repo": REPO, "condition": "deployed", "commit": COMMIT, "main_tip": COMMIT,
                                "attempt": f"release-main-{COMMIT}", "deployed_at": "2026-12-14T00:00:00.125000Z"})
        proof["worker"]["scopes"][0]["observed_at"] = "2026-12-14T00:00:31Z"
        self.assertEqual(deployed(selected, **proof), live)
        proof["outcome"]["release_id"] += "-retry-" + "a" * 32
        self.assertNotEqual(deployed(selected, **proof)["attempt"], live["attempt"])

    def test_pending_tip_rerun_and_failure(self):
        selected = select(tip="f" * 40)
        self.assertEqual(selected["commit"], COMMIT)
        self.assertNotEqual(selected["main_tip"], COMMIT)
        self.assertNotEqual(select(check_id=51)["attempt"], selected["attempt"])
        with self.assertRaises(ValueError):
            select(conclusion="failure")

    def test_reject_failed_stale_or_wrong_service_evidence(self):
        selected = select()
        for key, changes in (
            ("outcome", {"status": "rolled_back"}), ("outcome", {"release_id": "different"}),
            ("health", {"status": "failed"}), ("active", {"manifest": "2" * 64}),
            ("served", {"commit": "f" * 40}), ("served", {"deployed_at": "2026-12-13T23:55:00Z"}),
            ("worker", {"pid": 99}), ("worker", {"commit": None}), ("worker", {"scopes": []}),
            ("scope", {"status": "starting"}), ("scope", {"status": "retrying"}), ("scope", {"status": "waiting"}),
            ("scope", {"observed_at": "2026-12-13T23:00:00Z"}), ("scope", {"recipient": "other"}),
        ):
            with self.subTest(key=key, changes=changes), self.assertRaises(ValueError):
                proof = receipt()
                record = proof["worker"]["scopes"][0] if key == "scope" else proof[key]
                record.update(changes)
                deployed(selected, **proof)


class OperatorHookTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        for folder in ("current", "releases", "backups", "results"):
            (root / folder).mkdir()
        (root / "ledger").touch()
        github, _, self.read = responses_for()
        self.config = {
            "operator_uid": os.getuid(), "github": github, "repo": root, "ci_state": root, "queue": root,
            "current": root / "current", "releases": root / "releases", "ledger": root / "ledger",
            "backups": root / "backups", "lock": root / "lock", "mount": "https://example.test/tasks/",
            "notification_worker": {"unit": "demo.service", "scope_config": root / "scopes", "status": root / "worker"},
        }
        clock = self.enterContext(patch("release_observation.datetime", wraps=datetime))
        clock.now.return_value = NOW
        self.proof = receipt()
        write_json(root / "scopes", {"board_wide": True, "scopes": [{"recipient": "demo"}]})
        write_json(root / "worker", self.proof["worker"])
        write_json(root / "releases" / METADATA_NAME, self.proof["active"])
        write_json(root / "results" / f"release-main-{COMMIT}.json", self.proof["outcome"])
        self.enterContext(patch.dict(os.environ, {"TASKS_PROJECT_EXTENSIONS": "{}"}))
        self.active = self.enterContext(patch("deploy_hosted.release_info", return_value={"commit": "a" * 40}))
        self.enterContext(patch("deploy_hosted.forward_main_commits", return_value=[COMMIT, "b" * 40]))
        self.deploy = self.enterContext(patch("deploy_hosted.deploy_changed", return_value=self.proof["outcome"]))
        self.mount = self.enterContext(patch("release_observation.read_mount_status",
                                             return_value=(self.proof["served"], self.proof["health"])))
        self.sent = []

        def run(command, **kwargs):
            if command[0] == "systemctl":
                self.assertEqual(command[2], "show")
                return CompletedProcess(command, 0, stdout="42\n")
            self.assertEqual(command[2:6], [root / "current/tasks", "--db", root / "ledger", "release-observation"])
            self.sent.append(json.loads(command[-1].read_text()))
            return CompletedProcess(command, 0)

        self.enterContext(patch("release_observation.subprocess.run", side_effect=run))

    def tick(self):
        return deploy_once(self.config, read=self.read, fetch=lambda *_: None, newest_checked_main=True)["status"]

    def test_suspended_timer_reloads_disabled_reporting_and_keeps_release(self):
        path = self.config["ci_state"] / "operator.json"
        write_json(path, {"release_observations": False})
        for stale in ({"release_observations": True}, {"deployment_trial": {"path": "revoked"}}):
            with patch.dict(self.config, stale), patch("sys.stderr.write"):
                result = deploy_once(self.config, config_path=path, read=self.read, fetch=lambda *_: None,
                                     newest_checked_main=True)
            self.assertEqual(result["status"], "released")
            self.assertFalse(self.sent)
            self.assertFalse((path.parent / "hosted-deployments/pending-deployment-observation.json").exists())
        self.mount.assert_not_called()

    def test_trial_never_reports_eligibility_or_saves_generic_pending(self):
        self.config["deployment_trial"] = {}
        with patch("deploy_hosted.observe_trial") as hook:
            self.assertEqual(self.tick(), "released")
            hook.assert_called_once()
        self.assertFalse(self.sent)
        self.assertFalse((self.config["ci_state"] / "hosted-deployments/pending-deployment-observation.json").exists())

    def test_default_is_inert_and_rollback_only_observes_eligibility(self):
        self.assertEqual(self.tick(), "released")
        self.assertFalse(self.sent)
        self.config["release_observations"] = True
        self.deploy.return_value = {"status": "rolled_back"}
        self.assertEqual(self.tick(), "rolled_back")
        self.assertEqual([item["condition"] for item in self.sent], ["eligible"])
        self.active.return_value = {"commit": COMMIT}
        self.assertEqual(self.tick(), "unchanged")
        self.mount.assert_not_called()

    def test_checked_selection_then_retry_health_on_existing_timer_without_redeployment(self):
        self.config["release_observations"] = True
        self.assertEqual(self.tick(), "released")
        self.assertEqual([item["condition"] for item in self.sent], ["eligible"])
        self.active.return_value = {"commit": COMMIT}
        self.mount.side_effect = [ValueError("private failure"), self.mount.return_value]
        with patch("sys.stderr.write") as log:
            self.assertEqual(self.tick(), "unchanged")
            self.assertNotIn("private failure", str(log.call_args_list))
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.tick(), "unchanged")
        self.assertEqual(self.tick(), "unchanged")
        self.assertEqual([item["condition"] for item in self.sent], ["eligible", "deployed"])
        for item in self.sent:
            self.assertEqual(item["ancestors"], ["b" * 40])
            self.assertTrue(item["observed_at"].endswith("Z"))
        self.deploy.assert_called_once()
        self.assertEqual(self.mount.call_count, 2)

    def independent_sender(self):
        from test_select_fallback import FallbackTest

        root = self.config["ci_state"]
        self.config.pop("notification_worker")
        self.config["slots"] = {"python": sys.executable}
        sender = FallbackTest()
        self.addCleanup(sender.doCleanups)
        sender.layout = deployment_layout(self.config)
        sender.results = root / "results"
        sender.case = SimpleNamespace(settings=self.config["slots"])
        sender.args = []
        with patch("test_select_fallback.AT", "2026-12-13T00:00:00Z"):
            sender.set_up_worker(root)
        clock = self.enterContext(patch("fallback_worker.datetime", wraps=datetime))
        clock.now.return_value = NOW
        for row in sender.snapshot["scopes"]:
            row["observed_at"] = "2026-12-14T00:00:11Z"
        self.save_status(sender)
        self.config["release_observation_worker"] = {
            "plan": str(sender.plan_path), "sha256": file_hash(sender.plan_path),
        }
        return sender

    def save_status(self, sender):
        write_json(sender.status, sender.snapshot)
        os.utime(sender.status, (NOW.timestamp(), NOW.timestamp()))

    def test_independent_sender_is_read_only_and_does_not_enable_reporting(self):
        sender = self.independent_sender()
        self.assertEqual(self.tick(), "released")
        self.assertFalse(self.sent)
        self.mount.assert_not_called()
        self.config["notification_worker"] = {k: sender.plan[k] for k in ("unit", "status", "scope_config")}
        with self.assertRaisesRegex(ValueError, "independent worker observation"):
            run_config(self.config, None, run=self.fail)

    def test_independent_sender_requires_every_pinned_scope_after_release(self):
        sender = self.independent_sender()
        self.config["release_observations"] = True
        self.assertEqual(self.tick(), "released")
        self.active.return_value = {"commit": COMMIT}
        pending = self.config["ci_state"] / "hosted-deployments" / "pending-deployment-observation.json"

        def refused():
            with patch("sys.stderr.write") as log:
                self.assertEqual(self.tick(), "unchanged")
                self.assertIn("observe_deployment failed", str(log.call_args_list))
                self.assertNotIn("fictional-", str(log.call_args_list))
            self.assertTrue(pending.exists())
            self.assertEqual([item["condition"] for item in self.sent], ["eligible"])

        final = sender.snapshot["scopes"][-1]
        for record, changes in (
            (final, {"observed_at": AT}), (final, {"observed_at": "2026-12-14T00:00:00Z"}),
            (final, {"observed_at": "2026-12-14T00:01:01Z"}), (final, {"status": "retrying"}),
            (final, {"recipient": "other"}), (sender.snapshot, {"active": 16}),
            (sender.snapshot, {"commit": COMMIT, "manifest": MANIFEST}),
        ):
            with self.subTest(changes=changes), patch.dict(record, changes):
                self.save_status(sender)
                refused()
        self.save_status(sender)
        for record, changes in (
            (sender.props, {"InvocationID": "2" * 32}), (sender.props, {"ExecStart": "unavailable"}),
            (self.proof["health"], {"status": "failed"}), (self.proof["served"], {"commit": "e" * 40}),
            (self.proof["served"], {"deployed_at": "2026-12-14T00:00:10Z"}),
            (self.config, {"notification_worker": {}}),
        ):
            with self.subTest(changes=changes), patch.dict(record, changes):
                refused()
        with patch.object(sender, "locks", sender.locks[:-1]):
            refused()
        sender.plan_path.unlink()
        refused()
        write_json(sender.plan_path, {**sender.plan, "max_scope_seconds": 180})
        refused()
        write_json(sender.plan_path, sender.plan)
        self.assertEqual(self.tick(), "unchanged")
        self.assertFalse(pending.exists())
        self.assertEqual(self.tick(), "unchanged")
        self.assertEqual([item["condition"] for item in self.sent], ["eligible", "deployed"])
        self.assertEqual(self.sent[-1]["commit"], COMMIT)
        self.assertNotIn("fictional-", json.dumps(self.sent))
        self.assertNotIn(sender.plan["commit"], json.dumps(self.sent))
        self.assertEqual(json.loads(sender.status.read_text()), sender.snapshot)
        self.deploy.assert_called_once()

    def test_smaller_internally_consistent_sender_is_not_the_approved_roster(self):
        from fallback_worker import worker_matches

        sender = self.independent_sender()
        scopes = json.loads(sender.scopes.read_text())
        scopes["scopes"].pop()
        write_json(sender.scopes, scopes)
        sender.snapshot.update(active=16, enrolled=16)
        sender.snapshot["scopes"].pop()
        self.save_status(sender)
        sender.plan.update(enrolled=16, scope_sha256=file_hash(sender.scopes))
        write_json(sender.plan_path, sender.plan)
        self.config["release_observation_worker"]["sha256"] = file_hash(sender.plan_path)
        self.assertTrue(worker_matches(self.config, sender.layout, sender.plan))
        self.config["release_observations"] = True
        self.assertEqual(self.tick(), "released")
        self.active.return_value = {"commit": COMMIT}
        with patch("sys.stderr.write") as log:
            self.assertEqual(self.tick(), "unchanged")
            self.assertIn("observe_deployment failed", str(log.call_args_list))
        self.assertEqual([item["condition"] for item in self.sent], ["eligible"])
