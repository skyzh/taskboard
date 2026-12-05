"""Exercise the signed Knowledge archive and its read and write boundaries."""

from contextlib import closing
import unittest

import tasks_projects as projects
from tasks_ring1 import mark_private
from tasks_storage import write
import test_tasks_service as fixtures


KNOWLEDGE = "/api/v1/knowledge"


def replay_knowledge_archive(test, board, app, open_board):
    manager, manager_id = board.login(app, "Avery")
    maintainer, maintainer_id = board.login(app, "Blake")
    colleague, human_id = board.login(app, "Sam")
    anonymous = app.test_client()
    with open_board() as db, write(db):
        projects.register(db, "OPS", "Shared operations", manager_id)
        projects.register(db, "LAB", "Restricted operations", manager_id)
        mark_private(db, "LAB", [manager_id])

    def action(client, name, payload=None, *, status=200, **filters):
        return board.action(client, name, payload, status=status, query_string=filters)

    def note(title, project="OPS"):
        return action(manager, "create-knowledge", {
            "title": title, "project": project, "brief": "Keep the verified fixture.",
        })["id"]

    def listing(client=manager, **filters):
        return board.call(client, KNOWLEDGE, query_string=filters).json["items"]

    def detail(client, key):
        return listing(client, entry=key)[0]

    def archive(client, key, archived, revision, *, status=200):
        return action(client, "knowledge-archive", {
            "id": key, "archived": archived, "expected_revision": revision,
        }, status=status)

    entry, index = note("Sample archival sentinel"), note("Notes index")
    child = note("Kept sample")
    private = note("Restricted archival sentinel", "LAB")
    for key in (index, entry, child):
        action(manager, "knowledge-place", {
            "id": key, "area": "Evidence", **({"index": "true"} if key == index else {}),
        })
    publication = f"{KNOWLEDGE}/{entry}/publication"
    published = {"title": "Published fixture", "body": "Published evidence."}
    snapshot = board.call(manager, publication, method="PUT", json=published).json["publication"]
    action(manager, "knowledge-assign", {"id": entry, "dri": maintainer_id})
    work = action(maintainer, "create-task", {
        "project": "OPS", "title": "Check baseline", "step": "Check the samples.",
    })["receipt"].split()[0]
    for transition in ("start", "done"):
        action(maintainer, "advance-task", {"id": work, "transition": transition, "note": "Verified."})
    source_event = action(maintainer, "task-activity", id=work)["items"][0]["id"]
    proposal = {"id": entry, "source": work, "source_event": source_event, "brief": "Updated guidance."}
    action(maintainer, "knowledge-stage", proposal)
    before = detail(maintainer, entry)
    stage = before["staged_work"][0]
    stage_fields = {"id": entry, "staged_event": stage["staged_event_id"]}
    stage_revision = action(maintainer, "knowledge-stage-review", **stage_fields)["entry_revision"]
    activity = action(manager, "task-activity", id=entry)["items"]
    test.assertFalse(before["archived"])
    test.assertEqual(before["archive_revision"], 0)
    test.assertTrue(before["can_set_archive"])
    test.assertFalse(detail(colleague, entry)["can_set_archive"])
    archive(colleague, entry, True, 0, status=403)
    archive(anonymous, entry, True, 0, status=401)
    archive(maintainer, private, True, 0, status=404)
    archive(manager, private, True, 0)
    test.assertEqual(listing(anonymous, q="Restricted archival sentinel"), [])

    first = archive(maintainer, entry, "true", "0")
    revision = first["archive_revision"]
    test.assertEqual(archive(maintainer, entry, True, 0), first)
    current = detail(maintainer, entry)
    test.assertTrue(current["archived"])
    test.assertTrue(current["can_set_archive"])
    test.assertFalse(current["can_assign_maintenance_dri"])
    test.assertFalse(current["can_reconcile"])
    test.assertEqual(current["staged_work"], before["staged_work"])
    test.assertEqual(current["id"], before["id"])
    test.assertEqual(current["summary"], before["summary"])
    test.assertTrue(detail(anonymous, entry)["archived"])
    test.assertNotIn("can_set_archive", detail(anonymous, entry))
    test.assertEqual(board.call(manager, publication).json["publication"]["id"], snapshot["id"])
    board.call(manager, publication, method="PUT", json=published, status=409)
    board.call(manager, publication, method="DELETE", status=409)
    public_path = f"/api/v1/public/knowledge/{snapshot['id']}"
    test.assertEqual(board.call(anonymous, public_path).json["body"], published["body"])

    for reader in (manager, anonymous):
        test.assertNotIn(entry, {row["key"] for row in listing(reader, project="OPS")})
        test.assertEqual([row["key"] for row in listing(reader, q="Sample archival sentinel")], [entry])
        test.assertEqual([row["key"] for row in detail(reader, index)["area_entries"]], [child])
    for scope in ("board", "assigned"):
        test.assertEqual(action(maintainer, "knowledge-sweep", scope=scope, q="Sample archival sentinel")["items"], [])
    tagged = action(manager, "tagged-tasks", project="OPS", tag="decision-record")["items"]
    test.assertNotIn(entry, {row["key"] for row in tagged})
    results = action(manager, "search-results", q="Sample archival sentinel", type="knowledge")["items"]
    test.assertEqual(len(results), 1)
    exact = action(manager, "search-result", ref=results[0]["ref"])["item"]
    test.assertEqual((exact["key"], exact["archived"], exact["archive_revision"]), (entry, True, revision))
    test.assertTrue(exact["can_set_archive"])
    archive(manager, index, True, 0)
    tree = action(manager, "knowledge-areas", project="OPS", tree="true")
    test.assertEqual(tree["areas"], [])
    test.assertEqual(tree["unavailable_areas"][0]["path"], "Evidence")
    test.assertEqual(tree["entry_counts"], [{"project": "OPS", "path": "Evidence", "count": 1}])
    test.assertTrue(detail(anonymous, index)["archived"])

    archived_activity = action(manager, "task-activity", id=entry)["items"]
    test.assertEqual(archived_activity[0]["id"], revision)
    test.assertEqual(archived_activity[1:], activity)
    task = action(manager, "task", id=entry)
    test.assertEqual(task["task"]["state"], "done")
    test.assertFalse(task["can_edit_details"])
    review = action(manager, "knowledge-stage-review", **stage_fields)
    test.assertFalse(review["can_reconcile"])
    test.assertFalse(review["can_acknowledge"])
    test.assertEqual(review["source_event_id"], source_event)

    for name, fields in (
        ("edit-task-details", {"brief": "Discard the evidence.", "reason": "Check guard."}),
        ("knowledge-assign", {}),
        ("knowledge-place", {"area": "Elsewhere", "index": "true"}),
        ("record-checkpoint", {"note": "Check guard."}),
        ("task-tag", {"tag": "fixture", "action": "add"}),
        ("backfill-activity", {"kind": "checkpoint", "note": "Check guard.", "source_url": "https://example.test/history",
                               "occurred_at": "2026-01-01T00:00:00Z", "request_key": "archive-guard"}),
        ("link-reference", {"url": "https://example.test/evidence", "label": "Check guard."}),
        ("knowledge-stage-reconcile", {**stage_fields, "entry_revision": stage_revision}),
        ("knowledge-stage-acknowledge", {**stage_fields, "entry_revision": stage_revision}),
    ):
        with test.subTest(action=name):
            action(manager, name, {"id": entry, **fields}, status=409)
    action(maintainer, "knowledge-stage", proposal, status=409)
    maintenance = action(manager, "knowledge-reconcile", {"project": "OPS"})
    test.assertEqual(maintenance["applied"], [])
    test.assertEqual(action(manager, "task-activity", id=entry)["items"], archived_activity)

    route = f"{KNOWLEDGE}/{entry}/archive"
    data = {"archived": False, "expected_revision": revision}
    board.call(colleague, route, method="PUT", json=data, status=403)
    active = board.call(manager, route, method="PUT", json=data).json
    test.assertFalse(active["archived"])
    retry = archive(manager, entry, False, revision)
    test.assertEqual({field: retry[field] for field in active}, active)
    archive(maintainer, entry, True, 0, status=409)
    test.assertIn(entry, {row["key"] for row in listing()})
    test.assertTrue(action(maintainer, "knowledge-stage-review", **stage_fields)["can_reconcile"])
    action(manager, "edit-task-details", {
        "id": entry, "brief": "Updated after unarchive.", "reason": "Check edit.",
        "force": True, "force_reason": "Record the restoration update to the maintainer’s entry.",
    })
    test.assertEqual(detail(anonymous, entry)["summary"], "Updated after unarchive.")
    legacy_tag = {"id": work, "tag": "decision-record", "action": "add"}
    action(maintainer, "task-tag", legacy_tag, status=409)
    # Simulate a legacy record tagged before the Done edit lock existed.
    with open_board() as db, write(db):
        db.execute(
            "INSERT INTO task_tags (task_id, tag) SELECT id, ? FROM tasks WHERE project_prefix = ? AND project_number = ?",
            ("decision-record", "OPS", int(work.split("-")[1])),
        )
    test.assertTrue(detail(maintainer, work)["can_set_archive"])
    archive(maintainer, work, True, 0)
    action(maintainer, "edit-task-details", {"id": work, "brief": "Protected.", "reason": "Check legacy guard."}, status=409)
    action(maintainer, "raise-attention", {"id": work, "recipient": human_id, "intent": "fyi",
                                           "reason": "Check legacy attention guard."}, status=409)
    test.assertEqual(detail(manager, entry)["staged_work"], before["staged_work"])


class KnowledgeArchiveTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def test_signed_archive_and_unarchive(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        replay_knowledge_archive(self, board, board.app(portal_reader=True), lambda: closing(board.connect()))
