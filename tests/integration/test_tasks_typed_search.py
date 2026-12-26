"""Replay compact typed results and exact reads through signed Taskboard routes."""

from contextlib import closing
from unittest.mock import patch

import test_tasks_service as service
from tasks_activity_deletions import delete
from tasks_core import record, timestamp
from tasks_projects import register
from tasks_storage import supports_streaming_search, write


SEARCH = "/api/v1/search"
TEXT = "Beginning. " * 35 + "Straße %_ flag at the end."
QUERY = "STRASSE %_ FLAG"


def replay_typed_search(case, fixture, app, open_board):
    call, action = fixture.call, fixture.action
    admin, _ = fixture.login(app, "Sam")
    author, author_id = fixture.login(app, "Avery")
    reader, _ = fixture.login(app, "Blake")
    anonymous = app.test_client()
    with closing(open_board()) as db, write(db):
        register(db, "T", "Taskboard", author_id)
        register(db, "OPS", "Fictional operations", author_id)
    call(admin, "/api/v1/projects", method="POST", json={
        "prefix": "LAB", "title": "Fictional restricted project", "visibility": "ring1",
    })
    membership = "/api/v1/projects/LAB/ring1"
    call(admin, membership, method="PUT", json={"principal": author_id, "allowed": True})

    def seed(project, client, priority=None):
        action(author, "create-task", {
            "project": project, "title": "Check the fixture", "brief": TEXT, "step": "Prepare a fixture.",
        })
        key = f"{project}-1"
        if priority is not None:
            action(author, "set-priority", {"id": key, "priority": priority})
        action(author, "advance-task", {"id": key, "transition": "start", "note": "Look near the tail."})
        action(author, "advance-task", {"id": key, "transition": "update", "note": TEXT})
        event, = action(author, "task-activity", query_string={"id": key, "limit": 1})["items"]
        call(client, "/api/v1/knowledge", method="POST", status=201, json={
            "project": project, "title": "Fictional fixture guide", "brief": TEXT,
        })
        return event["id"]

    event_id = seed("T", author)
    seed("LAB", admin, priority="low")
    seed("OPS", author, priority="high")

    def signed(client=reader, *, status=200, **filters):
        return action(client, "search-results", query_string={"q": QUERY, **filters}, status=status)

    def browser(client=reader, *, status=200, **filters):
        return call(client, SEARCH, query_string={"q": QUERY, **filters}, status=status).json

    # Compare complete rendered pages (including visibility, order, cursor,
    # highlight spans and event links) against the exhaustive implementation.
    with closing(open_board()) as db:
        streaming = supports_streaming_search(db)
    if streaming:
        for q in ("at", "STRASSE", "ß", "tail", "Beginning", "flag", "%_ flag", "absent"):
            query = dict(type="activity", q=q, limit=2)
            with patch("taskboard_server.activity_candidates.candidates", return_value=("", ())):
                expected = browser(**query)
            case.assertEqual(browser(**query), expected, q)

    result = browser(project="T")
    signed_result = signed(project="T")
    case.assertEqual(result, {key: signed_result[key] for key in result})
    case.assertEqual(browser(anonymous, project="T"), result)
    case.assertIsNone(result["next_cursor"])
    knowledge, ticket, activity = result["items"]
    case.assertEqual([hit["type"] for hit in result["items"]], ["knowledge", "ticket", "activity"])
    case.assertEqual((activity["id"], activity["key"], ticket["key"], knowledge["key"]),
                     (event_id, "T-1", "T-1", "T-2"))
    case.assertEqual(ticket["state"], "in_progress")
    case.assertEqual(ticket["priority"], "normal")
    case.assertNotIn("priority", activity)
    case.assertNotIn("priority", knowledge)
    origin = service.ORIGIN + service.BASE
    case.assertEqual([hit["url"] for hit in result["items"]],
                     [f"{origin}/knowledge/T-2", f"{origin}/tickets/T-1", f"{origin}/#event-{event_id}-log"])

    for hit in result["items"]:
        snippet = "".join(segment["text"] for segment in hit["snippet"])
        case.assertLessEqual(len(snippet), 180)
        case.assertTrue(snippet.startswith("…"))
        case.assertTrue(snippet.endswith("flag at the end."))
        case.assertEqual([segment["text"] for segment in hit["snippet"] if segment["match"]], ["Straße %_ flag"])
        case.assertEqual(browser(project="T", type=hit["type"])["items"], [hit])
        ranked = browser(project="T", type=hit["type"], include_rank="true")["items"]
        case.assertEqual([{key: value for key, value in item.items() if key not in ("score", "order")}
                          for item in ranked], [hit])
        case.assertTrue(ranked[0]["order"].isdigit())

        reference = hit["ref"]
        exact = call(reader, f"{SEARCH}/{reference}").json
        case.assertEqual((exact["type"], exact["ref"]), (hit["type"], reference))
        signed_exact = action(reader, "search-result", query_string={"ref": reference})
        case.assertEqual({key: signed_exact[key] for key in exact}, exact)
        public_exact = call(anonymous, f"{SEARCH}/{reference}").json
        case.assertEqual(public_exact["ref"], reference)
        field = {"ticket": "brief", "activity": "note", "knowledge": "summary"}[hit["type"]]
        case.assertEqual(exact["item"][field], TEXT)
        case.assertEqual(public_exact["item"][field], TEXT)

    first = signed(project="T", limit=1)
    second = signed(project="T", limit=1, before=first["next_cursor"])
    third = signed(project="T", limit=1, before=second["next_cursor"])
    case.assertEqual(first["items"] + second["items"] + third["items"], result["items"])
    case.assertIsNone(third["next_cursor"])
    case.assertEqual(browser(project="T", before="9223372036854775807:ticket"), result)
    case.assertEqual(browser(project="T", q="T-1", type="ticket")["items"][0]["ref"], ticket["ref"])
    case.assertEqual(browser(project="T", q="T-2", type="knowledge")["items"][0]["ref"], knowledge["ref"])
    for hit in (ticket, knowledge):
        ranked = browser(project="T", q=hit["key"], type=hit["type"], include_rank="true")["items"]
        case.assertEqual(ranked[0]["score"], 3)
        ranked = browser(project="T", q=hit["title"], type=hit["type"], include_rank="true")["items"]
        case.assertEqual(ranked[0]["score"], 2)
    case.assertEqual(browser(project="T", q="fiction not present"), {"items": [], "next_cursor": None})
    for filters in ({"q": " "}, {"type": "other"}, {"before": "bad"}, {"limit": 101}, {"project": "T", "scope": "all"}):
        browser(status=400, **filters)
        signed(status=400, **filters)

    case.assertEqual({hit["project"] for hit in signed(scope="all")["items"]}, {"T", "OPS"})
    case.assertEqual({hit["project"]: hit["priority"] for hit in signed(scope="all", type="ticket")["items"]},
                     {"T": "normal", "OPS": "high"})
    case.assertEqual({hit["project"] for hit in browser(anonymous, scope="all")["items"]}, {"T", "OPS"})
    signed(project="LAB", status=404)
    browser(anonymous, project="LAB", status=404)
    for kind in ("ticket", "knowledge", "activity"):
        browser(anonymous, project="LAB", type=kind, include_rank="true", status=404)
    hidden = signed(author, project="LAB")["items"]
    case.assertEqual({hit["type"] for hit in hidden}, {"ticket", "activity", "knowledge"})
    case.assertEqual(signed(author, project="LAB", type="ticket")["items"][0]["priority"], "low")
    for hit in hidden:
        path = f"{SEARCH}/{hit['ref']}"
        call(author, path)
        call(reader, path, status=404)
        call(anonymous, path, status=404)
        action(reader, "search-result", query_string={"ref": hit["ref"]}, status=404)
    action(anonymous, "search-results", query_string={"q": QUERY}, status=401)

    # The search must reach the old match after a full candidate batch of
    # unrelated activity, without changing typed or legacy result links.
    with closing(open_board()) as db, write(db):
        for _ in range(510):
            record(db, ticket["id"], "log", author_id, "in_progress",
                   "Repeated a different fixture.", None, [])
    case.assertEqual(browser(project="T"), result)
    case.assertEqual(signed(project="T", type="activity")["items"], [activity])
    historical = action(reader, "search-activity", query_string={"q": QUERY, "project": "T"})
    case.assertEqual([(hit["id"], hit["url"]) for hit in historical["items"]],
                     [(activity["id"], activity["url"])])

    with closing(open_board()) as db, write(db):
        authored = record(db, ticket["id"], "log", author_id, "in_progress", "Keep the cache policy.",
                          None, [], {"decision": True})
        record(db, ticket["id"], "assign-human", author_id, "waiting", "Choose a second cache policy.", None, [])
        answered = record(db, ticket["id"], "decide", author_id, "ready", "Keep the cache policy for now.",
                          None, [], {"choice": "Keep it"})

    def filtered(client=reader, *, status=200, **filters):
        params = {"type": "activity", **filters}
        web = call(client, SEARCH, query_string=params, status=status).json
        signed_page = action(client, "search-results", query_string=params, status=status)
        if status == 200:
            case.assertEqual(web, {key: signed_page[key] for key in web})
        return web

    decisions = filtered(activity_type="decision")
    case.assertEqual([hit["id"] for hit in decisions["items"]], [answered, authored])
    case.assertEqual([hit["id"] for hit in filtered(activity_type="decision_answered")["items"]], [answered])
    case.assertEqual([hit["id"] for hit in filtered(text_contains="STRASSE %_ FLAG", project="T")["items"]],
                     [event_id])
    case.assertEqual({hit["key"] for hit in filtered(ticket="T-1")["items"]}, {"T-1"})
    criteria = {"ticket": "T-1", "activity_type": "decision", "text_contains": "cache"}
    first = filtered(**criteria, limit=1)
    second = filtered(**criteria, limit=1, before=first["next_cursor"])
    case.assertEqual([hit["id"] for hit in first["items"] + second["items"]], [answered, authored])
    case.assertIsNone(second["next_cursor"])
    case.assertEqual(first["items"][0]["url"], f"{origin}/#event-{answered}-log")
    case.assertIn("T", first["items"][0]["at"])
    case.assertEqual(second["items"][0]["label"], "Decision")
    case.assertEqual([hit["id"] for hit in filtered(**criteria, q="for now")["items"]], [answered])
    case.assertEqual(filtered(ticket="T-1", project="OPS")["items"], [])
    filtered(ticket="LAB-1", status=404)
    filtered(ticket="T-100000", status=404)
    filtered(type="ticket", text_contains="fixture", status=400)
    filtered(status=400)

    status, output, errors = fixture.shared_cli(
        reader, "search-results", "--type", "activity", "--ticket", "T-1", "--activity-type", "decision",
        "--text-contains", "cache",
    )
    case.assertEqual((status, errors), (0, ""))
    case.assertIn(f'"ref": "activity:{answered}"', output)
    case.assertIn(f'"ref": "activity:{authored}"', output)

    destination = action(author, "move-task", {"id": "T-1", "project": "OPS"})["key"]
    moved = filtered(ticket=destination, project="OPS", activity_type="decision")
    case.assertEqual(moved, filtered(ticket="T-1", project="OPS", activity_type="decision"))
    case.assertEqual([hit["key"] for hit in moved["items"]], [destination, destination])

    candidate = action(author, "create-task", {
        "project": "T", "title": "Deletion search fixture", "step": "Prepare more examples.",
    })["receipt"].split()[0]
    action(author, "advance-task", {"id": candidate, "transition": "start", "note": "Run the examples."})
    action(author, "advance-task", {
        "id": candidate, "transition": "update", "note": "Confidential current note fixture.",
    })
    current, = action(author, "task-activity", query_string={"id": candidate, "limit": 1})["items"]
    with closing(open_board()) as db, write(db):
        retained = record(db, current["task_id"], "log", author_id, "in_progress",
                          "Odometer fixture to retain.", None, [])
        removed = record(db, current["task_id"], "log", author_id, "in_progress", "Odometer fixture to remove.",
                         None, [("Fictional evidence", "https://example.test/fixture")])
    historical = action(author, "backfill-activity", {
        "id": candidate, "kind": "checkpoint", "note": "Odometer historical fixture.",
        "occurred_at": "2025-06-02T00:00:00Z", "source_url": "https://example.test/history",
        "request_key": "fixture:activity-deletion:historical",
    })["event_id"]
    query = {"project": "T", "type": "activity", "q": "odometer"}
    before = browser(**query, limit=1)
    case.assertEqual([hit["id"] for hit in before["items"]], [historical])
    query_note = {"project": "T", "q": "confidential current note"}
    case.assertEqual({hit["type"] for hit in browser(**query_note)["items"]}, {"activity", "ticket"})
    action(reader, "search-result", query_string={"ref": f"activity:{historical}"})

    deleted_events = (current["id"], removed, historical)
    with closing(open_board()) as db, write(db):
        for event_id in deleted_events:
            delete(db, event_id, author_id, timestamp())

    for search in (browser, signed):
        case.assertEqual([hit["id"] for hit in search(**query)["items"]], [retained])
        case.assertEqual([hit["id"] for hit in search(**query, before=before["next_cursor"])["items"]], [retained])
        case.assertEqual(search(**query_note)["items"], [])
        case.assertEqual(search(project="T", q="This record was deleted")["items"], [])
        case.assertEqual([hit["key"] for hit in search(project="T", type="ticket", q=candidate)["items"]], [candidate])
    case.assertEqual([hit["id"] for hit in filtered(ticket=candidate, text_contains="odometer")["items"]], [retained])
    case.assertTrue(set(deleted_events).isdisjoint(hit["id"] for hit in filtered(ticket=candidate)["items"]))
    legacy = action(reader, "search-activity", query_string={"q": "odometer", "project": "T"})
    case.assertEqual([hit["id"] for hit in legacy["items"]], [retained])
    case.assertEqual(action(reader, "search-tasks", query_string=query_note)["items"], [])
    case.assertEqual(call(reader, "/api/v1/tasks", query_string=query_note).json["items"], [])
    for event_id in deleted_events:
        reference = f"activity:{event_id}"
        call(reader, f"{SEARCH}/{reference}", status=404)
        call(anonymous, f"{SEARCH}/{reference}", status=404)
        action(reader, "search-result", query_string={"ref": reference}, status=404)


class TypedSearchTest(service.BackendTestCase):
    def test_signed_and_browser_typed_search(self):
        fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        app = fixture.app(portal_reader=True, project_admin_subject=fixture.provider.people["Sam"]["sub"])
        replay_typed_search(self, fixture, app, fixture.connect)
