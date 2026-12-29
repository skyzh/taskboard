"""Replay standalone GitHub wait delivery through the shared service handlers."""

from contextlib import closing
import json
import unittest
from unittest.mock import patch
from uuid import UUID

import tasks_core as ledger
import tasks_extensions as extensions
from tasks_github import GitHubReader, RefreshDeferred
from tasks_github_extensions import refresh
from tasks_projects import resolve
from tasks_storage import write
from taskboard_server.github_wait_watcher import ENROLLMENT, LOOKUP, SUBMIT

import test_tasks_service as service


ENROLL = "/api/v1/external-agents"
PROJECT = "T"
REPOSITORY = "example/board"
WAIT_AT = "2030-04-01T17:00:00Z"
MERGED_AT = "2030-04-01T17:01:00Z"
COMMIT = "a" * 40


class GitHubWaitWatcherTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.now = WAIT_AT
        clock = patch.object(ledger, "timestamp", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.reads = []
        self.provider_status = 200
        self.verdict_events = set()
        self.metadata = {"state": "closed", "merged": True, "merge_commit_sha": COMMIT, "merged_at": MERGED_AT}
        self.reader = GitHubReader(transport=self.provider)
        self.configured = extensions.configuration(json.dumps({PROJECT: {extensions.EVENTS: {
            "repository": REPOSITORY, "merge": {"notify_dri": True, "complete": True},
        }}}))
        self.app = self.board.app(self.reader,
                                  portal_reader=True, project_extensions=self.configured,
                                  github_wait_watcher_project=PROJECT,
                                  project_admin_subject=self.board.provider.people["Sam"]["sub"])
        self.manager, _ = self.board.login(self.app, "Sam")
        self.owner, self.owner_id = self.board.login(self.app, "Avery")
        self.reviewer, self.reviewer_id = self.board.login(self.app, "Blake")
        self.anonymous = self.app.test_client()
        self.board.call(self.manager, "/api/v1/projects", method="POST", json={"prefix": "OPS", "title": "Operations"})

    def provider(self, request):
        self.reads.append(request.full_url)
        pull = "/pulls/" in request.full_url and request.full_url.rsplit("/", 1)[-1].isdigit()
        return self.provider_status, {}, self.metadata if pull else []

    def enroll(self, status=201, **fields):
        return self.board.call(self.manager, ENROLL, method="POST", status=status, json={
            "project": PROJECT, "repository": REPOSITORY, "name": "Sample merge watcher",
            "actions": sorted(ENROLLMENT), **fields,
        }).json

    def exchange(self, claim, status=200):
        return self.board.call(self.anonymous, ENROLL + "/claim", method="POST", status=status,
                               json={"claim": claim}).json

    def call(self, action, token, *, data=None, params=None, status=200):
        return self.board.call(self.anonymous, f"{ENROLL}/actions/{action}",
                               headers={"Authorization": f"Bearer {token}"},
                               method="POST" if data is not None else "GET", query_string=params,
                               status=status, **({"json": data} if data is not None else {})).json

    def wait(self, pull):
        url = f"https://github.com/{REPOSITORY}/pull/{pull}"
        board, owner = self.board, self.owner
        ticket = board.action(owner, "create-task", {"title": "Use the verified export", "step": "Check the pull request."})[
            "receipt"].split()[0]
        board.action(owner, "advance-task", {"id": ticket, "transition": "start", "note": "Check the exact source."})
        board.action(owner, "link-github", {"id": ticket, "github_url": url})
        note = "Wait for the exact merge."
        attempt = board.action(owner, "propose-wait", {
            "id": ticket, "attempt_key": str(UUID(int=pull)), "reviewer": self.reviewer_id,
            "wait": {"github": {"pull": url, "event": "merged"}, "note": note,
                     "trigger": {"event": "The pull request merges", "actor": "GitHub", "evidence": "The landed SHA",
                                 "work_now": "Review the fixture result"}},
        })["attempt_id"]
        verdict = board.action(self.reviewer, "record-wait-verdict", {
            "id": ticket, "attempt_id": attempt, "verdict": "pass", "note": "Checked the source.", "url": url,
        })
        self.verdict_events.add(verdict["verdict_event_id"])
        wait_event = board.action(owner, "advance-task", {"id": ticket, "transition": "wait",
                                                          "wait_attempt_id": attempt, "note": note})["wait_event_id"]
        return {"ticket": ticket, "wait_event_id": wait_event, "repository": REPOSITORY, "pull": pull,
                "event": "pull-merged", "merge_sha": COMMIT, "provider_at": MERGED_AT, "event_id": f"merged:{COMMIT}"}

    def activity(self, data):
        return self.board.action(self.owner, "task-activity", query_string={"id": data["ticket"]})["items"]

    def assert_one_release(self, submitted, approved):
        activity = self.activity(submitted)
        source, = [event for event in activity
                   if event["action"] == "log" and event.get("context", {}).get("merge_commit") == COMMIT]
        ready, = [event for event in activity if event.get("context", {}).get("confirmed_blocker_event") == submitted["wait_event_id"]]
        self.assertEqual((source["id"], ready["id"]), (approved["source_event_id"], approved["ready_event_id"]))
        self.assertEqual(ready["context"]["verified_github_wait"]["owner"], self.owner_id)
        self.assertEqual(ready["actor"], source["actor"])
        for event in (source, ready):
            self.assertEqual(event["actor_profile"]["id"], event["actor"])
            self.assertEqual(event["actor_profile"]["kind"], "agent")

    def merge_notifications(self):
        with closing(self.board.connect()) as db:
            notices = [tuple(row) for row in db.execute(
                "SELECT event_id, recipient FROM extension_notifications ORDER BY event_id"
            )]
        self.assertCountEqual(
            [notice for notice in notices if notice[0] in self.verdict_events],
            [(event, self.owner_id) for event in self.verdict_events],
        )
        return [notice for notice in notices if notice[0] not in self.verdict_events]

    def stock_refresh(self):
        with closing(self.board.connect()) as db:
            result = refresh(db, self.reader, self.configured, board_url=service.ORIGIN + service.BASE)
        self.assertEqual(result["errors"], [])

    def test_exact_receipt_survives_ready_and_stock_refresh(self):
        self.enroll(status=403, repository="example/other")
        self.enroll(status=403, project="OPS")
        self.enroll(status=400, actions=["context", LOOKUP, "task"])
        enrolled = self.enroll()
        token = self.exchange(enrolled["claim"])["token"]
        self.assertEqual(self.call("context", token)["repository"], REPOSITORY)
        self.call("task", token, params={"id": "T-1"}, status=403)
        submitted = self.wait(17)
        selection = {"repository": REPOSITORY, "pull": 17}
        self.assertEqual(self.call(LOOKUP, token, params=selection)["items"], [
            {key: submitted[key] for key in ("ticket", "wait_event_id")},
        ])
        self.now = MERGED_AT
        self.call(SUBMIT, token, data={**submitted, "repository": "example/other"}, status=403)
        self.call(SUBMIT, token, data={**submitted, "ticket": "OPS-1"}, status=403)
        self.call(SUBMIT, token, data={**submitted, "wait_event_id": 9999}, status=409)
        self.assertEqual(self.reads, [])
        with patch.object(self.reader, "read_metadata", side_effect=RefreshDeferred("Fictional shared budget")):
            self.call(SUBMIT, token, data=submitted, status=503)
        self.assertEqual(self.reads, [])
        self.call(SUBMIT, token, data={**submitted, "provider_at": "2030-04-01T17:02:00Z"}, status=409)
        # Ignore the first application response and recover it by retry after Ready.
        self.call(SUBMIT, token, data=submitted)
        self.assertEqual(self.reads, [f"https://api.github.com/repos/{REPOSITORY}/pulls/17"] * 2)
        self.assertEqual(self.call(LOOKUP, token, params=selection)["items"], [])
        receipt = self.call(SUBMIT, token, data=submitted)
        self.assertEqual(receipt["disposition"], "applied")
        self.call(SUBMIT, token, data={**submitted, "provider_at": "2030-04-01T17:02:00Z"}, status=409)
        self.assertEqual(self.merge_notifications(), [])
        inbox = "/api/v1/notifications/inbox"
        exact = {"view": "unified", "type": "watched", "event_id": receipt["source_event_id"]}
        self.assertEqual(self.board.call(self.owner, inbox, query_string=exact).json["items"], [])
        self.stock_refresh()
        self.stock_refresh()
        self.assertEqual(self.merge_notifications(), [(receipt["source_event_id"], self.owner_id)])
        fyi, = self.board.call(self.owner, inbox, query_string=exact).json["items"]
        self.assertEqual(fyi["id"], receipt["source_event_id"])
        self.assertEqual(self.call(SUBMIT, token, data=submitted), receipt)
        self.assert_one_release(submitted, receipt)
        self.now = "2030-04-01T18:02:00Z"
        self.call(SUBMIT, token, data=submitted, status=401)
        claim_url = f"{ENROLL}/{enrolled['id']}/claim"
        new_claim = self.board.call(self.manager, claim_url, method="POST", json={}).json["claim"]
        token = self.exchange(new_claim)["token"]
        self.assertEqual(self.call(SUBMIT, token, data=submitted), receipt)
        self.board.call(self.manager, f"{ENROLL}/{enrolled['id']}", method="DELETE")
        self.call(SUBMIT, token, data=submitted, status=401)
        self.assert_one_release(submitted, receipt)
        match, = self.board.action(self.owner, "search-activity", query_string={
            "q": "GitHub merged pull request #17", "project": PROJECT,
        })["items"]
        self.assertEqual(match["actor"], enrolled["principal"])
        self.assertEqual(match["actor_profile"]["name"], "Sample merge watcher")

    def test_signed_fetch_replaces_and_clears_provider_errors(self):
        ticket = self.board.action(self.owner, "create-task", {
            "title": "Track a pull request", "step": "Read the provider status.",
        })["receipt"].split()[0]
        self.board.action(self.owner, "link-github", {
            "id": ticket, "github_url": f"https://github.com/{REPOSITORY}/pull/18",
        })

        def fetch():
            return self.board.action(self.owner, "fetch-github", {"id": ticket})["errors"]

        self.provider_status = 429
        for _ in range(2):
            failure, = fetch()
            self.assertEqual(failure["error"], "github_rate_limited")
            with closing(self.board.connect()) as db:
                saved, = db.execute("SELECT stage, error FROM intake_errors").fetchall()
                self.assertEqual(tuple(saved), (failure["stage"], failure["error"]))
        self.provider_status = 200
        self.assertEqual(fetch(), [])
        with closing(self.board.connect()) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM intake_errors").fetchone())

    def test_existing_stock_release_produces_a_single_watcher_disposition(self):
        token = self.exchange(self.enroll()["claim"])["token"]
        submitted = self.wait(19)
        self.now = MERGED_AT
        self.stock_refresh()
        receipt = self.call(SUBMIT, token, data=submitted)
        self.assertEqual(receipt["disposition"], "already-applied")
        self.assertEqual(self.call(SUBMIT, token, data=submitted), receipt)
        self.assert_one_release(submitted, receipt)
        self.stock_refresh()
        self.assertEqual(self.merge_notifications(), [(receipt["source_event_id"], self.owner_id)])

    def test_owner_merge_report_applies_the_stock_rule_after_watcher(self):
        token = self.exchange(self.enroll()["claim"])["token"]
        submitted = self.wait(21)
        self.now = MERGED_AT
        url = f"https://github.com/{REPOSITORY}/pull/21"
        receipt = self.call(SUBMIT, token, data=submitted)
        self.assertEqual(self.merge_notifications(), [])
        report = {"id": submitted["ticket"], "merge_url": url, "merge_commit": COMMIT}
        self.board.action(self.owner, "fetch-github", report)
        duplicate = self.board.action(self.owner, "fetch-github", report)
        self.assertIn("merge already recorded", duplicate["receipt"])
        self.assertEqual(self.merge_notifications(), [(receipt["source_event_id"], self.owner_id)])
        self.stock_refresh()
        self.assertEqual(self.merge_notifications(), [(receipt["source_event_id"], self.owner_id)])
        self.assertEqual(self.call(SUBMIT, token, data=submitted), receipt)
        self.assert_one_release(submitted, receipt)

    def test_stock_merge_cannot_complete_work_started_after_watcher_release(self):
        token = self.exchange(self.enroll()["claim"])["token"]
        watcher_first = self.wait(22)
        stock_first = self.wait(23)
        self.now = MERGED_AT

        def start(submitted):
            self.board.action(self.owner, "advance-task", {
                "id": submitted["ticket"], "transition": "start", "note": "Verify the deployed export.",
            })

        watcher_receipt = self.call(SUBMIT, token, data=watcher_first)
        self.assertEqual(watcher_receipt["disposition"], "applied")
        start(watcher_first)
        self.stock_refresh()
        stock_receipt = self.call(SUBMIT, token, data=stock_first)
        self.assertEqual(stock_receipt["disposition"], "already-applied")
        start(stock_first)
        self.stock_refresh()
        for submitted, receipt in ((watcher_first, watcher_receipt), (stock_first, stock_receipt)):
            with self.subTest(ticket=submitted["ticket"]):
                self.assert_one_release(submitted, receipt)
                current = self.board.action(self.owner, "task", query_string={"id": submitted["ticket"]})["task"]
                self.assertEqual(current["state"], "in_progress")
        self.assertEqual(self.merge_notifications(), [
            (receipt["source_event_id"], self.owner_id) for receipt in (watcher_receipt, stock_receipt)
        ])

    def test_builtin_profile_is_project_bound_and_keeps_history_after_removal(self):
        from taskboard_server import watcher_identity
        import tasks_ring1 as ring1

        first = self.wait(35)
        self.now = MERGED_AT
        self.stock_refresh()
        actor = "watcher:T:github-events"
        original = [row for row in self.activity(first) if row["actor"] == actor]
        self.assertEqual({row["action"] for row in original}, {"resume", "log"})
        self.assertEqual({row["actor_profile"]["name"] for row in original}, {"GitHub watcher (T)"})
        with closing(self.board.connect()) as db, write(db):
            self.assertEqual(watcher_identity.resolve(db, PROJECT, extensions.EVENTS), actor)
            other = watcher_identity.resolve(db, "OPS", extensions.EVENTS)
            self.assertNotEqual(other, actor)
            self.assertNotEqual(watcher_identity.resolve(db, PROJECT, extensions.STAMP_REVIEWS), actor)
            ring1.mark_private(db, "OPS", [self.owner_id])
            self.assertIsNone(watcher_identity.resolve(db, "OPS", extensions.EVENTS))
            db.execute("INSERT INTO project_dri_removals VALUES (?, ?, '{}', '{}')", (PROJECT, actor))
            self.assertIsNone(watcher_identity.resolve(db, PROJECT, extensions.EVENTS))
        self.now = WAIT_AT
        second = self.wait(36)
        self.now = MERGED_AT
        self.stock_refresh()
        self.assertFalse(any(row["actor"] == actor for row in self.activity(second)))
        self.assertEqual([row for row in self.activity(first) if row["actor"] == actor], original)
        hits = self.board.call(self.owner, "/api/v1/search", query_string={
            "project": PROJECT, "type": "activity", "q": "GitHub merged pull request #35",
        }).json["items"]
        self.assertEqual([hit["actor_profile"]["id"] for hit in hits], [actor])

    def test_private_watcher_is_excluded_before_assignee_pagination(self):
        from taskboard_server import watcher_identity
        import tasks_ring1 as ring1

        with closing(self.board.connect()) as db, write(db):
            watcher = watcher_identity.register(db, "OPS", extensions.EVENTS)
            ring1.mark_private(db, "OPS", [self.owner_id])
        for client in (self.reviewer, self.anonymous):
            page = self.board.call(client, "/api/v1/assignees", query_string={
                "project": PROJECT, "query": "watcher", "limit": 1,
            }).json
            self.assertEqual(page["items"], [])
            self.assertIsNone(page["next_cursor"])
            for scope in ({"project": PROJECT}, {"scope": "all"}, {"project": "OPS"}):
                self.board.call(client, "/api/v1/assignee", query_string={"owner": watcher, **scope}, status=404)
        for scope in ({"project": "OPS"}, {"scope": "all"}):
            result = self.board.call(self.owner, "/api/v1/assignee", query_string={"owner": watcher, **scope})
            self.assertEqual(result.json["profile"]["id"], watcher)

    def test_removed_watcher_cannot_acknowledge_an_unrecorded_merge(self):
        submitted = self.wait(38)
        self.now = MERGED_AT
        url = f"https://github.com/{REPOSITORY}/pull/38"
        with closing(self.board.connect()) as db, write(db):
            source = db.execute("SELECT id FROM sources WHERE target = ?", (url,)).fetchone()["id"]
            extensions.save_status(db, source, "merged", MERGED_AT, merge_commit=COMMIT, merged_at=MERGED_AT)
            db.execute("INSERT INTO project_dri_removals VALUES (?, ?, '{}', '{}')", (PROJECT, "watcher:T:github-events"))
        result = self.board.action(self.owner, "fetch-github", {
            "id": submitted["ticket"], "merge_url": url, "merge_commit": COMMIT,
        }, status=409)
        self.assertIn("watcher is unavailable", str(result))
        self.assertEqual(self.merge_notifications(), [])
        with closing(self.board.connect()) as db:
            number = resolve(db, submitted["ticket"])
            self.assertFalse(extensions.already_recorded(db, number, source, f"merged:{COMMIT}"))
