"""The authenticated agent alone records its own answers within the selected project."""

from contextlib import closing

import test_reporting_lines as lines
import test_tasks_service as service
from tasks_storage import write


class AgentConsentTest(service.BackendTestCase):
    def setUp(self):
        self.fixture = lines.ReportingLinesTest()
        self.fixture.postgres_dsn = self.postgres_dsn
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

    def answer(self, project="T", changes=None, *, client=None, status=200):
        options = {"method": "PATCH", "json": changes} if changes is not None else {}
        return self.fixture.call(
            client or self.fixture.writer, f"/api/v1/projects/{project}/agent-consent", status=status, **options,
        ).json

    def test_answers_are_optional_independent_and_scoped_to_the_caller_and_project(self):
        f = self.fixture
        empty = {"assignments": None, "project_defaults": None, "manager": None}
        self.assertEqual(self.answer()["answers"], empty)
        self.answer(changes={"assignments": True})
        self.answer(changes={"project_defaults": False, "manager": False})
        expected = {"assignments": True, "project_defaults": False, "manager": False}
        self.assertEqual(self.answer()["answers"], expected)
        self.assertEqual(self.answer("LAB")["answers"], empty)
        self.assertEqual(self.answer(client=f.peer)["answers"], empty)
        self.answer("PRIVATE", {"assignments": True}, client=f.peer, status=404)
        self.answer(changes={"assignments": True}, client=f.person, status=403)
        self.answer(changes={"assignments": True}, client=f.portal, status=401)
        for changes in ({}, {"agent": f.other}, {"assignments": 1}, {"project_defaults": None}):
            self.answer(changes=changes, status=400)
        self.assertEqual(self.answer()["answers"], expected)
        with closing(f.board.connect()) as db, write(db):
            db.execute("INSERT INTO project_dri_removals VALUES (?, ?, ?, ?)", ("T", f.agent, "check", "{}"))
        self.answer(changes={"assignments": False}, status=404)

    def test_manager_changes_require_an_explicit_new_answer(self):
        f = self.fixture
        f.change(f.agent, f.parent)
        for project in ("T", "PRIVATE"):
            self.answer(project, {"manager": f.parent, "assignments": True})
            self.assertEqual(self.answer(project)["answers"]["manager"], f.parent)
        f.change(f.agent, f.editor_key)
        self.assertEqual(self.answer()["current_manager"], f.editor_key)
        self.assertIsNone(self.answer()["answers"]["manager"])
        self.assertNotIn(f.editor_key, str(self.answer("PRIVATE")))
        self.answer("PRIVATE", {"manager": f.editor_key}, status=409)
        self.answer(changes={"manager": f.parent}, status=409)
        self.answer(changes={"manager": f.editor_key})
        self.assertTrue(self.answer()["answers"]["assignments"])
        self.answer(changes={"manager": False})
        self.assertFalse(self.answer()["answers"]["manager"])
        self.assertEqual(self.answer()["current_manager"], f.editor_key)
        f.board.action(f.writer, "set-reporting-line", {"agent": f.agent, "reports_to": f.parent}, status=403)

    def test_deployment_identity_provider_uses_the_same_principal(self):
        f = self.fixture
        identity = f.board.provider.wake_recipient("Avery").identity
        app = service.create_app(
            None if self.postgres_dsn else f.board.database, postgres_dsn=f.board.postgres_dsn,
            public_url=service.ORIGIN + service.BASE, portal_upstream_token=service.PORTAL_FIXTURE,
            identity_provider=lambda: identity,
        )
        result = self.answer(client=app.test_client(), changes={"assignments": False})
        self.assertEqual(result["agent"], f.agent)
        self.assertFalse(self.answer()["answers"]["assignments"])
