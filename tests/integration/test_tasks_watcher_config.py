"""Replay signed watcher settings and project-scoped applied revisions."""

from contextlib import closing
import unittest

from tasks_extensions import EVENTS, configuration
from tasks_github import GitHubReader
from tasks_github_extensions import refresh
from tasks_projects import register
from tasks_ring1 import mark_private
from tasks_storage import open_sqlite, write
from test_tasks_github_conflicts import HEAD, METADATA, link_ticket
import test_tasks_service as fixtures


PROJECT_API = "/api/v1/projects"
CONFIG = PROJECT_API + "/T/watcher-config"
HEALTH = PROJECT_API + "/T/extension-health"
PILOT = "/api/v1/external-agents"
DEFAULTS = {
    "report_conflicts": False, "batch_window_seconds": 0,
    "ci_mode": "individual", "pending_threshold_seconds": 3600,
}
OPERATIONS = {**DEFAULTS, "batch_window_seconds": 60, "ci_mode": "summary", "pending_threshold_seconds": 7200}
BUNDLED = configuration('''{
    "T": {"github-events": {"repository": "example/board"}},
    "LAB": {"github-events": {"repository": "example/board", "report_conflicts": true}}
}''')


def replay_settings(test, board, app, open_board):
    manager, manager_key = board.login(app, "Sam")
    viewer, viewer_key = board.login(app, "Blake")
    anonymous = app.test_client()
    with open_board() as db, write(db):
        register(db, "T", "Tasks Board", manager_key)
        register(db, "LAB", "Restricted fixture", viewer_key)
        mark_private(db, "LAB", [viewer_key])

    def read(client=manager, path=CONFIG, status=200):
        return board.call(client, path, status=status).get_json()

    def save(revision, settings, client=manager, status=200, **options):
        return board.call(client, CONFIG, method="PUT", status=status, **options,
                          json={"expected_revision": revision, "settings": settings}).get_json()

    base = {"project": "T", "editable": True, "revision": 0, "settings": DEFAULTS}
    test.assertEqual(read(), base)
    test.assertEqual(read(viewer), {**base, "editable": False})
    read(anonymous, status=401)
    read(manager, PROJECT_API + "/LAB/watcher-config", status=404)
    lab = read(viewer, PROJECT_API + "/LAB/watcher-config")
    test.assertEqual(lab["settings"], {**DEFAULTS, "report_conflicts": True})
    test.assertEqual(lab["revision"], 0)

    save(0, OPERATIONS, client=viewer, status=403)
    save(0, OPERATIONS, headers={"Origin": "https://example.invalid"}, status=403)
    for revision, settings in (
        (False, OPERATIONS), (-1, OPERATIONS), (0, {}), (0, {**OPERATIONS, "repository": "other/repo"}),
        (0, {**OPERATIONS, "batch_window_seconds": True}), (0, {**OPERATIONS, "batch_window_seconds": 3601}),
        (0, {**OPERATIONS, "pending_threshold_seconds": 59}), (0, {**OPERATIONS, "ci_mode": "unknown"}),
        (0, {**OPERATIONS, "report_conflicts": "false"}),
    ):
        save(revision, settings, status=400)
    test.assertEqual(read(), base)
    test.assertEqual(save(0, DEFAULTS), base)
    saved = {**base, "revision": 1, "settings": OPERATIONS}
    test.assertEqual(save(0, OPERATIONS), saved)
    test.assertEqual(save(1, OPERATIONS), saved)
    save(0, DEFAULTS, status=409)
    test.assertEqual(read(), saved)
    test.assertEqual(read(viewer), {**saved, "editable": False})
    test.assertEqual(save(1, DEFAULTS), {**base, "revision": 2})
    test.assertEqual(read(viewer, PROJECT_API + "/LAB/watcher-config"), lab)
    with open_board() as db:
        events = db.execute(
            "SELECT actor, record_id FROM audit_events WHERE operation = 'set-project-watcher-config' ORDER BY id",
        ).fetchall()
        test.assertEqual([tuple(row) for row in events], [(manager_key, "T"), (manager_key, "T")])
    return manager


def replay_bundled_revision(test, board, app, open_board):
    manager, manager_key = board.login(app, "Avery")
    with open_board() as db, write(db):
        register(db, "T", "Tasks Board", manager_key)
    link_ticket(board, manager, "T")
    requests = []
    mergeable = True

    def transport(request):
        requests.append(request.full_url)
        return 200, {}, {"state": "open", "mergeable": mergeable, "base": {"ref": "main"}, "head": {"sha": HEAD}}

    def tick(added):
        with open_board() as db:
            result = refresh(db, GitHubReader(transport=transport), BUNDLED, board_url=fixtures.ORIGIN + fixtures.BASE)
        test.assertEqual(result["errors"], [])
        test.assertEqual(result["activity"], added)
        test.assertEqual(requests, [METADATA])
        requests.clear()
        return board.call(manager, HEALTH).json["items"][0]

    def save(revision, settings):
        board.call(manager, CONFIG, method="PUT", json={"expected_revision": revision, "settings": settings})

    test.assertNotIn("applied_config_revision", tick(0))
    with open_board() as db:
        test.assertEqual(db.execute("SELECT COUNT(*) FROM github_pull_conflicts").fetchone()[0], 0)
    save(0, {**DEFAULTS, "report_conflicts": True})
    test.assertEqual(tick(0)["applied_config_revision"], 1)
    mergeable = False
    test.assertEqual(tick(1)["applied_config_revision"], 1)
    save(1, OPERATIONS)
    # Grouping config is saved, but this refresh does not apply it yet.
    test.assertEqual(tick(0)["applied_config_revision"], 1)
    save(2, DEFAULTS)
    test.assertEqual(tick(0)["applied_config_revision"], 3)


def replay_enrolled_watcher(test, board, app, open_board):
    manager = replay_settings(test, board, app, open_board)
    anonymous = app.test_client()

    def enroll(actions, status=201):
        return board.call(manager, PILOT, method="POST", status=status, json={
            "project": "T", "name": "Fictional watcher", "actions": actions,
        }).json

    def claim(enrollment):
        session = board.call(anonymous, PILOT + "/claim", method="POST", json={"claim": enrollment["claim"]}).json
        return {"Authorization": "Bearer " + session["token"]}

    enroll(["report-watcher-config"], status=400)
    reader = claim(enroll(["watcher-config"]))
    enrollment = enroll(["watcher-config", "report-watcher-config"])
    reporter = claim(enrollment)
    external_get = PILOT + "/actions/watcher-config"
    external_report = PILOT + "/actions/report-watcher-config"
    test.assertEqual(board.call(anonymous, external_get, headers=reporter).json, {
        "project": "T", "editable": False, "revision": 2, "settings": DEFAULTS,
    })
    board.call(anonymous, external_get, headers=reporter, query_string={"project": "LAB"}, status=400)
    board.call(manager, CONFIG, headers=reporter, status=401)

    def report(revision, status=200, headers=reporter, **fields):
        return board.call(anonymous, external_report, method="POST", headers=headers,
                          json={"revision": revision, **fields}, status=status).json

    report(2, status=403, headers=reader)
    report(3, status=409)
    report(2, status=400, project="LAB")
    report("2", status=400)
    test.assertEqual(report(2), {"project": "T", "reported_revision": 2})
    report(1)
    rows = {item["extension_id"]: item for item in board.call(manager, HEALTH).json["items"]}
    health = rows[enrollment["principal"]]
    test.assertEqual((health["applied_config_revision"], health["state"], health["events_accepted"]), (2, "current", 0))
    test.assertNotIn("applied_config_revision", rows[EVENTS])
    board.call(manager, PILOT + "/" + enrollment["id"], method="DELETE")
    report(2, status=401)


def replay_health_upgrade(test, open_app, open_board):
    open_app()
    at = "2030-04-01T17:00:00Z"
    with open_board() as db, write(db):
        db.execute("ALTER TABLE extension_health DROP COLUMN applied_config_revision")
        db.execute("INSERT INTO extension_health VALUES (?, ?, ?, ?)", ("T", EVENTS, 3, at))
    open_app()
    with open_board() as db:
        row = db.execute("SELECT events_accepted, last_report_at, applied_config_revision FROM extension_health").fetchone()
        test.assertEqual(tuple(row), (3, at, None))


class WatcherConfigTest(unittest.TestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest()
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)

    def open_board(self):
        return closing(open_sqlite(self.board.database))

    def test_bundled_refresh_uses_saved_revision(self):
        app = self.board.app(portal_reader=True, project_extensions=BUNDLED)
        replay_bundled_revision(self, self.board, app, self.open_board)

    def test_signed_settings_and_enrolled_watcher(self):
        app = self.board.app(portal_reader=True, project_extensions=BUNDLED, external_agent_pilot=True,
                             project_admin_subject=self.board.provider.people["Sam"]["sub"])
        replay_enrolled_watcher(self, self.board, app, self.open_board)
        self.board.provider = fixtures.FixtureRaft()
        reopened = self.board.app(portal_reader=True, project_extensions=BUNDLED)
        manager, _ = self.board.login(reopened, "Sam")
        self.assertEqual(self.board.call(manager, CONFIG).json["revision"], 2)

    def test_upgrades_previous_extension_health(self):
        replay_health_upgrade(self, self.board.app, self.open_board)
