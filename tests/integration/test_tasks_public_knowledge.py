"""Replay signed publication and anonymous reads on a disposable shared board."""

from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

import test_tasks_service as fixtures
from tasks_attachments import FilesystemStorage


PUBLIC = "/api/v1/public/knowledge"


class PublicKnowledgeTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        files = Path(directory.name)
        self.storage = FilesystemStorage(files)
        dist = files.parent / (files.name + "-dist")
        dist.mkdir()
        self.addCleanup(dist.rmdir)
        document = dist / "index.html"
        document.write_text('<html><head><base href="./"></head></html>', encoding="utf-8")
        self.addCleanup(document.unlink)
        self.app = self.board.app(
            attachment_storage=self.storage, dist=dist, portal_reader=True,
            project_admin_subject=self.board.provider.people["Sam"]["sub"],
            project_roster={self.board.provider.people["Avery"]["sub"]: "Avery"},
        )
        self.avery, self.avery_id = self.board.login(self.app, "Avery")
        self.blake, _ = self.board.login(self.app, "Blake")
        self.sam, _ = self.board.login(self.app, "Sam")
        self.anonymous = self.app.test_client()

    def create(self, project="T"):
        row = self.board.action(self.avery, "create-knowledge", {
            "project": project, "title": "Private working title", "brief": "Internal draft details.",
        })
        return f"/api/v1/knowledge/{row['id']}/publication"

    def publish(self, path, *, title="Public example", body="Reviewed body.", attachment_ids=(), actor=None, status=200):
        return self.board.call(actor or self.avery, path, method="PUT", status=status, json={
            "title": title, "body": body, "attachment_ids": list(attachment_ids),
        }).json

    def upload(self):
        result = self.board.action(self.avery, "create-task", {
            "project": "T", "title": "Example ticket", "step": "Inspect the fixture.",
        })
        ticket = result["receipt"].split()[0]
        route = f"/api/v1/tasks/{ticket}/attachments"
        response = self.board.call(self.avery, route, method="POST", status=201, data={
            "file": (BytesIO(b"sample\0bytes"), "example.txt", "text/plain"), "upload_id": uuid4().hex,
        })
        self.addCleanup(response.request.input_stream.close)
        return route, response.json["attachment"]["id"]

    def test_public_knowledge_opens_anonymously_and_filters_ring1_before_search(self):
        route = "/api/v1/knowledge"
        public = self.create().split("/")[-2]
        self.board.call(self.sam, "/api/v1/projects", method="POST", json={
            "prefix": "LAB", "title": "Protected sample", "visibility": "ring1", "dri": self.avery_id,
        })
        restricted = self.board.action(self.avery, "create-knowledge", {
            "project": "LAB", "title": "Restricted fixture", "brief": "Restricted content.",
        })["id"]

        view = self.board.call(self.anonymous, route, query_string={"order": "updated"})
        item, = view.json["items"]
        self.assertEqual((item["key"], item["summary"]), (public, "Internal draft details."))
        self.assertEqual(item["sources"], [])
        self.assertNotIn("last_activity", item)
        self.assertNotIn("maintenance_dri", item)
        self.assertNotIn("staged_work", item)
        self.assertEqual(view.headers["Cache-Control"], "private, no-store")
        self.assertEqual(self.board.call(self.anonymous, route, query_string={"q": "Restricted"}).json["items"], [])
        self.board.call(self.anonymous, route, query_string={"scope": "assigned"}, status=401)
        self.board.call(self.anonymous, route, query_string={"source": restricted}, status=401)
        for visitor in (self.anonymous, self.blake):
            self.board.call(visitor, route, query_string={"entry": restricted}, status=404)
            self.board.call(visitor, f"/knowledge/{restricted}", status=404)
        self.board.call(self.anonymous, f"/knowledge/{public}")
        self.board.action(self.avery, "knowledge-place", {"id": restricted, "area": "Protected area", "index": "true"})
        for visitor in (self.anonymous, self.blake):
            self.assertEqual(self.board.call(visitor, route + "/areas").json["areas"], [])
            self.board.call(visitor, route + "/areas", query_string={"project": "LAB"}, status=404)
        directory = self.board.call(self.avery, route + "/areas").json["areas"]
        self.assertEqual([area["index"] for area in directory], [restricted])
        view = self.board.call(self.avery, route, query_string={"entry": restricted}).json
        self.assertEqual([row["key"] for row in view["items"]], [restricted])
        self.assertIn("last_activity", view["items"][0])
        self.board.call(self.anonymous, route, method="POST", status=401, json={
            "project": "T", "title": "Unauthorized", "brief": "Blocked.",
        })

    def test_private_shared_board_preserves_sign_in_for_normal_knowledge(self):
        self.create()
        private_board = self.board.app(portal_reader=False)
        visitor = private_board.test_client()
        self.board.call(visitor, "/api/v1/knowledge", status=401)
        self.board.call(visitor, "/api/v1/knowledge/areas", status=401)
        self.board.call(visitor, "/api/v1/knowledge", query_string={"entry": "T-1"}, status=401)

    def test_anonymous_sources_link_to_current_knowledge_without_workflow_metadata(self):
        entry = self.create().split("/")[-2]
        source = self.create().split("/")[-2]
        event = self.board.action(self.avery, "task-activity", query_string={"id": source})["items"][0]["id"]
        self.board.action(self.avery, "link-reference", {
            "id": entry, "url": f"{fixtures.ORIGIN}{fixtures.BASE}/#event-{event}-log", "label": "Reference entry",
        })
        request = {"entry": entry}
        normal = "/api/v1/knowledge"
        public, = self.board.call(self.anonymous, normal, query_string=request).json["items"]
        self.assertEqual(public["sources"], [{
            "entry": source, "url": f"{fixtures.ORIGIN}{fixtures.BASE}/knowledge/{source}", "label": "Reference entry",
        }])
        signed, = self.board.call(self.avery, normal, query_string=request).json["items"]
        self.assertEqual([item["event_id"] for item in signed["sources"]], [event])

    def test_existing_public_snapshots_preserve_their_distinct_published_content(self):
        route = self.create()
        self.create()
        self.board.call(self.anonymous, route, status=401)
        self.assertEqual(len(self.board.call(self.anonymous, "/api/v1/knowledge").json["items"]), 2)
        self.assertEqual(self.board.call(self.anonymous, PUBLIC).json["items"], [])
        self.publish(route, actor=self.blake, status=403)
        published = self.publish(route)["publication"]
        entry = f"{PUBLIC}/{published['id']}"
        response = self.board.call(self.anonymous, entry)
        self.assertEqual(self.publish(route)["publication"], published)
        public_document = urlsplit(published["url"]).path.removeprefix(fixtures.BASE)
        self.assertIn(f'<base href="{fixtures.BASE}/">'.encode(), self.board.call(self.anonymous, public_document).data)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(set(response.json), {"id", "title", "excerpt", "published_at", "url", "body", "attachments"})
        self.assertEqual(response.json["body"], "Reviewed body.")
        self.assertEqual(self.board.call(self.anonymous, PUBLIC, query_string={"q": "Internal draft"}).json["items"], [])
        self.assertEqual(len(self.board.call(self.anonymous, PUBLIC, query_string={"q": "Reviewed"}).json["items"]), 1)
        ticket = route.split("/")[-2]
        self.board.call(self.avery, f"/api/v1/tasks/{ticket}/details", method="POST", json={
            "reason": "Revise the private draft", "brief": "Changed private draft.",
            "force": True, "force_reason": "Record a private draft revision for the next review.",
        })
        self.assertEqual(self.board.call(self.anonymous, entry).json["body"], "Reviewed body.")
        self.board.call(self.avery, route, method="DELETE")
        self.assertEqual(self.board.call(self.anonymous, entry, status=404).headers["Cache-Control"], "no-store")
        self.assertEqual(self.publish(route, body="New reviewed body.")["publication"]["id"], published["id"])
        with closing(self.board.connect()) as db:
            self.assertEqual(
                [tuple(row) for row in db.execute("""
                    SELECT operation, actor FROM audit_events
                    WHERE record_type = 'knowledge_publication' ORDER BY id
                """)],
                [(operation, self.avery_id) for operation in ("publish", "unpublish", "publish")],
            )

    def test_source_files_are_opt_in_and_prior_grants_cannot_be_reused(self):
        route = self.create()
        source, attachment = self.upload()
        unrelated_source, unrelated_attachment = self.upload()
        params = {"attachment_source": source.split("/")[-2]}
        self.board.call(self.anonymous, route, query_string=params, status=401)
        self.board.call(self.blake, route, query_string=params, status=403)
        self.assertEqual(self.board.call(self.avery, route, query_string=params).json, {
            "attachments": [{"id": attachment, "filename": "example.txt"}],
        })
        published = self.publish(route, attachment_ids=(attachment,))["publication"]
        self.assertEqual(self.board.call(self.avery, route).json["publication"]["attachments"],
                         [{"id": attachment, "filename": "example.txt"}])
        entry = f"{PUBLIC}/{published['id']}"
        files = self.board.call(self.anonymous, entry).json["attachments"]
        self.assertEqual(len(files), 1)
        ticket = route.split("/")[-2]
        normal = self.board.call(self.anonymous, "/api/v1/knowledge", query_string={"entry": ticket}).json
        self.assertEqual(normal["items"][0]["attachments"], files)
        self.assertNotEqual(files[0]["id"], attachment)
        download = urlsplit(files[0]["download_url"]).path.removeprefix(fixtures.BASE)
        response = self.board.call(self.anonymous, download, headers={"Range": "bytes=0-5"}, status=206)
        self.assertEqual(response.data, b"sample")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertTrue(response.headers["Content-Disposition"].startswith("attachment;"))
        self.board.call(self.anonymous, f"{entry}/attachments/{unrelated_attachment}", status=404)
        self.board.call(self.anonymous, f"{unrelated_source}/{unrelated_attachment}/download", status=401)
        self.publish(route)
        normal = self.board.call(self.anonymous, "/api/v1/knowledge", query_string={"entry": ticket}).json
        self.assertEqual(normal["items"][0]["attachments"], [])
        with patch.object(self.storage, "read", side_effect=AssertionError("Revoked file must not be opened")):
            self.board.call(self.anonymous, download, status=404)
        self.publish(route, attachment_ids=(attachment,))
        files = self.board.call(self.anonymous, entry).json["attachments"]
        replacement = urlsplit(files[0]["download_url"]).path.removeprefix(fixtures.BASE)
        self.assertNotEqual(replacement, download)
        self.board.call(self.avery, f"{source}/{attachment}", method="DELETE", status=204)
        self.assertEqual(self.board.call(self.anonymous, entry).json["attachments"], [])
        self.board.call(self.anonymous, replacement, status=404)

    def test_equal_time_pagination_and_ring1_filter(self):
        self.board.call(self.sam, "/api/v1/projects", method="POST", json={
            "prefix": "LAB", "title": "Private fixtures", "visibility": "ring1",
        })
        self.board.call(self.sam, "/api/v1/projects/LAB/ring1", method="PUT",
                        json={"principal": self.avery_id, "allowed": True})
        self.publish(self.create("LAB"), status=404)
        private_source = self.board.action(self.avery, "create-task", {
            "project": "LAB", "title": "Restricted source", "step": "Inspect the fixture.",
        })["receipt"].split()[0]
        self.board.call(self.avery, self.create(), query_string={"attachment_source": private_source}, status=404)
        with patch("tasks_core.timestamp", return_value="2026-01-01T00:00:00+00:00"):
            first, second = [self.publish(self.create())["publication"]["id"] for _ in range(2)]
        page = self.board.call(self.anonymous, PUBLIC, query_string={"limit": 1}).json
        remaining = self.board.call(
            self.anonymous, PUBLIC, query_string={"limit": 1, "before": page["next_cursor"]},
        ).json
        self.assertEqual([page["items"][0]["id"], remaining["items"][0]["id"]], sorted((first, second), reverse=True))
        self.assertIsNone(remaining["next_cursor"])
