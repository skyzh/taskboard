"""Replay bounded Jira changelog collection with a fictional provider."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import unittest

from tasks_jira_changelog import changelog_events
from tasks_projects import register
from tasks_provider_collection import Binding, Observation, Page, ProviderCollection
from tasks_storage import open_sqlite, write
from watches import link_source
import test_tasks_service as fixture


class JiraCollectionTest(unittest.TestCase):
    def test_link_metadata_preserves_receipt_identity_and_cursor(self):
        board = fixture.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        app = board.app(portal_reader=True)
        author, owner_id = board.login(app, "Avery")
        with closing(open_sqlite(board.database)) as db, write(db):
            register(db, "T", "Fictional Jira", owner_id)
        ticket = board.action(author, "create-task", {
            "project": "T", "title": "Inspect fictional Jira changes", "step": "Check the linked issue.",
        })["receipt"].split()[0]
        task_id = board.call(author, f"/api/v1/tasks/{ticket}").json["task"]["id"]
        with closing(open_sqlite(board.database)) as db, write(db):
            source_id = link_source(db, task_id, "jira", "FIX-1", "https://jira.example.test/browse/FIX-1")

        now = datetime(2030, 2, 15, 10, tzinfo=timezone.utc)
        binding = Binding("T", "jira-fixture", "jira-fixture", "Fictional Jira")
        link = {"field": "Link", "fieldtype": "jira", "from": None, "to": "10102"}
        custom = {"field": "Escalation", "fieldtype": "custom", "fieldId": "customfield_10014", "to": "2"}

        def payload(*changes):
            return [{"id": "901", "created": "2030-02-15T09:59:00.000+0000", "items": list(changes)}]

        def adapter(histories, next_cursor):
            def collect(attempt):
                events = changelog_events("10101", histories, max_events=attempt.max_events)
                return Page(tuple(Observation(
                    task_id, source_id, event.event_id, "Jira issue updated.",
                    metadata={"created": event.created, "items": list(event.changes)},
                ) for event in events), next_cursor)
            return collect

        with closing(open_sqlite(board.database)) as db:
            collection = ProviderCollection(db, binding, clock=lambda: now)
            collection.prepare("initial", max_events=1)
            receipt = collection.commit(collection.collect("initial", adapter(payload(link, custom), "cursor-1")))
            self.assertEqual((receipt.accepted_events, receipt.next_cursor), (1, "cursor-1"))

            collection.prepare("repeat", max_events=1)
            amended = payload({**link, "fieldId": "issuelinks"}, custom)
            receipt = collection.commit(collection.collect("repeat", adapter(amended, "cursor-2")))
            self.assertEqual((receipt.accepted_events, receipt.next_cursor), (0, "cursor-2"))
            event = db.execute("SELECT context FROM events WHERE task_id = ? AND action = 'log'",
                               (task_id,)).fetchone()
            evidence = json.loads(event["context"])
            self.assertEqual(evidence["provider_event_id"], "issue:10101:history:901")
            self.assertEqual(evidence["provider_metadata"]["items"], [link, custom])

            attempt = collection.prepare("malformed", max_events=1)
            invalid = payload({"field": "Unknown", "fieldtype": "jira"})
            with self.assertRaisesRegex(ValueError, "field ID"):
                collection.collect("malformed", adapter(invalid, "must-not-advance"))
            now += timedelta(seconds=5)
            self.assertEqual(collection.inspect("malformed").state, "expired")
            fresh = collection.prepare("recover", max_events=1)
            self.assertEqual((fresh.cursor, fresh.revision), (attempt.cursor, attempt.revision))
            accepted = db.execute("SELECT events_accepted FROM extension_health WHERE extension_id = ?",
                                  ("jira-fixture",)).fetchone()
            self.assertEqual(accepted["events_accepted"], 1)
