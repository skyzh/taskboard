"""Replay project-scoped bundled extension reporting without provider calls."""

from contextlib import closing
import unittest
from unittest.mock import Mock, patch

import test_tasks_service as fixtures
from tasks_extensions import EVENTS, STATUS, STAMP_REVIEWS, configuration
from tasks_github import GitHubReader, RefreshDeferred
from tasks_github_extensions import refresh
from tasks_projects import register
from tasks_ring1 import mark_private
from tasks_stamp import Approval
from tasks_storage import open_sqlite, write


CONFIGURATION = configuration('''{
    "T": {"github-status": true, "github-events": {"repository": "example/board"},
          "stamp-reviews": "example/board"},
    "QUIET": {"github-events": {"repository": "example/board"}},
    "LAB": {"github-status": true}
}''')
PULL = "https://github.com/example/board/pull/4"
STAMP_PATH = "/api/v1/projects/T/stamp-reviews"


def replay_health(test, fixture, app, open_board, stamp_reader):
    manager, manager_key = fixture.login(app, "Avery")
    teammate, teammate_key = fixture.login(app, "Blake")
    outsider, _ = fixture.login(app, "Quinn")
    with open_board() as db, write(db):
        register(db, "T", "Tasks Board", manager_key)
        register(db, "QUIET", "Unprocessed sample", manager_key)
        register(db, "LAB", "Restricted sample", teammate_key)
        mark_private(db, "LAB", [manager_key, teammate_key])

    def health(project="T", client=manager, status=200):
        response = fixture.call(client, f"/api/v1/projects/{project}/extension-health", status=status)
        if status == 200:
            test.assertEqual(response.headers.get("Cache-Control"), "private, no-store")
            test.assertEqual(response.json["project"], project)
            return {item["extension_id"]: item for item in response.json["items"]}

    def expected(extension, count=0, at=None, state="never_reported"):
        return {"extension_id": extension, "state": state, "events_accepted": count, "last_report_at": at}

    health(client=app.test_client(), status=401)
    health(client=teammate, status=403)
    health("LAB", client=outsider, status=404)
    health("LAB", client=manager, status=403)
    test.assertEqual(health("LAB", client=teammate), {STATUS: expected(STATUS)})
    test.assertEqual(health(), {extension: expected(extension) for extension in (STATUS, EVENTS, STAMP_REVIEWS)})

    reads = []
    provider_result = (200, {}, {"state": "open"})

    def transport(request):
        reads.append(request.full_url)
        return provider_result

    def github_tick(**options):
        with open_board() as db:
            return refresh(db, GitHubReader(transport=transport), CONFIGURATION,
                           board_url=fixtures.ORIGIN + fixtures.BASE, **options)

    test.assertEqual(github_tick()["sources"], 0)
    test.assertEqual(reads, [])
    test.assertEqual(health()[EVENTS], expected(EVENTS))

    for number in (1, 2):
        fixture.action(manager, "create-task", {"title": f"Inspect sample {number}", "step": "Check the sample."})
        fixture.action(manager, "link-github", {"id": f"T-{number}", "github_url": PULL})
    first_at = "2030-04-01T17:00:00Z"
    with patch("tasks_core.timestamp", return_value=first_at):
        test.assertEqual(github_tick()["sources"], 1)
        stamp_reader.approvals.return_value = []
        empty = fixture.call(manager, STAMP_PATH, method="POST", json={"pull": PULL}).json
        test.assertEqual(empty["result"]["recorded"], 0)
        test.assertEqual(health(), {extension: expected(extension, at=first_at, state="current")
                                    for extension in (STATUS, EVENTS, STAMP_REVIEWS)})
    test.assertEqual(reads, ["https://api.github.com/repos/example/board/pulls/4"])
    test.assertEqual(health("QUIET"), {EVENTS: expected(EVENTS)})

    provider_result = (200, {}, {
        "state": "closed", "merged": True, "merge_commit_sha": "d" * 40, "merged_at": "2030-04-01T16:00:00Z",
    })
    evidence = "c" * 32
    stamp_reader.approvals.return_value = [Approval(
        evidence, f"https://stamp.build/s/fixture/github/example/board/pull/4/approvals/{evidence}/evidence",
        fixture.provider.people["Blake"]["sub"], fixtures.SERVER, "a" * 40, "b" * 40, False,
    )]
    accepted_at = "2030-04-01T17:10:00Z"
    retry_at = "2030-04-01T17:20:00Z"
    for at, recorded in ((accepted_at, 2), (retry_at, 0)):
        with patch("tasks_core.timestamp", return_value=at):
            test.assertEqual(github_tick()["errors"], [])
            result = fixture.call(manager, STAMP_PATH, method="POST", json={"pull": PULL}).json
            test.assertEqual(result["result"]["recorded"], recorded)
            test.assertEqual(health(), {
                STATUS: expected(STATUS, at=at, state="current"),
                EVENTS: expected(EVENTS, 2, at, "current"),
                STAMP_REVIEWS: expected(STAMP_REVIEWS, 2, at, "current"),
            })
    test.assertEqual(len(reads), 3)

    provider_result = (503, {}, {})
    stamp_reader.approvals.side_effect = RuntimeError("synthetic private diagnostic")
    with patch("tasks_core.timestamp", return_value="2030-04-01T18:20:00Z"):
        def defer(_):
            raise RefreshDeferred("fixture_budget")

        test.assertEqual(github_tick(require_reads=defer)["deferred"]["reason"], "fixture_budget")
        test.assertEqual(len(reads), 3)
        test.assertTrue(github_tick()["errors"])
        test.assertEqual(len(reads), 4)
        fixture.call(manager, STAMP_PATH, method="POST", json={"pull": PULL}, status=502)
        test.assertEqual(fixture.call(manager, STAMP_PATH).json["state"], "failing")
        test.assertEqual(health(), {
            STATUS: expected(STATUS, at=retry_at, state="stale"),
            EVENTS: expected(EVENTS, 2, retry_at, "stale"),
            STAMP_REVIEWS: expected(STAMP_REVIEWS, 2, retry_at, "stale"),
        })
        fixture.action(manager, "move-task", {"id": "T-2", "project": "QUIET"})
        test.assertEqual(health()[EVENTS], expected(EVENTS, 2, retry_at, "stale"))
        test.assertEqual(health("QUIET"), {EVENTS: expected(EVENTS)})


class ExtensionHealthTest(unittest.TestCase):
    def test_sqlite(self):
        fixture = fixtures.TasksServiceTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        stamp_reader = Mock()
        app = fixture.app(portal_reader=True, project_extensions=CONFIGURATION, stamp_reader=stamp_reader)
        replay_health(self, fixture, app, lambda: closing(open_sqlite(fixture.database)), stamp_reader)
