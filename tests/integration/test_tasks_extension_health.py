"""Replay project-scoped extension reporting without provider calls."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import test_tasks_service as fixtures
from taskboard_server.external_agents import REPORT_EXTENSION_HEALTH
from tasks_extensions import EVENTS, STATUS, STAMP_REVIEWS, configuration
from github_merge_fixture import merged_event, merged_pull
from tasks_github import GitHubReader, RefreshDeferred, ingest_linked_github
from tasks_github_extensions import refresh
from tasks_projects import register, resolve
from tasks_ring1 import mark_private
from tasks_stamp import Approval
from tasks_storage import write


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
TIMELINE_API = "https://api.github.com/repos/example/board/issues/4/timeline?per_page=20&page=1"
MERGED_AT = "2030-04-01T16:00:00Z"
PULL_API = "https://api.github.com/repos/example/board/pulls/4"


def replay_external_health(test, fixture, app, open_board):
    manager, manager_key = fixture.login(app, "Sam")
    viewer, viewer_key = fixture.login(app, "Blake")
    external = app.test_client()
    with open_board() as db, write(db):
        register(db, "T", "Fictional team", manager_key)
        register(db, "LAB", "Restricted lab", viewer_key)
        mark_private(db, "LAB", [viewer_key])

    pilot = "/api/v1/external-agents"
    report_path = f"{pilot}/actions/{REPORT_EXTENSION_HEALTH}"
    health_path = "/api/v1/projects/T/extension-health"

    def claim(approval):
        session = fixture.call(external, pilot + "/claim", method="POST", json={"claim": approval["claim"]}).json
        return {"Authorization": "Bearer " + session["token"]}

    def enroll(actions):
        enrollment = fixture.call(manager, pilot, method="POST", status=201, json={
            "project": "T", "name": "Fictional watcher", "actions": actions,
        }).json
        return enrollment, claim(enrollment)

    enrollment, headers = enroll([REPORT_EXTENSION_HEALTH])
    _, other_headers = enroll(["watcher-config"])
    principal = enrollment["principal"]

    def health():
        return fixture.call(manager, health_path).json["items"]

    def report(sequence, count, *, status=200, grant=headers, **extra):
        return fixture.call(external, report_path, method="POST", status=status, headers=grant,
                            json={"sequence": sequence, "events_reported": count, **extra}).json

    def receipt(sequence, count):
        return {"project": "T", "extension_id": principal, "sequence": sequence, "events_reported": count}

    test.assertEqual(health(), [{"extension_id": principal, "state": "never_reported",
                                "last_report_at": None, "events_accepted": 0}])
    fixture.call(external, health_path, headers=headers, status=401)
    fixture.action(external, "project-extension-health", headers=headers, query_string={"project": "T"}, status=401)
    fixture.call(viewer, health_path, status=403)
    fixture.call(manager, "/api/v1/projects/LAB/extension-health", status=404)
    test.assertEqual(fixture.call(viewer, "/api/v1/projects/LAB/extension-health").json["items"], [])
    report(1, 0, status=401, grant={})
    report(1, 0, status=403, grant=other_headers)
    report(1, 0, status=400, project="LAB")
    report(1, 0, status=400, extension_id="github-status")
    report(1, 0, status=400, last_report_at="2000-01-01T00:00:00Z")
    for sequence, count in [(True, 0), (0, 0), (2**63, 0), (1, False), (1, -1), (1, 2**63)]:
        report(sequence, count, status=400)

    now = datetime.now(timezone.utc)
    with patch("tasks_core.timestamp", return_value=now.isoformat()):
        test.assertEqual(report(1, 0), receipt(1, 0))
        test.assertEqual(health()[0]["state"], "current")
        test.assertEqual(health()[0]["last_report_at"], now.isoformat())
    later = now + timedelta(seconds=10)
    with patch("tasks_core.timestamp", return_value=later.isoformat()):
        test.assertEqual(report(1, 0), receipt(1, 0))
        test.assertEqual(health()[0]["last_report_at"], now.isoformat())
        report(1, 4, status=409)
        test.assertEqual(report(3, 4), receipt(3, 4))
        report(2, 10, status=409)
        report(4, 3, status=409)
        test.assertEqual(health()[0], {"extension_id": principal, "state": "current",
                                       "last_report_at": later.isoformat(), "events_accepted": 4})

    with patch("tasks_core.timestamp", return_value=(later + timedelta(hours=1)).isoformat()):
        test.assertEqual(health()[0]["state"], "stale")
    enrollment_path = pilot + "/" + enrollment["id"]
    replacement = claim(fixture.call(manager, enrollment_path + "/claim", method="POST").json)
    with patch("tasks_core.timestamp", return_value=(later + timedelta(seconds=10)).isoformat()):
        report(4, 4, status=401)
        test.assertEqual(report(4, 4, grant=replacement), receipt(4, 4))
        test.assertEqual(health()[0]["last_report_at"], (later + timedelta(seconds=10)).isoformat())
    fixture.call(manager, enrollment_path, method="DELETE")
    report(5, 5, status=401, grant=replacement)
    test.assertEqual(health()[0]["events_accepted"], 4)


def replay_health(test, fixture, app, open_board, stamp_reader):
    manager, manager_key = fixture.login(app, "Avery")
    teammate, teammate_key = fixture.login(app, "Blake")
    fixture.provider.people["Casey"] = {
        **fixture.provider.people["Blake"],
        "sub": "00000000-0000-0000-0000-000000000044", "preferred_username": "casey", "name": "Casey",
    }
    outsider, _ = fixture.login(app, "Casey")
    human, _ = fixture.login(app, "Quinn")
    with open_board() as db, write(db):
        register(db, "T", "Taskboard", manager_key)
        register(db, "QUIET", "Unprocessed sample", manager_key)
        register(db, "LAB", "Restricted sample", teammate_key)
        mark_private(db, "LAB", [manager_key, teammate_key])

    def health(project="T", client=manager, status=200):
        response = fixture.call(client, f"/api/v1/projects/{project}/extension-health", status=status)
        signed = fixture.call(client, "/api/v1/raft/project-extension-health", status=status,
                              query_string={"project": project})
        test.assertIn("no-store", signed.headers["Cache-Control"])
        test.assertEqual(response.json, {key: value for key, value in signed.json.items() if key != "next_step"})
        if status == 200:
            test.assertEqual(response.headers.get("Cache-Control"), "private, no-store")
            test.assertEqual(response.json["project"], project)
            return {item["extension_id"]: item for item in response.json["items"]}

    def expected(extension, count=0, at=None, state="never_reported"):
        return {"extension_id": extension, "state": state, "events_accepted": count, "last_report_at": at}

    health(client=app.test_client(), status=401)
    health(client=teammate, status=403)
    fixture.call(human, "/api/v1/projects/LAB/extension-health", status=404)
    health("LAB", client=outsider, status=404)
    health("LAB", client=manager, status=403)
    test.assertEqual(health("LAB", client=teammate), {STATUS: expected(STATUS)})
    test.assertEqual(health(), {extension: expected(extension) for extension in (STATUS, EVENTS, STAMP_REVIEWS)})

    reads = []
    provider_result = (200, {}, {"state": "open"})

    def transport(request):
        reads.append(request.full_url)
        if request.full_url == TIMELINE_API:
            return 200, {}, [merged_event("d" * 40, MERGED_AT)]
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

    provider_result = (200, {}, merged_pull(4, MERGED_AT))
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
    test.assertEqual(len(reads), 5)

    provider_result = (503, {}, {})
    stamp_reader.approvals.side_effect = RuntimeError("synthetic private diagnostic")
    with patch("tasks_core.timestamp", return_value="2030-04-01T18:20:00Z"):
        def defer(_):
            raise RefreshDeferred("fixture_budget")

        test.assertEqual(github_tick(require_reads=defer)["deferred"]["reason"], "fixture_budget")
        test.assertEqual(len(reads), 5)
        test.assertTrue(github_tick()["errors"])
        test.assertEqual(len(reads), 6)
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
        register(db, "T", "Taskboard", key)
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
            return 200, {}, merged_pull(4, MERGED_AT)
        if request.full_url == TIMELINE_API:
            return 200, {}, [merged_event("d" * 40, MERGED_AT)]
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
        PULL_API: (200, {}, merged_pull(4, MERGED_AT)),
        TIMELINE_API: (200, {}, [merged_event(merged, MERGED_AT)]),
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
    result, health = tick(first, [PULL_API, TIMELINE_API, deployments, statuses])
    test.assertEqual((result["deployments"], result["errors"]), (1, []))
    test.assertEqual((health["last_report_at"], health["events_accepted"], health["state"]), (first, 1, "current"))

    responses[deployments] = (503, {}, {})
    failed, health = tick("2030-04-01T18:15:00Z", [PULL_API, TIMELINE_API, deployments])
    test.assertEqual(failed["errors"], [{"project": "T", "error": "github_unavailable"}])
    test.assertEqual((health["last_report_at"], health["events_accepted"], health["state"]), (first, 1, "stale"))

    responses[deployments] = (200, {}, [])
    recovered = "2030-04-01T18:30:00Z"
    result, health = tick(recovered, [PULL_API, TIMELINE_API, deployments])
    test.assertEqual((result["deployments"], result["errors"]), (0, []))
    test.assertEqual((health["last_report_at"], health["events_accepted"], health["state"]), (recovered, 1, "current"))


class ExtensionHealthTest(fixtures.BackendTestCase):
    sqlite_only = {
        "test_manual_github_refresh": "The in-process GitHub reader is supported only by the SQLite service.",
    }

    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)

    def open_board(self):
        return closing(self.board.connect())

    def test_signed_workflow(self):
        stamp_reader = Mock()
        app = self.board.app(portal_reader=True, project_extensions=CONFIGURATION, stamp_reader=stamp_reader)
        replay_health(self, self.board, app, self.open_board, stamp_reader)

    def test_external_extension_health(self):
        app = self.board.app(portal_reader=True, external_agent_pilot=True,
                             project_admin_subject=self.board.provider.people["Sam"]["sub"])
        replay_external_health(self, self.board, app, self.open_board)

    def test_network_fallback_does_not_inherit_extension_manager_access(self):
        subject = self.board.provider.people["Sam"]["sub"]
        app = self.board.app(portal_reader=True, personal_agent_tailnet_subject=subject)
        manager, key = self.board.login(app, "Sam")
        with self.open_board() as db, write(db):
            register(db, "T", "Taskboard", key)
        browser_path = "/api/v1/projects/T/extension-health"
        self.board.call(manager, browser_path)

        anonymous = app.test_client()
        headers = {"X-Taskboard-Personal-Agent": "1", "X-Portal-Auth-Method": "tailscale"}
        context = self.board.action(anonymous, "context", headers=headers)
        self.assertEqual((context["actor"]["id"], context["personal_agent_access"]), (key, "tailnet"))
        self.board.call(anonymous, browser_path, headers=headers, status=403)
        self.board.action(anonymous, "project-extension-health", query_string={"project": "T"},
                          headers=headers, status=403)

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
