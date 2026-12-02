"""Replay the in-process provider contract with disposable board stores."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import unittest

import test_tasks_service as fixtures
from tasks_extensions import EVENTS, STAMP_REVIEWS, configuration
from tasks_github import GitHubReader, _source
from tasks_projects import register
from tasks_provider_collection import Binding, CollectionError, Observation, Page, ProviderCollection
from tasks_ring1 import mark_private
from tasks_storage import open_sqlite, write
from watches import find_source


CONFIGURATION = configuration('''{
    "T": {"github-events": {"repository": "example/board"}, "stamp-reviews": "example/board"},
    "LAB": {"github-events": {"repository": "example/board"}}
}''')
PULL = "https://github.com/example/board/pull/4"
REVISION = "a" * 40
FINISHED = "2030-02-15T09:59:00Z"
AT = datetime(2030, 2, 15, 10, tzinfo=timezone.utc)


def replay_collection(test, fixture, app, open_board):
    manager, manager_id = fixture.login(app, "Avery")
    other_manager, other_id = fixture.login(app, "Blake")
    with open_board() as db, write(db):
        register(db, "T", "Main project", manager_id)
        register(db, "OTHER", "Other project", other_id)
        register(db, "LAB", "Restricted project", other_id)
        mark_private(db, "LAB", [other_id])
    ticket = fixture.action(manager, "create-task", {"title": "Inspect sample", "step": "Check it."})
    other_ticket = fixture.action(other_manager, "create-task", {
        "project": "OTHER", "title": "Inspect other sample", "step": "Check it.",
    })
    fixture.action(manager, "link-github", {"id": ticket["receipt"].split()[0], "github_url": PULL})
    fixture.action(other_manager, "link-github", {"id": other_ticket["receipt"].split()[0], "github_url": PULL})
    with open_board() as db:
        source_id = find_source(db, "github", "example/board#4")["id"]
        task_id = db.execute("SELECT id FROM tasks WHERE project_prefix = 'T'").fetchone()["id"]
        other_task_id = db.execute("SELECT id FROM tasks WHERE project_prefix = 'OTHER'").fetchone()["id"]

    now = AT

    def clock():
        return now

    alpha = Binding("T", "alpha-fixture", STAMP_REVIEWS, "Fictional Alpha")
    beta = Binding("T", "beta-fixture", EVENTS, "Fictional Beta")
    calls = []

    def transport(request):
        calls.append(request.full_url)
        return 200, {}, {"total_count": 1, "check_runs": [{
            "id": 17, "head_sha": REVISION, "name": "Portable checks", "status": "completed",
            "conclusion": "success", "completed_at": FINISHED, "app": {"slug": "github-actions"},
            "html_url": "https://github.com/example/board/actions/runs/9/job/17",
        }]}

    reader = GitHubReader(transport=transport)
    attempts = []

    with open_board() as db:
        first = ProviderCollection(db, alpha, clock=clock)
        second = ProviderCollection(db, beta, clock=clock)

        def timeout(attempt):
            test.assertFalse(db.in_transaction)
            test.assertEqual(attempt.deadline, AT + timedelta(seconds=5))
            raise TimeoutError("fixture provider unavailable")

        def collect_github(attempt):
            test.assertFalse(db.in_transaction)
            test.assertEqual(attempt.max_events, 100)
            attempts.append(attempt.cursor)
            jobs, warning = reader.completed_ci_jobs(_source(PULL), {"head": {"sha": REVISION}})
            test.assertIsNone(warning)
            event_key, evidence = jobs[0]
            # Provider metadata can contain the name of a ledger field. It cannot
            # override that field on the accepted event.
            metadata = {**evidence["context"], "at": evidence["at"], "extension": STAMP_REVIEWS}
            return Page((Observation(task_id, source_id, event_key, evidence["note"],
                                     tuple(evidence["links"]), metadata),), "beta/next")

        first.prepare("first")
        with test.assertRaisesRegex(CollectionError, "Inspect the attempt"):
            first.collect("first", timeout)
        test.assertEqual((first.inspect("first").state, first.inspect("first").failure), ("failed", "timeout"))
        with test.assertRaisesRegex(CollectionError, "operation is failed"):
            first.collect("first", timeout)

        second.prepare("first")
        batch = second.collect("first", collect_github)

        def lost_response():
            second.commit(batch)
            raise TimeoutError("fixture lost the committed response")

        with test.assertRaisesRegex(TimeoutError, "lost the committed response"):
            lost_response()

    with open_board() as db:
        first = ProviderCollection(db, alpha, clock=clock)
        second = ProviderCollection(db, beta, clock=clock)
        before = db.total_changes
        receipt = second.inspect("first")
        test.assertEqual(db.total_changes, before)
        test.assertEqual((receipt.state, receipt.accepted_events, receipt.next_cursor, receipt.committed_at),
                         ("committed", 1, "beta/next", "2030-02-15T10:00:00Z"))
        test.assertEqual(second.prepare("first"), receipt)
        test.assertEqual((len(calls), attempts), (1, [None]))
        with test.assertRaisesRegex(CollectionError, "operation is committed"):
            second.commit(batch)
        test.assertEqual(len(calls), 1)

        # The same upstream id may occur in two trusted provider namespaces.
        upstream_id = batch.page.observations[0].event_id
        bare = Observation(task_id, source_id, upstream_id, "Accepted without provider metadata.")
        retry = first.prepare("retry")
        test.assertEqual((retry.cursor, retry.revision), (None, 0))
        alpha_batch = first.collect("retry", lambda attempt: Page((bare, bare), "alpha/next"))
        test.assertEqual(first.commit(alpha_batch).accepted_events, 1)
        cursor = second.prepare("next")
        test.assertEqual((cursor.cursor, cursor.revision), ("beta/next", 1))
        next_batch = second.collect("next", collect_github)
        test.assertEqual(second.commit(next_batch).accepted_events, 0)
        test.assertEqual((len(calls), attempts), (2, [None, "beta/next"]))

        first.prepare("wrong-project")
        mixed = first.collect("wrong-project", lambda attempt: Page((
            Observation(task_id, source_id, "rolled-back", "Should roll back."),
            Observation(other_task_id, source_id, "other-scope", "Other project."),
        ), "must-not-advance"))
        with test.assertRaisesRegex(CollectionError, "current source link in this project"):
            first.commit(mixed)
        test.assertEqual(first.inspect("wrong-project").state, "collecting")
        event_contexts = [json.loads(row["context"]) for row in db.execute(
            "SELECT context FROM events WHERE action = 'log' AND task_id IN (?, ?) ORDER BY id",
            (task_id, other_task_id),
        )]
        events = [event for event in event_contexts if "provider" in event]
        test.assertEqual([(event["provider"], event["provider_event_id"], event["extension"]) for event in events],
                         [(beta.provider, upstream_id, EVENTS), (alpha.provider, upstream_id, STAMP_REVIEWS)])
        test.assertEqual(events[0]["provider_metadata"]["at"], FINISHED)
        test.assertEqual(events[0]["provider_metadata"]["extension"], STAMP_REVIEWS)
        test.assertNotIn("provider_metadata", events[1])

        now = AT + timedelta(seconds=5)
        test.assertEqual(first.inspect("wrong-project").state, "expired")
        with test.assertRaisesRegex(CollectionError, "operation is expired"):
            first.commit(mixed)
        replacement = first.prepare("replacement")
        test.assertEqual((replacement.cursor, replacement.revision), ("alpha/next", 1))

    counts = fixture.call(manager, "/api/v1/projects/T/extension-health").json["items"]
    test.assertEqual({item["extension_id"]: item["events_accepted"] for item in counts},
                     {EVENTS: 1, STAMP_REVIEWS: 1})
    fixture.call(manager, "/api/v1/projects/LAB/extension-health", status=404)
    fixture.call(other_manager, "/api/v1/projects/T/extension-health", status=403)


def replay_budget(test, fixture, app, open_board):
    manager, manager_id = fixture.login(app, "Avery")
    with open_board() as db, write(db):
        register(db, "T", "Main project", manager_id)
    now = AT
    with open_board() as db:
        collection = ProviderCollection(db, Binding("T", "sample", EVENTS, "Fictional sample"), clock=lambda: now)
        saved = collection.prepare("bounded", max_events=1)
        test.assertEqual(collection.prepare("bounded"), saved)
        with test.assertRaisesRegex(CollectionError, "active attempt"):
            collection.prepare("overlap")
        observation = Observation(1, 1, "oversized", "Never accepted")
        overflow = Page((observation, observation), "not-advanced")
        with test.assertRaisesRegex(CollectionError, "event limit"):
            collection.collect("bounded", lambda attempt: overflow)
        test.assertEqual(collection.inspect("bounded").failure, "event_limit")
        test.assertIsNone(collection.inspect("uncreated"))

        test.assertEqual(collection.prepare("slow").revision, 0)

        def late_return(attempt):
            nonlocal now
            now = attempt.deadline
            return Page((), "too-late")

        with test.assertRaisesRegex(CollectionError, "Inspect the attempt"):
            collection.collect("slow", late_return)
        test.assertEqual(collection.inspect("slow").failure, "timeout")
        test.assertEqual(collection.prepare("retry").revision, 0)
        test.assertEqual(collection.commit(collection.collect("retry", lambda attempt: Page((), "empty"))).accepted_events, 0)
        test.assertEqual(collection.prepare("end").cursor, "empty")
        pending = collection.collect("end", lambda attempt: Page((), "stale"))
        with write(db):
            db.execute("UPDATE provider_collection_cursors SET revision = 2 WHERE project = 'T' AND provider = 'sample'")
        with test.assertRaisesRegex(CollectionError, "stale provider cursor"):
            collection.commit(pending)
        test.assertEqual(collection.inspect("end").state, "collecting")


class ProviderCollectionTest(unittest.TestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest()
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)

    def open_board(self):
        return closing(open_sqlite(self.board.database))

    def test_provider_collection(self):
        app = self.board.app(portal_reader=True, project_extensions=CONFIGURATION)
        replay_collection(self, self.board, app, self.open_board)

    def test_provider_collection_budget(self):
        app = self.board.app(portal_reader=True, project_extensions=CONFIGURATION)
        replay_budget(self, self.board, app, self.open_board)
