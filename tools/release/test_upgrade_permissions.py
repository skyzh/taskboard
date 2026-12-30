"""Required merge-preview coverage for permissions across the 0024 upgrade."""

from contextlib import closing

import test_app_upgrade
import test_tasks_service as fixture
from taskboard_server import migrate
from tasks_ring1 import mark_private, visible
from tasks_storage import write


class PermissionUpgradeTest(fixture.BackendTestCase):
    def test_private_ticket_access_survives_upgrade(self):
        seed = test_app_upgrade.ApplicationUpgradeTest()
        seed.postgres_dsn = self.postgres_dsn
        self.addCleanup(seed.doCleanups)
        seed.setUp()
        board = seed.board
        app = seed.app()
        _, member = board.login(app, "Avery")
        _, outsider = board.login(app, "Blake")
        ticket = board.seed_ticket("Keep", project="T", dri=member, step="Review")
        seed.source(migrate.REQUEST_TAGS, seed_ticket=False)
        with closing(board.connect()) as db, write(db):
            mark_private(db, "T", [member])
            self.assertTrue(visible(db, "T", member))
            self.assertFalse(visible(db, "T", outsider))

        self.assertEqual(seed.upgrade(migrate.REQUEST_TAGS)["applied_revision"], seed.head)
        upgraded = seed.app(schema_startup="validate-only")
        for name, principal, status in (("Avery", member, 200), ("Blake", outsider, 404)):
            with self.subTest(name=name):
                client, actor = board.login(upgraded, name)
                self.assertEqual(actor, principal)
                response = board.call(client, "/api/v1/raft/task", query_string={"id": ticket}, status=status)
                if status == 200:
                    self.assertEqual(response.json["task"]["title"], "Keep")
                else:
                    self.assertNotIn(b"Keep", response.data)
