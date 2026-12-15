"""Signed source watches, independent approval and verified event delivery."""

from contextlib import closing
from uuid import UUID

from tasks_extensions import configuration
from tasks_storage import write
import test_tasks_service as fixtures


class SourceWatchTest(fixtures.BackendTestCase):
    url = "https://github.com/example/board/pull/17"
    note = "Wait for the verified source event."
    provider = "GitHub"
    condition = "Pull request merged."

    def setUp(self):
        fixture = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.action = fixture.action
        configured = configuration(
            '{"T":{"github-events":{"repository":"example/board","activity":{"review-approved":{},"review-changes-requested":{}}},'
            '"jira-events":{"origin":"https://example.atlassian.net"},'
            '"pagerduty-events":{"origin":"https://example.pagerduty.com"}}}'
        )
        self.rules = configured["T"]
        app = fixture.app(portal_reader=True, project_extensions=configured)
        self.owner, self.owner_id = fixture.login(app, "Avery")
        self.reviewer, self.reviewer_id = fixture.login(app, "Blake")
        self.ticket = self.start_ticket()

    def start_ticket(self):
        ticket = self.action(self.owner, "create-task", {
            "title": "Check the source", "step": "Inspect the patch.",
        })["key"]
        self.action(self.owner, "advance-task", {"id": ticket, "transition": "start", "note": "Inspect the patch."})
        return ticket

    def current(self, ticket=None):
        return self.action(self.owner, "task", query_string={"id": ticket or self.ticket})["task"]

    def link(self, actor, status=200, **fields):
        return self.action(actor, "link-reference", {
            "id": self.ticket, "label": "Proposed change", "url": self.url, **fields,
        }, status=status)

    def register(self):
        saved = self.link(self.owner, watch={"event": "merged"})["source_watch"]
        self.assertEqual((saved["url"], saved["event"]), (self.url, "merged"))
        return saved["generation"]

    def propose(self, generation, serial=1, status=200):
        return self.action(self.owner, "propose-wait", {
            "id": self.ticket, "attempt_key": str(UUID(int=serial)), "reviewer": self.reviewer_id,
            "wait": {"note": self.note, "source_watch": {"url": self.url, "generation": generation},
                     "trigger": {"event": self.condition, "actor": self.provider,
                                 "evidence": "Exact provider receipt.", "work_now": "Inspect the patch."}},
        }, status=status)

    def deliver(self, event_id, *, rules=None, url=None, event="merged", at="2099-01-01T00:00:00Z"):
        from tasks_source_watches import deliver

        with closing(self.fixture.connect()) as db, write(db):
            return deliver(db, "T", self.rules if rules is None else rules, url or self.url, event,
                           event_id=event_id, at=at)

    def test_plain_source_is_passive_and_watch_changes_require_the_owner(self):
        self.assertNotIn("source_watch", self.link(self.owner))
        original = self.current()
        self.assertEqual(self.deliver("plain"), 0)
        self.assertEqual(self.current()["event_id"], original["event_id"])
        self.link(self.reviewer, 409, watch={"event": "merged"})
        self.link(self.owner, 400, watch="merged")
        self.link(self.owner, 409, watch={"event": "unknown"})
        self.link(self.owner, 409, url="https://github.com/other/board/pull/17", watch={"event": "merged"})
        generation = self.register()
        self.link(self.reviewer, 409, watch={"remove": True})
        self.assertEqual(self.register(), generation)
        self.assertEqual(self.deliver("no-wait"), 0)
        self.assertEqual(self.current()["state"], original["state"])

    def test_removed_watch_cannot_back_a_new_wait_after_reregistration(self):
        old = self.register()
        attempt = self.propose(old)["attempt_id"]
        self.link(self.owner, watch={"remove": True})
        self.propose(old, serial=2, status=409)
        new = self.register()
        self.assertNotEqual(new, old)
        self.approve(attempt, status=409)
        self.propose(old, serial=3, status=409)
        self.assertIn("attempt_id", self.propose(new, serial=4))

    def approve(self, attempt, status=200):
        self.action(self.reviewer, "record-wait-verdict", {
            "id": self.ticket, "attempt_id": attempt, "verdict": "pass", "note": "Checked the source.", "url": self.url,
        }, status=status)

    def reviewed_wait(self, generation):
        attempt = self.propose(generation)["attempt_id"]
        commit = {"id": self.ticket, "transition": "wait", "wait_attempt_id": attempt, "note": self.note}
        self.action(self.owner, "advance-task", commit, status=409)
        self.approve(attempt)
        receipt = self.action(self.owner, "advance-task", commit)
        self.assertEqual(self.action(self.owner, "advance-task", commit), receipt)
        return receipt["wait_event_id"]

    def test_only_a_fresh_matching_event_releases_the_reviewed_wait_once(self):
        generation = self.register()
        wait_event = self.reviewed_wait(generation)
        changed = configuration('{"T":{"github-events":{"repository":"example/another"}}}')["T"]
        self.assertEqual(self.deliver("verified", rules=changed), 0)
        self.assertEqual(self.deliver("verified", rules={}), 0)
        self.link(self.owner, 409, watch={"remove": True})
        self.assertEqual(self.deliver("old", at="2001-01-01T00:00:00Z"), 0)
        self.assertEqual(self.deliver("other-pull", url="https://github.com/example/board/pull/18"), 0)
        self.assertEqual(self.deliver("other-event", event="commented"), 0)
        waiting = self.current()
        self.assertEqual((waiting["state"], waiting["event_id"]), ("waiting", wait_event))
        self.assertEqual(self.deliver("verified"), 1)
        resumed = self.current()
        self.assertEqual((resumed["state"], resumed["dri"]), ("ready", self.owner_id))
        self.assertEqual(resumed["context"]["confirmed_blocker_event"], wait_event)
        proof = resumed["context"]["verified_source_watch"]
        self.assertEqual((proof["generation"], proof["event_id"], proof["event"]), (generation, "verified", "merged"))
        self.assertEqual(self.deliver("verified"), 0)
        self.assertEqual(self.deliver("another"), 0)
        self.assertEqual(self.current()["event_id"], resumed["event_id"])

    def test_shared_source_resumes_each_reviewed_ticket_and_leaves_passive_link_alone(self):
        first = self.ticket
        self.reviewed_wait(self.register())
        self.ticket = second = self.start_ticket()
        self.reviewed_wait(self.register())
        self.ticket = self.start_ticket()
        self.link(self.owner)
        passive = self.current()["event_id"]
        self.assertEqual(self.deliver("shared"), 2)
        self.assertEqual(self.deliver("shared"), 0)
        self.assertEqual(self.current(first)["state"], "ready")
        self.assertEqual(self.current(second)["state"], "ready")
        self.assertEqual(self.current()["event_id"], passive)

    def accept(self, payload):
        from tasks_source_watches import accept_payload

        with closing(self.fixture.connect()) as db, write(db):
            return accept_payload(db, "T", self.rules, self.provider.lower(), payload)

    def check_payloads(self, watch, unrelated, matching):
        saved = self.link(self.owner, watch=watch)["source_watch"]
        wait_event = self.reviewed_wait(saved["generation"])
        self.assertEqual(self.accept(unrelated), 0)
        self.assertEqual(self.current()["event_id"], wait_event)
        from tasks_source_watches import collect, pending

        with closing(self.fixture.connect()) as db:
            provider = self.provider.lower()
            self.assertEqual(pending(db, "T", {}, provider), [])
            self.assertEqual(pending(db, "T", self.rules, provider), [self.url])
            if provider == "jira":
                other = {"issue": matching["issue"], "changelog": {
                    **matching["changelog"], "id": "42",
                    "items": [{"fieldtype": "jira", "field": "summary", "fieldId": "summary"}]}}
            else:
                other = {"event": {**matching["event"], "id": "trigger", "event_type": "incident.triggered",
                                   "data": {**matching["event"]["data"], "status": "triggered"}}}
            self.assertEqual(collect(db, "T", self.rules, provider, lambda url: [other, unrelated, matching]), 1)
            self.assertEqual(pending(db, "T", self.rules, provider), [])
        resumed = self.current()
        self.assertEqual((resumed["state"], resumed["dri"]), ("ready", self.owner_id))
        self.assertEqual(self.accept(matching), 0)
        self.assertEqual(self.current()["event_id"], resumed["event_id"])

    def test_jira_watch_requires_the_requested_status(self):
        self.url = "https://example.atlassian.net/browse/OPS-1"
        self.provider = "Jira"
        self.condition = "Issue reached Done."

        def change(identifier, status):
            return {"issue": {"id": "10001", "key": "OPS-1"}, "changelog": {
                "id": identifier, "created": "2099-01-01T00:00:00Z",
                "items": [{"field": "status", "fieldtype": "jira", "fieldId": "status",
                           "fromString": "Open", "toString": status}],
            }}

        self.check_payloads({"event": "status", "status": "Done"}, change("1", "In Progress"), change("2", "Done"))

    def test_pagerduty_watch_requires_the_exact_incident(self):
        self.url = "https://example.pagerduty.com/incidents/P123"
        self.provider = "PagerDuty"
        self.condition = "Incident resolved."

        def resolved(incident):
            return {"event": {
                "id": "event-" + incident, "event_type": "incident.resolved", "occurred_at": "2099-01-01T00:00:00Z",
                "data": {"id": incident, "status": "resolved",
                         "html_url": "https://example.pagerduty.com/incidents/" + incident},
            }}

        self.check_payloads({"event": "resolved"}, resolved("P456"), resolved("P123"))

    def test_merge_ingestion(self):
        import tasks_github as github

        saved = self.link(self.owner, watch={"event": "merged"})["source_watch"]
        wait_id = self.reviewed_wait(saved["generation"])
        with closing(self.fixture.connect()) as db, write(db):
            github.record_pull_merge(db, int(self.ticket.split("-")[1]), saved["source_id"],
                                     github._source(self.url), "b" * 40, "2099-01-01T00:00:00Z",
                                     self.rules["github-events"].merge)
            from taskboard_server.github_wait_watcher import released
            self.assertIsNotNone(released(db, "T", int(self.ticket.split("-")[1]), wait_id,
                                          github._source(self.url), "b" * 40, "2099-01-01T00:00:00Z"))
        self.assertEqual(self.current()["state"], "ready")

    def test_review_ingestion(self):
        import tasks_github as github
        import watches

        self.condition = "Review approved."
        saved = self.link(self.owner, watch={"event": "review", "state": "approved"})["source_watch"]
        self.reviewed_wait(saved["generation"])
        number = int(self.ticket.split("-")[1])
        for kind, expected in (("review-changes-requested", "waiting"), ("review-approved", "ready")):
            with closing(self.fixture.connect()) as db, write(db):
                source = next(row for row in watches.linked_sources(db, number) if row["id"] == saved["source_id"])
                update = github._Update("receipt-" + kind, "2099-01-01T00:00:00Z", "Casey", kind, kind, self.url)
                github.save_updates(db, source, github._source(self.url), [update], [number],
                                    {number: self.rules["github-events"].activity})
            self.assertEqual(self.current()["state"], expected)

    def test_reused_github_link_keeps_original_source_identity(self):
        import watches

        number = int(self.ticket.split("-")[1])
        legacy = "https://github.com/Example/Board/pull/17/"
        with closing(self.fixture.connect()) as db, write(db):
            watches.link_source(db, number, "github", "Example/Board#17", legacy)
            original = next(iter(watches.linked_sources(db, number)))["id"]
        saved = self.link(self.owner, watch={"event": "merged"})["source_watch"]
        self.assertEqual(saved["source_id"], original)
        self.reviewed_wait(saved["generation"])
        self.assertEqual(self.deliver("verified"), 1)
        self.link(self.owner, url=legacy, watch={"remove": True})
        self.assertNotEqual(self.register(), saved["generation"])
