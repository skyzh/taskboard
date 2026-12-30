"""Check the local main gate and operator handoff with disposable inputs."""

from contextlib import closing, redirect_stdout
from email.message import Message
from hashlib import sha256
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import operator_deploy
import test_ci_watch
from test_hosted_compatibility import qualify_run
from test_release_plan import release_board
from deploy_hosted import deploy_once, git_main_tip, main as deploy_hosted_main, matching_public_runtime
from deploy_main import run_main
from github_main import GitHubRateLimited, read_github, respect_rate_limit
from operator_deploy import (
    checked_main_receipt, project_checked_main, read_main_state, receive_checked_main,
)
from release_plan import ReleaseLayout, ReleaseRejected, copy_release, file_hash, release_lock, verify_manifest
from tasks_github_auth import GitHubRequestBudgetDeferred, read_github_token, shared_github_rest_budget
from tasks_release_info import METADATA_NAME, release_info
from verify_pi_browser_archives import CHROMIUM_VERSION
from watch_main_ci import ACTIONS, API, REPO, WORKFLOW, main as main_ci, poll, public_github_read


class MainReleaseTest(unittest.TestCase):
    def test_wrong_operator_is_rejected_before_release_or_worker_setup(self):
        with patch("os.getuid", return_value=1), patch("operator_deploy.deployment_layout") as layout:
            for uid in (None, True, "1", 2):
                config = {"operator_uid": uid}
                with self.subTest(uid=uid):
                    for action in (deploy_once, lambda data: operator_deploy.run_config(data, None)):
                        with self.assertRaisesRegex(ValueError, "authorized Taskboard service account"):
                            action(config)
                    args = ["operator", "--config", "fixture", "--run-notification-worker", "scope", "status"]
                    with patch.object(sys, "argv", args), patch("operator_deploy.read_operator_config", return_value=config), \
                            patch("sys.stderr", new_callable=StringIO) as errors, self.assertRaises(SystemExit) as exit_code:
                        operator_deploy.main()
                    self.assertEqual(exit_code.exception.code, 1)
                    self.assertIn("authorized Taskboard service account", errors.getvalue())
            layout.assert_not_called()

    def test_shared_budget_accounts_for_authenticated_and_anonymous_deploy_requests(self):
        limiter = Mock()
        with patch("github_main.shared_github_rest_budget", return_value=limiter), patch("github_main.build_opener") as opener:
            for token in (None, "fixture_token"):
                opener.return_value.open.return_value = BytesIO(b'{"ok":true}')
                self.assertEqual(read_github("/fixture", token=token), {"ok": True})
                limiter.reserve.assert_called_with("deploy", authenticated=token is not None)
            self.assertEqual(opener.return_value.open.call_count, 2)
            opener.reset_mock()
            limiter.reserve.side_effect = GitHubRequestBudgetDeferred("github_shared_budget_exhausted", 1300)
            with self.assertRaises(GitHubRequestBudgetDeferred):
                read_github("/fixture")
            opener.assert_not_called()

    def test_checked_deploy_defers_when_the_full_shared_ledger_is_moved(self):
        layout, active = self.prepare_target()
        token_file = self.root / "github-token"
        token_file.touch(mode=0o600)
        token_file.write_text("fixture_token\n", encoding="utf-8")
        self.config["github"] = {"repo": "fixture/taskboard", "token_file": str(token_file)}
        mounted = layout.current.resolve()
        (mounted.parent / METADATA_NAME).write_text(json.dumps({
            "commit": active,
            "manifest": file_hash(mounted / "SHA256SUMS"),
            "built_at": "2026-11-28T07:00:00Z",
            "deployed_at": "2026-11-28T08:00:00Z",
        }))
        directory = self.root / ".local/state/taskboard"
        directory.mkdir(mode=0o700, parents=True)
        ledger = directory / "github-rest-budget.sqlite3"
        ledger.touch(mode=0o600)
        (directory / "github-rest-budget.enabled").touch(mode=0o600)
        operate = Mock()
        with (patch.object(Path, "home", return_value=self.root),
              patch("github_main.build_opener") as deploy, patch("github_main.urlopen") as anonymous):
            shared_github_rest_budget().reserve("deploy", authenticated=True)
            with closing(sqlite3.connect(ledger)) as db, db:
                db.executemany("INSERT INTO github_rest_attempts VALUES (?, 'deploy', 0)", [(time.time(),)] * 999)
            exhausted = deploy_once(self.config, operate=operate, newest_checked_main=True)
            self.assertEqual(exhausted["reason"], "github_shared_budget_exhausted")
            self.assertIsNotNone(exhausted["retry_at"])

            ledger.rename(directory / "retained.sqlite3")
            result = deploy_once(self.config, operate=operate, newest_checked_main=True)
            self.assertEqual(result, {"commit": active, "status": "rate-limited",
                                      "reason": "github_shared_budget_unavailable", "retry_at": None})
            deploy.assert_not_called()
            anonymous.assert_not_called()
        self.assertFalse(ledger.exists())
        self.assertEqual(release_info(layout.current)["commit"], active)
        self.assertFalse((self.ci.state / "hosted-deployments/github-rate-limit.json").exists())
        operate.assert_not_called()

    def setUp(self):
        self.ci = test_ci_watch.LocalCITest()
        self.ci.setUp()
        self.addCleanup(self.ci.doCleanups)
        self.root = self.ci.root.resolve()
        self.config = {
            "repo": str(self.ci.repo), "ci_state": str(self.ci.state),
            "queue": str(self.root / "queue"), "mount": "https://example.test/tasks/",
        }
        self.logs = []

    def activity(self, action, params, *, write=False):
        if action == "context":
            return {"actor": {"id": "operator"}, "board": self.config["mount"]}
        if action == "task-activity":
            return {"items": self.logs, "next_cursor": None}
        self.assertEqual((action, write), ("record-activity", True))
        self.logs.append({"id": 1 + len(self.logs), "actor": "operator", "action": "log", "details": params["details"]})
        return {"receipt": "Activity logged"}

    def test_failed_ci_records_activity_without_contacting_pi(self):
        self.ci.write("test_sample.py", "raise RuntimeError('Intentional CI failure')")
        commit = self.ci.commit("Break the test fixture")
        self.ci.check()
        remote = Mock()
        outcome = run_main(self.config, commit, sys.executable, remote, self.activity)
        remote.assert_not_called()
        self.assertEqual((outcome["commit"], outcome["status"], outcome["reason_code"]),
                         (commit, "rejected", "ci"))
        self.assertEqual(outcome["evidence"]["ci"]["checks"]["python"]["status"], "fail")
        self.assertIsNone(outcome["candidate"])
        self.assertIsNone(outcome["projection"])
        self.assertEqual(json.loads(self.logs[0]["details"])["commit"], commit)

    def prepare_target(self):
        before = self.ci.check()["candidate"]
        releases, backups = self.root / "releases", self.root / "backups"
        original = releases / before
        original.mkdir(parents=True)
        backups.mkdir()
        copy_release(self.ci.state / "artifacts" / before, original, before)
        current = self.root / "current"
        current.symlink_to(original)
        ledger = self.root / "fixture.sqlite3"
        with closing(sqlite3.connect(ledger)) as db, db:
            db.execute("CREATE TABLE evidence (name TEXT)")
            db.execute("INSERT INTO evidence VALUES ('Preserve the fixture')")
        layout = ReleaseLayout(current, releases, ledger, backups, self.root / "lock")
        policy = self.root / "policy.json"
        policy.write_text("{}")
        self.config.update(
            predecessor=str(original), compatibility_policy=str(policy), operator_uid=os.getuid(),
            current=str(current), releases=str(releases), ledger=str(ledger),
            backups=str(backups), lock=str(layout.lock),
        )
        return layout, before

    def test_lost_reply_recovers_after_main_advances_and_next_release_reuses_the_config(self):
        layout, before = self.prepare_target()
        current, backups = layout.current, layout.backups
        self.ci.write("web/src/title.txt", "Verified main page")
        commit = self.ci.commit("Change the fixture app")
        restarts, transfers, projections = [], [], []

        def remote(args, *, archive=None):
            selected, action = args[1:3]
            if action == "--read-state":
                return read_main_state(self.config, layout, selected)
            if action == "--activity-url":
                projections.append(args)
                if len(projections) == 1:
                    raise OSError("The projection connection closed")
                return {"release_id": "release-main-" + selected, "status": "released"}
            self.assertEqual(action, "--candidate")
            candidate, base = args[3], args[5]
            transfers.append((selected, candidate, base))
            with archive.open("rb") as source:
                outcome = receive_checked_main(
                    self.config, layout, selected, candidate, base, source, lambda *_: [{
                        "schema_version": 1, "status": "pass", "manifest_sha256": candidate,
                        "checks": [{"status": "pass"}],
                    }], lambda: restarts.append(True),
                    lambda expected: file_hash(current / "SHA256SUMS") == expected,
                )
            if len(transfers) == 1:
                raise OSError("The release reply was lost after the switch")
            return outcome

        with self.assertRaises(FileNotFoundError):
            run_main(self.config, commit, sys.executable, Mock(), self.activity)
        self.ci.check()
        with patch("release_compatibility.run_matrix", side_effect=AssertionError("CI only")):
            with self.assertRaisesRegex(OSError, "reply was lost"):
                run_main(self.config, commit, sys.executable, remote, self.activity)
            self.ci.write("web/src/title.txt", "Second verified page")
            next_commit = self.ci.commit("Advance main before the previous reply is recovered")
            with self.assertRaisesRegex(OSError, "projection connection closed"):
                run_main(self.config, commit, sys.executable, remote, self.activity)
            first = run_main(self.config, commit, sys.executable, remote, self.activity)
            self.ci.check()
            second = run_main(self.config, next_commit, sys.executable, remote, self.activity)
            candidate = second["evidence"]["ci"]["candidate"]
            self.assertEqual(second["evidence"]["compatibility"],
                             {"source": "ci", "candidate": candidate, "base": first["candidate"]})
        self.assertEqual(first["status"], second["status"])
        self.assertEqual(second["status"], "released")
        self.assertEqual(second["active"], candidate)
        self.assertEqual(transfers, [(commit, first["candidate"], before), (next_commit, candidate, first["candidate"])])
        self.assertEqual(restarts, [True, True])
        self.assertEqual(len(self.logs), 2)
        self.assertEqual(projections[0], projections[1])
        self.assertEqual(projections[1][-1], first["activity_url"])
        with closing(sqlite3.connect(backups / second["backup"])) as saved:
            self.assertEqual(saved.execute("SELECT name FROM evidence").fetchone()[0], "Preserve the fixture")

    def github_responses(self, commit):
        names = {"Portable checks": 10, "SQLite and PostgreSQL preference replay": 10}
        self.config["github"] = {"repo": "fixture/taskboard", "required_checks": names}
        path = "/repos/fixture/taskboard"
        checks = [{"name": name, "id": number, "app": {"id": app_id}, "head_sha": commit,
                   "status": "completed", "conclusion": "success", "completed_at": "2026-11-27T21:51:01Z"}
                  for number, (name, app_id) in enumerate(names.items(), start=1)]
        return {
            path + "/branches/main": {"name": "main", "commit": {"sha": commit}, "protected": True},
            path + "/rules/branches/main": [
                {"type": "pull_request"}, {"type": "required_status_checks", "parameters": {
                    "strict_required_status_checks_policy": True,
                    "required_status_checks": [{"context": name, "integration_id": app_id}
                                               for name, app_id in names.items()],
                }},
            ],
            f"{path}/commits/{commit}/check-runs?filter=latest&per_page=100": {
                "total_count": len(checks), "check_runs": checks,
            },
        }

    def test_writer_host_reaches_attended_dispatch(self):
        self.prepare_target()
        self.github_responses("c" * 40)
        host = object()
        operate = Mock()
        with patch("deploy_hosted.deploy_changed", return_value={"status": "released"}) as deploy:
            deploy_once(self.config, tip=lambda _: "c" * 40, read=self.fail, operate=operate,
                        trust_protected_merge=True, writer_host=host)
        deploy.call_args.kwargs["operate"]()
        operate.assert_called_once_with(writer_host=host)

    def test_checked_main_poll_uses_newest_eligible_first_parent_with_exact_push_suite(self):
        active = self.ci.check()["commit"]
        layout, base = self.prepare_target()
        (layout.releases / METADATA_NAME).write_text(json.dumps({
            "manifest": base, "commit": active, "built_at": "2026-11-27T21:00:00Z",
            "deployed_at": "2026-11-27T21:01:00Z",
        }))
        commits = []
        for change in ("eligible", "failed", "pending"):
            self.ci.write("web/src/title.txt", change)
            commits.append(self.ci.commit(change))
        eligible, failed, tip = commits
        repo = "/repos/fixture/taskboard"
        checks_path = "/check-runs?filter=latest&per_page=100"
        responses = self.github_responses(tip)
        responses[repo + "/rules/branches/main"][1]["parameters"]["strict_required_status_checks_policy"] = False
        for index, commit in enumerate(commits, start=1):
            check_url = f"{repo}/commits/{commit}{checks_path}"
            page = self.github_responses(commit)[check_url]
            for check in page["check_runs"]:
                check["check_suite"] = {"id": index}
            responses[check_url] = page
        responses[f"{repo}/commits/{failed}{checks_path}"]["check_runs"][0]["conclusion"] = "failure"
        runs = [{"id": index, "head_sha": commit, "event": "push", "head_branch": "main",
                 "head_repository": {"full_name": "fixture/taskboard"}, "check_suite_id": index,
                 "status": "in_progress" if commit == tip else "completed"}
                for index, commit in enumerate(commits, start=1)]
        responses[repo + "/actions/workflows/ci.yml/runs?branch=main&event=push&per_page=100"] = {"workflow_runs": runs}
        portable = responses[f"{repo}/commits/{eligible}{checks_path}"]["check_runs"][0]
        qualify_run(responses, runs[0], portable, active)
        runs[1]["conclusion"] = "failure"
        read, fetch, operate = Mock(side_effect=responses.__getitem__), Mock(), Mock()
        with patch("deploy_hosted.deploy_changed", return_value={"commit": eligible, "status": "released"}) as deploy:
            host = object()
            result = deploy_once(self.config, read=read, fetch=fetch, operate=operate, newest_checked_main=True,
                                 writer_host=host)
        self.assertIs(deploy.call_args.kwargs["operate"].keywords["writer_host"], host)
        self.assertEqual(result["commit"], eligible)
        fetch.assert_called_once_with(Path(self.config["repo"]), self.config["github"], tip)
        self.assertEqual(deploy.call_args.args[3], eligible)
        self.assertEqual(deploy.call_args.kwargs["protected_main"], tip)
        self.assertEqual(deploy.call_args.kwargs["checked_main_gate"]["check_suite_id"], 1)
        self.assertNotIn(f"{repo}/commits/{tip}{checks_path}", [call.args[0] for call in read.call_args_list])

        responses[f"{repo}/commits/{eligible}{checks_path}"]["check_runs"][0]["check_suite"] = {"id": 99}
        with patch("deploy_hosted.deploy_changed") as deploy:
            self.assertEqual(deploy_once(self.config, read=read, fetch=Mock(), operate=operate,
                                         newest_checked_main=True),
                             {"commit": active, "main": tip, "status": "awaiting-main-ci"})
        deploy.assert_not_called()
        operate.assert_not_called()

        responses[f"{repo}/commits/{eligible}{checks_path}"]["check_runs"][0]["check_suite"] = {"id": 1}
        branches = iter((responses[repo + "/branches/main"], {
            **responses[repo + "/branches/main"], "commit": {"sha": "f" * 40},
        }))

        def moved(path):
            return next(branches) if path == repo + "/branches/main" else responses[path]

        with patch("deploy_hosted.deploy_changed") as deploy, self.assertRaisesRegex(ReleaseRejected, "exact protected"):
            deploy_once(self.config, read=moved, fetch=Mock(), operate=operate, newest_checked_main=True)
        deploy.assert_not_called()
        self.assertEqual(release_info(layout.current)["commit"], active)

    def test_timer_rejects_changed_qualification_under_lock(self):
        self.check_qualified_timer(fail_at_start=True)

    def test_timer_selects_compatible_successor_after_failed_qualification(self):
        self.check_qualified_timer(fail_at_start=False)

    def check_qualified_timer(self, *, fail_at_start):
        layout, base = self.prepare_target()
        before = self.ci.check()["commit"]
        self.ci.write("web/src/title.txt", "Compatible successor")
        commit = self.ci.commit("Ship a compatible successor")
        responses = self.github_responses(commit)
        repo = "/repos/fixture/taskboard"
        checks = responses[f"{repo}/commits/{commit}/check-runs?filter=latest&per_page=100"]["check_runs"]
        for check in checks:
            check["check_suite"] = {"id": 41}
        run = dict(id=42, head_sha=commit, event="push", head_branch="main", check_suite_id=41,
                   status="completed", head_repository={"full_name": "fixture/taskboard"})
        responses[repo + "/actions/workflows/ci.yml/runs?branch=main&event=push&per_page=100"] = {"workflow_runs": [run]}
        job, notice = qualify_run(responses, run, checks[0], before)
        restarts = []
        stage = "selection"

        def operate(config, record, *, checked_main, read_state=False, preflight=None, **kwargs):
            if read_state:
                return read_main_state(config, layout, checked_main)
            self.assertIsNotNone(preflight)

            def verify(artifact, entry):
                if stage == "start":
                    job["conclusion"] = "skipped"
                return [{"schema_version": 1, "status": "pass", "manifest_sha256": entry["candidate"],
                         "checks": [{"status": "pass"}]}]

            return receive_checked_main(config, layout, checked_main, verify=verify, restart=lambda: restarts.append(True),
                                        healthy=lambda digest: file_hash(layout.current / "SHA256SUMS") == digest,
                                        preflight=preflight, **kwargs)

        def tick():
            return deploy_once(self.config, read=responses.__getitem__, fetch=Mock(), operate=operate,
                               newest_checked_main=True)

        original = notice["message"]
        for record, field, value in (
            (run, "conclusion", "failure"), (job, "conclusion", "failure"), (job, "conclusion", "skipped"),
            (job, "name", "Release compatibility on the merge preview"), (job, "steps", []),
            (job["steps"][0], "conclusion", "skipped"), (job, "run_attempt", 2), (job, "head_sha", before),
            (notice, "message", original.replace(commit, before)), (notice, "message", original.replace("pass", "fail")),
            (notice, "message", original.replace("true", "false")), (notice, "message", "{}"),
        ):
            with self.subTest(field=field, value=value), patch.dict(record, {field: value}):
                self.assertEqual(tick()["status"], "awaiting-main-ci")

        def matrix(*args, **kwargs):
            if stage == "handoff":
                job["conclusion"] = "failure"
            return {"status": "pass"}

        with patch("deploy_hosted.run_matrix", side_effect=matrix), patch("deploy_hosted.verify_policy_receipt"):
            stage = "handoff"
            with self.assertRaisesRegex(ReleaseRejected, "qualification changed"):
                tick()
            self.assertFalse(checked_main_receipt(self.config, commit).exists())
            job["conclusion"] = "success"
            if fail_at_start:
                stage = "start"
                self.assertEqual(tick()["status"], "rejected")
                self.assertEqual(file_hash(layout.current / "SHA256SUMS"), base)
                self.assertEqual(restarts, [])
            else:
                stage = "success"
                result = tick()
                self.assertEqual(result["status"], "released")
                self.assertEqual(result["evidence"]["github"]["public_qualification"]["after"], commit)
                self.assertEqual(restarts, [True])

    def test_checked_main_poll_reads_private_token_and_limits_it_to_fixed_rest_origin(self):
        secret = self.root / "github-token"
        secret.write_text("fixture_only_123\n")
        secret.chmod(0o600)
        with patch("github_main.build_opener") as opener:
            opener.return_value.open.return_value = BytesIO(b'{"ok":true}')
            self.assertEqual(read_github("/repos/fixture/taskboard", token=read_github_token(secret)), {"ok": True})
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.github.com/repos/fixture/taskboard")
        self.assertEqual(request.unredirected_hdrs["Authorization"], "Bearer fixture_only_123")
        self.assertNotIn("Authorization", request.headers)
        secret.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "operator-owned"):
            read_github_token(secret)
        link = self.root / "linked-token"
        link.symlink_to(secret)
        with self.assertRaisesRegex(ValueError, "unavailable"):
            read_github_token(link)

    def test_hosted_proof_is_optional_and_does_not_skip_the_final_tip_check(self):
        base_commit = self.ci.check()["commit"]
        layout, base = self.prepare_target()
        metadata = {"manifest": base, "commit": base_commit,
                    "built_at": "2026-11-27T21:00:00Z", "deployed_at": "2026-11-27T21:01:00Z"}
        (layout.releases / METADATA_NAME).write_text(json.dumps(metadata))
        self.ci.write("web/src/title.txt", "Public qualification candidate")
        commit = self.ci.commit("Build a disposable candidate")
        responses = self.github_responses(commit)
        branch, rules, checks = responses
        moved = {**responses[branch], "commit": {"sha": "f" * 40}}
        proof = {"fictional": "verified by the separately tested anonymous reader"}

        for enabled, policy, reported_base, expected_proof in (
            (False, {}, base, None),
            (True, {}, base, proof),
            (True, {"unavailable_action": {}}, base, None),
            (True, {}, "0" * 64, None),
        ):
            with self.subTest(enabled=enabled, policy=policy, reported_base=reported_base):
                Path(self.config["compatibility_policy"]).write_text(json.dumps(policy))
                read = Mock(side_effect=[responses[checks], responses[branch], responses[rules], moved])
                operate = Mock(return_value={"outcome": None, "active": reported_base})
                with (patch("deploy_hosted.predecessor_for", return_value=layout.current),
                      patch("deploy_hosted.matching_public_runtime", return_value=True),
                      patch("deploy_hosted.public_compatibility_proof", return_value=proof) as lookup,
                      patch("deploy_hosted.run_matrix", return_value={"status": "pass"}) as matrix,
                      patch("deploy_hosted.verify_policy_receipt") as verify,
                      self.assertRaisesRegex(ReleaseRejected, "exact protected GitHub main tip")):
                    deploy_once(self.config, tip=lambda _: commit, read=read, fetch=Mock(),
                                operate=operate, reuse_public_proof=enabled)
                self.assertEqual(matrix.call_args.kwargs, {} if expected_proof is None else {
                    "public_proof": expected_proof, "browser_version": CHROMIUM_VERSION,
                })
                if expected_proof is None:
                    lookup.assert_not_called()
                else:
                    self.assertEqual(lookup.call_args.kwargs, {"predecessor_commit": base_commit})
                verify.assert_called_once()
                operate.assert_called_once()
                self.assertEqual([call.args[0] for call in read.call_args_list], [checks, branch, rules, branch])

    def test_public_runtime_checks_the_selected_module_binary_and_interpreters(self):
        module = self.root / "index.mjs"
        module.touch()
        module.with_name("package.json").write_text('{"name":"playwright-core","version":"1.65.1"}')
        browser = self.root / "chromium"
        browser.write_bytes(b"fictional browser binary")
        policy = {"playwright_module": str(module), "browser_executable": str(browser), "node": "fixture-node"}
        pin = sha256(browser.read_bytes()).hexdigest()
        with (patch("deploy_hosted.CHROMIUM_BINARY_SHA256", pin),
              patch("deploy_hosted.subprocess.check_output", side_effect=["Python 3.13.5\n", "v24.22.3\n"]) as probe):
            self.assertTrue(matching_public_runtime(policy, "fixture-python"))
            self.assertEqual([call.args[0] for call in probe.call_args_list],
                             [["fixture-python", "--version"], ["fixture-node", "--version"]])
        with patch("deploy_hosted.CHROMIUM_BINARY_SHA256", pin), (
            patch("deploy_hosted.subprocess.check_output", side_effect=["Python 3.13.5\n", "v25.8.0\n"])
        ):
            self.assertFalse(matching_public_runtime(policy, "fixture-python"))
        with patch("deploy_hosted.subprocess.check_output") as probe:
            self.assertFalse(matching_public_runtime(policy, "fixture-python"))
            self.assertFalse(matching_public_runtime({"browser_executable": str(browser)}, "fixture-python"))
            probe.assert_not_called()

    def test_hosted_cli_passes_an_explicit_public_proof_opt_in(self):
        config = self.root / "deploy.json"
        commit, attempt = "a" * 40, "b" * 32
        for options, enabled, retry, attempt_id, trust_merge, newest in (
            ([], False, None, None, False, False),
            (["--reuse-public-proof"], True, None, None, False, False),
            (["--reuse-public-proof", "--retry-commit", commit, "--attempt-id", attempt],
             True, commit, attempt, False, False),
            (["--trust-protected-merge"], False, None, None, True, False),
            (["--newest-checked-main"], False, None, None, False, True),
        ):
            with (self.subTest(options=options),
                  patch("deploy_hosted.read_operator_config", return_value=self.config) as load,
                  patch("deploy_hosted.deploy_once", return_value={"status": "unchanged"}) as deploy,
                  redirect_stdout(StringIO()) as output):
                self.assertEqual(deploy_hosted_main(["--config", str(config), *options]), 0)
                self.assertEqual(json.loads(output.getvalue()), {"status": "unchanged"})
                load.assert_called_once_with(config)
                deploy.assert_called_once_with(self.config, retry_commit=retry, attempt=attempt_id,
                                               reuse_public_proof=enabled, trust_protected_merge=trust_merge,
                                               newest_checked_main=newest)

    def test_git_only_deploy_defers_a_moved_tip_and_keeps_using_the_running_sha(self):
        layout, before = self.prepare_target()
        self.ci.write("web/src/title.txt", "Built from merged main")
        commit = self.ci.commit("Update the disposable app")
        self.config["github"] = {"repo": "fixture/taskboard"}
        records = self.ci.state / "hosted-deployments"
        records.mkdir()
        (records / "github-rate-limit.json").write_text('{"retry_at": 4000000000}')
        read = Mock(side_effect=AssertionError("Git-only deployment used REST"))
        fetch = Mock()
        tip = Mock(side_effect=[commit, "a" * 40, commit, commit, commit])
        transfers = []

        def operate(config, _record, *, checked_main, read_state=False, candidate=None, base=None, source=None):
            if read_state:
                return read_main_state(config, layout, checked_main)
            transfers.append((checked_main, base))
            return receive_checked_main(
                config, layout, checked_main, candidate, base, source, lambda *_: [{
                    "schema_version": 1, "status": "pass", "manifest_sha256": candidate,
                    "checks": [{"status": "pass"}],
                }], lambda: None, lambda expected: file_hash(layout.current / "SHA256SUMS") == expected,
            )

        def tick():
            return deploy_once(self.config, tip=tip, read=read, fetch=fetch, operate=operate,
                               trust_protected_merge=True)

        with (patch("deploy_hosted.run_matrix", return_value={"status": "pass"}) as matrix,
              patch("deploy_hosted.verify_policy_receipt") as verify):
            with self.assertRaisesRegex(ReleaseRejected, "main advanced"):
                tick()
            self.assertEqual(file_hash(layout.current / "SHA256SUMS"), before)
            self.assertFalse((records / f"{commit}.json").exists())
            self.assertEqual(transfers, [])
            result = tick()
            self.assertEqual(result["status"], "released")
            self.assertEqual(result["evidence"]["git"], {
                "repo": "fixture/taskboard", "ref": "refs/heads/main", "commit": commit,
            })
            self.assertNotIn("github", result["evidence"])
            self.assertEqual(release_info(layout.current)["commit"], commit)
            self.assertEqual(tick(), {"commit": commit, "status": "unchanged"})
        self.assertEqual(transfers, [(commit, before)])
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(matrix.call_count, 2)
        self.assertEqual(verify.call_count, 2)
        read.assert_not_called()

    def test_git_only_deploy_rejects_rest_dependent_modes(self):
        for options in ({"reuse_public_proof": True}, {"retry_commit": "a" * 40, "attempt": "b" * 32}):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, "full local compatibility"):
                deploy_once({**self.config, "operator_uid": os.getuid()}, trust_protected_merge=True, **options)

    def test_public_git_lookup_requires_the_exact_main_ref(self):
        sha = "1" * 40
        with patch("deploy_hosted.subprocess.run") as launch:
            launch.return_value.stdout = f"{sha}\trefs/heads/main\n"
            self.assertEqual(git_main_tip({"repo": "fixture/taskboard"}), sha)
            self.assertEqual(launch.call_args.args[0], [
                "git", "ls-remote", "--exit-code", "--refs", "https://github.com/fixture/taskboard.git",
                "refs/heads/main",
            ])
            self.assertEqual(launch.call_args.kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")
            for malformed in ("", f"{sha}\trefs/heads/other\n", "short\trefs/heads/main\n"):
                launch.return_value.stdout = malformed
                with self.subTest(malformed=malformed), self.assertRaises(ReleaseRejected):
                    git_main_tip({"repo": "fixture/taskboard"})

    def test_unverified_github_checks_never_build_or_activate(self):
        self.prepare_target()
        commit = test_ci_watch.resolve_commit(self.ci.repo, "HEAD")
        for change in ("missing", "failed", "pending", "wrong revision", "wrong app", "no protection", "loose rule"):
            with self.subTest(change=change):
                responses = self.github_responses(commit)
                branch, rules, page = responses.values()
                checks = page["check_runs"]
                if change == "missing":
                    checks.pop()
                    page["total_count"] = len(checks)
                elif change == "failed":
                    checks[0]["conclusion"] = "failure"
                elif change == "pending":
                    checks[0].update(status="in_progress", conclusion=None)
                elif change == "wrong revision":
                    checks[0]["head_sha"] = "a" * 40
                elif change == "wrong app":
                    checks[0]["app"]["id"] = 99
                elif change == "no protection":
                    branch["protected"] = False
                else:
                    rules[1]["parameters"]["strict_required_status_checks_policy"] = False
                fetch, operate = Mock(), Mock()
                with patch("deploy_hosted.build_checked_commit") as build, self.assertRaises(ReleaseRejected):
                    deploy_once(self.config, tip=lambda _: commit, read=responses.__getitem__, fetch=fetch, operate=operate)
                fetch.assert_not_called()
                build.assert_not_called()
                operate.assert_not_called()

    def test_pending_checks_use_one_request_per_tick(self):
        self.prepare_target()
        commit = "1" * 40
        responses = self.github_responses(commit)
        check_path = next(path for path in responses if "/check-runs?" in path)
        responses[check_path]["check_runs"][0].update(status="in_progress", conclusion=None)
        read, operate = Mock(side_effect=responses.__getitem__), Mock()
        for _ in range(10):
            with self.assertRaisesRegex(ReleaseRejected, "needs a successful result"):
                deploy_once(self.config, tip=lambda _: commit, read=read, operate=operate)
        self.assertEqual([call.args[0] for call in read.call_args_list], [check_path] * 10)
        operate.assert_not_called()

    def test_github_rate_error_uses_observed_retry_and_reset_headers(self):
        cases = (
            (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1060"}, 1060),
            (429, {"Retry-After": "180", "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1060"}, 1180),
            (403, {"X-RateLimit-Remaining": "20", "X-RateLimit-Reset": "1060"}, None),
            (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "invalid"}, None),
        )
        for code, values, expected in cases:
            headers = Message()
            for name, value in values.items():
                headers[name] = value
            error = HTTPError("https://api.github.com/fixture", code, "Fixture response", headers, BytesIO())
            with self.subTest(code=code, values=values), patch("github_main.time.time", return_value=1000), (
                patch("github_main.urlopen", side_effect=error)
            ):
                error_type = HTTPError if expected is None else GitHubRateLimited
                with self.assertRaises(error_type) as caught:
                    read_github("/fixture")
                if expected is not None:
                    self.assertEqual(caught.exception.retry_at, expected)

    def test_selected_development_failure_is_not_retried(self):
        layout, digest = self.prepare_target()
        commit = "c" * 40
        self.github_responses(commit)
        records = self.ci.state / "hosted-deployments"
        records.mkdir(exist_ok=True)
        stamp = "2026-11-21T00:00:00Z"
        build = {"commit": commit, "candidate": digest, "built_at": stamp}
        (records / f"{commit}.json").write_text(json.dumps({"build": build}))
        outcome = {"status": "fix_forward", "active": digest, "candidate": digest, "at": stamp, "commit": commit}
        operate = Mock(return_value={"outcome": outcome, "active": digest})
        for status in ("fix_forward", "unchanged"):
            result = deploy_once(self.config, tip=lambda _: commit, read=self.fail, fetch=self.fail, operate=operate)
            self.assertEqual(result["status"], status)
            self.assertEqual(release_info(layout.current)["commit"], commit)
        operate.assert_called_once()
        self.assertTrue(operate.call_args.kwargs["read_state"])

    def test_hosted_checks_build_once_and_rollback_keeps_running_metadata(self):
        layout, before = self.prepare_target()
        self.ci.write("web/src/title.txt", "Built from protected main")
        commit = self.ci.commit("Update the checked source")
        responses = self.github_responses(commit)
        self.ci.write("web/src/title.txt", "Uncommitted content")
        restarts, transfers = [], []
        fail_except = None

        self.config["operator_update"] = {}
        def operate(config, record, *, checked_main, read_state=False, candidate=None, base=None, source=None,
                    update_installed=False):
            self.assertEqual(update_installed, not read_state)
            if read_state:
                return read_main_state(config, layout, checked_main)
            transfers.append((checked_main, candidate, base))
            return receive_checked_main(
                config, layout, checked_main, candidate, base, source, lambda *_: [{
                    "schema_version": 1, "status": "pass", "manifest_sha256": candidate,
                    "checks": [{"status": "pass"}],
                }], lambda: restarts.append(True),
                lambda expected: (fail_except in (None, expected)
                                  and file_hash(layout.current / "SHA256SUMS") == expected),
            )

        fetch = Mock()
        with (
            patch("deploy_hosted.run_matrix", return_value={"status": "pass"}),
            patch("deploy_hosted.verify_policy_receipt"),
        ):
            self.assertEqual(release_info(layout.current), dict.fromkeys(("commit", "built_at", "deployed_at")))
            read = Mock(side_effect=GitHubRateLimited(1600))
            tip = Mock(side_effect=[commit, "a" * 40, commit, commit])
            with patch("github_main.time.time", return_value=1000):
                self.assertEqual(
                    deploy_once(self.config, tip=tip, read=read, fetch=fetch, operate=operate),
                    {"status": "rate-limited", "commit": commit, "retry_at": 1600},
                )
            with patch("github_main.time.time", return_value=1500):
                self.assertEqual(
                    deploy_once(self.config, tip=tip, read=read, fetch=fetch, operate=operate),
                    {"status": "rate-limited", "commit": "a" * 40, "retry_at": 1600},
                )
            read.assert_called_once()
            fetch.assert_not_called()
            self.assertFalse(transfers)

            branch, rules, checks = responses
            advanced = {**responses[branch], "commit": {"sha": "a" * 40}}
            moving = Mock(side_effect=[responses[checks], responses[branch], responses[rules], advanced])
            with patch("github_main.time.time", return_value=1600), (
                self.assertRaisesRegex(ReleaseRejected, "exact protected GitHub main tip")
            ):
                deploy_once(self.config, tip=tip, read=moving, fetch=fetch, operate=operate)
            self.assertEqual([call.args[0] for call in moving.call_args_list], [checks, branch, rules, branch])
            self.assertFalse(transfers)
            self.assertEqual(file_hash(layout.current / "SHA256SUMS"), before)
            records = self.ci.state / "hosted-deployments"
            failure_path = records / "last-staged-failure.json"
            failure = json.loads(failure_path.read_text())
            self.assertEqual((failure["commit"], failure["stage"], failure["reason_code"]),
                             (commit, "protected_tip", "rejected"))
            verify_manifest(self.ci.state / "artifacts" / failure["candidate"], failure["candidate"])
            self.assertFalse((records / f"{commit}.json").exists())
            self.assertFalse(checked_main_receipt(self.config, commit).exists())
            self.assertEqual(failure_path.stat().st_mode & 0o777, 0o600)
            fetch.reset_mock()

            read = Mock(side_effect=responses.__getitem__)
            with patch("github_main.time.time", return_value=1601):
                first = deploy_once(self.config, tip=tip, read=read, fetch=fetch, operate=operate)
            self.assertEqual(tip.call_count, 4)
            self.assertEqual([call.args[0] for call in read.call_args_list], [checks, branch, rules, branch])
            self.assertEqual(first["status"], "released")
            candidate = first["candidate"]
            running = release_info(layout.current)
            self.assertEqual(running, {"commit": commit, "built_at": first["evidence"]["build"]["built_at"],
                                       "deployed_at": first["at"]})
            self.assertEqual(set(first["evidence"]["build"]["checks"]), {"install", "web"})
            self.assertEqual(first["evidence"]["github"]["commit"], commit)
            self.assertEqual(first["evidence"]["github"]["checks"]["Portable checks"]["completed_at"],
                             "2026-11-27T21:51:01Z")
            self.assertTrue(first["evidence"]["preparation_started_at"].endswith("+00:00"))
            timings = first["evidence"]["timings_ms"]
            self.assertEqual(set(timings), {"fetch_and_build", "compatibility", "transfer_staging",
                                           "final_protected_tip"})
            self.assertTrue(all(type(value) is int and value >= 0 for value in timings.values()))
            verify_manifest(layout.current, candidate)
            self.assertEqual((layout.current / "web/dist/index.html").read_text(), "Built from protected main")
            read = Mock(side_effect=AssertionError("An unchanged tick used the REST API"))
            tip = Mock(return_value=commit)
            for _ in range(3):
                self.assertEqual(deploy_once(self.config, tip=tip, read=read, fetch=fetch, operate=operate),
                                 {"commit": commit, "status": "unchanged"})
            self.assertEqual(tip.call_count, 3)
            read.assert_not_called()
            self.assertEqual(transfers, [(commit, candidate, before)])
            self.assertEqual(restarts, [True])
            fetch.assert_called_once()

            self.ci.write("web/src/title.txt", "Disposable rollback")
            newer = self.ci.commit("Test rejected mounted health")
            fail_except = candidate
            rolled = deploy_once(self.config, tip=lambda _: newer, read=self.github_responses(newer).__getitem__,
                                 fetch=fetch, operate=operate)
            self.assertEqual((rolled["status"], rolled["active"]), ("rolled_back", candidate))
            self.assertEqual(release_info(layout.current), running)
            self.assertEqual(len(transfers), 2)
            self.assertEqual(len(restarts), 3)
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(json.loads(failure_path.read_text()), failure)

    def test_hosted_retry_preserves_rejection_and_requires_the_same_tip_under_lock(self):
        layout, base = self.prepare_target()
        self.ci.write("web/src/title.txt", "Retry the original artifact")
        commit = self.ci.commit("Update a disposable checked release")
        responses = self.github_responses(commit)
        branch = "/repos/fixture/taskboard/branches/main"
        attempt = "1" * 32
        retry = "2" * 32
        restarts = []
        fetching = Mock()

        def operate(config, _record, *, checked_main, read_state=False, candidate=None, base=None,
                    source=None, attempt=None, preflight=None):
            if read_state:
                return read_main_state(config, layout, checked_main, attempt=attempt)
            return receive_checked_main(
                config, layout, checked_main, candidate, base, source, lambda *_: [{
                    "schema_version": 1, "status": "pass", "manifest_sha256": candidate,
                    "checks": [{"status": "pass"}],
                }] if attempt else [], lambda: restarts.append(True),
                lambda expected: file_hash(layout.current / "SHA256SUMS") == expected,
                attempt=attempt, preflight=preflight,
            )

        def deploy(**options):
            return deploy_once(self.config, tip=lambda _: commit, read=responses.__getitem__,
                               fetch=fetching, operate=operate, **options)

        with patch("deploy_hosted.run_matrix", return_value={"status": "pass"}) as matrix, (
            patch("deploy_hosted.verify_policy_receipt")
        ):
            original = deploy()
            self.assertEqual(original["status"], "rejected")
            original_path = checked_main_receipt(self.config, commit)
            original_bytes = original_path.read_bytes()
            checked = self.ci.state / "hosted-deployments" / f"{commit}.json"
            checked_bytes = checked.read_bytes()
            self.assertEqual(deploy(), original)
            self.assertEqual(matrix.call_count, 1)
            fetching.assert_called_once()
            self.assertEqual(restarts, [])

            requests = []

            def advance_after_handoff(path):
                if path == branch:
                    requests.append(path)
                    if len(requests) == 3:
                        with self.assertRaisesRegex(ReleaseRejected, "Another release"):
                            with release_lock(layout):
                                self.fail("The retry did not hold the release lock.")
                        return {**responses[branch], "commit": {"sha": "f" * 40}}
                return responses[path]

            superseded = deploy_once(
                self.config, tip=lambda _: commit, read=advance_after_handoff, fetch=fetching,
                operate=operate, retry_commit=commit, attempt=attempt,
            )
            self.assertEqual(superseded["status"], "rejected")
            self.assertIn("exact protected GitHub main tip", superseded["reason"])
            self.assertEqual(file_hash(layout.current / "SHA256SUMS"), base)
            self.assertFalse(checked_main_receipt(self.config, commit, attempt).with_suffix(".activation").exists())
            self.assertEqual(deploy(retry_commit=commit, attempt=attempt), superseded)
            self.assertEqual(restarts, [])
            self.assertEqual(original_path.read_bytes(), original_bytes)
            with self.assertRaisesRegex(ReleaseRejected, "no longer the protected main tip"):
                deploy_once(self.config, tip=lambda _: "f" * 40, read=Mock(), operate=Mock(),
                            retry_commit=commit, attempt=retry)

            with patch("deploy_hosted.public_compatibility_proof") as lookup:
                result = deploy(retry_commit=commit, attempt=retry, reuse_public_proof=True)
                lookup.assert_not_called()
            self.assertEqual(matrix.call_args.kwargs, {})
            self.assertEqual((result["status"], result["candidate"], result["retry_of"]),
                             ("released", original["candidate"], original["release_id"]))
            retry_path = checked_main_receipt(self.config, commit, retry)
            retry_bytes = retry_path.read_bytes()
            self.assertEqual(deploy(retry_commit=commit, attempt=retry), result)
            self.assertEqual(retry_path.read_bytes(), retry_bytes)
            self.assertEqual(original_path.read_bytes(), original_bytes)
            self.assertEqual(checked.read_bytes(), checked_bytes)
            self.assertEqual(matrix.call_count, 3)
            self.assertEqual(restarts, [True])
            self.assertEqual(deploy(), {"commit": commit, "status": "unchanged"})
            fetching.assert_called_once()

    def test_staged_failure_receipt_uses_the_invocation_and_omits_command_details(self):
        layout, before = self.prepare_target()
        self.ci.write("web/src/title.txt", "Checked candidate with a blocked gate")
        commit = self.ci.commit("Build the staged fixture")
        read = self.github_responses(commit).__getitem__
        fetch = Mock()
        invocation = "9" * 32
        error = subprocess.CalledProcessError(
            1, ["fixture", "/private/example"], stderr=b"fixture-private-output",
        )
        target = {"outcome": None, "active": before}
        operate = Mock(return_value=target)
        path = self.ci.state / "hosted-deployments/last-staged-failure.json"
        with patch.dict(os.environ, {"INVOCATION_ID": invocation}), (
            patch("deploy_hosted.run_matrix", side_effect=error)
        ), self.assertRaises(subprocess.CalledProcessError):
            deploy_once(self.config, tip=lambda _: commit, read=read, fetch=fetch, operate=operate)
        operate.assert_called_once_with(self.config, unittest.mock.ANY, checked_main=commit, read_state=True)
        raw = path.read_text()
        result = json.loads(raw)
        self.assertEqual(set(result), {
            "schema_version", "attempt", "at", "commit", "candidate", "status", "stage", "reason_code",
        })
        self.assertEqual(
            (result["attempt"], result["commit"], result["status"], result["stage"], result["reason_code"]),
            (invocation, commit, "unconfirmed", "compatibility", "command_failed"),
        )
        self.assertNotIn("fixture-private-output", raw)
        self.assertNotIn("/private/example", raw)

        operate = Mock(side_effect=[target, OSError("private operator path")])
        with (
            patch.dict(os.environ, {"INVOCATION_ID": "unexpected private value"}),
            patch("deploy_hosted.run_matrix", return_value={"status": "pass"}),
            patch("deploy_hosted.verify_policy_receipt"),
            self.assertRaisesRegex(OSError, "private operator path"),
        ):
            deploy_once(self.config, tip=lambda _: commit, read=read, fetch=fetch, operate=operate)
        handoff = json.loads(path.read_text())
        self.assertRegex(handoff["attempt"], r"^[0-9a-f]{32}$")
        self.assertNotEqual(handoff["attempt"], result["attempt"])
        self.assertEqual((handoff["status"], handoff["stage"], handoff["reason_code"]),
                         ("unconfirmed", "operator_handoff", "io_error"))
        self.assertNotIn("private", path.read_text())
        self.assertEqual(file_hash(layout.current / "SHA256SUMS"), before)
        self.assertFalse(checked_main_receipt(self.config, commit).exists())

    def test_projection_imports_the_saved_outcome_into_the_existing_ledger(self):
        root = Path(__file__).resolve().parents[2]
        database = self.root / "projection.sqlite3"
        board, app = release_board(self, database)
        owner, _ = board.login(app, "Avery")
        board.action(owner, "create-task", {"title": "Rollout", "step": "Check the active version."})
        layout = ReleaseLayout(root, self.root, database, self.root, self.root / "lock")
        self.config["queue_ticket"] = "T-1"
        commit, candidate = "1" * 40, "2" * 64
        saved = checked_main_receipt(self.config, commit)
        saved.parent.mkdir(parents=True)
        saved.write_text(json.dumps({
            "ticket": "T-1", "release_id": saved.stem, "status": "released", "candidate": candidate,
            "active": candidate, "at": "2026-11-21T00:00:00Z",
        }))
        activity = self.config["mount"] + "#event-2-log"
        for _ in range(2):
            result = project_checked_main(self.config, layout, commit, activity, sys.executable, subprocess.run)
            self.assertEqual((result["release_id"], result["release_number"]), (saved.stem, 1))
        with closing(sqlite3.connect(database)) as db:
            self.assertEqual(db.execute("SELECT active, receipt_url FROM release_events").fetchall(),
                             [(candidate, activity)])


COMMIT = "f" * 40
BOARD = "https://example.test/tasks"
SINCE = "2026-11-26"


def run(attempt, conclusion, **overrides):
    return {
        "id": 42, "workflow_id": WORKFLOW, "event": "push", "head_branch": "main",
        "head_repository": {"full_name": REPO}, "head_sha": COMMIT, "status": "completed",
        "run_attempt": attempt, "conclusion": conclusion, **overrides,
    }


def page(field, *items):
    return [{"total_count": len(items), field: list(items)}]


class MainCIWatcherTest(unittest.TestCase):
    recovered = (
        (48955368826, "T-4953", "2941564de0a8cbdf9a223dff5f23e8a1f5a731af", 77546),
        (48959698104, "T-4962", "bd5038cab0fb91e7b2f349755eb3c8154b39c50c", 77671),
    )

    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.state = Path(scratch.name) / "main-ci.json"
        self.latest = [run(1, "failure")]
        self.history = {1: self.latest[0]}
        self.activities = []
        self.writes = []
        self.lose_response = False
        self.jobs_missing = set()

    def read(self, path, *, paginate=False):
        if path == API + "/branches/main":
            return {"name": "main", "protected": True, "commit": {"sha": COMMIT}}
        if f"/workflows/{WORKFLOW}/runs?" in path:
            self.assertTrue(paginate)
            self.assertIn("created=%3E%3D", path)
            return page("workflow_runs", *self.latest)
        prefix = API + "/actions/runs/"
        self.assertTrue(path.startswith(prefix))
        parts = path.removeprefix(prefix).split("/")
        key = int(parts[0])
        if len(parts) == 1:
            return self.history[max(self.history)]
        attempt = int(parts[2])
        if "/jobs?" in path:
            if key in self.jobs_missing:
                return page("jobs")
            return page("jobs", {
                "id": 60 + attempt, "name": "Portable checks", "head_sha": self.history[1]["head_sha"],
                "status": "completed", "conclusion": "failure",
            })
        return self.history[attempt]

    def invoke(self, action, payload, *, write=False):
        if action == "context":
            return {"actor": {"id": "Beacon"}, "board": BOARD}
        if action == "task":
            self.assertEqual(payload["id"], self.activities[0][0])
            return {"task": {"state": self.target_state}}
        if action == "search-activity":
            return {"items": [{"task_key": key, "id": row["id"]} for key, row in self.activities
                              if payload["q"] in row["note"]], "next_cursor": None}
        if action == "task-activity":
            matches = [row for key, row in self.activities if key == payload["id"] and row["id"] < payload["before"]]
            return {"items": matches[-1:]}
        self.assertTrue(write)
        self.writes.append((action, payload))
        key = payload.get("id", f"T-{9 + sum(item[1]['action'] == 'add' for item in self.activities)}")
        self.add_activity(key, "add" if action == "create-task" else "log",
                          payload.get("note") or payload["step"], payload["url"])
        if self.lose_response:
            raise ValueError("Write response lost after commit.")
        return {"receipt": "Committed"}

    def add_activity(self, key, action, note, url, actor="Beacon"):
        self.activities.append((key, {
            "id": (self.activities[-1][1]["id"] if self.activities else 0) + 1,
            "actor": actor, "action": action, "note": note,
            "links": [{"label": "GitHub Actions attempt", "url": url}],
        }))

    def poll(self, *, dry_run=False, owner="Beacon", since=SINCE):
        return poll(self.read, self.invoke, self.state, since=since, board=BOARD, owner=owner, dry_run=dry_run)

    def recovered_attempts(self, number, ticket, commit, receipt):
        self.history = {
            attempt: run(attempt, outcome, id=number, head_sha=commit,
                         head_commit={"id": commit, "message": f"[{ticket}] Reviewed change"})
            for attempt, outcome in ((1, "failure"), (2, "success"))
        }
        self.latest = [self.history[2]]
        self.activities = [(ticket, {
            "id": receipt, "task_key": ticket, "action": "done", "actor": "Prism",
            "note": "Verified the release.", "details": f"Protected main {number} attempt 2 passed. Deployment verified.",
        })]

    def test_recovered_attempts_adopt_exact_receipts_and_append_only_later_failures(self):
        for number, ticket, commit, receipt in self.recovered:
            with self.subTest(run=number):
                self.state = self.state.with_name(f"{number}.json")
                self.writes.clear()
                self.recovered_attempts(number, ticket, commit, receipt)
                for preview in (True, False):
                    results = self.poll(dry_run=preview)
                    self.assertEqual([(r["run"], r["attempt"], r["action"], r["ticket"]) for r in results],
                                     [(number, attempt, "adopt-existing", ticket) for attempt in (1, 2)])
                    self.assertEqual(self.state.exists(), not preview)
                saved = json.loads(self.state.read_text())
                self.assertEqual(saved["attempts"], {str(number): 2})
                self.assertEqual(saved["pending"], [])
                self.assertEqual(self.poll(), [])
                self.assertEqual(self.writes, [])
                self.latest = [{**self.history[1], "run_attempt": 3}]
                self.target_state = "done"
                deferred, = self.poll()
                self.assertEqual((deferred["ticket"], deferred["reason"]), (ticket, "owner_reopen_required"))
                saved = json.loads(self.state.read_text())
                self.assertEqual(saved["attempts"][str(number)], 2)
                self.assertEqual(saved["incomplete"], [number])
                self.assertEqual(self.writes, [])
                self.target_state = "ready"
                result, = self.poll()
                self.assertEqual((result["attempt"], result["action"], result["ticket"]),
                                 (3, "record-activity", ticket))
                (action, payload), = self.writes
                self.assertIs(payload["force"], True)
                self.assertIn(f"run {number} attempt 3", payload["force_reason"])
                self.assertIn(ticket, payload["force_reason"])
                self.assertEqual((action, payload["id"], payload["url"]),
                                 ("record-activity", ticket, f"{ACTIONS}/{number}/attempts/3"))
                self.assertEqual(self.poll(), [])
                self.assertEqual(len(self.writes), 1)

    def test_recovered_attempts_reject_mismatched_commit_outcome_or_receipt_before_writing(self):
        number, ticket, commit, receipt = self.recovered[0]
        for field, wrong in (
            ("head_sha", COMMIT), ("id", COMMIT), ("message", f"Mentions [{ticket}] late"),
            ("details", f"1{number} attempt 2 passed."),
            ("first", "success"), ("second", "failure"), ("receipt", receipt - 1),
            ("task_key", "T-4962"), ("action", "log"), ("details", f"{number} attempt 1 passed."),
        ):
            with self.subTest(field=field):
                self.recovered_attempts(number, ticket, commit, receipt)
                if field == "head_sha":
                    for attempt in self.history.values():
                        attempt["head_sha"] = wrong
                elif field in ("id", "message"):
                    self.latest[0]["head_commit"][field] = wrong
                elif field in ("first", "second"):
                    self.history[1 if field == "first" else 2]["conclusion"] = wrong
                else:
                    self.activities[0][1]["id" if field == "receipt" else field] = wrong
                for preview in (True, False):
                    with self.assertRaises(ValueError):
                        self.poll(dry_run=preview)
                self.assertFalse(self.state.exists())
                self.assertEqual(self.writes, [])

    def test_closed_target_preserves_failure_before_recovery_without_blocking_other_runs(self):
        number, ticket, _, _ = self.recovered[0]
        self.recovered_attempts(*self.recovered[0])
        self.poll()
        self.history[3] = {**self.history[1], "run_attempt": 3}
        self.latest = [{**self.history[1], "id": 42}, {**self.history[2], "run_attempt": 4}]
        self.target_state = "done"
        self.assertEqual([item["action"] for item in self.poll()], ["deferred", "create-task"])
        self.assertEqual(json.loads(self.state.read_text())["attempts"], {str(number): 2, "42": 1})
        self.target_state = "ready"
        self.assertEqual([(item["ticket"], item["attempt"]) for item in self.poll()], [(ticket, 3), (ticket, 4)])
        self.assertEqual(self.poll(), [])

    def test_unrelated_run_on_same_commit_still_creates_ticket(self):
        self.recovered_attempts(*self.recovered[0])
        self.latest = [{**self.history[1], "id": 42}]
        self.assertEqual(self.poll()[0]["action"], "create-task")

    def test_first_failure_then_retries_and_recovery_use_same_ticket(self):
        self.assertEqual(self.poll()[0]["action"], "create-task")
        first = self.writes[0][1]
        self.assertEqual(first["project"], "T")
        self.assertIn(COMMIT, first["brief"])
        self.assertIn(f"{ACTIONS}/42/job/61", first["brief"])
        self.assertEqual(self.poll(), [])
        self.latest = [run(2, "failure")]
        self.assertEqual(self.poll()[0]["ticket"], "T-9")
        self.latest = [run(3, "success")]
        self.assertEqual(self.poll()[0]["ticket"], "T-9")
        self.assertIn("Passed", self.writes[-1][1]["note"])
        self.assertNotIn("force", self.writes[-1][1])
        self.assertEqual(self.poll(), [])
        self.assertEqual([action for action, _ in self.writes], ["create-task", "record-activity", "record-activity"])

    def test_ci_and_deploy_use_the_same_rest_retry_deadline(self):
        deadline = self.state.parent / "github-rate-limit.json"
        self.state.write_text(json.dumps({"board": BOARD, "owner": "Beacon", "since": SINCE,
                                          "attempts": {}, "pending": []}))
        original = self.state.read_bytes()
        argv = ["watch_main_ci", "--state", str(self.state.parent), "--since", SINCE,
                "--board", BOARD, "--owner", "Beacon", "--public-github",
                "--github-backoff-file", str(deadline)]
        intake_read = Mock(side_effect=GitHubRateLimited(1800))
        deploy_read = Mock(return_value={"result": "fixture"})
        with patch("github_main.time.time", return_value=1000), patch(
            "watch_main_ci.signed_in_service", return_value=self.invoke,
        ), patch("watch_main_ci.read_github", intake_read):
            for args in (argv, [*argv, "--apply"]):
                with patch("sys.argv", args), redirect_stdout(StringIO()) as output:
                    self.assertEqual(main_ci(), 75)
                    self.assertEqual(json.loads(output.getvalue())["retry_at"], 1800)
                self.assertEqual(deadline.is_file(), "--apply" in args)
            self.assertEqual(self.state.read_bytes(), original)
            self.assertEqual(self.writes, [])
            self.assertEqual(json.loads(deadline.read_text()), {"retry_at": 1800})
            with self.assertRaises(GitHubRateLimited):
                respect_rate_limit(deploy_read, deadline)("/deploy")
            deploy_read.assert_not_called()
            intake_read.reset_mock()
            with patch("sys.argv", argv), redirect_stdout(StringIO()):
                self.assertEqual(main_ci(), 75)
            intake_read.assert_not_called()
        with patch("github_main.time.time", return_value=1800):
            self.assertEqual(respect_rate_limit(deploy_read, deadline)("/deploy"), {"result": "fixture"})

    def test_public_ci_poll_keeps_state_on_throttle_and_reconciles_on_restart(self):
        copies = [run(1, "success", id=number, event="pull_request") for number in range(100, 200)]
        state = {"board": BOARD, "owner": "Beacon", "since": SINCE, "attempts": {}, "pending": []}
        self.state.write_text(json.dumps(state))
        original = self.state.read_bytes()
        requested = []
        throttled = True

        def fixture(path):
            requested.append(path)
            if "/workflows/" in path:
                if path.endswith("&page=2"):
                    if throttled:
                        raise GitHubRateLimited(1800)
                    return {"workflow_runs": self.latest, "total_count": 101}
                return {"workflow_runs": copies, "total_count": 101}
            result = self.read(path, paginate="/jobs?" in path)
            return result[0] if "/jobs?" in path else result

        def public_poll(*, dry_run=False):
            return poll(public_github_read, self.invoke, self.state, since=SINCE,
                        board=BOARD, owner="Beacon", dry_run=dry_run)

        with patch("github_main.read_github", side_effect=fixture), patch("watch_main_ci.read_github", side_effect=fixture):
            with self.assertRaises(GitHubRateLimited):
                public_poll()
            self.assertEqual(len(requested), 3)
            self.assertEqual(self.state.read_bytes(), original)
            self.assertEqual(self.writes, [])
            throttled = False
            self.assertEqual(public_poll(dry_run=True)[0]["action"], "create-task")
            self.assertEqual(self.state.read_bytes(), original)
            self.assertEqual(self.writes, [])
            self.assertEqual(public_poll()[0]["action"], "create-task")
            self.latest = [run(2, "failure")]
            self.assertEqual(public_poll()[0]["ticket"], "T-9")
            self.latest = [run(3, "success")]
            self.assertEqual(public_poll()[0]["ticket"], "T-9")
            self.assertEqual(public_poll(), [])
            self.assertEqual(json.loads(self.state.read_text())["pending"], [])

    def test_uncertain_create_and_log_reconcile_without_local_state(self):
        self.lose_response = True
        with self.assertRaisesRegex(ValueError, "response lost"):
            self.poll()
        self.assertFalse(self.state.exists())
        self.lose_response = False
        self.assertEqual(self.poll()[0]["action"], "already-recorded")
        self.latest = [run(2, "success")]
        self.lose_response = True
        with self.assertRaisesRegex(ValueError, "response lost"):
            self.poll()
        self.lose_response = False
        self.state.unlink()
        self.assertEqual([item["action"] for item in self.poll()], ["already-recorded", "already-recorded"])
        self.assertEqual(len(self.writes), 2)

    def test_pass_after_unseen_failure_is_visible_in_dry_run(self):
        self.latest = [run(2, "success")]
        self.assertEqual([item["action"] for item in self.poll(dry_run=True)], ["create-task", "record-activity"])
        self.assertEqual(self.writes, [])
        self.assertFalse(self.state.exists())

    def test_pr_cancel_and_incomplete_runs_do_not_write(self):
        self.latest = [
            run(1, "failure", event="pull_request"),
            run(1, "cancelled", id=43),
            run(1, None, id=44, status="in_progress"),
            run(1, "success", id=45),
        ]
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.writes, [])

    def test_wrong_owner_duplicate_and_provider_failure_do_not_write(self):
        with self.assertRaisesRegex(ValueError, "configured ticket owner"):
            self.poll(owner="Loom")
        for key in ("T-9", "T-10"):
            self.add_activity(key, "add", "Taskboard CI run 42. Attempt 1. Investigate.", f"{ACTIONS}/42/attempts/1")
        with self.assertRaisesRegex(ValueError, "Multiple tickets"):
            self.poll()

        def unavailable(path, **options):
            raise OSError("Provider unavailable.")

        with self.assertRaises(OSError):
            poll(unavailable, self.invoke, self.state, since=SINCE, board=BOARD, owner="Beacon", dry_run=False)
        self.assertEqual(self.writes, [])

    def test_mac_rollback_recognizes_server_creation(self):
        self.add_activity("T-7", "add", "Taskboard CI run 42. Attempt 1. Check.", f"{ACTIONS}/42/attempts/1",
                          "watcher:T:github-events")
        self.assertEqual(self.poll()[0]["action"], "already-recorded")
        self.assertEqual(self.writes, [])

    def test_ordinary_mentions_do_not_claim_a_run(self):
        self.add_activity("T-7", "log", "Taskboard CI run 42. Attempt 1. Look here.", f"{ACTIONS}/42/attempts/1")
        self.add_activity("T-8", "add", "Taskboard CI run 42. Attempt 1. Mention.", f"{ACTIONS}/42/attempts/1", "Other")
        self.assertEqual(self.poll()[0]["action"], "create-task")

    def test_missing_jobs_do_not_block_later_runs(self):
        self.latest = [run(1, "failure", id=43), run(1, "failure")]
        self.jobs_missing.add(42)
        self.assertEqual([item["action"] for item in self.poll()], ["deferred", "create-task"])
        saved = json.loads(self.state.read_text())
        self.assertEqual(saved["attempts"], {"43": 1})
        self.assertEqual(saved["pending"], [42, 43])

    def test_forward_window_reconciles_old_runs_and_keeps_pending_retries(self):
        self.poll()
        self.latest = []
        self.poll(since="2026-11-27")
        saved = json.loads(self.state.read_text())
        self.assertEqual((saved["since"], saved["pending"]), ("2026-11-27", [42]))
        self.history[2] = run(2, "success")
        self.assertEqual(self.poll(since="2026-11-27")[0]["ticket"], "T-9")
        self.assertEqual(json.loads(self.state.read_text())["pending"], [])
        with self.assertRaisesRegex(ValueError, "only move forward"):
            self.poll()

    def test_renewal_preserves_running_first_attempt_until_completion(self):
        running = run(1, None, status="in_progress")
        self.latest = [running]
        self.history[1] = running
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.poll(since="2026-11-27"), [])
        saved = json.loads(self.state.read_text())
        self.assertEqual(saved["incomplete"], [42])
        self.assertEqual(saved["attempts"], {})
        self.latest = []
        self.history[1] = run(1, "failure")
        self.assertEqual(self.poll(since="2026-11-27")[0]["action"], "create-task")
        saved = json.loads(self.state.read_text())
        self.assertEqual(saved["incomplete"], [])
        self.assertEqual(saved["pending"], [42])
