"""Retired project layouts remain stored without an API or CLI surface."""

from contextlib import closing, redirect_stderr
from io import StringIO
import json

from taskboard_cli.arguments import arguments
import test_tasks_service as service
from tasks_storage import write


class HighlightsTest(service.BackendTestCase):
    def test_retirement_preserves_stored_layout(self):
        board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        app = board.app(portal_reader=True)
        agent, _ = board.login(app, "Avery")
        editor, _ = board.login(app, "Sam")
        layout = json.dumps({"revision": 7, "blocks": [{"id": "a", "type": "text", "width": 1, "text": "Keep"}]})
        with closing(board.connect()) as db, write(db):
            db.execute("INSERT INTO board_settings (key, value) VALUES (?, ?)", ("highlights:T", layout))

        url = "/api/v1/projects/T/highlights"
        for client in (app.test_client(), agent, editor):
            board.call(client, url, status=404)
            board.call(client, url, method="PUT", json={"revision": 7, "blocks": []}, status=404)
        board.action(agent, "highlights", query_string={"project": "T"}, status=404)
        board.action(agent, "set-highlights", {"project": "T", "layout": layout}, status=404)
        for command in ("highlights", "set-highlights"):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                arguments(["--shared", command, "T", *(["--layout-file", "-"] if command.startswith("set-") else [])])
            self.assertEqual(error.exception.code, 2)
        with closing(board.connect()) as db:
            self.assertEqual(db.execute("SELECT value FROM board_settings WHERE key = 'highlights:T'").fetchone()[0],
                             layout)
