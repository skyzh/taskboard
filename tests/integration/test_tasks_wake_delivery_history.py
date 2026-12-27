"""Exercise the evidence and visibility of accepted App delivery history."""

from contextlib import closing
import json
from unittest.mock import Mock, patch

from taskboard_server import migrate
from taskboard_server.inbox_batch import BatchMember
from taskboard_server.ready_wake import launch_ready_wake
import tasks_app_wake_activity as app_activity
import tasks_audit as audit
from tasks_core import find_task, import_notification_on
from tasks_notification_log import WAKE_SCHEMA
import tasks_projects as projects
import tasks_ring1 as ring1
from tasks_storage import has_table, read, write
import tasks_wake_delivery_history as history
import tasks_wake_members as members
from tasks_wake_subscriptions import OWNED_READY
import test_tasks_service as service


class WakeDeliveryHistoryTest(service.BackendTestCase):
    def setUp(self):
        self.fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.portal = self.app()
        self.avery, self.owner = self.fixture.login(self.portal, "Avery")
        self.blake, self.other = self.fixture.login(self.portal, "Blake")
        self.now = "2030-04-01T19:00:00Z"
        self.enterContext(patch("tasks_core.timestamp", side_effect=lambda: self.now))

    def app(self):
        return self.fixture.app(portal_reader=True)

    def open_board(self):
        return self.fixture.connect()

    def add(self, project="T", client=None):
        client = client or self.avery
        ticket = self.fixture.action(client, "create-task", {
            "project": project, "title": "Check the fictional delivery", "step": "Read the receipt.",
        })["receipt"].split()[0]
        return self.fixture.task_event(client, ticket)

    def batch(self, db, key, *sources, owner=None, project=None, acceptance="accepted"):
        owner = owner or self.owner
        members.record(db, recipient=owner, envelope=key, acceptance=acceptance, at=self.now, members=[
            BatchMember("ready", source["task"], f"ready:{source['event']}", projects.resolve(db, source["task"]),
                        source["event"], source["at"]) for source in sources
        ])
        if acceptance == "accepted":
            app_activity.record_acceptance(db, owner, project, key, self.now)

    def page(self, *, project=None, recipient=None, viewer=None, limit=20, before=None):
        with closing(self.open_board()) as db, read(db):
            return history.listing(db, project, recipient, before=before, limit=limit, principal=viewer or self.owner)

    def test_missing_history_is_not_reported_as_a_repairable_index(self):
        first = self.add()
        with closing(self.open_board()) as db, write(db):
            self.batch(db, "taskboard-inbox-" + "a" * 64, first)
            db.execute("DROP TABLE inbox_wake_members" + (" CASCADE" if self.postgres_dsn else ""))
        for mode in ({"schema_startup": "validate-only"}, {"schema_operation": "check"},
                     {"schema_operation": "check-upgrade"}):
            with self.assertRaisesRegex(ValueError, r"missing inbox_wake_members\.") as failure:
                self.fixture.app(**mode)
            self.assertNotIn("upgrade", str(failure.exception).lower())
            with closing(self.open_board()) as db:
                self.assertFalse(has_table(db, "inbox_wake_members"))

    def test_missing_member_column_precedes_index_repair(self):
        with closing(self.open_board()) as db, write(db):
            db.execute("DROP INDEX inbox_wake_members_receipt")
            db.execute("ALTER TABLE inbox_wake_members RENAME COLUMN receipt_ref TO legacy_ref")
        for mode in ({"schema_startup": "validate-only"}, {"schema_operation": "check"},
                     {"schema_operation": "check-upgrade"}):
            with self.assertRaisesRegex(ValueError, r"missing inbox_wake_members\.receipt_ref\.") as failure:
                self.fixture.app(**mode)
            self.assertNotIn("upgrade", str(failure.exception).lower())

    def test_matching_index_repair_preserves_recipient_pages(self):
        first, second = self.add(), self.add()
        with closing(self.open_board()) as db, write(db):
            self.batch(db, "taskboard-inbox-" + "a" * 64, first, second)
            self.batch(db, "taskboard-inbox-" + "b" * 64, second, owner=self.other)

        def pages():
            return [self.page(recipient=user)["items"] for user in (self.owner, self.other)]

        expected = pages()
        self.assertEqual([len(page[0]["members"]) for page in expected], [2, 1])
        for suffix in ("ready_match", "goal_match"):
            name = f"inbox_wake_members_{suffix}"
            with closing(self.open_board()) as db, write(db):
                db.execute(f"DROP INDEX {name}")
                members.ensure_schema(db)
            with self.assertRaisesRegex(ValueError, f"Missing {name}"):
                self.fixture.app(schema_startup="validate-only")
            self.app()
            self.fixture.app(schema_operation="check")
            self.assertEqual(pages(), expected)

    def test_recipient_history_is_installed_only_by_migrations(self):
        name = "inbox_wake_members_recipient_history"
        first, second = self.add(), self.add()
        with closing(self.open_board()) as db, write(db):
            self.batch(db, "taskboard-inbox-" + "a" * 64, first, second)
            self.batch(db, "taskboard-inbox-" + "b" * 64, second, owner=self.other)
            db.execute(f"DROP INDEX {name}")
            db.execute(f"""CREATE INDEX IF NOT EXISTS {name}
       ON inbox_wake_members (recipient, project, observed_at, id)""")

        def pages():
            return [self.page(recipient=user)["items"] for user in (self.owner, self.other)]

        expected = pages()
        self.assertEqual([len(page[0]["members"]) for page in expected], [2, 1])
        with patch.object(migrate, "install_ledger_indexes") as install:
            self.fixture.app(schema_operation="upgrade")
            install.assert_not_called()
        self.assertEqual(pages(), expected)
        with closing(self.open_board()) as db, write(db):
            db.execute(f"DROP INDEX {name}")
            members.ensure_schema(db)
        with self.assertRaisesRegex(ValueError, f"Missing {name}"):
            self.fixture.app(schema_startup="validate-only")

        install_indexes = migrate.install_ledger_indexes

        def fail(connection, statements):
            install_indexes(connection, statements)
            self.assertEqual(migrate.missing_ledger_indexes(connection), [])
            raise RuntimeError("after recipient lookup")

        with patch.object(migrate, "install_ledger_indexes", fail), self.assertRaisesRegex(RuntimeError, "after recipient"):
            self.fixture.app(schema_operation="upgrade")
        with self.assertRaisesRegex(ValueError, f"Missing {name}"):
            self.fixture.app(schema_operation="check")
        self.assertEqual(pages(), expected)
        self.app()
        self.fixture.app(schema_startup="validate-only")
        self.assertEqual(pages(), expected)

    def test_receipt_rebuild_preserves_delivery_history(self):
        first, second = self.add(), self.add()
        with closing(self.open_board()) as db, write(db):
            self.batch(db, "taskboard-inbox-" + "a" * 64, first, second)
            self.batch(db, "taskboard-inbox-" + "b" * 64, second, owner=self.other)
        expected = [self.page(recipient=user)["items"] for user in (self.owner, self.other)]
        self.assertEqual([len(rows[0]["members"]) for rows in expected], [2, 1])
        with closing(self.open_board()) as db, write(db):
            db.execute("DROP INDEX inbox_wake_members_receipt")
        self.fixture.app(schema_operation="upgrade")
        self.fixture.app(schema_startup="validate-only")
        self.assertEqual([self.page(recipient=user)["items"] for user in (self.owner, self.other)], expected)

    def test_mixed_batch_projects_edits_and_recipient_filter(self):
        with closing(self.open_board()) as db, write(db):
            projects.register(db, "LAB", "Sample lab", self.owner)
            projects.register(db, "PRIVATE", "Sample private work", self.owner)
            ring1.mark_private(db, "PRIVATE", [self.owner])
        first, lab, private = self.add(), self.add("LAB"), self.add("PRIVATE")
        other = self.add(client=self.blake)
        key, other_key = ("taskboard-inbox-" + value * 64 for value in ("a", "b"))
        with closing(self.open_board()) as db, write(db):
            self.batch(db, key, first, lab, private)
            self.batch(db, other_key, other, owner=self.other)
            self.batch(db, "taskboard-inbox-" + "c" * 64, other, owner=self.other, acceptance="unknown")
            audit.record(db, scope="operator", actor=self.owner, operation="accept-app-wake",
                         record_type="app-wake:board", record_id=key, at=self.now)
            moved = projects.move(db, find_task(db, projects.resolve(db, lab["task"])), "T")

        own = self.page(recipient=self.owner)["items"]
        self.assertEqual([row["id"] for row in own], [key])
        self.assertEqual([row["ticket"] for row in own[0]["members"]], [first["task"], lab["task"], private["task"]])
        self.assertEqual([row["ticket_ref"] for row in own[0]["members"]], [first["task"], moved, private["task"]])
        self.assertEqual(own[0]["member_evidence"], "recorded")
        self.assertIsNone(own[0]["delivered_at"])
        self.assertTrue(all(row["pickup"] is None for row in own[0]["members"]))
        self.assertEqual([row["ticket"] for row in self.page(project="T", recipient=self.owner)["items"][0]["members"]],
                         [first["task"]])
        safe = self.page(viewer=self.other, recipient=self.owner)["items"]
        self.assertEqual([row["ticket"] for row in safe[0]["members"]], [first["task"], lab["task"]])
        self.assertEqual(self.page(viewer=self.other, project="PRIVATE")["items"], [])
        with closing(self.open_board()) as db, write(db):
            projects.move(db, find_task(db, projects.resolve(db, moved)), "PRIVATE")
        safe_after = self.page(viewer=self.other, recipient=self.owner)["items"]
        self.assertEqual([row["ticket"] for row in safe_after[0]["members"]], [first["task"]])

        private_key = "taskboard-inbox-" + "d" * 64
        with closing(self.open_board()) as db, write(db):
            self.batch(db, private_key, private)

        visitor = self.portal.test_client()
        reader, _ = self.fixture.login(self.portal, "Quinn")
        deliveries = "/api/v1/notifications/app-deliveries"
        diagnostics = {"scope": "all", "recipient": self.owner}
        public = self.fixture.call(visitor, deliveries, query_string=diagnostics)
        self.assertEqual(public.headers["Cache-Control"], "no-store")
        self.assertEqual(public.json, self.fixture.call(reader, deliveries, query_string=diagnostics).json)
        self.assertEqual(public.json["items"], safe_after)
        envelope, = public.json["items"]
        self.assertEqual(set(envelope), {
            "id", "recipient", "carrier", "accepted_at", "requested_delivery", "effective_delivery",
            "delivered_at", "member_evidence", "members",
        })
        member, = envelope["members"]
        self.assertEqual(set(member), {"id", "project", "ticket", "ticket_ref", "source_event_id", "cue_kind", "pickup"})
        self.assertNotIn(private_key, public.get_data(as_text=True))
        self.assertNotIn(private["task"], public.get_data(as_text=True))

        wake_members = "/api/v1/notifications/wake-members"
        public_members = self.fixture.call(visitor, wake_members, query_string=diagnostics).json
        self.assertEqual(public_members, self.fixture.call(reader, wake_members, query_string=diagnostics).json)
        self.assertEqual([row["ticket"] for row in public_members["items"]], [first["task"]])
        summary = "/api/v1/notifications/app-delivery-summary"
        public_summary = self.fixture.call(visitor, summary, query_string=diagnostics).json
        self.assertEqual(public_summary, self.fixture.call(reader, summary, query_string=diagnostics).json)
        self.assertEqual([row["accepted"] for row in public_summary["windows"]], [1, 1, 1])
        for path in (deliveries, wake_members, summary):
            self.fixture.call(visitor, path, query_string={"project": "PRIVATE"}, status=404)
        self.fixture.call(self.blake, deliveries, query_string=diagnostics, status=404)
        self.fixture.call(visitor, "/api/v1/notifications/inbox", status=401)
        self.fixture.call(visitor, "/api/v1/notifications/inbox-preview", query_string=diagnostics, status=401)

    def test_pages_use_acceptance_time_and_hide_unmapped_board_acceptance(self):
        first, second, third = self.add(), self.add(), self.add()
        older, newer, newest = ("taskboard-inbox-" + value * 64 for value in ("a", "b", "c"))
        with closing(self.open_board()) as db, write(db):
            self.now = "2030-04-01T19:01:01.15Z"
            self.batch(db, newer, second)
            self.now = "2030-04-01T19:01:01Z"
            self.batch(db, older, first)
            self.now = "2030-04-01T19:01:01.150000Z"
            self.batch(db, newest, third)
            app_activity.record_acceptance(db, self.owner, None, "unknown-envelope", self.now)

        page = self.page(limit=1)
        self.assertEqual([row["id"] for row in page["items"]], [newest])
        self.assertEqual(page["items"][0]["accepted_at"], self.now)
        page = self.page(limit=1, before=page["next_cursor"])
        self.assertEqual([row["id"] for row in page["items"]], [newer])
        page = self.page(limit=1, before=page["next_cursor"])
        self.assertEqual([row["id"] for row in page["items"]], [older])
        self.assertIsNone(page["next_cursor"])
        with self.assertRaisesRegex(ValueError, "cursor returned by App delivery history"):
            self.page(before=json.dumps([self.now, -1]))

    def test_older_ready_and_goal_evidence_stays_partial(self):
        ready = self.add()
        self.fixture.action(self.avery, "set-wake-subscription", {"event_type": OWNED_READY, "enabled": "true"})
        transport = Mock(return_value=(202, {"status": "queued"}))
        self.now = "2030-04-01T19:00:01Z"
        with (closing(self.open_board()) as db,
              patch("tasks_app_wake_activity.observation_at", return_value=self.now)):
            self.assertEqual(launch_ready_wake(db, project="T", task=ready["task"], event_id=ready["event"],
                                              recipient=self.fixture.provider.wake_recipient("Avery"),
                                              transport=transport), "accepted")
        ready_key = json.loads(transport.call_args.args[0].data)["externalEventId"]
        goal_key = "taskboard-goal-" + "d" * 64
        self.now = "2030-04-01T19:00:02Z"
        with closing(self.open_board()) as db, write(db):
            app_activity.record_acceptance(db, self.owner, "T", goal_key, self.now)
        own = self.page(project="T")["items"]
        self.assertEqual([row["id"] for row in own], [goal_key, ready_key])
        self.assertEqual(own[0]["members"], [])
        self.assertEqual(own[1]["members"][0]["source_event_id"], ready["event"])
        self.assertIsNone(own[1]["delivered_at"])
        self.assertEqual({row["member_evidence"] for row in own}, {"partial"})
        self.assertEqual([row["id"] for row in self.page(viewer=self.other)["items"]], [ready_key])

    def test_delivery_and_pickup_use_distinct_exact_evidence(self):
        ready, unrelated = self.add(), self.add()
        receipt_ref = "a" * 64
        key = "taskboard-inbox-" + receipt_ref
        self.now = "2030-04-01T19:00:01Z"
        with closing(self.open_board()) as db, write(db):
            self.batch(db, key, ready, unrelated)
            members.open_ready_offer(db, members.ready_member(db, members.member_id(key, 0), self.owner), self.now)
        self.now = "2030-04-01T19:00:02Z"
        self.fixture.action(self.avery, "advance-task", {
            "id": ready["task"], "transition": "start", "note": "Check the accepted cue.",
        })
        started = self.fixture.task_event(self.avery, ready["task"])
        with closing(self.open_board()) as db, write(db):
            members.record_ready_start(db, members.member_id(key, 0), started["event"])

        def delivery(source, reference):
            with closing(self.open_board()) as db:
                import_notification_on(db, {"schema": WAKE_SCHEMA, "recipient": self.owner, "source": source,
                    "observations": {"acceptance": {"status": "accepted", "at": self.now}, "carrier": "raft_app",
                                     "delivery": {"status": "delivered", "at": self.now}, "receipt_ref": reference}})

        delivery(unrelated, "b" * 64)
        item = self.page()["items"][0]
        self.assertEqual(item["members"][0]["pickup"], {"kind": "started", "at": self.now, "event_id": started["event"]})
        self.assertIsNone(item["members"][1]["pickup"])
        self.assertIsNone(item["delivered_at"])
        delivery(ready, receipt_ref)
        self.assertEqual(self.page()["items"][0]["delivered_at"], "2030-04-01T19:00:02.000000Z")

    def test_goal_and_stalled_members_use_their_signed_dispositions(self):
        self.fixture.action(self.avery, "save-goal", {
            "kind": "dated", "summary": "Review the fixture goal", "deadline": "2030-04-10",
        })
        goal = "T-1"
        self.fixture.action(self.avery, "set-goal-review-time", {"id": goal, "time": "09:00"})
        stalled = self.add()["task"]
        self.fixture.action(self.avery, "advance-task", {
            "id": stalled, "transition": "start", "note": "Begin the fixture.",
        })
        stalled_at = self.fixture.task_event(self.avery, stalled)["event"]
        occurrence = f"review:{goal}:2030-04-01"
        key = "taskboard-inbox-" + "a" * 64
        self.now = "2030-04-01T19:01:00Z"
        with closing(self.open_board()) as db, write(db):
            batch = [BatchMember("goal_review", goal, occurrence, projects.resolve(db, goal), None, None),
                     BatchMember("in_progress", stalled, f"in_progress:{stalled_at}", projects.resolve(db, stalled),
                                 stalled_at, None)]
            members.record(db, recipient=self.owner, envelope=key, members=batch, acceptance="accepted", at=self.now)
            app_activity.record_acceptance(db, self.owner, None, key, self.now)
        self.now = "2030-04-01T19:01:01Z"
        outcome = self.fixture.action(self.avery, "complete-goal-occurrence", {
            "id": goal, "occurrence_key": occurrence, "note": "Checked the fixture goal.",
            "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        })
        self.fixture.action(self.avery, "acknowledge-stalled-cue", {"id": stalled, "event": str(stalled_at)})
        item = self.page()["items"][0]
        self.assertIsNone(item["delivered_at"])
        self.assertEqual([row["pickup"] for row in item["members"]], [
            {"kind": "goal_completed", "at": self.now, "event_id": outcome["event_id"]},
            {"kind": "acknowledged", "at": self.now, "event_id": None},
        ])
