"""Exercise relationship writes and reciprocal reads through signed entry points."""

from contextlib import closing
import json
from unittest.mock import Mock, call

import test_tasks_service as fixtures
import tasks_relationships as relationships
from tasks_core import record
from tasks_projects import register
from tasks_ring1 import mark_private
from tasks_storage import write


class RelationshipTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.app = self.board.app(
            portal_reader=True, project_roster={self.board.provider.people["Avery"]["sub"]: "Avery"},
        )
        self.owner, self.owner_key = self.board.login(self.app, "Avery")
        self.reader, _ = self.board.login(self.app, "Blake")
        for title, brief in (("Authoring ticket", "See T-2."), ("Fixture evidence", "Check the receipt."), ("New evidence", "Check the follow-up.")):
            self.board.action(self.owner, "create-task", {
                "title": title, "brief": brief, "step": "Check the relationship.",
            })

    def detail(self, key, client=None):
        return self.board.action(client or self.owner, "task", query_string={"id": key})

    def save(self, key="T-1", client=None, status=200, **fields):
        return self.board.action(client or self.owner, "save-relationship", {"id": key, **fields}, status=status)

    def test_versioned_relationship_bootstrap_leaves_indexes_to_migrations(self):
        db = Mock()
        relationships.ensure_schema(db, versioned=True)
        self.assertEqual(db.execute.call_args_list, [call(relationships.SCHEMA[0])])
        db.reset_mock()
        relationships.ensure_schema(db)
        self.assertEqual(db.execute.call_args_list, [call(sql) for sql in relationships.SCHEMA])

    def test_nullable_relationship_columns_refused_even_without_null_rows(self):
        self.save(target_id="T-2", kind="related_to")
        for column in ("source", "target", "kind"):
            with self.subTest(column=column):
                with closing(self.board.connect()) as db, write(db):
                    if self.postgres_dsn:
                        db.execute(f"ALTER TABLE task_relationships ALTER COLUMN {column} DROP NOT NULL")
                    else:
                        self.rebuild_nullable(db, column)
                try:
                    for policy in ("validate-only", "auto"):
                        with self.assertRaisesRegex(ValueError, "task_relationships requires NOT NULL"):
                            self.board.app(portal_reader=True, schema_startup=policy)
                finally:
                    with closing(self.board.connect()) as db, write(db):
                        if self.postgres_dsn:
                            db.execute(f"ALTER TABLE task_relationships ALTER COLUMN {column} SET NOT NULL")
                        else:
                            self.rebuild_nullable(db, column, restore=True)

    @staticmethod
    def rebuild_nullable(db, column, *, restore=False):
        table, *indexes = [row[0] for row in db.execute(
            "SELECT sql FROM sqlite_schema WHERE tbl_name='task_relationships' "
            "AND type IN ('table', 'index') AND sql IS NOT NULL ORDER BY type DESC"
        )]
        nullable = f"{column} TEXT"
        required = nullable + " NOT NULL"
        db.execute("ALTER TABLE task_relationships RENAME TO previous_relationships")
        db.execute(table.replace(nullable, required) if restore else table.replace(required, nullable))
        db.execute("INSERT INTO task_relationships SELECT * FROM previous_relationships")
        db.execute("DROP TABLE previous_relationships")
        for statement in indexes:
            db.execute(statement)

    def test_reverse_manual_link_after_pair_validation_and_repair(self):
        first = self.save(target_id="T-2", kind="related_to")["relationship"]["id"]
        with closing(self.board.connect()) as db, write(db):
            db.execute("DROP INDEX task_relationships_pair")
            db.execute("CREATE UNIQUE INDEX task_relationships_pair ON task_relationships (source, target)")
        for policy in ("validate-only", "auto"):
            with self.assertRaisesRegex(ValueError, "task_relationships_pair"):
                self.board.app(portal_reader=True, schema_startup=policy)
        with closing(self.board.connect()) as db, write(db):
            db.execute("DROP INDEX task_relationships_pair")
        with self.assertRaisesRegex(ValueError, "task_relationships_pair"):
            self.board.app(portal_reader=True, schema_startup="validate-only")
        self.board.provider = fixtures.FixtureRaft()
        owner, _ = self.board.login(self.board.app(portal_reader=True), "Avery")
        self.save("T-2", client=owner, target_id="T-1", kind="supported_by", status=409)
        with closing(self.board.connect()) as db:
            self.assertEqual([row[0] for row in db.execute("SELECT id FROM task_relationships")], [first])

    def test_wait_and_manual_link_warn_in_either_order_without_replacing_actions(self):
        for key in ("T-1", "T-2"):
            self.board.action(self.owner, "advance-task", {"id": key, "transition": "start", "note": "Check."})
        first = self.save(key="T-3", target_id="T-1", kind="originated_from")
        self.assertNotIn("relationship_advisory", first)
        code, output, error = self.board.shared_cli(self.owner, "wait", "T-1", "Check.", "--blocked-by", "T-3")
        self.assertEqual((code, error), (0, ""))
        self.assertIn("Advisory · T-3", output)
        wait = self.board.action(self.owner, "advance-task", {
            "id": "T-2", "transition": "wait", "blocked_by": "T-3", "note": "Check.",
        })
        self.assertNotIn("relationship_advisory", wait)
        saved = self.board.call(self.owner, "/api/v1/tasks/T-3/relationships", method="POST", json={
            "target_id": "T-2", "kind": "originated_from",
        }).json
        self.assertIn("T-2", saved["relationship_advisory"])
        changed = self.save(key="T-3", relationship_id=saved["relationship"]["id"], kind="related_to")
        self.assertNotIn("relationship_advisory", changed)
        self.assertEqual(self.detail("T-2")["task"]["state"], "waiting")
        self.assertEqual(len(self.detail("T-3")["relationships"]), 2)

    def test_removed_identity_cannot_edit_or_remove_a_replacement_after_restart(self):
        old = self.save(target_id="T-2", kind="part_of")["relationship"]["id"]
        removal = {"id": "T-1", "relationship_id": old}
        self.board.action(self.owner, "remove-relationship", removal)
        self.board.provider = fixtures.FixtureRaft()
        reopened = self.board.app(
            portal_reader=True, project_roster={self.board.provider.people["Avery"]["sub"]: "Avery"},
        )
        owner, _ = self.board.login(reopened, "Avery")
        replacement = self.save(client=owner, target_id="T-3", kind="depends_on")["relationship"]
        self.save(client=owner, relationship_id=old, kind="supported_by", status=404)
        self.board.action(owner, "remove-relationship", removal, status=404)
        self.assertNotEqual(replacement["id"], old)
        self.assertEqual(self.detail("T-1", owner)["relationships"], [replacement])

    def test_hierarchy_removal_and_peer_links_are_independent_of_waits(self):
        first = self.save(target_id="T-2", kind="part_of")["relationship"]
        self.save(key="T-2", target_id="T-3", kind="part_of")
        self.save(key="T-3", target_id="T-1", kind="part_of", status=409)
        other = self.save(key="T-3", target_id="T-1", kind="depends_on")["relationship"]
        self.save(key="T-3", kind="part_of", relationship_id=other["id"], status=409)
        self.assertEqual(self.detail("T-3")["task"]["state"], "ready")
        with closing(self.board.connect()) as db, write(db):
            db.execute("INSERT INTO peer_asks (task_id, source_task_id, requester, recipient) VALUES (1, 2, ?, ?)",
                       (self.owner_key, self.owner_key))
        self.assertEqual(self.detail("T-2")["peer_relationships"][0]["direction"], "incoming")
        self.assertFalse(self.detail("T-1")["peer_relationships"][0]["can_edit"])
        data = {"relationship_id": first["id"]}
        self.board.action(self.reader, "remove-relationship", {"id": "T-1", **data}, status=403)
        self.board.action(self.owner, "remove-relationship", {"id": "T-2", **data}, status=404)
        removed = self.board.call(self.owner, "/api/v1/tasks/T-1/relationships/remove", method="POST", json=data).json
        self.assertEqual(removed["relationship_id"], first["id"])
        self.assertTrue(removed["receipt"])
        self.assertEqual(self.detail("T-1")["peer_relationships"][0]["target"]["key"], "T-2")
        self.assertEqual(len(self.detail("T-1")["relationships"]), 1)

    def test_create_follow_up_is_atomic_and_explicit(self):
        from unittest.mock import patch
        data = {"title": "Follow up", "step": "Verify the origin.", "project": "T", "origin_ticket": "T-1"}
        self.assertTrue(self.detail("T-1")["can_create_follow_up"])
        self.board.action(self.owner, "create-task", {**data, "origin_ticket": "T-999"}, status=404)
        with patch("tasks_relationships.add", return_value=None):
            self.board.action(self.owner, "create-task", data, status=409)
        with closing(self.board.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 3)
        for saved in (self.board.action(self.owner, "create-task", data),
                      self.board.call(self.owner, "/api/v1/tasks", method="POST", json=data).json):
            row = self.detail(saved["key"])["relationships"][0]
            self.assertEqual((row["kind"], row["direction"], row["target"]["key"]),
                             ("originated_from", "outgoing", "T-1"))
        self.assertEqual([r["direction"] for r in self.detail("T-1")["relationships"]], ["incoming", "incoming"])
        self.assertEqual(self.detail("T-3")["relationships"], [])

    def test_done_origin_stays_locked_and_a_hidden_origin_cannot_be_used(self):
        with closing(self.board.connect()) as db, write(db):
            record(db, 1, "done", self.owner_key, "done", "Complete.", None, [])
        detail = self.detail("T-1")
        self.assertTrue(detail["can_create_follow_up"])
        self.assertFalse(detail["can_add_relationships"])
        data = {"title": "Another ticket", "step": "Check source.", "origin_ticket": "T-1"}
        self.board.call(self.reader, "/api/v1/tasks", method="POST", json=data, status=403)
        self.board.call(self.owner, "/api/v1/tasks", method="POST", json=data)
        self.assertEqual(self.detail("T-1")["task"]["state"], "done")
        with closing(self.board.connect()) as db, write(db):
            register(db, "OPS", "Open", self.owner_key)
            register(db, "LAB", "Restricted", self.owner_key)
            mark_private(db, "LAB", [self.owner_key])
        origin = self.board.action(self.owner, "create-task", {
            "project": "LAB", "title": "Restricted origin", "step": "Check visibility.",
        })["key"]
        self.board.action(self.reader, "create-task", {**data, "project": "OPS", "origin_ticket": origin}, status=404)

    def test_source_matching_is_ticket_scoped_and_preserves_exact_retries(self):
        def save(url, status=200, **fields):
            return self.board.action(self.owner, "link-reference", {
                "id": "T-1", "url": url, "label": "Document", **fields,
            }, status=status)

        url = "https://example.test/report"
        first = url + "?id=private-value#one"
        second = url + "#two"
        save(first)
        original = self.detail("T-1")
        self.assertTrue(original["can_add_reference"])
        self.assertFalse(self.detail("T-1", self.reader)["can_add_reference"])
        self.board.action(self.owner, "link-reference", {"id": "T-2", "url": second, "label": "Other"})
        warning = save(second, 409)
        self.assertEqual(warning["code"], "DUPLICATE_SOURCE")
        self.assertEqual(warning["matching_keys"], [original["sources"][0]["row_key"]])
        self.assertNotIn("private-value", json.dumps(warning))
        self.assertEqual(warning["feedback"][0]["level"], "advisory")
        save(second, 400, duplicate_reason="  ")
        self.assertEqual(self.detail("T-1")["sources"], original["sources"])
        reason = "Separate chapter."
        self.board.call(self.owner, "/api/v1/tasks/T-1/references", method="POST", json={
            "label": "Document", "url": second, "duplicate_reason": reason,
        })
        save(second, duplicate_reason=reason)
        save(first, label="Updated")
        matches = self.detail("T-1")["sources"]
        self.assertEqual({item["url"]: item["label"] for item in matches}, {first: "Updated", second: "Document"})
        conflict = self.board.call(self.owner, "/api/v1/tasks/T-1/references", method="POST", status=409,
                                   json={"url": url, "label": "Index"}).json
        self.assertCountEqual(conflict["matching_keys"], [item["row_key"] for item in matches])
        with closing(self.board.connect()) as db:
            audits = [json.loads(row[0]).get("audit", {}) for row in db.execute(
                "SELECT context FROM events WHERE task_id = 1 AND action = 'log'"
            )]
        self.assertEqual([row["duplicate_reason"] for row in audits if "duplicate_reason" in row], [reason])
        save(url + "/other")

    def test_source_warning_excludes_invisible_internal_destinations(self):
        with closing(self.board.connect()) as db, write(db):
            register(db, "LAB", "Fixture project", self.owner_key)
        self.board.action(self.owner, "create-task", {"project": "LAB", "title": "Hidden", "step": "Check."})
        base = fixtures.ORIGIN + fixtures.BASE + "/"
        self.board.action(self.owner, "link-reference", {
            "id": "T-1", "label": "Private", "url": base + "#task-LAB-1",
        })
        with closing(self.board.connect()) as db, write(db):
            mark_private(db, "LAB", [])
        self.board.action(self.owner, "link-reference", {
            "id": "T-1", "label": "Visible", "url": base + "#task-2",
        })

    def test_signed_create_duplicate_relabel_and_retarget_preserve_legacy_references(self):
        self.assertEqual(self.detail("T-1")["relationships"], [])
        saved = self.save(target_id="T-2", kind="supported_by")
        row = saved["relationship"]
        self.assertEqual((row["kind"], row["direction"], row["target"]["key"], row["can_edit"]),
                         ("supported_by", "outgoing", "T-2", True))
        self.assertTrue(saved["changed"])
        self.save(target_id=2, kind="supported_by", status=409)
        self.save(target_id=2, kind="related_to", status=409)
        conflict = self.board.call(self.owner, "/api/v1/tasks/T-1/relationships", method="POST", status=409,
                                   json={"target_id": "T-2", "kind": "supported_by"}).json
        self.assertIn("Edit or remove", conflict["error"])
        self.assertEqual(self.detail("T-1")["relationships"], [row])
        self.assertEqual(self.detail("T-1")["related_tasks"][0]["key"], "T-2")
        incoming = self.detail("T-2")["relationships"][0]
        self.assertEqual((incoming["id"], incoming["direction"], incoming["target"]["key"], incoming["can_edit"]),
                         (row["id"], "incoming", "T-1", False))
        self.save(key="T-2", relationship_id=row["id"], kind="related_to", status=404)
        self.save(key="T-2", target_id="T-1", kind="related_to", status=409)
        self.save(target_id=3, kind="related_to")
        self.save(relationship_id=row["id"], target_id=3, kind="related_to", status=409)

        changed = self.board.call(self.owner, "/api/v1/tasks/T-1/relationships", method="POST", json={
            "relationship_id": row["id"], "kind": "related_to",
        }).json
        self.assertEqual(changed["relationship"]["kind"], "related_to")
        self.assertEqual(self.detail("T-2")["relationships"][0]["kind"], "related_to")

        new_target = self.board.action(self.owner, "create-task", {
            "title": "Replacement evidence", "step": "Check the result.",
        })["receipt"].split()[0]
        adjusted = self.save(relationship_id=row["id"], target_id=new_target, kind="related_to")["relationship"]
        self.assertEqual((adjusted["id"], adjusted["target"]["key"]), (row["id"], new_target))
        self.assertEqual(self.detail("T-2")["relationships"], [])
        self.assertEqual(self.detail(new_target)["relationships"][0]["id"], row["id"])
        self.assertEqual(self.detail("T-1")["related_tasks"][0]["key"], "T-2")

    def test_relationships_require_source_edit_access_and_both_endpoints_visible(self):
        self.assertFalse(self.detail("T-1", self.reader)["can_add_relationships"])
        self.save(client=self.reader, target_id=2, kind="supported_by", status=403)
        self.save(target_id=1, kind="supported_by", status=400)
        self.board.call(self.app.test_client(), "/api/v1/tasks/T-1/relationships", method="POST",
                        json={"target_id": 2, "kind": "related_to"}, status=401)
        with closing(self.board.connect()) as db, write(db):
            register(db, "LAB", "Fixture project", self.owner_key)
        target = self.board.action(self.owner, "create-task", {
            "title": "Visible project fixture", "step": "Check access.", "project": "LAB",
        })["receipt"].split()[0]
        saved = self.save(target_id=target, kind="related_to")["relationship"]
        self.assertEqual(self.detail("T-1", self.reader)["relationships"][0]["target"]["key"], target)
        with closing(self.board.connect()) as db, write(db):
            mark_private(db, "LAB", [self.owner_key])
        self.assertEqual(self.detail("T-1", self.reader)["relationships"], [])
        anonymous = self.app.test_client()
        self.assertEqual(self.board.call(anonymous, "/api/v1/tasks/T-1").json["relationships"], [])
        self.board.call(anonymous, f"/api/v1/tasks/{target}", status=404)
        self.assertEqual(self.detail("T-1")["relationships"], [])
        self.save(target_id=target, kind="related_to", status=409)
        self.save(relationship_id=saved["id"], target_id=2, kind="related_to", status=409)
        with closing(self.board.connect()) as db, write(db):
            record(db, 1, "done", self.owner_key, "done", "Closed for the permission check.", None, [])
        self.assertFalse(self.detail("T-1")["can_add_relationships"])
        self.save(target_id=2, kind="related_to", status=409)

    def test_knowledge_target_is_visible_reciprocally_without_edit_controls(self):
        self.board.action(self.owner, "create-knowledge", {
            "project": "T", "title": "Verified evidence", "brief": "Read the signed result.",
        })
        row = self.save(target_id="T-4", kind="supported_by")["relationship"]
        self.assertEqual(row["target"]["record_kind"], "knowledge")
        knowledge = self.board.call(self.reader, "/api/v1/knowledge", query_string={"entry": "T-4"}).json["items"][0]
        self.assertFalse(knowledge["can_add_relationships"])
        self.assertEqual(knowledge["relationships"][0]["direction"], "incoming")
        self.assertEqual(knowledge["relationships"][0]["id"], row["id"])
        anonymous = self.app.test_client()
        public_knowledge, = self.board.call(anonymous, "/api/v1/knowledge", query_string={"entry": "T-4"}).json["items"]
        self.assertEqual(public_knowledge["relationships"], knowledge["relationships"])
        for key in ("T-1", "T-4"):
            route = f"/api/v1/tasks/{key}"
            public = self.board.call(anonymous, route).json
            signed = self.board.call(self.reader, route).json
            self.assertEqual(public["relationships"], signed["relationships"])
            self.assertFalse(public["can_add_relationships"])
            self.assertFalse(public["relationships"][0]["can_edit"])
        self.save(key="T-4", target_id=2, kind="related_to", status=403)

    def test_native_and_ticket_backed_goals_share_the_contract(self):
        goal_id = "G-762"
        with closing(self.board.connect()) as db, write(db):
            db.execute("""INSERT INTO goal_outcomes (goal_id, project, owner, author, title, state)
                       VALUES (?, 'T', ?, ?, 'Native fixture Goal', 'open')""",
                       (goal_id, self.owner_key, self.owner_key))
        self.board.action(self.owner, "save-goal", {
            "project": "T", "kind": "standing", "summary": "Ticket-backed fixture Goal",
        })
        native_path = f"/api/v1/goals/{goal_id}"
        self.assertTrue(self.board.call(self.owner, native_path).json["can_add_relationships"])
        self.assertFalse(self.board.call(self.reader, native_path).json["can_add_relationships"])
        saved = self.board.call(self.owner, native_path + "/relationships", method="POST", json={
            "target_id": "T-4", "kind": "related_to",
        }).json["relationship"]
        self.assertEqual((saved["target"]["record_kind"], saved["target"]["key"]), ("goal", "T-4"))
        self.assertEqual(saved["target"]["url"], fixtures.ORIGIN + fixtures.BASE + "/tickets/T-4?view=goal")
        from_ticket = self.board.call(self.owner, "/api/v1/tasks/T-4/goal").json["relationships"][0]
        self.assertEqual((from_ticket["direction"], from_ticket["target"]["id"]), ("incoming", goal_id))
        self.assertEqual(self.detail("T-4")["relationships"][0], from_ticket)
        read = self.board.action(self.owner, "goal-outcome", query_string={"goal_id": goal_id})
        self.assertEqual(read["relationships"], [saved])
        result = self.board.action(self.owner, "save-relationship", {
            "goal_id": goal_id, "relationship_id": saved["id"], "target_id": 2, "kind": "supported_by",
        })
        self.assertEqual(result["relationship"]["target"]["key"], "T-2")
        self.assertEqual(self.detail("T-4")["relationships"], [])
        self.assertEqual(self.detail("T-2")["relationships"][0]["target"]["id"], goal_id)
        inbound = self.save(target_id=goal_id, kind="supported_by")["relationship"]
        self.assertEqual(inbound["target"]["record_kind"], "goal")
        self.assertEqual(len(self.board.call(self.owner, native_path).json["relationships"]), 2)
        removed = self.board.action(self.owner, "remove-relationship", {
            "goal_id": goal_id, "relationship_id": saved["id"],
        })
        self.assertEqual(removed["relationship_id"], saved["id"])
        self.assertEqual(self.detail("T-2")["relationships"], [])
