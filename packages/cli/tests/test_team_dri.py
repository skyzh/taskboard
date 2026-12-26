"""Exercise the normal CLI with a scoped Team DRI transport."""

from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from taskboard_cli import main
from taskboard_client.direct import DirectBoard, TeamBoard


BOARD = "https://taskboard.example/tasks"
ENROLLMENT = "9b8135e2-c630-4bdf-a86e-cb56a6696732"
OTHER = "227ca2a9-e011-411f-a1e1-0a0151ffe745"
CLAIM = "tbea_claim_" + "F" * 43
TOKEN = "tbea_" + "G" * 43


class TeamDriCliTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", {
            "XDG_CONFIG_HOME": folder, "SLOCK_CURRENT_AGENT_ID": "fixture", "TASKBOARD_WORK_TICKETS": "T-123",
        }))
        self.transport = Mock()
        self.transport.open.side_effect = self.request
        self.board = TeamBoard(BOARD, ENROLLMENT, opener=self.transport)
        self.requests = []
        self.actions = ["context", "my-next", "my-queue", "task", "advance-task"]
        self.exchange_id = ENROLLMENT
        self.expires_at = "2030-04-01T17:00:00+00:00"
        self.state = "ready"

    def request(self, request, *, timeout):
        parts = urlsplit(request.full_url)
        self.assertEqual(f"{parts.scheme}://{parts.netloc}", "https://taskboard.example")
        headers = {key.lower(): value for key, value in request.header_items()}
        self.assertNotIn("x-taskboard-personal-agent", headers)
        self.assertNotIn("x-taskboard-local-dri", headers)
        self.assertNotIn("x-taskboard-work-ticket", headers)
        self.assertNotIn("cookie", headers)
        body = json.loads(request.data) if request.data else None
        self.requests.append((parts.path, request.get_method(), parse_qs(parts.query), body))

        principal = f"external-agent:{ENROLLMENT}"
        if parts.path == "/tasks/api/v1/external-agents/claim":
            self.assertNotIn("authorization", headers)
            self.assertEqual(body, {"claim": CLAIM, "enrollment_id": ENROLLMENT})
            data = {"id": self.exchange_id, "principal": principal, "project": "LAB", "token": TOKEN,
                    "expires_at": self.expires_at}
        else:
            self.assertEqual(headers.get("authorization"), f"Bearer {TOKEN}")
            action_prefix = "/tasks/api/v1/external-agents/actions/"
            self.assertTrue(parts.path.startswith(action_prefix))
            action = parts.path.removeprefix(action_prefix)
            self.assertIn(action, self.actions)
            task = {"id": 2, "key": "LAB-1", "project": "LAB", "title": "Owned sample", "state": self.state,
                    "dri": principal, "note": "Review the fixture."}
            if action == "context":
                data = {"actor": {"id": principal, "kind": "agent", "name": "Fixture DRI"}, "board": BOARD + "/",
                        "project": "LAB", "actions": self.actions}
            elif action == "my-next":
                self.assertEqual(parse_qs(parts.query), {"project": ["LAB"]})
                work = {key: task[key] for key in ("id", "key", "title")}
                data = {"work": None if self.state == "done" else dict(work, kind=self.state)}
            elif action == "task":
                self.assertEqual(parse_qs(parts.query), {"id": ["LAB-1"]})
                data = {"task": task, "brief": "Check the sample.", "checklist": []}
            elif action == "my-queue":
                self.assertEqual(parse_qs(parts.query), {"project": ["LAB"], "state": ["ready"]})
                data = {"items": [task], "next_cursor": None}
            else:
                self.assertEqual(set(body) - {"details"}, {"id", "transition", "note"})
                self.assertEqual(body["id"], "LAB-1")
                self.state = "in_progress" if body["transition"] == "start" else "done"
                data = {"receipt": self.state}
        response = BytesIO(json.dumps(data).encode())
        response.status = 200
        return response

    def cli(self, *args, stdin=""):
        with (
            patch("sys.stdin", StringIO(stdin)),
            patch("taskboard_cli.shared.TeamBoard", return_value=self.board) as selected,
            patch("taskboard_cli.shared.SharedBoard") as raft,
            patch("taskboard_cli.shared.DirectBoard") as personal,
            redirect_stdout(StringIO()) as out,
            redirect_stderr(StringIO()) as err,
        ):
            code = main(["--url", BOARD, "--team-dri", ENROLLMENT, *args])
        selected.assert_called_once_with(BOARD, ENROLLMENT)
        raft.assert_not_called()
        personal.assert_not_called()
        output = out.getvalue() + err.getvalue()
        self.assertNotIn(CLAIM, output)
        self.assertNotIn(TOKEN, output)
        return code, output

    def test_normal_team_dri_commands_use_the_enrolled_actions(self):
        self.assertEqual(self.cli("login", "--claim-stdin", stdin=CLAIM + "\n")[0], 0)
        self.assertEqual(self.board.credentials.path.stat().st_mode & 0o777, 0o600)
        for args, expected in (
            (("context",), "Team DRI · Fixture DRI · LAB"),
            (("next",), "LAB-1 · Owned sample"),
            (("list", "--status", "ready"), "LAB-1 · Ready · Owned sample"),
            (("show", "LAB-1"), "Check the sample."),
            (("start", "LAB-1", "Review the fixture."), "Committed · in_progress"),
            (("done", "LAB-1", "Checked the fixture."), "Committed · done"),
            (("next",), "No actionable work"),
        ):
            with self.subTest(command=args[0]):
                code, output = self.cli(*args)
                self.assertEqual(code, 0)
                self.assertIn(expected, output)
        for flags in (("--board",), ("--owner", "Avery")):
            code, output = self.cli("list", "--status", "ready", *flags)
            self.assertEqual(code, 1)
            self.assertIn("own assigned tickets", output)
        self.actions = ["context", "my-next"]
        code, output = self.cli("capabilities")
        self.assertEqual(code, 0)
        self.assertIn("context, login, logout, next", output)
        self.assertNotIn("start", output)
        code, output = self.cli("start", "LAB-1", "Try the fixture.")
        self.assertEqual(code, 1)
        self.assertIn("outside the Team DRI enrollment grant", output)

    def test_session_is_scoped_to_board_and_enrollment_without_fallback(self):
        personal = DirectBoard(BOARD).credentials
        personal.save("tbpa_" + "P" * 43)
        self.assertEqual(self.cli("context")[0], 1)
        self.assertEqual(self.requests, [])
        self.exchange_id = OTHER
        self.assertEqual(self.cli("login", "--claim-stdin", stdin=CLAIM)[0], 1)
        self.assertFalse(self.board.credentials.path.exists())
        self.exchange_id = ENROLLMENT
        self.assertEqual(self.cli("login", "--claim-stdin", stdin=CLAIM)[0], 0)
        self.assertIsNone(TeamBoard(BOARD, OTHER).credentials.read())
        self.assertIsNone(TeamBoard(BOARD + "/another", ENROLLMENT).credentials.read())
        self.assertEqual(TeamBoard(BOARD + "/", ENROLLMENT).credentials.read(), TOKEN)
        self.assertNotEqual(personal.path, self.board.credentials.path)
        self.assertEqual(self.cli("logout")[0], 0)
        self.assertIsNone(self.board.credentials.read())
        self.assertEqual(personal.read(), "tbpa_" + "P" * 43)

    def test_failed_transport_and_forbidden_api_do_not_disclose_claim(self):
        self.transport.open.side_effect = HTTPError(BOARD, 401, "Fixture", {}, BytesIO(b"{}"))
        code, output = self.cli("login", "--claim-stdin", stdin=CLAIM)
        self.assertEqual(code, 1)
        self.assertIn("rejected the enrollment claim (HTTP 401)", output)
        self.assertFalse(self.board.credentials.path.exists())
        sent = self.transport.open.call_count
        with self.assertRaisesRegex(ValueError, "signed action endpoint"):
            self.board.api("/api/v1/raft/context", "GET")
        self.assertEqual(self.transport.open.call_count, sent)

    def test_cli_rejects_transition_options_outside_the_team_action(self):
        self.assertEqual(self.cli("login", "--claim-stdin", stdin=CLAIM)[0], 0)
        code, output = self.cli("start", "LAB-1", "Review the fixture.", "--check", "1")
        self.assertEqual(code, 1)
        self.assertIn("For Team DRI Start and Done", output)
        self.assertEqual([request[0].rsplit("/", 1)[1] for request in self.requests], ["claim", "context"])
