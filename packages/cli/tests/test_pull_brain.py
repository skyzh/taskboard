"""A user can save a file while the CLI is waiting for the server."""

from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from taskboard_cli.brain import document, pull


class PullBrainTest(TestCase):
    def test_note_saved_while_fetching_is_preserved(self):
        url = "https://board.example"
        item = dict(key="T-1", modified_at="2026-12-19T00:00:00Z", version=2)
        detail = dict(item, title="Title", brief="Updated")

        class Board:
            def invoke(self, action, fields):
                calls.append((action, fields))
                if not fields:
                    return {"items": [item]}
                path.write_text("Local note")
                return {"items": [detail]}

        for existing in (False, True):
            with self.subTest(existing=existing), TemporaryDirectory() as folder:
                root = Path(folder)
                path = root / "T-1.md"
                if existing:
                    path.write_bytes(document(url, dict(detail, version=1, brief="Original")))
                calls = []
                errors = StringIO()
                with redirect_stderr(errors):
                    result = pull(Board(), url, root, None)
                self.assertEqual(path.read_text(), "Local note")
                self.assertIn("modified locally", errors.getvalue())
                self.assertIn("0 downloaded", result)
                self.assertEqual(calls, [("pull-brain", {}), ("pull-brain", {"id": "T-1"})])
