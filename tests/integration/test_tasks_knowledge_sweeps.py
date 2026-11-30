"""Verify maintenance ownership and signed sweeps on a disposable shared board."""

from contextlib import closing
import json
import unittest
from unittest.mock import patch

import test_tasks_service as service
from tasks_knowledge import migrate_records
import tasks_projects as projects
from tasks_storage import open_sqlite, write


def replay_knowledge_sweeps(test, board, app, open_board):
    manager, manager_id = board.login(app, "Avery")
    other_manager, other_manager_id = board.login(app, "Sam")
    maintainer, maintainer_id = board.login(app, "Blake")
    unauthenticated = app.test_client()
    with open_board() as db, write(db):
        projects.register(db, "OPS", "Operations", manager_id)
        projects.register(db, "LAB", "Measurements", other_manager_id)
        projects.register(db, "ARCH", "Archive", other_manager_id)

    def knowledge(client, project, title):
        return board.action(client, "create-knowledge", {
            "title": title, "project": project, "brief": "Keep the verified baseline.",
        })["id"]

    def source(client, project, title):
        key = board.action(client, "create-task", {
            "title": title, "project": project, "step": "Check the evidence.",
        })["receipt"].split()[0]
        for transition in ("start", "done"):
            board.action(client, "advance-task", {"id": key, "transition": transition, "note": "Verified."})
        exact = board.action(client, "task-activity", query_string={"id": key})["items"][0]["id"]
        return key, exact

    def sweep(client, scope, *, status=200, headers=None, **filters):
        return board.action(client, "knowledge-sweep", status=status, headers=headers or {},
                            query_string={"scope": scope, **filters})

    def cli(client, *args):
        status, result, error = board.shared_cli(client, *args)
        test.assertEqual((status, error), (0, ""), result)
        return result

    owned = knowledge(maintainer, "OPS", "Assigned intake record")
    unassigned = knowledge(maintainer, "OPS", "Unassigned intake record")
    legacy, legacy_source = source(manager, "OPS", "Migrated intake record")
    board.action(manager, "task-tag", {"id": legacy, "action": "add", "tag": "decision-record"})
    with open_board() as db, write(db):
        migrate_records(db)
    other = knowledge(maintainer, "LAB", "Lab policy")

    assignment = {"id": owned, "dri": maintainer_id}
    assignment_path = f"/api/v1/knowledge/{owned}/maintenance-dri"
    board.action(maintainer, "knowledge-assign", assignment, status=403)
    board.call(unauthenticated, assignment_path, method="POST", json={"dri": maintainer_id}, status=401)
    board.call(manager, assignment_path, method="POST", json={}, status=400)
    board.action(manager, "knowledge-assign", {"id": owned, "dri": "Unknown"}, status=404)
    cli(manager, "knowledge-assign", owned, "--dri", maintainer_id)
    before_repeat = board.call(manager, "/api/v1/revision").json
    board.action(manager, "knowledge-assign", assignment)
    test.assertEqual(board.call(manager, "/api/v1/revision").json, before_repeat)
    board.action(manager, "knowledge-assign", {"id": legacy, "dri": maintainer_id})
    board.call(other_manager, f"/api/v1/knowledge/{other}/maintenance-dri", method="POST",
               json={"dri": other_manager_id})

    first = sweep(maintainer, "assigned", limit=1)
    second = sweep(maintainer, "assigned", limit=1, before=first["next_cursor"])
    test.assertIsNone(second["next_cursor"])
    test.assertEqual({row["key"] for page in (first, second) for row in page["items"]}, {owned, legacy})
    test.assertTrue(all(row["maintenance_dri"]["id"] == maintainer_id and not row["can_reconcile"]
                        for page in (first, second) for row in page["items"]))
    test.assertEqual(sweep(maintainer, "assigned", project="LAB")["items"], [])
    test.assertEqual(sweep(manager, "assigned")["items"], [])
    human_page = board.call(other_manager, "/api/v1/knowledge", query_string={"scope": "assigned"}).json
    test.assertEqual([row["key"] for row in human_page["items"]], [other])
    test.assertEqual(set(row["key"] for row in sweep(maintainer, "board")["items"]),
                     {owned, unassigned, legacy, other})
    test.assertEqual(sweep(manager, "assigned", project="OPS")["items"], [])

    rows = board.call(manager, "/api/v1/knowledge", query_string={"project": "OPS"}).json["items"]
    test.assertEqual({row["key"] for row in rows}, {owned, unassigned, legacy})
    test.assertTrue(all(row["can_assign_maintenance_dri"] and row["can_reconcile"] for row in rows))
    test.assertIsNone(next(row for row in rows if row["key"] == unassigned)["maintenance_dri"])
    signed_view = board.call(maintainer, "/api/v1/knowledge", query_string={"scope": "assigned"}).json
    signed_action = sweep(maintainer, "assigned")
    test.assertEqual(signed_view, {key: signed_action[key] for key in signed_view})
    test.assertTrue(all(not row["can_assign_maintenance_dri"] for row in signed_view["items"]))
    test.assertEqual(json.loads(cli(maintainer, "knowledge-sweep", "--scope", "assigned", "--json")), signed_action)
    test.assertIn("Unassigned", cli(maintainer, "knowledge-sweep", "--scope", "board"))
    sweep(unauthenticated, "board", status=401)
    sweep(maintainer, "other", status=400)

    detail = board.action(manager, "task", query_string={"id": legacy})
    test.assertEqual(detail["task"]["dri"], "")
    with open_board() as db:
        record = db.execute("SELECT dri FROM tasks WHERE id = ?", (detail["task"]["id"],)).fetchone()
    test.assertEqual(record["dri"], manager_id)
    test.assertEqual(detail["task"]["state"], "done")
    original_activity = board.action(manager, "task-activity", query_string={"id": legacy})["items"]
    test.assertIn(legacy_source, {event["id"] for event in original_activity})

    staged = {}
    source_tickets = {}
    for entry in (owned, unassigned, other):
        project = entry.split("-")[0]
        evidence, event = source(maintainer, project, f"Check policy for {entry}")
        staged[entry] = event
        source_tickets[entry] = evidence
        board.action(maintainer, "knowledge-stage", {
            "id": entry, "source": evidence, "brief": "Use a new baseline.", "source_event": event,
        })
    test.assertEqual(board.action(maintainer, "knowledge-reconcile", {"project": "OPS", "dri": maintainer_id})["applied"], [])
    filtered = json.loads(cli(manager, "knowledge-reconcile", "--project", "ops", "--dri", maintainer_id))
    test.assertEqual([(row["entry"], row["source_event_id"]) for row in filtered["applied"]], [(owned, staged[owned])])
    remainder = board.action(manager, "knowledge-reconcile", {"project": "OPS"})["applied"]
    test.assertEqual([row["entry"] for row in remainder], [unassigned])
    test.assertEqual(board.action(manager, "knowledge-reconcile", {"project": "LAB"})["applied"], [])
    origin = {"Origin": service.ORIGIN}
    token = board.call(other_manager, "/api/v1/personal-agents/connections", method="POST", headers=origin,
                       json={"session": "Lab runner"}).json["token"]
    human_headers = {**origin, "Authorization": f"Bearer {token}"}
    applied = board.action(unauthenticated, "knowledge-reconcile", {"project": "LAB"}, headers=human_headers)
    test.assertEqual([row["entry"] for row in applied["applied"]], [other])

    cli(manager, "knowledge-assign", owned, "--clear")
    test.assertEqual({row["key"] for row in sweep(maintainer, "assigned")["items"]}, {legacy})
    cleared = board.call(maintainer, "/api/v1/knowledge", query_string={"entry": owned}).json["items"][0]
    test.assertIsNone(cleared["maintenance_dri"])
    test.assertEqual(cleared["summary"], "Use a new baseline.")
    test.assertEqual(cleared["sources"][0]["event_id"], staged[owned])

    local = board.call(other_manager, "/api/v1/personal-agents/local-dris", method="POST", headers=origin,
                       json={"project": "LAB", "name": "Lab operator"}).json["local_dri"]["id"]
    headers = {**human_headers, "X-Taskboard-Local-DRI": local}
    foreign, foreign_event = source(maintainer, "OPS", "Review a cross-project baseline")
    board.action(maintainer, "knowledge-stage", {
        "id": other, "source": foreign, "brief": "Use the final baseline.", "source_event": foreign_event,
    })
    board.action(unauthenticated, "knowledge-reconcile", {"project": "LAB"}, headers=human_headers)
    local_entry, = sweep(unauthenticated, "board", headers=headers)["items"]
    test.assertEqual(local_entry["key"], other)
    test.assertEqual({row["source"] for row in local_entry["staged_work"]}, {source_tickets[other], foreign})
    test.assertEqual({row["event_id"] for row in local_entry["sources"]}, {staged[other], foreign_event})
    other_project = sweep(unauthenticated, "board", headers=headers, project="OPS")
    test.assertIn(owned, {row["key"] for row in other_project["items"]})
    board.action(manager, "knowledge-assign", {"id": owned, "dri": local})
    test.assertIn(owned, {row["key"] for row in sweep(unauthenticated, "assigned", headers=headers, project="OPS")["items"]})
    board.call(other_manager, f"/api/v1/knowledge/{other}/maintenance-dri", method="POST", json={"dri": local})
    assigned_local, = sweep(unauthenticated, "assigned", headers=headers)["items"]
    test.assertEqual((assigned_local["key"], assigned_local["maintenance_dri"]["id"]), (other, local))
    test.assertFalse(assigned_local["can_reconcile"])

    # A still-unmigrated completed ticket can leave Knowledge, move and be tagged again.
    index, _ = source(maintainer, "LAB", "Archive workflow index")
    board.action(maintainer, "task-tag", {"id": index, "action": "add", "tag": "decision-record"})
    board.action(unauthenticated, "knowledge-place", {"id": index, "area": "Archive workflow", "index": "true"},
                 headers=human_headers)
    board.action(unauthenticated, "knowledge-place", {"id": other, "area": "Archive workflow"},
                 headers=human_headers)
    reclassified, _ = source(maintainer, "LAB", "Retagged runbook")
    board.action(maintainer, "task-tag", {"id": reclassified, "action": "add", "tag": "decision-record"})
    board.call(other_manager, f"/api/v1/knowledge/{reclassified}/maintenance-dri", method="POST",
               json={"dri": local})
    board.action(unauthenticated, "knowledge-place", {"id": reclassified, "area": "Archive workflow"},
                 headers=human_headers)
    board.action(maintainer, "task-tag", {"id": reclassified, "action": "remove", "tag": "decision-record"})
    moved = board.call(other_manager, f"/api/v1/tasks/{reclassified}/project", method="POST",
                       json={"project": "ARCH"}).json["key"]
    board.action(maintainer, "task-tag", {"id": moved, "action": "add", "tag": "decision-record"})
    restored, = sweep(maintainer, "board", project="ARCH")["items"]
    test.assertEqual(restored["key"], moved)
    test.assertIsNone(restored["maintenance_dri"])
    test.assertNotIn("area", restored)
    lab_index = next(row for row in sweep(unauthenticated, "board", headers=headers)["items"] if row["key"] == index)
    test.assertEqual({row["key"] for row in lab_index["area_entries"]}, {other})

    board.action(maintainer, "task-tag", {"id": index, "action": "remove", "tag": "decision-record"})
    moved_index = board.call(other_manager, f"/api/v1/tasks/{index}/project", method="POST",
                             json={"project": "ARCH"}).json["key"]
    board.action(maintainer, "task-tag", {"id": moved_index, "action": "add", "tag": "decision-record"})
    archive_index = board.call(manager, "/api/v1/knowledge", query_string={"entry": moved_index}).json["items"][0]
    test.assertNotIn("area", archive_index)
    test.assertNotIn("area_entries", archive_index)
    test.assertEqual(board.action(unauthenticated, "knowledge-areas", headers=headers)["areas"], [])
    board.action(unauthenticated, "knowledge-place", {"id": other, "area": "Archive workflow", "index": "true"},
                 headers=human_headers)
    areas = board.action(unauthenticated, "knowledge-areas", headers=headers)["areas"]
    test.assertEqual([row["index"] for row in areas], [other])


def replay_recurring_knowledge_stage(test, board, app, open_board):
    manager, manager_id = board.login(app, "Avery")
    owner, _ = board.login(app, "Blake")
    reader, _ = board.login(app, "Sam")
    with open_board() as db, write(db):
        projects.register(db, "OPS", "Operations", manager_id)
        projects.register(db, "LAB", "Measurements", manager_id)

    def note(title, project="OPS"):
        return board.action(manager, "create-knowledge", {
            "project": project, "title": title, "brief": "Keep ten samples.",
        })["id"]

    def detail(client, ticket):
        return board.call(client, f"/api/v1/tasks/{ticket}").json

    def activity(ticket):
        return board.action(owner, "task-activity", query_string={"id": ticket})["items"]

    def proposal(entry, event, brief="Use twenty samples.", **extra):
        return {"id": entry, "source": source, "source_event": event, "brief": brief, **extra}

    def stage(fields, status=200, client=owner):
        return board.action(client, "knowledge-stage", fields, status=status)

    def reconcile(project="OPS"):
        return board.action(manager, "knowledge-reconcile", {"project": project})

    def tick(at):
        with patch("tasks_core.timestamp", return_value=at):
            test.assertEqual(board.action(manager, "recurring-tick", {"project": "OPS"})["issued"], 1)

    def start(at):
        with patch("tasks_core.timestamp", return_value=at):
            board.action(owner, "advance-task", {"id": source, "transition": "start", "note": "Check the sample."})
        return detail(owner, source)["task"]["event_id"]

    def complete(at):
        with patch("tasks_core.timestamp", return_value=at):
            board.action(owner, "ticket-recurrence", {"id": source, "change": "complete", "note": "Verified the sample."})
        completed = detail(owner, source)["task"]["event_id"]
        return next(event for event in activity(source) if event["id"] == completed)

    entry, conflict, legacy, applied_legacy, foreign = (
        note("Baseline"), note("Competing results"), note("Historical pending"),
        note("Historical applied"), note("Shared cross-project evidence", "LAB"),
    )
    source = board.action(owner, "create-task", {
        "project": "OPS", "title": "Daily sample Review", "step": "Check the sample.",
    })["receipt"].split()[0]
    with patch("tasks_core.timestamp", return_value="2026-11-20T01:00:00Z"):
        board.action(owner, "ticket-recurrence", {
            "id": source, "change": "enable", "cadence_hours": 4, "next_at": "2026-11-20T04:00:00Z",
        })
    stage({"id": entry, "source": source})
    test.assertTrue(detail(owner, source)["can_stage_knowledge"])
    test.assertTrue(detail(manager, source)["can_stage_knowledge"])
    test.assertFalse(detail(reader, source)["can_stage_knowledge"])
    tick("2026-11-20T04:00:00Z")
    first_ready = detail(owner, source)["task"]["event_id"]
    stage(proposal(entry, first_ready), status=409)
    first_proof = start("2026-11-20T04:10:00Z")
    stage(proposal(entry, first_proof, review_event=first_ready), status=409)
    test.assertEqual(reconcile()["applied"], [])
    first = complete("2026-11-20T04:20:00Z")
    first_id = first["id"]
    wrong_ticket_event = detail(manager, entry)["task"]["event_id"]
    stage(proposal(entry, wrong_ticket_event, review_event=first_id), status=409)

    browser = f"/api/v1/tasks/{source}/knowledge-stage"
    browser_data = {"entry": entry, "brief": "Use twenty samples.", "source_event": first_id}
    board.call(app.test_client(), browser, method="POST", json=browser_data, status=401)
    board.call(reader, browser, method="POST", json=browser_data, status=403)
    board.call(owner, browser, method="POST", json=browser_data)
    stage(proposal(entry, first_proof, review_event=first_id))
    before = board.call(owner, "/api/v1/revision").json
    test.assertEqual(stage(proposal(entry, first_proof, review_event=first_id))["receipt"], "Knowledge stage unchanged.")
    test.assertEqual(board.call(owner, "/api/v1/revision").json, before)
    pending, = detail(owner, entry)["knowledge_stages"]
    test.assertEqual((pending["review_event_id"], pending["source_event_id"]), (first_id, first_proof))
    backlinks = board.call(owner, "/api/v1/knowledge", query_string={"source": source}).json["items"]
    test.assertEqual([item["key"] for item in backlinks], [entry])
    stage(proposal(foreign, first_id))

    with open_board() as db, write(db):
        for historical, applied in ((legacy, None), (applied_legacy, first_id)):
            db.execute(
                """INSERT INTO knowledge_stages (entry_id, source_id, base_brief, proposed_brief, source_event_id,
                       staged_at, applied_event_id) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (projects.resolve(db, historical), projects.resolve(db, source), "Keep ten samples.",
                 "Use twenty samples.", first_id, "2026-11-20T04:30:00Z", applied),
            )
    test.assertEqual(stage(proposal(applied_legacy, first_id))["receipt"], "Knowledge stage unchanged.")
    stage(proposal(legacy, first_id))
    test.assertEqual(len(detail(owner, legacy)["knowledge_stages"]), 1)

    tick("2026-11-20T08:00:00Z")
    test.assertEqual(detail(owner, source)["task"]["state"], "ready")
    second_proof = start("2026-11-20T08:10:00Z")
    stage(proposal(entry, second_proof, review_event=first_id), status=409)
    second = complete("2026-11-20T08:20:00Z")
    second_id = second["id"]
    stage(proposal(conflict, first_id))
    stage(proposal(conflict, second_id, "Use thirty samples."))
    test.assertEqual({item["review_event_id"] for item in detail(owner, conflict)["knowledge_stages"]},
                     {first_id, second_id})
    result = reconcile()
    test.assertEqual({(item["entry"], item["review_event_id"]) for item in result["applied"]},
                     {(entry, first_id), (legacy, first_id)})
    test.assertEqual({item["review_event_id"] for item in result["unresolved"]}, {first_id, second_id})
    test.assertTrue(all("different replacements" in item["reason"] for item in result["unresolved"]))
    test.assertEqual(reconcile("LAB")["applied"][0]["review_event_id"], first_id)
    sources = board.call(manager, "/api/v1/knowledge", query_string={"entry": entry}).json["items"][0]["sources"]
    test.assertEqual({item["event_id"] for item in sources}, {first_id, first_proof})

    code, output, error = board.shared_cli(
        owner, "knowledge-stage", entry, source, "--brief", "Use thirty samples.",
        "--review-event", str(second_id), "--source-event", str(second_proof),
    )
    test.assertEqual((code, error), (0, ""), output)
    with open_board() as db, write(db):
        db.execute("UPDATE recurring_review_runs SET completed_event_id = NULL WHERE completed_event_id = ?", (second_id,))
    blocked = reconcile()["unresolved"]
    test.assertTrue(any(item["entry"] == entry and item["review_event_id"] == second_id
                        and "no longer current" in item["reason"] for item in blocked))
    with open_board() as db, write(db):
        db.execute("UPDATE recurring_review_runs SET completed_event_id = ? WHERE due_at = ?",
                   (second_id, "2026-11-20T08:00:00Z"))
    result = reconcile()
    test.assertEqual([(item["entry"], item["review_event_id"]) for item in result["applied"]], [(entry, second_id)])
    test.assertEqual(reconcile()["applied"], [])
    test.assertEqual(detail(owner, entry)["brief"], "Use thirty samples.")
    original = {event["id"]: event for event in activity(source)}
    test.assertEqual((original[first_id], original[second_id]), (first, second))
    test.assertEqual(detail(owner, source)["task"]["state"], "parked")
    review_stages = {item["review_event_id"]: item for item in detail(owner, entry)["knowledge_stages"]}
    test.assertEqual(stage({"id": entry, "source": source})["receipt"], "Knowledge stage unchanged.")
    board.action(owner, "ticket-recurrence", {"id": source, "change": "cancel"})
    for transition in ("unpark", "start", "done"):
        board.action(owner, "advance-task", {"id": source, "transition": transition, "note": "Verify the one-off result."})
    done_id = detail(owner, source)["task"]["event_id"]
    one_off = proposal(entry, done_id, "Use forty samples.")
    stage(one_off)
    test.assertEqual(stage(proposal(entry, first_proof, review_event=first_id))["receipt"], "Knowledge stage unchanged.")
    with test.subTest("the ordinary stage preserves both applied Review receipts"):
        applied, = reconcile()["applied"]
        test.assertEqual(applied["source_event_id"], done_id)
        test.assertNotIn("review_event_id", applied)
        after = detail(owner, entry)
        test.assertEqual(after["brief"], "Use forty samples.")
        retained = {item["review_event_id"]: item for item in after["knowledge_stages"] if "review_event_id" in item}
        test.assertEqual(retained, review_stages)
        ordinary, = (item for item in after["knowledge_stages"] if "review_event_id" not in item)
        test.assertEqual((ordinary["source_event_id"], ordinary["applied_event_id"]), (done_id, applied["event_id"]))
        test.assertNotIn(ordinary["applied_event_id"], {item["applied_event_id"] for item in review_stages.values()})
        test.assertEqual(stage(one_off)["receipt"], "Knowledge stage unchanged.")
        test.assertEqual(stage(proposal(entry, first_proof, review_event=first_id))["receipt"], "Knowledge stage unchanged.")
        test.assertEqual(reconcile()["applied"], [])

    moved = board.action(manager, "move-task", {"id": source, "project": "LAB"})["key"]
    stage({**proposal(conflict, second_id), "source": moved}, status=409)
    result = reconcile()
    test.assertEqual(result["applied"], [])
    test.assertEqual({item["review_event_id"] for item in result["unresolved"]}, {second_id})
    test.assertTrue(all("no longer current" in item["reason"] for item in result["unresolved"]))


class KnowledgeSweepTest(unittest.TestCase):
    def test_signed_knowledge_sweeps(self):
        board = service.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        app = board.app(portal_reader=True)
        replay_knowledge_sweeps(self, board, app, lambda: closing(open_sqlite(board.database)))

    def test_signed_recurring_knowledge_stage(self):
        board = service.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        app = board.app(portal_reader=True)
        replay_recurring_knowledge_stage(self, board, app, lambda: closing(open_sqlite(board.database)))

    def test_canceled_recurrence_preserves_exact_review_and_ordinary_done_stages(self):
        board = service.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        app = board.app(portal_reader=True)
        owner, owner_id = board.login(app, "Avery")
        project = "OPS"
        with closing(open_sqlite(board.database)) as db, write(db):
            projects.register(db, project, "Operations", owner_id)

        def note(title):
            return board.action(owner, "create-knowledge", {
                "project": project, "title": title, "brief": "Keep the original baseline.",
            })["id"]

        def advance(transition):
            board.action(owner, "advance-task", {**work, "transition": transition, "note": "Check the samples."})

        def reconcile():
            return board.action(owner, "knowledge-reconcile", {"project": project})

        review_entry, done_entry = note("Recurring evidence"), note("One-off evidence")
        source = board.action(owner, "create-task", {
            "project": project, "title": "Verify sample policy", "step": "Check the samples.",
        })["receipt"].split()[0]
        work = {"id": source}
        with patch("tasks_core.timestamp", return_value="2026-11-20T01:00:00Z"):
            board.action(owner, "ticket-recurrence", {
                **work, "change": "enable", "cadence_hours": 4, "next_at": "2026-11-20T04:00:00Z",
            })
        with patch("tasks_core.timestamp", return_value="2026-11-20T05:00:00Z"):
            self.assertEqual(board.action(owner, "recurring-tick", {"project": project})["issued"], 1)
            advance("start")
            started = board.task_event(owner, source)["event"]
            board.action(owner, "ticket-recurrence", {**work, "change": "complete", "note": "Review passed."})
            review = board.task_event(owner, source)["event"]
            board.action(owner, "ticket-recurrence", {**work, "change": "pause"})
            board.action(owner, "knowledge-stage", {
                "id": done_entry, "source": source, "brief": "Use the one-off baseline.", "source_event": started,
            }, status=409)
            board.action(owner, "ticket-recurrence", {**work, "change": "cancel"})
            historical = {"id": review_entry, "source": source, "brief": "Use the Review baseline.", "review_event": review}
            board.action(owner, "knowledge-stage", historical)
            applied_review, = reconcile()["applied"]
            self.assertEqual((applied_review["source_event_id"], applied_review["review_event_id"]), (review, review))

            for transition in ("unpark", "start", "done"):
                advance(transition)
            done = board.task_event(owner, source)["event"]
            self.assertNotEqual(done, review)
            board.action(owner, "knowledge-stage", {
                "id": done_entry, "source": source, "brief": "Use the one-off baseline.", "source_event": done,
            })
            applied_done, = reconcile()["applied"]
            self.assertEqual(applied_done["source_event_id"], done)
            self.assertNotIn("review_event_id", applied_done)
            self.assertEqual(board.action(owner, "knowledge-stage", historical)["receipt"], "Knowledge stage unchanged.")
            self.assertEqual(reconcile()["applied"], [])
            exact, = board.action(owner, "task", query_string={"id": review_entry})["knowledge_stages"]
            self.assertEqual((exact["review_event_id"], exact["applied_event_id"]), (review, applied_review["event_id"]))
