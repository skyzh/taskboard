"""Visible Activity paging when historical imports change the sort order."""

from argparse import Namespace
from contextlib import closing
import sqlite3
import unittest

import tasks_core as ledger
import tasks_projects as projects
from tasks_queries import BoardQueries
from tasks_ring1 import mark_private
from tasks_storage import write
import test_tasks_service as fixtures


class ActivityWindowTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()
        app = self.board.app(portal_reader=True)
        self.public = app.test_client()
        self.owner, self.actor = self.board.login(app, "Avery")
        with closing(self.board.connect()) as db, write(db):
            projects.register(db, "LAB", "Private example", self.actor)
            mark_private(db, "LAB", [self.actor])
            for project in ("T", "LAB"):
                ledger.create_task_record(
                    db, Namespace(title="Example work", dri=self.actor, brief="", project=project,
                                  by=self.actor, step="Check it."), [], state="in_progress", at="2024-01-01T00:00:00Z",
                )

    def backfill(self):
        return self.board.action(self.owner, "backfill-activity", {
            "id": "T-1", "kind": "checkpoint", "note": "Earlier fact.", "occurred_at": "2025-01-01T12:00:00.250Z",
            "source_url": "https://example.test/old", "request_key": "fixture:old",
        })["event_id"]

    def test_visible_pages_cross_exclusions_and_cursor_ties(self):
        with closing(self.board.connect()) as db, write(db):
            def log(at, task=1, context=None):
                return ledger.record(db, task, "log", self.actor, "in_progress", "Update.", None, [], context, at=at)

            older = [log(f"2025-01-01T11:59:{second:02}Z") for second in range(40)]
            tie = log("2025-01-01T12:00:00.25+00:00")
            whole = log("2025-01-01T12:00:00Z")
            latest = log("2025-01-01T12:00:00.250001Z")
            audit = {"audit": {"action": "checklist-add"}}
            for second in range(45):
                log(f"2025-01-01T12:01:{second:02}Z", context=audit)
            private = log("2025-01-01T12:02:00Z", task=2)
        imported = self.backfill()

        def page(client=self.public, **args):
            if "project" not in args:
                args["scope"] = "all"
            return self.board.call(client, "/api/v1/activity", query_string={
                "limit": 2, "remaining_count": "true", **args,
            }).json

        def ids(result):
            return [item["id"] for item in result["items"]]

        first = page()
        self.assertEqual(ids(first), [latest, imported])
        self.assertEqual(first["remaining_count"], 10)
        self.assertEqual(first["next_cursor"], imported)
        second = page(before=imported)
        self.assertEqual(ids(second), [tie, whole])
        self.assertEqual(ids(page(before=whole)), older[-1:-3:-1])
        self.assertEqual(ids(page(before=private)), [])
        self.assertEqual(ids(page(before=older[1])), [older[0]])
        self.assertIsNone(page(before=older[1])["next_cursor"])
        self.assertEqual(ids(page(self.owner)), [private, latest])
        self.assertEqual(ids(page(self.owner, project="T")), ids(first))
        self.assertEqual(ids(page(actor=self.actor)), [latest, imported])
        self.assertEqual(ids(page(detail="all", before=imported)), [tie, whole])

    def test_newest_page_limits_audit_context_checks(self):
        with closing(self.board.connect()) as db, write(db):
            for _ in range(400):
                last = ledger.record(db, 1, "log", self.actor, "in_progress", "Update.", None, [],
                                     at="2025-01-02T00:00:00Z")
        for backfilled in (False, True):
            if backfilled:
                self.backfill()
            with closing(self.board.connect()) as db:
                checks = []
                if isinstance(db, sqlite3.Connection):
                    native = sqlite3.connect(":memory:")
                    self.addCleanup(native.close)

                    def extract(value, path):
                        if path == "$.audit.action":
                            checks.append(path)
                        return native.execute("SELECT json_extract(?, ?)", (value, path)).fetchone()[0]

                    db.create_function("json_extract", 2, extract, deterministic=True)
                result = BoardQueries(db, "https://example.test", public_reader=True).events(limit=5)
                self.assertEqual([row["id"] for row in result["items"]], list(range(last, last - 5, -1)))
                if isinstance(db, sqlite3.Connection):
                    self.assertGreater(len(checks), 0)
                    self.assertLess(len(checks), 50)
