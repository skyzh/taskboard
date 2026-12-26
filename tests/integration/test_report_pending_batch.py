"""Pending report selection stays batched while each owner gets an independent page."""

from contextlib import closing
import sqlite3
from types import SimpleNamespace
from unittest.mock import patch

import tasks_activity_deletions as deletions
import tasks_core as ledger
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage as storage
import workers
import test_tasks_service as fixtures


class ReportPendingBatchTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()
        app = self.board.app(portal_reader=True)
        self.portal = app.test_client()
        self.signed, first = self.board.login(app, "Avery")
        _, second = self.board.login(app, "Blake")
        self.owners = (first, second)

    def trace(self, statements):
        if self.postgres_dsn:
            execute = storage.Postgres.execute

            def capture(db, statement, parameters=()):
                statements.append(statement)
                return execute(db, statement, parameters)

            return patch.object(storage.Postgres, "execute", capture)
        connect = sqlite3.connect

        def traced_connection(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.set_trace_callback(statements.append)
            return db

        return patch.object(sqlite3, "connect", traced_connection)

    def test_active_summary_batches_pending_selection_and_pages_each_owner(self):
        expected = {owner: [] for owner in self.owners}
        deleted = {}
        with closing(self.board.connect()) as db, storage.write(db):
            projects.register(db, "OPS", "Operations", self.owners[0])
            projects.register(db, "LAB", "Private", self.owners[1])
            ring1.mark_private(db, "LAB", [self.owners[1]])
            for index, owner in enumerate(self.owners):
                worker = self.owners[1 - index]
                for project, count in (("T", 12 + index), ("OPS", 1), ("LAB", 1)):
                    args = SimpleNamespace(project=project, title=f"{project} review", step="Verify reports.",
                                           brief="", by=owner, dri=owner)
                    ticket = ledger.create_task_record(db, args, [], state="in_progress")
                    for number in range(count):
                        assignment = SimpleNamespace(command="delegate", id=ticket, by=owner, worker=worker,
                                                     role="review", effort="high", brief="Verify the sample.")
                        ledger.change_worker_run(db, assignment, [])
                        run = assignment.run
                        ledger.change_worker_run(db, SimpleNamespace(
                            command="worker-start", run=run, by=worker, handle=f"review-{run}",
                        ), [])
                        ledger.change_worker_run(db, SimpleNamespace(
                            command="worker-report", run=run, by=worker, result="completed", note=f"{project} run {run}",
                        ), [("Evidence", f"https://example.test/review/{run}")])
                        if project == "T" and number == count - 1:
                            ledger.change_worker_run(db, SimpleNamespace(
                                command="worker-collect", run=run, by=owner, note="Verified.",
                            ), [])
                            continue
                        if project == "T" and number == count - 2:
                            event = workers.report_activity(workers.get_run(db, run), db.execute(
                                "SELECT * FROM events WHERE task_id = ? AND action = 'log' ORDER BY id DESC", (ticket,),
                            ))
                            deletions.delete(db, event["id"], worker, ledger.timestamp())
                            deleted[run] = event["id"]
                        if project != "LAB":
                            expected[owner].append((project, run))

        for reader in (self.portal, self.signed):
            for scope in ({"project": "T"}, {"scope": "all"}):
                for limit in (1, 2):
                    with self.subTest(public=reader is self.portal, scope=scope, limit=limit):
                        statements = []
                        with self.trace(statements):
                            page = self.board.call(reader, "/api/v1/reports", query_string={
                                **scope, "view": "active", "summary": "true", "limit": limit,
                            }).json
                        # Count only pending page selection. Rendering Activity uses separate reads.
                        selections = [sql for sql in statements if "worker_runs.status = 'reported'" in sql
                                      and "worker_runs.id <" in sql]
                        self.assertEqual(len(selections), 1)
                        self.assertEqual(len(page["items"]), limit)
                        self.assertNotIn("LAB review", str(page))
                        for row in page["items"]:
                            owner = row["owner"]
                            ids = [run for project, run in reversed(expected[owner])
                                   if project == "T" or "scope" in scope]
                            self.assertEqual(row["report_count"], len(ids))
                            self.assertEqual([item["run_id"] for item in row["pending_reports"]], ids[:10])
                            self.assertEqual(row["pending_reports_before"], ids[9])
                            tail = self.board.call(reader, "/api/v1/reports/pending", query_string={
                                **scope, "owner": owner, "before": row["pending_reports_before"],
                            }).json
                            self.assertEqual([item["run_id"] for item in tail["items"]], ids[10:])
                            self.assertIsNone(tail["next_cursor"])
                            for item in row["pending_reports"]:
                                run = item["run_id"]
                                if run in deleted:
                                    self.assertEqual(item["event_id"], deleted[run])
                                    self.assertIsNone(item["report"])
                                    self.assertEqual(item["links"], [])
                                else:
                                    self.assertEqual(item["links"][0]["url"], f"https://example.test/review/{run}")
