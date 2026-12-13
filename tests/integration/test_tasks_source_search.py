"""Replay pasted pull request URLs through browser and signed search on both ledgers."""

from contextlib import closing

import test_tasks_service as service
from tasks_activity_deletions import delete
from tasks_core import timestamp
from tasks_projects import register
from tasks_ring1 import mark_private
from tasks_storage import write


PULL = "https://github.com/example/board/pull/1277"
VARIANT = "  https://github.com/Example/BOARD/pull/1277/  "


class SourceSearchTest(service.BackendTestCase):
    def test_current_sources_and_historical_additions(self):
        fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        app = fixture.app(portal_reader=True)
        call, action = fixture.call, fixture.action
        author, principal = fixture.login(app, "Avery")
        reader, _ = fixture.login(app, "Blake")
        anonymous = app.test_client()
        with closing(fixture.connect()) as db, write(db):
            register(db, "LAB", "Restricted fixture", principal)

        def attach(project, title, *, reference=False):
            key = action(author, "create-task", {
                "project": project, "title": title, "step": "Review the change.",
            })["receipt"].split()[0]
            if reference:
                action(author, "link-reference", {"id": key, "label": "Export review", "url": PULL})
            else:
                for url in (PULL, VARIANT.strip()):
                    action(author, "link-github", {"id": key, "github_url": url})
            event, = action(author, "task-activity", query_string={"id": key, "limit": 1})["items"]
            return key, event["id"]

        old, added = attach("T", "Review imports")
        current, newer = attach("T", "Review exports", reference=True)
        hidden, restricted = attach("LAB", "Restricted review")

        # Ring 1 projects cannot newly attach a PR. Restrict an existing source instead.
        with closing(fixture.connect()) as db, write(db):
            mark_private(db, "LAB", [principal])

        def search(client=reader, **params):
            page = call(client, "/api/v1/search", query_string=params).json
            if client is not anonymous and "include_rank" not in params:
                signed = action(client, "search-results", query_string=params)
                self.assertEqual(page, {key: signed[key] for key in page})
            return page

        def snippet(hit):
            return "".join(segment["text"] for segment in hit["snippet"])

        for url in (PULL, VARIANT):
            with self.subTest(url=url):
                tickets = search(scope="all", type="ticket", q=url, include_rank="true")["items"]
                self.assertEqual([hit["key"] for hit in tickets], [current, old])
                self.assertEqual(snippet(tickets[0]), f"Current source · {PULL}")
                activity = search(scope="all", type="activity", q=url, include_rank="true")["items"]
                self.assertEqual([hit["id"] for hit in activity], [newer, added])
                self.assertGreater(tickets[0]["score"], activity[0]["score"])
                filtered = search(project="T", type="activity", text_contains=url, ticket=old)["items"]
                self.assertEqual([hit["id"] for hit in filtered], [added])
                legacy = action(reader, "search-activity", query_string={"q": url.strip(), "project": "T"})
                self.assertEqual([hit["id"] for hit in legacy["items"]], [newer, added])

        self.assertEqual(search(project="T", q=PULL.replace("/pull/", "/issues/"))["items"], [])
        self.assertEqual(search(project="T", type="activity", q=PULL, text_contains=PULL[:-1])["items"], [])
        private = search(author, project="LAB", q=PULL)["items"]
        self.assertEqual({(hit["type"], hit["key"]) for hit in private}, {("ticket", hidden), ("activity", hidden)})
        for client in (reader, anonymous):
            call(client, "/api/v1/search", query_string={"q": PULL, "project": "LAB"}, status=404)
            call(client, f"/api/v1/search/activity:{restricted}", status=404)

        source, = call(author, f"/api/v1/tasks/{old}").json["sources"]
        action(author, "remove-ticket-link", {"id": old, "removal_key": source["removal_key"]})
        for client in (reader, anonymous):
            tickets = search(client, scope="all", type="ticket", q=PULL)["items"]
            self.assertEqual([hit["key"] for hit in tickets], [current])
            query = {"scope": "all", "type": "activity", "text_contains": VARIANT, "limit": 1}
            first = search(client, **query)
            self.assertIsNotNone(first["next_cursor"])
            second = search(client, **query, before=first["next_cursor"])
            self.assertIsNone(second["next_cursor"])
            self.assertEqual([hit["id"] for hit in first["items"] + second["items"]], [newer, added])
            historical, = second["items"]
            self.assertEqual(snippet(historical), f"Source added · {PULL}")
            self.assertTrue(historical["url"].endswith(f"/#event-{added}-log"))

        with closing(fixture.connect()) as db, write(db):
            delete(db, added, principal, timestamp())
        remaining = search(scope="all", type="activity", q=PULL)["items"]
        self.assertEqual([hit["id"] for hit in remaining], [newer])
        legacy = action(reader, "search-activity", query_string={"q": PULL, "project": "T"})
        self.assertEqual([hit["id"] for hit in legacy["items"]], [newer])
