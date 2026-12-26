"""Page decisions and answers without saving their contents or changing the board."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from taskboard_cli import main
from taskboard_cli.arguments import arguments
from taskboard_cli.decision_sweep import sweep


class DecisionSweepTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "review.json"
        self.context = {"board": "https://tasks.example.test/tasks/", "actor": {"kind": "agent", "id": "avery"}}
        self.answer = {"id": 7, "type": "activity", "action": "decide", "project": "T", "title": "Private title"}
        self.decision = {**self.answer, "id": 4, "action": "log"}
        self.first = {"items": [self.answer], "next_cursor": "7:activity"}
        self.last = {"items": [self.decision], "next_cursor": None}
        self.args = ["--shared", "decision-sweep", "--project", "T", "--limit", "1"]
        self.resume = arguments([*self.args, "--progress-file", str(self.path)])

    def test_audit_uses_one_signed_search_and_no_progress_file(self):
        with patch.dict("os.environ", {}, clear=True), patch(
            "taskboard_cli.shared.SharedBoard.invoke", side_effect=[self.context, self.last],
        ) as invoke, redirect_stdout(StringIO()) as output:
            self.assertEqual(main([*self.args, "--audit", "--before", "7:activity"]), 0)
        self.assertEqual(invoke.call_count, 2)
        invoke.assert_called_with("search-results", {
            "project": "T", "type": "activity", "activity_type": "decision", "limit": 1, "before": "7:activity",
        })
        self.assertEqual(json.loads(output.getvalue()), {**self.last, "complete": True, "reviewed": 1})
        self.assertFalse(self.path.exists())

    def test_resume_after_failure_and_completed_retry(self):
        board = Mock()
        board.invoke.side_effect = [self.first, RuntimeError("read failed"), self.last]
        first = sweep(board, self.context, self.resume)
        self.assertEqual(first, {**self.first, "complete": False, "reviewed": 1})
        saved = self.path.read_text()
        self.assertEqual(set(json.loads(saved)), {"scope", "reviewed", "next_cursor", "complete"})
        for private in ("Private title", "avery", "tasks.example.test"):
            self.assertNotIn(private, saved)
        with self.assertRaisesRegex(RuntimeError, "read failed"):
            sweep(board, self.context, self.resume)
        self.assertEqual(self.path.read_text(), saved)
        last = sweep(board, self.context, self.resume)
        self.assertEqual(board.invoke.call_args.args[1]["before"], "7:activity")
        self.assertEqual(first["items"] + last["items"], [self.answer, self.decision])
        self.assertEqual(last, {**self.last, "complete": True, "reviewed": 2})
        self.assertEqual(sweep(board, self.context, self.resume), {**last, "items": []})
        self.assertEqual(board.invoke.call_count, 3)

    def test_progress_is_bound_to_the_board_actor_and_project(self):
        board = Mock()
        board.invoke.return_value = self.first
        sweep(board, self.context, self.resume)
        for changed in ({"actor": {"id": "blake"}}, {"board": "https://other.example.test/"}):
            with self.assertRaisesRegex(ValueError, "board, actor and project"):
                sweep(board, {**self.context, **changed}, self.resume)
        self.resume.project = "LAB"
        with self.assertRaisesRegex(ValueError, "board, actor and project"):
            sweep(board, self.context, self.resume)
        self.assertEqual(board.invoke.call_count, 1)

    def test_repeated_out_of_scope_or_malformed_pages_do_not_advance(self):
        board = Mock()
        board.invoke.return_value = self.first
        sweep(board, self.context, self.resume)
        saved = self.path.read_bytes()
        for invalid in (self.first, {**self.last, "items": [{**self.decision, "project": "LAB"}]},
                        {**self.last, "next_cursor": "3:activity"}, {**self.last, "next_cursor": "untrusted"}):
            board.invoke.return_value = invalid
            with self.assertRaises(ValueError):
                sweep(board, self.context, self.resume)
            self.assertEqual(self.path.read_bytes(), saved)

    def test_broken_output_does_not_consume_a_page(self):
        command = [*self.args, "--progress-file", str(self.path)]
        with patch.dict("os.environ", {}, clear=True), patch(
            "taskboard_cli.shared.SharedBoard.invoke", side_effect=[self.context, self.first] * 2,
        ):
            with redirect_stdout(StringIO()) as broken, patch.object(broken, "flush", side_effect=BrokenPipeError):
                self.assertEqual(main(command), 1)
            self.assertFalse(self.path.exists())
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(main(command), 0)
            self.assertEqual(json.loads(output.getvalue())["items"], [self.answer])
            self.assertEqual(json.loads(self.path.read_text())["reviewed"], 1)
