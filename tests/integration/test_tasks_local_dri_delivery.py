"""Exercise the optional read-only Local DRI delivery inventory."""

from contextlib import closing
from uuid import uuid4

from tasks_projects import register
from tasks_ring1 import mark_private
from tasks_storage import write
import test_tasks_service as service


ACTION = "local-dri-delivery"
MANIFEST = "/.well-known/raft-agent-manifest.json"
REGISTER = "/api/v1/personal-agents/local-dris"
CONNECTIONS = "/api/v1/personal-agents/connections"
ORIGIN = {"Origin": service.ORIGIN}


class LocalDRIDeliveryTest(service.BackendTestCase):
    def setUp(self):
        self.fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

    def assert_inventory_disabled(self, app, actor, project="T"):
        actions = self.fixture.call(app.test_client(), MANIFEST).json["actions"]
        self.assertNotIn(ACTION, {entry["name"] for entry in actions})
        self.fixture.action(actor, ACTION, query_string={"project": project}, status=404)

    def test_inventory_and_manifest_are_disabled_by_default(self):
        app = self.fixture.app(portal_reader=True)
        sam, _ = self.fixture.login(app, "Sam")
        self.assert_inventory_disabled(app, sam)

    def test_signed_inventory_pages_across_owners_without_selecting_a_local_identity(self):
        fixture = self.fixture
        original = fixture.app(portal_reader=True)
        original_sam, original_sam_id = fixture.login(original, "Sam")
        self.assert_inventory_disabled(original, original_sam)
        fixture.provider = service.FixtureRaft()
        app = fixture.app(portal_reader=True, local_dri_delivery_reads=True, api_usage=True)
        manager, manager_id = fixture.login(app, "Avery")
        sam, sam_id = fixture.login(app, "Sam")
        self.assertEqual(sam_id, original_sam_id)
        quinn, _ = fixture.login(app, "Quinn")
        client = app.test_client()
        with closing(fixture.connect()) as db, write(db):
            register(db, "OPS", "Example operations", manager_id)
            register(db, "LAB", "Restricted fixture project", sam_id)
            mark_private(db, "LAB", [sam_id])

        def local(owner, name, project="OPS"):
            entry = fixture.call(owner, REGISTER, method="POST", headers=ORIGIN,
                                 json={"name": name, "project": project}).json["local_dri"]
            return {field: entry[field] for field in ("id", "name")}

        def connection(owner):
            reply = fixture.call(owner, CONNECTIONS, method="POST", headers=ORIGIN, json={"session": "Fixture"})
            return {**ORIGIN, "Authorization": "Bearer " + reply.json["token"]}

        def inventory(actor=sam, *, headers=None, status=200, **query):
            return fixture.action(actor, ACTION, query_string={"project": "OPS", **query},
                                  headers=headers or {}, status=status)

        sam_dri = local(sam, "Fixture DRI")
        quinn_dri = local(quinn, "Fixture DRI")
        removed = local(sam, "Removed fixture")
        outside = local(sam, "Another project fixture", "T")
        with closing(fixture.connect()) as db, write(db):
            db.execute("INSERT INTO project_dri_removals (project, principal, preview, receipt) VALUES (?, ?, ?, ?)",
                       ("OPS", removed["id"], "{}", "{}"))

        sam_cli = connection(sam)
        quinn_cli = connection(quinn)
        sam_as_local = {**sam_cli, "X-Taskboard-Local-DRI": sam_dri["id"]}
        quinn_as_sam = {**quinn_cli, "X-Taskboard-Local-DRI": sam_dri["id"]}

        def task(title, owner=sam_dri["id"], project="OPS"):
            return fixture.seed_ticket(title, dri=owner, project=project, step="Check the fixture.")

        early = task("Older Ready task")
        later = task("Newer Ready task")
        running = task("Already In progress")
        goal = task("Ready Goal")
        task("Other recipient's work", quinn_dri["id"])
        task("Team DRI's work", manager_id)
        task("Local DRI work in another project", sam_dri["id"], "T")
        fixture.action(client, "set-priority", {"id": early, "priority": "high"}, headers=sam_as_local)
        fixture.action(client, "advance-task", {"id": running, "transition": "start", "note": "Check the fixture."},
                       headers=sam_as_local)
        fixture.action(client, "change-ticket-goal", {"ticket": goal, "change": "enable"}, headers=sam_as_local)
        old_event, new_event = (fixture.task_event(manager, ticket) for ticket in (early, later))

        actions = fixture.call(client, MANIFEST).json["actions"]
        manifest, = [entry for entry in actions if entry["name"] == ACTION]
        self.assertEqual(manifest["endpoint"], {"method": "GET", "path": service.BASE + "/api/v1/raft/" + ACTION})

        def saved_counts():
            with closing(fixture.connect()) as db:
                tables = ("tasks", "events", "audit_events", "local_dris", "local_dri_watchers", "notification_log")
                return {**{table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in tables},
                        "usage_calls": db.execute("SELECT SUM(calls) FROM agent_api_usage").fetchone()[0]}

        revision = fixture.call(manager, "/api/v1/revision").json
        counts = saved_counts()
        self.assertGreater(counts["usage_calls"], 0)
        updated_name = "New metadata from the fixture provider"
        fixture.provider.people["Avery"]["name"] = updated_name

        roster = inventory()
        expected = sorted([sam_dri, quinn_dri], key=lambda entry: entry["id"])
        self.assertEqual(roster, {"project": "OPS", "items": expected, "next_cursor": None})
        first_dri = inventory(quinn, limit=1)
        self.assertEqual(first_dri["items"], expected[:1])
        self.assertTrue(first_dri["next_cursor"])
        self.assertEqual(inventory(quinn, limit=1, before=first_dri["next_cursor"])["items"], expected[1:])
        self.assertEqual(inventory(manager), roster)
        self.assertEqual(inventory(client, headers=quinn_cli), roster)
        inventory(quinn, project="LAB", status=404)
        self.assertEqual(inventory(sam, project="LAB"), {"project": "LAB", "items": [], "next_cursor": None})
        inventory(client, status=401)
        inventory(client, headers=sam_as_local, status=403)
        for invalid in (removed["id"], outside["id"], manager_id):
            inventory(dri=invalid, status=404)

        first = inventory(client, headers=quinn_cli, dri=sam_dri["id"], limit=1)
        self.assertEqual((first["project"], first["dri"]), ("OPS", sam_dri))
        self.assertTrue(first["next_cursor"])
        second = inventory(quinn, dri=sam_dri["id"], limit=1, before=first["next_cursor"])
        self.assertIsNone(second["next_cursor"])
        projected = [tuple(row[field] for field in ("kind", "ticket", "source_event_id", "at", "title"))
                     for row in first["items"] + second["items"]]
        self.assertEqual(projected, [
            ("ready", early, old_event["event"], old_event["at"], "Older Ready task"),
            ("ready", later, new_event["event"], new_event["at"], "Newer Ready task"),
        ])
        self.assertEqual(saved_counts(), counts)
        with closing(fixture.connect()) as db:
            self.assertEqual(db.execute("SELECT name FROM board_principals WHERE ledger_key = ?", (manager_id,)
                                        ).fetchone()["name"], "Avery")
        fixture.provider.people["Avery"]["name"] = "Avery"
        self.assertEqual(fixture.call(manager, "/api/v1/revision").json, revision)

        payload = {"id": early, "transition": "start", "note": "Read the sample."}
        fixture.action(client, "advance-task", payload, headers=quinn_as_sam, status=404)
        fixture.action(client, "advance-task", payload, headers=sam_as_local)
        self.assertEqual([row["ticket"] for row in inventory(dri=sam_dri["id"])["items"]], [later])

        source = task("Peer request source", manager_id)
        fixture.action(manager, "advance-task", {"id": source, "transition": "start", "note": "Check the fixture."})
        fixture.action(client, "local-dri-watcher", {
            "watcher": str(uuid4()), "state": "active", "requester": manager_id,
        }, headers=sam_as_local)
        receipt = fixture.action(manager, "peer-ask", {
            "id": source, "transition": "create", "recipient": sam_dri["id"], "note": "Check the fixture.",
        })["receipt"]
        asked = receipt.split()[0]
        candidate, = [row for row in inventory(quinn, dri=sam_dri["id"])["items"] if row["ticket"] == asked]
        self.assertEqual((candidate["requester"], candidate["source_ticket"]), (manager_id, source))

        fixture.provider = service.FixtureRaft()
        disabled = fixture.app(portal_reader=True, local_dri_delivery_reads=False)
        restored, restored_id = fixture.login(disabled, "Sam")
        self.assertEqual(restored_id, sam_id)
        self.assert_inventory_disabled(disabled, restored, "OPS")
        own = fixture.call(restored, REGISTER).json["local_dris"]
        self.assertIn(sam_dri["id"], {entry["id"] for entry in own})
        context = fixture.action(disabled.test_client(), "context", headers={
            **connection(restored), "X-Taskboard-Local-DRI": sam_dri["id"],
        })
        self.assertEqual(context["actor"]["id"], sam_dri["id"])
