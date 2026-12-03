"""Verify filters and per-recipient dispositions in the signed human Inbox."""

import unittest
from unittest.mock import patch

import test_tasks_service


def replay_unified_inbox(case, service, app):
    avery, _ = service.login(app, "Avery")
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
        case.assertEqual(history["question"]["receipt"]["answer"]["choice"], "CSV")
        case.assertEqual(history["watched"]["receipt"], {"status": "read", "at": first["acknowledged_at"]})
        case.assertEqual(page(event_id=watched)["items"], [history["watched"]])
        case.assertEqual(page(viewer=quinn, event_id=watched)["items"][0]["state"], "open")
        case.assertEqual(history["fyi"]["receipt"]["status"], "read")
        case.assertEqual(page(viewer=quinn, state="history")["items"], [])
        case.assertEqual(page(state="active")["items"], [])


class UnifiedInboxTest(unittest.TestCase):
    def test_unified_inbox_filters_paginates_and_returns_private_receipts(self):
        service = test_tasks_service.TasksServiceTest()
        service.setUp()
        self.addCleanup(service.doCleanups)
        replay_unified_inbox(self, service, service.app(portal_reader=True))
