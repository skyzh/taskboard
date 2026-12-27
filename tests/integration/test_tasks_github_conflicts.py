"""Exercise optional PR conflict updates through the existing GitHub refresh."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import json
from threading import Event
from unittest.mock import patch

from tasks_extensions import EVENTS, configuration
from tasks_github import GitHubReader
from tasks_github_extensions import refresh
from tasks_projects import register
from tasks_ring1 import mark_private
from tasks_storage import write
from test_tasks_github_webhooks import SECRETS, deliver
import test_tasks_service as fixtures


PULL = "https://github.com/example/board/pull/4"
API = "https://api.github.com/repos/example/board/"
METADATA = API + "pulls/4"
HEAD = "a" * 40
PREFERENCE = "/api/v1/notifications/preferences/watched-ack"
INBOX = "/api/v1/notifications/inbox"


def project_rules(**settings):
    return {EVENTS: {"repository": "example/board", "merge": False, **settings}}


CONFIGURATION = configuration(json.dumps({
    "T": project_rules(report_conflicts=False, activity={"commented": {}}, ci_jobs={}),
    "LAB": project_rules(),
    "HIDDEN": project_rules(report_conflicts=True),
}))


def link_ticket(fixture, client, project, pull=PULL):
    created = fixture.action(client, "create-task", {
        "project": project, "title": "Check sample PR", "step": "Check the branch.",
    })
    ticket = created["receipt"].split()[0]
    fixture.action(client, "link-reference", {"id": ticket, "label": "Sample PR", "url": pull})
    return ticket


def replay_pull_conflicts(test, fixture, app, open_board):
    owner, owner_id = fixture.login(app, "Avery")
    member, member_id = fixture.login(app, "Blake")
    outsider, _ = fixture.login(app, "Sam")
    with open_board() as db, write(db):
        register(db, "LAB", "Fictional lab", member_id)
        register(db, "HIDDEN", "Fictional restricted project", member_id)
        mark_private(db, "HIDDEN", [member_id])
    membership = "/api/v1/projects/HIDDEN/ring1"
    watcher = "watcher:HIDDEN:github-events"
    choices = fixture.call(member, membership).json["choices"]
    test.assertIn(watcher, [row["id"] for row in choices])
    fixture.call(member, membership, method="PUT", json={"principal": "watcher:T:github-events", "allowed": True}, status=404)
    fixture.call(member, membership, method="PUT", json={"principal": watcher, "allowed": True})
    ticket = link_ticket(fixture, owner, "T")
    lab_ticket = link_ticket(fixture, member, "LAB")
    hidden_ticket = link_ticket(fixture, member, "HIDDEN")
    before = fixture.task_event(owner, ticket)
    disabled = {project: CONFIGURATION[project] for project in ("T", "LAB")}
    enabled = {**CONFIGURATION, "T": {EVENTS: replace(CONFIGURATION["T"][EVENTS], report_conflicts=True)}}

    def tick(mergeable, *, active=enabled, branch="main", state="open"):
        calls = []
        reservations = []

        def transport(request):
            calls.append(request.full_url)
            if request.full_url == METADATA:
                return 200, {}, {"state": state, "merged": False, "mergeable": mergeable,
                                 "base": {"ref": branch}, "head": {"sha": HEAD}}
            if request.full_url == API + f"commits/{HEAD}/check-runs?filter=all&per_page=100":
                return 200, {}, {"check_runs": []}
            return 200, {}, []

        with open_board() as db:
            result = refresh(db, GitHubReader(transport=transport), active,
                             board_url=fixtures.ORIGIN + fixtures.BASE, require_reads=reservations.append)
        test.assertEqual(result["errors"], [])
        test.assertEqual(calls, [
            API + "issues/4/timeline?per_page=20&page=1", API + "pulls/4/reviews?per_page=20&page=1",
            METADATA, API + f"commits/{HEAD}/check-runs?filter=all&per_page=100",
        ])
        test.assertEqual(reservations, [8])
        return result["activity"]

    def outcomes(client, ticket):
        events = fixture.call(client, f"/api/v1/tasks/{ticket}/activity").json["items"]
        return [row for row in events if row["context"].get("github_event") == "pull-conflict"]

    def updates(client, view="updates"):
        return fixture.call(client, INBOX, query_string={"view": view, "scope": "all"}).json["items"]

    test.assertEqual(tick(True, active=disabled), 0)
    test.assertEqual(tick(False, active=disabled), 0)
    with open_board() as db:
        test.assertEqual(db.execute("SELECT COUNT(*) FROM github_pull_conflicts").fetchone()[0], 0)
    test.assertEqual(updates(owner), [])
    test.assertEqual(tick(False), 0)  # No historical alert when the project opts in.
    test.assertEqual(tick(True), 0)
    test.assertEqual(tick(None), 0)
    test.assertEqual(tick(False), 2)  # Same source, two opted-in projects.
    test.assertEqual(tick(False), 0)
    test.assertEqual(tick(None), 0)
    test.assertEqual(tick(False), 0)
    first, = outcomes(owner, ticket)
    restricted, = outcomes(member, hidden_ticket)
    test.assertEqual(restricted["actor"], watcher)
    test.assertEqual(first["actor"], "watcher:T:github-events")
    test.assertEqual(outcomes(member, lab_ticket), [])
    fixture.call(outsider, f"/api/v1/tasks/{hidden_ticket}/activity", status=404)
    test.assertEqual(first["note"], "Pull request #4 now conflicts with main. Update the branch to resolve it.")
    test.assertEqual(first["links"], [{"label": "GitHub pull request", "url": PULL, "unavailable": False}])
    test.assertEqual([row["id"] for row in updates(owner)], [first["id"]])
    test.assertEqual([row["id"] for row in updates(member)], [restricted["id"]])
    test.assertEqual(updates(outsider), [])
    test.assertEqual([row for row in updates(owner, "actionable") if row["id"] == first["id"]], [])
    fixture.call(owner, PREFERENCE, method="POST", json={"enabled": True})
    test.assertEqual([row["id"] for row in updates(owner, "actionable") if row["id"] == first["id"]], [first["id"]])
    fixture.call(outsider, f"/api/v1/notifications/watched/{first['id']}/acknowledge", method="POST", status=404)
    fixture.call(owner, f"/api/v1/notifications/watched/{first['id']}/acknowledge", method="POST")
    test.assertEqual(updates(owner), [])
    test.assertEqual(fixture.task_event(owner, ticket), before)

    test.assertEqual(tick(True), 0)
    test.assertEqual(tick(False, branch=None), 0)
    test.assertEqual(tick("false"), 0)
    test.assertEqual(tick(False), 2)
    test.assertEqual(tick(False, branch="feature"), 0)
    test.assertEqual(tick(False), 0)  # Returning to main starts a new baseline.
    test.assertEqual(tick(True), 0)
    test.assertEqual(tick(False, state="closed"), 0)
    test.assertEqual(tick(False), 0)  # A reopened pull request also starts a new baseline.
    test.assertEqual(tick(True), 0)
    test.assertEqual(tick(False), 2)
    test.assertEqual(len(outcomes(owner, ticket)), 3)
    test.assertEqual([row["id"] for row in updates(owner)], [row["id"] for row in outcomes(owner, ticket)[:2]])
    with open_board() as db:
        states = db.execute("SELECT project, state, episode FROM github_pull_conflicts ORDER BY project").fetchall()
        test.assertEqual([tuple(row) for row in states], [("HIDDEN", "conflict", 3), ("T", "conflict", 3)])
        test.assertEqual(db.execute("SELECT COUNT(*) FROM inbox_wake_members").fetchone()[0], 0)
        test.assertEqual(db.execute("SELECT COUNT(*) FROM extension_notifications WHERE recipient = ?", (owner_id,))
                         .fetchone()[0], 3)


def replay_overlapping_pull_conflicts(test, fixture, app, open_board):
    configured = configuration(json.dumps({"T": project_rules(report_conflicts=True)}))
    owner, _ = fixture.login(app, "Avery")
    ticket = link_ticket(fixture, owner, "T")
    earlier_started = Event()
    release_earlier = Event()
    second = 1_798_000_000_000_000_000

    def tick(mergeable, *, delay=False):
        reads, reservations = [], []

        def transport(request):
            reads.append(request.full_url)
            if delay:
                earlier_started.set()
                if not release_earlier.wait(5):
                    raise RuntimeError("Timed out waiting to release the earlier fixture response.")
            return 200, {}, {"state": "open", "base": {"ref": "main"}, "mergeable": mergeable}

        with open_board() as db:
            result = refresh(db, GitHubReader(transport=transport), configured,
                             board_url=fixtures.ORIGIN + fixtures.BASE, require_reads=reservations.append)
        test.assertEqual(result["errors"], [])
        test.assertEqual((reads, reservations), ([METADATA], [1]))
        return result["activity"]

    def saved():
        with open_board() as db:
            return tuple(db.execute("SELECT state, episode, read_started_ns FROM github_pull_conflicts").fetchone())

    def cues():
        page = fixture.call(owner, INBOX, query_string={"view": "updates"}).json["items"]
        return [row["id"] for row in page if row["item"]["task_key"] == ticket]

    with (ThreadPoolExecutor(max_workers=1) as executor,
          patch("tasks_github_extensions.time_ns", side_effect=range(second + 1, second + 8))):
        test.assertEqual(tick(True), 0)
        earlier = executor.submit(tick, True, delay=True)
        try:
            test.assertTrue(earlier_started.wait(5))
            test.assertEqual(tick(False), 1)
        finally:
            release_earlier.set()
        test.assertEqual(earlier.result(timeout=5), 0)
        test.assertEqual(tick(False), 0)
        test.assertEqual(len(cues()), 1)
        test.assertEqual(saved(), ("conflict", 1, second + 4))

        test.assertEqual(tick(None), 0)
        test.assertEqual(saved(), ("conflict", 1, second + 4))
        test.assertEqual(tick(True), 0)
        test.assertEqual(tick(False), 1)
        test.assertEqual(len(cues()), 2)
        test.assertEqual(saved(), ("conflict", 2, second + 7))


class GitHubConflictsTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)

    def open_board(self):
        return closing(self.board.connect())

    def test_pull_conflicts_respect_current_scope_and_request_budget(self):
        replay_pull_conflicts(self, self.board, self.board.app(portal_reader=True, project_extensions=CONFIGURATION),
                              self.open_board)

    def test_older_response_cannot_rearm_a_conflict(self):
        replay_overlapping_pull_conflicts(self, self.board, self.board.app(portal_reader=True), self.open_board)

    def webhook_transition(self, *, overlap):
        rules = {
            "T": project_rules(report_conflicts=True), "LAB": project_rules(report_conflicts=True),
        }
        if overlap:
            rules["OFF"] = project_rules(report_conflicts=False)
        configured = configuration(json.dumps(rules))
        app = self.board.app(portal_reader=True, project_extensions=configured, github_webhook_secrets=SECRETS)
        owner, owner_id = self.board.login(app, "Avery")
        with self.open_board() as db, write(db):
            register(db, "LAB", "Fictional Lab", owner_id)
            if overlap:
                register(db, "OFF", "Disabled", owner_id)
        tickets = {project: link_ticket(self.board, owner, project) for project in rules}
        calls = []

        def tick(mergeable):
            def transport(request):
                calls.append(request.full_url)
                return 200, {}, {"state": "open", "base": {"ref": "main"}, "mergeable": mergeable}

            with self.open_board() as db:
                return refresh(db, GitHubReader(transport=transport), configured,
                               board_url=fixtures.ORIGIN + fixtures.BASE)

        # The scheduler compares the previous full read with the new link at
        # second precision. Leave the conflict reader's nanosecond clock alone.
        baseline = "2026-12-01T12:00:00Z"
        with patch("tasks_core.timestamp", return_value=baseline):
            self.assertEqual(tick(True)["activity"], 0)
        self.assertEqual(calls, [METADATA])
        linked = "2026-12-01T12:00:01Z" if overlap else baseline
        with patch("tasks_core.timestamp", return_value=linked):
            link_ticket(self.board, owner, "T", "https://github.com/example/board/pull/5")
        pull = {"repository": {"full_name": "example/board"}, "action": "synchronize", "number": 4,
                "pull_request": {"number": 4, "head": {"sha": HEAD}}}
        self.assertEqual(deliver(self.board, app.test_client(), "pull_request", pull, 1),
                         {"duplicate": False, "queued": 1})
        self.assertEqual(deliver(self.board, app.test_client(), "pull_request", pull, 1, status=200),
                         {"duplicate": True, "queued": 0})
        calls.clear()
        return tick, calls, tickets

    def test_webhook_scoped_transition_does_not_consume_another_projects_observation(self):
        tick, calls, _ = self.webhook_transition(overlap=False)
        with patch("tasks_github_extensions._BATCH_SIZE", 2):
            self.assertEqual(tick(False)["activity"], 1)
        self.assertEqual(calls, [METADATA, API + "pulls/5"])
        with self.open_board() as db:
            project_states = db.execute("SELECT project, state FROM github_pull_conflicts WHERE source_id = "
                                        "(SELECT id FROM sources WHERE target = ?) ORDER BY project", (PULL,))
            self.assertEqual([tuple(row) for row in project_states], [("LAB", "clean"), ("T", "conflict")])
        self.assertEqual(tick(False)["activity"], 1)
        self.assertEqual(tick(False)["activity"], 0)

    def test_webhook_overlaps_scheduled_conflict_read(self):
        tick, calls, tickets = self.webhook_transition(overlap=True)
        with self.open_board() as db:
            before = db.execute("SELECT MAX(id) FROM events").fetchone()[0]
        with patch("tasks_github_extensions._BATCH_SIZE", 2):
            self.assertEqual(tick(False)["activity"], 2)
        self.assertEqual(calls, [METADATA])
        self.assertEqual(tick(False)["activity"], 0)
        self.assertEqual(tick(False)["activity"], 0)
        with self.open_board() as db:
            logs = db.execute("""
                SELECT tasks.project_prefix, COALESCE(tasks.project_number, tasks.id), events.action,
                       json_extract(events.context, '$.github_source')
                FROM events JOIN tasks ON events.task_id = tasks.id
                WHERE events.id > ? ORDER BY tasks.project_prefix
            """, (before,))
            self.assertEqual([(f"{project}-{number}", action, source) for project, number, action, source in logs],
                             [(tickets["LAB"], "log", PULL), (tickets["T"], "log", PULL)])

    def test_conflict_rule_only_accepts_a_boolean(self):
        with self.assertRaisesRegex(ValueError, "Use true or false for GitHub conflict reporting"):
            configuration(json.dumps({"T": project_rules(report_conflicts="true")}))
