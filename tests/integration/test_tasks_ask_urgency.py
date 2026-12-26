"""Exercise project urgency settings and the signed, paginated Ask inbox on both stores."""

from contextlib import closing
import json

from tasks_projects import register
from tasks_ring1 import mark_private
from tasks_storage import write
from test_tasks_ask_policy import decision, question
import test_tasks_service as service


PATH = "/api/v1/ask-policy"
KEYS = ("low", "modest", "normal", "elevated", "high", "critical")
DEFAULTS = [{"priority": key, "label": label, "enabled": True}
            for key, label in zip(KEYS, ("Low", "Modest", "Normal", "Elevated", "Urgent", "Critical"))]
LEGACY = ("low", "normal", "high")


class AskUrgencyTest(service.BackendTestCase):
    def setUp(self):
        self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.app = self.board.app(portal_reader=True, project_admin_subject=self.board.provider.people["Sam"]["sub"])
        self.owner, self.avery = self.board.login(self.app, "Avery")
        self.admin, self.sam = self.board.login(self.app, "Sam")
        self.action = self.board.action

    def policy(self, client, project="T", status=200):
        return self.board.call(client, PATH, query_string={"project": project}, status=status).json

    def save(self, client, rows, project="T", status=200):
        return self.board.call(client, PATH, method="PUT", status=status,
                               json={"project": project, "urgency_levels": rows}).json

    def ticket(self):
        return self.action(self.owner, "create-task", {"title": "Review a sample", "step": "Check the fixture."})["key"]

    def test_default_fyi_and_high_question_share_one_order_across_pages(self):
        question = self.action(self.owner, "raise-attention", {
            "id": self.ticket(), "recipient": self.sam, "reason": "Continue?", "intent": "ask",
            "options": '["Yes","No"]', "priority": "high",
        })["id"]
        data = {"id": self.ticket(), "recipient": self.sam, "reason": "Result.", "intent": "fyi"}
        fyi = self.action(self.owner, "raise-attention", data)["id"]
        for revision, value in enumerate(("normal", "low", "normal")):
            if revision:
                self.action(self.owner, "edit-fyi", {
                    "id": data["id"], "request_id": fyi, "reason": data["reason"],
                    "expected_revision": revision - 1, "priority": value,
                })
            for endpoint, field in (("needs-you", "id"), ("inbox", "key")):
                filters = {"limit": 1}
                if endpoint == "inbox":
                    filters["view"] = "unified"
                for expected, priority in ((question, "high"), (fyi, value)):
                    page = self.board.call(self.admin, "/api/v1/notifications/" + endpoint, query_string=filters).json
                    item, = page["items"]
                    self.assertEqual((item[field], item["effective_priority"]), (f"request:{expected}", priority))
                    filters["before"] = page["next_cursor"]
                self.assertIsNone(page["next_cursor"])

    def test_fyi_urgency_orders_both_lists_and_preserves_private_read_history(self):
        def send(**fields):
            data = {"id": self.ticket(), "intent": "fyi", "recipient": self.sam, "reason": "Result.",
                    "request_key": "one", **fields}
            return data, self.action(self.owner, "raise-attention", data)["id"]

        def page(endpoint, **filters):
            if endpoint == "inbox":
                filters.update(view="unified")
            return self.board.call(self.admin, "/api/v1/notifications/" + endpoint, query_string=filters).json

        original, low = send(priority="low")
        _, normal = send()
        _, high = send(priority="high")
        for endpoint, field in (("needs-you", "id"), ("inbox", "key")):
            first = page(endpoint, limit=1)
            self.assertEqual(first["capacity"]["used"], 0)
            rows = first["items"] + page(endpoint, before=first["next_cursor"])["items"]
            self.assertEqual([r[field] for r in rows], [f"request:{i}" for i in (high, normal, low)])
            self.assertEqual([r["effective_priority"] for r in rows], ["high", "normal", "low"])
            self.assertEqual([r["urgency_level"] for r in rows], [5, 3, 1])
            self.assertTrue(all(r["urgency_scale"] == 6 and "points" not in r for r in rows))

        request = {"id": original["id"], "request_id": low}
        change = {**request, "reason": original["reason"], "expected_revision": 0, "priority": "critical"}
        self.action(self.admin, "edit-fyi", change, status=403)
        self.assertEqual(self.action(self.owner, "edit-fyi", change)["revision"], 1)
        ack = f"/api/v1/notifications/requests/{low}/handled"
        self.board.call(self.admin, ack, method="POST", json={"expected_revision": 0}, status=409)
        self.action(self.owner, "edit-fyi", {**request, "expected_revision": 1, "reason": "Updated."})
        self.assertEqual(self.action(self.owner, "edit-fyi", change)["revision"], 1)
        self.assertEqual(self.action(self.owner, "raise-attention", original)["id"], low)
        self.action(self.owner, "raise-attention", {**original, "priority": "critical"}, status=409)
        self.action(self.owner, "edit-fyi", {**change, "priority": "low"}, status=409)
        versions = self.action(self.owner, "fyi-revisions", query_string=request)["items"]
        self.assertEqual([row["priority"] for row in versions], ["critical", "low"])
        self.board.call(self.admin, ack, method="POST", json={"expected_revision": 2})
        row, = page("inbox", state="history", type="fyi")["items"]
        self.assertEqual((row["priority"], row["receipt"]["status"]), ("critical", "read"))
        self.action(self.owner, "edit-fyi", {**change, "expected_revision": 2, "priority": "low"}, status=409)

    def test_fyi_urgency_uses_configured_scale_and_cli(self):
        self.save(self.admin, [{**r, "label": r["priority"].upper(), "enabled": r["priority"] != "modest"}
                               for r in DEFAULTS])
        ticket = self.ticket()
        url = f"/api/v1/tasks/{ticket}/needs-you"
        data = {"kind": "fyi", "recipient": self.sam, "reason": "Done."}
        self.board.call(self.owner, url, method="POST", json={**data, "priority": "modest"}, status=400)
        sent = self.board.call(self.owner, url, method="POST", json={**data, "priority": "elevated"}).json
        item, = self.board.call(self.admin, "/api/v1/notifications/needs-you").json["items"]
        self.assertEqual((item["urgency_level"], item["urgency_scale"], item["urgency_label"]), (3, 5, "ELEVATED"))
        edit = ("edit-fyi", ticket, str(sent["id"]), "Done.", "--expected-revision", "0", "--priority")
        self.assertEqual(self.board.shared_cli(self.owner, *edit, "high")[0], 0)
        second = self.ticket()
        self.assertEqual(self.board.shared_cli(self.owner, "raise-attention", second, "Result.", "--on", self.sam,
                                               "--intent", "fyi", "--priority", "low")[0], 0)
        for key, expected in ((ticket, "high"), (second, "low")):
            item, = self.action(self.owner, "my-sent-requests", query_string={"id": key})["items"]
            self.assertEqual(item["priority"], expected)

    def test_settings_require_visibility_and_admin_and_inherit_existing_labels(self):
        self.ticket()
        self.policy(self.app.test_client(), status=401)
        self.assertEqual(self.policy(self.owner), {"project": "T", "urgency_levels": DEFAULTS, "can_edit": False})
        self.save(self.owner, DEFAULTS, status=403)
        with closing(self.board.connect()) as db, write(db):
            register(db, "LAB", "Restricted fixture", self.avery)
            mark_private(db, "LAB", [self.avery])
        self.policy(self.admin, "LAB", status=404)
        self.save(self.admin, DEFAULTS, "LAB", status=404)
        labels = {"low": "Later", "normal": "Standard", "high": "Soon"}
        self.action(self.admin, "save-ask-policy", {
            "limit": 9, "weights": json.dumps({"S": 1, "M": 3, "L": 4}), "labels": json.dumps(labels),
        })
        inherited = [dict(row, label=labels.get(row["priority"], row["label"])) for row in DEFAULTS]
        self.assertEqual(self.policy(self.admin)["urgency_levels"], inherited)
        custom = [*inherited[:-1], dict(inherited[-1], label="Immediate")]
        result = self.save(self.admin, custom)
        self.assertTrue(result.pop("receipt"))
        self.assertEqual(result, {"project": "T", "urgency_levels": custom, "can_edit": True})
        self.assertEqual(self.policy(self.admin), result)
        self.assertEqual(self.policy(self.owner, "LAB")["urgency_levels"], inherited)
        board = self.action(self.owner, "ask-policy")
        self.assertEqual((board["limit"], board["weights"], board["labels"]), (9, {"S": 1, "M": 3, "L": 4}, labels))
        signed = self.action(self.owner, "ask-policy", query_string={"project": "T"})
        signed.pop("next_step", None)
        self.assertEqual(signed, self.policy(self.owner))
        saved = self.action(self.admin, "save-ask-policy", {"project": "T", "urgency_levels": json.dumps(DEFAULTS)})
        self.assertEqual(saved["urgency_levels"], self.policy(self.admin)["urgency_levels"])
        self.assertEqual(saved["urgency_levels"], DEFAULTS)

    def test_invalid_rows_leave_policy_unchanged(self):
        self.ticket()
        invalid = [DEFAULTS[:-1], DEFAULTS[::-1], [*DEFAULTS[:-1], DEFAULTS[0]]]
        for change in ({"enabled": 1}, {"enabled": "false"}, {"label": "  "}, {"label": "x" * 81},
                       {"priority": "urgent"}):
            invalid.append([*DEFAULTS[:-1], dict(DEFAULTS[-1], **change)])
        for key in LEGACY:
            invalid.append([dict(row, enabled=row["priority"] != key) for row in DEFAULTS])
        for rows in invalid:
            with self.subTest(rows=rows):
                self.save(self.admin, rows, status=400)
        self.assertEqual(self.policy(self.admin)["urgency_levels"], DEFAULTS)

    def inbox(self, **filters):
        query = {"view": "unified", "type": "question", "project": "T", "limit": 1, **filters}
        rows = []
        for _ in KEYS:
            page = self.board.call(self.admin, "/api/v1/notifications/inbox", query_string=query).json
            row, = page["items"]
            rows.append(row)
            query["before"] = page["next_cursor"]
        self.assertIsNone(query["before"])
        return rows

    def test_question_and_decision_cursors_preserve_disabled_keys_and_effort(self):
        # Send the most urgent first so newest-first pagination cannot satisfy the ordering by accident.
        for key in reversed(KEYS):
            ticket = self.ticket()
            if key == "elevated":
                self.action(self.owner, "advance-task", {"id": ticket, "transition": "start", "note": "Review."})
                body = decision(ticket, self.sam, "choose")
                action = "advance-task"
            else:
                body = question(ticket, self.sam, f"question-{key}")
                action = "raise-attention"
            body.update(priority=key, effort="M", needed_by="2031-01-02", time_zone="UTC")
            receipt = self.action(self.owner, action, body)
            preview = next(row for row in receipt["editable"] if row["ticket"] == ticket)
            self.assertEqual((preview["urgency_level"], preview["urgency_scale"], preview["points"]),
                             (KEYS.index(key) + 1, 6, 2))
            if key == "critical":
                original, sent = body, receipt
        rows = self.inbox()
        self.assertEqual([row["effective_priority"] for row in rows], list(reversed(KEYS)))
        self.assertEqual([row["urgency_level"] for row in rows], [6, 5, 4, 3, 2, 1])
        self.assertEqual({(row["urgency_scale"], row["points"]) for row in rows}, {(6, 2)})
        summary = self.board.call(self.admin, "/api/v1/notifications/needs-you", query_string={"limit": 10}).json
        self.assertEqual([row["urgency_level"] for row in summary["items"]], [6, 5, 4, 3, 2, 1])
        ordered = self.inbox(sort="priority")
        self.assertEqual([row["effective_priority"] for row in ordered], list(reversed(KEYS)))
        following = self.board.call(self.admin, "/api/v1/notifications/inbox", query_string={
            "view": "unified", "type": "question", "project": "T", "sort": "priority",
            "after_kind": ordered[0]["kind"], "after_id": ordered[0]["id"],
        }).json
        self.assertEqual([row["key"] for row in following["items"]], [row["key"] for row in ordered[1:]])
        trimmed = [dict(row, enabled=row["priority"] in LEGACY) for row in DEFAULTS]
        trimmed[-1]["label"] = "Immediate"
        self.save(self.admin, trimmed)
        retained = self.inbox()
        self.assertEqual([row["key"] for row in retained], [row["key"] for row in rows])
        self.assertEqual([row["priority"] for row in retained], list(reversed(KEYS)))
        self.assertEqual([row["urgency_label"] for row in retained], [row["label"] for row in reversed(trimmed)])
        self.assertEqual([row["urgency_level"] for row in retained], [3, 3, 2, 2, 1, 1])
        self.assertEqual({(row["urgency_scale"], row["points"]) for row in retained}, {(3, 2)})
        retry = self.action(self.owner, "raise-attention", original)
        self.assertEqual((retry["id"], retry["capacity"]), (sent["id"], sent["capacity"]))
        fresh = {**original, "id": self.ticket(), "request_key": "new-critical"}
        self.action(self.owner, "raise-attention", fresh, status=400)
        edit = {"id": original["id"], "kind": "request", "request_id": sent["id"], "expected_revision": 0}
        self.action(self.owner, "adjust-ask", {**edit, "priority": "modest"}, status=400)
        self.save(self.admin, DEFAULTS)
        self.action(self.owner, "adjust-ask", {**edit, "priority": "modest"})
        changed = next(row for row in self.inbox() if row["key"] == rows[0]["key"])
        self.assertEqual((changed["effective_priority"], changed["urgency_level"], changed["points"]),
                         ("modest", 2, 2))

        for revision, priority, level in ((1, "low", 1), (2, "critical", 6)):
            result = self.action(self.owner, "adjust-ask", {**edit, "expected_revision": revision, "priority": priority})
            preview = next(row for row in result["editable"] if row["ticket"] == original["id"])
            self.assertEqual((preview["urgency_level"], preview["urgency_scale"], preview["points"]), (level, 6, 2))
            changed = next(row for row in self.inbox() if row["key"] == rows[0]["key"])
            self.assertEqual((changed["effective_priority"], changed["urgency_level"], changed["urgency_scale"],
                              changed["effort"], changed["points"]), (priority, level, 6, "M", 2))

    def test_legacy_ask_inherits_ticket_priority_without_effort(self):
        ticket = self.ticket()
        self.action(self.owner, "raise-attention", question(ticket, self.sam, "legacy"))
        self.action(self.owner, "set-priority", {"id": ticket, "priority": "high"})
        row, = self.board.call(self.admin, "/api/v1/notifications/needs-you").json["items"]
        self.assertEqual((row["effective_priority"], row["urgency_level"], row["urgency_scale"], row["urgency_label"]),
                         ("high", 5, 6, "Urgent"))

    def test_recipient_capacity_uses_one_urgency_prefix_across_projects_and_pages(self):
        first = self.ticket()
        with closing(self.board.connect()) as db, write(db):
            register(db, "LAB", "Second project", self.avery)
        lab = self.action(self.owner, "create-task", {"project": "LAB", "title": "Other sample",
                                                      "step": "Check it."})["key"]
        # LAB consumes three of six points. The last one-point Ask cannot skip the two-point overflow.
        for ticket, priority, size in ((first, "high", "M"), (self.ticket(), "normal", "M"),
                                      (self.ticket(), "low", "S"), (lab, "critical", "L")):
            self.action(self.owner, "raise-attention", {
                **question(ticket, self.sam, f"sample-{ticket}"), "priority": priority, "effort": size,
                "needed_by": "2031-01-02", "time_zone": "UTC",
            })
        preview = self.action(self.owner, "ask-capacity", query_string={"id": first, "recipient": self.sam, "effort": "S"})
        self.assertEqual(preview["capacity"]["used"], 8)
        self.assertNotIn("over_capacity", json.dumps(preview))
        for feed, filters in (("needs-you", {}), ("inbox", {"view": "unified", "type": "question"})):
            path = f"/api/v1/notifications/{feed}"
            query = {"project": "T", "limit": 1, **filters}
            for priority, overflow in (("high", False), ("normal", True), ("low", True)):
                page = self.board.call(self.admin, path, query_string=query).json
                row, = page["items"]
                self.assertEqual(row["effective_priority"], priority)
                self.assertIs(row["over_capacity"], overflow)
                query["before"] = page["next_cursor"]
            self.assertIsNone(query["before"])
        self.action(self.owner, "raise-attention", {"id": self.ticket(), "intent": "fyi",
                                                    "recipient": self.sam, "reason": "Read the sample."})
        fyi, = self.board.call(self.admin, "/api/v1/notifications/inbox", query_string={
            "view": "unified", "type": "fyi", "project": "T",
        }).json["items"]
        self.assertNotIn("over_capacity", fyi)

    def test_ticket_questions_match_inbox_after_sender_adjustment(self):
        other, _ = self.board.login(self.app, "Quinn")
        self.save(self.admin, [dict(row, enabled=row["priority"] in LEGACY) for row in DEFAULTS])
        for kind in ("request", "decision"):
            ticket = self.ticket()
            if kind == "decision":
                self.action(self.owner, "advance-task", {"id": ticket, "transition": "start", "note": "Review."})
                body = decision(ticket, self.sam, kind)
                action = "advance-task"
            else:
                body = question(ticket, self.sam, kind)
                action = "raise-attention"
            body.update(priority="normal", effort="L", needed_by="2031-01-02", time_zone="UTC", tags='["release"]')
            self.action(self.owner, action, body)
            row = next(item for item in self.inbox() if item["kind"] == kind)
            self.action(self.owner, "adjust-ask", {
                "id": ticket, "kind": kind, "request_id": row["id"], "expected_revision": 0,
                "priority": "high", "effort": "M",
            })
            row = next(item for item in self.inbox() if item["kind"] == kind)
            path = f"/api/v1/tasks/{ticket}"
            detail = self.board.call(self.admin, path).json
            peer = self.board.call(other, path).json
            if kind == "decision":
                item = detail["ticket_question"]
                self.assertEqual(detail["task"]["context"]["tags"], row["tags"])
                self.assertNotIn("effort", peer["ticket_question"])
            else:
                item, = detail["ticket_asks"]
                self.assertEqual(item["tags"], row["tags"])
                self.assertNotIn("effort", peer["ticket_asks"][0])
            for field in ("priority", "effort", "points", "needed_by", "time_zone", "overdue",
                          "urgency_level", "urgency_scale", "urgency_label"):
                self.assertEqual(item[field], row[field], field)
            self.assertNotIn("capacity", item)
