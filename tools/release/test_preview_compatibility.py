"""Check merge identity, retained coverage and the required Portable checks gate."""

import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from textwrap import dedent
import unittest
from unittest.mock import patch

import preview_compatibility as preview


BASE, HEAD, MERGE = (s * 40 for s in "abc")
ENV = {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_SHA": MERGE,
       "GITHUB_REF": "refs/pull/18/merge", "GITHUB_REPOSITORY": "example/taskboard"}
EVENT = {"repository": {"full_name": ENV["GITHUB_REPOSITORY"]}, "number": 18,
         "pull_request": {"base": {"ref": "main", "sha": BASE}, "head": {"sha": HEAD}}}
ROOT = Path(__file__).resolve().parents[2]


class PreviewTest(unittest.TestCase):
    def test_exact_merge_and_group_only(self):
        with (patch.object(preview, "resolve_commit", return_value=MERGE) as checkout,
              patch.object(preview, "git", return_value=f"{BASE} {HEAD}".encode()) as git):
            self.assertEqual(preview.preview_pair(ROOT, ENV, EVENT), (MERGE, BASE))
            group = dict(EVENT, merge_group={"base_ref": preview.MAIN, "base_sha": BASE, "head_sha": MERGE})
            grouping = dict(ENV, GITHUB_EVENT_NAME="merge_group")
            self.assertEqual(preview.preview_pair(ROOT, grouping, group), (MERGE, BASE))
            group["merge_group"]["head_sha"] = HEAD
            with self.assertRaises(ValueError):
                preview.preview_pair(ROOT, grouping, group)
            for change in ({"GITHUB_REF": "refs/heads/main"}, {"GITHUB_EVENT_NAME": "push"},
                           {"GITHUB_REPOSITORY": "other/fork"}, {"GITHUB_SHA": HEAD}):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    preview.preview_pair(ROOT, dict(ENV, **change), EVENT)
            for parents in (f"{HEAD} {BASE}", f"{BASE} {MERGE}", HEAD):
                git.return_value = parents.encode()
                with self.assertRaises(ValueError):
                    preview.preview_pair(ROOT, ENV, EVENT)
            checkout.return_value = HEAD
            with self.assertRaises(ValueError):
                preview.preview_pair(ROOT, ENV, EVENT)

    def test_broken_base_cannot_hide_a_retained_client_failure(self):
        with (patch.object(preview, "build_checked_commit", side_effect=[
                {"candidate": x} for x in ("current", "immediate", "retained")]) as build,
              patch.object(preview, "run_public_matrix", side_effect=[
                  {"browser": {"chromium": "123.0.0.0"}}, ValueError("removed parameter")]) as matrix,
              patch.object(preview, "applicable_public_proof", return_value=True)):
            with self.assertRaisesRegex(ValueError, "removed parameter"):
                preview.check_pairings(ROOT, ROOT, MERGE, BASE)
            self.assertEqual([call.args[2] for call in build.call_args_list], [MERGE, BASE, preview.RETAINED])
            self.assertEqual([(call.args[1], call.args[3]) for call in matrix.call_args_list],
                             [("current", "immediate"), ("current", "retained")])

    def test_incomplete_pairings_never_pass(self):
        with (patch.object(preview, "build_checked_commit", return_value={"candidate": "a" * 64}),
              patch.object(preview, "run_public_matrix", return_value={"browser": {"chromium": "1"}})):
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                preview.check_pairings(ROOT, ROOT, MERGE, preview.RETAINED)

    def test_main_moving_during_replay_prevents_success_output(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "event"
            source.write_text(json.dumps(EVENT))
            output = Path(directory) / "output"
            with (patch.dict(os.environ, ENV, GITHUB_EVENT_PATH=str(source), GITHUB_OUTPUT=str(output)),
                  patch.object(preview, "preview_pair", return_value=(MERGE, BASE)),
                  patch.object(preview, "check_pairings") as check,
                  patch.object(preview, "git") as git):
                same = f"{BASE}\trefs/heads/main\n".encode()
                git.side_effect = [same, f"{HEAD}\trefs/heads/main\n".encode(), same, same]
                with self.assertRaisesRegex(ValueError, "advanced"):
                    preview.main()
                self.assertFalse(output.exists())
                self.assertFalse(check.call_args.args[1].exists())
                preview.main()
                self.assertEqual(output.read_text(), f"preview={MERGE}\n")

    def test_portable_gate_fails_closed(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        job, gate = workflow.split("\n  preview:\n")[1].split("\n  portable:\n")
        self.assertIn("persist-credentials: false", job)
        self.assertIn("tools/release/preview_compatibility.py", job)
        for forbidden in ("secrets.", "GITHUB_TOKEN", "continue-on-error", "upload-artifact", "--notice"):
            self.assertNotIn(forbidden, job)
        gate = gate.split("\n  postgres-tests:")[0]
        self.assertIn("needs: [portable-support, portable-python, preview, public-release-qualification]", gate)
        self.assertIn("always()", gate)
        self.assertIn("needs.preview.outputs.revision", gate)
        script = dedent(gate.split("run: |\n")[1])
        for event, result, revision, accepted in (
            ("pull_request", "success", MERGE, True), ("merge_group", "success", MERGE, True),
            ("pull_request", "success", "", False), ("pull_request", "success", HEAD, False),
            ("pull_request", "failure", MERGE, False), ("pull_request", "cancelled", MERGE, False),
            ("merge_group", "skipped", "", False), ("push", "skipped", "", False),
            ("push", "failure", MERGE, False), ("push", "success", "", False),
            ("push", "success", HEAD, False), ("push", "success", MERGE, True),
        ):
            env = dict(ENV, GITHUB_EVENT_NAME=event, SUPPORT_RESULT="success", PYTHON_RESULT="success",
                       PREVIEW_RESULT=result if event != "push" else "skipped", PREVIEW_REVISION=revision,
                       MAIN_RESULT=result if event == "push" else "skipped", MAIN_REVISION=revision)
            with self.subTest(event=event, result=result, revision=revision):
                self.assertEqual(subprocess.run(["bash", "-c", script], env=env).returncode == 0, accepted)

    def test_protected_step_requires_one_successful_notice_for_the_push(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        script = dedent(workflow.split("id: qualify\n        run: |\n")[1])
        current, previous = "e" * 64, "f" * 64
        pairs = [{"client": current, "server": previous, "roles": ["candidate"], "workflow": "start-wait-resume"},
                 {"client": previous, "server": current, "roles": ["predecessor"], "workflow": "start-wait-resume"}]
        notice = {"before": BASE, "after": MERGE,
                  "proof": {"schema": "taskboard-public-compatibility/v1", "status": "pass",
                            "candidate": current, "base": previous, "pairings": pairs,
                            "browser": {"client": previous, "server": current, "rendered": True}}}
        prefix = "::notice title=Taskboard public compatibility::"
        line = prefix + json.dumps(notice)
        with TemporaryDirectory() as directory:
            event = Path(directory) / "event"
            event.write_text(json.dumps({"before": BASE, "after": MERGE}))
            for i, (response, code, expected) in enumerate((
                (line, 0, True), ("", 0, False), (line, 1, False), (line + "\n" + line, 0, False),
                (line.replace(BASE, HEAD), 0, False), (line.replace("pass", "failed"), 0, False),
                (line.replace("true", "false"), 0, False),
                (line.replace("predecessor", "candidate"), 0, False),
                (line.replace(json.dumps(pairs), "[{}, {}]"), 0, False),
            )):
                output = Path(directory) / f"result-{i}"
                env = dict(os.environ, RUNNER_TEMP=directory, GITHUB_WORKSPACE=directory, GITHUB_SHA=MERGE,
                           GITHUB_EVENT_PATH=str(event), GITHUB_OUTPUT=str(output), RESPONSE=response, CODE=str(code))
                stub = 'docker() { echo "$RESPONSE"; return "$CODE"; }\n'
                result = subprocess.run(["bash", "-c", stub + script], env=env, capture_output=True)
                with self.subTest(i=i):
                    self.assertEqual(result.returncode == 0, expected, result.stderr)
                    self.assertEqual(output.exists(), expected)
                    if expected:
                        self.assertEqual(output.read_text(), f"revision={MERGE}\n")

    def test_week_is_not_a_commit_count_or_just_the_oldest_version(self):
        from preview_wire import WEEK, revisions, supported_history

        now = 2 * WEEK
        lines = [f"sha{i} {now - i}" for i in range(300)]
        lines.extend([f"boundary {now - WEEK - 1}", "older 1"])
        history = "\n".join(lines)
        self.assertEqual(list(supported_history(history, now)), [f"sha{i}" for i in range(300)] + ["boundary"])
        with self.assertRaises(ValueError):
            list(supported_history("incomplete 1200000", now))
        # Duplicated versions and a middle-only action change share one CLI.
        with (patch("preview_wire.time.time", return_value=now),
              patch("preview_wire.git", side_effect=[
                  f"A {now}\nB {now-1}\nC {now-2}\nD {now-WEEK}".encode(),
                  b"current", b"client", b"current", b"middle", b"client", b"older", b"earlier"])):
            self.assertEqual(list(revisions(ROOT, BASE)), [("A", True), ("C", False), ("D", True)])

    def test_removed_endpoint_or_signed_action_blocks_the_week(self):
        from preview_wire import compare

        action = {"read": {"endpoint": "/read", "parameters": {}}}
        methods = {("/api/v1/tasks", "GET"), ("/api/v1/tasks", "POST")}
        compare((action, methods), (action, methods))
        with self.assertRaisesRegex(ValueError, "routes"):
            compare((action, methods), (action, {("/api/v1/tasks", "GET")}))
        with self.assertRaisesRegex(ValueError, "missing"):
            compare((action, methods), ({}, methods))

    def test_live_last_qualified_and_immediate_all_upgrade_before_success(self):
        pins = [BASE, preview.RETAINED, preview.LIVE]
        with (patch.dict(os.environ, TASKBOARD_TEST_POSTGRES_DSN="fixture"),
              patch.object(preview, "build_checked_commit", side_effect=[
                  {"candidate": x} for x in [MERGE] + pins]),
              patch.object(preview, "run_public_matrix", return_value={"browser": {"chromium": "123"}}),
              patch.object(preview, "applicable_public_proof", return_value=True),
              patch.object(preview, "verify_rollback_ledger") as rollback,
              patch.object(preview, "verify_engines") as upgrade,
              patch.object(preview, "verify_week") as week):
            preview.check_pairings(ROOT, ROOT, MERGE, BASE)
            self.assertEqual([call.args[0].name for call in upgrade.call_args_list], pins)
            rollback.assert_called_once_with(preview.sys.executable, ROOT / "artifacts" / BASE, ROOT / "artifacts" / MERGE)
            week.assert_called_once_with(ROOT, BASE, ROOT / "artifacts" / MERGE, MERGE, ROOT)
