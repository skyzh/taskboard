"""Replay project-scoped bundled extension reporting without provider calls."""

from contextlib import closing
import unittest
from unittest.mock import Mock, patch

import test_tasks_service as fixtures
from tasks_extensions import EVENTS, STATUS, STAMP_REVIEWS, configuration
from tasks_github import GitHubReader, RefreshDeferred, ingest_linked_github
from tasks_github_extensions import refresh
from tasks_projects import register, resolve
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
PARTIAL_CONFIGURATION = configuration('''{
    "T": {"github-status": true},
    "MERGE": {"github-events": {"repository": "example/board"}},
    "CI": {"github-events": {"repository": "example/board", "merge": false, "ci_jobs": {}}}
}''')
MANUAL_CONFIGURATION = {**CONFIGURATION, "CI": PARTIAL_CONFIGURATION["CI"]}
DEPLOYMENT_CONFIGURATION = configuration('''{
    "T": {"github-events": {"repository": "example/board", "merge": false,
          "deployment": {"provider": "github", "environment": "production"}}}
}''')
PULL_API = "https://api.github.com/repos/example/board/pulls/4"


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


def link_projects_to_pull(fixture, app, open_board, other_projects):
    manager, key = fixture.login(app, "Avery")
    with open_board() as db, write(db):
        register(db, "T", "Tasks Board", key)
        for project in other_projects:
            register(db, project, project, key)
    for project in ("T", *other_projects):
        fixture.action(manager, "create-task", {"title": "Inspect sample", "step": "Check the sample.",
                                                "project": project})
        fixture.action(manager, "link-github", {"id": f"{project}-1", "github_url": PULL})
    return manager


def project_extension(fixture, manager, project, extension):
    rows = fixture.call(manager, f"/api/v1/projects/{project}/extension-health").json["items"]
    return next(row for row in rows if row["extension_id"] == extension)


def replay_partial_fetch(test, fixture, app, open_board):
    manager = link_projects_to_pull(fixture, app, open_board, ("MERGE", "CI"))
    reads = []
    check_runs = f"https://api.github.com/repos/example/board/commits/{'a' * 40}/check-runs?filter=all&per_page=100"

    def transport(request):
        reads.append(request.full_url)
        if request.full_url == PULL_API:
            return 200, {}, {"state": "open", "head": {"sha": "a" * 40}}
        return 503, {}, {}

    accepted_at = "2030-04-01T17:00:00Z"
    with patch("tasks_core.timestamp", return_value=accepted_at):
        with open_board() as db:
            result = refresh(db, GitHubReader(transport=transport), PARTIAL_CONFIGURATION,
                             board_url=fixtures.ORIGIN + fixtures.BASE)
        test.assertEqual(reads, [PULL_API, check_runs])
        test.assertEqual([error["error"] for error in result["errors"]], ["github_unavailable"])
        test.assertEqual(project_extension(fixture, manager, "T", STATUS)["last_report_at"], accepted_at)
        test.assertEqual(project_extension(fixture, manager, "MERGE", EVENTS)["last_report_at"], accepted_at)
        test.assertEqual(project_extension(fixture, manager, "CI", EVENTS)["state"], "never_reported")


def manual_reader():
    reads = []

    def transport(request):
        reads.append(request.full_url)
        if request.full_url == PULL_API:
            return 200, {}, {"state": "closed", "merged": True, "merge_commit_sha": "d" * 40,
                             "merged_at": "2030-04-01T16:00:00Z"}
        return 200, {}, []

    return GitHubReader(transport=transport), reads


def replay_manual_fetch(test, fixture, app, open_board, reads, *, storage_reader=None):
    manager = link_projects_to_pull(fixture, app, open_board, ("CI",))
    for at in ("2030-04-01T17:00:00Z", "2030-04-01T17:05:00Z"):
        with patch("tasks_core.timestamp", return_value=at):
            if storage_reader is None:
                result = fixture.action(manager, "fetch-github", {"id": "T-1"})
            else:
                with open_board() as db:
                    result = ingest_linked_github(db, resolve(db, "T-1"), storage_reader,
                                                  project_extensions=MANUAL_CONFIGURATION)
            test.assertEqual(result["errors"], [])
            test.assertEqual(project_extension(fixture, manager, "T", STATUS)["last_report_at"], at)
            events = project_extension(fixture, manager, "T", EVENTS)
            test.assertEqual((events["last_report_at"], events["events_accepted"]), (at, 1))
            test.assertEqual(project_extension(fixture, manager, "CI", EVENTS)["state"], "never_reported")
    test.assertEqual(reads, [
        "https://api.github.com/repos/example/board/issues/4/timeline?per_page=20&page=1",
        PULL_API + "/reviews?per_page=20&page=1", PULL_API,
    ] * 2)


def replay_deployment_health(test, fixture, app, open_board):
    manager, manager_key = fixture.login(app, "Avery")
    with open_board() as db, write(db):
        register(db, "T", "Taskboard", manager_key)
    fixture.action(manager, "create-task", {"title": "Verify the deployment", "step": "Check the release."})
    fixture.action(manager, "link-github", {"id": "T-1", "github_url": PULL})
    deployments = "https://api.github.com/repos/example/board/deployments?environment=production&per_page=1"
    statuses = "https://api.github.com/repos/example/board/deployments/1/statuses?per_page=1"
    merged = "a" * 40
    responses = {
        PULL_API: (200, {}, {"state": "closed", "merged": True, "merge_commit_sha": merged,
                             "merged_at": "2030-04-01T16:00:00Z"}),
        deployments: (200, {}, [{"id": 1, "sha": merged, "environment": "production"}]),
        statuses: (200, {}, [{"state": "success", "environment": "production",
                             "created_at": "2030-04-01T16:10:00Z"}]),
    }
    requests = []

    def transport(request):
        requests.append(request.full_url)
        return responses[request.full_url]

    def tick(at, urls):
        requests.clear()
        with patch("tasks_core.timestamp", return_value=at):
            with open_board() as db:
                result = refresh(db, GitHubReader(transport=transport), DEPLOYMENT_CONFIGURATION,
                                 board_url=fixtures.ORIGIN + fixtures.BASE)
            health = project_extension(fixture, manager, "T", EVENTS)
        test.assertEqual(requests, urls)
        return result, health

    first = "2030-04-01T17:00:00Z"
    result, health = tick(first, [PULL_API, deployments, statuses])
    test.assertEqual((result["deployments"], result["errors"]), (1, []))
    test.assertEqual((health["last_report_at"], health["events_accepted"], health["state"]), (first, 1, "current"))

    responses[deployments] = (503, {}, {})
    failed, health = tick("2030-04-01T18:15:00Z", [PULL_API, deployments])
    test.assertEqual(failed["errors"], [{"project": "T", "error": "github_unavailable"}])
    test.assertEqual((health["last_report_at"], health["events_accepted"], health["state"]), (first, 1, "stale"))

    responses[deployments] = (200, {}, [])
    recovered = "2030-04-01T18:30:00Z"
    result, health = tick(recovered, [PULL_API, deployments])
    test.assertEqual((result["deployments"], result["errors"]), (0, []))
    test.assertEqual((health["last_report_at"], health["events_accepted"], health["state"]), (recovered, 1, "current"))


class ExtensionHealthTest(unittest.TestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest()
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)

    def open_board(self):
        return closing(open_sqlite(self.board.database))

    def test_sqlite(self):
        stamp_reader = Mock()
        app = self.board.app(portal_reader=True, project_extensions=CONFIGURATION, stamp_reader=stamp_reader)
        replay_health(self, self.board, app, self.open_board, stamp_reader)

    def test_partial_github_refresh(self):
        app = self.board.app(portal_reader=True, project_extensions=PARTIAL_CONFIGURATION)
        replay_partial_fetch(self, self.board, app, self.open_board)

    def test_manual_github_refresh(self):
        reader, reads = manual_reader()
        app = self.board.app(github=reader, portal_reader=True, project_extensions=MANUAL_CONFIGURATION)
        replay_manual_fetch(self, self.board, app, self.open_board, reads)

    def test_deployment_health(self):
        app = self.board.app(portal_reader=True, project_extensions=DEPLOYMENT_CONFIGURATION)
        replay_deployment_health(self, self.board, app, self.open_board)
