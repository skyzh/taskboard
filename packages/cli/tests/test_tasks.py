"""Exercise the CLI against disposable databases."""

from tools.checkout import ROOT

from contextlib import chdir, closing, redirect_stderr, redirect_stdout
from datetime import datetime
from io import StringIO
import json
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from legacy_tasks import LEGACY_TASKS, legacy_main, operator_command
from taskboard_cli import main
from taskboard_cli.shared import shared_next
from taskboard_client import SharedReadError


TASKS = ROOT / "tasks"
LEGACY_CHECKLIST_SCHEMA = """
    CREATE TABLE task_steps (
        task_id INTEGER NOT NULL REFERENCES tasks (id),
        position INTEGER NOT NULL,
        label TEXT NOT NULL,
        checked INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (task_id, position)
    )
"""


class TasksTest(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name).resolve()
        self.db = self.folder / "test #1.sqlite3"
        self.board_file = self.folder / "test #1.sqlite3.tasks.board.html"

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

    def run_tasks(self, *args, code=0, stderr=False, public=False):
        entrypoint = TASKS if public or operator_command(args) else LEGACY_TASKS
        result = subprocess.run(
            [sys.executable, entrypoint, "--db", str(self.db), *args],
            cwd=self.folder, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, code, result.stderr or result.stdout)
        return result.stderr if stderr or code != 0 else result.stdout

    def run_tasks_in_process(self, *args, code=0, stderr=False):
        output, errors = StringIO(), StringIO()
        with chdir(self.folder), redirect_stdout(output), redirect_stderr(errors):
            result = legacy_main(["--db", str(self.db), *args])
        self.assertEqual(result, code, errors.getvalue() or output.getvalue())
        return errors.getvalue() if stderr or code != 0 else output.getvalue()

    def add(self, title="Check the sample release", *, dri="Avery"):
        return self.run_tasks(
            "add", title, "--dri", dri, "--by", "Sam", "--step", "Check the release notes.",
        )

    def change(self, command, note, *extra, number="T-1", by="Avery", code=0):
        return self.run_tasks(command, number, note, "--by", by, *extra, code=code)

    def board(self):
        path = Path(self.run_tasks("board").strip())
        self.assertEqual(path, self.board_file)
        return path.read_text(encoding="utf-8")

    def test_historical_evidence_preserves_multiple_links(self):
        self.add()
        proof = self.folder / "local-proof.txt"
        proof.write_text("Synthetic evidence.", encoding="utf-8")
        self.change(
            "start", "Check both links.", "--link", "Local proof", str(proof),
            "--link", "Review", "https://example.test/review",
        )
        detail = self.run_tasks("show", "T-1")
        self.assertIn("Local proof", detail)
        self.assertIn("https://example.test/review", detail)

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
                                 "disposition": "action", "details": ""}),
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

    def test_ask_commands_forward_a_confirmed_retry_and_its_original_key(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/", "decision_recipient_lookup": True}
        receipt = {"id": 2, "receipt": "Ask sent"}
        for command, flags, action, fields in (
            ("raise-attention", ("--option", "CSV", "--priority", "high"), "raise-attention",
             {"reason": "Which format?", "recipient_name": "Sam", "options": '["CSV"]', "priority": "high"}),
            ("assign-human", ("--option", "CSV", "--priority", "low"), "advance-task",
             {"transition": "assign-human", "note": "Which format?", "on_name": "Sam", "options": '["CSV"]',
              "priority": "low"}),
            ("redirect-decision", (), "advance-task",
             {"transition": "redirect-decision", "note": "Which format?", "on_name": "Sam"}),
        ):
            draft = ("--shared", command, "T-7", "Which format?", "--on", "Sam", "--request-key", "exact-ask", *flags)
            with (
                self.subTest(command=command), redirect_stdout(StringIO()), patch.dict("os.environ", {}, clear=True),
                patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, receipt, context, receipt]) as invoke,
            ):
                self.assertEqual(main(list(draft)), 0)
                original = {"id": "T-7", "request_key": "exact-ask", **fields}
                self.assertEqual(invoke.call_args.args, (action, original))
                self.assertEqual(main([*draft, "--force", "--force-reason", "Plans changed."]), 0)
                invoke.assert_called_with(action, {**original, "force": True, "force_reason": "Plans changed."}, write=True)

    def test_goal_review_completion_forwards_assessment_or_explicit_override(self):
        context = {"actor": {"kind": "agent"}, "board": "https://board.example/tasks/"}
        receipt = {"receipt": "Goal Review recorded.", "event_id": 12}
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
            "goal_occurrences": [{"ticket": "T-1", "kind": "review", "key": "review:T-1:2030-04-01"}],
        }
        with (
            patch.dict("os.environ", {}, clear=True), redirect_stdout(StringIO()) as output,
            patch("taskboard_cli.shared.SharedBoard.invoke", side_effect=[context, inbox]),
        ):
            self.assertEqual(main(["--shared", "next"]), 0)
        self.assertIn("T-1 · Scheduled Review · review:T-1:2030-04-01", output.getvalue())
        self.assertIn("--assessment STATUS REASON NEXT_ACTION", output.getvalue())
        self.assertIn("--force-without-assessment", output.getvalue())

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
            direct.return_value.invoke.assert_called_with("context")
            raft.assert_not_called()

    def test_unavailable_default_server_never_reaches_storage(self):
        url = "https://example.test/tasks/"
        with (
            patch.dict("os.environ", {"TASKBOARD_URL": url}, clear=True),
            patch("taskboard_cli.shared.DirectBoard") as direct,
            patch("tasks_core.run_local") as storage,
            redirect_stderr(StringIO()) as error,
        ):
            direct.return_value.invoke.side_effect = SharedReadError("Could not reach Taskboard.")
            self.assertEqual(main(["show", "T-1"]), 1)
            self.assertEqual(main(["add", "Read the sample", "--step", "Find the result."]), 1)
            self.assertEqual(error.getvalue().count("Could not reach Taskboard."), 2)
            storage.assert_not_called()

    def test_public_sqlite_flags_do_not_create_or_change_an_ordinary_ledger(self):
        def reject(*command):
            with redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit) as failure:
                main(list(command))
            self.assertEqual(failure.exception.code, 2)
            self.assertIn("require a running Taskboard server", error.getvalue())

        with chdir(self.folder), patch.dict("os.environ", {}, clear=True):
            reject("--db", str(self.db), "add", "Rejected", "--step", "Read it.")
            reject("--offline", "list", "--dri", "Avery")
            self.assertEqual(list(self.folder.iterdir()), [])

            self.add()
            before = self.db.read_bytes()
            reject("--db", str(self.db), "show", "T-1")
            reject("--offline", "--db", str(self.db), "start", "T-1", "Rejected.", "--by", "Avery")
            self.assertEqual(self.db.read_bytes(), before)

    def test_raft_channel_commands_require_the_server_connection(self):
        self.add()
        before = self.db.read_bytes()
        for action in (("raft-channel-show", "T"), ("raft-channel-set", "T", "--clear")):
            with self.subTest(command=action[0]):
                error = self.run_tasks("--offline", *action, code=2, public=True)
                self.assertIn("require a running Taskboard server", error)
        self.assertEqual(self.db.read_bytes(), before)

    def test_offline_recurring_review_requires_the_server_without_writing_the_ledger(self):
        command = ("complete-recurring-review", "R-1", "The sample passed.")
        error = self.run_tasks("--offline", *command, code=2, public=True)
        self.assertIn("require a running Taskboard server", error)
        self.assertEqual(list(self.folder.iterdir()), [])

        self.add()
        before = self.db.read_bytes()
        error = self.run_tasks("--offline", *command, "--by", "Avery", code=2, public=True)
        self.assertIn("require a running Taskboard server", error)
        self.assertNotIn("Traceback", error)
        self.assertEqual(self.db.read_bytes(), before)
        help_text = self.run_tasks("--offline", command[0], "--help", public=True)
        self.assertIn("usage: tasks complete-recurring-review", help_text)
        self.assertIn("--details", help_text)
        self.assertIn("Check the sample release", self.run_tasks("--offline", "list"))

    def test_offline_show_prints_unique_related_links_without_rewriting_work(self):
        self.add("Compare T-2 with t-002, T-999 and T-1")
        self.add("Original source")
        self.add("Historical context")
        self.change("log", "Earlier notes refer to T-3.")
        self.change("start", "Current record.")
        before = self.db.read_bytes()

        shown = self.run_tasks("show", "T-1")
        related = shown.split("Related tasks\n", 1)[1].split("\n\n", 1)[0].splitlines()
        self.assertEqual(related, [
            f"  T-2 · Original source · {self.board_file.as_uri()}#task-2",
            f"  T-3 · Historical context · {self.board_file.as_uri()}#task-3",
        ])
        self.assertIn("Current step: Current record.", shown)
        self.assertEqual(self.db.read_bytes(), before)

    def test_priority_reads_legacy_db_and_keeps_ready_age_and_state(self):
        with closing(sqlite3.connect(self.db)) as db, db:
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
            db.execute(LEGACY_CHECKLIST_SCHEMA)
        before = self.db.read_bytes()
        legacy_detail = self.run_tasks("show", "T-1")
        self.assertIn("Priority: Normal", legacy_detail)
        self.assertNotIn("Estimated:", legacy_detail)
        self.assertTrue(self.run_tasks("next", "--dri", "Avery").startswith("T-1 · Ready"))
        self.assertEqual(self.db.read_bytes(), before)

        self.assertIn("owned by Avery", self.change("priority", "high", number="T-2", by="Sam", code=1))
        self.change("priority", "high", number="T-3")
        self.change("priority", "High", number="T-2")
        self.change("priority", "high", number="T-2")
        self.assertTrue(self.run_tasks("next", "--dri", "Avery").startswith("T-2 · Ready"))
        detail = self.run_tasks("show", "T-2")
        self.assertEqual(detail.count("Priority changed from Normal to High."), 1)
        with closing(sqlite3.connect(self.db)) as db:
            audit, = db.execute("SELECT context FROM events WHERE task_id = 2 AND action = 'log'").fetchone()
        self.assertEqual(json.loads(audit), {
            "audit": {"action": "priority-change", "previous": "normal", "current": "high"},
        })
        self.assertIn("Next step: Read.", detail)
        self.change("park", "Check next year.", "--review-after", "2099-01-01", number="T-2")
        self.assertTrue(self.run_tasks("next", "--dri", "Avery").startswith("T-3 · Ready"))
        self.change("start", "Start now.", number="T-3")
        self.change("wait", "Wait for review.", "--on", "Sam", number="T-3")
        self.change("priority", "normal", number="T-3")
        self.assertIn("Waiting on: Sam", self.run_tasks("show", "T-3"))
        self.assertTrue(self.run_tasks("next", "--dri", "Avery").startswith("T-1 · Ready"))
        self.assertIn("Priority High", self.board())

    def test_ticket_blocker_keeps_owner_and_tracks_current_chain(self):
        for title in ("Deliver release", "Check samples", "Get signed file"):
            self.add(title)
        self.enterContext(patch.object(self, "run_tasks", self.run_tasks_in_process))
        for number in ("T-1", "T-2", "T-3"):
            self.change("start", "Continue the check.", number=number)
        self.assertIn("owned by Avery", self.change(
            "wait", "Wait for samples.", "--blocked-by", "T-2", by="Sam", code=1,
        ))
        self.change("wait", "Wait for samples.", "--blocked-by", "T-2")
        self.change("wait", "Wait for signature.", "--blocked-by", "T-3", number="T-2")
        before = self.db.read_bytes()
        self.assertIn("T-3 → T-1 → T-2 → T-3", self.change(
            "wait", "Introduces a cycle.", "--on", "T-1", number="T-3", code=1,
        ))
        self.assertIn("dependency cycle", self.change(
            "wait", "Introduces a self cycle.", "--blocked-by", "T-3", number="T-3", code=1,
        ))
        self.assertIn("T-999 does not exist", self.change(
            "wait", "Invalid blocker.", "--blocked-by", "T-999", number="T-3", code=1,
        ))
        self.assertEqual(self.db.read_bytes(), before)
        self.assertIn("Blocked by T-2 (Waiting) → T-3 (In progress)", self.run_tasks("list", "--status", "waiting"))

        self.change("done", "File signed.", number="T-3")
        blocked = self.run_tasks("show", "T-1")
        self.assertIn("T-1 · Waiting · Avery", blocked)
        self.assertIn("Blocked by T-2 (Waiting) → T-3 (Done)", blocked)
        self.assertIn(self.board_file.as_uri() + "#task-2", blocked)
        self.assertIn('Blocked by <a href="#task-2">T-2</a> (Waiting)', self.board())
        self.change("resume", "Check the signed file.", number="T-2")
        self.assertIn("Blocked by T-2 (In progress)", self.run_tasks("show", "T-1"))
        self.change("done", "The samples are checked.", number="T-2")
        ready_to_resume = self.run_tasks("show", "T-1")
        self.assertIn("T-1 · Waiting · Avery", ready_to_resume)
        self.assertIn("Blocked by T-2 (Done)", ready_to_resume)
        self.change("resume", "Review the samples.")
        self.assertIn("Waiting on: T-2", self.run_tasks("show", "T-1").split("Activity", 1)[1])

    def test_existing_ticket_cycle_is_reported_without_rewriting_history(self):
        self.add("Read samples")
        self.add("Check proof")
        with closing(sqlite3.connect(self.db)) as db, db:
            for number, waited_on in ((1, "T-2"), (2, "T-1")):
                db.execute(
                    """
                    INSERT INTO events (task_id, action, actor, at, state, note, waiting_on, links)
                    VALUES (?, 'wait', 'Avery', '2026-11-19T15:00:00Z', 'waiting', 'Existing wait.', ?, '[]')
                    """, (number, waited_on),
                )
        before = self.db.read_bytes()
        self.assertIn("Blocked by T-2 (Waiting) → T-1 (Waiting) · Existing dependency cycle",
                      self.run_tasks("show", "T-1"))
        self.assertIn("Existing dependency cycle", self.run_tasks("list", "--status", "waiting"))
        self.assertEqual(self.db.read_bytes(), before)
        self.assertIn("Existing dependency cycle", self.board())
        self.change("wait", "Use the external build gate.", "--on", "Build gate")
        self.assertNotIn("Existing dependency cycle", self.run_tasks("show", "T-2"))

    def test_estimated_completion_on_offline_updates(self):
        self.enterContext(patch.object(self, "run_tasks", self.run_tasks_in_process))
        self.add("Prepare the comparison")
        self.add("Ready sample")
        self.change("start", "Check the totals.")
        queue = self.run_tasks("next", "--dri", "Avery")
        original = self.run_tasks("show", "T-1")
        self.assertNotIn("Estimated:", original)

        estimate = "2026-11-24T16:30:00.123456-08:00"
        self.assertIn("owned by Avery", self.change("update", "Other owner.", "--eta", estimate, by="Sam", code=1))
        for invalid in ("2026-11-24", "2026-11-24T16:30:00", "2026-11-24T16:30:00+08:70",
                        "2026-02-30T16:30:00Z", "0001-01-01T00:00:00+08:00"):
            with self.subTest(invalid=invalid):
                self.assertIn("with a UTC offset", self.change("update", "Bad date.", "--eta", invalid, code=1))
        self.assertEqual(self.run_tasks("show", "T-1"), original)

        self.change("update", "Check the signed totals.", "--eta", estimate)
        self.assertIn("Estimated:", self.run_tasks("show", "T-1"))
        self.change("update", "Use the signed sample.")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT eta FROM tasks WHERE id = 1").fetchone()[0],
                             "2026-11-25T00:30:00.123456Z")
        self.change("wait", "Need the second sample.", "--on", "Sam", "--automation")
        self.assertIn("expected in progress", self.change("update", "Still waiting.", "--clear-eta", code=1).lower())
        waiting = self.run_tasks("show", "T-1")
        self.assertIn("Automation: Sam", waiting)
        self.assertIn("Estimated:", waiting)
        self.assertEqual(self.run_tasks("next", "--dri", "Avery"), queue)

        self.change("resume", "Compare both sample files.")
        self.change("update", "Review the comparison.", "--clear-eta")
        self.assertNotIn("Estimated:", self.run_tasks("show", "T-1"))
        self.change("done", "Both samples agree.")
        self.assertIn("T-1 · Done", self.run_tasks("show", "T-1"))
        self.assertEqual(self.run_tasks("next", "--dri", "Avery"), queue)

    def test_utc_estimates_and_fractional_seconds_round_trip(self):
        self.enterContext(patch.object(self, "run_tasks", self.run_tasks_in_process))
        self.add()
        self.change("start", "Compare the sample.")
        for fraction in ("", "1", "12", "123", "1234", "12345", "123456"):
            with self.subTest(fraction=fraction):
                suffix = f".{fraction}" if fraction else ""
                canonical_suffix = f".{fraction.ljust(6, '0')}" if fraction else ""
                self.change("update", "Review the sample.", "--eta", f"2026-11-25T00:30:00{suffix}Z")
                canonical = f"2026-11-25T00:30:00{canonical_suffix}"
                with closing(sqlite3.connect(self.db)) as db:
                    self.assertEqual(db.execute("SELECT eta FROM tasks WHERE id = 1").fetchone()[0], canonical + "Z")
                local = datetime.fromisoformat(canonical + "+00:00").astimezone().isoformat()
                self.assertIn(f"Estimated: {local}", self.run_tasks("show", "T-1"))

    def test_reads_and_invalid_evidence_do_not_create_a_board(self):
        self.assertIn("No task database yet", self.run_tasks("list", code=1))
        self.assertIn(
            "Evidence path does not exist",
            self.run_tasks(
                "add", "Missing evidence", "--dri", "Avery", "--step", "Check evidence.",
                "--link", "Report", "missing.txt", code=1,
            ),
        )
        self.assertFalse(self.db.exists())
        self.assertIn("T-1 created", self.add())

    def test_alternate_ledger_recovery_commands_point_to_the_same_database(self):
        command = f"{shlex.quote(str(TASKS))} --db {shlex.quote(str(self.db))}"
        initializer = f"{command} add"
        self.assertIn(initializer, self.run_tasks("list", code=1))
        self.db.touch()
        self.assertIn(initializer, self.run_tasks("list", code=1))
        self.add()
        self.board_file.unlink()
        self.board_file.mkdir()
        warning = self.run_tasks("start", "T-1", "Review the change.", "--by", "Avery", stderr=True)
        self.assertIn(f"{command} board", warning)
        self.assertIn("Review the change.", self.run_tasks("show", "T-1"))

    def test_owner_logs_progress_wait_resume_and_completion(self):
        self.add()
        self.assertIn("T-1 · Ready · Avery", self.run_tasks("list", "--dri", "Avery"))
        self.assertEqual(self.run_tasks("list", "--dri", "Sam").strip(), "No matching tasks.")
        self.assertIn("is owned by Avery", self.change("start", "Start.", by="Sam", code=1))
        self.change("start", "Read the release notes.")
        self.change("update", "Release notes checked. Verify the fixture.")
        self.change("wait", "Need the signed result to finish the check.", "--on", "Sam")
        waiting = self.run_tasks("show", "1")
        self.assertIn("T-1 · Waiting · Avery", waiting)
        self.assertIn("Waiting on: Sam", waiting)
        self.assertIn("Unblock condition: Need the signed result", waiting)
        self.assertIn("T-1", self.run_tasks("list", "--waiting-on", "Sam"))
        self.assertEqual(self.run_tasks("list", "--waiting-on", "Avery").strip(), "No matching tasks.")
        self.assertIn("Cannot run 'done'", self.change("done", "Too soon.", code=1))
        self.assertNotIn("Too soon.", self.run_tasks("show", "T-1"))
        self.assertIn('data-waiting-on="Sam"', self.board())

        self.change("resume", "Sam provided the signed result. Verify the fixture.")
        self.change("done", "Fixture verified.")
        finished = self.run_tasks("show", "T-1")
        self.assertIn("T-1 · Done · Avery", finished)
        self.assertIn("Outcome: Fixture verified.", finished)
        self.assertLess(finished.index("· Completed"), finished.index("· Resumed"))
        self.assertLess(finished.index("· Resumed"), finished.index("· Wait recorded"))
        self.assertIn("· Sam · Created", finished)
        self.assertNotIn("Waiting on", finished.split("Activity", 1)[0])
        self.assertIn("Waiting on: Sam", finished.split("Activity", 1)[1])
        snapshot = self.board()
        self.assertIn('data-state="done" data-waiting-on=""', snapshot)
        self.assertIn("Need the signed result", snapshot)

    def test_structured_activity_keeps_headlines_and_details_in_offline_history(self):
        self.add()
        self.change("start", "Read the release notes.")
        legacy = "Old contributor note.\nOriginal second line."
        log_headline = "The preview is ready."
        log_details = "Fixture run 41.\nChecked the <preview> readback."
        self.change("log", legacy, by="Sam")
        self.change("log", log_headline, "--details", log_details, by="Sam")
        self.change("log", "The fixture passed.", by="Sam")
        self.change("log", "Inspect /tmp/fixture.txt.", by="Sam")
        self.change("wait", "The signature is missing.", "--on", "Sam", "--automation", "--details",
                    "Sam has the fixture manifest.")
        waiting = self.run_tasks("show", "T-1")
        self.assertIn("Unblock condition: The signature is missing.", waiting)
        self.assertIn("Automation: Sam", waiting)
        self.assertIn("Details\n      Fixture run 41.\n      Checked the <preview> readback.", waiting)
        self.assertIn("Old contributor note.\n    Original second line.", waiting)
        self.assertIn("one-line Activity headline", self.change(
            "wait", "A second\nline", "--on", "Sam", "--details", "Rejected.", code=1,
        ))
        self.change("resume", "The signature arrived.")
        self.change("done", "The signed result was verified.")
        with closing(sqlite3.connect(self.db)) as connection:
            events = {note: (json.loads(context), waiting_on) for note, context, waiting_on in connection.execute(
                "SELECT note, context, waiting_on FROM events WHERE action IN ('log', 'wait', 'done')",
            )}
        self.assertEqual(events[legacy], ({}, None))
        self.assertEqual(events["Inspect /tmp/fixture.txt."], ({}, None))
        self.assertEqual(events["The fixture passed."], ({"activity_details": ""}, None))
        self.assertEqual(events[log_headline], ({"activity_details": log_details}, None))
        self.assertEqual(events["The signature is missing."], ({
            "wait_kind": "automation", "activity_details": "Sam has the fixture manifest.",
        }, "Sam"))
        self.assertEqual(events["The signed result was verified."], ({"activity_details": ""}, None))
        board = self.board()
        self.assertIn(f'<summary title="{log_headline}">{log_headline}</summary>', board)
        self.assertIn('Checked the &lt;preview&gt; readback.', board)

    def test_waiting_and_running_tasks_lead_the_views(self):
        self.add("Done item")
        self.change("start", "Run the check.")
        self.change("done", "Finished.")
        self.add("Ready item", dri="Morgan")
        self.add("Running item")
        self.change("start", "Write the notes.", number="T-3")
        self.add("Waiting item")
        self.change("start", "Read the result.", number="T-4")
        self.change("wait", "Need input.", "--on", "Pat & Jo", number="T-4")
        listing = self.run_tasks("list")
        self.assertEqual(re.findall(r"^T-(\d+) ·", listing, re.MULTILINE), ["4", "3", "2", "1"])
        self.assertNotIn("T-2", self.run_tasks("list", "--status", "in_progress"))
        snapshot = self.board()
        self.assertEqual(re.findall(r'<a href="#task-(\d+)"', snapshot), ["4", "3", "2", "1"])
        self.assertIn('<option value="Pat &amp; Jo">Pat &amp; Jo</option>', snapshot)
        self.assertIn("Need input.", snapshot)

    def test_evidence_and_markup_render_as_data(self):
        self.add("Release <candidate>")
        report = self.folder / "Report & notes.txt"
        report.write_text("Fixture output.", encoding="utf-8")
        self.change(
            "start", "Read <details> & verify.\nKeep the second line.",
            "--link", "Proof & notes", report.name,
            "--link", "Spec", "https://example.org/spec?a=1&b=2",
        )
        record = self.run_tasks("show", "T-1")
        self.assertIn(f"Proof & notes: {report.as_uri()}", record)
        self.assertIn("Keep the second line.", record)
        snapshot = self.board()
        self.assertIn("Release &lt;candidate&gt;", snapshot)
        self.assertIn("Read &lt;details&gt; &amp; verify. Keep the second line.", snapshot)
        proof = f'href="{report.as_uri()}">Proof &amp; notes</a>'
        spec = 'href="https://example.org/spec?a=1&amp;b=2">Spec</a>'
        details = snapshot.split('<details class="activity-note">', 1)[1]
        expanded, collapsed = details.split("</details>", 1)
        self.assertIn('<ul class="activity-evidence" aria-label="Evidence">', expanded)
        for link in (proof, spec):
            self.assertIn(link, expanded)
            self.assertIn(link, collapsed.split("</li>", 1)[0])
        self.assertNotIn("Release <candidate>", snapshot)

    def test_offline_writes_preserve_a_ledger_with_missing_or_incompatible_checklist_schema(self):
        self.add()
        self.change("start", "Check the release.", "--checklist-step", "Keep this checklist item")
        self.run_tasks(
            "recurring-add", "sample", "Sample recurring task", "--step", "Check the schedule.",
            "--dri", "Avery", "--cadence-hours", "24", "--next-at", "2030-01-01T00:00:00Z",
        )
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("ALTER TABLE task_steps RENAME TO saved_task_steps")

        missing_table = self.db.read_bytes()
        tick = ("recurring-tick", "--as-of", "2030-01-01T00:00:00Z")
        setup = (
            "recurring-add", "extra", "Do not save this recurrence", "--step", "Stop.",
            "--dri", "Avery", "--cadence-hours", "24", "--next-at", "2030-01-01T00:00:00Z",
        )
        for schema, statements, commands in (
            ("missing", (), (tick, setup)),
            ("missing column", ("CREATE TABLE task_steps (task_id INTEGER, position INTEGER, label TEXT)",), (tick,)),
            ("wider key", (
                """CREATE TABLE task_steps (
                    task_id INTEGER NOT NULL, position INTEGER NOT NULL, label TEXT NOT NULL,
                    checked INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL,
                    PRIMARY KEY (task_id, position, version)
                )""",
                "INSERT INTO task_steps VALUES (1, 1, 'First version', 0, 1), (1, 1, 'Second version', 0, 2)",
            ), (tick,)),
            ("capitalized tasks", ("ALTER TABLE tasks RENAME TO staging_tasks",
                                   "ALTER TABLE staging_tasks RENAME TO Tasks"), (setup,)),
        ):
            with self.subTest(schema=schema):
                self.db.write_bytes(missing_table)
                with closing(sqlite3.connect(self.db)) as db, db:
                    for statement in statements:
                        db.execute(statement)
                before = self.db.read_bytes()
                for command in commands:
                    self.assertIn("missing or incompatible checklist schema", self.run_tasks(*command, code=1))
                    self.assertEqual(self.db.read_bytes(), before)

        # Read-only inspection remains available with a missing checklist table.
        self.db.write_bytes(missing_table)
        self.assertIn("Check the sample release", self.run_tasks("show", "T-1"))
        self.assertEqual(self.db.read_bytes(), missing_table)

    def test_checklist_progress_on_a_new_ledger(self):
        self.add()
        self.assertIn("Ready · Avery", self.run_tasks("show", "T-1"))
        self.assertNotIn('class="checklist"', self.board())
        self.change(
            "start", "Read the note.", "--checklist-step", "Find the <note>",
            "--checklist-step", "Verify the source", "--checklist-step", "Log the result",
        )
        self.change("update", "Verify the source.", "--check", "1")
        self.assertIn(
            "no checklist step 9",
            self.change("update", "Invalid progress.", "--check", "2", "--check", "9", code=1),
        )
        detail = self.run_tasks("show", "T-1")
        self.assertIn("Current step: Verify the source.", detail)
        self.assertIn("Checklist · 1 of 3 complete", detail)
        self.assertIn("[x] 1. Find the <note>", detail)
        self.assertIn("[ ] 2. Verify the source", detail)
        self.assertNotIn("Invalid progress.", detail)
        board = self.board()
        self.assertIn('<details class="checklist">', board)
        self.assertIn("<summary>Checklist · 1 of 3 complete</summary>", board)
        self.assertIn("Find the &lt;note&gt;", board)
        now = board.split('id="now-title"', 1)[1].split('id="decisions-title"', 1)[0]
        self.assertIn('<span class="overview-step">Verify the source.</span>', now)
        self.assertIn('<small class="overview-progress">1 of 3 complete</small>', now)

        before = self.db.read_bytes()
        self.assertIn(
            "no checklist step 9",
            self.change("done", "Invalid completion.", "--check", "2", "--check", "9", code=1),
        )
        self.assertEqual(self.db.read_bytes(), before)
        self.change("done", "Verified and recorded.", "--check", "2", "--check", "3", "--check", "3")
        detail = self.run_tasks("show", "T-1")
        self.assertIn("Done · Avery", detail)
        self.assertIn("Checklist · 3 of 3 complete", detail)
        self.assertEqual(detail.count("Completed checklist step 3."), 1)

    def test_checklist_lifecycle_preserves_unmigrated_completion_and_rolls_back(self):
        self.add()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("DROP TABLE task_steps")
            db.execute(LEGACY_CHECKLIST_SCHEMA)
            db.execute("INSERT INTO task_steps VALUES (1, 1, 'Legacy completion', 1), (1, 2, 'Read', 0)")
        before = self.db.read_bytes()
        self.assertIn("[x] 1. Legacy completion", self.run_tasks("show", "T-1"))
        self.assertIn("1 of 2 complete", self.board())
        self.assertEqual(self.db.read_bytes(), before)

        self.change("start", "Read the notes.", "--start-check", "2", "--start-check", "1", "--check", "1")
        before = self.db.read_bytes()
        self.assertIn("no checklist step 9", self.change(
            "update", "Invalid batch.", "--checklist-step", "Append for the batch",
            "--start-check", "3", "--check", "2", "--check", "9", code=1,
        ))
        self.assertEqual(self.db.read_bytes(), before)
        self.change("update", "Record the results.", "--checklist-step", "File the result",
                    "--check", "2", "--check", "3")
        self.change("update", "Keep the current plan.", "--start-check", "2", "--start-check", "3",
                    "--check", "2", "--check", "2", "--check", "3")

        with closing(sqlite3.connect(self.db)) as db:
            rows = db.execute("""
                SELECT position, checked, started_at, started_by, completed_at, completed_by
                FROM task_steps ORDER BY position
            """).fetchall()
            events = db.execute("""
                SELECT action, actor, at, context FROM events
                WHERE json_extract(context, '$.audit.action') LIKE 'checklist-%' ORDER BY id
            """).fetchall()
        self.assertEqual([(action, actor, json.loads(context)) for action, actor, _, context in events], [
            ("log", "Avery", {"audit": {"action": "checklist-start", "position": 2, "label": "Read"}}),
            ("log", "Avery", {"audit": {"action": "checklist-add", "position": 3, "label": "File the result"}}),
            ("log", "Avery", {"audit": {"action": "checklist-complete", "position": 2, "label": "Read"}}),
            ("log", "Avery", {"audit": {"action": "checklist-complete", "position": 3, "label": "File the result"}}),
        ])
        self.assertEqual(rows, [
            (1, 1, None, None, None, None),
            (2, 1, events[0][2], "Avery", events[2][2], "Avery"),
            (3, 1, None, None, events[3][2], "Avery"),
        ])
        detail = self.run_tasks("show", "T-1")
        self.assertIn("Current step: Keep the current plan.", detail)
        self.assertIn("Started checklist step 2.", detail)
        self.assertIn("Completed checklist step 3.", detail)
        self.assertNotIn("Completed checklist step 3.", self.board().split('id="work-log-title"', 1)[1])

    def test_human_assignment_decision_and_owner_queue(self):
        self.add("Review the local design")
        self.enterContext(patch.object(self, "run_tasks", self.run_tasks_in_process))
        self.add("Another design", dri="Morgan")
        self.change("start", "Prepare design.")
        self.change("start", "Prepare another design.", number="T-2", by="Morgan")
        self.run_tasks("watch", "T-1", "--by", "Avery")
        self.change(
            "assign-human", "Choose the storage format.", "--on", "Sam",
            "--option", "SQLite", "--option", "JSON",
            "--link", "Format comparison", "https://example.org/formats",
        )
        self.change("assign-human", "Choose the layout.", "--on", "Jo", number="T-2", by="Morgan")
        self.assertIn("Assigned to: Sam", self.run_tasks("show", "T-1"))
        sam_inbox = self.run_tasks("inbox", "Sam")
        self.assertIn("• SQLite", sam_inbox)
        self.assertIn("• JSON", sam_inbox)
        self.assertNotIn("T-2", sam_inbox)
        watched = self.run_tasks("watched", "Avery")
        self.assertIn("• SQLite", watched)
        self.assertIn("• JSON", watched)
        self.assertIn("T-2", self.run_tasks("inbox", "Jo"))
        self.assertIn('<ul class="decision-choices" aria-label="Decision options">', self.board())
        self.assertIn("No ready tasks.", self.run_tasks("next", "--dri", "Avery"))
        self.assertIn(
            "assigned to Sam", self.change("decide", "Use JSON.", "--choice", "JSON", by="Jo", code=1),
        )
        self.assertIn(
            "Use --choice with one of",
            self.change("decide", "Use XML.", "--choice", "XML", by="Sam", code=1),
        )
        self.change("decide", "Approved.", "--choice", "SQLite", by="Sam")
        self.assertIn(
            "Cannot run 'decide'",
            self.change("decide", "Change the answer.", "--choice", "JSON", by="Sam", code=1),
        )
        self.assertIn("No matching tasks.", self.run_tasks("inbox", "Sam"))
        ready = self.run_tasks("next", "--dri", "Avery")
        self.assertIn("Ready · Avery", ready)
        self.assertIn("Sam · Decision recorded", ready)
        self.assertIn("Approved.", ready)
        self.assertIn("Selected: SQLite", ready)
        watched_answer = self.run_tasks("watched", "Avery").split(" · Avery · Decision requested", 1)[0]
        self.assertIn("Sam · Decision recorded", watched_answer)
        self.assertIn("Approved.", watched_answer)
        self.assertIn("Selected: SQLite", watched_answer)
        self.assertNotIn("T-2", ready)
        self.assertIn("No ready tasks.", self.run_tasks("next", "--dri", "Morgan"))
        snapshot = self.board()
        self.assertIn('data-state="human_review" data-waiting-on="Jo" data-owner="Morgan"', snapshot)
        self.assertIn('class="activity-target" href="#task-1"', snapshot)
        self.assertIn("Decision recorded", snapshot)
        self.assertIn("Answered by Sam · SQLite", snapshot)
        self.assertRegex(snapshot, r'href="#event-\d+-log">Decision request</a>')
        self.assertIn('href="https://example.org/formats">Format comparison</a>', snapshot)

    def test_dri_redirects_and_withdraws_pending_decisions(self):
        self.enterContext(patch.object(self, "run_tasks", self.run_tasks_in_process))
        self.add("Review the local design")
        self.change("start", "Prepare the design.")
        self.assertIn(
            "Expected Assigned to human",
            self.change("redirect-decision", "Sam is unavailable.", "--on", "Jo", code=1),
        )
        self.assertIn(
            "Expected Assigned to human",
            self.change("withdraw-decision", "Resume work.", "--reason", "No decision needed.", code=1),
        )
        self.change(
            "assign-human", "Choose the storage format.", "--on", "Sam",
            "--option", "SQLite", "--option", "JSON",
            "--link", "Comparison", "https://example.org/formats",
        )
        self.run_tasks("watch", "T-1", "--by", "Morgan")
        self.assertIn(
            "owned by Avery",
            self.change("redirect-decision", "Please reroute.", "--on", "Jo", by="Sam", code=1),
        )
        self.assertIn(
            "owned by Avery",
            self.change("withdraw-decision", "Resume work.", "--reason", "No decision needed.", by="Sam", code=1),
        )
        self.assertIn(
            "different recipient",
            self.change("redirect-decision", "Keep the request.", "--on", "Sam", code=1),
        )
        self.change(
            "redirect-decision", "Sam is unavailable.", "--on", "Jo",
            "--link", "Routing context", "https://example.org/routing",
        )
        self.assertIn("No matching tasks.", self.run_tasks("inbox", "Sam"))
        recipient_inbox = self.run_tasks("inbox", "Jo")
        for text in ("T-1 · Assigned to human · Avery", "Assigned to Jo", "Choose the storage format.", "• SQLite", "• JSON"):
            self.assertIn(text, recipient_inbox)
        self.assertIn("Comparison · https://example.org/formats", recipient_inbox)
        self.assertIn("Routing context · https://example.org/routing", recipient_inbox)
        with closing(sqlite3.connect(self.db)) as db, db:
            requests = dict(db.execute("SELECT action, id FROM events WHERE state = 'human_review'"))
        original_anchor = f"#event-{requests['assign-human']}-log"
        redirect_anchor = f"#event-{requests['redirect-decision']}-log"
        self.assertIn(
            f'Reason · Sam is unavailable. · <a href="{original_anchor}">Decision request</a>',
            self.board_file.read_text(encoding="utf-8"),
        )
        watched = self.run_tasks("watched", "Morgan")
        self.assertIn("Avery · Decision redirected", watched)
        self.assertIn("• SQLite", watched)
        self.assertIn("• JSON", watched)
        self.assertIn("Reason · Sam is unavailable.", watched)
        self.assertIn(self.board_file.as_uri() + original_anchor, watched)
        self.assertIn("assigned to Jo", self.change("decide", "Use SQLite.", "--choice", "SQLite", by="Sam", code=1))
        self.assertIn("Use --choice with one of", self.change("decide", "Use YAML.", "--choice", "YAML", by="Jo", code=1))
        self.change("decide", "Use SQLite.", "--choice", "SQLite", by="Jo")
        self.assertIn(f'Answered by Jo · SQLite · <a href="{redirect_anchor}">Decision request</a>', self.board())
        result = self.run_tasks("show", "T-1")
        self.assertIn("Jo · Decision recorded", result)
        self.assertIn(self.board_file.as_uri() + redirect_anchor, result)

        self.change("start", "Check the rollout.")
        self.change("assign-human", "Choose a rollout date.", "--on", "Jo")
        with closing(sqlite3.connect(self.db)) as db, db:
            (latest_request,) = db.execute("SELECT MAX(id) FROM events WHERE action = 'assign-human'").fetchone()
        self.change("withdraw-decision", "Check the next release window.", "--reason", "The rollout is deferred.")
        self.assertIn("No matching tasks.", self.run_tasks("inbox", "Jo"))
        self.assertIn("Cannot run 'decide'", self.change("decide", "Next Monday.", by="Jo", code=1))
        ready = self.run_tasks("next", "--dri", "Avery")
        self.assertIn("T-1 · Ready · Avery", ready)
        self.assertIn("Next step: Check the next release window.", ready)
        self.assertIn("Reason · The rollout is deferred.", ready)
        self.assertIn("Choose a rollout date.", ready)
        self.assertIn("Reason · Sam is unavailable.", ready)
        self.assertIn("Comparison: https://example.org/formats", ready)
        latest_anchor = f"#event-{latest_request}-log"
        self.assertIn(f'Reason · The rollout is deferred. · <a href="{latest_anchor}">Decision request</a>', self.board())

    def test_outcomes_group_by_task_and_keep_full_activity(self):
        self.add("Choose two settings")
        for question, answer in [("Choose a format.", "SQLite."), ("Choose a layout.", "Compact.")]:
            self.change("start", "Prepare the next decision.")
            self.change("assign-human", question, "--on", "Sam")
            inbox = self.run_tasks("inbox", "Sam")
            request = re.search(r"Request ID: (\d+)", inbox).group(1)
            self.change("decide", answer, "--request-id", request, by="Sam")
        self.change("start", "Apply the decisions.")
        self.change("done", "Both decisions applied.")
        page = self.board()
        outcomes = page.split('id="outcomes-title"', 1)[1].split('id="work-log-title"', 1)[0]
        log = page.rsplit('id="work-log-title"', 1)[1]
        self.assertEqual(outcomes.count('href="#task-1"'), 1)
        self.assertIn("Decision recorded ×2", outcomes)
        self.assertIn("Both decisions applied.", outcomes)
        self.assertEqual(log.count("Decision recorded</span>"), 2)
        self.assertIn('<details class="activity-note">', page)

    def test_answers_stay_on_the_requested_version(self):
        self.add()
        self.change("start", "Prepare the draft.")
        self.change("assign-human", "Approve the draft?", "--on", "Sam")
        original = re.search(r"Request ID: (\d+)", self.run_tasks("inbox", "Sam")).group(1)
        self.change("withdraw-decision", "Prepare the final sample.", "--reason", "Updated export.")
        self.change("start", "Prepare the final sample.")
        self.change("assign-human", "Approve the final sample?", "--on", "Sam")
        current = re.search(r"Request ID: (\d+)", self.run_tasks("inbox", "Sam")).group(1)
        self.assertNotEqual(current, original)
        self.assertIn(
            "no longer open",
            self.change("decide", "Approve draft.", "--request-id", original, by="Sam", code=1),
        )
        self.assertIn("Use --request-id", self.change("decide", "Approve.", by="Sam", code=1))
        self.assertIn("Approve the final sample?", self.run_tasks("inbox", "Sam"))
        self.change("decide", "Approve the final sample.", "--request-id", current, by="Sam")
        self.assertIn("Decision: Approve the final sample.", self.run_tasks("next", "--dri", "Avery"))

    def test_parked_tasks_need_explicit_unpark_and_keep_their_review_dates(self):
        self.add("Deferred sample")
        help_text = " ".join(self.run_tasks("park", "--help").split())
        self.assertIn("Requires --review-on.", help_text)
        self.assertIn("Requires --review-criteria.", help_text)
        self.enterContext(patch.object(self, "run_tasks", self.run_tasks_in_process))
        before = self.run_tasks("show", "T-1")
        for flag, value, missing in (
            ("--review-on", "T-2", "--review-criteria"),
            ("--review-criteria", "Check the change.", "--review-on"),
        ):
            with self.subTest(flag=flag):
                error = self.change("park", "Review the sample.", flag, value, code=1)
                self.assertIn(f"{flag} requires {missing}.", error)
                self.assertEqual(self.run_tasks("show", "T-1"), before)
        self.change("park", "Review with the next batch.", "--review-after", "2099-04-05")
        self.add("Paused check")
        self.change("start", "Verify the sample.", number="T-2")
        self.change("park", "Preserve the earlier check.", "--review-after", "2000-01-01", number="T-2")
        self.add("Waiting for a person")
        self.change("start", "Check the report.", number="T-3")
        self.change("wait", "Need the signed report.", "--on", "Sam", number="T-3")

        parked = self.run_tasks("list", "--status", "parked")
        self.assertIn("Review on or after 2099-04-05", parked)
        self.assertIn("Review on or after 2000-01-01", parked)
        self.assertNotIn("T-3", parked)
        self.assertIn("T-3 · Waiting · Avery", self.run_tasks("list", "--waiting-on", "Sam"))
        self.assertEqual(self.run_tasks("next", "--dri", "Avery").strip(), "No ready tasks.")
        board = self.board()
        now = board.split('id="now-title"', 1)[1].split('id="decisions-title"', 1)[0]
        self.assertIn("<li>None</li>", now)
        self.assertIn('data-state="parked" data-waiting-on=""', board)
        self.assertIn("Review on or after 2099-04-05", board)
        self.assertIn("owned by Avery", self.change("unpark", "Start now.", by="Sam", code=1))
        self.change("unpark", "The batch is ready. Review the sample.")
        self.assertIn("T-1 · Ready · Avery", self.run_tasks("next", "--dri", "Avery"))
        active, history = self.run_tasks("show", "T-1").split("Activity", 1)
        self.assertNotIn("2099-04-05", active)
        self.assertIn("Review on or after 2099-04-05", history)
        self.change(
            "park", "Review the dependent change.", "--review-on", "T-2",
            "--review-criteria", "Check the change.",
        )
        self.assertIn("Review after a change on T-2: Check the change.", self.run_tasks("show", "T-1"))

    def test_workstream_milestones_link_prerequisites_and_follow_ticket_status(self):
        self.add("Prepare the baseline")
        self.add("Review the baseline", dri="Morgan")
        self.assertNotIn('id="workstreams-title"', self.board())
        self.run_tasks("milestone", "T-1", "Local & shared", "--by", "Avery")
        self.run_tasks("milestone", "T-2", "Local & shared", "--after", "T-1", "--by", "Morgan")
        self.run_tasks("milestone", "T-2", "Local & shared", "--after", "T-1", "--after", "T-1", "--by", "Morgan")
        self.run_tasks("milestone", "T-2", "Local & shared", "--by", "Morgan")
        self.run_tasks("milestone", "T-2", "Local & shared", "--after", "T-1", "--by", "Morgan")
        self.assertIn(
            "T-99 does not exist",
            self.run_tasks("milestone", "T-2", "Other", "--after", "T-99", "--by", "Morgan", code=1),
        )
        with closing(sqlite3.connect(self.db)) as db:
            events = db.execute("SELECT action, actor, state, note, context FROM events WHERE task_id = 2 ORDER BY id").fetchall()
        self.assertEqual(events[0][:4], ("add", "Sam", "ready", "Check the release notes."))
        self.assertEqual([row[:4] for row in events[1:]], [("log", "Morgan", "ready", "Milestone saved.")] * 3)
        self.assertEqual([json.loads(row[4])["audit"] for row in events[1:]], [
            {"action": "milestone-save", "workstream": "Local & shared", "prerequisites": references}
            for references in (["T-1"], [], ["T-1"])
        ])
        self.assertTrue(self.run_tasks("next", "--dri", "Morgan").startswith("T-2 · Ready"))
        self.change("start", "Prepare the sample.")
        self.change("done", "The baseline is ready.")
        board = self.board()
        outcomes = board.index('id="outcomes-title"')
        start = board.index('id="workstreams-title"')
        end = board.index('id="work-log-title"')
        self.assertLess(outcomes, start)
        self.assertLess(start, end)
        section = board[start:end]
        self.assertIn("<h3>Local &amp; shared</h3>", section)
        self.assertIn('<a href="#task-2">T-2 Review the baseline</a>', section)
        self.assertIn('After <a href="#task-1">T-1 Prepare the baseline</a>', section)
        self.assertIn('<span class="status done">Done</span>', section)
        self.assertNotIn("<h3>Other</h3>", section)

    def test_reference_audit_failure_rolls_back_the_reference_and_attached_source(self):
        self.add()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("""
                CREATE TRIGGER fail_reference_audit BEFORE INSERT ON events
                WHEN json_extract(NEW.context, '$.audit.action') = 'reference-add'
                BEGIN SELECT RAISE(ABORT, 'Fixture audit failure'); END
            """)
        error = self.run_tasks("link-reference", "T-1", "Fixture source",
                               "https://github.com/example/tasks/pull/2", "--by", "Avery", code=1)
        self.assertIn("Fixture audit failure", error)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM task_references").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM task_sources").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sources").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT action FROM events ORDER BY id").fetchall(), [("add",)])

    def test_only_explicit_automation_waits_stay_in_now(self):
        self.add("Verify a release gate")
        self.add("Ask for release evidence", dri="Morgan")
        self.change("start", "Start the gate.")
        self.change("start", "Ask for the result.", number="T-2", by="Morgan")
        self.run_tasks("watch", "T-1", "--by", "Sam")
        self.run_tasks("watch", "T-2", "--by", "Sam")
        self.change("wait", "Read the test result when green.", "--on", "Build gate", "--automation")
        self.change("wait", "Need a signed result.", "--on", "Build gate", number="T-2", by="Morgan")
        self.assertIn("Automation: Build gate", self.run_tasks("show", "T-1"))
        self.assertIn("Waiting on: Build gate", self.run_tasks("show", "T-2"))
        waiting = self.run_tasks("list", "--waiting-on", "Build gate")
        self.assertIn("T-1 · Waiting · Avery", waiting)
        self.assertIn("T-2 · Waiting · Morgan", waiting)
        now = self.board().split('id="now-title"', 1)[1].split('id="decisions-title"', 1)[0]
        self.assertIn("Automation Build gate · Read the test result", now)
        self.assertIn('href="#task-1"', now)
        self.assertNotIn('href="#task-2"', now)
        self.change("resume", "Read the green result.")
        now = self.board().split('id="now-title"', 1)[1].split('id="decisions-title"', 1)[0]
        self.assertIn("Read the green result.", now)
        self.assertNotIn("Automation Build gate", now)
        self.change("park", "Return after the review.", "--review-after", "2099-04-05")
        watched = self.run_tasks("watched", "Sam")
        for line in ("Automation · Build gate", "Waiting on · Build gate", "Review on or after 2099-04-05"):
            self.assertIn(line, watched)

    def test_task_updates_refresh_snapshot_and_preserve_last_good_view(self):
        isolated_cli = self.folder / LEGACY_TASKS.relative_to(ROOT)
        isolated_cli.parent.mkdir(parents=True)
        template = self.folder / "packages/server/src/taskboard_server/board.html.in"
        shutil.copy2(LEGACY_TASKS, isolated_cli)
        tools = self.folder / "tools"
        tools.mkdir()
        shutil.copy2(ROOT / "tools/checkout.py", tools)
        for component in ("client", "cli", "server"):
            relative = Path("packages") / component / "src"
            shutil.copytree(ROOT / relative, self.folder / relative, ignore=shutil.ignore_patterns("__pycache__"))
        source = template.read_text(encoding="utf-8")
        snapshot = self.folder / "state/tasks.board.html"

        def run_isolated(*args):
            return subprocess.run(
                [sys.executable, isolated_cli, *args], cwd=self.folder,
                capture_output=True, text=True, timeout=10, check=True,
            )

        run_isolated("add", "Write proof", "--dri", "Avery", "--step", "Read the sample.")
        self.assertIn("Read the sample.", snapshot.read_text())
        run_isolated("start", "T-1", "Compare the sample.", "--by", "Avery")
        last_good = snapshot.read_bytes()
        self.assertIn(b"Compare the sample.", last_good)
        template.write_text("$unknown_slot", encoding="utf-8")
        result = run_isolated("done", "T-1", "The sample matches.", "--by", "Avery")
        self.assertIn("T-1 · Completed", result.stdout)
        self.assertIn("Record saved. Dashboard refresh failed", result.stderr)
        self.assertEqual(snapshot.read_bytes(), last_good)
        self.assertIn("The sample matches.", run_isolated("show", "T-1").stdout)
        template.write_text(source, encoding="utf-8")
        run_isolated("board")
        self.assertIn("The sample matches.", snapshot.read_text())
        self.assertIn('data-state="done"', snapshot.read_text())

    def test_worker_run_reports_keep_the_dri_in_charge_of_the_task(self):
        self.add("Verify local export")
        self.change("start", "Compare the totals.")
        self.assertIn(
            "W-1 · Planned · T-1",
            self.run_tasks("delegate", "T-1", "Builder", "Verify rows.", "--role", "build", "--by", "Avery"),
        )
        self.run_tasks("worker-start", "W-1", "fixture/build", "--by", "Avery")
        self.run_tasks(
            "worker-report", "W-1", "The rows match.", "--result", "completed", "--by", "Builder",
            "--link", "Sample", "https://example.org/sample",
        )
        self.run_tasks("worker-collect", "W-1", "Checked the sample.", "--by", "Avery")
        runs = self.run_tasks("workers", "T-1")
        self.assertIn("W-1 · Build · Builder · Collected", runs)
        self.assertIn("Runtime handle: fixture/build", runs)
        self.assertIn("Report · completed: The rows match.", runs)
        self.assertIn("Disposition: Checked the sample.", runs)
        current = self.run_tasks("show", "T-1")
        self.assertIn("T-1 · In progress · Avery", current)
        self.assertIn("Current step: Compare the totals.", current)
        self.assertIn("Reported completed · The rows match.", current)
        self.assertIn("https://example.org/sample", current)
        with closing(sqlite3.connect(self.db)) as db:
            audit = db.execute("SELECT context FROM events WHERE action = 'log' ORDER BY id").fetchall()
        self.assertEqual([json.loads(row[0]) for row in audit], [
            {"audit": {"action": "worker-delegate", "run_id": 1, "status": "planned"}},
            {"audit": {"action": "worker-start", "run_id": 1, "status": "running"}},
            {"worker_report_id": 1},
            {"worker_disposition_id": 1},
        ])

    def test_worker_history_links_each_disposition_to_its_own_activity(self):
        self.add("Verify local export")
        builder_result = self.folder / "builder result.txt"
        review_check = self.folder / "review check.txt"
        runtime_receipt = self.folder / "runtime receipt.txt"
        for evidence in (builder_result, review_check, runtime_receipt):
            evidence.touch()

        self.run_tasks("delegate", "T-1", "Builder", "Verify rows.", "--role", "build", "--by", "Avery")
        self.run_tasks("worker-start", "W-1", "fixture/build", "--by", "Avery")
        self.run_tasks(
            "worker-report", "W-1", "The rows match.", "--result", "completed", "--by", "Builder",
            "--link", "Builder result", builder_result.name,
        )
        self.run_tasks(
            "worker-collect", "W-1", "Checked the sample.", "--by", "Avery",
            "--link", "Review check", review_check.name,
        )
        self.run_tasks("delegate", "T-1", "Reviewer", "Review rows.", "--role", "review", "--by", "Avery")
        self.run_tasks("worker-start", "W-2", "fixture/review", "--by", "Avery")
        self.run_tasks(
            "worker-stop", "W-2", "Runtime stopped.", "--by", "Avery",
            "--link", "Runtime receipt", runtime_receipt.name,
        )

        with closing(sqlite3.connect(self.db)) as db:
            events = dict(db.execute("SELECT note, id FROM events WHERE action = 'log'"))
        report = events["W-1 · Build worker Builder · Reported completed · The rows match."]
        collection = events["W-1 · Build worker Builder · Collected · Checked the sample."]
        stop = events["W-2 · Review worker Reviewer · Stopped · Runtime stopped."]
        board_url = self.board_file.as_uri()
        expected = [
            "W-2 · Review · Reviewer · Stopped",
            "  Brief: Review rows.",
            "  Effort: high",
            "  Runtime handle: fixture/review",
            "  Disposition: Runtime stopped.",
            f"  Disposition activity · {board_url}#event-{stop}-log",
            f"  Runtime receipt · {runtime_receipt.as_uri()}",
            "W-1 · Build · Builder · Collected",
            "  Brief: Verify rows.",
            "  Effort: high",
            "  Runtime handle: fixture/build",
            "  Report · completed: The rows match.",
            f"  Report activity · {board_url}#event-{report}-log",
            f"  Builder result · {builder_result.as_uri()}",
            "  Disposition: Checked the sample.",
            f"  Disposition activity · {board_url}#event-{collection}-log",
            f"  Review check · {review_check.as_uri()}",
        ]
        self.assertEqual(self.run_tasks("workers", "T-1").splitlines(), expected)
        board = self.board()
        for event in (report, collection, stop):
            self.assertIn(f'id="event-{event}-log"', board)

        self.change("transfer", "Send the verified export.", "--dri", "Morgan")
        self.assertEqual(self.run_tasks("workers", "T-1").splitlines(), expected)

        # Ledgers made before the disposition marker still use their original events.
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE events SET context = '{}' WHERE id IN (?, ?)", (collection, stop))
        self.assertEqual(self.run_tasks("workers", "T-1").splitlines(), expected)

    def test_outstanding_worker_report_stays_visible_after_recent_activity_rolls(self):
        self.add("Collect implementation")
        self.run_tasks("delegate", "T-1", "Blake", "Verify sample.", "--role", "build", "--by", "Avery")
        self.run_tasks("worker-start", "W-1", "fixture/build", "--by", "Avery")
        self.run_tasks(
            "worker-report", "W-1", "Sample checks passed.", "--result", "completed", "--by", "Blake",
            "--link", "Evidence", "https://example.org/receipt",
        )
        report = self.run_tasks("workers", "T-1")
        self.assertIn("Evidence · https://example.org/receipt", report)
        anchor = re.search(r"#event-\d+-log", report).group()
        # A report made before the explicit marker uses its original activity record.
        with closing(sqlite3.connect(self.db)) as db, db:
            event = int(anchor.removeprefix("#event-").removesuffix("-log"))
            db.execute("UPDATE events SET context = '{}' WHERE id = ?", (event,))
        for index in range(8):
            self.change("log", f"Unrelated update {index}.", by="Crew")
        self.assertIn('id="' + anchor[1:] + '"', self.board())
        self.run_tasks("worker-collect", "W-1", "Verified report.", "--by", "Avery")
        self.assertIn("Evidence · https://example.org/receipt", self.run_tasks("workers", "T-1"))

    def test_ready_handoff_shows_the_selected_decision_before_the_next_step(self):
        self.add("Choose export format")
        self.change("start", "Prepare the choice.")
        self.change("assign-human", "Choose the format.", "--on", "Sam", "--option", "CSV", "--option", "JSON")
        self.change("decide", "Approved.", "--choice", "JSON", by="Sam")
        self.assertIn("Decision · JSON · Approved.", self.run_tasks("list", "--status", "ready"))
        self.assertIn("Decision: JSON · Approved.", self.run_tasks("show", "T-1"))
        board = self.board()
        self.assertIn('class="item-step">Decision · JSON · Approved.</span>', board)
        self.assertIn('id="summary-1">Decision</h3>', board)
        self.change("start", "Write the JSON export.")
        self.assertIn("Current step: Write the JSON export.", self.run_tasks("show", "T-1"))

    def request_sample_decision(self, number):
        self.add("Review export format")
        self.change("start", "Prepare the choice.", number=f"T-{number}")
        self.change("assign-human", "Choose the format.", "--on", "Sam", "--option", "CSV",
                    "--option", "JSON", number=f"T-{number}")

    def test_watchers_receive_only_linked_changes_and_source_delivery_retries_are_idempotent(self):
        self.add("Follow a release")
        self.add("Verify a work item", dri="Morgan")
        self.run_tasks(
            "link-source", "T-1", "github", "example/release#12", "https://example.org/pull/12", "--by", "Avery",
        )
        self.run_tasks(
            "link-source", "T-2", "jira", "DEMO-4", "https://example.org/browse/DEMO-4", "--by", "Morgan",
        )
        self.run_tasks("watch", "T-1", "--by", "Sam")
        self.run_tasks("watch", "T-2", "--by", "Jo")
        self.assertIn("No new activity", self.run_tasks("watched", "Sam"))

        self.change("start", "Compare the release totals.")
        github_event = ("source-event", "github", "example/release#12", "delivery-4", "Review approved.")
        self.run_tasks(*github_event)
        self.assertIn("already recorded", self.run_tasks(*github_event))
        self.run_tasks("source-event", "jira", "DEMO-4", "delivery-4", "Acceptance updated.")
        self.assertIn("already watches", self.run_tasks("watch", "T-1", "--by", "Sam"))

        sam = self.run_tasks("watched", "Sam")
        jo = self.run_tasks("watched", "Jo")
        self.assertIn("Compare the release totals.", sam)
        self.assertEqual(sam.count("Review approved."), 1)
        self.assertNotIn("Acceptance updated.", sam)
        self.assertNotIn("Review approved.", jo)
        self.assertIn("Acceptance updated.", jo)
        self.assertIn("Current step: Compare the release totals.", self.run_tasks("show", "T-1"))
        self.assertIn("T-2 · Ready · Morgan", self.run_tasks("next", "--dri", "Morgan"))
        self.assertIn('href="https://example.org/pull/12">GitHub · example/release#12</a>', self.board())
        self.run_tasks("unwatch", "T-1", "--by", "Sam")
        self.assertIn("No new activity", self.run_tasks("watched", "Sam"))
        self.assertEqual(self.run_tasks("watched", "Jo"), jo)

    def test_retired_note_commands_are_absent_and_do_not_change_the_ledger(self):
        self.add("Retain this ticket")
        before = self.db.read_bytes()
        help_text = self.run_tasks("--help")
        for command, args in (
            ("tasknote", ("T-1", "--save")),
            ("note-preview", ("local-file.md",)),
            ("move-note", ("T-1", "old", "new.md", "--by", "Avery")),
            ("scan-note", ("old",)),
        ):
            with self.subTest(command=command):
                self.assertNotIn(command, help_text)
                self.assertIn("invalid choice", self.run_tasks(command, *args, code=2))
        self.assertIn("invalid choice", self.run_tasks(
            "link-source", "T-1", "tasknote", "old", "local-file.md", "--by", "Avery", code=2,
        ))
        self.assertEqual(self.db.read_bytes(), before)

    def test_contributors_append_activity_in_every_state(self):
        # This fixture checks state transitions. Other tests exercise the checkout launcher.
        self.enterContext(patch.object(self, "run_tasks", self.run_tasks_in_process))
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executescript(
                """
                CREATE TABLE tasks (
                    id INTEGER PRIMARY KEY,
                    title TEXT NOT NULL,
                    dri TEXT NOT NULL,
                    brief TEXT NOT NULL
                );
                CREATE TABLE events (
                    id INTEGER PRIMARY KEY,
                    task_id INTEGER NOT NULL REFERENCES tasks (id),
                    action TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    at TEXT NOT NULL,
                    state TEXT NOT NULL,
                    note TEXT NOT NULL,
                    waiting_on TEXT,
                    links TEXT NOT NULL
                );
                CREATE INDEX events_task ON events (task_id, id);
                INSERT INTO tasks VALUES
                    (1, 'First release check', 'Avery', ''),
                    (2, 'Second release check', 'Avery', '');
                INSERT INTO events VALUES
                    (1, 1, 'add', 'Avery', '2026-11-19T15:00:00Z', 'ready', 'Read the draft.', NULL, '[]'),
                    (2, 2, 'add', 'Avery', '2026-11-19T15:01:00Z', 'ready', 'Read the notes.', NULL, '[]');
                """
            )
            db.execute(LEGACY_CHECKLIST_SCHEMA)

        def append(state, actor, note, *links):
            with self.subTest(state=state):
                current, _ = self.run_tasks("show", "T-1").split("\nActivity (newest first)\n", 1)
                self.assertIn(f"T-1 · {state} · Avery", current)
                queue = self.run_tasks("list")
                self.assertIn("Activity logged", self.change("log", note, *links, by=actor))
                updated, history = self.run_tasks("show", "T-1").split("\nActivity (newest first)\n", 1)
                self.assertEqual(updated, current)
                self.assertEqual(self.run_tasks("list"), queue)
                self.assertIn(f"· {actor} · Activity logged\n    {note}", history)

        append("Ready", "Sam", "Found the release draft.")
        self.assertTrue(self.run_tasks("next", "--dri", "Avery").startswith("T-1 · Ready"))
        self.run_tasks("watch", "T-1", "--by", "Pat")
        self.change("start", "Read the release draft.", "--checklist-step", "Read the draft")
        append("In progress", "Jo", "Attached the comparison.", "--link", "Proof", "https://example.org/proof")
        self.change("wait", "Need the signed draft.", "--on", "Build gate", "--automation")
        append("Waiting", "Sam", "The draft is at the gate.")
        self.change("resume", "Review the signed draft.")
        self.change("assign-human", "Choose the release format.", "--on", "Pat", "--option", "PDF", "--option", "HTML")
        append("Assigned to human", "Jo", "Verified both formats.")
        self.change("decide", "Use HTML.", "--choice", "HTML", by="Pat")
        self.change("park", "Revisit with the next batch.", "--review-after", "2099-04-05")
        append("Parked", "Sam", "The next batch is in planning.")
        self.change("unpark", "Read the comparison.")
        self.change("start", "Apply the decision.")
        self.change("done", "The release uses HTML.")
        append("Done", "Jo", "Confirmed the published format.")

        history = self.run_tasks("show", "T-1")
        self.assertEqual(sum(history.count(f"· {actor} · Activity logged") for actor in ("Sam", "Jo")), 6)
        self.assertIn("· Avery · Activity logged\n    Added checklist step 1.", history)
        self.assertIn("Proof: https://example.org/proof", history)
        watched = self.run_tasks("watched", "Pat")
        self.assertEqual(watched.count("Sam · Activity logged"), 2)
        self.assertEqual(watched.count("Jo · Activity logged"), 3)
        self.assertIn("Proof · https://example.org/proof", watched)
        snapshot = self.board_file.read_text(encoding="utf-8")
        self.assertIn('data-actor="Jo" data-action="log"', snapshot)
        self.assertIn('<option value="log">Activity logged</option>', snapshot)
        self.assertIn("Confirmed the published format.", snapshot)
        self.assertIn('href="https://example.org/proof">Proof</a>', snapshot)

    @unittest.skipUnless(shutil.which("node"), "Node is optional for the dashboard interaction test")
    def test_dashboard_filters_and_permalink_navigation(self):
        self.add("Ready item")
        self.add("Waiting item")
        self.change("start", "Read the sample.", number="T-2")
        self.change(
            "update", "Checked the sample.", "--link", "Sample", "https://example.org/sample",
            number="T-2",
        )
        self.change("wait", "Need an answer.", "--on", "Sam", number="T-2")
        self.add("Completed item", dri="Morgan")
        self.change("start", "Check the result.", number="T-3", by="Morgan")
        self.change("done", "The result matches.", number="T-3", by="Morgan")
        snapshot = self.board()
        script = snapshot.split("<script>", 1)[1].split("</script>", 1)[0]
        rows = re.findall(
            r'<li data-state="([^"]+)" data-waiting-on="([^"]*)" data-owner="([^"]*)">\s+<a href="(#task-\d+)"',
            snapshot,
        )
        log_rows = re.findall(
            r'id="(event-\d+-log)" data-actor="([^"]+)" data-action="([^"]+)"',
            snapshot,
        )
        self.assertEqual(
            [(actor, action) for _, actor, action in log_rows],
            [("Morgan", "done"), ("Avery", "wait"), ("Avery", "update")],
        )
        for anchor, _, _ in log_rows:
            self.assertIn(f'href="#{anchor}" aria-label="Link to ', snapshot)
        self.assertIn('href="https://example.org/sample">Sample</a>', snapshot)
        harness = """
const assert = require("node:assert/strict");
const vm = require("node:vm");
const { rows, logRows, script } = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const controls = {
  state: {}, owner: {}, person: {}, "no-matches": {},
  "log-actor": {}, "log-action": {}, "log-filters": {}, "log-no-matches": {},
};
for (const control of Object.values(controls)) {
  control.value = "";
  control.addEventListener = (_, callback) => { control.change = callback; };
}
const filters = { hidden: true };
const items = rows.map(([state, waitingOn, owner, hash]) => ({
  dataset: { state, waitingOn, owner },
  link: { hash, setAttribute(_, value) { this.current = value; } },
  querySelector() { return this.link; },
}));
for (const item of items) {
  controls[item.link.hash.slice(1)] = { focus() { this.focused = true; } };
}
const logItems = logRows.map(([id, actor, action]) => ({
  id, dataset: { actor, action }, focus() { this.focused = true; },
}));
const window = {
  location: { hash: "#task-1" },
  listeners: [],
  addEventListener(_, callback) { this.listeners.push(callback); },
  navigate() { this.listeners.forEach(callback => callback()); },
};
const document = {
  getElementById: id => controls[id],
  querySelectorAll: selector => selector === ".queue li" ? items : logItems,
  querySelector: () => filters,
};
vm.runInNewContext(script, { window, document });
assert.equal(filters.hidden, false);
assert.equal(controls["task-1"].hidden, false);
assert.equal(controls["task-2"].hidden, true);
controls.owner.value = "Avery";
controls.owner.change();
assert.equal(controls["no-matches"].hidden, true);
controls.owner.value = "Nobody";
controls.owner.change();
assert.equal(controls["no-matches"].hidden, false);
controls.owner.value = "";
controls.person.value = "Sam";
controls.person.change();
assert.deepEqual(items.map(item => item.hidden), [false, true, true]);
assert.equal(items[0].link.current, "true");
assert.equal(controls["task-2"].hidden, false);
controls.state.value = "done";
controls.state.change();
assert.equal(controls["no-matches"].hidden, false);
controls.state.value = "";
controls.person.value = "";
window.location.hash = "#task-2";
window.navigate();
assert.equal(controls["task-2"].focused, true);
assert.equal(controls["task-1"].hidden, true);
assert.equal(controls["no-matches"].hidden, true);

assert.equal(controls["log-filters"].hidden, false);
const logActor = controls["log-actor"];
const logAction = controls["log-action"];
logActor.value = "Avery";
logActor.change();
assert.deepEqual(logItems.map(item => item.hidden), [true, false, false]);
logAction.value = "done";
logAction.change();
assert.equal(controls["log-no-matches"].hidden, false);
window.location.hash = "#" + logItems[1].id;
window.navigate();
assert.equal(logActor.value, "Avery");
assert.equal(logAction.value, "");
assert.equal(logItems[1].hidden, false);
assert.equal(logItems[1].focused, true);
assert.equal(controls["log-no-matches"].hidden, true);
"""
        result = subprocess.run(
            ["node", "-e", harness],
            input=json.dumps({"rows": rows, "logRows": log_rows, "script": script}),
            text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
