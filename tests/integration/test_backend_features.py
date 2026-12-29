"""Check isolation across preview snapshots and Marketplace installations."""

from contextlib import closing

import tasks_service
import test_tasks_marketplace as market
import test_tasks_service as fixtures


class BackendFeaturesTest(fixtures.BackendTestCase):
    def test_private_preview_stays_at_one_revision(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)
        board.app()
        board.seed_ticket("Before", dri="Avery", step="Read.")
        app = tasks_service.create_app(None if self.postgres_dsn else board.database,
                                       postgres_dsn=board.postgres_dsn, public_url="http://127.0.0.1",
                                       local_readonly=True)
        self.addCleanup(app.extensions["local_preview"].cleanup)
        client = app.test_client()
        path = "/api/v1/tasks/"
        self.assertEqual(client.get(path + "1").json["task"]["title"], "Before")
        self.assertEqual(client.get("/api/v1/notifications/inbox").status_code, 403)
        board.seed_ticket("Later", dri="Avery", step="Read.")
        self.assertEqual(client.get(path + "2").status_code, 404)
        self.assertEqual(client.post(path[:-1], json={"title": "Unexpected", "step": "Read."}).status_code, 403)
        with closing(board.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 2)

    def test_marketplace_separates_servers_and_rechecks_membership(self):
        fixture = market.MarketplaceTest()
        fixture.postgres_dsn = self.postgres_dsn
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        app = fixture.app
        a, b = app.test_client(), app.test_client()
        self.assertEqual(fixture.task(a).status_code, 401)
        for client, name in ((a, "a"), (b, "b")):
            self.assertEqual(fixture.agent(client, "agent-" + name).status_code, 200)
            self.assertEqual(fixture.task(client).status_code, 404)
            self.assertEqual(fixture.add(client, name).status_code, 200)
        self.assertEqual(fixture.task(a, query_string={"server_id": market.SERVER_B}).json["task"]["title"], "a")
        self.assertEqual(fixture.task(b).json["task"]["title"], "b")
        restarted = fixture.make_app().test_client()
        self.assertEqual(fixture.agent(restarted, "agent-b").status_code, 200)
        self.assertEqual(fixture.task(restarted).json["task"]["title"], "b")
        fixture.provider.installed.remove(market.SERVER_A)
        self.assertEqual(fixture.task(a).status_code, 401)
        self.assertEqual(fixture.add(a, "Revoked").status_code, 401)
        if fixture.dsn:
            with closing(fixture.tenant(market.SERVER_B)) as db:
                db.execute("DELETE FROM board_settings WHERE key = 'marketplace_server_id'")
            self.assertEqual(fixture.task(b).status_code, 503)
            self.assertEqual(fixture.agent(fixture.make_app().test_client(), "agent-b").status_code, 503)
            self.assertIsNone(fixture.admin.execute("SELECT to_regclass('tasks')").fetchone()[0])
