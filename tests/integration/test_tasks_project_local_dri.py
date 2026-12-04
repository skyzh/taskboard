"""Verify project-owner Local DRI registration on a disposable signed board."""

from contextlib import closing
import unittest

from tasks_storage import open_sqlite, write
import test_tasks_service as service


ORIGIN = {"Origin": service.ORIGIN}
REGISTER = "/api/v1/personal-agents/local-dris"
PROJECTS = "/api/v1/projects"
OPS = PROJECTS + "/OPS/local-dris"


class ProjectLocalDRITest(unittest.TestCase):
    def setUp(self):
        self.fixture = service.TasksServiceTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        subject = self.fixture.provider.people["Sam"]["sub"]
        self.app = self.fixture.app(portal_reader=True, project_admin_subject=subject)
        self.admin, self.admin_id = self.fixture.login(self.app, "Sam")
        self.owner, self.owner_id = self.fixture.login(self.app, "Quinn")
        self.call = self.fixture.call
        self.call(self.admin, PROJECTS, method="POST", headers=ORIGIN,
                  json={"prefix": "OPS", "title": "Fixture operations", "dri": self.owner_id})

    def create(self, name, *, client=None, path=OPS, status=200, **fields):
        return self.call(client if client is not None else self.owner, path, method="POST", headers=ORIGIN,
                         status=status, json={"name": name, **fields})

    def bearer(self, identifier=None):
        connection = self.call(self.owner, "/api/v1/personal-agents/connections", method="POST", headers=ORIGIN,
                               json={"session": "Disposable Local DRI"}).json
        headers = {**ORIGIN, "Authorization": "Bearer " + connection["token"]}
        return {**headers, "X-Taskboard-Local-DRI": identifier} if identifier else headers

    def test_project_owner_and_board_manager_get_separate_stable_registrations(self):
        anonymous = self.app.test_client()
        self.call(anonymous, OPS, status=401)
        self.call(self.owner, OPS, method="POST", json={"name": "Wrong origin"}, status=403)
        self.call(self.owner, PROJECTS + "/T/local-dris", status=403)
        self.create("Outside", path=PROJECTS + "/T/local-dris", status=403)
        self.create("Wrong scope", status=400, project="T")
        self.create("Line one\nLine two", status=400)
        self.create("Wrong choice", status=400, human_questions="unsupported")

        admin_local = self.create("Runner", client=self.admin).json["local_dri"]
        created = self.create("Runner", human_questions="taskboard")
        profile = created.json["local_dri"]
        self.assertEqual(created.headers["Cache-Control"], "no-store")
        self.assertEqual(profile, {"id": profile["id"], "name": "Runner", "project": "OPS",
                                   "human_questions": "taskboard", "watcher_ready": False})
        self.assertNotEqual(admin_local["id"], profile["id"])
        self.assertEqual(self.call(self.admin, OPS).json, {"local_dris": [admin_local]})
        self.assertEqual(self.call(self.owner, OPS).json, {"local_dris": [profile]})
        before = self.call(self.owner, "/api/v1/revision").json
        self.assertEqual(self.create("Runner").json["local_dri"], profile)
        self.assertEqual(self.call(self.owner, "/api/v1/revision").json, before)

        personal = self.create("Outside personal registration", path=REGISTER, project="T").json["local_dri"]
        self.assertEqual(self.call(self.owner, OPS).json, {"local_dris": [profile]})
        self.assertCountEqual(self.call(self.owner, REGISTER).json["local_dris"], [personal, profile])
        with closing(open_sqlite(self.fixture.database)) as db:
            event = db.execute("SELECT actor FROM audit_events WHERE operation = ? AND record_id = ?",
                               ("register-local-dri", profile["id"])).fetchone()
            self.assertEqual(event["actor"], self.owner_id)

        headers = self.bearer(profile["id"])
        context = self.fixture.action(anonymous, "context", headers=headers)
        self.assertEqual((context["actor"]["id"], context["actor"]["dri_kind"], context["project"]),
                         (profile["id"], "local", "OPS"))
        self.call(anonymous, OPS, headers=headers, status=403)
        self.call(anonymous, OPS, headers=self.bearer(), status=403)

    def test_ring1_and_agent_owner_still_use_existing_role_rules(self):
        agent, agent_id = self.fixture.login(self.app, "Avery")
        self.call(self.admin, PROJECTS, method="POST", headers=ORIGIN,
                  json={"prefix": "TEAM", "title": "Agent owned", "dri": agent_id})
        team_path = PROJECTS + "/TEAM/local-dris"
        self.call(agent, team_path, status=403)
        self.create("Not a human-owned registration", client=agent, path=team_path, status=403)
        self.create("Admin hosted", client=self.admin, path=team_path)

        self.call(self.admin, PROJECTS, method="POST", headers=ORIGIN,
                  json={"prefix": "LAB", "title": "Private lab", "visibility": "ring1"})
        private_path = PROJECTS + "/LAB/local-dris"
        self.call(self.owner, private_path, status=404)
        self.create("Hidden from another owner", path=private_path, status=404)
        self.call(self.admin, private_path, status=403)
        self.create("Keep Local out of Ring 1", client=self.admin, path=private_path, status=403)

    def test_removed_local_registration_cannot_return_through_setup_or_bearer(self):
        local = self.create("Runner").json["local_dri"]
        identifier = local["id"]
        headers = self.bearer(identifier)
        anonymous = self.app.test_client()
        self.fixture.action(anonymous, "context", headers=headers)
        with closing(open_sqlite(self.fixture.database)) as db, write(db):
            db.execute("INSERT INTO project_dri_removals (project, principal, preview, receipt) VALUES (?, ?, ?, ?)",
                       ("OPS", identifier, "fixture-preview", "{}"))
        self.assertEqual(self.call(self.owner, OPS).json, {"local_dris": []})
        self.assertEqual(self.call(self.owner, REGISTER).json, {"local_dris": []})
        self.create("Runner", status=409)
        self.create("Runner", path=REGISTER, status=409, project="OPS")
        self.call(self.owner, REGISTER + "/" + identifier, method="PUT", headers=ORIGIN,
                  json={"human_questions": "taskboard"}, status=404)
        self.fixture.action(anonymous, "context", headers=headers, status=404)
        replacement = self.create("Replacement").json["local_dri"]
        self.assertNotEqual(replacement["id"], identifier)
        with closing(open_sqlite(self.fixture.database)) as db:
            row = db.execute("SELECT owner, project FROM local_dris WHERE actor = ?", (identifier,)).fetchone()
            self.assertEqual((row["owner"], row["project"]), (self.owner_id, "OPS"))
