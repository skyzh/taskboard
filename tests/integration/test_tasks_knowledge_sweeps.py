"""Verify maintenance ownership and signed sweeps on a disposable shared board."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import tomllib
import unittest
from unittest.mock import patch

import test_tasks_service as service
import tasks_goal_outcomes as outcomes
import tasks_knowledge as knowledge
from tasks_knowledge import migrate_records
import tasks_projects as projects
from tasks_ring1 import mark_private, set_member
from tasks_storage import write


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

    def source(client, project, title, *, legacy=False):
        key = board.action(client, "create-task", {
            "title": title, "project": project, "step": "Check the evidence.",
        })["receipt"].split()[0]
        if legacy:
            board.action(client, "task-tag", {"id": key, "action": "add", "tag": "decision-record"})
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
    legacy, legacy_source = source(manager, "OPS", "Migrated intake record", legacy=True)
    with open_board() as db, write(db):
        migrate_records(db)
    other = knowledge(maintainer, "LAB", "Lab policy")

    assignment = {"id": owned, "dri": maintainer_id}
    assignment_path = f"/api/v1/knowledge/{owned}/maintenance-dri"
    board.action(maintainer, "knowledge-assign", assignment)
    board.action(maintainer, "knowledge-assign", {"id": owned})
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
    test.assertTrue(all(row["maintenance_dri"]["id"] == maintainer_id and row["can_reconcile"]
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
    test.assertTrue(all(row["can_assign_maintenance_dri"] for row in signed_view["items"]))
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
    filtered = json.loads(cli(manager, "knowledge-reconcile", "--project", "ops", "--dri", maintainer_id))
    test.assertEqual([(row["entry"], row["source_event_id"]) for row in filtered["applied"]], [(owned, staged[owned])])
    remainder = board.action(maintainer, "knowledge-reconcile", {"project": "OPS"})["applied"]
    test.assertEqual([row["entry"] for row in remainder], [unassigned])
    origin = {"Origin": service.ORIGIN}
    token = board.call(other_manager, "/api/v1/personal-agents/connections", method="POST", headers=origin,
                       json={"session": "Lab runner"}).json["token"]
    human_headers = {**origin, "Authorization": f"Bearer {token}"}
    applied = board.action(unauthenticated, "knowledge-reconcile", {"project": "LAB"}, headers=human_headers)
    test.assertEqual([row["entry"] for row in applied["applied"]], [other])
    test.assertEqual(board.action(manager, "knowledge-reconcile", {"project": "LAB"})["applied"], [])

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
    cross_project, = sweep(unauthenticated, "assigned", headers=headers, project="OPS")["items"]
    test.assertEqual(cross_project["key"], owned)
    test.assertTrue(cross_project["can_apply_stage"])
    test.assertFalse(cross_project["can_reconcile"])
    board.call(other_manager, f"/api/v1/knowledge/{other}/maintenance-dri", method="POST", json={"dri": local})
    assigned_local, = sweep(unauthenticated, "assigned", headers=headers)["items"]
    test.assertEqual((assigned_local["key"], assigned_local["maintenance_dri"]["id"]), (other, local))
    test.assertTrue(assigned_local["can_reconcile"])

    def relocate_legacy(ticket):
        # Simulate a legacy declassification with the old placement and assignment still present.
        with open_board() as db, write(db):
            db.execute("DELETE FROM task_tags WHERE task_id = ? AND tag = ?",
                       (projects.resolve(db, ticket), "decision-record"))
        board.call(other_manager, f"/api/v1/tasks/{ticket}/ownership", method="POST",
                   json={"action": "reopen", "reason": "Move the former Knowledge entry."})
        moved = board.call(other_manager, f"/api/v1/tasks/{ticket}/project", method="POST",
                           json={"project": "ARCH"}).json["key"]
        board.action(maintainer, "task-tag", {"id": moved, "action": "add", "tag": "decision-record"})
        for transition in ("start", "done"):
            board.action(maintainer, "advance-task", {"id": moved, "transition": transition, "note": "Verified."})
        return moved

    index, _ = source(maintainer, "LAB", "Archive workflow index", legacy=True)
    board.action(unauthenticated, "knowledge-place", {"id": index, "area": "Archive workflow", "index": "true"},
                 headers=human_headers)
    board.action(unauthenticated, "knowledge-place", {"id": other, "area": "Archive workflow"},
                 headers=human_headers)
    reclassified, _ = source(maintainer, "LAB", "Retagged runbook", legacy=True)
    board.call(other_manager, f"/api/v1/knowledge/{reclassified}/maintenance-dri", method="POST",
               json={"dri": local})
    board.action(unauthenticated, "knowledge-place", {"id": reclassified, "area": "Archive workflow"},
                 headers=human_headers)
    moved = relocate_legacy(reclassified)
    restored, = sweep(maintainer, "board", project="ARCH")["items"]
    test.assertEqual(restored["key"], moved)
    test.assertIsNone(restored["maintenance_dri"])
    test.assertNotIn("area", restored)
    lab_index = next(row for row in sweep(unauthenticated, "board", headers=headers)["items"] if row["key"] == index)
    test.assertEqual({row["key"] for row in lab_index["area_entries"]}, {other})

    moved_index = relocate_legacy(index)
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

    second_stage = next(item for item in detail(owner, entry)["knowledge_stages"]
                        if item["review_event_id"] == second_id)
    selection = {"id": entry, "staged_event": second_stage["staged_event_id"]}
    review = board.action(manager, "knowledge-stage-review", query_string=selection)
    test.assertTrue(review["can_reconcile"])
    request = {**selection, "entry_revision": review["entry_revision"]}
    with open_board() as db, write(db):
        db.execute("UPDATE recurring_review_runs SET completed_event_id = NULL WHERE completed_event_id = ?", (second_id,))
    blocked = reconcile()["unresolved"]
    test.assertTrue(any(item["entry"] == entry and item["review_event_id"] == second_id
                        and "no longer current" in item["reason"] for item in blocked))
    test.assertFalse(board.action(manager, "knowledge-stage-review", query_string=selection)["can_reconcile"])
    board.action(manager, "knowledge-stage-reconcile", request, status=409)
    with open_board() as db, write(db):
        db.execute("UPDATE recurring_review_runs SET completed_event_id = ? WHERE due_at = ?",
                   (second_id, "2026-11-20T08:00:00Z"))
    result = board.action(manager, "knowledge-stage-reconcile", request)
    test.assertEqual((result["source_event_id"], result["review_event_id"]), (second_proof, second_id))
    test.assertEqual(board.action(manager, "knowledge-stage-reconcile", request), result)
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

    covered = note("Covered recurring result")
    stage(proposal(covered, first_proof, review_event=first_id))
    board.action(manager, "edit-task-details", {
        "id": covered, "brief": "Use twenty samples for each recurring Review.", "reason": "Record the newer rule.",
        "force": True, "force_reason": "Record the updated sample count for the maintainer.",
    })
    pending, = detail(manager, covered)["knowledge_stages"]
    selection = {"id": covered, "staged_event": pending["staged_event_id"]}
    review = board.action(manager, "knowledge-stage-review", query_string=selection)
    test.assertEqual((review["review_event_id"], review["source_event_id"]), (first_id, first_proof))
    receipt = board.action(manager, "knowledge-stage-acknowledge", {
        **selection, "entry_revision": review["entry_revision"],
    })
    after, = detail(manager, covered)["knowledge_stages"]
    test.assertEqual(after["acknowledged_event_id"], receipt["event_id"])
    test.assertEqual(detail(manager, covered)["brief"], "Use twenty samples for each recurring Review.")
    evidence = board.action(manager, "task-activity", query_string={"id": covered})["items"][0]
    test.assertEqual(evidence["context"]["knowledge_review_event"], first_id)
    test.assertEqual({link["url"].split("#")[1] for link in evidence["links"]},
                     {f"event-{first_id}-log", f"event-{first_proof}-log"})

    board.action(manager, "change-ownership", {"id": source, "action": "reopen", "reason": "Move the Review ticket."})
    moved = board.action(manager, "move-task", {"id": source, "project": "LAB"})["key"]
    stage({**proposal(conflict, second_id), "source": moved}, status=409)
    result = reconcile()
    test.assertEqual(result["applied"], [])
    test.assertEqual({item["review_event_id"] for item in result["unresolved"]}, {second_id})
    test.assertTrue(all("no longer current" in item["reason"] for item in result["unresolved"]))


def replay_goal_knowledge_stage(test, board, app, open_board):
    manager, manager_id = board.login(app, "Avery")
    owner, _ = board.login(app, "Blake")
    reader, _ = board.login(app, "Sam")
    with open_board() as db, write(db):
        projects.register(db, "OPS", "Operations", manager_id)
        projects.register(db, "LAB", "Measurements", manager_id)

    def note(title, project="OPS"):
        return board.action(manager, "create-knowledge", {
            "project": project, "title": title, "brief": "Use the existing baseline.",
        })["id"]

    def action(name, data=None, *, client=owner, **query):
        return board.action(client, name, data, query_string=query)

    def complete(kind, text):
        occurrence, = (row for row in action("my-goal-occurrences", project="OPS")["items"] if row["kind"] == kind)
        return action("complete-goal-occurrence", {
            "id": source, "occurrence_key": occurrence["key"], "note": text,
            **({"force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path."} if kind == "review" else {}),
        })["event_id"]

    def stage(entry, *, client=owner, status=200, **fields):
        return board.action(client, "knowledge-stage", {"id": entry, "source": source, **fields}, status=status)

    def reconcile(project="OPS"):
        return action("knowledge-reconcile", {"project": project}, client=manager)

    entry = note("Current sample rule")
    old_entry = note("Already staged historical sample")
    generic_entry = note("Ordinary dated Goal sample")
    other_project = note("Use the shared baseline", "LAB")
    first_at, second_at = "2026-11-20T17:00:00Z", "2026-11-20T21:00:00Z"
    with patch("tasks_core.timestamp", return_value=first_at):
        action("save-goal", {"project": "OPS", "kind": "standing", "summary": "Review the sample rule."})
        source = action("my-goals", project="OPS")["standing_goal"]["ticket"]
        standing = source
        action("ticket-recurrence", {"id": source, "change": "enable", "cadence_hours": 4, "next_at": first_at})
        first = complete("review", "The first scheduled Review verified a new baseline.")
        activity = action("task-activity", id=source)
        first_item = next(row for row in activity["items"] if row["id"] == first)
        test.assertEqual(first_item["context"]["goal_occurrence"], f"review:{source}:{first_at}")
        test.assertEqual(action("task", id=source)["task"]["state"], "parked")
        stage(entry, client=reader, status=403, review_event=first, brief="Use the first Review baseline.")
        stage(entry)
        stage(entry, review_event=first, brief="Use the first Review baseline.")
        with open_board() as db, write(db):
            # This is the pre-upgrade source-only row produced by the old signed action.
            db.execute(
                """INSERT INTO knowledge_stages
                   (entry_id, source_id, base_brief, proposed_brief, source_event_id, staged_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (projects.resolve(db, old_entry), projects.resolve(db, source), "Use the existing baseline.",
                 "Use the historically staged baseline.", first, first_at),
            )
        applied = {row["entry"]: row for row in reconcile()["applied"]}
        test.assertEqual(set(applied), {entry, old_entry})
        for row in applied.values():
            test.assertEqual((row["source_event_id"], row["review_event_id"]), (first, first))

    with patch("tasks_core.timestamp", return_value=second_at):
        explore = complete("explore", "This is Explore, without a scheduled Review disposition.")
        stage(entry, status=409, review_event=explore, brief="Use invalid evidence.")
        second = complete("review", "The second scheduled Review updated the baseline again.")
        action("ticket-recurrence", {"id": source, "change": "cancel"})
        stage(entry, status=409, review_event=second, source_event=first, brief="Mixing Review receipts is invalid.")
        stage(entry, source_event=second, brief="Use the second Review baseline.")
        stage(other_project, source_event=second, brief="Use the shared Review baseline.")
        cross_project, = reconcile("LAB")["applied"]
        test.assertEqual((cross_project["entry"], cross_project["review_event_id"]), (other_project, second))
        new, = reconcile()["applied"]
        test.assertEqual((new["source_event_id"], new["review_event_id"]), (second, second))
        test.assertNotEqual(new["event_id"], applied[entry]["event_id"])
        test.assertEqual(stage(entry, review_event=first, brief="Use the first Review baseline.")["receipt"],
                         "Knowledge stage unchanged.")
        test.assertEqual(reconcile()["applied"], [])
        first_again = next(row for row in action("task-activity", id=source)["items"] if row["id"] == first)
        test.assertEqual(first_again, first_item)
        test.assertEqual(action("task", id=source)["task"]["state"], "parked")

        action("save-goal", {"project": "OPS", "kind": "dated", "summary": "Finish an ordinary dated Goal.",
                             "deadline": "2026-11-28"})
        source = next(row["ticket"] for row in action("my-goals", project="OPS")["milestones"])
        action("advance-task", {"id": source, "transition": "start", "note": "Start the ordinary work."})
        action("advance-task", {"id": source, "transition": "done", "note": "Finish the ordinary work."})
        done = next(row["id"] for row in action("task-activity", id=source)["items"] if row["action"] == "done")
        stage(generic_entry, status=409, review_event=first, brief="The Review belongs to another ticket.")
        stage(generic_entry, source_event=done, brief="Apply the ordinary dated Goal result.")
        ordinary, = reconcile()["applied"]
        test.assertEqual(ordinary["source_event_id"], done)
        test.assertNotIn("review_event_id", ordinary)
        test.assertEqual(action("task", id=standing)["task"]["state"], "parked")


def replay_typed_goal_knowledge_stage(test, board, app, open_board):
    owner, owner_id = board.login(app, "Avery")
    with open_board() as db, write(db):
        projects.set_owner(db, "T", owner_id, True)
    saved, due, cutoff = "2030-04-01T17:00:00Z", "2030-04-01T18:00:00Z", "2030-04-01T19:00:00Z"

    def action(name, fields):
        return board.action(owner, name, fields)

    def stage(proof, status=200):
        return board.action(owner, "knowledge-stage", {
            "id": entry, "source": "T-1", "review_event": proof, "brief": "Use the typed Review result.",
        }, status=status)

    with patch("tasks_core.timestamp", return_value=saved):
        action("save-goal", {"kind": "standing", "summary": "Review the typed fixture."})
        entry = action("create-knowledge", {"project": "T", "title": "Typed sample rule", "brief": "Keep the baseline."})["id"]
        with open_board() as db, write(db):
            outcomes.migrate(db, "T", outcomes.migration_plan(db, "T")["digest"])
        path = "/api/v1/goals/G-1/schedules"
        settings = {"action": "review", "state": "active", "cadence": "interval", "time_zone": "UTC",
                    "cadence_hours": 1, "anchor_at": due, "stop_after": cutoff}
        created = board.call(owner, path, method="POST", json=settings).json["goal"]
        schedule_id, = (row["schedule_id"] for row in created["schedules"] if row["action"] == "review")

    with patch("tasks_core.timestamp", return_value=due):
        with open_board() as db, write(db):
            run, = outcomes.record_due(db, due, recorded_at=due, project="T")
        params = {"goal_id": "G-1", "key": run["key"]}
        started = action("start-goal-run", params)["event_id"]
        stage(started, status=409)
        first = action("complete-goal-run", {
            **params, "note": "Complete the scheduled typed Review.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        })["event_id"]
        stage(first)

    with patch("tasks_core.timestamp", return_value=cutoff):
        with open_board() as db, write(db):
            final = next(run for run in outcomes.record_due(db, cutoff, recorded_at=cutoff, project="T")
                         if run["key"].startswith("final-review:"))
        params = {"goal_id": "G-1", "key": final["key"]}
        action("start-goal-run", params)
        final_event = action("complete-goal-run", {
            **params, "note": "Complete the separate Final Review.", "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        })["event_id"]
        stage(final_event, status=409)
        board.call(owner, f"{path}/{schedule_id}", method="PATCH",
                   json={**settings, "action": "advance", "state": "canceled"})
        with open_board() as db, write(db):
            db.execute("UPDATE goal_outcome_runs SET completed_event_id = ? WHERE goal_id = ? AND key = ?",
                       (started, "G-1", run["key"]))
        unresolved = action("knowledge-reconcile", {"project": "T"})
        test.assertEqual(unresolved["applied"], [])
        test.assertEqual(unresolved["unresolved"][0]["review_event_id"], first)
        with open_board() as db, write(db):
            db.execute("UPDATE goal_outcome_runs SET completed_event_id = ? WHERE goal_id = ? AND key = ?",
                       (first, "G-1", run["key"]))
        applied, = action("knowledge-reconcile", {"project": "T"})["applied"]
        test.assertEqual((applied["source_event_id"], applied["review_event_id"]), (first, first))
        test.assertEqual(stage(first)["receipt"], "Knowledge stage unchanged.")


def replay_knowledge_stage_acknowledgment(test, board, app, open_board):
    manager, manager_id = board.login(app, "Avery")
    maintainer, maintainer_id = board.login(app, "Blake")
    colleague, colleague_id = board.login(app, "Sam")
    with open_board() as db, write(db):
        projects.register(db, "OPS", "Operations", manager_id)
        projects.register(db, "LAB", "Measurements", maintainer_id)

    def action(name, data=None, *, client=manager, **options):
        return board.action(client, name, data, **options)

    def detail(ticket):
        return action("task", query_string={"id": ticket})

    def edit(entry, brief):
        action("edit-task-details", {
            "id": entry, "brief": brief, "reason": "Keep the current verified baseline.",
            "force": True, "force_reason": "Record the verified baseline for the maintainer.",
        })

    def source(project, title):
        ticket = action("create-task", {"project": project, "title": title, "step": "Check the evidence."},
                        client=maintainer)["receipt"].split()[0]
        for transition in ("start", "done"):
            action("advance-task", {"id": ticket, "transition": transition, "note": "Verified."}, client=maintainer)
        event = action("task-activity", query_string={"id": ticket})["items"][0]["id"]
        return ticket, event

    def stage(entry, ticket, event, proposal):
        action("knowledge-stage", {"id": entry, "source": ticket, "source_event": event, "brief": proposal},
               client=maintainer)
        return next(row["staged_event_id"] for row in detail(entry)["knowledge_stages"] if row["source"] == ticket)

    def review(entry, staged_event, **options):
        return action("knowledge-stage-review", query_string={"id": entry, "staged_event": staged_event}, **options)

    def acknowledge(entry, staged_event, revision, **options):
        return action("knowledge-stage-acknowledge", {
            "id": entry, "staged_event": staged_event, "entry_revision": revision,
            "note": "The newer guidance includes the source conclusion.",
        }, **options)

    entry = action("create-knowledge", {"project": "OPS", "title": "Verified backup cadence",
                                        "brief": "Use a verified backup."})["id"]
    action("knowledge-assign", {"id": entry, "dri": maintainer_id})
    first, first_event = source("OPS", "Check the daily cadence")
    second, second_event = source("OPS", "Check the handoff details")
    proposal = "Use the verified backup each day."
    first_stage = stage(entry, first, first_event, proposal)
    second_stage = stage(entry, second, second_event, "Wait for handoff.")
    old = review(entry, first_stage)
    test.assertEqual((old["proposed_brief"], old["source_event_id"], old["source"]), (proposal, first_event, first))
    test.assertNotIn("proposed_brief", detail(entry)["knowledge_stages"][0])
    test.assertTrue(old["can_acknowledge"])
    test.assertFalse(review(entry, first_stage, client=maintainer)["can_acknowledge"])
    review(entry, first_stage, client=colleague, status=403)
    review(entry, first_stage, client=app.test_client(), status=401)

    current = "Use a verified backup every day at 09:00 UTC."
    edit(entry, current)
    edit(entry, old["current_brief"])
    acknowledge(entry, first_stage, old["entry_revision"], status=409)
    edit(entry, current)
    reviewed = review(entry, first_stage)
    revision = reviewed["entry_revision"]
    test.assertEqual(reviewed["current_brief"], current)
    acknowledge(entry, first_stage, revision, client=maintainer, status=403)
    acknowledge(entry, first_stage, revision, client=colleague, status=403)
    test.assertEqual(len(action("knowledge-reconcile", {"project": "OPS"})["unresolved"]), 2)
    acknowledged = acknowledge(entry, first_stage, revision)
    test.assertEqual(acknowledge(entry, first_stage, revision), acknowledged)
    event = action("task-activity", query_string={"id": entry})["items"][0]
    test.assertEqual((event["id"], event["actor"], event["label"]),
                     (acknowledged["event_id"], manager_id, "Knowledge proposal acknowledged"))
    test.assertEqual(event["context"]["knowledge_source_event"], first_event)
    test.assertEqual(event["context"]["knowledge_stage_acknowledgment"],
                     {"staged_event_id": first_stage, "entry_revision": revision})
    test.assertTrue(any(link["url"].endswith(f"/#event-{first_event}-log") for link in event["links"]))
    test.assertNotIn(proposal, json.dumps(event))

    ticket = detail(entry)
    test.assertEqual(ticket["brief"], current)
    links = {row["staged_event_id"]: row for row in ticket["knowledge_stages"]}
    test.assertEqual(links[first_stage]["acknowledged_event_id"], acknowledged["event_id"])
    test.assertIsNone(links[first_stage]["applied_event_id"])
    test.assertIsNone(links[second_stage]["applied_event_id"])
    test.assertEqual(review(entry, first_stage)["entry_revision"], revision)
    remaining = action("knowledge-reconcile", {"project": "OPS"})
    test.assertEqual([row["source"] for row in remaining["unresolved"]], [second])

    replacement = stage(entry, second, second_event, "Use the verified daily backup after handoff.")
    test.assertNotEqual(second_stage, replacement)
    review(entry, second_stage, status=404)
    acknowledge(entry, second_stage, revision, status=404)
    applied, = action("knowledge-reconcile", {"project": "OPS"})["applied"]
    test.assertEqual(applied["source_event_id"], second_event)
    test.assertEqual(detail(entry)["brief"], "Use the verified daily backup after handoff.")
    test.assertEqual(acknowledge(entry, first_stage, revision), acknowledged)
    acknowledge(entry, replacement, review(entry, replacement)["entry_revision"], status=409)

    foreign, foreign_event = source("LAB", "Verify a separate project's evidence")
    foreign_stage = stage(entry, foreign, foreign_event, "Other project sample.")
    test.assertEqual(review(entry, foreign_stage)["source"], foreign)
    with open_board() as db, write(db):
        mark_private(db, "LAB", [maintainer_id, colleague_id])
    review(entry, foreign_stage, status=404)
    acknowledge(entry, foreign_stage, revision, status=404)
    test.assertNotIn(foreign_stage, [row["staged_event_id"] for row in detail(entry)["knowledge_stages"]])
    with open_board() as db, write(db):
        set_member(db, "LAB", manager_id, True)
    review(entry, foreign_stage, status=409)
    acknowledge(entry, foreign_stage, revision, status=409)


def replay_exact_knowledge_stage_reconcile(test, board, app, open_board):
    board.provider.people["Sam"]["type"] = "agent"
    manager, manager_id = board.login(app, "Avery")
    maintainer, maintainer_id = board.login(app, "Blake")
    colleague, colleague_id = board.login(app, "Sam")
    board.provider.issued.discard("Blake")
    other_session, _ = board.login(app, "Blake")
    with open_board() as db, write(db):
        projects.register(db, "OPS", "Operations", manager_id)
        projects.register(db, "LAB", "Measurements", manager_id)

    def action(client, name, body=None, **options):
        return board.action(client, name, body, **options)

    def detail(entry):
        return action(manager, "task", query_string={"id": entry})

    def new_entry(project, title):
        return action(manager, "create-knowledge", {"project": project, "title": title, "brief": "Current baseline."})["id"]

    def new_source(project, title):
        ticket = action(maintainer, "create-task", {
            "title": title, "project": project, "step": "Verify the timing.",
        })["receipt"].split()[0]
        for transition in ("start", "done"):
            action(maintainer, "advance-task", {"id": ticket, "transition": transition, "note": "Verified."})
        return ticket, action(maintainer, "task-activity", query_string={"id": ticket})["items"][0]["id"]

    def stage(entry, source, evidence, brief):
        action(maintainer, "knowledge-stage", {"id": entry, "source": source, "source_event": evidence, "brief": brief})
        return next(row["staged_event_id"] for row in detail(entry)["knowledge_stages"] if row["source"] == source)

    def review(client, entry, staged_event, status=200):
        return action(client, "knowledge-stage-review", query_string={"id": entry, "staged_event": staged_event}, status=status)

    def reconcile(client, entry, staged_event, entry_revision, status=200):
        return action(client, "knowledge-stage-reconcile", {
            "id": entry, "staged_event": staged_event, "entry_revision": entry_revision,
        }, status=status)

    def assign(entry, actor):
        action(manager, "knowledge-assign", {"id": entry, "dri": actor} if actor else {"id": entry})

    # Source numbering must not decide whether old evidence restores a superseded brief.
    with open_board() as db, write(db):
        projects.register(db, "DOC", "Documentation", manager_id)
    for reverse in (True, False):
        record = new_entry("DOC", f"Preserve the latest decision {reverse}")
        sources = [new_source("DOC", f"Check decision {reverse} {i}") for i in range(2)]
        first, newer = reversed(sources) if reverse else sources
        older = stage(record, *first, "Intermediate brief.")
        accepted = new_source("DOC", "Independently confirm the intermediate brief")
        confirmation = stage(record, *accepted, "Intermediate brief.")
        version = review(manager, record, confirmation)["entry_revision"]
        reconcile(manager, record, confirmation, version)
        stage(record, *newer, "Final decision.")
        stale = review(manager, record, older)["entry_revision"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda client: action(client, "knowledge-reconcile", {"project": "DOC"}),
                                    (manager, colleague)))
        test.assertEqual(detail(record)["brief"], "Final decision.")
        applied = [row for result in results for row in result["applied"] if row["entry"] == record]
        test.assertEqual([row["source_event_id"] for row in applied], [newer[1]])
        test.assertTrue(any(row["source"] == first[0] and "changed" in row["reason"]
                            for result in results for row in result["unresolved"]))
        reconcile(manager, record, older, stale, 409)
        events = action(manager, "task-activity", query_string={"id": record})["items"]
        links = {link["url"].split("#")[-1] for event in events for link in event.get("links", [])}
        for proof in (accepted[1], newer[1]):
            test.assertIn(f"event-{proof}-log", links)

    entry = new_entry("OPS", "Maintain the exact proposal")
    assign(entry, maintainer_id)
    source, evidence = new_source("OPS", "Verify one specific time")
    second, second_event = new_source("OPS", "Verify a separate time")
    original_stage = stage(entry, source, evidence, "Use the preliminary time.")
    second_stage = stage(entry, second, second_event, "Use the independent time.")
    old_review = review(maintainer, entry, original_stage)
    revision = old_review["entry_revision"]
    test.assertTrue(old_review["can_reconcile"])
    test.assertFalse(old_review["can_acknowledge"])
    colleague_review = review(colleague, entry, original_stage)
    test.assertTrue(colleague_review["can_reconcile"])
    test.assertFalse(colleague_review["can_withdraw"])
    test.assertFalse(colleague_review["can_acknowledge"])
    action(maintainer, "task-tag", {"id": entry, "tag": "decision-record", "action": "remove"}, status=403)
    test.assertEqual(action(maintainer, "knowledge-reconcile", {"project": "OPS"})["applied"], [])

    assign(entry, colleague_id)
    former_maintainer = review(maintainer, entry, original_stage)
    test.assertTrue(former_maintainer["can_reconcile"])
    test.assertFalse(former_maintainer["can_withdraw"])
    assign(entry, maintainer_id)
    current_stage = stage(entry, source, evidence, "Use the verified exact time.")
    reconcile(maintainer, entry, original_stage, revision, 404)

    def edit(brief):
        action(manager, "edit-task-details", {
            "id": entry, "brief": brief, "reason": "Verify the current entry.",
            "force": True, "force_reason": "Record the baseline used by this review.",
        })

    edit("Temporary baseline.")
    test.assertFalse(review(maintainer, entry, current_stage)["can_reconcile"])
    newer_revision = review(maintainer, entry, current_stage)["entry_revision"]
    reconcile(maintainer, entry, current_stage, newer_revision, 409)
    edit("Current baseline.")
    reconcile(maintainer, entry, current_stage, revision, 409)
    revision = review(maintainer, entry, current_stage)["entry_revision"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts = list(pool.map(lambda client: reconcile(client, entry, current_stage, revision),
                                 (maintainer, other_session)))
    test.assertEqual(receipts[0], receipts[1])
    event_id = receipts[0]["event_id"]
    test.assertEqual(receipts[0]["source_event_id"], evidence)
    ticket = detail(entry)
    test.assertEqual(ticket["brief"], "Use the verified exact time.")
    projections = {row["staged_event_id"]: row for row in ticket["knowledge_stages"]}
    test.assertEqual(projections[current_stage]["applied_event_id"], event_id)
    test.assertIsNone(projections[second_stage]["applied_event_id"])
    activity = action(manager, "task-activity", query_string={"id": entry})["items"]
    confirmed, = [event for event in activity if "knowledge_stage_application" in event.get("context", {})]
    test.assertEqual((confirmed["id"], confirmed["actor"]), (event_id, maintainer_id))
    test.assertTrue(any(link["url"].endswith(f"/#event-{evidence}-log") for link in confirmed["links"]))
    test.assertFalse(review(maintainer, entry, current_stage)["can_reconcile"])
    assign(entry, None)
    test.assertEqual(reconcile(maintainer, entry, current_stage, revision), receipts[0])
    test.assertEqual(detail(entry)["brief"], "Use the verified exact time.")

    assign(entry, maintainer_id)
    second_stage = stage(entry, second, second_event, "The exact time includes handoff.")
    second_revision = review(maintainer, entry, second_stage)["entry_revision"]
    covered = action(manager, "knowledge-stage-acknowledge", {
        "id": entry, "staged_event": second_stage, "entry_revision": second_revision,
    })["event_id"]
    reconcile(maintainer, entry, second_stage, second_revision, 409)
    test.assertEqual(review(maintainer, entry, second_stage)["acknowledged_event_id"], covered)

    reopened, reopened_event = new_source("OPS", "Verify a source before reopening")
    reopened_stage = stage(entry, reopened, reopened_event, "Use the repeated result.")
    reopened_revision = review(maintainer, entry, reopened_stage)["entry_revision"]
    board.call(maintainer, f"/api/v1/tasks/{reopened}/ownership", method="POST", json={
        "action": "reopen", "reason": "Collect new evidence.",
    })
    for transition in ("start", "done"):
        action(maintainer, "advance-task", {"id": reopened, "transition": transition, "note": "New result."})
    test.assertFalse(review(maintainer, entry, reopened_stage)["can_reconcile"])
    reconcile(maintainer, entry, reopened_stage, reopened_revision, 409)
    test.assertEqual(detail(entry)["brief"], "Use the verified exact time.")

    restricted_entry = new_entry("LAB", "Keep a private exact receipt")
    assign(restricted_entry, maintainer_id)
    lab_source, lab_event = new_source("LAB", "Verify the private timing")
    lab_stage = stage(restricted_entry, lab_source, lab_event, "Private exact timing.")
    cross_stage = stage(entry, lab_source, lab_event, "Unrelated project timing.")
    lab_revision = review(maintainer, restricted_entry, lab_stage)["entry_revision"]
    with open_board() as db, write(db):
        mark_private(db, "LAB", [manager_id, maintainer_id])
    reconcile(colleague, restricted_entry, lab_stage, lab_revision, 404)
    reconcile(manager, entry, cross_stage, revision, 409)
    with open_board() as db, write(db):
        set_member(db, "LAB", maintainer_id, False)
    reconcile(maintainer, restricted_entry, lab_stage, lab_revision, 404)
    with open_board() as db, write(db):
        set_member(db, "LAB", maintainer_id, True)
    test.assertEqual(reconcile(maintainer, restricted_entry, lab_stage, lab_revision)["source_event_id"], lab_event)

    def withdraw(client, staged_event, entry_revision, status=200):
        return action(client, "knowledge-stage-withdraw", {
            "id": entry, "staged_event": staged_event, "entry_revision": entry_revision,
        }, status=status)

    withdraw(maintainer, original_stage, revision, 404)
    withdraw(maintainer, current_stage, revision, 409)
    withdraw(maintainer, second_stage, second_revision, 409)
    withdraw(colleague, reopened_stage, reopened_revision, 403)
    edit("Updated policy while reviewing the proposal.")
    withdraw(maintainer, reopened_stage, reopened_revision, 409)

    stages = {row["staged_event_id"] for row in detail(entry)["knowledge_stages"]}
    before_source = action(maintainer, "task-activity", query_string={"id": reopened})
    browser_detail = board.call(maintainer, "/api/v1/knowledge", query_string={"entry": entry}).json["items"][0]
    current_revision = review(maintainer, entry, reopened_stage)["entry_revision"]
    test.assertEqual(browser_detail["stage_entry_revision"], current_revision)
    unprivileged = board.call(colleague, "/api/v1/knowledge", query_string={"entry": entry}).json["items"][0]
    test.assertNotIn("stage_entry_revision", unprivileged)
    test.assertTrue(unprivileged["can_apply_stage"])
    test.assertFalse(unprivileged["can_withdraw_stage"])
    path = f"/api/v1/tasks/{entry}/knowledge-stages/{reopened_stage}/withdraw"
    board.call(colleague, path, method="POST", status=403, json={"entry_revision": current_revision})
    receipt = board.call(maintainer, path, method="POST", json={"entry_revision": current_revision}).json
    signed_receipt = withdraw(other_session, reopened_stage, current_revision)
    test.assertEqual(receipt, {key: signed_receipt[key] for key in receipt})
    test.assertEqual(detail(entry)["brief"], "Updated policy while reviewing the proposal.")
    test.assertEqual({row["staged_event_id"] for row in detail(entry)["knowledge_stages"]}, stages - {reopened_stage})
    test.assertEqual(action(maintainer, "task-activity", query_string={"id": reopened}), before_source)
    audit = next(event for event in action(manager, "task-activity", query_string={"id": entry})["items"]
                 if event["id"] == receipt["event_id"])
    test.assertEqual(audit["actor"], maintainer_id)
    test.assertEqual(audit["context"]["knowledge_stage_withdrawal"], {
        "staged_event_id": reopened_stage, "entry_revision": current_revision,
    })
    restaged = stage(entry, reopened, reopened_event, "Use the repeated result.")
    test.assertNotEqual(restaged, reopened_stage)
    test.assertEqual(signed_receipt, withdraw(maintainer, reopened_stage, current_revision))
    test.assertTrue(review(maintainer, entry, restaged)["can_withdraw"])
    archive = action(manager, "knowledge-archive", {"id": entry, "archived": True, "expected_revision": 0})
    test.assertFalse(review(maintainer, entry, restaged)["can_withdraw"])
    archived_detail = board.call(maintainer, "/api/v1/knowledge", query_string={"entry": entry}).json["items"][0]
    test.assertNotIn("stage_entry_revision", archived_detail)
    withdraw(maintainer, restaged, current_revision, 409)
    test.assertEqual(signed_receipt, withdraw(maintainer, reopened_stage, current_revision))
    action(manager, "knowledge-archive", {"id": entry, "archived": False,
                                         "expected_revision": archive["archive_revision"]})
    test.assertTrue(review(maintainer, entry, restaged)["can_withdraw"])


class KnowledgeSweepTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()

    def open_board(self):
        return closing(self.board.connect())

    def test_long_knowledge_confirmation_applies_only_to_the_saved_proposal(self):
        board = self.board
        manager, manager_id = board.login(board.app(portal_reader=True), "Avery")
        with self.open_board() as db, write(db):
            projects.register(db, "OPS", "Operations", manager_id)

        def action(name, **data):
            return board.action(manager, name, data)

        def entry(title):
            return action("create-knowledge", project="OPS", title=title, brief="Original.")["id"]

        def detail(key):
            return board.action(manager, "task", query_string={"id": key})

        created = action("create-task", project="OPS", title="Verify the samples", step="Compare results.")
        source = created["receipt"].split()[0]
        for transition in ("start", "done"):
            action("advance-task", id=source, transition=transition, note="Checked.")
        event = board.action(manager, "task-activity", query_string={"id": source})["items"][0]["id"]
        evidence = {"source": source, "source_event": event}
        short, long, archived = entry("Summary"), entry("Full report"), entry("Previous report")
        action("knowledge-stage", id=short, brief="Updated.", **evidence)
        proposal = {**evidence, "id": long, "brief": "A" * 12001}
        confirmation = {"force_text": True, "force_text_reason": "Preserve the complete report."}
        board.action(manager, "knowledge-stage", proposal, status=400)
        action("knowledge-stage", **proposal, **confirmation)
        board.action(manager, "knowledge-stage", {**proposal, "brief": "B" * 12001}, status=400)
        action("knowledge-stage", **{**proposal, "id": archived}, **confirmation)
        archive = action("knowledge-archive", id=archived, archived=True, expected_revision=0)

        # A failure after the first edit must leave both stages available for retry.
        apply = knowledge.apply_stage

        def interrupt(db, entry, stage, *args, **kwargs):
            if stage["proposed_brief"] == proposal["brief"]:
                raise ValueError("Interrupted second edit.")
            return apply(db, entry, stage, *args, **kwargs)

        with patch.object(knowledge, "apply_stage", interrupt):
            error = board.action(manager, "knowledge-reconcile", {"project": "OPS"}, status=409)
            self.assertEqual(error["error"], "Interrupted second edit.")
        self.assertEqual(detail(short)["brief"], "Original.")
        self.assertEqual(detail(long)["brief"], "Original.")

        result = action("knowledge-reconcile", project="OPS")
        self.assertEqual([(item["entry"], item["source_event_id"]) for item in result["applied"]],
                         [(short, event), (long, event)])
        self.assertEqual(detail(short)["brief"], "Updated.")
        self.assertEqual(detail(long)["brief"], proposal["brief"])
        self.assertEqual(detail(archived)["brief"], "Original.")
        self.assertEqual(action("knowledge-reconcile", project="OPS")["applied"], [])

        action("knowledge-archive", id=archived, archived=False, expected_revision=archive["archive_revision"])
        staged = detail(archived)["knowledge_stages"][0]["staged_event_id"]
        target = {"id": archived, "staged_event": staged}
        review = board.action(manager, "knowledge-stage-review", query_string=target)
        receipt = action("knowledge-stage-reconcile", **target, entry_revision=review["entry_revision"])
        self.assertEqual(receipt["source_event_id"], event)
        self.assertEqual(detail(archived)["brief"], proposal["brief"])

    def test_signed_exact_knowledge_stage_reconcile(self):
        board = self.board
        replay_exact_knowledge_stage_reconcile(self, board, board.app(portal_reader=True),
                                              self.open_board)

    def test_exact_knowledge_reconciliation_uses_visible_activity_before_completion(self):
        board = self.board
        app = board.app(portal_reader=True)
        maintainer, maintainer_id = board.login(app, "Avery")
        author, author_id = board.login(app, "Blake")
        source = board.action(author, "create-task", {
            "title": "Check the sample size", "step": "Verify the range.",
        })["receipt"].split()[0]
        board.action(author, "advance-task", {"id": source, "transition": "start", "note": "Verify the range."})

        def source_activity():
            return board.action(author, "task-activity", query_string={"id": source})["items"]

        def checkpoint(note):
            board.action(author, "record-checkpoint", {"id": source, "note": note})
            return source_activity()[0]

        def proposal(title, event):
            entry = board.action(maintainer, "create-knowledge", {
                "project": "T", "title": title, "brief": "Use ten samples.",
            })["id"]
            board.action(author, "knowledge-stage", {
                "id": entry, "source": source, "source_event": event, "brief": "Use twenty samples.",
            })
            stages = board.action(maintainer, "task", query_string={"id": entry})["knowledge_stages"]
            return {"id": entry, "staged_event": stages[0]["staged_event_id"]}

        evidence = checkpoint("Twenty samples matched the reference.")
        active = proposal("Sample count", evidence["id"])
        finished_evidence = checkpoint("Twenty samples also matched on repeat.")
        finished = proposal("Sample count for repeated measurements", finished_evidence["id"])
        removed = checkpoint("Discard this superseded result.")
        deleted = proposal("Sample count pending a correction", removed["id"])
        wrong_ticket_event = board.action(maintainer, "task-activity", query_string={"id": active["id"]})["items"][0]["id"]
        board.action(author, "knowledge-stage", {
            "id": active["id"], "source": source, "source_event": wrong_ticket_event, "brief": "Use thirty samples.",
        }, status=409)
        bulk = board.action(maintainer, "knowledge-reconcile", {"project": "T"})
        self.assertEqual(bulk["applied"], [])
        self.assertEqual(len(bulk["unresolved"]), 3)
        self.assertEqual({item["reason"] for item in bulk["unresolved"]}, {"Awaiting a settled source and proposed brief."})

        review = board.action(maintainer, "knowledge-stage-review", query_string=active)
        self.assertTrue(review["can_reconcile"])
        path = f"/api/v1/knowledge/{active['id']}/stages/{active['staged_event']}"
        review.pop("next_step")
        self.assertEqual(board.call(maintainer, path).json, review)
        browser_receipt = board.call(maintainer, path + "/apply", method="POST", json={
            "entry_revision": review["entry_revision"],
        }).json
        request = {**active, "entry_revision": review["entry_revision"]}
        receipt = board.action(maintainer, "knowledge-stage-reconcile", request)
        self.assertEqual(browser_receipt, {key: value for key, value in receipt.items() if key != "next_step"})
        self.assertEqual(receipt["source_event_id"], evidence["id"])
        self.assertEqual(receipt["staged_event_id"], active["staged_event"])
        self.assertEqual([row for row in source_activity() if row["id"] == evidence["id"]], [evidence])
        self.assertEqual(evidence["actor"], author_id)
        detail = board.action(maintainer, "task", query_string={"id": active["id"]})
        self.assertEqual(detail["brief"], "Use twenty samples.")
        activity = board.action(maintainer, "task-activity", query_string={"id": active["id"]})["items"]
        application, = [row for row in activity if "knowledge_stage_application" in row.get("context", {})]
        self.assertEqual((application["id"], application["actor"]), (receipt["event_id"], maintainer_id))

        removed_review = board.action(maintainer, "knowledge-stage-review", query_string=deleted)
        self.assertTrue(removed_review["can_reconcile"])
        board.action(author, "delete-activity", {"id": source, "event": removed["id"]})
        self.assertFalse(board.action(maintainer, "knowledge-stage-review", query_string=deleted)["can_reconcile"])
        board.action(maintainer, "knowledge-stage-reconcile", {
            **deleted, "entry_revision": removed_review["entry_revision"],
        }, status=409)

        board.action(author, "delete-activity", {"id": source, "event": evidence["id"]})
        board.action(author, "advance-task", {"id": source, "transition": "done", "note": "Sample size confirmed."})
        self.assertEqual(board.action(maintainer, "knowledge-stage-reconcile", request), receipt)
        finished_review = board.action(maintainer, "knowledge-stage-review", query_string=finished)
        self.assertTrue(finished_review["can_reconcile"])
        after_done = board.action(maintainer, "knowledge-reconcile", {"project": "T"})
        self.assertEqual([item["entry"] for item in after_done["applied"]], [finished["id"]])
        applied, = after_done["applied"]
        self.assertEqual((applied["entry"], applied["source_event_id"]), (finished["id"], finished_evidence["id"]))
        unresolved, = after_done["unresolved"]
        self.assertEqual((unresolved["entry"], unresolved["reason"]),
                         (deleted["id"], "The exact source Activity is no longer available."))
        detail = board.action(maintainer, "task", query_string={"id": deleted["id"]})
        self.assertEqual(detail["brief"], "Use ten samples.")

    def test_project_knowledge_reconciliation_rejects_deleted_recurring_evidence(self):
        board = self.board
        owner, owner_id = board.login(board.app(portal_reader=True), "Avery")
        project = "OPS"
        with self.open_board() as db, write(db):
            projects.register(db, project, "Operations", owner_id)
        source = board.action(owner, "create-task", {
            "project": project, "title": "Review sample count", "step": "Check the samples.",
        })["receipt"].split()[0]
        with patch("tasks_core.timestamp", return_value="2026-11-20T01:00:00Z"):
            board.action(owner, "ticket-recurrence", {
                "id": source, "change": "enable", "cadence_hours": 4, "next_at": "2026-11-20T04:00:00Z",
            })
        with patch("tasks_core.timestamp", return_value="2026-11-20T05:00:00Z"):
            self.assertEqual(board.action(owner, "recurring-tick", {"project": project})["issued"], 1)
            board.action(owner, "advance-task", {"id": source, "transition": "start", "note": "Check the samples."})
            evidence = board.task_event(owner, source)["event"]
            board.action(owner, "ticket-recurrence", {"id": source, "change": "complete", "note": "Review passed."})
            review = board.task_event(owner, source)["event"]

        def propose(title, source_event):
            entry = board.action(owner, "create-knowledge", {
                "project": project, "title": title, "brief": "Use ten samples.",
            })["id"]
            board.action(owner, "knowledge-stage", {
                "id": entry, "source": source, "source_event": source_event, "review_event": review,
                "brief": "Use twenty samples.",
            })
            return entry

        removed_evidence = propose("Sample count in Review evidence", evidence)
        valid = propose("Sample count in Review outcome", review)
        board.action(owner, "delete-activity", {"id": source, "event": evidence})
        first = board.action(owner, "knowledge-reconcile", {"project": project})
        self.assertEqual([item["entry"] for item in first["applied"]], [valid])
        applied, = first["applied"]
        self.assertEqual((applied["entry"], applied["review_event_id"]), (valid, review))
        self.assertEqual([item["entry"] for item in first["unresolved"]], [removed_evidence])

        removed_review = propose("Sample count in the original Review", review)
        board.action(owner, "delete-activity", {"id": source, "event": review})
        second = board.action(owner, "knowledge-reconcile", {"project": project})
        self.assertEqual(second["applied"], [])
        self.assertEqual({item["entry"] for item in second["unresolved"]}, {removed_evidence, removed_review})
        self.assertEqual({item["reason"] for item in second["unresolved"]},
                         {"The exact source Activity is no longer available."})
        detail = board.action(owner, "task", query_string={"id": valid})
        self.assertEqual(detail["brief"], "Use twenty samples.")
        self.assertEqual(detail["knowledge_stages"][0]["applied_event_id"], applied["event_id"])

    def test_signed_knowledge_stage_acknowledgment(self):
        board = self.board
        replay_knowledge_stage_acknowledgment(self, board, board.app(portal_reader=True),
                                             self.open_board)

    def test_pull_brain(self):
        board = self.board
        app = board.app(portal_reader=True)
        manager, manager_id = board.login(app, "Avery")
        reader, reader_id = board.login(app, "Blake")
        with self.open_board() as db, write(db):
            projects.register(db, "T", "Taskboard", manager_id)
            projects.register(db, "LAB", "Restricted", manager_id)
            mark_private(db, "LAB", [manager_id, reader_id])

        def create(project):
            return board.action(manager, "create-knowledge", {
                "project": project, "title": "Guide", "brief": f"{project} guidance ☕",
            })["id"]

        key, private = create("T"), create("LAB")
        public = board.call(app.test_client(), "/api/v1/knowledge").json["items"]
        self.assertEqual([row["key"] for row in public], [key])
        index = board.action(reader, "pull-brain")["items"]
        self.assertEqual([item["key"] for item in index], [key, private])
        self.assertEqual(set(index[0]), {"key", "version", "modified_at"})

        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / f"{key}.md"
            other = root / f"{private}.md"

            def sync(expected, *args):
                actions = []
                status, output, errors = board.shared_cli(reader, "pull-brain", directory, *args, actions=actions)
                self.assertEqual(status, 0, errors)
                self.assertEqual(actions.count("pull-brain"), 1 + expected)
                self.assertIn(f"{expected} downloaded", output)
                return errors

            sync(2)
            original = path.read_text()
            meta = tomllib.loads(original.split("+++")[1])
            self.assertEqual(meta["modified_at"], index[0]["modified_at"])
            self.assertTrue(meta["synced_at"])
            self.assertIn("T guidance ☕", original)
            self.assertIn("LAB guidance", other.read_text())
            sync(0)
            self.assertEqual(path.read_text(), original)
            board.action(manager, "edit-task-details", {
                "id": key, "brief": "Revised", "reason": "Correct rule.",
                "force": True, "force_reason": "Correct before assignment.",
            })
            sync(0, "--project", "lab")
            self.assertEqual(path.read_text(), original)
            sync(1)
            self.assertIn("Revised", path.read_text())
            path.write_text(original + "Local note")
            self.assertIn("modified locally", sync(0))
            self.assertEqual(path.read_text(), original + "Local note")
            with self.open_board() as db, write(db):
                set_member(db, "LAB", reader_id, False)
            board.action(reader, "pull-brain", query_string={"id": private}, status=404)
            sync(0)
            self.assertFalse(other.exists())
            self.assertEqual(list(root.glob("*.md")), [path])
            self.assertIn("LAB guidance", next((root / ".withdrawn").glob("*.txt")).read_text())
            path.unlink()  # Remove the edited fixture to exercise a missing entry.
            sync(1)
            self.assertIn("Revised", path.read_text())
            board.action(manager, "knowledge-archive", {
                "id": key, "archived": True, "expected_revision": 0,
            })
            sync(0)
            self.assertFalse(path.exists())
            self.assertEqual(board.action(reader, "pull-brain", query_string={"id": key})["items"], [])

    def test_signed_knowledge_sweeps(self):
        board = self.board
        app = board.app(portal_reader=True)
        replay_knowledge_sweeps(self, board, app, self.open_board)

    def test_project_writers_maintain_knowledge_on_signed_and_browser_routes(self):
        board = self.board
        board.provider.people["Quinn"]["type"] = "agent"
        app = board.app(portal_reader=True, project_roster={
            board.provider.people[name]["sub"]: name for name in ("Avery", "Blake")
        })
        manager, manager_id = board.login(app, "Avery")
        writer, writer_id = board.login(app, "Blake")
        reader, _ = board.login(app, "Quinn")
        browser, browser_id = board.login(app, "Sam")
        with self.open_board() as db, write(db):
            projects.register(db, "T", "Taskboard", manager_id)
            projects.register(db, "LAB", "Restricted project", manager_id)
            mark_private(db, "LAB", [manager_id, writer_id])

        def note(title, project="T"):
            return board.action(manager, "create-knowledge", {
                "project": project, "title": title, "brief": "Keep the original example.",
            })["id"]

        entry, index = note("Example guidance"), note("Examples index")
        path = f"/api/v1/knowledge/{entry}"
        private = note("Restricted guidance", "LAB")
        query = {"id": entry}
        original = board.action(manager, "task", query_string=query)["task"]
        log = {**query, "note": "The example matches the source."}
        backfill = {**log, "kind": "checkpoint", "occurred_at": "2025-06-02T00:00:00Z",
                    "source_url": "https://example.test/history", "source_author": "Example author",
                    "request_key": "knowledge:original-checkpoint"}
        action = board.action
        for name, fields in (
            ("record-activity", log), ("record-checkpoint", log), ("backfill-activity", backfill),
            ("knowledge-place", {**query, "area": "Examples", "index": "true"}),
            ("knowledge-assign", {**query, "dri": writer_id}), ("knowledge-reconcile", {"project": "T"}),
        ):
            with self.subTest(name=name):
                action(reader, name, fields, status=403)

        action(reader, "record-activity", {**log, "id": private}, status=404)
        action(reader, "knowledge-assign", {"id": private, "dri": writer_id}, status=404)
        confirmed = {**log, "force": True, "force_reason": "Record the verified example for future maintainers."}
        advisory = action(writer, "record-checkpoint", log, status=409)
        self.assertEqual(advisory["code"], "PEER_CONTENT_CONFIRMATION_REQUIRED")
        self.assertIn("no assigned Knowledge maintainer", advisory["error"])
        action(writer, "record-activity", {**confirmed, "id": private})
        action(writer, "record-activity", confirmed)
        action(writer, "record-checkpoint", confirmed)
        board.call(browser, f"/api/v1/tasks/{entry}/activity/checkpoint", method="POST", json={"note": log["note"]})
        assignment = path + "/maintenance-dri"
        initial = board.call(browser, assignment, method="POST", json={"dri": writer_id}).json
        self.assertIsNone(initial["previous_knowledge_dri"])
        self.assertEqual(initial["knowledge_dri"], writer_id)
        self.assertNotIn("assignment_advisory", initial)
        maintenance_read = {"entry": entry}
        writer_entry = board.call(writer, "/api/v1/knowledge", query_string=maintenance_read).json["items"][0]
        manager_entry = board.call(manager, "/api/v1/knowledge", query_string=maintenance_read).json["items"][0]
        self.assertNotIn("placement_advisory", writer_entry)
        self.assertIn("Someone else owns", manager_entry["placement_advisory"])
        action(writer, "record-checkpoint", {**log, "note": "Maintainer checkpoint."})

        own_transfer = action(writer, "knowledge-assign", {**query, "dri": browser_id})
        self.assertEqual((own_transfer["previous_knowledge_dri"], own_transfer["knowledge_dri"]),
                         (writer_id, browser_id))
        self.assertNotIn("assignment_advisory", own_transfer)

        other_transfer = action(writer, "knowledge-assign", {**query, "dri": manager_id})
        self.assertEqual((other_transfer["previous_knowledge_dri"], other_transfer["knowledge_dri"]),
                         (browser_id, manager_id))
        self.assertEqual(other_transfer["maintenance_dri"]["id"], manager_id)
        self.assertIn("maintained by someone else", other_transfer["assignment_advisory"])
        self.assertIn("from Sam to Avery", other_transfer["receipt"])
        latest = action(writer, "task-activity", query_string=query)["items"][0]
        self.assertEqual((latest["actor"], latest["note"]), (writer_id, other_transfer["receipt"]))
        self.assertEqual((latest["context"]["previous_knowledge_dri"], latest["context"]["knowledge_dri"]),
                         (browser_id, manager_id))
        other_maintainer = action(writer, "record-checkpoint", log, status=409)
        self.assertIn("maintained by Avery", other_maintainer["error"])

        repeated = action(writer, "knowledge-assign", {**query, "dri": manager_id})
        self.assertEqual(repeated["receipt"], "Knowledge DRI unchanged.")
        self.assertNotIn("assignment_advisory", repeated)
        self.assertEqual(action(writer, "task-activity", query_string=query)["items"][0], latest)

        browser_transfer = board.call(browser, assignment, method="POST", json={"dri": writer_id}).json
        self.assertEqual((browser_transfer["previous_knowledge_dri"], browser_transfer["knowledge_dri"]),
                         (manager_id, writer_id))
        self.assertEqual(browser_transfer["assignment_advisory"], other_transfer["assignment_advisory"])
        cleared = action(writer, "knowledge-assign", query)
        self.assertIsNone(cleared["maintenance_dri"])
        self.assertNotIn("assignment_advisory", cleared)

        action(reader, "knowledge-place", {"id": private, "area": "Examples"}, status=404)
        area_index = action(writer, "knowledge-place", {"id": index, "area": "Examples", "index": "true"})
        peer_entry = board.call(browser, "/api/v1/knowledge", query_string={"entry": entry}).json["items"][0]
        self.assertIn("Someone else owns", peer_entry["placement_advisory"])
        self.assertIn("Someone else owns", area_index["placement_advisory"])
        owner_entry = board.call(manager, "/api/v1/knowledge", query_string={"entry": entry}).json["items"][0]
        self.assertNotIn("placement_advisory", owner_entry)
        reader_entry = board.call(reader, "/api/v1/knowledge", query_string={"entry": entry}).json["items"][0]
        self.assertFalse(reader_entry["can_place"])
        self.assertNotIn("placement_advisory", reader_entry)
        placed = board.call(browser, path + "/placement", method="POST", json={"area": "Examples"}).json
        self.assertEqual(placed["placement_advisory"], peer_entry["placement_advisory"])
        unchanged = action(writer, "knowledge-place", {**query, "area": "Examples"})
        self.assertEqual(unchanged["receipt"], "Knowledge area unchanged.")
        self.assertNotIn("placement_advisory", unchanged)
        action(writer, "knowledge-place", {**query, "area": "Examples", "index": "true"}, status=409)
        another = action(writer, "create-knowledge", {
            "project": "T", "title": "Second area", "brief": "Examples for other topics.",
        })["id"]
        action(writer, "knowledge-place", {"id": another, "area": "Other examples", "index": "true"})
        moved = action(manager, "knowledge-place", {**query, "area": "Other examples"})
        self.assertEqual(moved["area"], "Other examples")
        self.assertNotIn("placement_advisory", moved)

        before = action(writer, "task", query_string=query)
        board.call(browser, "/api/v1/raft/backfill-activity", method="POST", json=backfill, status=403)
        saved = action(writer, "backfill-activity", backfill)
        self.assertEqual(action(writer, "backfill-activity", backfill), saved)
        historical, = [event for event in action(writer, "task-activity", query_string=query)["items"]
                       if event.get("backfill")]
        self.assertEqual((historical["id"], historical["actor"], historical["source"]),
                         (saved["event_id"], writer_id, {"url": backfill["source_url"], "author": backfill["source_author"]}))
        self.assertGreater(saved["written_at"], saved["occurred_at"])
        after = action(writer, "task", query_string=query)
        self.assertEqual(after["last_activity"], before["last_activity"])
        self.assertEqual((after["task"]["event_id"], after["task"]["state"]), (original["event_id"], original["state"]))

        def stage(target):
            source = action(writer, "create-task", {"project": "T", "title": "Check evidence", "step": "Run the sample."})
            ticket = source["receipt"].split()[0]
            for transition in ("start", "done"):
                action(writer, "advance-task", {"id": ticket, "transition": transition, "note": "Verified."})
            evidence = action(writer, "task-activity", query_string={"id": ticket})["items"][0]["id"]
            action(writer, "knowledge-stage", {"id": target, "source": ticket,
                                                 "source_event": evidence, "brief": "Use the verified example."})
            exact, = action(manager, "task", query_string={"id": target})["knowledge_stages"]
            return exact["staged_event_id"], evidence

        staged, evidence = stage(entry)
        proposal = f"{path}/stages/{staged}"
        read_only = board.call(reader, proposal).json
        self.assertEqual((read_only["proposed_brief"], read_only["source_event_id"]),
                         ("Use the verified example.", evidence))
        for flag in ("can_acknowledge", "can_reconcile", "can_withdraw"):
            self.assertFalse(read_only[flag])
        review = board.call(browser, proposal).json
        self.assertTrue(review["can_reconcile"])
        self.assertFalse(review["can_withdraw"])
        revision = {"entry_revision": review["entry_revision"]}
        board.call(reader, proposal + "/apply", method="POST", json=revision, status=403)
        result = board.call(browser, proposal + "/apply", method="POST", json=revision).json
        self.assertEqual(result["source_event_id"], evidence)
        _, bulk_evidence = stage(index)
        bulk = board.call(writer, "/api/v1/projects/T/knowledge/reconcile", method="POST", json={}).json
        applied, = bulk["applied"]
        self.assertEqual((applied["entry"], applied["source_event_id"]), (index, bulk_evidence))

        action(manager, "knowledge-archive", {**query, "archived": True, "expected_revision": 0})
        self.assertFalse(action(writer, "task", query_string=query)["can_log_activity"])
        action(writer, "record-activity", confirmed, status=409)
        action(writer, "backfill-activity", backfill, status=409)
        action(writer, "knowledge-assign", {**query, "dri": writer_id}, status=409)
        board.call(writer, path + "/placement", method="POST", json={"area": "Examples"}, status=409)

    def test_knowledge_creation_can_file_in_an_available_area(self):
        board = self.board
        app = board.app(portal_reader=True)
        manager, manager_id = board.login(app, "Avery")
        writer, _ = board.login(app, "Blake")
        browser, _ = board.login(app, "Sam")
        with self.open_board() as db, write(db):
            projects.register(db, "T", "Taskboard", manager_id)
            projects.register(db, "LAB", "Restricted project", manager_id)
            mark_private(db, "LAB", [manager_id])

        def draft(title, **extra):
            return {"project": "T", "title": title, "brief": "Keep the verified examples.", **extra}

        index = board.action(writer, "create-knowledge", draft("Example index"))
        self.assertIn("unfiled", index["placement_advisory"])
        board.action(writer, "knowledge-place", {"id": index["id"], "area": "Examples", "index": "true"})
        restricted = board.action(manager, "create-knowledge", draft("Private index", project="LAB"))
        board.action(manager, "knowledge-place", {"id": restricted["id"], "area": "Private examples", "index": "true"})

        filed = board.action(writer, "create-knowledge", draft("Agent note", area="Examples"))
        self.assertEqual(filed["area"], "Examples")
        self.assertNotIn("placement_advisory", filed)
        browser_filed = board.call(
            browser, "/api/v1/knowledge", method="POST", json=draft("Browser note", area="Examples"), status=201,
        ).json
        self.assertEqual(browser_filed["area"], "Examples")
        unfiled = board.call(browser, "/api/v1/knowledge", method="POST", json=draft("Unfiled note"), status=201).json
        self.assertIn("unfiled", unfiled["placement_advisory"])

        in_area = board.call(browser, "/api/v1/knowledge", query_string={"project": "T", "area": "Examples"}).json
        self.assertEqual({item["key"] for item in in_area["items"]}, {index["id"], filed["id"], browser_filed["id"]})
        unfiled_items = board.call(browser, "/api/v1/knowledge", query_string={"project": "T", "unfiled": "true"}).json
        self.assertEqual([item["key"] for item in unfiled_items["items"]], [unfiled["id"]])

        board.action(manager, "knowledge-archive", {"id": index["id"], "archived": True, "expected_revision": 0})
        for invalid in ("Missing", "Private examples", "Examples"):
            with self.subTest(area=invalid):
                board.action(writer, "create-knowledge", draft("Rejected note", area=invalid), status=400)
        rejected = board.call(browser, "/api/v1/knowledge", query_string={"project": "T", "q": "Rejected note"}).json
        self.assertEqual(rejected["items"], [])

    def test_signed_recurring_knowledge_stage(self):
        board = self.board
        app = board.app(portal_reader=True)
        replay_recurring_knowledge_stage(self, board, app, self.open_board)

    def test_signed_completed_goal_review_knowledge_stage(self):
        board = self.board
        replay_goal_knowledge_stage(self, board, board.app(portal_reader=True), self.open_board)

    def test_signed_completed_typed_goal_review_knowledge_stage(self):
        board = self.board
        replay_typed_goal_knowledge_stage(self, board, board.app(portal_reader=True),
                                          self.open_board)

    def test_canceled_recurrence_preserves_exact_review_and_ordinary_done_stages(self):
        board = self.board
        app = board.app(portal_reader=True)
        owner, owner_id = board.login(app, "Avery")
        project = "OPS"
        with self.open_board() as db, write(db):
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
