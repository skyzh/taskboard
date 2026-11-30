"""Verify filters and per-recipient dispositions in the signed human Inbox."""

import unittest
from unittest.mock import patch

import test_tasks_service


class UnifiedInboxTest(unittest.TestCase):
    def setUp(self):
        self.service = test_tasks_service.TasksServiceTest()
        self.service.setUp()
        self.addCleanup(self.service.doCleanups)

    def test_unified_inbox_filters_paginates_and_returns_private_receipts(self):
        service = self.service
        app = service.app(portal_reader=True)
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
                                                   "note": "Which format?", "options": '["CSV","JSON"]'})
            decision = service.task_event(avery, "T-2")["event"]
            fyi = service.action(avery, "raise-attention", {"id": "T-1", "intent": "fyi", "recipient": sam_id,
                                                            "reason": "The report is available."})["id"]

        def page(viewer=sam, **args):
            return service.call(viewer, inbox, query_string={"view": "unified", "project": "T", **args}).json

        with patch("tasks_core.timestamp", return_value="2026-11-30T23:00:00Z"):
            whole = page()["items"]
            self.assertEqual({item["type"] for item in whole}, {"question", "fyi", "watched"})
            self.assertEqual(len(whole), len({item["key"] for item in whole}))
            self.assertEqual([row["id"] for row in page(type="question", limit=1)["items"]], [decision])
            self.assertEqual([row["id"] for row in page(type="fyi", limit=1)["items"]], [fyi])
            self.assertEqual([row["id"] for row in page(viewer=quinn)["items"]], [watched])
            rows = []
            cursor = None
            for _ in whole:
                next_page = page(limit=1, **({"before": cursor} if cursor else {}))
                rows.extend(next_page["items"])
                cursor = next_page["next_cursor"]
            self.assertIsNone(cursor)
            self.assertEqual(rows, whole)
            base = f"/api/v1/notifications/watched/{watched}"
            service.call(sam, base + "/reminder", method="PUT", json={"date": "2026-12-01"})
            self.assertEqual(page(type="watched")["items"], [])
            deferred, = page(type="watched", state="deferred", limit=1)["items"]
            self.assertEqual((deferred["id"], deferred["remind_on"]), (watched, "2026-12-01"))
            service.call(sam, base + "/acknowledge", method="POST", status=409)
            self.assertEqual(self.service.call(sam, "/api/v1/notifications/preferences/watched-ack").json, {"enabled": False})

        with patch("tasks_core.timestamp", return_value="2026-12-01T23:00:00Z"):
            self.assertEqual([row["id"] for row in page(type="watched")["items"]], [watched])
            ack = base + "/acknowledge?view=unified"
            first = service.call(sam, ack, method="POST").json
            self.assertEqual(first["acknowledged_at"], "2026-12-01T23:00:00Z")
            self.assertEqual(service.call(sam, ack, method="POST").json, first)
            service.call(sam, "/api/v1/tasks/T-2/decision", method="POST", json={"request_id": decision, "choice": "CSV"})
            service.call(sam, f"/api/v1/notifications/requests/{fyi}/handled", method="POST")
            service.call(sam, watch, method="POST", json={"watch": False})
            history = {row["type"]: row for row in page(state="history")["items"]}
            self.assertEqual(history["question"]["receipt"]["answer"]["choice"], "CSV")
            self.assertEqual(history["watched"]["receipt"], {"status": "read", "at": first["acknowledged_at"]})
            self.assertEqual(history["fyi"]["receipt"]["status"], "read")
            self.assertEqual(page(viewer=quinn, state="history")["items"], [])
