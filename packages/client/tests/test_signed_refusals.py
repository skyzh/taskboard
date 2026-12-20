"""Refusals should explain the next step without replaying server content."""

import json
import subprocess
import unittest
from unittest.mock import patch

from taskboard_client.connection import SharedBoard
from taskboard_client.direct import DirectBoard, TeamBoard


class RefusalTest(unittest.TestCase):
    def test_refusals_do_not_render_response_text_or_feedback(self):
        private = "Authorization: Bearer sentinel https://board.example/?token=sentinel private-ticket"
        body = {"error": private, "hint": private,
                "feedback": [{"code": "FORBIDDEN", "level": "error", "message": private}]}
        direct = DirectBoard("https://board.example")
        raft = SharedBoard("fixture")
        for status in (401, 403, 503):
            failure = {"code": "INTEGRATION_INVOKE_FAILED", "fault_domain": "integration_action",
                       "message": f"service action failed (HTTP {status})", "details": {"response_body": body}}
            carrier = subprocess.CompletedProcess([], 1, json.dumps({"ok": False, "error": failure}), private)
            for board in (direct, raft):
                for write in (True, False):
                    with (
                        self.subTest(status=status, board=type(board).__name__, write=write),
                        patch.object(direct, "request", return_value=(status, body)) as request,
                        patch("taskboard_client.connection.subprocess.run", return_value=carrier) as invoke,
                    ):
                        with self.assertRaises(RuntimeError) as caught:
                            board.invoke("advance-task" if write else "my-queue", write=write)
                        text = str(caught.exception)
                        self.assertIn(f"HTTP {status}", text)
                        self.assertNotIn("sentinel", text)
                        self.assertNotIn("private-ticket", text)
                        self.assertNotIn("--local-dri", text)
                        self.assertFalse(getattr(caught.exception, "feedback", None))
                        if write and status == 503:
                            self.assertIn("outcome unknown", text)
                        self.assertEqual(request.call_count + invoke.call_count, 1)

    def test_only_missing_local_identity_gets_selection_hint(self):
        url = "https://board.example"
        identifier = "00000000-0000-0000-0000-000000000001"
        for board, expected in ((DirectBoard(url), True), (DirectBoard(url, local_dri="local-dri:" + identifier), False),
                                (TeamBoard(url, identifier), False)):
            with patch.object(board, "request", return_value=(403, {
                "error": "Select an owned Local DRI to report watcher readiness.",
            })):
                with self.assertRaises(RuntimeError) as caught:
                    board.invoke("local-dri-watcher", write=True)
                self.assertEqual("--local-dri" in str(caught.exception), expected)
