"""Summary must choose the same worker Activity as the individual pending report reader."""

from contextlib import closing
from types import SimpleNamespace

import tasks_activity_deletions as deletions
import tasks_core as ledger
import tasks_storage as storage
import test_tasks_service as fixtures
import workers


class SummaryReceiptsTest(fixtures.BackendTestCase):
    def test_exact_and_legacy_receipts_stay_current_after_deletion(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        app = board.app(portal_reader=True)
        signed, owner = board.login(app, "Avery")
        _, worker = board.login(app, "Blake")
        portal = app.test_client()
        now = ledger.timestamp()

        with closing(board.connect()) as db, storage.write(db):
            args = SimpleNamespace(project="T", title="Review sample", dri=owner, by=owner, brief="", step="Check.")
            ticket = ledger.create_task_record(db, args, [], state="in_progress")

            def run(label):
                number = storage.insert_id(db, """
                    INSERT INTO worker_runs (task_id, worker, role, brief, effort, status, result, report,
                                             assigned_at, started_at, reported_at)
                    VALUES (?, ?, 'review', 'Check.', 'high', 'reported', 'completed', ?, ?, ?, ?)
                """, (ticket, worker, label, now, now, now))
                return workers.get_run(db, number)

            def log(row, label, *, legacy=False, actor=worker, backfill=False):
                context = {} if legacy else {"worker_report_id": row["id"]}
                note = workers.report_note(row) if legacy else "Updated wording."
                event = ledger.record(db, ticket, "log", actor, "in_progress", note, None,
                                      [(label, f"https://example.test/{label}")], context, at=now)
                if backfill:
                    db.execute("UPDATE events SET backfill = TRUE, occurred_at = ? WHERE id = ?", (now, event))
                return event

            exact, legacy, missing = run("Exact"), run("Legacy"), run("Unmatched")
            log(exact, "older")
            first = log(exact, "exact")
            log(exact, "fallback", legacy=True)
            log(exact, "other-worker", actor=owner)
            log(exact, "imported", backfill=True)
            log(legacy, "previous", legacy=True)
            second = log(legacy, "legacy", legacy=True)
            log(legacy, "imported-legacy", legacy=True, backfill=True)
            log(missing, "wrong-worker", actor=owner)

        for deleted in (False, True):
            if deleted:
                with closing(board.connect()) as db, storage.write(db):
                    for event in (first, second):
                        deletions.delete(db, event, worker, now)
            for reader in (portal, signed):
                individual = board.call(reader, "/api/v1/reports/pending", query_string={
                    "owner": owner, "project": "T", "view": "active",
                }).json["items"]
                for scope in ({"project": "T"}, {"scope": "all"}):
                    with self.subTest(deleted=deleted, signed=reader is signed, scope=scope):
                        page = board.call(reader, "/api/v1/reports", query_string={
                            **scope, "view": "active", "summary": "true",
                        }).json
                        items = next(row["pending_reports"] for row in page["items"] if row["owner"] == owner)
                        self.assertEqual(items, individual)
                        self.assertEqual([item["event_id"] for item in items], [None, second, first])
                        self.assertEqual((items[0]["report"], items[0]["links"]), ("Unmatched", []))
                        for item, label in zip(items[1:], ("legacy", "exact"), strict=True):
                            links = [{"label": label, "url": f"https://example.test/{label}", "unavailable": False}]
                            self.assertEqual(item["links"], [] if deleted else links)
                            self.assertEqual(item["report"], None if deleted else label.capitalize())
