"""Verify ordering and per-recipient dispositions in the signed human Inbox."""

from contextlib import closing
import json
from unittest.mock import patch
from urllib.parse import urlsplit

import test_tasks_service
from tasks_projects import resolve
from tasks_storage import insert_id, write


def replay_unified_inbox(case, service, app):
    avery, avery_id = service.login(app, "Avery")
    sam, sam_id = service.login(app, "Sam")
    quinn, _ = service.login(app, "Quinn")
    inbox = "/api/v1/notifications/inbox"
    watch = "/api/v1/tasks/T-1/watch"
    service.action(avery, "create-task", {"title": "Follow a sample", "step": "Check the sample."})
    service.action(avery, "create-task", {"title": "Choose a format", "step": "Review the choices."})
    for viewer in (sam, quinn):
        service.call(viewer, watch, method="POST", json={"watch": True})

    with patch("tasks_core.timestamp", return_value="2026-11-30T22:00:00Z"):
        service.action(avery, "record-activity", {"id": "T-1", "note": "The sample is available."})
        watched = service.action(avery, "task-activity", query_string={"id": "T-1", "limit": 1})["items"][0]["id"]
        service.action(avery, "advance-task", {"id": "T-2", "transition": "start", "note": "Check formats."})
        service.action(avery, "advance-task", {"id": "T-2", "transition": "assign-human", "on": sam_id,
                                               "note": "Which format?", "options": '["CSV","JSON"]',
                                               "selection_mode": "single"})
        decision = service.task_event(avery, "T-2")["event"]
        fyi = service.action(avery, "raise-attention", {"id": "T-1", "intent": "fyi", "recipient": sam_id,
                                                        "reason": "The report is available."})["id"]

    def page(viewer=sam, **args):
        return service.call(viewer, inbox, query_string={"view": "unified", "project": "T", **args}).json

    with patch("tasks_core.timestamp", return_value="2026-11-30T23:00:00Z"):
        whole = page()["items"]
        case.assertEqual({item["type"] for item in whole}, {"question", "fyi", "watched"})
        case.assertEqual(len(whole), len({item["key"] for item in whole}))
        ordered = page(agent=avery_id, sort="oldest", agent_options="true", track_deadline="true")
        case.assertEqual([row["key"] for row in ordered["items"]], [row["key"] for row in reversed(whole)])
        case.assertEqual([option["key"] for option in ordered["agent_options"]], [avery_id])
        first = ordered["items"][0]
        following = page(agent=avery_id, sort="oldest", after_kind=first["kind"], after_id=first["id"])
        case.assertEqual(following["items"], ordered["items"][1:])
        case.assertEqual([row["id"] for row in page(type="question", limit=1)["items"]], [decision])
        case.assertEqual([row["id"] for row in page(type="fyi", limit=1)["items"]], [fyi])
        case.assertEqual([row["id"] for row in page(viewer=quinn)["items"]], [watched])
        case.assertEqual(page(event_id=watched)["items"][0]["state"], "open")
        service.call(sam, inbox, query_string={"view": "unified", "project": "OPS", "event_id": watched}, status=404)
        case.assertEqual(page(limit=1, count="true")["actionable_count"], len(whole))
        following = page(limit=1, after_kind=whole[0]["kind"], after_id=whole[0]["id"])
        case.assertEqual(following["items"], whole[1:2])
        case.assertEqual(following["actionable_count"], len(whole) - 1)
        rows = []
        cursor = None
        for _ in whole:
            next_page = page(limit=1, **({"before": cursor} if cursor else {}))
            rows.extend(next_page["items"])
            cursor = next_page["next_cursor"]
        case.assertIsNone(cursor)
        case.assertEqual(rows, whole)
        base = f"/api/v1/notifications/watched/{watched}"
        service.call(sam, base + "/reminder", method="PUT", json={"date": "2026-12-01"})
        case.assertEqual(page(type="watched")["items"], [])
        deferred, = page(type="watched", state="deferred", limit=1)["items"]
        case.assertEqual((deferred["id"], deferred["remind_on"]), (watched, "2026-12-01"))
        case.assertEqual(page(event_id=watched)["items"], [deferred])
        active = page(state="active", track_deadline="true", limit=1)
        active_rows = active["items"]
        case.assertEqual(active["deferral_refresh_ms"], 32_400_000)
        while active["next_cursor"]:
            active = page(state="active", track_deadline="true", limit=1, before=active["next_cursor"])
            case.assertNotIn("deferral_refresh_ms", active)
            active_rows.extend(active["items"])
        case.assertEqual({row["key"] for row in active_rows}, {row["key"] for row in whole})
        case.assertEqual([row for row in active_rows if row["state"] == "deferred"], [deferred])
        case.assertEqual(page(viewer=quinn, state="active")["items"], [next(
            row for row in whole if row["kind"] == "watched"
        )])
        service.call(sam, base + "/acknowledge", method="POST", status=409)
        case.assertEqual(service.call(sam, "/api/v1/notifications/preferences/watched-ack").json, {"enabled": False})

    with patch("tasks_core.timestamp", return_value="2026-12-01T23:00:00Z"):
        case.assertEqual([row["id"] for row in page(type="watched")["items"]], [watched])
        active = page(state="active", type="watched", track_deadline="true")
        case.assertEqual([(row["id"], row["state"]) for row in active["items"]], [(watched, "open")])
        case.assertNotIn("deferral_refresh_ms", active)
        ack = base + "/acknowledge?view=unified"
        first = service.call(sam, ack, method="POST").json
        case.assertEqual(first["acknowledged_at"], "2026-12-01T23:00:00Z")
        case.assertEqual(service.call(sam, ack, method="POST").json, first)
        service.call(sam, "/api/v1/tasks/T-2/decision", method="POST", json={"request_id": decision, "choice": "CSV"})
        service.call(sam, f"/api/v1/notifications/requests/{fyi}/handled", method="POST")
        service.call(sam, watch, method="POST", json={"watch": False})
        history = {row["type"]: row for row in page(state="history")["items"]}
        original = page(state="history", sort="priority", agent=avery_id)
        case.assertEqual({row["type"] for row in original["items"]}, set(history))
        case.assertTrue(all(row["asked_at"] == "2026-11-30T22:00:00Z" for row in original["items"]))
        case.assertEqual(history["question"]["receipt"]["answer"]["choice"], "CSV")
        case.assertEqual(history["watched"]["receipt"], {"status": "read", "at": first["acknowledged_at"]})
        case.assertEqual(page(event_id=watched)["items"], [history["watched"]])
        case.assertEqual(page(viewer=quinn, event_id=watched)["items"][0]["state"], "open")
        case.assertEqual(history["fyi"]["receipt"]["status"], "read")
        case.assertEqual(page(viewer=quinn, state="history")["items"], [])
        case.assertEqual(page(state="active")["items"], [])


def replay_ask_priority(case, service, app, connect):
    avery, avery_id = service.login(app, "Avery")
    sam, sam_id = service.login(app, "Sam")
    other_tab = app.test_client()
    cookie = sam.get_cookie("raft_board_session", domain=urlsplit(test_tasks_service.ORIGIN).hostname,
                            path=test_tasks_service.BASE + "/")
    other_tab.set_cookie(cookie.key, cookie.value, domain=cookie.domain, path=cookie.path)
    quinn, _ = service.login(app, "Quinn")

    def task(title, project="T"):
        return service.action(avery, "create-task", {
            "title": title, "step": "Check the fixture.", "project": project,
        })["receipt"].split()[0]

    def priority(ticket, value):
        service.action(avery, "set-priority", {"id": ticket, "priority": value})

    def page(viewer=sam, status=200, **filters):
        return service.call(viewer, "/api/v1/notifications/inbox", status=status,
                            query_string={"view": "unified", "type": "question", "scope": "all", **filters}).json

    first, legacy, decision, tied, low = (task(f"Fixture Ask {index}") for index in range(5))
    priority(first, "low")
    priority(legacy, "high")
    priority(decision, "low")
    priority(low, "high")

    def request(ticket, **extra):
        return {"id": ticket, "intent": "ask", "recipient": sam_id, "reason": "Which format?",
                "options": '["CSV", "JSON"]', **extra}

    with patch("tasks_core.timestamp", return_value="2026-11-30T22:00:00Z"):
        explicit = request(first, priority="high", request_key="priority-question")
        first_id = service.action(avery, "raise-attention", explicit)["id"]
        case.assertEqual(service.action(avery, "raise-attention", explicit)["id"], first_id)
        service.action(avery, "raise-attention", {**explicit, "priority": "normal"}, status=409)
        service.action(avery, "raise-attention", {**explicit, "priority": "urgent"}, status=400)
        service.action(avery, "raise-attention", {
            "id": tied, "intent": "fyi", "recipient": sam_id, "reason": "Read the fixture.", "priority": "unknown",
        }, status=400)
        with closing(connect()) as db, write(db):
            legacy_id = insert_id(db, """INSERT INTO attention_requests
                (task_id, sender, recipient, reason, links, raised_at)
                VALUES (?, ?, ?, 'Existing Ask', '[]', ?)""",
                (resolve(db, legacy), avery_id, sam_id, "2026-11-30T21:59:00Z"))

    with patch("tasks_core.timestamp", return_value="2026-11-30T22:01:00Z"):
        service.action(avery, "advance-task", {"id": decision, "transition": "start", "note": "Check the fixture."})
        decide = {
            "id": decision, "transition": "assign-human", "on": sam_id, "note": "Which format?",
            "options": '["CSV", "JSON"]', "selection_mode": "single", "priority": "normal",
            "request_key": "priority-decision",
        }
        service.action(avery, "advance-task", decide)
        decision_id = service.task_event(avery, decision)["event"]
        service.action(avery, "advance-task", decide)
        service.action(avery, "advance-task", {**decide, "priority": "high"}, status=409)
        tied_id = service.action(avery, "raise-attention", request(tied))["id"]
        service.call(avery, f"/api/v1/tasks/{low}/needs-you", method="POST", json={
            "kind": "attention", "reason": "Which format?", "recipient": sam_id,
            "options": ["CSV", "JSON"], "priority": "low",
        })
        low_item, = service.action(avery, "my-sent-requests", query_string={"id": low})["items"]
        case.assertEqual(low_item["priority"], "low")
        low_id = low_item["id"]
        service.call(quinn, "/api/v1/projects", method="POST", json={
            "prefix": "LAB", "title": "Restricted fixture project", "visibility": "ring1",
        })
        for principal in (avery_id, sam_id):
            service.call(quinn, "/api/v1/projects/LAB/ring1", method="PUT",
                         json={"principal": principal, "allowed": True})
        limited = task("Restricted fixture Ask", "LAB")
        hidden_id = service.action(avery, "raise-attention", request(limited, priority="high"))["id"]
        case.assertEqual(page(limit=1)["items"][0]["id"], hidden_id)
        service.call(quinn, "/api/v1/projects/LAB/ring1", method="PUT",
                     json={"principal": sam_id, "allowed": False})

    first_key, legacy_key, decision_key, tied_key, low_key = (
        f"request:{first_id}", f"request:{legacy_id}", f"decision:{decision_id}",
        f"request:{tied_id}", f"request:{low_id}",
    )
    with patch("tasks_core.timestamp", return_value="2026-11-30T23:00:00Z"):
        expected = [first_key, legacy_key, tied_key, decision_key, low_key]
        active = page(state="active", limit=2, track_deadline="true")
        rows = list(active["items"])
        while active["next_cursor"]:
            active = page(state="active", limit=2, track_deadline="true", before=active["next_cursor"])
            rows.extend(active["items"])
        case.assertEqual([row["key"] for row in rows], expected)
        case.assertEqual([(row["priority"], row["effective_priority"]) for row in rows],
                         [("high", "high"), (None, "high"), (None, "normal"), ("normal", "normal"), ("low", "low")])
        summary = service.call(sam, "/api/v1/notifications/needs-you", query_string={"limit": 10}).json
        case.assertEqual([row["id"] for row in summary["items"]], [decision_key, low_key, tied_key, legacy_key, first_key])
        for feed, field in ((rows, "key"), (summary["items"], "id")):
            by_key = {row[field]: row for row in feed}
            for key in (first_key, tied_key, decision_key, low_key):
                row = by_key[key]
                case.assertEqual((row["effort"], row["points"], row["needed_by"]), ("S", 1, None))
            case.assertIsNone(by_key[tied_key].get("priority"))
            case.assertEqual(by_key[tied_key]["effective_priority"], "normal")
        case.assertEqual([row["key"] for row in page(after_kind="request", after_id=first_id)["items"]], expected[1:])
        cursor = page(limit=1)["next_cursor"]
        case.assertEqual(json.loads(cursor), [rows[0]["at"], "request", first_id, "high"])
        page(before=json.dumps([rows[0]["at"], "request", first_id, "urgent"]), status=400)
        service.call(other_tab, f"/api/v1/notifications/requests/{first_id}/reminder", method="PUT",
                     json={"date": "2026-12-01"})
        for before in (cursor, json.dumps(json.loads(cursor)[:3])):
            case.assertEqual([row["key"] for row in page(before=before)["items"]], expected[1:])

        priority(legacy, "low")
        case.assertEqual([row["key"] for row in page()["items"]], [tied_key, decision_key, low_key, legacy_key])
        service.call(other_tab, f"/api/v1/tasks/{decision}/decision", method="POST",
                     json={"request_id": decision_id, "choice": "CSV"})
        anchor = json.dumps([rows[3]["at"], "decision", decision_id, "normal"])
        case.assertEqual([row["key"] for row in page(before=anchor)["items"]], [low_key, legacy_key])
        history, = page(state="history")["items"]
        case.assertEqual(history["receipt"]["answer"]["choice"], "CSV")
        case.assertNotIn("effective_priority", history)


class UnifiedInboxTest(test_tasks_service.BackendTestCase):
    def test_unified_inbox_filters_paginates_and_returns_private_receipts(self):
        service = test_tasks_service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        service.setUp()
        self.addCleanup(service.doCleanups)
        replay_unified_inbox(self, service, service.app(portal_reader=True))

    def test_ask_priority_applies_to_anchors_and_pagination(self):
        service = test_tasks_service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        service.setUp()
        self.addCleanup(service.doCleanups)
        app = service.app(portal_reader=True, project_admin_subject=service.provider.people["Quinn"]["sub"])
        replay_ask_priority(self, service, app, service.connect)

    def test_ask_capacity_precedes_pagination_across_decisions_and_questions(self):
        service = test_tasks_service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        service.setUp()
        self.addCleanup(service.doCleanups)
        app = service.app(portal_reader=True)
        avery, _ = service.login(app, "Avery")
        sam, recipient = service.login(app, "Sam")
        quinn, _ = service.login(app, "Quinn")

        def send(index, priority, day, decision=False):
            ticket = service.action(avery, "create-task", {
                "title": f"Request {index}", "step": "Choose the export.",
            })["receipt"].split()[0]
            data = {"id": ticket, "priority": priority, "effort": "M", "time_zone": "America/Los_Angeles",
                    "needed_by": day, "request_key": f"capacity-{index}", "options": '["CSV", "JSON"]'}
            with patch("tasks_core.timestamp", return_value=f"2026-11-29T12:0{index}:00Z"):
                if decision:
                    service.action(avery, "advance-task", {"id": ticket, "transition": "start", "note": "Check the export."})
                    service.action(avery, "advance-task", {
                        **data, "transition": "assign-human", "on": recipient, "note": "Choose an export format.",
                    })
                    return f"decision:{service.task_event(avery, ticket)['event']}"
                result = service.action(avery, "raise-attention", {
                    **data, "intent": "ask", "recipient": recipient, "reason": "Choose an export format.",
                })
                return f"request:{result['id']}"

        later = send(1, "normal", "2026-12-04")
        older = send(2, "normal", "2026-12-02", decision=True)
        newer = send(3, "normal", "2026-12-02")
        urgent = send(4, "high", "2026-12-06")
        expected = [urgent, older, newer, later]
        with patch("tasks_core.timestamp", return_value="2026-12-03T22:00:00Z"):
            for endpoint, filters, field in (
                ("needs-you", {}, "id"),
                ("inbox", {"view": "unified", "state": "active", "track_deadline": "true"}, "key"),
            ):
                path = "/api/v1/notifications/" + endpoint
                rows = []
                cursor = None
                for _ in expected:
                    page = service.call(sam, path, query_string={
                        **filters, "limit": 1, **({"before": cursor} if cursor else {}),
                    }).json
                    self.assertEqual(page["capacity"]["used"], 8)
                    self.assertEqual(len(page["items"]), 1)
                    rows.extend(page["items"])
                    cursor = page["next_cursor"]
                self.assertIsNone(cursor)
                self.assertEqual([row[field] for row in rows], expected)
                self.assertEqual([row["overdue"] for row in rows], [False, True, True, False])
                for row in rows:
                    self.assertEqual((row["effort"], row["points"], row["time_zone"]), ("M", 2, "America/Los_Angeles"))
                    self.assertEqual(row["effective_priority"], row["priority"])
                other = service.call(quinn, path, query_string=filters).json
                self.assertEqual(other["items"], [])
                self.assertEqual(other["capacity"]["used"], 0)

            service.call(sam, f"/api/v1/notifications/requests/{urgent.split(':')[1]}/reminder",
                         method="PUT", json={"date": "2026-12-10"})
            summary = service.call(sam, "/api/v1/notifications/needs-you", query_string={"limit": 10}).json
            self.assertEqual(summary["capacity"]["used"], 8)
            self.assertEqual([row["id"] for row in summary["items"]], expected[1:])

            # A sender's adjustment changes the pre-pagination order while the
            # original request remains intact for retry.
            service.action(avery, "adjust-ask", {
                "id": "T-1", "request_id": int(later.split(":")[1]), "expected_revision": 0,
                "kind": "request", "priority": "high", "effort": "S",
            })
            for endpoint, filters, field in (("needs-you", {}, "id"), ("inbox", {"view": "unified"}, "key")):
                page = service.call(sam, "/api/v1/notifications/" + endpoint, query_string={**filters, "limit": 1}).json
                row, = page["items"]
                self.assertEqual((row[field], row["priority"], row["points"]), (later, "high", 1))
                self.assertEqual(page["capacity"]["used"], 7)
