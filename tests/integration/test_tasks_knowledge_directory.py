"""Verify signed Knowledge area and unfiled lists with disposable ledgers."""

from contextlib import closing
import unittest

import tasks_core as ledger
import tasks_projects as projects
from tasks_ring1 import mark_private
from tasks_storage import write
import test_tasks_service as fixtures


KNOWLEDGE = "/api/v1/knowledge"
AREAS = KNOWLEDGE + "/areas"


def replay_knowledge_directory_filters(test, board, app, open_board):
    manager, manager_id = board.login(app, "Avery")
    member, member_id = board.login(app, "Blake")
    anonymous = app.test_client()
    with open_board() as db, write(db):
        projects.register(db, "OPS", "Shared fixture", manager_id)
        projects.register(db, "TEAM", "Other shared fixture", manager_id)
        projects.register(db, "LAB", "Restricted fixture", member_id)
        mark_private(db, "LAB", [member_id])

    def entry(client, project, title):
        return board.action(client, "create-knowledge", {
            "project": project, "title": title, "brief": "Verified fictional guidance.",
        })["id"]

    def place(client, ticket, area, *, index=False):
        return board.action(client, "knowledge-place", {
            "id": ticket, "area": area, **({"index": "true"} if index else {}),
        })

    def listing(client=manager, *, status=200, **filters):
        return board.call(client, KNOWLEDGE, query_string=filters, status=status).json

    def keys(result):
        return [row["key"] for row in result["items"]]

    def legacy_index(title, area):
        ticket = board.action(manager, "create-task", {
            "project": "OPS", "title": title, "step": "Record the recommendations.",
        })["receipt"].split()[0]
        board.action(manager, "task-tag", {"id": ticket, "action": "add", "tag": "decision-record"})
        for transition in ("start", "done"):
            board.action(manager, "advance-task", {"id": ticket, "transition": transition, "note": "Verified."})
        place(manager, ticket, area, index=True)
        return ticket

    def retain_former_index(ticket):
        # Older boards let an owner remove this tag without reopening the completed ticket.
        with open_board() as db, write(db):
            db.execute("DELETE FROM task_tags WHERE task_id = ? AND tag = ?",
                       (projects.resolve(db, ticket), "decision-record"))

    storage_index = legacy_index("Original storage index", "Storage")

    alpha = entry(manager, "OPS", "Storage alpha")
    place(manager, alpha, "Storage")
    beta = entry(manager, "OPS", "Storage beta")
    place(manager, beta, "Storage")
    nested_index = entry(manager, "OPS", "Latency index")
    place(manager, nested_index, "Storage/Latency", index=True)
    nested_child = entry(manager, "OPS", "Latency example")
    place(manager, nested_child, "Storage/Latency")
    prefix_sibling = entry(manager, "OPS", "Storage performance index")
    place(manager, prefix_sibling, "Storage performance", index=True)
    other_index = entry(manager, "TEAM", "Team storage index")
    place(manager, other_index, "Storage", index=True)
    restricted_index = entry(member, "LAB", "Restricted storage index")
    place(member, restricted_index, "Storage", index=True)
    restricted_loose = entry(member, "LAB", "Restricted unfiled reference")

    unfiled = entry(manager, "OPS", "Unfiled storage plan")
    moved = entry(manager, "OPS", "Storage note with an old placement")
    with open_board() as db, write(db):
        # A retained placement from a record's former project is not part of its current directory.
        db.execute("INSERT INTO knowledge_entries (task_id, project, path) VALUES (?, ?, ?)",
                   (projects.resolve(db, moved), "LAB", "Storage"))

    original = listing(entry=storage_index)["items"][0]
    test.assertEqual([row["key"] for row in original["area_entries"]], [alpha, beta])
    test.assertEqual(
        [row["updated_at"] for row in original["area_entries"]],
        [listing(entry=key)["items"][0]["last_activity"]["at"] for key in (alpha, beta)],
    )
    retain_former_index(storage_index)
    directory = board.call(manager, AREAS, query_string={"project": "OPS"}).json["areas"]
    test.assertCountEqual([(row["path"], row["index"], row["available"]) for row in directory], [
        ("Storage", storage_index, False), ("Storage performance", prefix_sibling, True),
        ("Storage/Latency", nested_index, True),
    ])
    listing(entry=storage_index, status=404)
    public_directory = board.call(anonymous, AREAS, query_string={"project": "OPS"}).json["areas"]
    test.assertEqual({row["index"] for row in public_directory}, {nested_index, prefix_sibling})

    for order in ({}, {"order": "updated"}):
        filters = {"project": "OPS", "area": "Storage", "limit": 1, **order}
        first = listing(**filters)
        test.assertEqual(keys(first), [beta])
        test.assertIsNotNone(first["next_cursor"])
        second = listing(before=first["next_cursor"], **filters)
        test.assertEqual(keys(second), [alpha])
        test.assertIsNone(second["next_cursor"])
    test.assertEqual(keys(listing(project="OPS", area="Storage", q="alpha")), [alpha])
    test.assertEqual(keys(listing(project="OPS", area="Storage/Latency")), [nested_child, nested_index])
    test.assertEqual([row["key"] for row in listing(entry=nested_index)["items"][0]["area_entries"]], [nested_child])
    public_entry = listing(anonymous, entry=nested_index)["items"][0]["area_entries"]
    with open_board() as db, write(db):
        number = projects.resolve(db, nested_child)
        ledger.record(db, number, "log", manager_id, "done", "Internal fixture note.", None, [],
                      at="2099-01-01T00:00:00Z")
    signed_child, = listing(entry=nested_index)["items"][0]["area_entries"]
    test.assertEqual(signed_child["updated_at"], "2099-01-01T00:00:00Z")
    test.assertEqual(listing(anonymous, entry=nested_index)["items"][0]["area_entries"], public_entry)
    test.assertEqual(listing(project="OPS", area="Storage/Unknown"), {"items": [], "next_cursor": None})
    test.assertEqual(keys(listing(project="OPS", area="storage")), [])

    visible = listing(area="Storage", limit=1)
    test.assertEqual(keys(visible), [other_index])
    test.assertEqual(keys(listing(area="Storage", before=visible["next_cursor"])), [beta, alpha])
    test.assertEqual(keys(listing(member, project="LAB", area="Storage")), [restricted_index])
    listing(project="LAB", area="Storage", status=404)
    loose = listing(project="OPS", unfiled="true", limit=1)
    test.assertEqual(keys(loose), [moved])
    test.assertNotIn("area", loose["items"][0])
    second = listing(project="OPS", unfiled="true", before=loose["next_cursor"])
    test.assertEqual(keys(second), [unfiled])
    test.assertIsNone(second["next_cursor"])
    test.assertEqual(keys(listing(unfiled="true")), [moved, unfiled])
    test.assertEqual(keys(listing(member, project="LAB", unfiled="true")), [restricted_loose])

    def counts(client, **filters):
        result = board.call(client, AREAS, query_string={"tree": "true", **filters}).json
        return {(row["project"], row["path"]): row["count"] for row in result["entry_counts"]}

    test.assertEqual(counts(manager), {
        ("OPS", "Storage"): 2,
        ("OPS", "Storage/Latency"): 2,
        ("OPS", "Storage performance"): 1,
        ("OPS", None): 2,
        ("TEAM", "Storage"): 1,
    })
    test.assertEqual(counts(member, project="LAB"), {("LAB", "Storage"): 1, ("LAB", None): 1})
    board.call(manager, AREAS, query_string={"tree": "true", "project": "LAB"}, status=404)
    board.call(anonymous, AREAS, query_string={"tree": "true"}, status=401)

    old = listing(project="OPS")
    test.assertEqual(listing(project="OPS", unfiled="false"), old)
    action = board.action(manager, "knowledge-sweep", query_string={"project": "OPS"})
    test.assertEqual({field: action[field] for field in old}, old)
    test.assertEqual(set(keys(listing(anonymous, project="OPS"))), set(keys(old)))
    for invalid in ({"area": ""}, {"area": " "}, {"unfiled": ""}, {"unfiled": "yes"},
                    {"area": "Storage", "unfiled": "true"}):
        listing(status=400, **invalid)
    listing(anonymous, area="Storage", status=401)
    listing(anonymous, unfiled="true", status=401)

    former_title = "Fictional former index"
    former_index = legacy_index(former_title, "Retired")
    retained = entry(manager, "OPS", "Retained guidance")
    place(manager, retained, "Retired")
    retain_former_index(former_index)
    board.action(manager, "change-ownership", {"id": former_index, "action": "reopen", "reason": "Move the former index."})
    moved_index = board.action(manager, "move-task", {"id": former_index, "project": "TEAM"})["key"]
    tree = board.call(manager, AREAS, query_string={"project": "OPS", "tree": "true"}).json
    wanted = {"project": "OPS", "path": "Retired", "index": None, "title": None, "available": False}
    test.assertEqual(tree["unavailable_areas"], [wanted])
    test.assertNotIn(former_title, repr(tree))
    test.assertNotIn(former_index, repr(tree))
    test.assertNotIn(moved_index, repr(tree))
    test.assertIn({"project": "OPS", "path": "Retired", "count": 1}, tree["entry_counts"])
    test.assertEqual(keys(listing(project="OPS", area="Retired")), [retained])
    test.assertIn(retained, keys(listing(project="OPS")))
    default = board.call(manager, AREAS, query_string={"project": "OPS"}).json["areas"]
    test.assertEqual(default, directory)
    signed = board.action(manager, "knowledge-areas", query_string={"project": "OPS", "tree": "true"})
    test.assertEqual({field: signed[field] for field in tree}, tree)
    public = board.call(anonymous, AREAS, query_string={"project": "OPS"}).json["areas"]
    test.assertEqual(public, public_directory)


class KnowledgeDirectoryTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def test_area_and_unfiled_filters(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        replay_knowledge_directory_filters(self, board, board.app(portal_reader=True), lambda: closing(board.connect()))
