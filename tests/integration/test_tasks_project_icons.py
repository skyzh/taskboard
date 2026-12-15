"""Check project icon management and private image visibility on both backends."""

from base64 import b64encode
from contextlib import closing
from io import BytesIO
import json
from urllib.parse import urlsplit

from PIL import Image

import tasks_storage
import test_tasks_service as service


PROJECTS = "/api/v1/projects"


def picture(color, *, size=(360, 180), kind="PNG"):
    output = BytesIO()
    Image.new("RGB", size, color).save(output, format=kind)
    return output.getvalue()


def icon_path(url):
    return urlsplit(url).path.removeprefix(service.BASE)


class ProjectIconTest(service.BackendTestCase):
    def setUp(self):
        fixture = self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.call, self.action = fixture.call, fixture.action
        app = fixture.app(portal_reader=True, project_admin_subject=fixture.provider.people["Sam"]["sub"])
        self.portal = app.test_client()
        self.manager, self.manager_id = fixture.login(app, "Sam")
        self.agent, self.agent_id = fixture.login(app, "Avery")
        self.writer, _ = fixture.login(app, "Blake")
        for project, visibility in (("LAB", "shared"), ("HIDE", "ring1")):
            self.call(self.manager, PROJECTS, method="POST", json={
                "prefix": project, "title": f"Test {project}", "visibility": visibility,
            })
        self.call(self.manager, PROJECTS + "/LAB/owners", method="PUT",
                  json={"principal": self.agent_id, "allowed": True})
        self.icon = picture("blue")

    def upload(self, client, project="LAB", *, contents=None, status=200):
        return self.call(client, f"{PROJECTS}/{project}/icon", method="POST", status=status,
                         headers={"Origin": service.ORIGIN},
                         data={"icon": (BytesIO(self.icon if contents is None else contents), "upload.png")}).json

    def summary(self, client, project="LAB"):
        return self.call(client, f"{PROJECTS}/{project}").json["project"]

    def test_human_and_agent_replace_one_project_icon(self):
        for owner in (self.manager, self.agent):
            summary = self.summary(owner)
            self.assertTrue(summary["can_manage_icon"])
            self.assertNotIn("icon_url", summary)
        first = self.upload(self.manager)
        self.assertEqual(first["project"], "LAB")
        self.assertEqual(self.upload(self.manager), first)
        self.assertTrue(icon_path(first["icon_url"]).startswith(PROJECTS + "/LAB/icon/"))
        for viewer in (self.portal, self.writer):
            row = self.summary(viewer)
            self.assertNotIn("can_manage_icon", row)
            self.assertEqual(row["icon_url"], first["icon_url"])
            self.assertIn(row, self.call(viewer, PROJECTS).json["items"])
        with closing(self.call(self.portal, icon_path(first["icon_url"]))) as response:
            self.assertEqual(response.mimetype, "image/png")
            self.assertEqual(response.headers["Cache-Control"], "private, no-cache")
            with Image.open(BytesIO(response.data)) as image:
                self.assertEqual(image.size, (256, 128))
                self.assertEqual(image.getpixel((0, 0)), (0, 0, 255, 255))
            etag = response.headers["ETag"]

        file = self.board.scratch / "new.jpg"
        file.write_bytes(picture("red", kind="JPEG"))
        code, output, error = self.board.shared_cli(self.agent, "set-project-icon", "lab", str(file))
        self.assertEqual((code, error), (0, ""))
        self.assertIn("LAB · Project icon saved", output)
        code, output, error = self.board.shared_cli(self.agent, "projects", "--json")
        self.assertEqual((code, error), (0, ""))
        saved = {item["prefix"]: item for item in json.loads(output)["items"]}
        self.assertEqual(saved["LAB"], self.summary(self.agent))
        self.assertNotIn("icon_url", saved["T"])
        replacement = saved["LAB"]["icon_url"]
        self.assertNotEqual(replacement, first["icon_url"])
        self.call(self.portal, icon_path(first["icon_url"]), headers={"If-None-Match": etag}, status=404)
        with closing(self.call(self.portal, icon_path(replacement), headers={"If-None-Match": etag})) as response:
            self.assertEqual(response.mimetype, "image/png")
            with Image.open(BytesIO(response.data)) as image:
                self.assertGreater(image.getpixel((0, 0))[0], 240)
        with closing(self.board.connect()) as db, tasks_storage.read(db):
            events = db.execute("""SELECT actor, record_id FROM audit_events
                                   WHERE operation = 'set-project-icon' ORDER BY id""")
            self.assertEqual([tuple(row) for row in events], [(self.manager_id, "LAB"), (self.agent_id, "LAB")])

    def test_read_and_write_respect_project_boundaries_and_archive(self):
        data = {"icon_base64": b64encode(self.icon).decode("ascii")}
        self.upload(self.portal, status=401)
        self.upload(self.writer, status=403)
        self.action(self.writer, "set-project-icon", {"project": "LAB", **data}, status=403)
        self.action(self.agent, "set-project-icon", {"project": "T", **data}, status=403)
        self.assertNotIn("icon_url", self.summary(self.portal))
        self.assertNotIn("icon_url", self.summary(self.portal, "T"))
        private = self.upload(self.manager, "HIDE")
        route = icon_path(private["icon_url"])
        with closing(self.call(self.manager, route)) as response:
            self.assertEqual(response.mimetype, "image/png")
        for viewer in (self.portal, self.agent):
            self.call(viewer, route, status=404)
            self.assertNotIn(private["icon_url"], self.call(viewer, PROJECTS).get_data(as_text=True))
        self.action(self.agent, "set-project-icon", {"project": "HIDE", **data}, status=404)
        self.upload(self.agent, "HIDE", status=404)
        self.call(self.manager, "/api/v1/schedules/maintenance", method="POST", json={
            "project": "LAB", "state": "paused",
        })
        self.call(self.manager, PROJECTS + "/LAB/archive", method="POST", json={})
        self.assertNotIn("can_manage_icon", self.summary(self.manager))
        self.upload(self.manager, status=409)
        self.action(self.agent, "set-project-icon", {"project": "LAB", **data}, status=409)

    def test_invalid_uploads_preserve_saved_image(self):
        first = self.upload(self.manager)
        for contents in (b"not an image", self.icon + bytes(1024 * 1024), picture("red", size=(4097, 1))):
            self.upload(self.manager, contents=contents, status=400)
        for encoded in ("%%", "YWJj", b64encode(self.icon + bytes(90 * 1024)).decode("ascii")):
            self.action(self.agent, "set-project-icon", {"project": "LAB", "icon_base64": encoded}, status=400)
        file = self.board.scratch / "large.png"
        file.write_bytes(self.icon + bytes(90 * 1024))
        actions = []
        code, _, error = self.board.shared_cli(self.agent, "set-project-icon", "LAB", str(file), actions=actions)
        self.assertEqual(code, 1)
        self.assertIn("90 KiB", error)
        self.assertNotIn("set-project-icon", actions)
        file.write_bytes(self.icon)
        code, _, error = self.board.shared_cli(self.agent, "set-project-icon", "LAB", str(file),
                                                unavailable={"set-project-icon"})
        self.assertEqual(code, 1)
        self.assertIn("does not offer this action", error)
        self.assertEqual(self.summary(self.agent)["icon_url"], first["icon_url"])
