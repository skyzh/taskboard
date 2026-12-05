"""Replay signed watcher settings and project-scoped applied revisions."""

from contextlib import closing
import json

from taskboard_server import board_watcher_config
from tasks_extensions import EVENTS, configuration
from tasks_github import GitHubReader
from tasks_github_extensions import refresh
from tasks_projects import register
from tasks_ring1 import mark_private
from tasks_storage import write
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
INHERITED_CONFLICTS = configuration('{"T":{"github-events":{"repository":"example/board","report_conflicts":true}}}')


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
    test.assertEqual(lab["revision"], 1)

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
    saved = {**base, "revision": 2, "settings": OPERATIONS}
    test.assertEqual(save(0, OPERATIONS), saved)
    test.assertEqual(save(2, OPERATIONS), saved)
    save(0, DEFAULTS, status=409)
    test.assertEqual(read(), saved)
    test.assertEqual(read(viewer), {**saved, "editable": False})
    agent, _ = board.login(app, "Avery")
    board.action(manager, "project-watcher-config", query_string={"project": "T"}, status=403)
    board.action(anonymous, "project-watcher-config", query_string={"project": "T"}, status=401)
    board.action(agent, "project-watcher-config", query_string={"project": "LAB"}, status=404)
    for project, expected in (("T", read(viewer)), ("LAB", lab)):
        signed = board.action(viewer, "project-watcher-config", query_string={"project": project})
        signed.pop("next_step", None)
        test.assertEqual(signed, expected)
    test.assertEqual(save(2, DEFAULTS), {**base, "revision": 3})
    test.assertEqual(read(viewer, PROJECT_API + "/LAB/watcher-config"), lab)
    change = {"project": "LAB", "expected_revision": "1",
              "settings": json.dumps({**lab["settings"], "ci_mode": "summary"})}
    signed_save = "set-project-watcher-config"
    board.action(anonymous, signed_save, change, status=401)
    board.action(agent, signed_save, change, status=404)
    board.action(viewer, signed_save, {**change, "project": "T", "expected_revision": 3}, status=403)
    board.action(viewer, signed_save, {**change, "settings": "{"}, status=400)
    updated_lab = {**lab, "revision": 2, "settings": {**lab["settings"], "ci_mode": "summary"}}
    for payload in (change, {**change, "expected_revision": 2, "settings": updated_lab["settings"]}):
        updated = board.action(viewer, signed_save, payload)
        test.assertEqual({key: updated[key] for key in updated_lab}, updated_lab)
    board.action(viewer, signed_save, change, status=409)
    test.assertEqual(read(viewer, PROJECT_API + "/LAB/watcher-config"), updated_lab)
    test.assertEqual(read(), {**base, "revision": 3})
    with open_board() as db:
        events = db.execute(
            "SELECT actor, record_id FROM audit_events WHERE operation = 'set-project-watcher-config' ORDER BY id",
        ).fetchall()
        test.assertEqual([tuple(row) for row in events], [(manager_key, "T"), (manager_key, "T"), (viewer_key, "LAB")])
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
    test.assertEqual(tick(0)["applied_config_revision"], 2)
    mergeable = False
    test.assertEqual(tick(1)["applied_config_revision"], 2)
    save(2, OPERATIONS)
    # Grouping config is saved, but this refresh does not apply it yet.
    test.assertEqual(tick(0)["applied_config_revision"], 2)
    save(3, DEFAULTS)
    test.assertEqual(tick(0)["applied_config_revision"], 4)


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
        "project": "T", "editable": False, "revision": 3, "settings": DEFAULTS,
    })
    board.call(anonymous, external_get, headers=reporter, query_string={"project": "LAB"}, status=400)
    board.call(manager, CONFIG, headers=reporter, status=401)

    def report(revision, status=200, headers=reporter, **fields):
        return board.call(anonymous, external_report, method="POST", headers=headers,
                          json={"revision": revision, **fields}, status=status).json

    report(3, status=403, headers=reader)
    report(4, status=409)
    report(3, status=400, project="LAB")
    report("3", status=400)
    test.assertEqual(report(3), {"project": "T", "reported_revision": 3})
    report(2, status=409)
    rows = {item["extension_id"]: item for item in board.call(manager, HEALTH).json["items"]}
    health = rows[enrollment["principal"]]
    test.assertEqual((health["applied_config_revision"], health["state"], health["events_accepted"]), (3, "current", 0))
    test.assertNotIn("applied_config_revision", rows[EVENTS])
    board.call(manager, PILOT + "/" + enrollment["id"], method="DELETE")
    report(3, status=401)


def replay_board_watcher(test, board, app, open_board):
    manager, manager_key = board.login(app, "Sam")
    viewer, _ = board.login(app, "Blake")
    anonymous = app.test_client()
    path = "/api/v1/board-watcher-config"
    actions = sorted(board_watcher_config.ACTIONS)
    with open_board() as db, write(db):
        register(db, "T", "Fixture team", manager_key)
        register(db, "LAB", "Fixture lab", manager_key)
    board.call(anonymous, path, status=401)
    board.call(viewer, path, status=403)
    test.assertIsNone(board.call(manager, path).json["watcher"])

    def enroll(project, granted=actions, status=201):
        return board.call(manager, PILOT, method="POST", status=status, json={
            "project": project, "name": "Fictional watcher", "actions": granted,
        }).json

    def claim(enrollment):
        session = board.call(anonymous, PILOT + "/claim", method="POST", json={"claim": enrollment["claim"]}).json
        return {"Authorization": "Bearer " + session["token"]}

    enroll("T", [board_watcher_config.DECLARE], 400)
    enrollment = enroll("T")
    enroll("LAB", status=409)
    headers = claim(enrollment)
    ordinary = claim(enroll("LAB", ["watcher-config"]))

    def action(name, data=None, *, credentials=headers, status=200):
        return board.call(anonymous, f"{PILOT}/actions/{name}", status=status, headers=credentials,
                          method="GET" if data is None else "POST", json=data).json

    def save(revision, values, *, client=manager, status=200):
        return board.call(client, path, method="PUT", status=status,
                          json={"expected_revision": revision, "settings": values}).json

    current = action(board_watcher_config.READ)
    test.assertEqual(current["fields"], [])
    action(board_watcher_config.READ, credentials=ordinary, status=403)
    board.call(anonymous, PILOT + "/actions/" + board_watcher_config.READ, headers=headers,
               query_string={"project": "LAB"}, status=400)
    fields = [
        {"key": "mode", "label": "Delivery mode", "type": "choice", "default": "daily",
         "choices": [{"value": "daily", "label": "Daily"}, {"value": "instant", "label": "Instant"}]},
        {"key": "active", "label": "Enabled", "type": "boolean", "default": False},
        {"key": "seconds", "label": "Delay", "type": "integer", "min": 0, "max": 60, "default": 30},
        {"key": "label", "label": "Prefix", "type": "text", "default": ""},
    ]
    request = {"expected_revision": current["revision"], "fields": fields}
    action(board_watcher_config.DECLARE, {**request, "fields": fields + fields}, status=400)
    declared = action(board_watcher_config.DECLARE, request)
    test.assertEqual(declared["fields"], fields)
    test.assertEqual(declared["settings"], {"mode": "daily", "active": False, "seconds": 30, "label": ""})
    test.assertEqual(action(board_watcher_config.DECLARE, request), declared)
    values = {"mode": "instant", "active": True, "seconds": 45, "label": "Updates"}
    save(declared["revision"], values, client=viewer, status=403)
    save(declared["revision"], {**values, "seconds": True}, status=400)
    save(current["revision"], values, status=409)
    saved = save(declared["revision"], values)
    test.assertEqual(saved["settings"], values)
    test.assertEqual(action(board_watcher_config.READ), {**saved, "editable": False})
    test.assertEqual(action(board_watcher_config.REPORT, {"revision": saved["revision"]}),
                     {"reported_revision": saved["revision"]})
    action(board_watcher_config.REPORT, {"revision": declared["revision"]}, status=409)
    test.assertEqual(board.call(manager, path).json["applied_revision"], saved["revision"])

    new_fields = [*fields, {"key": "verbose", "label": "Verbose", "type": "boolean", "default": True}]
    action(board_watcher_config.DECLARE, {**request, "fields": new_fields}, status=409)
    updated = action(board_watcher_config.DECLARE, {"expected_revision": saved["revision"], "fields": new_fields})
    test.assertEqual(updated["settings"], {**values, "verbose": True})
    test.assertEqual(updated["applied_revision"], saved["revision"])
    test.assertEqual(board.call(manager, CONFIG).json["settings"], DEFAULTS)
    test.assertEqual(board.call(manager, PROJECT_API + "/LAB/watcher-config").json["settings"], DEFAULTS)
    board.call(manager, PILOT + "/" + enrollment["id"], method="DELETE")
    action(board_watcher_config.READ, status=401)
    test.assertIsNone(board.call(manager, path).json["watcher"])
    replacement = claim(enroll("LAB"))
    test.assertEqual(action(board_watcher_config.READ, credentials=replacement)["fields"], [])


def replay_health_upgrade(test, board, open_app, open_board):
    manager, _ = board.login(open_app(), "Avery")
    link_ticket(board, manager, "T")
    at = "2030-04-01T17:00:00Z"
    with open_board() as db, write(db):
        db.execute("ALTER TABLE extension_health DROP COLUMN applied_config_revision")
        db.execute("ALTER TABLE extension_health DROP COLUMN external_report_sequence")
        db.execute("INSERT INTO extension_health VALUES (?, ?, ?, ?)", ("T", EVENTS, 3, at))

    def transport(request):
        test.assertEqual(request.full_url, METADATA)
        return 200, {}, {"state": "open", "mergeable": True, "base": {"ref": "main"}}

    with open_board() as db:
        result = refresh(db, GitHubReader(transport=transport), INHERITED_CONFLICTS,
                         board_url=fixtures.ORIGIN + fixtures.BASE)
        test.assertEqual((result["sources"], result["errors"]), (1, []))
    open_app()
    with open_board() as db:
        row = db.execute("""SELECT events_accepted, last_report_at, applied_config_revision, external_report_sequence
                            FROM extension_health""").fetchone()
        test.assertEqual(tuple(row), (3, at, None, None))


def replay_inherited_config_restart(test, board, open_app, open_board):
    manager, manager_key = board.login(open_app(BUNDLED), "Avery")
    with open_board() as db, write(db):
        register(db, "T", "Tasks Board", manager_key)
    draft = board.call(manager, CONFIG).json
    test.assertEqual((draft["revision"], draft["settings"]), (0, DEFAULTS))

    manager, _ = board.login(open_app(INHERITED_CONFLICTS), "Avery")
    live = board.call(manager, CONFIG).json
    test.assertEqual((live["revision"], live["settings"]), (1, {**DEFAULTS, "report_conflicts": True}))
    board.call(manager, CONFIG, method="PUT", status=409, json={
        "expected_revision": draft["revision"], "settings": {**draft["settings"], "batch_window_seconds": 60},
    })
    test.assertEqual(board.call(manager, CONFIG).json, live)
    saved = board.call(manager, CONFIG, method="PUT", json={
        "expected_revision": live["revision"], "settings": {**live["settings"], "batch_window_seconds": 60},
    }).json
    test.assertEqual((saved["revision"], saved["settings"]["report_conflicts"]), (2, True))


class WatcherConfigTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)

    def open_board(self):
        return closing(self.board.connect())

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
        self.assertEqual(self.board.call(manager, CONFIG).json["revision"], 3)

    def test_one_board_watcher_declares_fields_and_observes_manager_values(self):
        app = self.board.app(portal_reader=True, external_agent_pilot=True,
                             project_admin_subject=self.board.provider.people["Sam"]["sub"])
        replay_board_watcher(self, self.board, app, self.open_board)

    def test_upgrades_previous_extension_health(self):
        replay_health_upgrade(self, self.board, self.board.app, self.open_board)

    def test_inherited_setting_changes_revision_after_restart(self):
        def open_app(config):
            self.board.provider = fixtures.FixtureRaft()
            return self.board.app(portal_reader=True, project_extensions=config)

        replay_inherited_config_restart(self, self.board, open_app, self.open_board)
