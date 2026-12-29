"""Exercise the CLI through the Taskboard service."""

from contextlib import chdir, closing, redirect_stderr, redirect_stdout
from datetime import datetime
from io import StringIO
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from taskboard_cli import main, version
from taskboard_cli.shared import other_inbox_lines, shared_next, task_lines
from taskboard_client import SharedActionUnavailable, SharedReadError


class TasksTest(unittest.TestCase):
    def test_checkpoint_lookup_keeps_direct_board_and_local_identity(self):
        url = "https://selected.example/tasks"
        identity = "local-dri:00000000-0000-4000-8000-000000000007"
        prefix = ["--url", url, "--local-dri", identity]
        context = {"actor": {"kind": "agent", "id": identity, "dri_kind": "local", "name": "Avery"},
                   "board": url, "project": "OPS"}
        task = {"id": 17, "key": "OPS-7", "state": "ready", "title": "Fixture", "dri_profile": None,
                "dri": "Avery", "waiting_on": None, "note": "Later update"}
        event = {"id": 42, "task_key": "OPS-7", "actor": "Avery", "label": "Checkpoint", "action": "checkpoint",
                 "at": "2026-12-01T00:00:00Z", "note": "Private fixture", "links": []}
        page = {"items": [event], "next_cursor": 42}
        replies = [
            (200, context), ConnectionResetError(),
            (200, context), (200, {"task": task, "brief": "", "workers": [], "checklist": []}), (200, page),
            (200, context), (200, page),
            (200, context), (200, {"items": [{**event, "id": 41}], "next_cursor": None}),
        ]
        with (
            patch.dict("os.environ", {"TASKBOARD_URL": "https://other.example"}, clear=True),
            patch("taskboard_cli.shared.DirectBoard.request", autospec=True, side_effect=replies) as request,
            redirect_stderr(StringIO()) as error, redirect_stdout(StringIO()) as output,
        ):
            self.assertEqual(main([*prefix, "log", "ops-007", "Private fixture", "--checkpoint"]), 1)
            hint = error.getvalue()
            for private in (url, identity, "Private fixture", "--shared"):
                self.assertNotIn(private, hint)
            self.assertIn("Replace only `log` and its arguments with `show OPS-7`", hint)
            self.assertEqual(main([*prefix, "show", "OPS-7"]), 0, error.getvalue())
            self.assertIn("#event-42-log", output.getvalue())
            path = "/api/v1/raft/task-activity?id=OPS-7"
            self.assertIn(f"`api '{path}'`", hint)
            for suffix in ("", "&before=42"):
                output.seek(0)
                output.truncate()
                self.assertEqual(main([*prefix, "api", path + suffix]), 0)
                self.assertEqual(request.call_args.args[1:3], (path + suffix, "GET"))
                page = json.loads(output.getvalue())
                self.assertEqual(page["next_cursor"], None if suffix else 42)
                self.assertEqual(page["items"][0]["id"], 41 if suffix else 42)
            self.assertIn("ambiguous", hint)
            self.assertIn("Do not resend", hint)
            self.assertEqual(sum(call.args[2] == "POST" for call in request.call_args_list), 1)
            for call in request.call_args_list:
                self.assertEqual((call.args[0].base, call.args[0].local_dri), (url, identity))

    def test_checkpoint_lookup_uses_original_raft_service(self):
        service = "private-fixture"
        context = {"actor": {"kind": "agent", "name": "Avery"}, "board": "https://board.example/"}
        task = {"id": 7, "key": "T-7", "state": "ready", "title": "Fixture", "dri_profile": None,
                "dri": "Avery", "waiting_on": None, "note": "Later update"}
        event = {"id": 42, "task_key": "T-7", "actor": "Avery", "label": "Checkpoint", "action": "checkpoint",
                 "at": "2026-12-01T00:00:00Z", "note": "Private fixture", "links": []}

        def reply(data):
            return subprocess.CompletedProcess([], 0, json.dumps({"ok": True, "data": {"result": data}}), "")

        replies = [reply(context), subprocess.TimeoutExpired(["raft"], 45), reply(context),
                   reply({"task": task, "brief": "", "workers": [], "checklist": []}),
                   reply({"items": [event], "next_cursor": None})]
        with (
            patch.dict("os.environ", {"TASKS_RAFT_SERVICE": service}, clear=True),
            patch("taskboard_client.connection.subprocess.run", side_effect=replies) as invoke,
            redirect_stderr(StringIO()) as error, redirect_stdout(StringIO()) as output,
        ):
            self.assertEqual(main(["--shared", "log", "7", "Private fixture", "--checkpoint"]), 1)
            self.assertIn("`show T-7`", error.getvalue())
            self.assertNotIn(service, error.getvalue())
            self.assertEqual(main(["--shared", "show", "T-7"]), 0)
            self.assertIn("#event-42-log", output.getvalue())
            commands = [call.args[0] for call in invoke.call_args_list]
            self.assertEqual([cmd[cmd.index("--action") + 1] for cmd in commands],
                             ["context", "record-checkpoint", "context", "task", "task-activity"])
            self.assertTrue(all(cmd[cmd.index("--service") + 1] == service for cmd in commands))

    def test_park_rejects_dependency_creation_before_contacting_the_board(self):
        with patch("taskboard_cli.shared.SharedBoard.invoke") as invoke, redirect_stderr(StringIO()) as error:
            with self.assertRaises(SystemExit) as stopped:
                main(["--shared", "park", "T-7", "Revisit.", "--review-on", "T-5", "--review-criteria", "Check."])
            self.assertEqual(stopped.exception.code, 2)
            self.assertIn("unrecognized arguments: --review-on T-5 --review-criteria Check.", error.getvalue())
            invoke.assert_not_called()

    def test_park_and_wait_send_only_the_selected_trigger(self):
        context = {"actor": {"kind": "agent", "name": "Avery"}, "board": "https://tasks.example.test/tasks/"}
        triggers = {
            "defer_minutes", "reviewed_event", "feature_deferred", "blocked_by", "review_on", "review_criteria",
        }
        for command, flags, expected in (
            ("park", ["--in-minutes", "1"], {"defer_minutes": 1}),
            ("park", ["--reviewed-event", "2"], {"reviewed_event": 2}),
            ("park", ["--feature-deferred"], {"feature_deferred": "true"}),
            ("wait", ["--blocked-by", "T-5"], {"blocked_by": "T-5"}),
        ):
            with self.subTest(flags=flags), patch.dict("os.environ", {}, clear=True), patch(
                "taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, {"receipt": "Saved"}],
            ) as invoke, redirect_stdout(StringIO()):
                self.assertEqual(main(["--shared", command, "T-7", "Revisit.", *flags]), 0)
                action, fields = invoke.call_args.args
                self.assertEqual(action, "advance-task")
                self.assertEqual(fields["transition"], command)
                self.assertEqual({k: fields[k] for k in triggers if k in fields}, expected)

    def test_done_uses_the_selected_goal_run_on_both_transports(self):
        url = "https://tasks.example.test/tasks/"
        context = {"actor": {"kind": "agent", "name": "Avery"}, "board": url}
        key = "advance:T-9:2030-04-01T18:00:00Z"
        instruction = f"Use complete-goal-run for T-9 with {key}. Attach the signed report."
        work = {"kind": "goal_explore", "key": "T-9", "title": "Check handoffs", "occurrence_key": key,
                "goal_run": {"action": "advance", "ticket": "T-9", "key": key, "started_at": "2030-04-01T18:01:00Z"}}
        receipt = {"receipt": "T-8 · Completed"}
        cue = {"project": "T", "kind": "work", "work": work, "instruction": instruction}
        queue = {"work": work, "next_step": instruction, "ranked_items": [
            work, {"kind": "ready", "key": "T-10", "title": "Read notes"},
            {"kind": "goal_review", "key": "T-11", "title": "Review", "occurrence_key": "review:T-11:2030-04-01"},
        ]}
        for transport, flags in (("SharedBoard", ["--shared"]), ("DirectBoard", ["--url", url])):
            for replies in ([{**receipt, "next_action": cue}], [receipt, queue]):
                with self.subTest(transport=transport, inline=len(replies) == 1), patch.dict(
                    "os.environ", {}, clear=True,
                ), patch(f"taskboard_cli.shared.{transport}.invoke", side_effect=[context, *replies]) as invoke:
                    with redirect_stdout(StringIO()) as output:
                        self.assertEqual(main([*flags, "done", "T-8", "Checked handoffs."]), 0)
                    self.assertIn(receipt["receipt"], output.getvalue())
                    self.assertIn(instruction, output.getvalue())
                    self.assertNotIn("Start Ready work on T-9", output.getvalue())
                    self.assertEqual([c.args[0] for c in invoke.call_args_list],
                                     ["context", "advance-task"] + (["my-next"] if len(replies) == 2 else []))

    def test_done_keeps_timed_reminder_ahead_of_other_occurrences(self):
        url = "https://tasks.example.test/tasks/"
        context = {"actor": {"kind": "agent", "name": "Avery"}, "board": url}
        timed = {"kind": "goal_timed", "key": "T-1", "title": "Check the release", "occurrence_key": "timed:T-1:42"}
        review = {"ticket": "T-3", "kind": "review", "key": "review:T-3:2030-04-01"}
        queue = {"work": timed, "goal_occurrences": [review], "next_step": "Check T-1 first. Then review T-3."}
        for transport, flags in (("SharedBoard", ["--shared"]), ("DirectBoard", ["--url", url])):
            with self.subTest(transport=transport), patch.dict("os.environ", {}, clear=True), patch(
                f"taskboard_cli.shared.{transport}.invoke", side_effect=[context, {"receipt": "T-8 · Completed"}, queue],
            ), redirect_stdout(StringIO()) as output:
                self.assertEqual(main([*flags, "done", "T-8", "Checked handoffs."]), 0)
                text = output.getvalue()
                self.assertIn(queue["next_step"], text)
                self.assertLess(text.index(timed["occurrence_key"]), text.index(review["key"]))

    def test_unavailable_next_never_selects_local_ready_work(self):
        context = {"actor": {"kind": "agent", "name": "Avery"}, "board": "https://tasks.example.test/tasks/"}
        receipt = {"receipt": "T-8 · Completed"}
        for transport, flags, missing in (
            ("SharedBoard", ["--shared"], SharedActionUnavailable("missing")),
            ("DirectBoard", ["--url", context["board"]], SharedReadError("Missing", reason="http-404")),
        ):
            for args, replies, status in ((["next"], [], 1), (["done", "T-8", "Checked handoffs."], [receipt], 0)):
                with self.subTest(command=args[0]), patch.dict("os.environ", {}, clear=True), patch(
                    f"taskboard_cli.shared.{transport}.invoke",
                    side_effect=[context, *replies, missing],
                ) as invoke, redirect_stderr(StringIO()) as error, redirect_stdout(StringIO()) as output:
                    self.assertEqual(main([*flags, *args]), status)
                    if replies:
                        self.assertIn(receipt["receipt"], output.getvalue())
                        self.assertIn("my-next", output.getvalue())
                    else:
                        self.assertIn("my-next", error.getvalue())
                    self.assertEqual([c.args[0] for c in invoke.call_args_list],
                                     ["context", "advance-task", "my-next"] if replies else ["context", "my-next"])

    def test_signed_inbox_renders_leading_and_secondary_feedback_rechecks(self):
        url = "https://tasks.example.test/tasks/"
        due = "2026-12-12T04:30:00Z"
        first = {"kind": "feedback", "request_id": 44, "ticket": "T-12", "remind_on": due,
                 "cue_key": f"feedback:44:{due}", "question": "Try another example.", "source_url": f"{url}#event-44-log"}
        second = {**first, "request_id": 45, "cue_key": f"feedback:45:{due}",
                  "question": "Check the explanation.", "source_url": f"{url}#event-45-log"}
        ranked = [{"kind": "ask_recheck", "key": "T-12", "title": "Due feedback recheck", "recheck": item}
                  for item in (first, second)]
        queue = {"work": None, "standing_goals": [], "dated_goals": [], "ranked_items": ranked}
        board = Mock()
        board.invoke.return_value = {**queue, "ask_recheck": first}
        output = shared_next(board, url, {"scope": "all"}, {"name": "Avery"},
                             timed_ask_rechecks=True, feedback_rechecks=True)
        board.invoke.assert_called_once_with("my-next", {
            "scope": "all", "timed_ask_rechecks": "true", "feedback_rechecks": "true",
        })
        self.assertEqual(output.count("Feedback recheck due"), 2)
        self.assertIn("Also actionable", output)
        for item in (first, second):
            self.assertIn(item["question"], output)
            self.assertIn(item["source_url"], output)
            self.assertIn(f"ask-recheck-ack {item['cue_key']}", output)
            self.assertIn(f"ask-recheck-defer {item['cue_key']} --minutes N", output)

    def test_signed_request_review_round_trip_preserves_decision_until_withdrawn(self):
        from test_tasks_service import TasksServiceTest

        board = TasksServiceTest(postgres_dsn=getattr(self, "postgres_dsn", None))
        self.addCleanup(board.doCleanups)
        board.setUp()
        app = board.app(portal_reader=True)
        sender, _ = board.login(app, "Avery")
        recipient, sam = board.login(app, "Sam")

        def cli(*args):
            status, output, error = board.shared_cli(sender, *args)
            self.assertEqual(status, 0, error)
            return output

        due, next_due = "2030-04-01T10:00:00Z", "2030-04-01T11:00:00Z"
        with patch("tasks_core.timestamp", return_value="2030-04-01T09:00:00Z"):
            ticket = board.action(sender, "create-task", {"title": "Export", "step": "Choose format."})["key"]
            cli("start", ticket, "Check options.")
            cli("assign-human", ticket, "Which format?", "--on", sam, "--option", "CSV", "--review-at", due)
            decision, = board.call(recipient, "/api/v1/notifications/decisions").json["items"]
            event = str(decision["decision_request_id"])
            self.assertNotIn("Decision review due", cli("next"))
        with patch("tasks_core.timestamp", return_value=due):
            key = f"decision_review:{event}:{due}"
            self.assertIn(f"review-request {key}", cli("next"))
            self.assertEqual(board.shared_cli(sender, "ask-recheck-ack", key)[0], 1)
            result = json.loads(cli("review-request", key, "--at", next_due, "--evidence", "Both formats are feasible."))
            self.assertEqual((result["cue_key"], result["review_at"]), (key, next_due))
            saved, = json.loads(cli("requested-asks"))["items"]
            self.assertEqual((str(saved["request_id"]), saved["review_at"]), (event, next_due))
            self.assertNotIn("Decision review due", cli("next"))
            self.assertEqual(json.loads(cli("show", ticket, "--json"))["task"]["state"], "human_review")
        with patch("tasks_core.timestamp", return_value=next_due):
            self.assertEqual(board.shared_cli(
                sender, "withdraw-decision", ticket, "Stop.", "--request-id", str(int(event) + 1), "--reason", "Stale."
            )[0], 1)
            self.assertIn(f"review-request decision_review:{event}:{next_due}", cli("next"))
            cli("withdraw-decision", ticket, "Stop the export.", "--request-id", event, "--reason", "Export canceled.")
            self.assertNotIn("Decision review due", cli("next"))
            self.assertEqual(json.loads(cli("show", ticket, "--json"))["task"]["state"], "ready")

    def test_request_reviews_keep_exact_identity_and_require_evidence(self):
        url = "https://board.example/tasks/"
        due, future = "2030-04-01T10:00:00Z", "2030-04-01T11:00:00Z"
        reviews = [
            {"ticket": "T-7", "request_id": 44, "kind": kind, "cue_key": f"{kind}:44:{due}",
             "question": "Which format?", "source_url": url, "remind_on": due}
            for kind in ("decision_review", "question_review")
        ]
        board = Mock()
        board.invoke.return_value = {
            "work": None, "standing_goals": [], "dated_goals": [], "ask_recheck": reviews[0],
            "ranked_items": [{"kind": "ask_recheck", "key": "T-7", "recheck": item} for item in reviews],
        }
        output = shared_next(board, url, {"scope": "all"}, {"name": "Avery"}, timed_ask_rechecks=True)
        for item in reviews:
            self.assertEqual(output.count(f"review-request {item['cue_key']} --evidence"), 1)
        self.assertNotIn("ask-recheck-ack", output)
        self.assertNotIn("ask-recheck-defer", output)
        self.assertIn("cancel-attention T-7 44 --reason", output)
        self.assertIn("--request-id 44 --reason", output)
        self.assertIn("Silence never grants approval", output)
        context = {"actor": {"kind": "agent"}, "board": url}
        key = reviews[0]["cue_key"]
        for args, action, fields in (
            (["review-request", key, "--at", future, "--evidence", "No ruling yet"], "review-request",
             {"cue_key": key, "at": future, "evidence": "No ruling yet"}),
            (["cancel-attention", "T-7", "44", "--reason", "Superseded"], "cancel-attention",
             {"id": "T-7", "request_id": 44, "review_evidence": "Superseded"}),
            (["withdraw-decision", "T-7", "Verify", "--request-id", "44", "--reason", "Superseded"], "advance-task",
             {"id": "T-7", "request_id": 44, "transition": "withdraw-decision", "note": "Verify", "reason": "Superseded"}),
        ):
            with (
                self.subTest(action=action), redirect_stdout(StringIO()), patch.dict("os.environ", {}, clear=True),
                patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, {"receipt": "Recorded"}]) as invoke,
            ):
                self.assertEqual(main(["--shared", *args]), 0)
                invoke.assert_called_with(action, fields, write=True)
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            main(["--shared", "review-request", key, "--at", future])

    def test_requested_asks_preserves_project_scope_and_exact_recheck(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        cue = "attention:12:2030-04-01"
        response = {"items": [{"cue_key": cue}]}
        with patch.dict("os.environ", {}, clear=True), patch(
            "taskboard_cli.shared.SharedBoard.invoke",
            side_effect=[context, response, context, response, context, response],
        ) as invoke:
            for flags in (("--project", "LAB"), ("--scope", "all"), ("--cue-key", cue)):
                with redirect_stdout(StringIO()) as output:
                    self.assertEqual(main(["--shared", "requested-asks", *flags]), 0)
                    self.assertEqual(json.loads(output.getvalue()), response)
        self.assertEqual([call.args for call in invoke.call_args_list[1::2]], [
            ("my-requested-asks", {"project": "LAB"}),
            ("my-requested-asks", {"scope": "all"}),
            ("my-requested-asks", {"cue_key": cue}),
        ])

    def test_shared_asks_passes_scope_cursor_and_exact_kind_to_the_signed_read(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        cursor = json.dumps(["2030-04-01T12:00:00Z", "question", 12])
        response = {"items": [], "next_cursor": None}
        with patch.dict("os.environ", {}, clear=True), patch(
            "taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, response, context, response],
        ) as invoke:
            for flags in (
                ("--scope", "all", "--before", cursor, "--limit", "4", "--count"),
                ("--project", "LAB", "--kind", "decision", "--request-id", "12"),
            ):
                with redirect_stdout(StringIO()) as output:
                    self.assertEqual(main(["--shared", "shared-asks", *flags]), 0)
                    self.assertEqual(json.loads(output.getvalue()), response)
        self.assertEqual([call.args for call in invoke.call_args_list[1::2]], [
            ("shared-asks", {"scope": "all", "before": cursor, "limit": 4, "count": "true"}),
            ("shared-asks", {"project": "LAB", "kind": "decision", "request_id": 12}),
        ])
        self.assertTrue(all(not item.kwargs for item in invoke.call_args_list[1::2]))

    def test_signed_response_and_close_forward_evidence(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        for command, action, fields in (
            (["log", "T-8", "Updated the report.", "--response-ref", "feedback:42", "--disposition", "action"],
             "record-activity", {"id": "T-8", "note": "Updated the report.", "response_ref": "feedback:42",
                                 "disposition": "action"}),
            (["log", "T-8", "Updated the report.", "--details", "Restored the table."],
             "record-activity", {"id": "T-8", "note": "Updated the report.", "details": "Restored the table."}),
            (["close", "T-8", "Duplicate.", "--related", "T-7", "--verified-by", "Compared both reports.",
              "--remaining", "Sam owns T-7.", "--force", "--force-reason", "Confirmed with Sam."],
             "close-task", {"id": "T-8", "reason": "Duplicate.", "related": "T-7", "verified_by": "Compared both reports.",
                            "remaining": "Sam owns T-7.", "force": True, "force_reason": "Confirmed with Sam."}),
        ):
            with self.subTest(command=command), patch.dict("os.environ", {}, clear=True), patch(
                "taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, {"receipt": "Saved."}],
            ) as invoke, redirect_stdout(StringIO()):
                self.assertEqual(main(["--shared", *command]), 0)
                invoke.assert_called_with(action, fields, write=True)

    def test_human_request_uses_signed_activity_without_echoing_the_key(self):
        url = "https://board.example/tasks/"
        context = {"actor": {"kind": "agent"}, "board": url}
        note = "The export was requested again."
        for transport, flags in (("SharedBoard", ["--shared"]), ("DirectBoard", ["--url", url])):
            for key in ("session:42", "x" * 160):
                with (
                    self.subTest(transport=transport, key=key), patch.dict("os.environ", {}, clear=True),
                    patch(f"taskboard_cli.shared.{transport}.invoke",
                          side_effect=[context, {"receipt": "Saved."}]) as invoke,
                    redirect_stdout(StringIO()) as output,
                ):
                    self.assertEqual(main([*flags, "log", "T-8", note, "--human-request", key]), 0)
                    invoke.assert_called_with("record-activity", {"id": "T-8", "note": note, "human_request": key},
                                              write=True)
                    self.assertNotIn(key, output.getvalue())

    def test_human_request_rejects_invalid_keys_and_other_log_kinds_before_dispatch(self):
        for flags in ([" "], ["x" * 161], ["key", "--decision"], ["key", "--checkpoint"],
                      ["key", "--response-ref", "ask:4", "--disposition", "action"],
                      ["key", "--wait-review-key", "cue"], ["key", "--disposition", "handoff"]):
            with (
                self.subTest(flags=flags), redirect_stderr(StringIO()),
                patch("taskboard_cli.shared.SharedBoard.invoke") as invoke,
                self.assertRaises(SystemExit) as stopped,
            ):
                main(["--shared", "log", "T-8", "Check the export.", "--human-request", *flags])
            self.assertEqual(stopped.exception.code, 2)
            invoke.assert_not_called()

    def test_response_requires_a_pair_on_shared_activity(self):
        pair = ("--response-ref", "ask:4", "--disposition", "handoff")
        for flags in (pair[:2], pair[2:], (*pair, "--decision"), (*pair, "--checkpoint"),
                      ("--response-ref", "decision:0", "--disposition", "decline"), (*pair[:3], "other")):
            with self.subTest(flags=flags), redirect_stderr(StringIO()), patch(
                "taskboard_cli.shared.SharedBoard.invoke",
            ) as invoke, self.assertRaises(SystemExit) as stopped:
                main(["--shared", "log", "T-8", "Sam owns the follow-up.", *flags])
            self.assertEqual(stopped.exception.code, 2)
            invoke.assert_not_called()

    def test_shared_create_key_is_sent_only_on_explicit_request(self):
        context = {"actor": {"kind": "agent", "id": "agent-1"}, "board": "https://board.example/tasks/"}
        args = ["--shared", "add", "Check", "--step", "Read", "--request-key", "try_1"]
        with (
            TemporaryDirectory() as directory, patch.dict("os.environ", {"XDG_STATE_HOME": directory}, clear=True),
            patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[
                context, RuntimeError("lost reply"), context, {"key": "T-8", "receipt": "T-8 created"},
            ]) as invoke, redirect_stderr(StringIO()), redirect_stdout(StringIO()),
        ):
            for status in (1, 0):
                self.assertEqual(main(args), status)
                invoke.assert_called_with("create-task", {"title": "Check", "step": "Read", "request_key": "try_1"}, write=True)
            self.assertEqual(invoke.call_count, 4)
            with self.assertRaises(SystemExit):
                main(args + ["--action-id", "other"])
            self.assertEqual(invoke.call_count, 4)

    def test_local_create_action_confirms_once_per_actor_and_board(self):
        actor = {"kind": "agent", "id": "agent-1"}
        context = {"actor": actor, "board": "https://board.example/tasks/"}
        args = ["--shared", "add", "Check", "--step", "Read", "--action-id", "try_1"]
        result = {"key": "T-8", "receipt": "T-8 created"}
        with (
            TemporaryDirectory() as directory, patch.dict("os.environ", {"XDG_STATE_HOME": directory}, clear=True),
            patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[
                context, result, context, context, context, context, result,
                dict(context, actor=dict(actor, id="agent-2")), result,
                dict(context, board="https://second.example/tasks/"), result,
            ]) as invoke, redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as errors,
        ):
            self.assertEqual(main(args), 0)
            invoke.assert_called_with("create-task", {"title": "Check", "step": "Read"}, write=True)
            self.assertEqual(main(args[:-2] + ["--request-key", "try_1"]), 0)
            self.assertIn("T-8 previously confirmed", output.getvalue())
            self.assertEqual(main(args[:2] + ["Changed"] + args[3:]), 1)
            self.assertIn("different ticket", errors.getvalue())
            self.assertEqual(main(args[:2] + ["Changed"] + args[3:-2] + ["--request-key", "try_1"]), 1)
            self.assertEqual(main(args[:-1] + ["try_2"]), 0)
            self.assertEqual(main(args), 0)
            self.assertEqual(main(args), 0)
            self.assertEqual(sum(call.args[0] == "create-task" for call in invoke.call_args_list), 4)

    def test_local_create_action_never_resends_an_unknown_result(self):
        context = {"actor": {"kind": "agent", "id": "agent-1"}, "board": "https://board.example/tasks/"}
        args = ["--shared", "add", "Check", "--step", "Read", "--action-id", "try_1"]
        for failure in (RuntimeError("lost reply"), {}, {"key": "T-8"}):
            with (
                self.subTest(failure=failure), TemporaryDirectory() as directory,
                patch.dict("os.environ", {"XDG_STATE_HOME": directory}, clear=True),
                patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, failure, context]) as invoke,
                redirect_stderr(StringIO()) as errors,
            ):
                self.assertEqual(main(args), 1)
                self.assertEqual(main(args[:-2] + ["--request-key", "try_1"]), 1)
                self.assertIn("outcome unknown", errors.getvalue())
                self.assertEqual(sum(call.args[0] == "create-task" for call in invoke.call_args_list), 1)

    def test_signed_relationships_use_explicit_origins_and_outgoing_ids(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        for command, action, fields in (
            (["add", "Check", "--step", "Read"], "create-task", {"title": "Check", "step": "Read"}),
            (["add", "Check", "--step", "Read", "--origin-ticket", "T-9"], "create-task",
             {"title": "Check", "step": "Read", "origin_ticket": "T-9"}),
            (["save-relationship", "--ticket", "T-8", "--kind", "part_of", "--target-id", "LAB-5"],
             "save-relationship", {"id": "T-8", "kind": "part_of", "target_id": "LAB-5"}),
            (["save-relationship", "--goal-id", "G-2", "--kind", "depends_on", "--relationship-id", "7"],
             "save-relationship", {"goal_id": "G-2", "kind": "depends_on", "relationship_id": 7}),
            (["remove-relationship", "--ticket", "LAB-4", "--relationship-id", "3"],
             "remove-relationship", {"id": "LAB-4", "relationship_id": 3}),
        ):
            result = {"receipt": "T-8 created"} if action == "create-task" else {"changed": True}
            with self.subTest(command=command), patch.dict("os.environ", {}, clear=True), patch(
                "taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, result],
            ) as invoke, redirect_stdout(StringIO()) as output:
                self.assertEqual(main(["--shared", *command]), 0)
                invoke.assert_called_with(action, fields, write=True)
                if action != "create-task":
                    self.assertEqual(json.loads(output.getvalue()), result)

    def test_remove_ticket_link_uses_the_exact_key_from_signed_detail(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        key = "a" * 64
        detail = {"sources": [{"label": "Review", "removal_key": key}]}
        receipt = {"receipt": "Ticket link removed.", "removed": True}
        with patch.dict("os.environ", {}, clear=True), patch(
            "taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, detail, context, receipt],
        ) as invoke:
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(main(["--shared", "show", "LAB-12", "--json"]), 0)
            selected = json.loads(output.getvalue())["sources"][0]["removal_key"]
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(main(["--shared", "remove-ticket-link", "LAB-12", selected]), 0)
            self.assertEqual(json.loads(output.getvalue()), receipt)
            self.assertEqual(invoke.call_args_list[1].args, ("task", {"id": "LAB-12"}))
            invoke.assert_called_with("remove-ticket-link", {"id": "LAB-12", "removal_key": key}, write=True)

    def test_remove_ticket_link_rejects_a_url_in_place_of_the_key(self):
        with patch.dict("os.environ", {}, clear=True), patch(
            "taskboard_cli.shared.SharedBoard.invoke",
        ) as invoke, redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit) as stopped:
            main(["--shared", "remove-ticket-link", "T-1", "https://example.test/source"])
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("use the exact removal_key from signed ticket details", error.getvalue())
        invoke.assert_not_called()

    def test_wait_uses_one_open_feedback_prompt_or_team_request(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        task = {"id": 7, "key": "T-7", "dri_profile": None, "dri": "Avery", "state": "waiting", "title": "Review",
                "note": "Review the response."}
        team = {"id": 42, "audience": "team", "can_resolve": True, "reason": "Which sample?"}
        detail = {"brief": "", "checklist": [], "workers": [], "ticket_asks": [team],
                  "feedback": {"enabled": True, "prompt_id": 85}}
        for flag, field, identifier, kind, target, expected in (
            ("--feedback-prompt-id", "feedback_prompt_id", 85, "feedback", "Feedback", "the next Feedback response"),
            ("--attention-request-id", "attention_request_id", 42, "attention", "Team", "a Team reply"),
        ):
            saved = {**detail, "task": {**task, "wait_kind": kind, "waiting_on": target}}
            with (self.subTest(flag=flag), redirect_stdout(StringIO()) as output, patch.dict("os.environ", {}, clear=True),
                  patch("taskboard_cli.shared.SharedBoard.invoke",
                        side_effect=[context, {"receipt": "Waiting"}, context, saved, {"items": []}]) as invoke):
                self.assertEqual(main(["--shared", "wait", "T-7", task["note"], flag, str(identifier)]), 0)
                invoke.assert_called_with("advance-task", {"id": "T-7", "transition": "wait", "note": task["note"],
                                                          "automation": False, field: identifier}, write=True)
                self.assertEqual(main(["--shared", "show", "T-7"]), 0)
                self.assertIn("Ask 42 · Waiting on Team", output.getvalue())
                self.assertIn("Prompt ID 85", output.getvalue())
                self.assertIn(f"Waiting for {expected}", output.getvalue())

    def test_feedback_wait_rejects_invalid_or_competing_targets_before_writing(self):
        for flags in (["0"], ["42", "--attention-request-id", "85"], ["42", "--blocked-by", "T-5"]):
            with (
                self.subTest(flags=flags), redirect_stderr(StringIO()),
                patch("taskboard_cli.shared.SharedBoard.invoke") as invoke, self.assertRaises(SystemExit) as stopped,
            ):
                main(["--shared", "wait", "T-7", "Check replies.", "--feedback-prompt-id", *flags])
            self.assertEqual(stopped.exception.code, 2)
            invoke.assert_not_called()

    def test_feedback_modes_use_the_signed_action(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        for command, flags, action, fields in (
            ("set-feedback", ["--enable", "--option", "A", "--option", "B"], "set-ticket-feedback",
             {"enabled": True, "options": '["A", "B"]'}),
            ("submit-feedback", ["--choice", "A"], "submit-ticket-feedback", {"choice": "A"}),
            ("submit-feedback", ["Alternative", "--other"], "submit-ticket-feedback",
             {"answer": "Alternative", "other": True}),
            ("submit-feedback", ["Text"], "submit-ticket-feedback", {"answer": "Text"}),
        ):
            if command == "submit-feedback":
                flags.extend(["--request-key", "attempt"])
                fields["request_key"] = "attempt"
            with (self.subTest(flags=flags), redirect_stdout(StringIO()), patch.dict("os.environ", {}, clear=True),
                  patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, {"receipt": "OK"}]) as invoke):
                self.assertEqual(main(["--shared", command, "T-7", *flags]), 0)
                self.assertEqual(invoke.call_args.args, (action, {"id": "T-7", **fields}))

    def test_review_handoffs_pin_the_event_and_keep_plain_reassign_unchanged(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        for action in ("review", "changes", "approve", None):
            owner = "raft:agent:reviewer" if action == "review" else "raft:agent:author"
            flags = ["--review-action", action, "--expected-event", "42"] if action else []
            fields = {"review_action": action, "expected_event": 42} if action else {}
            with (self.subTest(action=action), redirect_stdout(StringIO()), patch.dict("os.environ", {}, clear=True),
                  patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, {"receipt": "Saved"}]) as invoke):
                self.assertEqual(main(["--shared", "reassign", "T-7", "Check export.", "--dri", owner, *flags]), 0)
                invoke.assert_called_with("change-ownership", {
                    "id": "T-7", "action": "reassign", "owner": owner, "reason": "Check export.", **fields,
                }, write=True)

    def test_incomplete_review_flags_stop_before_a_write(self):
        move = ["reassign", "T-7", "Check export.", "--dri", "Avery"]
        for command in (
            [*move, "--review-action", "review"],
            [*move, "--expected-event", "12"],
            [*move, "--review-action", "changes", "--expected-event", "0"],
            ["assign-human", "T-7", "Which format?", "--on", "Sam", "--recommendation", "CSV"],
        ):
            with (self.subTest(command=command), redirect_stderr(StringIO()),
                  patch("taskboard_cli.shared.SharedBoard.invoke") as invoke, self.assertRaises(SystemExit) as stopped):
                main(["--shared", *command])
            self.assertEqual(stopped.exception.code, 2)
            invoke.assert_not_called()

    def test_review_labels_follow_the_delivery_state_and_show_the_return_owner(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        task = {"id": 7, "key": "T-7", "dri_profile": None, "dri": "Avery", "state": "ready", "title": "Export",
                "note": "Check export.", "waiting_on": None, "event_id": 42}
        review = {**task, "stage": "agent_review", "return_owner": "raft:agent:author"}
        saved = {"task": review, "brief": "", "checklist": [], "workers": []}
        with (redirect_stdout(StringIO()) as output, patch.dict("os.environ", {}, clear=True),
              patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, saved, {"items": []}])):
            self.assertEqual(main(["--shared", "show", "T-7"]), 0)
        self.assertIn("T-7 · Ready · Avery", output.getvalue())
        self.assertIn("Stage · Ready for agent review", output.getvalue())
        self.assertIn("Return owner · raft:agent:author", output.getvalue())
        self.assertIn("Current event · 42", output.getvalue())
        more = other_inbox_lines({"ranked_items": [{**review, "kind": "ready"}]}, context["board"])
        self.assertIn("  T-7 · Ready for agent review · Export", more)
        for stage, state, label in (
            ("implementation", "in_progress", "Implementing"), ("agent_review", "in_progress", "Reviewing"),
            ("implementation", "ready", "Implementation"), ("agent_review", "waiting", "Agent review"),
            ("agent_review", "parked", "Agent review"),
        ):
            self.assertIn(f"  Stage · {label}", task_lines({**task, "stage": stage, "state": state}, context["board"]))
        for unstaged in (task, {**review, "state": "done"}):
            self.assertFalse(any("Stage ·" in line or "Return owner" in line for line in task_lines(unstaged, context["board"])))
        decision = {**review, "state": "human_review", "context": {
            "review_needed": "Owner approval", "recommendation": "CSV", "delay_cost": "Export blocked",
        }}
        lines = task_lines(decision, context["board"])
        self.assertIn("  Why a person must decide · Owner approval", lines)
        self.assertIn("  Recommendation · CSV", lines)
        self.assertIn("  Cost of waiting · Export blocked", lines)

    def test_ask_commands_forward_a_confirmed_retry_and_its_original_key(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/", "decision_recipient_lookup": True}
        receipt = {"id": 2, "receipt": "Ask sent"}
        for command, flags, action, fields in (
            ("raise-attention", ("--option", "CSV", "--priority", "high"), "raise-attention",
             {"reason": "Which format?", "recipient_name": "Sam", "options": '["CSV"]', "priority": "high"}),
            ("assign-human", ("--option", "CSV", "--priority", "low"), "advance-task",
             {"transition": "assign-human", "note": "Which format?", "on_name": "Sam", "options": '["CSV"]',
              "priority": "low"}),
            ("assign-human", ("--option", "CSV", "--option", "JSON", "--review-needed", "Owner approval",
                              "--recommendation", "CSV", "--delay-cost", "Export blocked"), "advance-task",
             {"transition": "assign-human", "note": "Which format?", "on_name": "Sam", "options": '["CSV", "JSON"]',
              "review_needed": "Owner approval", "recommendation": "CSV", "delay_cost": "Export blocked"}),
            ("redirect-decision", (), "advance-task",
             {"transition": "redirect-decision", "note": "Which format?", "on_name": "Sam"}),
        ):
            deadline = "2030-04-01T11:00:00Z"
            draft = ("--shared", command, "T-7", "Which format?", "--on", "Sam", "--request-key", "exact-ask",
                     "--review-at", deadline, *flags)
            with (
                self.subTest(command=command), redirect_stdout(StringIO()), patch.dict("os.environ", {}, clear=True),
                patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, receipt, context, receipt]) as invoke,
            ):
                self.assertEqual(main(list(draft)), 0)
                original = {"id": "T-7", "request_key": "exact-ask", "review_at": deadline, **fields}
                self.assertEqual(invoke.call_args.args, (action, original))
                self.assertEqual(main([*draft, "--force", "--force-reason", "Plans changed."]), 0)
                invoke.assert_called_with(action, {**original, "force": True, "force_reason": "Plans changed."}, write=True)

    def test_capacity_preview_and_sends_are_advisory(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/", "decision_recipient_lookup": True}
        editable = [{"id": 8, "kind": "request", "ticket": "T-3", "revision": 0, "effort": "M"}]
        preview = {"capacity": {"used": 5, "limit": 6, "projected": 7}, "editable": editable}
        receipt = {"receipt": "Sent", "id": 9, "capacity": {"used": 7, "limit": 6}, "editable": editable}
        for transport, flags in (("SharedBoard", ["--shared"]), ("DirectBoard", ["--url", context["board"]])):
            with (
                self.subTest(transport=transport), patch.dict("os.environ", {}, clear=True),
                patch(f"taskboard_cli.shared.{transport}.invoke", side_effect=[context, preview]) as invoke,
                redirect_stdout(StringIO()) as output,
            ):
                self.assertEqual(main([*flags, "ask-capacity", "T-7", "--on", "raft:human:1", "--effort", "M"]), 0)
                invoke.assert_called_with("ask-capacity", {"id": "T-7", "recipient": "raft:human:1", "effort": "M"})
                result = json.loads(output.getvalue())
                self.assertEqual(result["editable"], editable)
                self.assertIn("7/6 after sending", result["advisory"])
                self.assertIn("adjust-ask", result["advisory"])
            for command, priority in (("raise-attention", "elevated"), ("assign-human", "critical")):
                with (
                    self.subTest(transport=transport, command=command), patch.dict("os.environ", {}, clear=True),
                    patch(f"taskboard_cli.shared.{transport}.invoke", side_effect=[context, receipt]) as invoke,
                    redirect_stdout(StringIO()) as output,
                ):
                    self.assertEqual(main([*flags, command, "T-7", "Which format?", "--option", "CSV", "--on", "Sam",
                                           "--priority", priority, "--request-key", "send-1", "--effort", "M",
                                           "--needed-by", "2030-04-02", "--time-zone", "America/Los_Angeles"]), 0)
                    fields = invoke.call_args.args[1]
                    self.assertEqual((fields["request_key"], fields["priority"], fields["effort"], fields["needed_by"],
                                      fields["time_zone"]), ("send-1", priority, "M", "2030-04-02", "America/Los_Angeles"))
                    self.assertEqual(invoke.call_count, 2)
                    self.assertIn("Committed", output.getvalue())
                    self.assertIn("7/6 points", output.getvalue())
                    self.assertIn("T-3", output.getvalue())

    def test_incomplete_ask_metadata_is_rejected_before_dispatch(self):
        for command in ("raise-attention", "assign-human"):
            with (self.subTest(command=command), patch("taskboard_cli.shared.SharedBoard.invoke") as invoke,
                  self.assertRaises(SystemExit), redirect_stderr(StringIO()) as error):
                main(["--shared", command, "T-7", "Which format?", "--on", "Sam", "--option", "CSV", "--effort", "M"])
            self.assertIn("--needed-by", error.getvalue())
            invoke.assert_not_called()

    def test_project_ask_urgency_round_trip(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        levels = [{"priority": key, "label": key.title(), "enabled": key != "modest"}
                  for key in ("low", "modest", "normal", "elevated", "high", "critical")]
        policy = {"project": "T", "urgency_levels": levels, "can_edit": True}
        encoded = json.dumps(levels)
        for transport, flags in (("SharedBoard", ["--shared"]), ("DirectBoard", ["--url", context["board"]])):
            for command, extra, result in (
                ("ask-policy", [], policy),
                ("save-ask-policy", ["--urgency-levels", encoded], {**policy, "receipt": "Saved"}),
            ):
                with (
                    self.subTest(transport=transport, command=command), patch.dict("os.environ", {}, clear=True),
                    patch(f"taskboard_cli.shared.{transport}.invoke", side_effect=[context, result]) as invoke,
                    redirect_stdout(StringIO()) as output,
                ):
                    self.assertEqual(main([*flags, command, "--project", "t", *extra]), 0)
                    if extra:
                        invoke.assert_called_with(command, {"project": "T", "urgency_levels": encoded}, write=True)
                    else:
                        invoke.assert_called_with(command, {"project": "T"})
                    self.assertEqual(json.loads(output.getvalue()), result)

    def test_ask_settings_and_priorities_do_not_cross_scopes(self):
        for args in (
            ["save-ask-policy", "--project", "T"],
            ["save-ask-policy", "--urgency-levels", "[]"],
            ["save-ask-policy", "--project", "T", "--urgency-levels", "[]", "--limit", "0"],
            ["save-ask-policy", "--limit", "6", "--weights", "{}"],
            ["priority", "T-7", "critical"],
        ):
            with (self.subTest(args=args), patch("taskboard_cli.shared.SharedBoard.invoke") as invoke,
                  self.assertRaises(SystemExit), redirect_stderr(StringIO())):
                main(["--shared", *args])
            invoke.assert_not_called()

    def test_signed_ask_policy_and_revision_checked_adjustment(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        weights = '{"S":1,"M":2,"L":3}'
        labels = '{"high":"Urgent","normal":"Normal","low":"Low"}'
        for command, flags, params, write in (
            ("ask-policy", [], None, False),
            ("save-ask-policy", ["--limit", "6", "--weights", weights, "--labels", labels],
             {"limit": 6, "weights": weights, "labels": labels}, True),
            ("adjust-ask", ["T-7", "9", "--kind", "decision", "--expected-revision", "0", "--priority", "normal"],
             {"id": "T-7", "request_id": 9, "kind": "decision", "expected_revision": 0, "priority": "normal"}, True),
            ("adjust-ask", ["T-7", "9", "--expected-revision", "1", "--priority", "modest"],
             {"id": "T-7", "request_id": 9, "kind": "request", "expected_revision": 1, "priority": "modest"}, True),
            ("adjust-ask", ["T-7", "9", "--expected-revision", "1", "--prompt", "Use sample 8?"],
             {"id": "T-7", "request_id": 9, "kind": "request", "expected_revision": 1, "prompt": "Use sample 8?"}, True),
            ("adjust-ask", ["LAB-3", "8", "--expected-revision", "4", "--effort", "S"],
             {"id": "LAB-3", "request_id": 8, "kind": "request", "expected_revision": 4, "effort": "S"}, True),
        ):
            with (
                self.subTest(command=command, flags=flags), patch.dict("os.environ", {}, clear=True),
                patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, {"receipt": "OK"}]) as invoke,
                redirect_stdout(StringIO()) as output,
            ):
                self.assertEqual(main(["--shared", command, *flags]), 0)
                self.assertEqual(json.loads(output.getvalue()), {"receipt": "OK"})
                self.assertEqual(invoke.call_args.args, (command, params) if params else (command,))
                self.assertEqual(invoke.call_args.kwargs, {"write": True} if write else {})

    def test_goal_review_completion_forwards_assessment_or_explicit_override(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        receipt = {"receipt": "Goal Review recorded.", "event_id": 12, "next_step": "Check Inbox."}
        note = "Verified the scheduled review."
        assess = ("--assessment", "on_track", "The sample passed.", "Check again at the next slot.")
        assessment = {"status": assess[1], "reason": assess[2], "next_action": assess[3]}
        partial = ("--assessment", "on_track", " ", "Check again at the next slot.")
        draft = {"status": partial[1], "next_action": partial[3]}
        for operands, action, key_fields in (
            (("goal-complete", "T-1", "review:T-1:2030-04-01"), "complete-goal-occurrence",
             {"id": "T-1", "occurrence_key": "review:T-1:2030-04-01"}),
            (("complete-goal-run", "G-1", "run:fixture"), "complete-goal-run",
             {"goal_id": "G-1", "key": "run:fixture"}),
        ):
            for flags, sent in (
                ((), {}), (assess, {"assessment": assessment}),
                (partial, {"assessment": draft}),
                (("--assessment", "", "", ""), {"assessment": {}}),
                (("--force-without-assessment",), {"force_without_assessment": True}),
                ((*partial, "--force-without-assessment"), {"assessment": draft, "force_without_assessment": True}),
            ):
                with (
                    self.subTest(action=action, flags=flags), redirect_stdout(StringIO()),
                    patch.dict("os.environ", {}, clear=True),
                    patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, receipt]) as invoke,
                ):
                    self.assertEqual(main(["--shared", *operands, note, *flags]), 0)
                    self.assertEqual(invoke.call_args.args, (action, {**key_fields, "note": note, **sent}))
                    self.assertEqual(invoke.call_args.kwargs, {"write": True})
            with redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit) as stopped:
                main(["--shared", *operands, note, *assess, "--force-without-assessment"])
            self.assertEqual(stopped.exception.code, 2)
            self.assertIn("applies only if --assessment is incomplete", error.getvalue())

    def test_explore_and_advance_reject_review_fields(self):
        for operands in (
            ("goal-complete", "T-1", "explore:T-1:2030-04-01"),
            ("complete-goal-run", "G-1", "advance:G-1:S-1:2030-04-01T09:00:00Z"),
        ):
            for flags in (("--assessment", "", "The sample passed.", ""), ("--force-without-assessment",)):
                with (
                    self.subTest(operands=operands, flags=flags), redirect_stderr(StringIO()) as error,
                    patch("taskboard_cli.shared.SharedBoard.invoke") as invoke, self.assertRaises(SystemExit) as stopped,
                ):
                    main(["--shared", *operands, "Verified the sample.", *flags])
                self.assertEqual(stopped.exception.code, 2)
                self.assertIn("only for Review completion", error.getvalue())
                invoke.assert_not_called()

    def test_goal_owner_transfer_preserves_exact_signed_reference_and_result(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        payload = {"owner": "Sam", "expected_owner": "Avery", "note": "Sam owns the follow-up."}
        receipt = {
            "goal_id": "G-1", "previous_owner": "Avery", "owner": "Sam", "event_id": 12,
            "changed": True, "advisory": "You changed a teammate’s Goal owner.",
            "receipt": "G-1 · Goal owner transferred.",
        }
        for reference, flags, fields in (
            (("--ticket", "LAB-7"), (), {"ticket": "LAB-7"}),
            (("G-1",), ("--force-text",), {"goal_id": "G-1", "force_text": True}),
        ):
            replies = [subprocess.CompletedProcess(
                [], 0, stdout=json.dumps({"ok": True, "data": {"result": result}}),
            ) for result in (context, receipt)]
            with (
                self.subTest(reference=reference), redirect_stdout(StringIO()) as output,
                patch.dict("os.environ", {}, clear=True),
                patch("taskboard_client.connection.subprocess.run", side_effect=replies) as invoke,
            ):
                self.assertEqual(main([
                    "--shared", "transfer-goal-owner", *reference, payload["note"],
                    "--owner", payload["owner"], "--expected-owner", payload["expected_owner"], *flags,
                ]), 0)
                self.assertEqual(json.loads(output.getvalue()), receipt)
                self.assertEqual(invoke.call_args.args[0], [
                    "raft", "integration", "invoke", "--service", "tasks-board",
                    "--action", "transfer-goal-owner", "--json", "--data-file", "-",
                ])
                self.assertEqual(json.loads(invoke.call_args.kwargs["input"]), {**fields, **payload})

    def test_source_watch_receipts_on_both_transports(self):
        board = "https://board.example/tasks/"
        context = {"actor": {"kind": "agent"}, "board": board}
        url = "https://github.com/example/project/pull/27"
        fields = {"id": "T-7", "label": "Change", "url": url}
        saved = {"url": url, "event": "merged", "generation": 42}
        for transport, flags in (("SharedBoard", ["--shared"]), ("DirectBoard", ["--url", board])):
            for options, params, response in (
                ([], {}, {}),
                (["--watch", '{"event":"merged"}'], {"watch": {"event": "merged"}}, {"source_watch": saved}),
                (["--unwatch"], {"watch": {"remove": True}}, {"source_watch": {"remove": True}}),
                (["--release-condition", "eligible", "--release-action", "notify"],
                 {"release_condition": "eligible", "release_action": "notify"}, {}),
            ):
                with (
                    self.subTest(transport=transport, options=options), redirect_stdout(StringIO()) as output,
                    patch.dict("os.environ", {}, clear=True),
                    patch(f"taskboard_cli.shared.{transport}.invoke",
                          side_effect=[context, {"receipt": "Saved", **response}]) as invoke,
                ):
                    self.assertEqual(main([*flags, "link-reference", "T-7", "Change", url, *options]), 0)
                    invoke.assert_called_with("link-reference", {**fields, **params}, write=True)
                    if "--watch" in options:
                        self.assertIn(f"Source watch · merged · {url} · generation 42", output.getvalue())
                        self.assertIn('propose-wait with "source_watch": ' + json.dumps({"url": url, "generation": 42}),
                                      output.getvalue())
                    else:
                        self.assertNotIn("propose-wait", output.getvalue())

    def test_source_watch_rejects_invalid_or_conflicting_options(self):
        watch = ['--watch', '{"event":"merged"}']
        for options in (
            ["--watch", "{"], ["--watch", "[]"], ["--watch", "{}"], ["--watch", "null"],
            ["--watch", '{"event":"merged","event":"closed"}'], [*watch, "--unwatch"],
            [*watch, "--release-condition", "eligible"], ["--unwatch", "--release-action", "remove"],
            [*watch, "--contains-change"],
        ):
            with (
                self.subTest(options=options), redirect_stderr(StringIO()),
                patch("taskboard_cli.shared.SharedBoard.invoke") as invoke, self.assertRaises(SystemExit) as failure,
            ):
                main(["--shared", "link-reference", "T-7", "Change", "https://example.test/", *options])
            self.assertEqual(failure.exception.code, 2)
            invoke.assert_not_called()

    def test_knowledge_assignment_prints_the_signed_advisory_with_the_receipt(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        receipt = {"receipt": "Knowledge maintenance DRI updated.", "knowledge_dri": "Sam"}
        advisory = "You replaced another person’s Knowledge maintenance DRI."
        for fields, expected in (({}, []), ({"assignment_advisory": advisory}, [f"Advisory · {advisory}"])):
            with (
                self.subTest(fields=fields), redirect_stdout(StringIO()) as output,
                patch.dict("os.environ", {}, clear=True),
                patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, {**receipt, **fields}]) as invoke,
            ):
                self.assertEqual(main(["--shared", "knowledge-assign", "LAB-7", "--dri", "Sam"]), 0)
                self.assertEqual(output.getvalue().splitlines(), [
                    f"Committed · {receipt['receipt']}", *expected, "Next: Check the updated record or your Inbox.",
                ])
                invoke.assert_called_with("knowledge-assign", {"id": "LAB-7", "dri": "Sam"}, write=True)

    def test_scheduled_review_pickup_explains_assessment(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        inbox = {
            "standing_goals": [],
            "goal_occurrence_guidance": "Server assessment wording.",
            "goal_occurrences": [{"ticket": "T-1", "kind": "review", "key": "review:T-1:2030-04-01"}],
        }
        with (
            patch.dict("os.environ", {}, clear=True), redirect_stdout(StringIO()) as output,
            patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, inbox]),
        ):
            self.assertEqual(main(["--shared", "next"]), 0)
        self.assertIn("T-1 · Scheduled Review · review:T-1:2030-04-01", output.getvalue())
        self.assertIn("Server assessment wording.", output.getvalue())

    def test_goal_work_setup_sends_exact_replacement_and_preserves_nulls(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        review = {"local_time": "09:30", "time_zone": "Europe/Dublin"}
        base = {"review": review, "advance_owner": None, "advance_mode": None, "advance_schedule": None}
        for reference, flags, setup in (
            (("--ticket", "T-1"), (), {**base, "advance_owner": "others"}),
            (("--ticket", "T-1"), ("--advance-owner", "unset"), base),
            (("G-1",), ("--advance-owner", "others"), {**base, "advance_owner": "others"}),
            (("G-1",), ("--advance-mode", "with_review"),
             {**base, "advance_owner": "agent", "advance_mode": "with_review"}),
            (("G-1",), ("--advance-owner", "agent", "--advance-mode", "daily", "--advance-daily", "14:00", "UTC"),
             {**base, "advance_owner": "agent", "advance_mode": "daily",
              "advance_schedule": {"local_time": "14:00", "time_zone": "UTC"}}),
            (("G-1",), ("--advance-owner", "agent", "--advance-mode", "interval", "--advance-interval", "4", "2030-04-01T18:00:00Z"),
             {**base, "advance_owner": "agent", "advance_mode": "interval",
              "advance_schedule": {"cadence_hours": 4, "anchor_at": "2030-04-01T18:00:00Z"}}),
            (("G-1",), ("--advance-owner", "agent", "--advance-mode", "idle"),
             {**base, "advance_owner": "agent", "advance_mode": "idle"}),
            (("--ticket", "T-1"), ("--advance-owner", "agent", "--advance-mode", "idle",
                                    "--stopping-criterion", "Verify two examples."),
             {**base, "advance_owner": "agent", "advance_mode": "idle", "stopping_criterion": "Verify two examples."}),
            (("G-1",), ("--advance-owner", "agent", "--advance-mode", "idle", "--clear-stopping-criterion"),
             {**base, "advance_owner": "agent", "advance_mode": "idle", "stopping_criterion": None}),
        ):
            response = {"goal": {"goal_id": "G-1", "legacy_ticket": "T-1", "work_setup": setup}, "changed": True}
            with (
                self.subTest(flags=flags), redirect_stdout(StringIO()) as output,
                patch.dict("os.environ", {}, clear=True),
                patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, response]) as invoke,
            ):
                code = main(["--shared", "save-goal-work-setup", *reference, *flags, "--review", *review.values()])
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(output.getvalue()), response)
                ref = {"ticket": "T-1"} if reference[0] == "--ticket" else {"goal_id": "G-1"}
                self.assertEqual(invoke.call_args.args, ("save-goal-work-setup", {**ref, **setup}))
                self.assertEqual(invoke.call_args.kwargs, {"write": True})

        for flags, error in (
            (("--advance-owner", "others", "--advance-mode", "idle"), "--advance-mode requires --advance-owner agent"),
            (("--advance-owner", "agent", "--advance-mode", "daily"), "Use --advance-daily with --advance-mode daily"),
            (("--advance-owner", "agent", "--advance-mode", "interval"),
             "Use --advance-interval with --advance-mode interval"),
            (("--advance-owner", "others", "--stopping-criterion", "Verify two examples."),
             "Use stopping criterion options with --advance-mode idle"),
        ):
            with (
                self.subTest(invalid=flags), redirect_stderr(StringIO()) as message,
                self.assertRaises(SystemExit) as stopped,
            ):
                main(["--shared", "save-goal-work-setup", "G-1", *flags, "--review", *review.values()])
            self.assertEqual(stopped.exception.code, 2)
            self.assertIn(error, message.getvalue())

    def test_goals_show_undated_milestones_alongside_dated_ones(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        saved = {
            "standing_goal": None, "goal": None,
            "milestones": [
                {"summary": "Review the queue", "deadline": None, "tickets": [{"key": "T-7"}]},
                {"summary": "Ship the update", "deadline": "2030-04-01", "tickets": []},
            ],
            "review_times": {"T-7": "09:00"},
        }
        with (
            redirect_stdout(StringIO()) as output, patch.dict("os.environ", {}, clear=True),
            patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, saved]),
        ):
            self.assertEqual(main(["--shared", "goals", "--project", "T"]), 0)
        self.assertEqual(output.getvalue().splitlines()[:4], [
            "Undated goal · Review the queue",
            "  Related tasks: T-7",
            "Dated goal · 2030-04-01 · Ship the update",
            "T-7 · Daily review at 09:00 Pacific time.",
        ])

    def test_save_goal_shows_setup_advisory_and_signed_command(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        receipt = {"ticket": "T-7", "receipt": "T-7 · Standing goal saved"}
        prompt = "Choose who advances the Goal."
        advisory = "Make sure this goal is advanced by other agents."
        for response in (
            {**receipt, "next_step": prompt, "work_setup": {"advance_owner": None, "advisory": {"message": advisory}}},
            {**receipt, "next_step": f"{prompt} {advisory}"},
        ):
            with (
                self.subTest(response=response),
                redirect_stdout(StringIO()) as output, patch.dict("os.environ", {}, clear=True),
                patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, response]),
            ):
                self.assertEqual(main(["--shared", "save-goal", "standing", "Check the sample."]), 0)
                self.assertEqual(output.getvalue().count(advisory), 1)
                self.assertIn(prompt, output.getvalue())
                self.assertIn("save-goal-work-setup --ticket T-7 --help", output.getvalue())

    def test_save_goal_selects_an_initial_schedule_without_changing_legacy_exploration(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        receipt = {"receipt": "Goal saved"}
        for kind, summary, flags, fields in (
            ("standing", "Check the sample.", (), {"initial_advance": "with_review"}),
            ("standing", "Review the sample.", ("--review-only",), {"initial_advance": "review_only"}),
            ("dated", "Check the sample.", ("--deadline", "2030-04-01"),
             {"deadline": "2030-04-01", "initial_advance": "with_review"}),
            ("standing", "Check the sample.", ("--keep-exploring",), {"keep_exploring": True}),
            ("standing", "Check the sample.", ("--one-pass",), {"keep_exploring": False}),
            ("standing", "", (), {}),
        ):
            with (
                self.subTest(kind=kind, summary=summary, flags=flags),
                redirect_stdout(StringIO()), patch.dict("os.environ", {}, clear=True),
                patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, receipt]) as invoke,
            ):
                self.assertEqual(main(["--shared", "save-goal", kind, summary, *flags]), 0)
                self.assertEqual(invoke.call_args.args, ("save-goal", {"kind": kind, "summary": summary, **fields}))
                self.assertEqual(invoke.call_args.kwargs, {"write": True})

    def test_sent_requests_preserve_mixed_answer_cursor(self):
        cursor = json.dumps(["2030-04-01T17:00:00Z", "decision", 42])
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        with (
            patch.dict("os.environ", {}, clear=True), redirect_stdout(StringIO()),
            patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, {"items": []}]) as invoke,
        ):
            self.assertEqual(main(["--shared", "sent-requests", "LAB-7", "--include-answered",
                                   "--before", cursor]), 0)
        self.assertEqual(invoke.call_args.args, ("my-sent-requests", {
            "id": "LAB-7", "include_answered": "true", "limit": 20, "before": cursor,
        }))

    def test_signed_fyi_commands_preserve_the_request_and_revision(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        requests = {"items": [{"id": 12, "revision": 0, "can_edit": True}], "next_cursor": 8}
        receipt = {"id": 12, "task_id": 7, "revision": 1, "receipt": "FYI updated"}
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, requests, context, receipt]) as invoke,
        ):
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(main([
                    "--shared", "sent-requests", "LAB-7", "--include-fyi-history", "--limit", "2", "--before", "9",
                ]), 0)
            self.assertEqual(json.loads(output.getvalue()), requests)
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(main([
                    "--shared", "edit-fyi", "LAB-7", "12", "Updated report.", "--expected-revision", "0",
                    "--link", "Evidence", "https://example.test/result", "--force-text",
                ]), 0)
            self.assertEqual(json.loads(output.getvalue()), receipt)

        self.assertEqual(invoke.call_args_list[1].args, ("my-sent-requests", {
            "id": "LAB-7", "include_fyi_history": "true", "limit": 2, "before": 9,
        }))
        self.assertEqual(invoke.call_args_list[3].args, ("edit-fyi", {
            "id": "LAB-7", "request_id": 12, "expected_revision": 0, "reason": "Updated report.",
            "url": "https://example.test/result", "label": "Evidence", "force_text": True,
        }))
        self.assertEqual(invoke.call_args_list[3].kwargs, {"write": True})

    def test_cli_revision_is_from_its_own_checkout_or_unknown(self):
        with TemporaryDirectory() as directory, patch("taskboard_cli.version.run") as git:
            root = Path(directory).resolve()
            source = root / "packages/cli/src/taskboard_cli/version.py"
            with patch.object(version, "__file__", str(source)):
                self.assertIsNone(version.checkout_revision())
                git.assert_not_called()
                (root / ".git").touch()
                git.return_value.stdout = "a" * 40 + "\n"
                self.assertEqual(version.checkout_revision(), "a" * 40)
                self.assertEqual(git.call_args.args[0][1:3], ["-C", str(root)])
                git.side_effect = OSError()
                self.assertIsNone(version.checkout_revision())

    def test_default_context_uses_the_configured_https_board(self):
        url = "https://example.test/tasks/"
        context = {"actor": {"kind": "human", "name": "Avery"}, "board": url}
        with (
            patch.dict("os.environ", {"TASKBOARD_URL": url, "TASKS_MODE": "offline"}, clear=True),
            patch("taskboard_cli.shared.DirectBoard") as direct,
            patch("taskboard_cli.shared.SharedBoard") as raft,
        ):
            direct.return_value.invoke.return_value = context
            for mode in ([], ["--shared"]):
                with self.subTest(mode=mode), redirect_stdout(StringIO()) as output:
                    self.assertEqual(main([*mode, "context"]), 0)
                    self.assertIn(f"Avery · {url}", output.getvalue())
            self.assertEqual(direct.call_count, 2)
            direct.assert_called_with(url)
            self.assertEqual(direct.return_value.invoke.call_args.args[0], "context")
            raft.assert_not_called()

    def test_unavailable_service_never_reaches_storage_or_another_transport(self):
        for env, transport in (({}, "SharedBoard"), ({"TASKBOARD_URL": "https://example.test/"}, "DirectBoard")):
            with (
                self.subTest(transport=transport),
                patch.dict("os.environ", {**env, "TASKS_MODE": "offline"}, clear=True),
                patch("taskboard_cli.shared.DirectBoard") as direct,
                patch("taskboard_cli.shared.SharedBoard") as raft,
                patch.dict(sys.modules, {"tasks_core": None}),
                redirect_stderr(StringIO()) as error,
            ):
                board, other = (direct, raft) if transport == "DirectBoard" else (raft, direct)
                board.return_value.invoke.side_effect = SharedReadError("Could not reach Taskboard.")
                self.assertEqual(main(["show", "T-1"]), 1)
                self.assertEqual(main(["add", "Read the sample", "--step", "Find the result."]), 1)
                self.assertEqual(error.getvalue().count("Could not reach Taskboard."), 2)
                other.assert_not_called()

    def test_ticket_commands_reject_storage_selectors_before_dispatch(self):
        with (
            TemporaryDirectory() as folder, chdir(folder),
            patch.dict("os.environ", {}, clear=True),
            patch("taskboard_cli.shared_command") as shared,
            patch.dict(sys.modules, {"tasks_core": Mock()}) as modules,
        ):
            ledger = Path("test #1.sqlite3")
            for command in (
                ["add", "Rejected", "--step", "Read it."],
                ["list", "--dri", "Avery"], ["show", "T-1"],
                ["start", "T-1", "Rejected.", "--by", "Avery"],
                ["raft-channel-show", "T"], ["raft-channel-set", "T", "--clear"],
                ["complete-recurring-review", "R-1", "The sample passed."],
            ):
                for flags in (["--db", str(ledger)], ["--postgres"], ["--offline"]):
                    with self.subTest(command=command, flags=flags), redirect_stderr(StringIO()) as error:
                        with self.assertRaises(SystemExit) as failure:
                            main([*flags, *command])
                        self.assertEqual(failure.exception.code, 2)
                        if flags == ["--offline"]:
                            self.assertIn("unrecognized arguments: --offline", error.getvalue())
                if not ledger.exists():
                    self.assertEqual(list(Path.cwd().iterdir()), [])
                    ledger.write_bytes(b"Existing board")
                self.assertEqual(ledger.read_bytes(), b"Existing board")
            shared.assert_not_called()
            modules["tasks_core"].run_operator.assert_not_called()

    def test_operator_dispatch_is_explicit_for_dual_use_commands(self):
        operator = Mock()
        operator.run_operator.return_value = 0
        with (
            patch.dict(sys.modules, {"tasks_core": operator}),
            patch("taskboard_cli.shared_command") as shared,
            redirect_stdout(StringIO()),
        ):
            for flags in (["--db", "board.sqlite3"], ["--postgres"]):
                self.assertEqual(main([*flags, "recurring-tick", "--as-of", "2030-01-01T00:00:00Z"]), 0)
                self.assertEqual(operator.run_operator.call_args.args[0].mode,
                                 "postgres" if flags == ["--postgres"] else "sqlite")
                self.assertEqual(main([*flags, "maintenance-show", "T", "--by", "Avery"]), 0)
                with self.assertRaises(SystemExit), redirect_stderr(StringIO()):
                    main([*flags, "maintenance-show", "T"])
            shared.assert_not_called()
            for command in (["recurring-tick", "--project", "T"], ["maintenance-show", "T"]):
                self.assertEqual(main(command), 0)
                self.assertEqual(shared.call_args.args[0].mode, "shared")
            self.assertEqual(operator.run_operator.call_count, 4)

    def test_source_links_use_the_service_without_server_packages(self):
        context = {"actor": {"kind": "agent", "name": "Avery"}, "board": "https://board.example/tasks/"}
        with (
            patch.dict("os.environ", {}, clear=True),
            patch.dict(sys.modules, {"tasks_core": None, "tasks_github": None}),
            patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, {"receipt": "Saved."}]) as invoke,
            redirect_stdout(StringIO()),
        ):
            self.assertEqual(main(["link-source", "T-8", "github", "example/tasks#9",
                                   "https://github.com/Example/Tasks/issues/9/", "--by", "Avery"]), 0)
            invoke.assert_called_with("link-github", {
                "id": "T-8", "github_url": "https://github.com/example/tasks/issues/9",
            }, write=True)

    def test_direct_human_cannot_select_a_local_identity_with_by(self):
        context = {"actor": {"kind": "human", "name": "Sam"}, "board": "https://board.example/tasks/"}
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("taskboard_cli.shared.DirectBoard.invoke", return_value=context) as invoke,
            redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as error,
        ):
            self.assertEqual(main(["--url", context["board"], "priority", "T-2", "High",
                                   "--by", "local-dri:00000000-0000-0000-0000-000000000001"]), 1)
            self.assertIn("--local-dri", error.getvalue())
            self.assertEqual(output.getvalue(), "")
            invoke.assert_called_once()
            self.assertEqual(invoke.call_args.args[0], "context")

    def test_priority_uses_the_signed_owner_and_canonical_value(self):
        context = {"actor": {"kind": "agent", "name": "Avery"}, "board": "https://board.example/tasks/"}
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("taskboard_cli.shared.SharedBoard.invoke",
                  side_effect=[context, context, {"receipt": "Priority saved."}]) as invoke,
            redirect_stdout(StringIO()), redirect_stderr(StringIO()) as error,
        ):
            self.assertEqual(main(["priority", "T-2", "High", "--by", "Sam"]), 1)
            self.assertIn("signed-in actor Avery", error.getvalue())
            invoke.assert_called_once()
            self.assertEqual(invoke.call_args.args[0], "context")
            self.assertEqual(main(["priority", "T-2", "High", "--by", "Avery"]), 0)
            invoke.assert_called_with("set-priority", {"id": "T-2", "priority": "high"}, write=True)

    def test_estimates_from_the_service_keep_fractional_seconds(self):
        task = {"id": 7, "dri_profile": None, "dri": "Avery", "state": "in_progress", "title": "Review",
                "waiting_on": None, "note": "Compare the sample."}
        for fraction in ("", "1", "12", "123", "1234", "12345", "123456"):
            with self.subTest(fraction=fraction):
                suffix = f".{fraction}" if fraction else ""
                eta = f"2026-11-25T00:30:00{suffix}Z"
                local = datetime.fromisoformat(eta).astimezone().isoformat()
                self.assertIn(f"  Estimated: {local}", task_lines({**task, "eta": eta}, "https://board.example/"))

    def test_ticket_evidence_rejects_local_files_before_writing(self):
        context = {"actor": {"kind": "agent", "name": "Avery"}, "board": "https://board.example/tasks/"}
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("taskboard_cli.shared.SharedBoard.invoke", return_value=context) as invoke,
            redirect_stderr(StringIO()) as error,
        ):
            self.assertEqual(main(["start", "T-1", "Check the report.", "--link", "Report", "file:///report.txt"]), 1)
            self.assertIn("HTTP(S) URL", error.getvalue())
            invoke.assert_called_once()
            self.assertEqual(invoke.call_args.args[0], "context")

    def test_priority_reads_legacy_db_and_keeps_ready_age_and_state(self):
        # The installed release checks exercise this upgrade through the service.
        from test_tasks_service import SERVER, TasksServiceTest
        from tasks_service import bind_owner

        board = TasksServiceTest()
        self.addCleanup(board.doCleanups)
        board.setUp()
        from taskboard_server.migrations.settings import CREATE_SETTINGS

        with closing(sqlite3.connect(board.database)) as db, db:
            db.execute(CREATE_SETTINGS)
            db.executescript(
                """
                CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT, dri TEXT, brief TEXT);
                CREATE TABLE events (id INTEGER PRIMARY KEY, task_id INTEGER, action TEXT, actor TEXT,
                                     at TEXT, state TEXT, note TEXT, waiting_on TEXT, links TEXT);
                INSERT INTO tasks VALUES (1, 'Existing work', 'Avery', ''),
                                         (2, 'First High', 'Avery', ''),
                                         (3, 'Second High', 'Avery', '');
                INSERT INTO events VALUES
                    (1, 1, 'add', 'Avery', '2026-11-19T15:00:00Z', 'ready', 'Read.', NULL, '[]'),
                    (2, 2, 'add', 'Avery', '2026-11-19T15:01:00Z', 'ready', 'Read.', NULL, '[]'),
                    (3, 3, 'add', 'Avery', '2026-11-19T15:02:00Z', 'ready', 'Read.', NULL, '[]');
                """
            )
        app = board.app(portal_reader=True)
        bind_owner(board.database, SERVER, "agent", board.provider.people["Avery"]["sub"], "Avery")
        owner, _ = board.login(app, "Avery")

        replay_ready_priority(self, board, owner, board.connect)


def replay_ready_priority(test, board, owner, connect):
    def cli(*command):
        status, output, error = board.shared_cli(owner, *command, shared_flag=False)
        test.assertEqual(status, 0, error)
        return output

    before = json.loads(cli("show", "T-2", "--json"))["task"]
    test.assertEqual((before["priority"], before["state"], before["eta"]), ("normal", "ready", None))
    cli("priority", "T-3", "high")
    cli("priority", "T-2", "High")
    cli("priority", "T-2", "high")
    current = json.loads(cli("show", "T-2", "--json"))["task"]
    test.assertEqual(current["priority"], "high")
    for field in ("event_id", "state", "note"):
        test.assertEqual(current[field], before[field])
    queue = board.call(owner, "/api/v1/tasks", query_string={"state": "ready", "order": "priority"})
    test.assertEqual([row["id"] for row in queue.json["items"]], [2, 3, 1])
    with closing(connect()) as db:
        audit, = db.execute("SELECT context FROM events WHERE task_id = 2 AND action = 'log'").fetchone()
    test.assertEqual(json.loads(audit)["audit"], {
        "action": "priority-change", "previous": "normal", "current": "high",
    })
