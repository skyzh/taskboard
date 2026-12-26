"""Replay postboard reads and revisions under signed project identities."""

import json
from contextlib import closing
from subprocess import CompletedProcess
from unittest.mock import Mock, patch

from taskboard_client import SharedBoard

import tasks_core as ledger
from tasks_queries import BoardQueries
from tasks_storage import Postgres, write
import test_tasks_service as fixtures


def replay_postboards(test, board, app):
    call, action = board.call, board.action
    manager, manager_id = board.login(app, "Sam")
    owner, owner_id = board.login(app, "Avery")
    other, other_id = board.login(app, "Blake")
    outsider, outsider_id = board.login(app, "Quinn")
    call(manager, "/api/v1/projects", method="POST", json={
        "prefix": "LAB", "title": "Fictional private project", "visibility": "ring1",
    })
    for actor in (owner_id, other_id, outsider_id):
        call(manager, "/api/v1/projects/LAB/ring1", method="PUT", json={"principal": actor, "allowed": True})
    source_keys = {}
    for actor, prefix, title in (
        (owner, "LAB", "First sample"), (other, "LAB", "Other owner's sample"), (owner, "T", "Shared sample"),
    ):
        result = action(actor, "create-task", {"project": prefix, "title": title, "step": "Read the sample."})
        source_keys[title] = result["receipt"].split()[0]

    path = f"/api/v1/projects/LAB/postboards/{owner_id}"
    separate = f"/api/v1/projects/T/postboards/{owner_id}"
    history = path + "/revisions"
    data = {"content": "First note\n\n```mermaid\nflowchart LR\n A --> B\n```",
            "source_ticket_ids": ["LAB-1", "LAB-1"], "expected_revision_id": None}
    anonymous = app.test_client()
    test.assertEqual(call(owner, path).json, {
        "project": "LAB", "dri": owner_id, "can_edit": True, "current": None,
    })
    call(anonymous, path, status=404)
    call(anonymous, history, status=404)
    test.assertTrue(call(owner, separate).json["can_edit"])
    test.assertFalse(call(anonymous, separate).json["can_edit"])
    call(anonymous, separate + "/revisions", method="POST", json=data, status=401)
    call(manager, path + "/settings", method="PUT", json={"autonomous_enabled": True}, status=404)
    test.assertIsNone(call(other, f"/api/v1/projects/LAB/postboards/{other_id}").json["current"])
    call(manager, history, method="POST", json=data, status=403)
    call(other, history, method="POST", json=data, status=403)
    call(owner, history, method="POST", json={**data, "source_ticket_ids": [source_keys["Shared sample"]]}, status=404)

    initial = {"project": "LAB", "content": data["content"], "source_ticket_ids": '["LAB-1", "LAB-1"]'}

    def invoke_raft(command, *, input, **_options):
        response = action(owner, command[command.index("--action") + 1], json.loads(input))
        envelope = {"ok": True, "data": {"status": 200, "result": response}}
        return CompletedProcess(command, 0, json.dumps(envelope), "")

    shared = SharedBoard("fixture")
    with patch("taskboard_client.connection.subprocess.run", side_effect=invoke_raft):
        result = shared.invoke("save-dri-postboard", initial, write=True)
    first = result["current"]
    test.assertEqual(result["receipt"], "Saved LAB postboard revision 1.")
    test.assertEqual((first["revision_id"], first["updated_by"], first["content"]), (1, owner_id, data["content"]))
    test.assertEqual([(source["key"], source["title"]) for source in first["sources"]], [("LAB-1", "First sample")])
    call(owner, history, method="POST", json=data, status=409)
    action(owner, "save-dri-postboard", initial, status=409)
    action(outsider, "save-dri-postboard", initial, status=403)
    action(other, "save-dri-postboard", {**initial, "dri": owner_id}, status=400)
    legacy_first = action(other, "save-dri-postboard", {
        "project": "LAB", "content": "Other owner's first note", "source_ticket_ids": '["LAB-2"]',
        "expected_revision_id": "",
    })["current"]
    test.assertEqual((legacy_first["revision_id"], legacy_first["updated_by"]), (1, other_id))
    with patch("taskboard_client.connection.subprocess.run", side_effect=invoke_raft):
        result = shared.invoke("save-dri-postboard", {
            "project": "LAB", "content": "Reviewed the sample.",
            "source_ticket_ids": '["LAB-2"]', "expected_revision_id": "1",
        }, write=True)
    second = result["current"]
    test.assertEqual(result["receipt"], "Saved LAB postboard revision 2.")
    test.assertEqual(second["revision_id"], 2)
    action(owner, "save-dri-postboard", {**initial, "expected_revision_id": "1"}, status=409)
    options = {"project": "LAB", "dri": owner_id}
    test.assertEqual(action(owner, "dri-postboard", query_string=options)["current"], second)
    page = action(owner, "dri-postboard-history", query_string={**options, "limit": "1"})
    test.assertEqual((page["items"], page["next_cursor"]), ([second], 2))
    test.assertEqual(call(owner, history, query_string={"before": 2}).json["items"], [first])
    test.assertEqual(call(outsider, path).json["current"], second)

    test.assertEqual(call(owner, history).json["items"], [second, first])
    public_save = call(owner, separate + "/revisions", method="POST", json={
        **data, "content": "Public sample", "source_ticket_ids": [source_keys["Shared sample"]],
    }).json
    test.assertNotIn("receipt", public_save)
    test.assertEqual(call(anonymous, separate).json["current"], public_save["current"])
    test.assertEqual(call(anonymous, separate + "/revisions").json["items"], [public_save["current"]])
    def summary(reader, **scope):
        page = call(reader, "/api/v1/reports", query_string={"view": "all", "summary": "true", **scope}).json
        return next(item for item in page["items"] if item["owner"] == owner_id)

    public = summary(anonymous, scope="all")
    test.assertEqual(public["postboard_project"], "T")
    test.assertNotIn("Public sample", str(public))
    test.assertEqual(public["activity_count_24h"], 1)
    test.assertEqual(summary(owner, project="LAB")["postboard_project"], "LAB")
    test.assertEqual(summary(owner, project="LAB")["activity_count_24h"], 1)
    test.assertEqual(summary(owner, scope="all")["activity_count_24h"], 2)
    public_profile = call(anonymous, "/api/v1/assignee", query_string={"owner": owner_id, "project": "T"}).json
    test.assertTrue(public_profile["postboard_available"])
    test.assertEqual(public_profile["projects"], ["T"])
    public_overview = call(anonymous, "/api/v1/assignee", query_string={"owner": owner_id, "scope": "all"}).json
    test.assertEqual(public_overview["projects"], ["T"])
    test.assertFalse(public_overview["postboard_available"])
    test.assertEqual(public_overview["postboard_projects"], ["T"])
    all_projects_profile = call(owner, "/api/v1/assignee", query_string={"owner": owner_id, "scope": "all"}).json
    test.assertFalse(all_projects_profile["postboard_available"])
    test.assertCountEqual(all_projects_profile["postboard_projects"], ["LAB", "T"])
    call(manager, "/api/v1/projects/LAB/ring1", method="PUT", json={"principal": outsider_id, "allowed": False})
    call(outsider, path, status=404)
    call(outsider, history, status=404)
    call(manager, "/api/v1/projects/LAB/ring1", method="PUT", json={"principal": owner_id, "allowed": False})
    call(owner, path, status=404)
    call(manager, path, status=404)
    revoked = call(manager, "/api/v1/assignee", query_string={"owner": owner_id, "project": "LAB"}).json
    test.assertFalse(revoked["postboard_available"])
    test.assertNotIn("postboard_project", summary(manager, project="LAB"))
    test.assertEqual(summary(manager, scope="all")["postboard_project"], "T")
    overview = call(manager, "/api/v1/assignee", query_string={"owner": owner_id, "scope": "all"}).json
    test.assertEqual(overview["postboard_projects"], ["T"])
    return {"manager": manager_id, "owner": owner_id, "first": first, "second": second}


class PostboardTest(fixtures.BackendTestCase):
    def test_owner_revisions_public_reads_and_ring1_access(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)
        app = board.app(portal_reader=True, project_admin_subject=board.provider.people["Sam"]["sub"])
        replay_postboards(self, board, app)

    @patch("tasks_core.timestamp", return_value="2026-12-13T09:00:00Z")
    def test_paged_summary_counts_recent_visible_activity_once(self, clock):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        board.setUp()
        self.addCleanup(board.doCleanups)
        roster = {f"sample-{i:03}": f"Sample {i:03}" for i in range(200)}
        app = board.app(portal_reader=True, project_roster=roster)
        reader = app.test_client()
        query = {"view": "all", "summary": "true", "project": "T", "limit": 20}
        first = board.call(reader, "/api/v1/reports", query_string=query).json
        self.assertEqual(len(first["items"]), 20)
        owner = first["items"][0]["owner"]
        with patch("tasks_core.timestamp", return_value="2026-12-11T09:00:00Z"):
            board.seed_ticket("Example", dri=owner, step="Check the result.")
        with closing(board.connect()) as db, write(db):
            ticket = db.execute("SELECT id FROM tasks WHERE dri = ?", (owner,)).fetchone()[0]

            def record(at):
                return ledger.record(db, ticket, "log", owner, "ready", "Update", None, [], at=at)

            record("2026-12-12T08:59:59Z")
            record("2026-12-12T09:00:00+00:00")
            record(clock.return_value)
            db.execute("INSERT INTO activity_deletions (event_id, actor, at) VALUES (?, ?, ?)",
                       (record(clock.return_value), owner, clock.return_value))
            db.execute("UPDATE events SET backfill = TRUE WHERE id = ?", (record(clock.return_value),))
            trace = Mock(spec=type(db), wraps=db)
            BoardQueries(trace, fixtures.BASE, public_reader=True).attach_report_updates(first["items"], "T", False)
            self.assertEqual(first["items"][0]["activity_count_24h"], 2)
            self.assertTrue(all(item["activity_count_24h"] == 0 for item in first["items"][1:]))
            counts = [call.args for call in trace.execute.call_args_list if "GROUP BY events.actor" in call.args[0]]
            self.assertEqual(len(counts), 1)
            sql, args = counts[0]
            if not isinstance(db, Postgres):
                plan = db.execute("EXPLAIN QUERY PLAN " + sql, args)
                self.assertTrue(any("events_presence_time" in row[3] for row in plan))

        page = board.call(reader, "/api/v1/reports", query_string=query).json
        self.assertEqual(next(row for row in page["items"] if row["owner"] == owner)["activity_count_24h"], 2)
        following = board.call(reader, "/api/v1/reports", query_string={**query, "before": page["next_cursor"]}).json
        self.assertEqual(len(following["items"]), 20)
        self.assertTrue(all(item["activity_count_24h"] == 0 for item in following["items"]))
