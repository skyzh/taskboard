"""Exercise project Highlights on both backends."""

from contextlib import closing
from io import StringIO
import json
from unittest.mock import patch

import test_tasks_service as service
from taskboard_server import project_lifecycle
import tasks_projects as projects
import tasks_goals as goals
import tasks_ring1 as ring1
from tasks_storage import write


class HighlightsTest(service.BackendTestCase):
    url = "/api/v1/projects/T/highlights"

    def setUp(self):
        self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        app = self.board.app(portal_reader=True)
        self.call = self.board.call
        self.app = app
        self.agent, self.key = self.board.login(app, "Avery")
        self.editor, self.human = self.board.login(app, "Sam")
        self.portal = app.test_client()
        with closing(self.board.connect()) as db, write(db):
            projects.register(db, "T", "Taskboard", self.human)
            projects.register(db, "LAB", "Lab", self.human)
            ring1.mark_private(db, "LAB", [self.human])
        self.intro = {"id": "a", "type": "intro", "width": 1, "dri": self.key}

    def save(self, blocks, revision=0, status=200):
        return self.call(self.editor, self.url, method="PUT", json={"revision": revision, "blocks": blocks},
                         status=status).json

    def test_shared_layout(self):
        self.assertEqual(self.call(self.portal, self.url).json,
                         {"project": "T", "revision": 0, "blocks": [], "editable": False})
        ticket = self.board.action(self.agent, "create-task", {
            "project": "T", "title": "Example", "step": "Start work.",
        })["receipt"].split()[0]
        with closing(self.board.connect()) as db, write(db):
            goal = goals.create_goal_ticket(db, "T", self.key, "standing", "Check reports", None, "[]")
        blocks = [self.intro, {"id": "b", "type": "title", "width": 3, "text": "Delivery review"},
                  {"id": "c", "type": "text", "width": 2, "text": "One\nTwo"},
                  {"id": "d", "type": "work", "width": 2, "dri_group": "team"},
                  {"id": "e", "type": "goals", "width": 2, "dri_group": "reports:" + self.human},
                  {"id": "f", "type": "ticket", "width": 1, "ticket": ticket},
                  {"id": "g", "type": "goal", "width": 1, "ticket": f"T-{goal}"},
                  {"id": "h", "type": "recent", "width": 1, "dri": self.key}]
        saved = self.save(blocks)
        self.assertEqual(saved, {"project": "T", "revision": 1, "blocks": blocks, "editable": True})
        self.save([], status=409)
        self.assertEqual(self.call(self.portal, self.url).json, {**saved, "editable": False})
        self.assertEqual(self.save(blocks[::-1], 1)["blocks"], blocks[::-1])
        self.save([{**blocks[5], "ticket": f"T-{goal}"}], 2, status=400)
        self.assertEqual(self.save([], 2)["blocks"], [])

    def test_permissions_and_scope(self):
        for client, status in ((self.portal, 401), (self.agent, 403)):
            self.call(client, self.url, method="PUT", json={"revision": 0, "blocks": []}, status=status)
            self.call(client, self.url.replace("/T/", "/LAB/"), status=404)
        for invalid in ([self.intro, self.intro], [{**self.intro, "width": True}],
                        [{**self.intro, "dri": "unknown"}], [{**self.intro, "project": "LAB"}],
                        [{"id": "a", "type": "ticket", "width": 1, "ticket": "LAB-1"}]):
            self.save(invalid, status=400)
        with closing(self.board.connect()) as db, write(db):
            project_lifecycle.change(db, "T", self.human, archive=True)
        self.assertFalse(self.call(self.editor, self.url).json["editable"])
        self.save([], status=409)

    def test_manager_cli_edits_reorders_and_restores(self):
        with closing(self.board.connect()) as db, write(db):
            projects.set_owner(db, "T", self.key, True)
            projects.register(db, "OPS", "Operations", self.key)
        self.assertTrue(self.call(self.agent, self.url.replace("/T/", "/OPS/")).json["editable"])

        def cli(*args, layout=None):
            with patch("sys.stdin", StringIO(json.dumps(layout))):
                status, output, errors = self.board.shared_cli(self.agent, *args)
            self.assertEqual(status, 0, errors)
            return json.loads(output)

        title = {"id": "b", "type": "title", "width": 3, "text": "Review"}
        self.save([self.intro, title])
        original = cli("highlights", "T")
        self.assertTrue(original["editable"])
        changed = cli("set-highlights", "T", "--layout-file", "-",
                      layout={**original, "blocks": [title, self.intro]})
        self.assertEqual(changed["revision"], 2)
        current = cli("highlights", "T")
        self.assertEqual(current["blocks"], [title, self.intro])
        self.board.action(self.agent, "set-highlights", {
            "project": "T", "layout": json.dumps({"revision": 1, "blocks": []}),
        }, status=409)
        cli("set-highlights", "T", "--layout-file", "-", layout={**current, "blocks": original["blocks"]})
        self.assertEqual(self.call(self.portal, self.url).json["blocks"], original["blocks"])

    def test_manager_scope_and_revocation(self):
        body = {"revision": 0, "blocks": [self.intro]}
        params = {"project": "T", "layout": json.dumps(body)}
        self.board.action(self.portal, "set-highlights", params, status=401)
        self.board.action(self.agent, "set-highlights", params, status=403)
        with closing(self.board.connect()) as db, write(db):
            projects.register(db, "OTHER", "Other", self.human)
            projects.set_owner(db, "T", self.key, True)
        for project, status in (("OTHER", 403), ("LAB", 404)):
            self.board.action(self.agent, "set-highlights", {**params, "project": project}, status=status)
            self.call(self.agent, self.url.replace("/T/", f"/{project}/"), method="PUT", json=body, status=status)
        self.call(self.agent, self.url, method="PUT", json=body)
        with closing(self.board.connect()) as db, write(db):
            projects.set_owner(db, "T", self.key, False)
        self.assertFalse(self.board.action(self.agent, "highlights", query_string={"project": "T"})["editable"])
        self.board.action(self.agent, "set-highlights", {**params, "layout": json.dumps({
            "revision": 1, "blocks": [],
        })}, status=403)
        self.assertEqual(self.call(self.portal, self.url).json["blocks"], [self.intro])

    def test_removed_dri_round_trip(self):
        self.save([self.intro])
        with closing(self.board.connect()) as db, write(db):
            db.execute("INSERT INTO project_dri_removals VALUES (?, ?, ?, ?)", ("T", self.key, "check", "{}"))
        placeholder = {"id": "a", "type": "intro", "width": 1, "unavailable": True}
        self.assertEqual(self.call(self.portal, self.url).json["blocks"], [placeholder])
        manager, manager_key = self.board.login(self.app, "Blake")
        with closing(self.board.connect()) as db, write(db):
            projects.set_owner(db, "T", manager_key, True)
        saved = self.board.action(manager, "set-highlights", {
            "project": "T", "layout": json.dumps({"revision": 1, "blocks": [{**placeholder, "width": 2}]}),
        })
        self.assertEqual(saved["blocks"], [{**placeholder, "width": 2}])
        with closing(self.board.connect()) as db, write(db):
            db.execute("DELETE FROM project_dri_removals WHERE project = ?", ("T",))
        self.assertEqual(self.call(self.portal, self.url).json["blocks"], [{**self.intro, "width": 2}])
