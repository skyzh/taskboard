"""Check isolation across preview snapshots and Marketplace installations."""

from contextlib import closing

import tasks_service
import test_tasks_marketplace as market
import test_tasks_service as fixtures
from postgres_fixture import disposable_schema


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
        board.seed_ticket("Later", dri="Avery", step="Read.")
        self.assertEqual(client.get(path + "2").status_code, 404)
        self.assertEqual(client.post(path[:-1], json={"title": "Unexpected", "step": "Read."}).status_code, 403)
        with closing(board.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 2)

    def test_marketplace_separates_servers_and_rechecks_membership(self):
        fixture = market.MarketplaceTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        dsn = disposable_schema(self.postgres_dsn, self.addCleanup) if self.postgres_dsn else None
        if dsn:
            import psycopg
            from psycopg import sql
            from taskboard_server.postgres_features import tenant_schema

            admin = self.enterContext(closing(psycopg.connect(dsn, autocommit=True)))
            parent = admin.execute("SELECT current_schema()").fetchone()[0]
            for server in (market.SERVER_A, market.SERVER_B):
                schema = sql.Identifier(tenant_schema(parent, server))
                self.addCleanup(admin.execute, sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(schema))
        app = fixture.make_app(postgres_dsn=dsn)
        a, b = app.test_client(), app.test_client()
        self.assertEqual(fixture.task(a).status_code, 401)
        for client, name in ((a, "a"), (b, "b")):
            self.assertEqual(fixture.agent(client, "agent-" + name).status_code, 200)
            self.assertEqual(fixture.task(client).status_code, 404)
            self.assertEqual(fixture.add(client, name).status_code, 200)
        self.assertEqual(fixture.task(a, query_string={"server_id": market.SERVER_B}).json["task"]["title"], "a")
        self.assertEqual(fixture.task(b).json["task"]["title"], "b")
        restarted = fixture.make_app(postgres_dsn=dsn).test_client()
        self.assertEqual(fixture.agent(restarted, "agent-b").status_code, 200)
        self.assertEqual(fixture.task(restarted).json["task"]["title"], "b")
        fixture.provider.installed.remove(market.SERVER_A)
        self.assertEqual(fixture.task(a).status_code, 401)
        self.assertEqual(fixture.add(a, "Revoked").status_code, 401)
        if dsn:
            tenant = sql.Identifier(tenant_schema(parent, market.SERVER_B))
            admin.execute(sql.SQL("DELETE FROM {}.board_settings WHERE key = 'marketplace_server_id'").format(tenant))
            self.assertEqual(fixture.task(b).status_code, 503)
            self.assertEqual(fixture.agent(fixture.make_app(postgres_dsn=dsn).test_client(), "agent-b").status_code, 503)
            self.assertIsNone(admin.execute("SELECT to_regclass('tasks')").fetchone()[0])
