"""Ticket list text search crosses sparse batches on both ledgers."""

from contextlib import closing
from unittest.mock import patch

import test_tasks_service as fixture
from tasks_queries import BoardQueries
import tasks_storage as storage


class TicketListSearchTest(fixture.BackendTestCase):
    def test_sparse_list_pages(self):
        board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)
        app = board.app(portal_reader=True, project_admin_subject=board.provider.people["Sam"]["sub"])
        _, owner = board.login(app, "Avery")
        admin, _ = board.login(app, "Sam")
        board.call(admin, "/api/v1/projects", method="POST", json={
            "prefix": "LAB", "title": "Private project", "visibility": "ring1",
        })
        with closing(board.connect()) as db:
            with storage.write(db):
                for number in range(1, 352):
                    title = "Needle" if number in (1, 21, 201) else "Other"
                    db.execute("""INSERT INTO tasks (id, title, dri, brief, project_prefix, project_number)
                                  VALUES (?, ?, ?, '', 'T', ?)""", (number, title, owner, number))
                    db.execute("""INSERT INTO events (task_id, action, actor, at, state, note, links, context)
                                  VALUES (?, 'add', ?, '2026-01-01T00:00:00Z', 'ready', 'Read', '[]', '{}')""",
                               (number, owner))
                db.execute("UPDATE tasks SET project_prefix = 'LAB', title = 'Needle' WHERE id = 351")
            query = BoardQueries(db, fixture.ORIGIN + fixture.BASE, principal=owner)
            with patch.object(storage, "search_cursor", wraps=storage.search_cursor) as cursor:
                first = query.tasks(search="needle", limit=1)
                self.assertEqual([item["id"] for item in first["items"]], [201])
                self.assertEqual(cursor.call_count, int(bool(self.postgres_dsn)))
            rest = query.tasks(search="needle", limit=2, before=int(first["next_cursor"]))
            self.assertEqual([item["id"] for item in rest["items"]], [21, 1])
            self.assertIsNone(rest["next_cursor"])
            self.assertFalse(query.tasks(search="needle", dri="Other")["items"])
            self.assertEqual([item["id"] for item in query.tasks(search="needle", priority_order=True)["items"]],
                             [1, 21, 201])
            if self.postgres_dsn:
                with storage.read(db):
                    with patch("tasks_queries.activity_deletions.deleted_ids", side_effect=ValueError("stop")):
                        with self.assertRaisesRegex(ValueError, "stop"):
                            query.tasks(search="needle")
                    self.assertIsNone(db.execute("SELECT name FROM pg_cursors WHERE name = 'taskboard_search'").fetchone())
