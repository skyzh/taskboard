"""Exercise project Highlights on both backends."""

from contextlib import closing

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

    def test_removed_dri_round_trip(self):
        self.save([self.intro])
        with closing(self.board.connect()) as db, write(db):
            db.execute("INSERT INTO project_dri_removals VALUES (?, ?, ?, ?)", ("T", self.key, "check", "{}"))
        placeholder = {"id": "a", "type": "intro", "width": 1, "unavailable": True}
        self.assertEqual(self.call(self.portal, self.url).json["blocks"], [placeholder])
        self.save([{**placeholder, "width": 2}], 1)
        with closing(self.board.connect()) as db, write(db):
            db.execute("DELETE FROM project_dri_removals WHERE project = ?", ("T",))
        self.assertEqual(self.call(self.portal, self.url).json["blocks"], [{**self.intro, "width": 2}])
