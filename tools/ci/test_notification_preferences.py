"""Replay signed-in preferences and verify a version-1 PostgreSQL upgrade."""

from contextlib import closing, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
import sqlite3
from tempfile import TemporaryFile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from tools.checkout import add_packages, add_tests

add_packages("client", "cli", "server")
add_tests()

import tasks_service
import test_tasks_service as fixture
from test_tasks_ask_policy import (
    replay_ask_advisory, replay_ask_concurrency, replay_ask_policy, replay_concurrent_ask_advisory,
    replay_linked_ask_escalation,
)
from test_tasks_browser_push_categories import replay_browser_push_categories
from test_tasks_ci_jobs import replay_ci_reporting_modes
from test_tasks_delivery_latency import replay_delivery_latency
import test_tasks_extension_health as extension_health_fixture
import test_tasks_github_conflicts as conflict_fixture
import test_tasks_github_webhooks as webhook_fixture
import test_tasks_provider_collection as provider_collection_fixture
import test_tasks_watcher_config as watcher_config_fixture
from test_reports_summary import replay_active_summary_goal_completions, replay_active_summary_human_cutoff
from test_tasks_ready_pickup import replay_ready_pickup, replay_resumed_ready_order
from test_tasks_notification_plan import replay_notification_plan
from test_tasks_review_handoffs import replay_review_handoffs
from test_tasks_knowledge_archive import replay_knowledge_archive
from test_tasks_knowledge_directory import replay_knowledge_directory_filters
from test_tasks_unified_inbox import replay_ask_priority, replay_unified_inbox
from test_tasks_knowledge_sweeps import (
    replay_exact_knowledge_stage_reconcile, replay_goal_knowledge_stage, replay_knowledge_stage_acknowledgment,
    replay_knowledge_sweeps, replay_recurring_knowledge_stage, replay_typed_goal_knowledge_stage,
)
from test_tasks_migrations import (
    reject_incompatible_profile_definition, replay_additive_rollback, replay_events_action_migration,
    replay_events_index_migration, replay_events_task_migration, replay_extension_migration, replay_review_recipient_migration,
    replay_attention_migration, replay_settings_bootstrap,
    replay_project_maintenance, replay_task_tags, replay_milestones, replay_ask_rechecks,
    replay_decision_reminders, replay_merge_queue_index, replay_retirements,
    replay_wait_link_compatibility, replay_release_watch_migration, replay_stamped_intake_errors,
    replay_snapshot_migration, replay_core_index_migration, replay_goal_evidence_migration, replay_worker_start_migration, replay_backfill_migration, replay_report_index_migration, replay_relationship_successor, replay_tasks_dri_migration,
    replay_validate_only_startup, replay_versioned_profiles, replay_watch_index_repair,
)
from test_tasks_project_move import replay_move
from test_tasks_postboards import replay_postboards
from test_tasks_goal_outcomes import (
    replay_goal_activity_metadata, replay_goal_detail_evidence, replay_goal_migration_cli, replay_migrated_goal_settings,
    replay_goal_review_assessments, replay_native_goal_list_receipts, replay_native_review_start_window,
    replay_operator_tick_before_review_boundary_migration, replay_original_goal_list,
    replay_on_demand_goal_assessment, replay_post_cutover_legacy_goal_history,
    replay_review_added_after_migration, replay_signed_goal_creation_and_repair, replay_typed_run_before_wait_review,
)
from test_tasks_combined_goal_review import replay_combined_review
from test_tasks_goal_criterion_review import replay_goal_criterion_review
from test_tasks_goal_conversion import replay_goal_conversion
from test_tasks_goal_work_setup import replay_goal_work_setup
from test_tasks_review_clock_handoff import (
    replay_handoff, replay_handoff_ambiguous_origin, replay_handoff_concurrency,
    replay_handoff_stale_plan, replay_handoff_unresolved_start,
)
from test_tasks_resources import (
    replay_resource_claims, replay_resource_queue, replay_single_slot_operator_tick, replay_weighted_resources,
    replay_weighted_upgrade,
)
from test_tasks_recurring import (
    replay_project_tick, replay_reusable_upgrade, replay_review_start_window, replay_team_schedules, replay_ticket_recurrence,
    replay_ticket_recurrence_reversal,
)
import test_tasks_ring1 as ring1_fixture
import test_tasks_reports_presence as presence_fixture
from test_tasks_typed_search import replay_typed_search
from test_tasks_wake_plan_receipts import replay_wake_plan_receipts
from taskboard_server.migrate import PROFILE_SHORT_ROLE, SECONDARY_STORES, migrate, migration, postgres_engine
from taskboard_server.ready_wake_operator import main as send_ready
from tasks_core import import_notification_on
import tasks_projects as projects
from tasks_storage import Postgres, SCHEMA_REVISION_TABLE, open_sqlite, write
from tasks_storage_import import copy_table, import_snapshot
from tasks_wake_subscriptions import OWNED_READY, has_subscription
from tasks_goal_offers import idle_offer_counts
import watches


PREFERENCE = "/api/v1/notifications/preferences"
REVISION = "/api/v1/revision"
PUBLISHING = "/api/v1/personal-agents/publishing-instructions"
ORIGIN = {"Origin": fixture.ORIGIN}
INSTRUCTIONS = {"instructions": "Keep the fictional test private.\nUse verified evidence 🚲."}


def load_tests(loader, standard_tests, pattern):
    """Keep local discovery complete and alternate cases between the two CI jobs."""
    shard = os.environ.get("TASKBOARD_SIGNED_SHARD")
    if shard is None:
        return standard_tests
    offset = {"1/2": 0, "2/2": 1}[shard]
    cases = [case for group in standard_tests for case in group]
    return unittest.TestSuite(cases[offset::2])


class StorageReplayTest(unittest.TestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest()
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)

    def postgres_fixture(self):
        port = os.environ.get("TASKBOARD_TEST_POSTGRES_PORT")
        self.assertTrue(port and port.isdecimal() and 0 < int(port) < 65536,
                        "Set TASKBOARD_TEST_POSTGRES_PORT to the disposable PostgreSQL 16 service port.")
        dsn = f"postgresql://taskboard_test:taskboard_test@127.0.0.1:{port}/taskboard_test"
        admin = self.enterContext(closing(Postgres(dsn)))
        self.assertEqual(admin.execute("SHOW server_version_num").fetchone()[0][:2], "16")
        schema = f"preferences_{uuid4().hex}"
        admin.execute(f"CREATE SCHEMA {schema}")
        self.addCleanup(admin.execute, f"DROP SCHEMA {schema} CASCADE")
        return f"{dsn}?options=-csearch_path%3D{schema}"

    def test_delivery_latency_on_postgres(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, external_agent_pilot=True,
                                project_admin_subject=self.board.provider.people["Sam"]["sub"])
        replay_delivery_latency(self, self.board, app, lambda: Postgres(dsn))

    def test_ci_reporting_modes_on_postgres(self):
        dsn = self.postgres_fixture()
        replay_ci_reporting_modes(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_fyi_revisions_on_postgres(self):
        dsn = self.postgres_fixture()
        self.board.replay_sender_fyi_revision(self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_team_dri_enrollment_on_postgres(self):
        admin = self.board.provider.people["Sam"]["sub"]
        roster = {self.board.provider.people["Avery"]["sub"]: "Avery"}
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, team_dri_project="T",
                                project_admin_subject=admin, project_roster=roster)
        self.board.replay_team_dri_enrollment(app, lambda: Postgres(dsn))

    def test_human_attention_stats_on_postgres(self):
        dsn = self.postgres_fixture()
        self.board.replay_human_attention_stats(self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_multiple_question_selection_on_postgres(self):
        self.board.replay_multiple_question_selection(self.postgres_app(self.postgres_fixture()))

    def test_sent_ask_count_on_postgres(self):
        self.board.replay_sent_ask_count(self.postgres_app(self.postgres_fixture()))

    def test_cli_ask_recheck_deferral_on_postgres(self):
        self.board.replay_cli_ask_recheck_deferral(self.postgres_app(self.postgres_fixture()))

    def test_ask_policy_on_postgres(self):
        dsn = self.postgres_fixture()
        replay_ask_policy(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_linked_ask_escalation_on_postgres(self):
        dsn = self.postgres_fixture()
        replay_linked_ask_escalation(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_ask_quota_serializes_decision_and_question_on_postgres(self):
        dsn = self.postgres_fixture()
        replay_ask_concurrency(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_pending_ask_advisory_on_postgres(self):
        dsn = self.postgres_fixture()
        replay_ask_advisory(self, self.board, lambda config: self.postgres_app(dsn, browser_push_config=config),
                            lambda: Postgres(dsn))

    def test_pending_ask_advisory_serializes_concurrent_sends_on_postgres(self):
        dsn = self.postgres_fixture()
        replay_concurrent_ask_advisory(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_notification_plan_on_postgres(self):
        dsn = self.postgres_fixture()
        replay_notification_plan(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_fyi_writers_on_postgres(self):
        dsn = self.postgres_fixture()
        self.board.replay_fyi_writers(self.postgres_app(dsn), lambda: Postgres(dsn))

    def postgres_app(self, dsn, **options):
        options.setdefault("portal_reader", True)
        self.board.provider = fixture.FixtureRaft()
        return fixture.signed_app(None, self.board.provider, postgres_dsn=dsn, **options)

    def replay(self, app):
        client, _ = self.board.login(app, "Sam")
        original = self.board.call(client, PREFERENCE).json["task_creations"]
        before = self.board.call(client, REVISION).json
        for enabled in (not original, original):
            change = {"task_creations": enabled}
            self.assertEqual(self.board.call(client, PREFERENCE, method="POST", json=change).json, change)
            self.assertEqual(self.board.call(client, PREFERENCE).json, change)
            changed = self.board.call(client, REVISION).json
            self.assertNotEqual(changed, before)

            self.assertEqual(self.board.call(client, PREFERENCE, method="POST", json=change).json, change)
            self.assertEqual(self.board.call(client, PREFERENCE).json, change)
            self.assertEqual(self.board.call(client, REVISION).json, changed)
            before = changed

    def test_sqlite(self):
        self.replay(self.board.app(portal_reader=True))

    def test_postgres_fixture_reopens_with_a_fresh_provider_and_keeps_sqlite_separate(self):
        dsn = self.postgres_fixture()
        first = self.postgres_app(dsn, initial_project=("NEW", "New Project"))
        _, actor = self.board.login(first, "Avery")
        provider = self.board.provider
        self.assertIn("Avery", provider.issued)
        reopened = self.postgres_app(dsn, initial_project=None)
        self.assertIsNot(self.board.provider, provider)
        self.assertEqual(self.board.provider.issued, set())
        self.assertEqual(self.board.call(reopened.test_client(), "/api/v1/projects").json["default_project"], "NEW")
        self.assertEqual(self.board.login(reopened, "Avery")[1], actor)
        self.assertFalse(self.board.ledger_prepared)
        self.assertFalse(self.board.database.exists())

    def test_postgres_worker_launch_rollups(self):
        dsn = self.postgres_fixture()
        self.board.replay_worker_launch_rollups(self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_peer_outcomes(self):
        dsn = self.postgres_fixture()
        self.board.replay_peer_outcomes(self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_review_handoffs(self):
        dsn = self.postgres_fixture()
        replay_review_handoffs(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_hourly_alert_inventory(self):
        dsn = self.postgres_fixture()
        self.board.replay_hourly_alert_inventory(self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_hourly_ready_alert(self):
        dsn = self.postgres_fixture()
        self.board.replay_hourly_ready_alert(self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres(self):
        self.replay(self.postgres_app(self.postgres_fixture()))

    def test_source_icons_on_postgres(self):
        dsn = self.postgres_fixture()
        self.board.replay_source_icons(lambda **options: self.postgres_app(dsn, **options))

    def test_postgres_typed_search(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, project_admin_subject=fixture.FixtureRaft().people["Sam"]["sub"])
        replay_typed_search(self, self.board, app, lambda: Postgres(dsn))

    def test_postgres_historical_activity(self):
        dsn = self.postgres_fixture()
        self.board.replay_historical_activity(self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_activity_deletion(self):
        dsn = self.postgres_fixture()
        self.postgres_app(dsn)
        with closing(Postgres(dsn)) as db, write(db):
            db.execute("DROP TABLE activity_deletions")
        self.board.replay_activity_deletion(self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_done_wait_guard(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, project_admin_subject=fixture.FixtureRaft().people["Sam"]["sub"])
        self.board.replay_done_wait_guard(app, lambda: Postgres(dsn))

    def test_postgres_bounded_remaining(self):
        dsn = self.postgres_fixture()
        self.board.replay_bounded_remaining(self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_active_summary_goal_completions(self):
        dsn = self.postgres_fixture()
        replay_active_summary_goal_completions(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_active_summary_human_cutoff(self):
        dsn = self.postgres_fixture()
        replay_active_summary_human_cutoff(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_migrated_goal_settings(self):
        dsn = self.postgres_fixture()
        replay_migrated_goal_settings(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_goal_review_added_after_migration(self):
        dsn = self.postgres_fixture()
        replay_review_added_after_migration(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_signed_ready_pickup(self):
        dsn = self.postgres_fixture()
        replay_ready_pickup(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_resumed_ready_order(self):
        dsn = self.postgres_fixture()
        replay_resumed_ready_order(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_signed_runtime_observations(self):
        dsn = self.postgres_fixture()
        self.board.replay_runtime_pilot(lambda **options: self.postgres_app(dsn, **options), lambda: Postgres(dsn))

    def test_postgres_all_projects_runtime_timeline(self):
        dsn = self.postgres_fixture()
        self.board.replay_runtime_all_projects(
            lambda **options: self.postgres_app(dsn, portal_reader=False, **options), lambda: Postgres(dsn),
        )

    def test_postgres_signed_directory_runtime_observations(self):
        dsn = self.postgres_fixture()
        self.board.replay_directory_runtime_observations(
            lambda **options: self.postgres_app(dsn, portal_reader=False, **options), lambda: Postgres(dsn),
        )

    def test_missing_goal_indexes_are_installed_on_snapshot_transfer(self):
        from test_review_import_storage import seed

        paths, source_id, _, native, imported, _, _, _ = seed(self.board, self.board.app(portal_reader=True))
        path = self.board.scratch / "indexes.sqlite"
        with closing(sqlite3.connect(self.board.database)) as source, closing(sqlite3.connect(path)) as dest, dest:
            source.backup(dest)
            dest.execute("UPDATE tasks SET project_prefix='T', project_number=? WHERE id=?", (source_id, source_id))
            dest.execute("DROP INDEX goal_outcomes_project")
            dest.execute("DROP INDEX goal_outcome_runs_completion")
            dest.execute("DROP INDEX notification_log_recipient")
            dest.execute("DROP INDEX extension_notifications_recipient")
            dest.execute("DROP INDEX wake_log_recipient")
            dest.execute("DROP INDEX inbox_wake_members_receipt")
            dest.execute("DROP INDEX inbox_wake_members_recipient_history")
            dest.execute("DROP INDEX inbox_wake_members_ready_match")
            dest.execute("DROP INDEX inbox_wake_members_goal_match")
            dest.execute("DROP INDEX knowledge_stage_source")
            dest.execute("DROP INDEX knowledge_recurring_stage_source")
            dest.execute("DROP INDEX knowledge_maintenance_dri")
            dest.execute("DROP INDEX task_project_aliases_task")
            dest.execute("DROP INDEX project_resource_queue_fifo")
            dest.execute("DROP INDEX goal_watches_watcher")
            dest.execute("DROP INDEX provider_collection_active")
            dest.execute("DROP INDEX reports_presence_expiry")
            dest.execute("DROP INDEX reports_presence_project")
            dest.execute("DROP INDEX knowledge_publication_order")
        before = path.read_bytes()
        dsn = self.postgres_fixture()
        import_snapshot(path, dsn)
        self.postgres_app(dsn, schema_operation="check")
        with self.assertRaisesRegex(ValueError, "empty PostgreSQL"):
            import_snapshot(path, dsn)
        self.assertTrue(path.read_bytes() == before)
        app = self.postgres_app(dsn)
        self.assertEqual(self.board.call(app.test_client(), paths[0]).json["items"], [imported, native])

    def test_earlier_and_empty_review_mapping_snapshots(self):
        from taskboard_server.migrate import AGENT_API_USAGE

        self.board.app()
        for earlier in (False, True):
            path = self.board.scratch / f"mapping-{earlier}.sqlite"
            with closing(sqlite3.connect(self.board.database)) as source, closing(sqlite3.connect(path)) as dest, dest:
                source.backup(dest)
                if earlier:
                    dest.execute("DROP TABLE goal_recurring_review_imports")
                    dest.execute("DROP INDEX events_task_current")
                    dest.execute("DROP TABLE watched_fyi_receipts")
                    dest.execute("DROP TABLE watched_fyi_preferences")
                    dest.execute(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num=?", (AGENT_API_USAGE,))
            before = path.read_bytes()
            dsn = self.postgres_fixture()
            copied = import_snapshot(path, dsn)
            self.assertEqual(copied.get("goal_recurring_review_imports"), None if earlier else 0)
            self.assertTrue(path.read_bytes() == before)
            with closing(Postgres(dsn)) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM goal_recurring_review_imports").fetchone()[0], 0)

    def test_moved_review_mapping_survives_transfer_and_repeat_refusal(self):
        from test_review_import_storage import seed

        paths, _, _, native, _, _, _, _ = seed(self.board, self.board.app(portal_reader=True))
        path = self.board.scratch / "mapping.sqlite"
        with closing(sqlite3.connect(self.board.database)) as source, closing(sqlite3.connect(path)) as dest:
            source.backup(dest)
        before = path.read_bytes()
        dsn = self.postgres_fixture()
        self.assertEqual(import_snapshot(path, dsn)["goal_recurring_review_imports"], 1)
        with self.assertRaisesRegex(ValueError, "empty PostgreSQL"):
            import_snapshot(path, dsn)
        self.assertTrue(path.read_bytes() == before)
        with closing(Postgres(dsn)) as db:
            row = db.execute("SELECT definition_id, goal_id FROM goal_recurring_review_imports").fetchone()
            self.assertEqual(tuple(row), (1, "G-1"))
        app = self.postgres_app(dsn)
        self.assertEqual(self.board.call(app.test_client(), paths[0]).json["items"], [native])

    def test_interval_history_import_preserves_interrupted_slots(self):
        from test_interval_history_storage import assert_reviews, seed

        seed(self.board, self.board.app(portal_reader=True))
        path = self.board.scratch / "interval.sqlite"
        with closing(sqlite3.connect(self.board.database)) as source, closing(sqlite3.connect(path)) as dest:
            source.backup(dest)
            rows = source.execute("SELECT * FROM goal_interval_review_history ORDER BY occurrence_key").fetchall()
        before = path.read_bytes()
        dsn = self.postgres_fixture()
        self.assertEqual(import_snapshot(path, dsn)["goal_interval_review_history"], 3)
        with closing(Postgres(dsn)) as db:
            copied = db.execute("SELECT * FROM goal_interval_review_history ORDER BY occurrence_key").fetchall()
            self.assertEqual([tuple(row) for row in copied], rows)
        with self.assertRaisesRegex(ValueError, "empty PostgreSQL"):
            import_snapshot(path, dsn)
        self.assertTrue(path.read_bytes() == before)
        owner, _ = self.board.login(self.postgres_app(dsn), "Avery")
        assert_reviews(self.board, owner)

    def test_handoff_import_retries_and_preserves_exact_signed_replay(self):
        from test_review_clock_storage import transfer

        request, receipt = transfer(self.board, self.board.app(portal_reader=True))
        path = self.board.scratch / "handoff.sqlite"
        with closing(sqlite3.connect(self.board.database)) as source, closing(sqlite3.connect(path)) as dest:
            source.backup(dest)
        before = path.read_bytes()
        dsn = self.postgres_fixture()

        def interrupt(source, destination, table):
            count = copy_table(source, destination, table)
            if table == "review_clock_handoffs":
                raise RuntimeError("after handoff")
            return count

        with patch("tasks_storage_import.copy_table", interrupt), self.assertRaisesRegex(RuntimeError, "after handoff"):
            import_snapshot(path, dsn)
        with closing(Postgres(dsn)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM pg_tables WHERE schemaname=current_schema()").fetchone()[0], 0)
        self.assertEqual(import_snapshot(path, dsn)["review_clock_handoffs"], 1)
        self.assertTrue(path.read_bytes() == before)
        owner, _ = self.board.login(self.postgres_app(dsn), "Avery")
        self.assertEqual(self.board.action(owner, "handoff-review-clock", request), receipt)
        self.board.action(owner, "handoff-review-clock", dict(request, digest="0" * 64), status=409)

    def test_postgres_review_clock_handoffs(self):
        for reusable in (False, True):
            with self.subTest(reusable=reusable):
                dsn = self.postgres_fixture()
                replay_handoff(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn), reusable=reusable)

    def test_postgres_review_clock_handoff_ambiguous_origin(self):
        dsn = self.postgres_fixture()
        replay_handoff_ambiguous_origin(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_review_clock_handoff_concurrent_retries(self):
        dsn = self.postgres_fixture()
        replay_handoff_concurrency(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_review_clock_handoff_stale_plan(self):
        dsn = self.postgres_fixture()
        replay_handoff_stale_plan(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_review_clock_handoff_unresolved_start(self):
        dsn = self.postgres_fixture()
        replay_handoff_unresolved_start(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_operator_collects_directory_stats_after_recurring_tick(self):
        dsn = self.postgres_fixture()
        self.board.replay_operator_directory_stats(
            lambda **options: self.postgres_app(dsn, portal_reader=False, **options), lambda: Postgres(dsn),
            lambda at, *options: self.postgres_operator_tick(dsn, at, *options),
        )

    def postgres_operator_tick(self, dsn, at, *options):
        output = StringIO()
        with patch.dict(os.environ, {"TASKS_POSTGRES_DSN": dsn}), redirect_stdout(output):
            result = fixture.tasks_main(["--postgres", "recurring-tick", "--as-of", at, *options])
        self.assertEqual(result, 0)
        return output.getvalue()

    def test_postgres_runtime_retention_runs_when_reporting_is_disabled(self):
        dsn = self.postgres_fixture()
        self.board.replay_runtime_retention(
            lambda **options: self.postgres_app(dsn, **options), lambda: Postgres(dsn),
            lambda at: self.postgres_operator_tick(dsn, at, "--deferrals-only"),
        )

    def test_postgres_exact_deferral_feeds_one_shot_ready_carrier(self):
        self.replay_postgres_scheduled_ready(recurring=False)

    def test_postgres_recurring_tick_feeds_one_shot_ready_carrier(self):
        self.replay_postgres_scheduled_ready(recurring=True)

    def replay_postgres_scheduled_ready(self, *, recurring):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn)
        owner, owner_id = self.board.login(app, "Avery")
        peer, _ = self.board.login(app, "Blake")
        recipient = self.board.provider.wake_recipient("Avery")
        self.board.action(owner, "set-wake-subscription", {"project": "T", "event_type": OWNED_READY, "enabled": "true"})
        planned, early, due = "2030-04-01T19:25:00Z", "2030-04-01T19:29:59Z", "2030-04-01T19:30:00Z"
        with patch("tasks_core.timestamp", return_value=planned):
            if recurring:
                saved = self.board.action(owner, "recurring-add", {
                    "project": "T", "key": "example", "title": "Review the example", "step": "Inspect the record.",
                    "cadence_hours": 4, "next_at": due,
                })
                ticket = saved["receipt"].split()[-1]
                options, outcome, idle, released_once = (), "issued", 0, 1
            else:
                saved = self.board.action(owner, "create-task", {
                    "title": "Review the example", "step": "Inspect the record.",
                })
                ticket = saved["receipt"].split()[0]
                code, _, error = self.board.shared_cli(owner, "remind", ticket, "--until", due)
                self.assertEqual(code, 0, error)
                options, outcome, idle, released_once = ("--deferrals-only",), "released_deferrals", [], [ticket]

        sent = []

        def submit(request):
            self.assertEqual(request.full_url, "https://api.raft.build/api/oauth/agent-events")
            self.assertEqual(request.get_header("Authorization"), "Bearer " + recipient.access_token)
            sent.append(request.data)
            if len(sent) == 1:
                raise TimeoutError("Fixture accepted the wake but lost the reply.")
            self.assertEqual(sent[-1], sent[0])
            return 200, {"deduped": True}

        def wake(event):
            output = StringIO()
            with (TemporaryFile() as token, patch.dict(os.environ, {"TASKS_POSTGRES_DSN": dsn}),
                  redirect_stdout(output)):
                token.write((recipient.access_token + "\n").encode("ascii"))
                token.seek(0)
                code = send_ready([
                    "--project", "T", "--task", ticket, "--event-id", str(event),
                    "--server-id", recipient.identity.server_id, "--recipient-id", recipient.identity.subject,
                    "--token-fd", str(os.dup(token.fileno())),
                ], transport=submit)
            return code, json.loads(output.getvalue())["status"]

        parked = self.board.action(owner, "task", query_string={"id": ticket})["task"]
        self.assertEqual(parked["state"], "parked")
        self.assertIsNone(self.board.action(owner, "my-next")["work"])
        self.assertEqual(wake(parked["event_id"]), (1, "not_attempted"))
        self.assertEqual(sent, [])
        first = json.loads(self.postgres_operator_tick(dsn, early, *options))
        self.assertEqual(first[outcome], idle)
        self.assertIsNone(self.board.action(owner, "my-next")["work"])
        with patch("tasks_core.timestamp", return_value=due):
            released = json.loads(self.postgres_operator_tick(dsn, due, *options))
            replay = json.loads(self.postgres_operator_tick(dsn, due, *options))
            self.assertEqual(released[outcome], released_once)
            self.assertEqual(replay[outcome], idle)

            work = self.board.action(owner, "my-next")["work"]
            self.assertEqual((work["key"], work["kind"]), (ticket, "ready"))
            self.assertIsNone(self.board.action(peer, "my-next")["work"])
            source = self.board.task_event(owner, ticket)
            self.assertEqual(source["at"], due)
            event = source["event"]
            self.assertEqual(wake(parked["event_id"]), (1, "not_attempted"))
            self.assertEqual(wake(event), (1, "unknown"))
            with closing(Postgres(dsn)) as db:
                pending = db.execute("SELECT acceptance FROM wake_log WHERE source_event_id = ?", (event,)).fetchone()
                self.assertEqual(pending["acceptance"], "pending")
            self.assertEqual(wake(event), (0, "accepted"))
            self.assertEqual(wake(event), (0, "already_accepted"))
            self.assertEqual(len(sent), 2)
            self.assertIn(f"{fixture.ORIGIN}{fixture.BASE}/tickets/{ticket}", json.loads(sent[0])["summary"])
            with closing(Postgres(dsn)) as db:
                receipt = db.execute(
                    "SELECT recipient, acceptance, carrier, delivery, start_event_id FROM wake_log WHERE source_event_id = ?",
                    (event,),
                ).fetchone()
                self.assertEqual(tuple(receipt), (owner_id, "accepted", "raft_app", None, None))

            code, output, error = self.board.shared_cli(owner, "next")
            self.assertEqual(code, 0, error)
            self.assertIn(f"{ticket} · Ready", output)
            code, _, error = self.board.shared_cli(owner, "start", ticket, "Read the scheduled example.")
            self.assertEqual(code, 0, error)
            self.assertEqual(wake(event), (1, "not_attempted"))
            self.assertEqual(len(sent), 2)
        activity = self.board.action(owner, "task-activity", query_string={"id": ticket})["items"]
        self.assertEqual([(row["actor"], row["at"]) for row in activity if row["action"] == "start"], [(owner_id, due)])

    def test_postgres_runtime_upgrade_creates_the_table_on_existing_ledgers(self):
        dsn = self.postgres_fixture()
        self.replay_runtime_upgrade(lambda **options: self.postgres_app(dsn, **options),
                                    lambda: Postgres(dsn), legacy_sample=False)

    def test_postgres_runtime_upgrade_preserves_older_samples(self):
        dsn = self.postgres_fixture()
        self.replay_runtime_upgrade(lambda **options: self.postgres_app(dsn, **options),
                                    lambda: Postgres(dsn), legacy_sample=True)

    def test_sqlite_runtime_upgrade_creates_the_table_on_existing_ledgers(self):
        self.replay_runtime_upgrade(self.sqlite_runtime_app, lambda: open_sqlite(self.board.database),
                                    legacy_sample=False)

    def test_sqlite_runtime_upgrade_preserves_older_samples(self):
        self.replay_runtime_upgrade(self.sqlite_runtime_app, lambda: open_sqlite(self.board.database),
                                    legacy_sample=True)

    def test_postgres_import_starts_new_runtime_observations(self):
        subject = self.board.provider.people["Avery"]["sub"]
        options = {"runtime_enrollments": {"T": {subject}}, "project_roster": {subject: "Avery"}}
        app = self.sqlite_runtime_app(**options)
        reporter, _ = self.board.login(app, "Avery")
        reader, _ = self.board.login(app, "Sam")
        path = "/api/v1/stats/runtime"
        first, next_minute, end = [f"2026-11-27T18:0{minute}:00Z" for minute in range(3)]
        bounds = {"project": "T", "from": first, "to": end}
        sample = {"project": "T", "state": "working", "observed_at": first,
                  "raft_status": "active; working", "run_id": "123e4567-e89b-12d3-a456-426614174000"}
        with patch("tasks_core.timestamp", return_value=first):
            self.board.action(reporter, "report-runtime-observation", sample)
            self.assertEqual(self.board.call(reader, path, query_string=bounds).json["observed_through"], first)

        dsn = self.postgres_fixture()
        self.assertNotIn("runtime_observations", import_snapshot(self.board.database, dsn))
        imported = self.postgres_app(dsn, **options)
        reporter, _ = self.board.login(imported, "Avery")
        reader, _ = self.board.login(imported, "Sam")
        with patch("tasks_core.timestamp", return_value=end):
            self.assertIsNone(self.board.call(reader, path, query_string=bounds).json["observed_through"])
            self.board.action(reporter, "report-runtime-observation", {**sample, "observed_at": next_minute})
            timeline = self.board.call(reader, path, query_string=bounds).json
        self.assertEqual(timeline["observed_through"], next_minute)
        self.assertEqual([row["readings"] for row in timeline["agents"][0]["intervals"]], [[], [next_minute]])
        with closing(open_sqlite(self.board.database)) as db:
            self.assertEqual(db.execute("SELECT observed_at FROM runtime_observations").fetchone()[0], first)

    def sqlite_runtime_app(self, **options):
        self.board.provider = fixture.FixtureRaft()
        return self.board.app(portal_reader=True, **options)

    def replay_runtime_upgrade(self, make_app, open_board, *, legacy_sample):
        owner, owner_id = self.board.login(make_app(), "Avery")
        self.board.action(owner, "create-task", {"title": "Existing ticket", "step": "Check."})
        subject = self.board.provider.people["Avery"]["sub"]
        earlier = "2026-11-27T18:00:00Z"
        recent = "2026-11-27T18:01:00Z"
        end = "2026-11-27T18:02:00Z"
        run_id = "123e4567-e89b-12d3-a456-426614174000"
        with closing(open_board()) as db, write(db):
            if legacy_sample:
                db.execute("ALTER TABLE runtime_observations DROP COLUMN raft_activity")
                db.execute("ALTER TABLE runtime_observations DROP COLUMN raft_status")
                db.execute("ALTER TABLE runtime_observations DROP COLUMN directory_activity")
                db.execute(
                    """
                    INSERT INTO runtime_observations (project, owner, slot, observed_at, run_id, state)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """, ("T", owner_id, earlier, earlier, run_id, "working"),
                )
            else:
                db.execute("DROP TABLE runtime_observations")

        app = make_app(runtime_enrollments={"T": {subject}})
        reporter, reopened_id = self.board.login(app, "Avery")
        viewer, _ = self.board.login(app, "Sam")
        self.assertEqual(reopened_id, owner_id)
        self.assertEqual(self.board.action(reporter, "task", query_string={"id": "T-1"})["task"]["title"],
                         "Existing ticket")
        with patch("tasks_core.timestamp", return_value=end):
            sample = {"project": "T", "state": "online", "observed_at": recent, "run_id": run_id,
                      "raft_status": "active; online: Idle"}
            accepted = self.board.action(reporter, "report-runtime-observation", sample)
            self.assertEqual(self.board.action(reporter, "report-runtime-observation", sample), accepted)
            timeline = self.board.call(viewer, "/api/v1/stats/runtime", query_string={
                "project": "T", "from": earlier, "to": end,
            }).json
        self.assertEqual(timeline["observed_through"], recent)
        before, current = timeline["agents"][0]["intervals"]
        self.assertEqual(before["state"], "working" if legacy_sample else "unknown")
        self.assertEqual(before["readings"], [earlier] if legacy_sample else [])
        self.assertEqual(current["readings"], [recent])
        self.assertNotIn("directory_activity", before)
        self.assertNotIn("directory_activity", current)
        self.assertEqual((current["raft_activity"], current["raft_status"]), ("online", "active; online: Idle"))

    def test_postgres_signed_actionable_inbox(self):
        subject = self.board.provider.people["Sam"]["sub"]
        self.board.replay_actionable_inbox(self.postgres_app(self.postgres_fixture(), creation_default_subject=subject))

    def test_postgres_signed_inbox_rechecks_revoked_project_access(self):
        admin = self.board.provider.people["Sam"]["sub"]
        self.board.replay_inbox_revoked_project_access(self.postgres_app(self.postgres_fixture(), project_admin_subject=admin))

    def test_postgres_signed_original_recipient_decision_receipt(self):
        dsn = self.postgres_fixture()
        self.board.replay_original_recipient_decision_receipt(self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_sqlite_signed_cli_lifecycle(self):
        self.replay_signed_cli_lifecycle(self.board.app(portal_reader=True))

    def test_postgres_signed_cli_lifecycle(self):
        self.replay_signed_cli_lifecycle(self.postgres_app(self.postgres_fixture()))

    def replay_signed_cli_lifecycle(self, app):
        agent, owner_id = self.board.login(app, "Avery")
        viewer, _ = self.board.login(app, "Sam")
        for title in ("First dependency", "Second dependency"):
            self.board.action(agent, "create-task", {"title": title, "step": "Check."})
        for command in (
            ("start", "T-1", "Started the fixture."),
            ("wait", "T-1", "Waiting for the second fixture.", "--blocked-by", "T-2"),
            ("resume", "T-1", "The fixture can continue."),
            ("done", "T-1", "The fixture is complete."),
        ):
            code, output, error = self.board.shared_cli(agent, *command, shared_flag=command[0] == "wait")
            self.assertEqual((code, error), (0, ""))
            self.assertIn("Committed · T-1", output)
        result = self.board.call(viewer, "/api/v1/tasks/T-1").json["task"]
        self.assertEqual((result["state"], result["dri"]), ("done", owner_id))
        activity = self.board.action(agent, "task-activity", query_string={"id": "T-1"})["items"]
        self.assertEqual([event["action"] for event in activity], ["done", "resume", "wait", "start", "add"])

    def test_postgres_signed_resource_claims(self):
        dsn = self.postgres_fixture()
        replay_resource_claims(self, self.board, lambda: self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_due_typed_run_leads_parked_prerequisite_review(self):
        dsn = self.postgres_fixture()
        replay_typed_run_before_wait_review(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_signed_goal_detail_evidence(self):
        dsn = self.postgres_fixture()
        replay_goal_detail_evidence(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_canonical_goal_and_recurrence_reads(self):
        dsn = self.postgres_fixture()
        self.board.replay_canonical_goal_and_recurrence_reads(self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_signed_goal_activity_metadata(self):
        dsn = self.postgres_fixture()
        replay_goal_activity_metadata(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_signed_native_goal_list_receipts(self):
        dsn = self.postgres_fixture()
        replay_native_goal_list_receipts(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_signed_on_demand_goal_assessment(self):
        dsn = self.postgres_fixture()
        replay_on_demand_goal_assessment(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_signed_goal_review_assessment(self):
        dsn = self.postgres_fixture()
        replay_goal_review_assessments(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_signed_goal_work_setup(self):
        dsn = self.postgres_fixture()
        replay_goal_work_setup(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_signed_goal_conversion(self):
        app = self.postgres_app(self.postgres_fixture())
        owner, _ = self.board.login(app, "Avery")
        replay_goal_conversion(self, self.board, owner)

    def test_postgres_goal_criterion_uses_configured_review(self):
        dsn = self.postgres_fixture()
        replay_goal_criterion_review(self, self.board, self.postgres_app(dsn))

    def test_postgres_combined_goal_review(self):
        dsn = self.postgres_fixture()
        replay_combined_review(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_historical_goal_list_shares_health_and_preserves_exact_review_scope(self):
        dsn = self.postgres_fixture()
        replay_original_goal_list(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_signed_native_review_start_window(self):
        dsn = self.postgres_fixture()
        replay_native_review_start_window(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_operator_tick_before_review_boundary_migration(self):
        dsn = self.postgres_fixture()
        replay_operator_tick_before_review_boundary_migration(
            self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn),
            lambda due: json.loads(self.postgres_operator_tick(dsn, due)),
        )

    def test_postgres_signed_goal_creation_and_exact_repair(self):
        dsn = self.postgres_fixture()
        with patch.dict(os.environ, {"TASKS_POSTGRES_DSN": dsn}):
            replay_signed_goal_creation_and_repair(
                self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn), ["--postgres"],
            )

    def test_postgres_goal_migration_command(self):
        dsn = self.postgres_fixture()
        with patch.dict(os.environ, {"TASKS_POSTGRES_DSN": dsn}):
            replay_goal_migration_cli(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn), ["--postgres"])

    def test_postgres_post_cutover_legacy_goal_history(self):
        for interval in (False, True):
            with self.subTest(interval=interval):
                dsn = self.postgres_fixture()
                replay_post_cutover_legacy_goal_history(
                    self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn), interval=interval,
                )

    def test_postgres_signed_resource_queue(self):
        dsn = self.postgres_fixture()
        replay_resource_queue(self, self.board, lambda: self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_signed_weighted_resources(self):
        dsn = self.postgres_fixture()
        replay_weighted_resources(self, self.board, lambda: self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_weighted_upgrade_preserves_single_slot(self):
        dsn = self.postgres_fixture()
        replay_weighted_upgrade(self, self.board, lambda: self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_single_slot_operator_tick_and_ticket_writes_without_web_upgrade(self):
        dsn = self.postgres_fixture()
        replay_single_slot_operator_tick(
            self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn),
            lambda at, *options: self.postgres_operator_tick(dsn, at, *options),
        )

    def test_postgres_exact_checklist_wait(self):
        dsn = self.postgres_fixture()
        self.board.replay_exact_checklist_wait(self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_adopts_legacy_peer_wait_labels(self):
        dsn = self.postgres_fixture()
        self.board.replay_legacy_peer_wait_adoption(self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_named_peer_wait_cycle(self):
        admin = self.board.provider.people["Sam"]["sub"]
        self.board.replay_named_peer_wait_cycle(self.postgres_app(self.postgres_fixture(), project_admin_subject=admin))

    def test_postgres_enrolled_done_requires_current_independent_verdict(self):
        dsn = self.postgres_fixture()
        self.board.replay_enrolled_done(self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_reviewed_waits_require_current_exact_independent_verdict(self):
        dsn = self.postgres_fixture()
        self.board.replay_reviewed_waits(self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_configured_github_waits_require_new_verified_activity_on_the_exact_pull(self):
        dsn = self.postgres_fixture()
        self.board.replay_github_waits(lambda reader, configured: self.postgres_app(
            dsn, github_reader=reader, project_extensions=configured,
        ), open_board=lambda: Postgres(dsn))

    def test_sqlite_import_preserves_resource_claims_and_history(self):
        dsn = self.postgres_fixture()

        def make_app():
            self.board.provider = fixture.FixtureRaft()
            return self.board.app(portal_reader=True)

        replay_resource_claims(self, self.board, make_app, lambda: open_sqlite(self.board.database))
        imported = import_snapshot(self.board.database, dsn)
        self.assertEqual((imported["project_resources"], imported["project_resource_events"]), (3, 6))
        app = self.postgres_app(dsn)
        manager, _ = self.board.login(app, "Avery")
        project = {"project": "LAB"}
        resources = self.board.action(manager, "project-resources", query_string=project)
        self.assertIsNotNone(next(item for item in resources["items"] if item["key"] == "race")["claim"])
        history = self.board.action(manager, "resource-history", query_string={**project, "key": "bench"})["items"]
        self.assertEqual([row["action"] for row in history], ["release", "claim", "expire", "renew", "claim"])

    def test_postgres_source_identity_adoption(self):
        import watches
        from test_source_storage import graph, populate

        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn)
        owner, _ = self.board.login(app, "Avery")
        for title in ("First", "Second"):
            self.board.action(owner, "create-task", {"title": title, "step": "Read."})
        # Complete unrelated one-time upgrade receipts before comparing settings.
        self.postgres_app(dsn, schema_operation="upgrade")
        with closing(Postgres(dsn)) as db, write(db):
            populate(db)
            db.execute('ALTER SEQUENCE sources_id_seq RENAME TO "Source Generator"')

        def state():
            with closing(Postgres(dsn)) as db:
                seq = tuple(db.execute('SELECT last_value, is_called FROM "Source Generator"').fetchone())
                settings = [tuple(row) for row in db.execute("SELECT * FROM board_settings ORDER BY key")]
                revision = db.execute(f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}").fetchone()[0]
                return seq, graph(db), settings, revision

        def check(expected, *, refused):
            before = state()
            self.assertEqual(before[0], expected)
            for options in ({"schema_startup": "validate-only"}, {"schema_operation": "upgrade"},
                            {}, {"schema_operation": "check"}, {"schema_operation": "check-upgrade"}):
                with self.subTest(sequence=expected, options=options, refused=refused):
                    if refused:
                        with self.assertRaisesRegex(ValueError, "Unsafe sources.id sequence"):
                            self.postgres_app(dsn, **options)
                    else:
                        self.postgres_app(dsn, **options)
                    self.assertEqual(state(), before)

        check((1, False), refused=True)
        with closing(Postgres(dsn)) as db:
            db.execute("INSERT INTO sources VALUES (1,'jira','existing','demo',NULL)")
        check((1, False), refused=True)
        for last, called, refused in ((41, True, True), (42, False, True), (42, True, False),
                                      (50, False, False), (60, True, False)):
            with closing(Postgres(dsn)) as db:
                db.execute("SELECT setval(pg_get_serial_sequence('sources','id'), ?, ?)", (last, called))
            check((last, called), refused=refused)
            if not refused:
                with closing(Postgres(dsn)) as db, write(db):
                    self.assertEqual(watches.link_source(db, 1, "jira", f"new-{last}", "demo"), last + int(called))

        with closing(Postgres(dsn)) as db:
            db.execute('ALTER SEQUENCE "Source Generator" MAXVALUE 61')
        check((61, True), refused=True)

    def test_source_graph_import_and_sequence_rollback(self):
        from taskboard_server.migrations import source_storage
        from test_source_storage import graph, populate

        app = self.board.app(portal_reader=True)
        owner, _ = self.board.login(app, "Avery")
        for title in ("First", "Second"):
            self.board.action(owner, "create-task", {"title": title, "step": "Read."})
        with closing(sqlite3.connect(self.board.database)) as db, db:
            populate(db)
            before = graph(db)
        original = self.board.database.read_bytes()
        dsn = self.postgres_fixture()

        def interrupt(source, destination, table):
            count = copy_table(source, destination, table)
            if table == "task_sources":
                raise RuntimeError("after links")
            return count

        with patch("tasks_storage_import.copy_table", interrupt), self.assertRaisesRegex(RuntimeError, "after links"):
            import_snapshot(self.board.database, dsn)
        with closing(Postgres(dsn)) as db:
            self.assertFalse(db.has_table("sources"))
            self.assertIsNone(db.execute("SELECT to_regclass('sources_id_seq')").fetchone()[0])

        # On an already initialized empty destination setval survives rollback.
        tasks_service.prepare_postgres(dsn, None, None, snapshot_import=True)
        sequence = "SELECT last_value, is_called FROM sources_id_seq"
        with closing(Postgres(dsn)) as db:
            self.assertEqual(tuple(db.execute(sequence).fetchone()), (1, False))
        with patch("tasks_storage_import.migrate_goal_tickets", side_effect=RuntimeError("after resets")):
            with self.assertRaisesRegex(RuntimeError, "after resets"):
                import_snapshot(self.board.database, dsn)
        with closing(Postgres(dsn)) as db:
            self.assertFalse(any(graph(db).values()))
            self.assertEqual(tuple(db.execute(sequence).fetchone()), (42, True))

        # An empty graph with a sequence ahead after rollback is not lag.
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)
        with engine.connect() as connection:
            source_storage.require(connection)
            self.assertEqual(tuple(connection.exec_driver_sql(sequence).one()), (42, True))

        # Use a different empty destination for the successful transfer.
        dsn = self.postgres_fixture()
        counts = import_snapshot(self.board.database, dsn)
        self.assertEqual({name: counts[name] for name in before}, {k: len(v) for k, v in before.items()})
        self.assertTrue(self.board.database.read_bytes() == original)
        self.postgres_app(dsn, schema_startup="validate-only")
        with closing(Postgres(dsn)) as db:
            self.assertEqual(graph(db), before)
            self.assertEqual(tuple(db.execute(sequence).fetchone()), (42, True))
            row = db.execute("INSERT INTO sources (kind,source_key,target) VALUES ('jira','next','example') RETURNING id")
            self.assertEqual(row.fetchone()[0], 43)

    def test_reference_import_preserves_exclusions_and_rolls_back(self):
        app = self.board.app(portal_reader=True)
        author, _ = self.board.login(app, "Avery")
        self.board.action(author, "create-task", {"title": "Sample", "step": "Check."})
        for legacy in (True, False):
            snapshot = self.board.scratch / f"links-{legacy}.sqlite"
            with closing(sqlite3.connect(self.board.database)) as source, closing(sqlite3.connect(snapshot)) as db, db:
                source.backup(db)
                db.execute("INSERT INTO task_references VALUES (1,'https://example.test','Keep','raft')")
                db.execute("INSERT INTO task_link_exclusions VALUES (1,'future','retain')")
                if legacy:
                    db.execute("ALTER TABLE task_references DROP COLUMN icon")
            before = snapshot.read_bytes()
            dsn = self.postgres_fixture()

            def interrupt(source, destination, table):
                count = copy_table(source, destination, table)
                if table == "task_link_exclusions":
                    raise RuntimeError("after exclusions")
                return count

            with patch("tasks_storage_import.copy_table", interrupt), self.assertRaisesRegex(RuntimeError, "after exclusions"):
                import_snapshot(snapshot, dsn)
            with closing(Postgres(dsn)) as db:
                self.assertIsNone(db.execute("SELECT to_regclass('task_references')").fetchone()[0])
            self.assertEqual(import_snapshot(snapshot, dsn)["task_link_exclusions"], 1)
            self.assertTrue(snapshot.read_bytes() == before)
            self.postgres_app(dsn, schema_startup="validate-only")
            with closing(Postgres(dsn)) as db:
                self.assertEqual(tuple(db.execute("SELECT * FROM task_references").fetchone()),
                                 (1, "https://example.test", "Keep", None if legacy else "raft"))
                self.assertEqual(tuple(db.execute("SELECT * FROM task_link_exclusions").fetchone()), (1, "future", "retain"))

    def test_legacy_ticket_watch_import_preserves_both_cutoffs_and_rolls_back(self):
        app = self.board.app(portal_reader=True)
        author, _ = self.board.login(app, "Avery")
        self.board.action(author, "create-task", {"title": "Sample", "step": "Check."})
        snapshot = self.board.scratch / "legacy-watches.sqlite"
        with closing(sqlite3.connect(self.board.database)) as source, closing(sqlite3.connect(snapshot)) as db, db:
            source.backup(db)
            db.execute("ALTER TABLE task_watches DROP COLUMN summary_enabled")
            db.execute("INSERT INTO task_watches VALUES (1,'a',0,'summary_only',NULL),"
                       "(1,'b',4,'summary_and_inbox',0), (1,'c',2,'summary_and_inbox',9)")
        before = snapshot.read_bytes()
        dsn = self.postgres_fixture()

        def interrupt(source, destination, table):
            count = copy_table(source, destination, table)
            if table == "task_watches":
                raise RuntimeError("after watches")
            return count

        with patch("tasks_storage_import.copy_table", interrupt), self.assertRaisesRegex(RuntimeError, "after watches"):
            import_snapshot(snapshot, dsn)
        with closing(Postgres(dsn)) as db:
            self.assertIsNone(db.execute("SELECT to_regclass('task_watches')").fetchone()[0])
        self.assertEqual(import_snapshot(snapshot, dsn)["task_watches"], 3)
        self.assertTrue(snapshot.read_bytes() == before)
        self.postgres_app(dsn, schema_startup="validate-only")
        with closing(Postgres(dsn)) as db:
            rows = db.execute("SELECT * FROM task_watches ORDER BY watcher")
            self.assertEqual([tuple(row) for row in rows], [
                (1, "a", 0, "summary_only", None, 1), (1, "b", 4, "summary_and_inbox", 0, 1),
                (1, "c", 2, "summary_and_inbox", 9, 1)])

    def test_sqlite_import_preserves_scoped_watch_preferences_and_accepts_legacy_snapshots(self):
        source = self.board.app(portal_reader=True)
        avery, _ = self.board.login(source, "Avery")
        _, sam = self.board.login(source, "Sam")
        ticket = self.board.action(avery, "save-goal", {"kind": "standing", "summary": "Sample Goal"})["ticket"]
        with closing(open_sqlite(self.board.database)) as db, write(db):
            task = projects.resolve(db, ticket)
            watches.set_watch_mode(db, task, sam, watches.SUMMARY_ONLY)
            watches.set_watch_mode(db, task, sam, watches.INBOX_ONLY, scope="goal")
            ticket_row = tuple(db.execute("SELECT * FROM task_watches").fetchone())
            goal_row = tuple(db.execute("SELECT * FROM goal_watches").fetchone())

        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                snapshot = self.board.database.with_name(f"watch-snapshot-{legacy}.sqlite3")
                with closing(sqlite3.connect(self.board.database)) as current, closing(sqlite3.connect(snapshot)) as backup:
                    current.backup(backup)
                    if legacy:
                        backup.execute("DROP TABLE goal_watches")
                        backup.commit()
                dsn = self.postgres_fixture()
                copied = import_snapshot(snapshot, dsn)
                self.assertEqual(copied["task_watches"], 1)
                self.assertEqual(copied.get("goal_watches"), None if legacy else 1)
                with closing(Postgres(dsn)) as db:
                    self.assertEqual(tuple(db.execute("SELECT * FROM task_watches").fetchone()), ticket_row)
                    actual = db.execute("SELECT * FROM goal_watches").fetchone()
                    self.assertEqual(tuple(actual) if actual else None, None if legacy else goal_row)

    def test_sqlite_import_preserves_weighted_reservations_and_receipt(self):
        dsn = self.postgres_fixture()
        self.enterContext(patch("tasks_core.timestamp", return_value="2030-04-01T12:00:00Z"))
        app = self.board.app(portal_reader=True)
        manager, manager_id = self.board.login(app, "Avery")
        with closing(open_sqlite(self.board.database)) as db, write(db):
            projects.set_owner(db, "T", manager_id, True)
        scope = {"project": "T", "key": "budget"}
        self.board.action(manager, "define-resource", {
            **scope, "title": "Budget", "conditions": "Check scope.", "max_minutes": 5, "capacity": 6,
            "release_policy": "expiry_only",
        })
        payload = {**scope, "request_key": str(uuid4()), "minutes": 5, "units": 4, "checked_conditions": True}
        receipt = self.board.action(manager, "claim-resource", payload)
        listing = self.board.action(manager, "project-resources", query_string={"project": "T"})
        imported = import_snapshot(self.board.database, dsn)
        self.assertEqual((imported["project_resource_events"], imported["project_resource_reservations"]), (1, 1))
        manager, _ = self.board.login(self.postgres_app(dsn), "Avery")
        self.assertEqual(self.board.action(manager, "project-resources", query_string={"project": "T"}), listing)
        self.assertEqual(self.board.action(manager, "claim-resource", payload), receipt)

    def test_postgres_owned_ready_outbox(self):
        dsn = self.postgres_fixture()
        self.board.replay_owned_ready_outbox(self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_watched_fyi_acknowledgment(self):
        self.board.replay_watched_fyi(self.postgres_app(self.postgres_fixture()))

    def test_postboard_storage_requires_permanent_tables(self):
        from taskboard_server.migrations import postboard_storage

        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, project_admin_subject=fixture.FixtureRaft().people["Sam"]["sub"])
        data = replay_postboards(self, self.board, app)
        app = self.postgres_app(dsn)
        owner, _ = self.board.login(app, "Avery")
        path = f"/api/v1/projects/T/postboards/{data['owner']}/revisions"
        self.board.call(owner, path, method="POST", json={
            "content": "Fifth signed revision", "expected_revision_id": 1, "source_ticket_ids": [],
        })
        engine = postgres_engine(dsn)

        def snapshot():
            with engine.connect() as conn:
                return [conn.exec_driver_sql(query).all() for query in (
                    "SELECT * FROM dri_postboards ORDER BY project, dri",
                    "SELECT * FROM dri_postboard_revisions ORDER BY project, dri, revision_id",
                    f"SELECT version_num FROM {SCHEMA_REVISION_TABLE}",
                    "SELECT relname, relpersistence, relfilenode FROM pg_class "
                    "WHERE relnamespace = current_schema()::regnamespace "
                    "AND relname IN ('dri_postboards', 'dri_postboard_revisions') ORDER BY relname",
                )]

        modes = ({}, {"schema_operation": "check"}, {"schema_operation": "check-upgrade"},
                 {"schema_operation": "upgrade"})
        logged = snapshot()
        self.assertEqual([len(rows) for rows in logged], [3, 5, 1, 2])
        # PostgreSQL requires the referencing table to be unlogged first.
        for table in ("dri_postboard_revisions", "dri_postboards"):
            with engine.begin() as conn:
                conn.exec_driver_sql(f"ALTER TABLE {table} SET UNLOGGED")
            before = snapshot()
            self.assertEqual(before[:3], logged[:3])
            with engine.connect() as conn, self.subTest(table=table), self.assertRaisesRegex(ValueError, "dri_postboard"):
                postboard_storage.postgres_table(conn, table)
            for mode in modes:
                with self.subTest(table=table, mode=mode):
                    with self.assertRaisesRegex(ValueError, "dri_postboard"):
                        self.postgres_app(dsn, **mode)
                    self.assertEqual(snapshot(), before)

        with engine.begin() as conn:
            conn.exec_driver_sql("ALTER TABLE dri_postboards SET LOGGED")
            conn.exec_driver_sql("ALTER TABLE dri_postboard_revisions SET LOGGED")
        for mode in modes:
            self.postgres_app(dsn, **mode)
            self.assertEqual(snapshot()[:3], logged[:3])

    def test_postboard_snapshot_preserves_owners_and_history(self):
        app = self.board.app(portal_reader=True, project_admin_subject=self.board.provider.people["Sam"]["sub"])
        replay_postboards(self, self.board, app)
        path = self.board.database
        queries = ("SELECT * FROM dri_postboards ORDER BY project, dri",
                   "SELECT * FROM dri_postboard_revisions ORDER BY project, dri, revision_id")
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE dri_postboards SET autonomous_enabled=1 WHERE project='LAB'")
            before = [db.execute(query).fetchall() for query in queries]
        dsn = self.postgres_fixture()
        counts = import_snapshot(path, dsn)
        self.assertEqual((counts["dri_postboards"], counts["dri_postboard_revisions"]), (3, 4))
        self.postgres_app(dsn, schema_operation="check")
        with closing(Postgres(dsn)) as db:
            self.assertEqual([[tuple(row) for row in db.execute(query)] for query in queries], before)

    def test_postgres_signed_postboard_revisions(self):
        replay_postboards(self, self.board, self.postgres_app(
            self.postgres_fixture(), project_admin_subject=fixture.FixtureRaft().people["Sam"]["sub"],
        ))

    def test_postgres_signed_request_usage_preserves_the_work_ticket(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, api_usage=True)
        owner, _ = self.board.login(app, "Avery")
        self.board.action(owner, "create-task", {"title": "Keep the fictional ticket", "step": "Read it."})
        self.board.action(owner, "task", query_string={"id": "T-1", "work_ticket": "T-1, 1"})
        knowledge = self.board.action(owner, "create-knowledge", {
            "project": "T", "title": "Fictional Knowledge", "brief": "Example guidance.",
        })["id"]
        self.board.action(owner, "task", query_string={"id": "T-1", "work_ticket": knowledge})
        report = self.board.action(owner, "api-usage-report")
        counts = {(row["scope"], row.get("ticket")): row["calls"]
                  for row in report["items"] if row["category"] == "GET task"}
        self.assertEqual(counts, {("agent", None): 2, ("unattributed", None): 1, ("ticket", "T-1"): 1})
        disabled, _ = self.board.login(self.postgres_app(dsn), "Avery")
        query = {"id": "T-1", "work_ticket": "T-1"}
        self.assertEqual(self.board.action(disabled, "task", query_string=query)["task"]["key"], "T-1")

    def test_postgres_browser_push(self):
        dsn = self.postgres_fixture()
        self.board.replay_browser_push(lambda config: self.postgres_app(
            dsn, browser_push_config=config, project_admin_subject=self.board.provider.people["Sam"]["sub"],
        ))

    def test_postgres_unified_inbox(self):
        replay_unified_inbox(self, self.board, self.postgres_app(self.postgres_fixture()))

    def test_postgres_ask_priority(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, project_admin_subject=self.board.provider.people["Quinn"]["sub"])
        replay_ask_priority(self, self.board, app, lambda: Postgres(dsn))

    def test_postgres_browser_push_categories(self):
        dsn = self.postgres_fixture()
        replay_browser_push_categories(self, self.board, lambda config: self.postgres_app(
            dsn, browser_push_config=config, project_admin_subject=self.board.provider.people["Sam"]["sub"],
        ), lambda: Postgres(dsn))

    def test_postgres_reopened_priority_keeps_ready_age_and_state(self):
        from test_tasks import replay_ready_priority

        dsn = self.postgres_fixture()
        owner, _ = self.board.login(self.postgres_app(dsn), "Avery")
        for minute, title in enumerate(("Existing work", "First High", "Second High")):
            with patch("tasks_core.timestamp", return_value=f"2026-11-19T15:0{minute}:00Z"):
                self.board.action(owner, "create-task", {"title": title, "step": "Read."})
        owner, _ = self.board.login(self.postgres_app(dsn), "Avery")
        replay_ready_priority(self, self.board, owner, lambda: Postgres(dsn))

    def test_postgres_project_number_installed_after_seed_before_aliases(self):
        import tasks_projects
        from taskboard_server.migrations import project_numbers

        install = project_numbers.install

        def checked_install(db):
            self.assertEqual(db.execute("SELECT prefix FROM projects").fetchone()[0], "T")
            for name in ("task_project_number", "task_project_aliases"):
                self.assertIsNone(db.execute("SELECT to_regclass(?)", (name,)).fetchone()[0])
            install(db)

        for versioned in (False, True):
            with self.subTest(versioned=versioned), closing(Postgres(self.postgres_fixture())) as db:
                db.execute("CREATE TABLE tasks (id BIGINT PRIMARY KEY)")
                with patch.object(project_numbers, "install", side_effect=checked_install) as installer:
                    tasks_projects.ensure_schema(db, versioned=versioned)
                    installer.assert_called_once_with(db)
                self.assertTrue(db.has_table("task_project_aliases"))
                index = db.execute("SELECT pg_get_indexdef('task_project_number'::regclass)").fetchone()[0]
                self.assertIn("(project_prefix, project_number)", index)

    def test_postgres_watch_index_repair_checks_ownership_and_rolls_back(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)
        replay_watch_index_repair(self, lambda **options: self.postgres_app(dsn, **options), engine)

    def test_postgres_preference_audit_distinguishes_lost_choices_from_unrelated_history(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn)
        client, key = self.board.login(app, "Sam")
        with closing(Postgres(dsn)) as db:
            db.execute("DROP TABLE notification_preferences")
            db.execute("""INSERT INTO audit_events (scope, actor, operation, record_type, record_id, at)
                          VALUES ('private', ?, 'set-notification-preferences', 'notification_preferences',
                                  'other', '2026-01-01T00:00:00Z')""", (key,))
            app = self.postgres_app(dsn, creation_default_subject=self.board.provider.people["Sam"]["sub"])
            client, _ = self.board.login(app, "Sam")
            self.assertTrue(self.board.call(client, PREFERENCE).json["task_creations"])
            self.board.call(client, PREFERENCE, method="POST", json={"task_creations": False})
            self.assertEqual(db.execute("DELETE FROM notification_preferences WHERE task_creations=0").rowcount, 1)
            for loss in ("row", "table", "partial layout"):
                if loss == "table":
                    db.execute("DROP TABLE notification_preferences")
                if loss == "partial layout":
                    db.execute("CREATE TABLE notification_preferences (principal TEXT PRIMARY KEY)")
                for options in ({}, {"schema_startup": "validate-only"}, {"schema_operation": "upgrade"}):
                    with self.subTest(loss=loss, options=options), self.assertRaisesRegex(ValueError, "notification_preferences"):
                        self.postgres_app(dsn, **options)

    def test_postgres_missing_registry_or_history_cannot_be_reseeded(self):
        for table in ("projects", "task_steps", "ticket_rollouts"):
            with self.subTest(table=table):
                dsn = self.postgres_fixture()
                self.postgres_app(dsn, initial_project=("DEV", "Original"))
                with closing(Postgres(dsn)) as db:
                    if table == "projects":
                        db.execute("DELETE FROM projects")
                    else:
                        db.execute(f"DROP TABLE {table}")
                    message = "default project" if table == "projects" else table
                    for action in ("check", "upgrade"):
                        with self.assertRaisesRegex(ValueError, message):
                            self.postgres_app(dsn, initial_project=("DEV", "Replacement"), schema_operation=action)
                    if table == "projects":
                        self.assertIsNone(db.execute("SELECT 1 FROM projects").fetchone())
                    else:
                        self.assertFalse(db.has_table(table))

    def test_postgres_worker_and_checklist_upgrade_is_atomic(self):
        from sqlalchemy import inspect
        from taskboard_server.migrations import checklist, worker_runs
        from tasks_storage import postgres_ddl

        dsn = self.postgres_fixture()
        self.postgres_app(dsn)
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)
        with engine.begin() as db:
            db.exec_driver_sql("INSERT INTO tasks (id, title, dri, brief) VALUES (1, 'Keep', 'Avery', 'Check')")
            db.exec_driver_sql("""INSERT INTO worker_runs (task_id, worker, role, brief, effort, status, assigned_at)
                                  VALUES (1, 'Sam', 'review', 'Check', 'high', 'assigned', '2026-01-01')""")
            db.exec_driver_sql("""INSERT INTO peer_asks (task_id, source_task_id, requester, recipient, review_run_id)
                                  VALUES (1, 1, 'Avery', 'Sam', 1)""")
            for field in worker_runs.METADATA:
                db.exec_driver_sql(f"ALTER TABLE worker_runs DROP COLUMN {field.split()[0]}")
            db.exec_driver_sql("DROP TABLE task_steps")
            db.exec_driver_sql(postgres_ddl(checklist.definition(checklist.NINE)))
            db.exec_driver_sql("INSERT INTO task_steps(task_id, position, label, checked) VALUES (1, 1, 'Keep', 1)")

        with self.assertRaisesRegex(ValueError, "Legacy task_steps"):
            self.postgres_app(dsn, schema_operation="check")
        install = worker_runs.install

        def interrupt(connection, width):
            install(connection, width)
            raise RuntimeError("interrupted worker upgrade")

        with patch.object(worker_runs, "install", interrupt), self.assertRaisesRegex(RuntimeError, "interrupted worker"):
            self.postgres_app(dsn, schema_operation="upgrade")
        self.assertEqual(len(inspect(engine).get_columns("task_steps")), 9)
        self.assertEqual(len(inspect(engine).get_columns("worker_runs")), len(worker_runs.LEGACY))
        self.postgres_app(dsn, schema_operation="upgrade")
        self.postgres_app(dsn, schema_startup="validate-only")
        with engine.begin() as db:
            self.assertEqual(db.exec_driver_sql("SELECT review_run_id FROM peer_asks").all(), [(1,)])
            self.assertEqual(db.exec_driver_sql("SELECT id, model FROM worker_runs").all(), [(1, None)])
            self.assertEqual(db.exec_driver_sql("SELECT label, checked, outcome FROM task_steps").all(), [("Keep", 1, None)])
            db.exec_driver_sql("ALTER TABLE worker_runs DROP COLUMN model")
        with self.assertRaisesRegex(ValueError, "incompatible worker_runs"):
            self.postgres_app(dsn, schema_operation="upgrade")

    def test_postgres_losing_one_job_session_blocks_the_group(self):
        from contextlib import ExitStack
        from threading import Event
        import tasks_storage
        from taskboard_server.scheduled_work import JobTerm, ownership

        dsn = self.postgres_fixture()
        self.postgres_app(dsn)
        ledger = tasks_storage.ScheduleBoard(self.board.scratch / "plan", dsn)
        runtime = self.enterContext(closing(tasks_storage.worker_runtime(ledger)))
        jobs = ("schedule", "delivery", "stats")
        for lost in jobs:
            with self.subTest(lost=lost), ExitStack() as locks:
                sessions = {job: locks.enter_context(ExitStack()) for job in jobs}
                checks = [sessions[job].enter_context(ownership(ledger, job)) for job in jobs]
                term = JobTerm(Event(), checks, runtime)
                with term.connection() as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 0)
                sessions[lost].close()
                with ownership(ledger, lost), self.assertRaises(tasks_storage.PostgresUnavailable), term.connection():
                    self.fail("lost job session allowed a pooled write")
                self.assertTrue(term.lost)
                with runtime.connection() as db:
                    self.assertEqual(db.execute("SELECT 1").fetchone()[0], 1)

    def test_postgres_worker_returns_clean_leases_and_drains_on_close(self):
        from tasks_storage import ScheduleBoard, worker_runtime

        dsn = self.postgres_fixture()
        self.postgres_app(dsn)
        ledger = ScheduleBoard(self.board.scratch / "plan", dsn)
        runtime = self.enterContext(closing(worker_runtime(ledger)))
        runtime.pool.resize(1, 1)

        def settings(db):
            return tuple(db.execute(f"SHOW {name}").fetchone()[0] for name in ("lock_timeout", "statement_timeout"))

        with runtime.connection() as db:
            original = settings(db)
            connection = db.connection
            db.execute("SET lock_timeout = '17s'")
            db.execute("SET statement_timeout = '19s'")
            db.execute("BEGIN")
            db.execute("INSERT INTO tasks (id, title, dri, brief) VALUES (1, 'Discard', 'Avery', 'Test')")
        with runtime.connection() as db:
            self.assertIs(db.connection, connection)
            self.assertEqual(settings(db), original)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 0)
            runtime.close()
            self.assertFalse(connection.closed)
        self.assertTrue(connection.closed)

    def test_postgres_rollback_accepts_only_the_known_additive_schema(self):
        dsn = self.postgres_fixture()
        engine = create_engine(dsn.replace("postgresql://", "postgresql+psycopg://", 1), poolclass=NullPool)
        self.addCleanup(engine.dispose)
        replay_additive_rollback(self, self.board, lambda: self.postgres_app(dsn), engine)

    def test_postgres_current_events_index_is_installed_and_verified_by_migration(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)

        def restart(**options):
            return self.postgres_app(dsn, **options)

        replay_events_index_migration(self, self.board, restart, engine)

    def test_postgres_installs_or_adopts_the_exact_events_action_index(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)

        def restart(**options):
            return self.postgres_app(dsn, **options)

        replay_events_action_migration(self, self.board, restart, engine)

    def test_postgres_installs_or_adopts_the_ticket_history_index(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)

        def restart(**options):
            return self.postgres_app(dsn, **options)

        replay_events_task_migration(self, self.board, restart, engine)

    def test_postgres_installs_or_adopts_report_indexes(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)

        def restart(**options):
            return self.postgres_app(dsn, **options)

        replay_report_index_migration(self, self.board, restart, engine)

    def test_postgres_settings_bootstrap(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)

        def prepare(server="fixture", **options):
            tasks_service.prepare_postgres(dsn, None, server, initial_project=("Z", "Sample"), **options)

        replay_settings_bootstrap(self, engine, prepare)

    def test_postgres_task_tags(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)
        replay_task_tags(self, self.board, lambda **options: self.postgres_app(dsn, **options), engine)

    def test_postgres_project_maintenance(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)
        replay_project_maintenance(self, lambda **options: self.postgres_app(dsn, **options), engine)

    def test_postgres_milestones(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)
        replay_milestones(self, self.board, lambda **options: self.postgres_app(dsn, **options), engine)

    def test_postgres_ask_rechecks(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)
        replay_ask_rechecks(self, self.board, lambda **options: self.postgres_app(dsn, **options), engine)

    def test_postgres_decision_reminders(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)
        replay_decision_reminders(self, self.board, lambda **options: self.postgres_app(dsn, **options), engine)

    def test_postgres_retirements(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)
        replay_retirements(self, self.board, lambda **options: self.postgres_app(dsn, **options), engine)

    def test_postgres_merge_queue_index(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)
        replay_merge_queue_index(self, self.board, lambda **options: self.postgres_app(dsn, **options), engine)

    def test_postgres_stamped_intake_errors(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)
        replay_stamped_intake_errors(self, lambda **options: self.postgres_app(dsn, **options), engine)

    def test_postgres_release_watch_migration(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)
        replay_release_watch_migration(self, self.board, lambda **options: self.postgres_app(dsn, **options), engine)

    def test_postgres_preserves_wait_links(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)

        def restart(**options):
            return self.postgres_app(dsn, **options)

        replay_wait_link_compatibility(self, self.board, restart, engine)

    def test_postgres_upgrades_attention_requests(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)

        def restart(**options):
            return self.postgres_app(dsn, **options)

        replay_attention_migration(self, self.board, restart, engine)

    def test_postgres_installs_or_adopts_tasknote_snapshots(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)

        def restart(**options):
            return self.postgres_app(dsn, **options)

        replay_snapshot_migration(self, self.board, restart, engine)

        unrelated = postgres_engine(self.postgres_fixture())
        self.addCleanup(unrelated.dispose)
        with unrelated.connect() as connection:
            other = connection.exec_driver_sql("SELECT current_schema()").scalar_one()
        with engine.begin() as connection:
            connection.exec_driver_sql(f"CREATE TABLE {other}.tasks (id BIGINT PRIMARY KEY)")
            connection.exec_driver_sql("DROP TABLE tasknote_snapshots")
            connection.exec_driver_sql(
                f"CREATE TABLE tasknote_snapshots (task_id BIGINT PRIMARY KEY REFERENCES {other}.tasks(id), "
                "digest TEXT NOT NULL)"
            )
        with self.assertRaisesRegex(ValueError, "0017 requires"):
            with migration(engine, apply=True, prepare=lambda _: self.fail("prepared a foreign ledger")):
                self.fail("accepted a foreign task reference")
        for policy in ("auto", "validate-only"):
            with self.assertRaisesRegex(ValueError, "0017 requires"):
                restart(schema_startup=policy)

    def test_postgres_installs_or_adopts_core_indexes(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)

        def restart(**options):
            return self.postgres_app(dsn, **options)

        replay_core_index_migration(self, self.board, restart, engine)

    def test_postgres_installs_or_adopts_goal_evidence_indexes(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)

        def restart(**options):
            return self.postgres_app(dsn, **options)

        replay_goal_evidence_migration(self, self.board, restart, engine)

    def test_postgres_installs_or_adopts_worker_start_index(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)

        def restart(**options):
            return self.postgres_app(dsn, **options)

        replay_worker_start_migration(self, self.board, restart, engine)

    def test_postgres_installs_or_adopts_the_backfill_index(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)

        def restart(**options):
            return self.postgres_app(dsn, **options)

        replay_backfill_migration(self, self.board, restart, engine)

    def test_postgres_installs_the_review_recipient_index(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)

        def restart(**options):
            return self.postgres_app(dsn, **options)

        replay_review_recipient_migration(self, self.board, restart, engine)

    def test_postgres_preserves_the_relationship_successor(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)

        def restart(**options):
            return self.postgres_app(dsn, **options)

        replay_relationship_successor(self, restart, engine)

    def test_postgres_installs_or_adopts_the_exact_tasks_dri_index(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)

        def restart(**options):
            return self.postgres_app(dsn, **options)

        replay_tasks_dri_migration(self, self.board, restart, engine)

    def test_postgres_extension_revision_chain_preserves_core_and_rolls_back_failure(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)
        replay_extension_migration(self, self.board, lambda: self.postgres_app(dsn), engine)

    def test_postgres_audit_installed_once_before_principal_order(self):
        from taskboard_server.migrations import audit_storage

        dsn = self.postgres_fixture()
        install = audit_storage.install

        def check_install(db):
            self.assertEqual(db.execute("SELECT schema_version FROM taskboard_writer WHERE id = 1").fetchone()[0], 0)
            self.assertTrue(db.has_table("board_principals"))
            self.assertNotIn("principal_order", db.columns("board_principals"))
            self.assertFalse(db.has_table("audit_events"))
            install(db)
            self.assertTrue(db.has_table("audit_events"))

        with patch.object(audit_storage, "install", side_effect=check_install) as installer:
            # No bindings means no earlier audit.record call can create the table.
            tasks_service.prepare_postgres(dsn, None, None)
            installer.assert_called_once()
            tasks_service.prepare_postgres(dsn, None, None)
            installer.assert_called_once()

    def test_postgres_principal_order_installed_once_before_writer_promotion(self):
        from taskboard_server.migrations import principal_order

        dsn = self.postgres_fixture()
        install = principal_order.install

        def check_install(db):
            self.assertTrue(db.has_table("audit_events"))
            self.assertEqual(db.execute("SELECT schema_version FROM taskboard_writer WHERE id = 1").fetchone()[0], 0)
            install(db)

        with patch.object(principal_order, "install", side_effect=check_install) as installer:
            self.postgres_app(dsn)
            installer.assert_called_once()
            self.postgres_app(dsn)
            installer.assert_called_once()

    def test_postgres_principal_order_requires_importable_identity_and_full_key(self):
        self.board.login(self.board.app(portal_reader=True), "Avery")
        source = self.board.database
        for damage, restore in (
            (["ALTER TABLE board_principals ALTER COLUMN principal_order SET GENERATED ALWAYS"],
             "ALTER TABLE board_principals ALTER COLUMN principal_order SET GENERATED BY DEFAULT"),
            (["DROP INDEX board_principal_order",
              "CREATE UNIQUE INDEX partial_order ON board_principals (principal_order) WHERE principal_order > 100"],
             "ALTER TABLE board_principals ADD CONSTRAINT other_order UNIQUE (principal_order)"),
        ):
            with self.subTest(damage=damage):
                dsn = self.postgres_fixture()
                tasks_service.prepare_postgres(dsn, None, None)
                with closing(Postgres(dsn)) as db:
                    for statement in damage:
                        db.execute(statement)
                engine = postgres_engine(dsn)
                self.addCleanup(engine.dispose)
                with self.assertRaisesRegex(ValueError, "principal_order"):
                    migrate(engine)
                with self.assertRaisesRegex(ValueError, "principal_order"):
                    self.postgres_app(dsn, schema_startup="validate-only")
                with patch.object(tasks_service, "prepare_postgres_ledger") as prepare:
                    with self.assertRaisesRegex(ValueError, "principal_order"):
                        self.postgres_app(dsn)
                    prepare.assert_not_called()
                with patch("tasks_storage_import.copy_snapshot") as copy:
                    with self.assertRaisesRegex(ValueError, "principal_order"):
                        import_snapshot(source, dsn)
                    copy.assert_not_called()
                with closing(Postgres(dsn)) as db:
                    db.execute(restore)
                self.assertEqual(import_snapshot(source, dsn)["board_principals"], 1)

    def test_postgres_versioned_profiles_rollback_and_signed_readback(self):
        dsn = self.postgres_fixture()
        engine = create_engine(dsn.replace("postgresql://", "postgresql+psycopg://", 1), poolclass=NullPool)
        self.addCleanup(engine.dispose)

        def restart():
            return self.postgres_app(dsn)

        replay_versioned_profiles(self, self.board, restart(), restart, engine)

    def test_postgres_validate_only_startup_requires_explicit_preparation(self):
        dsn = self.postgres_fixture()
        engine = postgres_engine(dsn)
        self.addCleanup(engine.dispose)

        def restart(*, dsn=dsn, **options):
            return self.postgres_app(dsn, team_dri_project="T", **options)

        replay_validate_only_startup(self, self.board, restart, engine, postgres_dsn=dsn)

    def test_postgres_versioned_profiles_reject_wrong_column_type_without_changes(self):
        dsn = self.postgres_fixture()
        self.postgres_app(dsn)
        engine = create_engine(dsn.replace("postgresql://", "postgresql+psycopg://", 1), poolclass=NullPool)
        self.addCleanup(engine.dispose)
        reject_incompatible_profile_definition(self, engine, "INTEGER")

    def test_postgres_versioned_profiles_reject_generated_column_without_changes(self):
        dsn = self.postgres_fixture()
        self.postgres_app(dsn)
        engine = create_engine(dsn.replace("postgresql://", "postgresql+psycopg://", 1), poolclass=NullPool)
        self.addCleanup(engine.dispose)
        reject_incompatible_profile_definition(self, engine, "TEXT GENERATED ALWAYS AS ('Fictional role') STORED")

    def test_postgres_adopts_profiles_from_before_short_roles(self):
        dsn = self.postgres_fixture()
        owner, owner_id = self.board.login(self.postgres_app(dsn), "Avery")
        action = self.board.action
        action(owner, "set-profile", {"role": "Fictional release tester"})
        action(owner, "create-task", {"title": "Verify the original ticket", "step": "Read the saved work."})
        with closing(Postgres(dsn)) as db:
            self.assertEqual(db.execute("SELECT schema_version FROM taskboard_writer WHERE id = 1").fetchone()[0], 1)
            db.execute(f"DROP TABLE {SCHEMA_REVISION_TABLE}")
            db.execute("DROP TABLE watched_fyi_receipts")
            db.execute("DROP TABLE watched_fyi_preferences")
            db.execute("DROP TABLE agent_api_usage")
            db.execute("DROP TABLE recurring_review_runs")
            db.execute("DROP TABLE recurring_review_tickets")
            db.execute("ALTER TABLE board_principals DROP COLUMN short_role")

        owner, signed_id = self.board.login(self.postgres_app(dsn), "Avery")
        self.assertEqual(signed_id, owner_id)
        profile = self.board.call(owner, "/api/v1/session").json["actor"]
        task = action(owner, "task", query_string={"id": "T-1"})["task"]
        self.assertEqual((profile["name"], profile["role"]), ("Avery", "Fictional release tester"))
        self.assertEqual((task["title"], task["dri"]), ("Verify the original ticket", owner_id))

    def test_assignee_watch_snapshot_preserves_pairs_or_adopts_empty(self):
        self.board.app(portal_reader=True)
        pairs = [("a", "x"), ("a", "y"), ("b", "x")]
        snapshot = self.board.scratch / "people.sqlite"
        with closing(sqlite3.connect(self.board.database)) as source, closing(sqlite3.connect(snapshot)) as db, db:
            source.backup(db)
            db.executemany("INSERT INTO assignee_watches VALUES (?, ?)", pairs)
        dsn = self.postgres_fixture()
        before = snapshot.read_bytes()
        with patch("tasks_storage_import.copy_table") as copy:
            def interrupt(source, destination, table):
                count = copy_table(source, destination, table)
                if table == "assignee_watches":
                    raise RuntimeError("after pairs")
                return count

            copy.side_effect = interrupt
            with self.assertRaisesRegex(RuntimeError, "after pairs"):
                import_snapshot(snapshot, dsn)
        with closing(Postgres(dsn)) as db:
            self.assertIsNone(db.execute("SELECT to_regclass('assignee_watches')").fetchone()[0])
        self.assertEqual(import_snapshot(snapshot, dsn)["assignee_watches"], 3)
        self.assertTrue(snapshot.read_bytes() == before)
        with closing(Postgres(dsn)) as db:
            rows = db.execute("SELECT * FROM assignee_watches ORDER BY watcher, owner")
            self.assertEqual([tuple(row) for row in rows], pairs)
        with closing(sqlite3.connect(snapshot)) as db, db:
            db.execute("DROP TABLE assignee_watches")
        dsn = self.postgres_fixture()
        before = snapshot.read_bytes()
        with self.assertLogs("taskboard_server.migrations.assignee_watches", level="WARNING"):
            self.assertNotIn("assignee_watches", import_snapshot(snapshot, dsn))
        self.assertTrue(snapshot.read_bytes() == before)
        with closing(Postgres(dsn)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM assignee_watches").fetchone()[0], 0)

    def test_postgres_watching_upgrades_a_ledger_with_existing_ticket_watches(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn)
        owner, owner_id = self.board.login(app, "Avery")
        viewer, _ = self.board.login(app, "Sam")
        self.board.action(owner, "create-task", {"title": "Check a fixture", "step": "Review."})
        self.board.action(owner, "advance-task", {"id": "T-1", "transition": "start", "note": "Review."})
        watch_ticket = "/api/v1/tasks/T-1/watch"
        self.board.call(viewer, watch_ticket, method="POST", headers=ORIGIN, json={"watch": True})
        with closing(Postgres(dsn)) as db:
            self.assertEqual(db.execute("SELECT schema_version FROM taskboard_writer WHERE id = 1").fetchone()[0], 1)
            db.execute("DROP TABLE assignee_watches")

        upgraded = self.postgres_app(dsn)
        viewer, _ = self.board.login(upgraded, "Sam")
        other, _ = self.board.login(upgraded, "Quinn")
        route = "/api/v1/reports?view=watching&scope=all"
        ticket_only, = self.board.call(viewer, route).json["items"]
        self.assertFalse(ticket_only["watching_person"])
        self.assertEqual(ticket_only["watched_tickets"]["items"][0]["key"], "T-1")
        self.board.call(viewer, "/api/v1/assignee/watch", method="POST", headers=ORIGIN,
                        query_string={"owner": owner_id}, json={"watch": True})
        combined, = self.board.call(viewer, route).json["items"]
        self.assertTrue(combined["watching_person"])
        self.assertEqual(combined["tasks"], [])
        self.assertEqual(combined["watched_tickets"]["items"][0]["key"], "T-1")
        self.assertEqual(self.board.call(other, route).json["items"], [])

    def test_postgres_attention_retry_keeps_the_original_request(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn)
        owner, _ = self.board.login(app, "Avery")
        recipient, recipient_id = self.board.login(app, "Sam")
        action = self.board.action
        action(owner, "create-task", {"title": "Review the totals", "step": "Check the result."})
        before = {"id": "T-1", "reason": "Check the header.", "recipient": recipient_id, "intent": "fyi"}
        legacy = action(owner, "raise-attention", before)
        with closing(Postgres(dsn)) as db:
            self.assertEqual(db.execute("SELECT schema_version FROM taskboard_writer WHERE id = 1").fetchone()[0], 1)
            db.execute("UPDATE taskboard_schema_revision SET version_num = '0017_tasknote_snapshots'")
            db.execute("ALTER TABLE attention_requests DROP COLUMN request_key")
            db.execute("ALTER TABLE attention_requests DROP COLUMN intent")
            db.execute("ALTER TABLE attention_requests DROP COLUMN question")

        upgraded = self.postgres_app(dsn)
        owner, _ = self.board.login(upgraded, "Avery")
        recipient, recipient_id = self.board.login(upgraded, "Sam")
        inbox = "/api/v1/notifications/requests"
        self.assertEqual([row["id"] for row in self.board.call(recipient, inbox).json["items"]], [legacy["id"]])
        fields = {"id": "T-1", "reason": "Check the totals.", "recipient": recipient_id,
                  "request_key": "sample", "intent": "fyi"}
        first = action(owner, "raise-attention", fields)
        self.assertEqual(action(owner, "raise-attention", fields), first)
        action(owner, "raise-attention", {**fields, "reason": "Different request."}, status=409)
        self.assertEqual([(row["id"], row["intent"]) for row in self.board.call(recipient, inbox).json["items"]],
                         [(first["id"], "fyi"), (legacy["id"], "ask")])
        self.board.call(recipient, f"{inbox}/{first['id']}/handled", method="POST", headers=ORIGIN)
        self.assertEqual(action(owner, "raise-attention", fields), first)
        self.assertEqual([row["id"] for row in self.board.call(recipient, inbox).json["items"]], [legacy["id"]])
        self.board.call(recipient, f"{inbox}/{legacy['id']}/handled", method="POST", headers=ORIGIN, status=409)
        self.board.call(recipient, f"{inbox}/{legacy['id']}/answer", method="POST", headers=ORIGIN,
                        json={"answer": "The legacy header is readable."})
        ask = {**fields, "intent": "ask", "request_key": "question", "options": '["CSV", "JSON"]'}
        offered = action(owner, "raise-attention", ask)
        self.assertEqual(action(owner, "raise-attention", ask), offered)
        self.assertEqual(self.board.call(recipient, inbox).json["items"][0]["choices"], ["CSV", "JSON"])
        route = f"{inbox}/{offered['id']}/answer"
        answer = {"other": True, "answer": "Both formats are needed."}
        receipt = self.board.call(recipient, route, method="POST", headers=ORIGIN, json=answer).json
        self.assertEqual((receipt["answer_choice"], receipt["answer"]), ("Other", answer["answer"]))
        self.assertEqual(self.board.call(recipient, route, method="POST", headers=ORIGIN, json=answer).json, receipt)

    def test_postgres_project_move(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, project_admin_subject=fixture.FixtureRaft().people["Sam"]["sub"])
        replay_move(self, self.board, app, lambda: closing(Postgres(dsn)))

    def test_postgres_knowledge_sweeps(self):
        dsn = self.postgres_fixture()
        replay_knowledge_sweeps(self, self.board, self.postgres_app(dsn), lambda: closing(Postgres(dsn)))

    def test_postgres_exact_knowledge_stage_reconcile(self):
        dsn = self.postgres_fixture()
        replay_exact_knowledge_stage_reconcile(self, self.board, self.postgres_app(dsn),
                                               lambda: closing(Postgres(dsn)))

    def test_postgres_knowledge_stage_acknowledgment(self):
        dsn = self.postgres_fixture()
        replay_knowledge_stage_acknowledgment(self, self.board, self.postgres_app(dsn),
                                             lambda: closing(Postgres(dsn)))

    def test_postgres_knowledge_directory_filters(self):
        dsn = self.postgres_fixture()
        replay_knowledge_directory_filters(self, self.board, self.postgres_app(dsn), lambda: closing(Postgres(dsn)))

    def test_postgres_knowledge_archive(self):
        dsn = self.postgres_fixture()
        replay_knowledge_archive(self, self.board, self.postgres_app(dsn), lambda: closing(Postgres(dsn)))

    def test_postgres_snapshot_preserves_knowledge_archive(self):
        app = self.board.app(portal_reader=True)
        manager, manager_id = self.board.login(app, "Avery")
        with closing(open_sqlite(self.board.database)) as connection, write(connection):
            projects.register(connection, "OPS", "Operations", manager_id)
        entry = self.board.action(manager, "create-knowledge", {
            "project": "OPS", "title": "Prior Knowledge", "brief": "Keep the historical fixture.",
        })["id"]
        request = {"id": entry, "archived": True, "expected_revision": 0}
        archived = self.board.action(manager, "knowledge-archive", request)
        snapshot = self.board.database.with_name("archive-snapshot.sqlite3")
        with closing(sqlite3.connect(self.board.database)) as source, closing(sqlite3.connect(snapshot)) as backup:
            source.backup(backup)

        dsn = self.postgres_fixture()
        self.assertEqual(import_snapshot(snapshot, dsn)["knowledge_archive_state"], 1)
        imported, _ = self.board.login(self.postgres_app(dsn), "Avery")
        item = self.board.call(imported, "/api/v1/knowledge", query_string={"entry": entry}).json["items"][0]
        self.assertEqual((item["archived"], item["archive_revision"]), (True, archived["archive_revision"]))
        self.assertEqual(self.board.action(imported, "knowledge-archive", request), archived)

    def test_postgres_recurring_knowledge_stage(self):
        dsn = self.postgres_fixture()
        replay_recurring_knowledge_stage(self, self.board, self.postgres_app(dsn), lambda: closing(Postgres(dsn)))

    def test_postgres_goal_knowledge_stage(self):
        dsn = self.postgres_fixture()
        replay_goal_knowledge_stage(self, self.board, self.postgres_app(dsn), lambda: closing(Postgres(dsn)))

    def test_postgres_typed_goal_knowledge_stage(self):
        dsn = self.postgres_fixture()
        replay_typed_goal_knowledge_stage(self, self.board, self.postgres_app(dsn), lambda: closing(Postgres(dsn)))

    def test_postgres_signed_project_tick(self):
        dsn = self.postgres_fixture()
        replay_project_tick(self, self.board, self.postgres_app(dsn), lambda: closing(Postgres(dsn)))

    def test_postgres_signed_ticket_recurrence(self):
        dsn = self.postgres_fixture()
        replay_ticket_recurrence(self, self.board, self.postgres_app(dsn), lambda: closing(Postgres(dsn)))

    def test_postgres_signed_ticket_recurrence_reversal(self):
        dsn = self.postgres_fixture()
        replay_ticket_recurrence_reversal(self, self.board, self.postgres_app(dsn), lambda: closing(Postgres(dsn)))

    def test_postgres_review_start_window(self):
        dsn = self.postgres_fixture()
        replay_review_start_window(self, self.board, self.postgres_app(dsn), lambda: closing(Postgres(dsn)))

    def test_postgres_team_schedule_visibility(self):
        dsn = self.postgres_fixture()
        replay_team_schedules(self, self.board, self.postgres_app(dsn), lambda: closing(Postgres(dsn)))

    def test_postgres_upgrade_reuses_ticket_and_preserves_review_history(self):
        dsn = self.postgres_fixture()
        engine = create_engine(dsn.replace("postgresql://", "postgresql+psycopg://", 1), poolclass=NullPool)
        self.addCleanup(engine.dispose)
        replay_reusable_upgrade(self, self.board, lambda: self.postgres_app(dsn), lambda: closing(Postgres(dsn)), engine)

    def test_postgres_github_webhook(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, project_extensions=webhook_fixture.CONFIGURATION,
                               github_webhook_secrets=webhook_fixture.SECRETS)
        webhook_fixture.replay_github_webhook(self, self.board, app, lambda: closing(Postgres(dsn)))

    def test_postgres_wake_plan_receipts(self):
        dsn = self.postgres_fixture()
        replay_wake_plan_receipts(self, self.board, self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_postgres_provider_collection(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, project_extensions=provider_collection_fixture.CONFIGURATION)
        provider_collection_fixture.replay_collection(self, self.board, app, lambda: closing(Postgres(dsn)))

    def test_postgres_provider_collection_budget(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, project_extensions=provider_collection_fixture.CONFIGURATION)
        provider_collection_fixture.replay_budget(self, self.board, app, lambda: closing(Postgres(dsn)))

    def test_provider_collection_survives_sqlite_import(self):
        configured = provider_collection_fixture.CONFIGURATION
        app = self.board.app(portal_reader=True, project_extensions=configured)
        provider_collection_fixture.replay_budget(
            self, self.board, app, lambda: closing(open_sqlite(self.board.database)),
        )
        snapshot = self.board.database.with_name("provider-collection-snapshot.sqlite3")
        with closing(sqlite3.connect(self.board.database)) as source, closing(sqlite3.connect(snapshot)) as backup:
            source.backup(backup)
        dsn = self.postgres_fixture()
        copied = import_snapshot(snapshot, dsn)
        self.assertEqual(copied["provider_collection_cursors"], 1)
        self.assertEqual(copied["provider_collection_attempts"], 4)

    def test_postgres_extension_health(self):
        dsn = self.postgres_fixture()
        stamp_reader = Mock()
        app = self.postgres_app(dsn, project_extensions=extension_health_fixture.CONFIGURATION,
                                stamp_reader=stamp_reader)
        extension_health_fixture.replay_health(self, self.board, app, lambda: closing(Postgres(dsn)), stamp_reader)

    def test_postgres_external_extension_health(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, external_agent_pilot=True,
                                project_admin_subject=self.board.provider.people["Sam"]["sub"])
        extension_health_fixture.replay_external_health(self, self.board, app, lambda: closing(Postgres(dsn)))

    def test_postgres_signed_watcher_config(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, project_extensions=watcher_config_fixture.BUNDLED, external_agent_pilot=True,
                                project_admin_subject=self.board.provider.people["Sam"]["sub"])
        watcher_config_fixture.replay_enrolled_watcher(self, self.board, app, lambda: closing(Postgres(dsn)))

    def test_postgres_board_watcher_config(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, external_agent_pilot=True,
                                project_admin_subject=self.board.provider.people["Sam"]["sub"])
        watcher_config_fixture.replay_board_watcher(self, self.board, app, lambda: closing(Postgres(dsn)))

    def test_postgres_bundled_watcher_config_revision(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, project_extensions=watcher_config_fixture.BUNDLED)
        watcher_config_fixture.replay_bundled_revision(self, self.board, app, lambda: closing(Postgres(dsn)))

    def test_postgres_upgrades_previous_extension_health_for_watcher_config(self):
        dsn = self.postgres_fixture()
        watcher_config_fixture.replay_health_upgrade(
            self, self.board, lambda: self.postgres_app(dsn), lambda: closing(Postgres(dsn)),
        )

    def test_postgres_inherited_watcher_config_restart(self):
        dsn = self.postgres_fixture()
        watcher_config_fixture.replay_inherited_config_restart(
            self, self.board, lambda config: self.postgres_app(dsn, project_extensions=config),
            lambda: closing(Postgres(dsn)),
        )

    def test_postgres_partial_github_refresh_health(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, project_extensions=extension_health_fixture.PARTIAL_CONFIGURATION)
        extension_health_fixture.replay_partial_fetch(self, self.board, app, lambda: closing(Postgres(dsn)))

    def test_postgres_manual_github_refresh_health(self):
        dsn = self.postgres_fixture()
        reader, reads = extension_health_fixture.manual_reader()
        app = self.postgres_app(dsn, project_extensions=extension_health_fixture.MANUAL_CONFIGURATION)
        extension_health_fixture.replay_manual_fetch(
            self, self.board, app, lambda: closing(Postgres(dsn)), reads, storage_reader=reader,
        )

    def test_postgres_deployment_health(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, project_extensions=extension_health_fixture.DEPLOYMENT_CONFIGURATION)
        extension_health_fixture.replay_deployment_health(self, self.board, app, lambda: closing(Postgres(dsn)))

    def test_extension_health_survives_sqlite_import(self):
        configured = extension_health_fixture.CONFIGURATION
        stamp_reader = Mock()
        app = self.board.app(portal_reader=True, project_extensions=configured, stamp_reader=stamp_reader)
        extension_health_fixture.replay_health(
            self, self.board, app, lambda: closing(open_sqlite(self.board.database)), stamp_reader,
        )
        snapshot = self.board.database.with_name("extension-health-snapshot.sqlite3")
        with closing(sqlite3.connect(self.board.database)) as source, closing(sqlite3.connect(snapshot)) as backup:
            source.backup(backup)
        dsn = self.postgres_fixture()
        self.assertEqual(import_snapshot(snapshot, dsn)["extension_health"], 3)
        imported = self.postgres_app(dsn, project_extensions=configured)
        manager, _ = self.board.login(imported, "Avery")
        with patch("tasks_core.timestamp", return_value="2030-04-01T18:20:00Z"):
            health = self.board.call(manager, "/api/v1/projects/T/extension-health").json
        self.assertEqual([(row["extension_id"], row["events_accepted"], row["state"], row["last_report_at"])
                          for row in health["items"]], [
            ("github-status", 0, "stale", "2030-04-01T17:20:00Z"),
            ("github-events", 2, "stale", "2030-04-01T17:20:00Z"),
            ("stamp-reviews", 2, "stale", "2030-04-01T17:20:00Z"),
        ])
    def test_postgres_github_pull_conflicts(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, project_extensions=conflict_fixture.CONFIGURATION)
        conflict_fixture.replay_pull_conflicts(self, self.board, app, lambda: closing(Postgres(dsn)))

    def test_postgres_older_response_cannot_rearm_a_conflict(self):
        dsn = self.postgres_fixture()
        conflict_fixture.replay_overlapping_pull_conflicts(self, self.board, self.postgres_app(dsn),
                                                           lambda: closing(Postgres(dsn)))

    def test_release_watches_survive_sqlite_import(self):
        app = self.board.app(portal_reader=True)
        owner, _ = self.board.login(app, "Avery")
        conflict_fixture.link_ticket(self.board, owner, "T")
        with closing(open_sqlite(self.board.database)) as db:
            db.execute("""INSERT INTO github_release_watches
                          (task_id, source_id, condition, action, generation, contains_change)
                          SELECT task_id, source_id, 'deployed', 'resume', (SELECT MAX(id) FROM events), TRUE
                          FROM task_sources""")
            db.commit()
        dsn = self.postgres_fixture()
        self.assertEqual(import_snapshot(self.board.database, dsn)["github_release_watches"], 1)
        with closing(Postgres(dsn)) as db:
            row = db.execute("SELECT condition, action, contains_change, last_event_id FROM github_release_watches").fetchone()
            self.assertEqual(tuple(row), ("deployed", "resume", True, None))

    def notification_snapshot(self):
        board = fixture.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        board.app()
        path = board.database
        with closing(sqlite3.connect(path)) as db, db:
            for recipient in ("FirstRecipient", "SecondRecipient"):
                db.execute("""INSERT INTO board_principals (server_id, kind, subject, ledger_key)
                              VALUES ('fixture', 'agent', ?, ?)""", (recipient, recipient))
                ticket = db.execute("INSERT INTO tasks (title, dri, brief) VALUES ('Sample', ?, '')",
                                    (recipient,)).lastrowid
                event = db.execute("""INSERT INTO events (task_id, action, actor, at, state, note, links)
                                      VALUES (?, 'add', ?, '2026-01-01T00:00:00Z', 'ready', 'Sample', '[]')""",
                                   (ticket, recipient)).lastrowid
                db.execute("INSERT INTO extension_notifications (event_id, recipient) VALUES (?, ?)", (event, recipient))
        return path

    def test_notification_import_refuses_damage_before_postgres(self):
        for change, reason in (
            ("ALTER TABLE extension_notifications ADD COLUMN other TEXT", "extension_notifications"),
            ("UPDATE extension_notifications SET event_id = -event_id", "broken reference"),
            ("UPDATE extension_notifications SET recipient = 'UnknownRecipient'", "broken reference"),
            ("DROP TABLE extension_notifications", "extension_notifications"),
            ("DROP TABLE taskboard_schema_revision; DROP TABLE extension_notifications", "extension_notifications"),
        ):
            with self.subTest(change=change):
                path = self.notification_snapshot()
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("PRAGMA foreign_keys = OFF")
                    db.executescript(change)
                before = path.read_bytes()
                with patch("tasks_storage_import.prepare_postgres") as prepare, patch("psycopg.connect") as connect:
                    with self.assertRaisesRegex(ValueError, reason):
                        import_snapshot(path, "unused")
                    prepare.assert_not_called()
                    connect.assert_not_called()
                self.assertTrue(path.read_bytes() == before)

    def test_notification_import_checks_counts_before_commit(self):
        from tasks_storage_import import copy_snapshot

        path = self.notification_snapshot()
        for reported in (None, 0, 1, 3):
            dsn = self.postgres_fixture()

            def misreport(*args):
                counts = copy_snapshot(*args)
                if reported is None:
                    del counts["extension_notifications"]
                else:
                    counts["extension_notifications"] = reported
                return counts

            with self.subTest(reported=reported), patch("tasks_storage_import.copy_snapshot", misreport):
                with self.assertRaisesRegex(ValueError, "extension_notifications count"):
                    import_snapshot(path, dsn)
                with closing(Postgres(dsn)) as db:
                    self.assertFalse(db.has_table("events"))

    def test_notification_import_rolls_back_swapped_recipients_and_retries(self):
        from tasks_storage_import import copy_snapshot

        path = self.notification_snapshot()
        before = path.read_bytes()
        query = "SELECT event_id, recipient FROM extension_notifications ORDER BY event_id"
        with closing(sqlite3.connect(path)) as source:
            expected = source.execute(query).fetchall()
        dsn = self.postgres_fixture()
        tasks_service.prepare_postgres(dsn, None, None, snapshot_import=True)
        sequence = "SELECT last_value, is_called FROM events_id_seq"
        with closing(Postgres(dsn)) as db:
            self.assertEqual(tuple(db.execute(sequence).fetchone()), (1, False))

        def swap(*args):
            counts = copy_snapshot(*args)
            for (event, _), (_, recipient) in zip(expected, reversed(expected)):
                args[-1].execute("UPDATE extension_notifications SET recipient = %s WHERE event_id = %s",
                                 (recipient, event))
            return counts

        with patch("tasks_storage_import.copy_snapshot", swap):
            with self.assertRaisesRegex(ValueError, "extension_notifications differ") as caught:
                import_snapshot(path, dsn)
        for _, recipient in expected:
            self.assertNotIn(recipient, str(caught.exception))
        with closing(Postgres(dsn)) as db:
            self.assertFalse(db.execute(query).fetchall())
            self.assertFalse(db.execute("SELECT 1 FROM events").fetchall())
            # setval on a sequence that predates the import survives rollback.
            self.assertEqual(tuple(db.execute(sequence).fetchone()), (expected[-1][0], True))
        self.assertEqual(import_snapshot(path, dsn)["extension_notifications"], len(expected))
        with closing(Postgres(dsn)) as db:
            self.assertEqual([tuple(row) for row in db.execute(query)], expected)
        self.assertTrue(path.read_bytes() == before)

    def test_notification_import_cli_reports_explicit_zero(self):
        from tasks_storage_import import copy_snapshot

        self.board.app()
        path = self.board.database
        dsn = self.postgres_fixture()

        def omit(*args):
            counts = copy_snapshot(*args)
            del counts["extension_notifications"]
            return counts

        with patch("tasks_storage_import.copy_snapshot", omit):
            with self.assertRaisesRegex(ValueError, "extension_notifications count"):
                import_snapshot(path, dsn)
        with patch.dict(os.environ, {"TASKS_POSTGRES_DSN": dsn}), redirect_stdout(StringIO()) as output:
            self.assertEqual(fixture.tasks_main(["--postgres", "postgres-import", str(path)]), 0)
        count = json.loads(output.getvalue())["extension_notifications"]
        self.assertIs(type(count), int)
        self.assertEqual(count, 0)

    def test_github_pull_conflicts_survive_sqlite_import(self):
        app = self.board.app(portal_reader=True, project_extensions=conflict_fixture.CONFIGURATION)
        conflict_fixture.replay_pull_conflicts(self, self.board, app, lambda: closing(open_sqlite(self.board.database)))
        snapshot = self.board.database.with_name("conflicts-snapshot.sqlite3")
        conflict_state = "SELECT project, state, episode, read_started_ns FROM github_pull_conflicts ORDER BY project"
        with closing(sqlite3.connect(self.board.database)) as source, closing(sqlite3.connect(snapshot)) as backup:
            source.backup(backup)
            original = source.execute(conflict_state).fetchall()
        dsn = self.postgres_fixture()
        counts = import_snapshot(snapshot, dsn)
        self.assertEqual(counts["github_pull_conflicts"], 2)
        self.assertEqual(counts["extension_notifications"], 6)
        with closing(Postgres(dsn)) as db:
            self.assertEqual([tuple(row) for row in db.execute(conflict_state)], original)

    def test_project_aliases_survive_sqlite_import(self):
        app = self.board.app(portal_reader=True)
        author, owner = self.board.login(app, "Avery")
        self.board.cli("register-project", "T", "Taskboard", "--dri", owner)
        self.board.cli("register-project", "LAB", "Fictional Lab", "--dri", owner)
        self.board.action(author, "create-task", {"title": "Record a sample", "step": "Check the gauge."})
        self.board.action(author, "move-task", {"id": "T-1", "project": "LAB"})

        snapshot = self.board.database.with_name("move-snapshot.sqlite3")
        with closing(sqlite3.connect(self.board.database)) as source, closing(sqlite3.connect(snapshot)) as backup:
            source.backup(backup)
        dsn = self.postgres_fixture()
        self.assertEqual(import_snapshot(snapshot, dsn)["task_project_aliases"], 1)
        app = self.postgres_app(dsn)
        author, _ = self.board.login(app, "Avery")
        old_link = self.board.action(author, "task", query_string={"id": "T-1"})
        new_link = self.board.action(author, "task", query_string={"id": "LAB-1"})
        self.assertEqual(old_link, new_link)

    def test_postgres_import_accepts_the_predecessor_placeholder(self):
        saved_title = "Existing project title"
        self.board.app(initial_project=(projects.DEFAULT, saved_title))
        dsn = self.postgres_fixture()
        with closing(Postgres(dsn)) as db:
            db.execute("CREATE TABLE projects (prefix TEXT PRIMARY KEY, title TEXT NOT NULL, dri TEXT)")
            db.execute("INSERT INTO projects VALUES (?, ?, NULL)", (projects.DEFAULT, projects.LEGACY_TITLE))

        with self.assertRaisesRegex(ValueError, "board_settings"):
            tasks_service.prepare_postgres(dsn, None, None)
        with closing(Postgres(dsn)) as db:
            self.assertFalse(db.has_table("board_settings"))
            db.execute("UPDATE projects SET title = 'Existing work'")
        with self.assertRaisesRegex(ValueError, "empty PostgreSQL"):
            import_snapshot(self.board.database, dsn)
        with closing(Postgres(dsn)) as db:
            self.assertFalse(db.has_table("board_settings"))
            self.assertEqual(db.execute("SELECT title FROM projects").fetchone()[0], "Existing work")
            db.execute("UPDATE projects SET title = ?", (projects.LEGACY_TITLE,))

        import_snapshot(self.board.database, dsn)
        with closing(Postgres(dsn)) as db:
            self.assertEqual(db.execute("SELECT title FROM projects WHERE prefix = ?", (projects.DEFAULT,)).fetchone()[0],
                             saved_title)

    def test_fyi_copy_and_generators(self):
        from taskboard_server.migrations import fyi_history

        source = self.board.app(portal_reader=True)
        agent, _ = self.board.login(source, "Avery")
        _, reader = self.board.login(source, "Quinn")
        self.board.action(agent, "create-task", {"title": "Fixture report", "step": "Report."})
        sent = self.board.action(agent, "raise-attention", {
            "id": "T-1", "recipient": reader, "intent": "fyi", "reason": "First", "request_key": "one",
            "url": "https://example.test/first", "tags": ["early"],
        })
        request = {"id": "T-1", "request_id": sent["id"]}
        for revision in (0, 1):
            self.board.action(agent, "edit-fyi", {**request, "expected_revision": revision,
                              "reason": f"Update {revision}", "tags": ["new"] if not revision else [],
                              "url": "https://example.test/next"})
        snapshot = self.board.database.with_name("fyi.sqlite3")
        with closing(sqlite3.connect(self.board.database)) as db, closing(sqlite3.connect(snapshot)) as copy:
            db.backup(copy)
            maxima = {name: copy.execute(f"SELECT MAX(id) FROM {name}").fetchone()[0]
                      for name in ("attention_requests", "audit_events")}
        dsn = self.postgres_fixture()
        verify = fyi_history.verify_copy

        def damage(copy, target):
            target.execute(statement)
            verify(copy, target)

        for index, statement in enumerate((
            "UPDATE attention_fyi_revisions SET links='[]' WHERE revision=1",
            "UPDATE attention_requests SET reason='Changed'",
            "DELETE FROM audit_events WHERE operation='edit-fyi'",
        )):
            with patch.object(fyi_history, "verify_copy", damage), self.assertRaisesRegex(ValueError, "Copied FYI"):
                import_snapshot(snapshot, dsn)
            with closing(Postgres(dsn)) as db:
                if not index:
                    self.assertFalse(db.has_table("attention_fyi_revisions"))
                    for name in maxima:
                        self.assertFalse(db.has_table(name))
                        self.assertIsNone(db.execute(f"SELECT to_regclass('{name}_id_seq')").fetchone()[0])
                    tasks_service.prepare_postgres(dsn, None, None, snapshot_import=True)
                else:
                    self.assertFalse(db.execute("SELECT 1 FROM attention_fyi_revisions").fetchall())
                    for name, maximum in maxima.items():
                        self.assertFalse(db.execute(f"SELECT 1 FROM {name}").fetchall())
                        seq = db.execute(f"SELECT last_value, is_called FROM {name}_id_seq").fetchone()
                        self.assertEqual(tuple(seq), (maximum, True))
        self.assertEqual(import_snapshot(snapshot, dsn)["attention_fyi_revisions"], 2)
        with closing(sqlite3.connect(snapshot)) as copy, closing(Postgres(dsn)) as db:
            verify(copy, db)
        agent, _ = self.board.login(self.postgres_app(dsn), "Avery")
        edit = self.board.action(agent, "edit-fyi", {**request, "expected_revision": 2, "reason": "Imported"})
        self.assertEqual(edit["revision"], 3)

    def test_request_tags_survive_snapshot_import_and_default_on_legacy_rows(self):
        self.board.seed_ticket("Review a report", dri="Avery", step="Verify the evidence.")
        tables = ("attention_requests", "attention_fyi_revisions")
        with closing(sqlite3.connect(self.board.database)) as source, source:
            source.execute("""INSERT INTO attention_requests
                           (id, task_id, sender, recipient, reason, links, raised_at, intent, tags)
                           VALUES (1, 1, 'Avery', 'Sam', 'Now', '[]', '2030-04-01T00:00:00Z', 'fyi', '["size:s"]')""")
            source.execute("""INSERT INTO attention_fyi_revisions
                           (request_id, revision, reason, links, superseded_at, tags)
                           VALUES (1, 0, 'Before', '[]', '2030-04-01T00:01:00Z', '["size:l"]')""")
        for legacy in (False, True):
            if legacy:
                with closing(sqlite3.connect(self.board.database)) as source, source:
                    for table in tables:
                        source.execute(f"ALTER TABLE {table} DROP COLUMN tags")
                    source.execute(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num='0023_release_lookup'")
            dsn = self.postgres_fixture()
            import_snapshot(self.board.database, dsn)
            with closing(Postgres(dsn)) as target:
                for table, expected in zip(tables, ('["size:s"]', '["size:l"]')):
                    self.assertEqual(target.execute(f"SELECT tags FROM {table}").fetchone()[0],
                                     "[]" if legacy else expected)

    def test_postgres_import_adopts_its_own_schema_revision(self):
        app = self.board.app(portal_reader=True)
        owner, owner_id = self.board.login(app, "Avery")
        self.board.action(owner, "set-profile", {"short_role": "Reviewer"})
        intent = {"title": "Keep the imported ticket", "step": "Verify the upgrade."}
        created = self.board.action(owner, "create-task", intent)
        snapshot = self.board.database.with_name("versioned.sqlite3")
        with closing(sqlite3.connect(self.board.database)) as source, closing(sqlite3.connect(snapshot)) as backup:
            source.backup(backup)
        for table in ("ask_recheck_acknowledgments", "ask_recheck_deferrals",
                      "decision_reminders", "recurring_review_retirements", "github_release_watches"):
            damaged = snapshot.with_name(f"missing-{table}.sqlite3")
            with closing(sqlite3.connect(snapshot)) as source, closing(sqlite3.connect(damaged)) as backup:
                source.backup(backup)
                backup.execute(f"DROP TABLE {table}")
            with patch("tasks_storage_import.prepare_postgres") as prepare:
                with self.assertRaisesRegex(ValueError, f"Missing {table}"):
                    import_snapshot(damaged, self.postgres_fixture())
                prepare.assert_not_called()
        source_engine = create_engine("sqlite+pysqlite://", creator=lambda: open_sqlite(snapshot), poolclass=NullPool)
        self.addCleanup(source_engine.dispose)
        with source_engine.begin() as connection:
            connection.exec_driver_sql("DROP TABLE ask_recheck_deferrals")
            connection.exec_driver_sql(
                "INSERT INTO ask_recheck_acknowledgments VALUES ('sender', 'cue', '2030-01-01T00:00:00Z')"
            )
            connection.exec_driver_sql("DROP TABLE recurring_review_retirements")
            connection.exec_driver_sql("DROP TABLE watched_fyi_receipts")
            connection.exec_driver_sql("DROP TABLE watched_fyi_preferences")
            connection.exec_driver_sql("DROP TABLE agent_api_usage")
            connection.exec_driver_sql("DROP TABLE recurring_review_runs")
            connection.exec_driver_sql("DROP TABLE recurring_review_tickets")
            connection.exec_driver_sql(f"UPDATE {SCHEMA_REVISION_TABLE} SET version_num = '{PROFILE_SHORT_ROLE}'")
        self.assertEqual(migrate(source_engine)["recorded_revision"], PROFILE_SHORT_ROLE)
        source_digest = sha256(snapshot.read_bytes()).digest()

        dsn = self.postgres_fixture()

        for ddl, message in (("DROP INDEX merge_candidates_latest", "merge_candidates_latest"),
                             ("DROP TABLE merge_candidates", "merge_candidates.*verified backup")):
            damaged = snapshot.with_name("damaged.sqlite3")
            with closing(sqlite3.connect(snapshot)) as source, closing(sqlite3.connect(damaged)) as backup:
                source.backup(backup)
                backup.execute(ddl)
                backup.commit()
            with patch("tasks_storage_import.prepare_postgres") as prepare:
                with self.assertRaisesRegex(ValueError, message):
                    import_snapshot(damaged, dsn)
                prepare.assert_not_called()

        def interrupt_copy(source, destination, table):
            if table == "events":
                raise RuntimeError("Fictional snapshot copy failure")
            return copy_table(source, destination, table)

        with patch("tasks_storage_import.copy_table", side_effect=interrupt_copy):
            with self.assertRaisesRegex(RuntimeError, "Fictional snapshot copy failure"):
                import_snapshot(snapshot, dsn)
        with closing(Postgres(dsn)) as db:
            self.assertFalse(db.has_table(SCHEMA_REVISION_TABLE))
            self.assertFalse(db.has_table("tasks"))

        imported = import_snapshot(snapshot, dsn)
        self.assertEqual(imported["tasks"], 1)
        self.assertEqual(sha256(snapshot.read_bytes()).digest(), source_digest)
        self.assertNotIn(SCHEMA_REVISION_TABLE, imported)
        target_engine = create_engine(dsn.replace("postgresql://", "postgresql+psycopg://", 1), poolclass=NullPool)
        self.addCleanup(target_engine.dispose)
        self.assertEqual(migrate(target_engine)["recorded_revision"], SECONDARY_STORES)
        self.assertEqual(migrate(target_engine, apply=True)["applied_revision"], SECONDARY_STORES)

        with target_engine.connect() as connection:
            self.assertEqual(connection.exec_driver_sql("SELECT * FROM ask_recheck_acknowledgments").all(),
                             [("sender", "cue", "2030-01-01T00:00:00Z")])
            self.assertEqual(connection.exec_driver_sql("SELECT * FROM ask_recheck_deferrals").all(), [])

        owner, signed_id = self.board.login(self.postgres_app(dsn), "Avery")
        task = self.board.action(owner, "task", query_string={"id": "T-1"})["task"]
        profile = self.board.call(owner, "/api/v1/session").json["actor"]
        self.assertEqual((signed_id, task["dri"], profile["short_role"]), (owner_id, owner_id, "Reviewer"))
        self.assertEqual(task["title"], "Keep the imported ticket")
        self.assertNotEqual(self.board.action(owner, "create-task", intent)["key"], created["key"])

    def test_postgres_worker_wake_checkpoint_matches_the_signed_run(self):
        app = self.postgres_app(self.postgres_fixture())
        owner, _ = self.board.login(app, "Avery")
        worker, worker_key = self.board.login(app, "Blake")
        action = self.board.action
        action(owner, "create-task", {"title": "Verify a worker checkpoint", "step": "Start a sample run."})
        action(owner, "advance-task", {"id": "T-1", "transition": "start", "note": "Start the sample run."})
        action(owner, "delegate", {"id": "T-1", "worker": worker_key, "role": "build", "brief": "Run the sample."})
        action(owner, "worker-handoff", {"run": "W-1", "transition": "start", "handle": "sample-runtime"})
        saved = action(owner, "worker-check", {"run": "W-1", "mode": "report"})["checkpoint"]
        self.assertEqual(action(owner, "worker-check-show", query_string={"run": "W-1"})["checkpoint"], saved)
        self.assertEqual(action(worker, "my-wake-workers", query_string={"status": "running"})["items"], [])
        action(worker, "worker-handoff", {"run": "W-1", "transition": "report", "result": "completed", "note": "Checked."})
        args = {"status": "checkpoint"}
        self.assertEqual(action(worker, "my-wake-workers", query_string=args)["items"], [])
        due, = action(owner, "my-wake-workers", query_string=args)["items"]
        self.assertEqual((due["id"], due["check_event"], due["check_mode"]), (1, saved["id"], "report"))

    def test_cue_history_survives_import_and_failed_copy_rolls_back(self):
        client, owner = self.board.login(self.board.app(), "Avery")
        self.board.action(client, "create-task", dict(title="Cue fixture", step="Review."))
        snapshot = self.board.scratch / "cues.sqlite"
        with closing(sqlite3.connect(self.board.database)) as source, closing(sqlite3.connect(snapshot)) as db, db:
            source.backup(db)
            event = db.execute("SELECT MIN(id) FROM events WHERE task_id=1").fetchone()[0]
            stamp = "2024-02-29T01:02:03Z"
            pauses = [(1, "former", "goal", "Expired", stamp), (1, owner, "goal", "Café", stamp),
                      (1, owner, "stalled", "Waiting", stamp)]
            acks = [(1, "former", event, stamp), (1, owner, event, stamp)]
            db.executemany("INSERT INTO cue_pauses VALUES (?,?,?,?,?)", pauses)
            db.executemany("INSERT INTO stalled_cue_acknowledgments VALUES (?,?,?,?)", acks)
        before = snapshot.read_bytes()
        dsn = self.postgres_fixture()

        def interrupt(source, destination, table):
            count = copy_table(source, destination, table)
            if table == "stalled_cue_acknowledgments":
                raise RuntimeError("interrupted")
            return count

        with patch("tasks_storage_import.copy_table", interrupt), self.assertRaisesRegex(RuntimeError, "interrupted"):
            import_snapshot(snapshot, dsn)
        with closing(Postgres(dsn)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM pg_tables WHERE schemaname=current_schema()").fetchone()[0], 0)
        import_snapshot(snapshot, dsn)
        with closing(Postgres(dsn)) as db:
            for name, expected in (("cue_pauses", pauses), ("stalled_cue_acknowledgments", acks)):
                self.assertCountEqual([tuple(row) for row in db.execute(f"SELECT * FROM {name}")], expected)
        self.assertTrue(before == snapshot.read_bytes())

    def test_personal_import_requires_an_empty_complete_destination_pair(self):
        from taskboard_server import personal_agents

        self.board.app()
        source = self.board.database
        for case in ("missing", "empty", "connections", "approvals", "invalid", "occupied"):
            with self.subTest(case=case):
                dsn = self.postgres_fixture()
                tasks_service.prepare_postgres(dsn, None, None)
                with closing(Postgres(dsn)) as db, write(db):
                    if case not in ("missing", "approvals"):
                        ddl = personal_agents.SCHEMA
                        db.execute(ddl.replace(" UNIQUE", "") if case == "invalid" else ddl)
                    if case not in ("missing", "connections"):
                        db.execute(personal_agents.CLI_SCHEMA)
                if case in ("missing", "empty"):
                    import_snapshot(source, dsn)
                    self.postgres_app(dsn, schema_startup="validate-only")
                    continue
                if case == "occupied":
                    _, owner = self.board.login(self.postgres_app(dsn), "Sam")
                    with closing(Postgres(dsn)) as db, write(db):
                        db.execute("INSERT INTO personal_agent_cli_approvals VALUES (?, ?, ?, ?)",
                                   ("fixture", owner, "example", "2030-01-01T00:00:00Z"))
                with (patch("tasks_storage_import.copy_table") as copy,
                      patch("tasks_storage_import.reset_identity") as reset):
                    with self.assertRaisesRegex(ValueError, "Personal Agent"):
                        import_snapshot(source, dsn)
                    copy.assert_not_called()
                    reset.assert_not_called()
                if case == "occupied":
                    with closing(Postgres(dsn)) as db:
                        self.assertEqual(db.execute("SELECT owner FROM personal_agent_cli_approvals").fetchone()[0], owner)

    def test_personal_import_rechecks_empty_stores_before_commit_and_allows_retry(self):
        from tasks_storage_import import copy_snapshot

        self.board.app()
        dsn = self.postgres_fixture()

        def interrupted(*args):
            copy_snapshot(*args)
            args[-1].execute("DROP TABLE personal_agent_cli_approvals")

        with patch("tasks_storage_import.copy_snapshot", interrupted):
            with self.assertRaisesRegex(ValueError, "Personal Agent"):
                import_snapshot(self.board.database, dsn)
        with closing(Postgres(dsn)) as db:
            self.assertFalse(db.has_table("personal_agent_connections"))
            self.assertFalse(db.has_table("tasks"))
        import_snapshot(self.board.database, dsn)
        self.postgres_app(dsn, schema_startup="validate-only")

    def test_unbound_import_leaves_personal_stores_absent(self):
        tasks_service.prepare(self.board.database, None, None, initial_project=("T", "Taskboard"))
        dsn = self.postgres_fixture()
        import_snapshot(self.board.database, dsn)
        with closing(Postgres(dsn)) as db:
            self.assertFalse(db.has_table("personal_agent_connections"))
            self.assertFalse(db.has_table("personal_agent_cli_approvals"))

    def test_wake_subscriptions_and_idle_offers_survive_sqlite_import(self):
        source_app = self.board.app(portal_reader=True)
        client, owner = self.board.login(source_app, "Avery")
        self.board.action(client, "set-wake-subscription", {"event_type": OWNED_READY, "enabled": "true"})
        self.board.action(client, "save-goal", {"kind": "standing", "summary": "Check a fictional workflow."})
        handoff = {"handoff_id": str(uuid4())}
        original = self.board.action(client, "idle-goal-offer", handoff)["offer"]
        self.board.action(client, "set-goal-review-time", {"id": "T-1", "time": "09:15"})
        self.board.call(client, "/api/v1/tasks/T-1/reminder", method="PUT", json={"date": "2026-11-24"})
        human, _ = self.board.login(source_app, "Sam")
        self.assertEqual(self.board.call(human, PUBLISHING, method="PUT", headers=ORIGIN, json=INSTRUCTIONS).json,
                         INSTRUCTIONS)
        token = self.board.call(
            human, "/api/v1/personal-agents/connections", method="POST",
            headers={"Origin": fixture.ORIGIN}, json={"session": "Source connection"},
        ).json["token"]
        verifier = "a" * 43
        self.board.call(human, "/api/v1/personal-agents/cli-authorize", method="POST",
                        headers={"Origin": fixture.ORIGIN}, json={"challenge": sha256(verifier.encode()).hexdigest()})
        snapshot = self.board.database.with_name("snapshot.sqlite3")
        with closing(sqlite3.connect(self.board.database)) as source, closing(sqlite3.connect(snapshot)) as backup:
            source.backup(backup)

        dsn = self.postgres_fixture()
        imported = import_snapshot(snapshot, dsn)
        self.assertEqual(imported["wake_subscriptions"], 1)
        self.assertEqual(imported["goal_idle_offers"], 1)
        self.assertEqual(imported["goal_review_times"], 1)
        self.assertEqual(imported["personal_agent_instructions"], 1)
        self.assertNotIn("personal_agent_connections", imported)
        self.assertNotIn("personal_agent_cli_approvals", imported)
        destination_app = self.postgres_app(dsn, schema_startup="validate-only")
        with closing(Postgres(dsn)) as destination:
            for table in ("personal_agent_connections", "personal_agent_cli_approvals"):
                self.assertEqual(destination.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
        self.board.action(destination_app.test_client(), "context",
                          headers={"Authorization": f"Bearer {token}"}, status=401)
        self.board.call(destination_app.test_client(), "/api/v1/personal-agents/cli-exchange", method="POST",
                        headers={"Origin": fixture.ORIGIN}, json={"verifier": verifier}, status=202)
        client, _ = self.board.login(destination_app, "Avery")
        human, _ = self.board.login(destination_app, "Sam")
        self.assertEqual(self.board.call(human, PUBLISHING).json, INSTRUCTIONS)
        self.assertEqual(self.board.action(client, "idle-goal-offer", handoff)["offer"], original)
        saved = self.board.action(client, "my-goals")
        self.assertEqual(saved["review_times"], {"T-1": "09:15"})
        self.assertEqual(saved["review_schedules"]["T-1"]["state"], "active")
        self.board.action(client, "ticket-recurrence", {"id": "T-1", "change": "pause"})
        paused = self.board.action(client, "my-goals")["review_schedules"]["T-1"]
        self.assertEqual((paused["state"], paused["review_time"], paused["next_at"]), ("paused", "09:15", None))
        self.board.action(client, "ticket-recurrence", {"id": "T-1", "change": "resume"})
        self.assertEqual(self.board.action(client, "my-goals")["review_times"], {"T-1": "09:15"})
        with patch("tasks_core.timestamp", return_value="2026-11-24T17:15:00Z"):
            cues = self.board.action(client, "my-goal-cues", query_string={"project": "T"})
            self.assertEqual((cues["busy"], cues["drain_event"], cues["standing"]["ticket"]), (False, 0, "T-1"))
            work, = self.board.call(client, "/api/v1/notifications/work?project=T").json["items"]
            self.assertEqual((work["key"], work["kind"]), ("T-1", "goal_review"))
            self.board.action(client, "ticket-recurrence", {"id": "T-1", "change": "cancel"})
            self.assertIsNone(self.board.action(client, "my-next")["work"])
        with closing(Postgres(dsn)) as db:
            self.assertTrue(has_subscription(db, "T", owner, OWNED_READY))
            self.assertEqual(idle_offer_counts(db, [1]), {1: 1})

    def test_knowledge_stages_survive_sqlite_import_and_reconcile_on_postgres(self):
        source_app = self.board.app(portal_reader=True)
        author, _ = self.board.login(source_app, "Avery")
        manager_client, manager = self.board.login(source_app, "Blake")
        self.board.cli("register-project", "T", "Taskboard", "--dri", manager)
        for number, title, brief in ((1, "Storage index", "Use ten samples."),
                                     (2, "Validate a larger sample", "Compare both baselines.")):
            ticket = f"T-{number}"
            self.board.action(author, "create-task", {"title": title, "step": "Check the evidence.", "brief": brief})
            self.board.action(author, "advance-task", {"id": ticket, "transition": "start", "note": "Check samples."})
            if number == 1:
                self.board.action(author, "task-tag", {"id": ticket, "action": "add", "tag": "decision-record"})
            self.board.action(author, "advance-task", {"id": ticket, "transition": "done", "note": "Use twenty samples."})
        self.board.action(author, "knowledge-place", {"id": "T-1", "area": "Storage performance", "index": "true"})
        event = self.board.action(author, "task-activity", query_string={"id": "T-2"})["items"][0]
        self.board.action(author, "knowledge-stage", {
            "id": "T-1", "source": "T-2", "brief": "Use twenty samples.", "source_event": event["id"],
        })
        review_source = self.board.action(author, "create-task", {
            "title": "Periodic sampling review", "step": "Compare both baselines.",
        })["receipt"].split()[0]
        review_entry = self.board.action(author, "create-knowledge", {
            "project": "T", "title": "Sampling practice", "brief": "Use twenty samples.",
        })["id"]
        with patch("tasks_core.timestamp", return_value="2026-11-20T07:00:00Z"):
            self.board.action(author, "ticket-recurrence", {
                "id": review_source, "change": "enable", "cadence_hours": 4, "next_at": "2026-11-20T08:00:00Z",
            })
        with patch("tasks_core.timestamp", return_value="2026-11-20T08:00:00Z"):
            self.board.action(manager_client, "recurring-tick", {"project": "T"})
            self.board.action(author, "advance-task", {"id": review_source, "transition": "start", "note": "Compare samples."})
            self.board.action(author, "ticket-recurrence", {"id": review_source, "change": "complete", "note": "Use forty samples."})
        review = self.board.action(author, "task-activity", query_string={"id": review_source})["items"][0]
        self.board.action(author, "knowledge-stage", {
            "id": review_entry, "source": review_source, "brief": "Use forty samples.", "source_event": review["id"],
        })
        snapshot = self.board.database.with_name("snapshot.sqlite3")
        with closing(sqlite3.connect(self.board.database)) as source, closing(sqlite3.connect(snapshot)) as backup:
            source.backup(backup)

        dsn = self.postgres_fixture()
        imported = import_snapshot(snapshot, dsn)
        for table in ("knowledge_areas", "knowledge_entries", "knowledge_stages", "knowledge_recurring_stages"):
            self.assertEqual(imported[table], 1)
        destination = self.postgres_app(dsn)
        former_author, _ = self.board.login(destination, "Avery")
        signed, _ = self.board.login(destination, "Blake")
        directory = self.board.call(signed, "/api/v1/knowledge/areas").json["areas"]
        self.assertEqual(directory[0]["index"], "T-1")
        self.assertEqual(self.board.action(signed, "task", query_string={"id": "T-1"})["task"]["record_kind"], "knowledge")
        applied = self.board.action(former_author, "knowledge-reconcile", {"project": "T"})["applied"]
        results = {row["entry"]: row for row in applied}
        self.assertEqual(results["T-1"]["source_event_id"], event["id"])
        self.assertEqual(results[review_entry]["review_event_id"], review["id"])
        self.assertEqual(self.board.action(signed, "task", query_string={"id": review_source})["task"]["state"], "parked")
        note = self.board.call(signed, "/api/v1/knowledge", query_string={"source": "T-2"}).json["items"][0]
        self.assertEqual(note["summary"], "Use twenty samples.")
        self.assertEqual(note["staged_work"][0]["source"], "T-2")
        self.assertEqual(note["staged_work"][0]["source_at"], event["at"])
        self.assertEqual(self.board.action(signed, "knowledge-reconcile", {"project": "T"})["applied"], [])

    def test_named_default_survives_postgres_bootstrap_and_import(self):
        fresh_dsn = self.postgres_fixture()
        with self.assertRaisesRegex(ValueError, "Configure an .*initial_project"):
            self.postgres_app(fresh_dsn, initial_project=None)
        fresh = self.postgres_app(fresh_dsn, initial_project=("NEW", "New Project"))
        self.assertEqual(self.board.call(fresh.test_client(), "/api/v1/projects").json["default_project"], "NEW")

        source = self.board.app(portal_reader=True, initial_project=("DEV", "Build Team"))
        author, _ = self.board.login(source, "Avery")
        self.board.action(author, "create-task", {"title": "Check a build", "step": "Verify CI."})
        destination_dsn = self.postgres_fixture()
        self.assertEqual(import_snapshot(self.board.database, destination_dsn)["projects"], 1)
        destination = self.postgres_app(destination_dsn, initial_project=None)
        project_index = self.board.call(destination.test_client(), "/api/v1/projects").json
        self.assertEqual(project_index["default_project"], "DEV")
        self.assertEqual([row["prefix"] for row in project_index["items"]], ["DEV"])
        self.assertEqual(self.board.call(destination.test_client(), "/api/v1/tasks/DEV-1").json[
            "task"]["title"], "Check a build")

    def test_instruction_install_rolls_back_and_reference_checks_require_it(self):
        from taskboard_server.migrations import publishing_instructions

        dsn = self.postgres_fixture()
        for backend in ("sqlite", "postgres"):
            with self.subTest(backend=backend):
                def reopen(**options):
                    if backend == "postgres":
                        return self.postgres_app(dsn, **options)
                    self.board.provider = fixture.FixtureRaft()
                    return self.board.app(portal_reader=True, **options)

                def connect():
                    return Postgres(dsn) if backend == "postgres" else self.board.connect()

                reopen()
                with closing(connect()) as db, write(db):
                    db.execute("DROP TABLE personal_agent_instructions")
                install = publishing_instructions.install

                def interrupt(connection):
                    install(connection)
                    raise RuntimeError("stop after instructions")

                with patch.object(publishing_instructions, "install", interrupt):
                    with self.assertRaisesRegex(RuntimeError, "stop after instructions"):
                        reopen()
                for options in ({"schema_operation": "check"}, {"schema_operation": "check-upgrade"},
                                {"schema_startup": "validate-only"}):
                    with self.assertRaisesRegex(ValueError, "personal_agent_instructions"):
                        reopen(**options)
                reopen()
                reopen(schema_startup="validate-only")

    def test_publishing_instructions_preserve_each_owner_on_import_and_reopen(self):
        source = self.board.app(portal_reader=True)
        expected = {"Sam": INSTRUCTIONS, "Quinn": {"instructions": "Another owner\n  Keep spacing.\n"}}
        for name, value in expected.items():
            client, _ = self.board.login(source, name)
            self.assertEqual(self.board.call(client, PUBLISHING, method="PUT", headers=ORIGIN, json=value).json, value)
        dsn = self.postgres_fixture()
        self.assertEqual(import_snapshot(self.board.database, dsn)["personal_agent_instructions"], 2)
        for mode in ("validate-only", "auto"):
            app = self.postgres_app(dsn, schema_startup=mode)
            for name, value in expected.items():
                client, _ = self.board.login(app, name)
                self.assertEqual(self.board.call(client, PUBLISHING).json, value)

    def test_postgres_upgrades_and_reopens_saved_publishing_instructions(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn)
        self.board.login(app, "Sam")
        with closing(Postgres(dsn)) as db:
            self.assertEqual(db.execute("SELECT schema_version FROM taskboard_writer WHERE id = 1").fetchone()[0], 1)
            db.execute("DROP TABLE personal_agent_instructions")

        upgraded = self.postgres_app(dsn)
        owner, _ = self.board.login(upgraded, "Sam")
        other, _ = self.board.login(upgraded, "Quinn")
        empty = {"instructions": ""}
        self.assertEqual(self.board.call(owner, PUBLISHING).json, empty)
        self.assertEqual(self.board.call(owner, PUBLISHING, method="PUT", headers=ORIGIN, json=INSTRUCTIONS).json,
                         INSTRUCTIONS)
        self.assertEqual(self.board.call(other, PUBLISHING).json, empty)

        owner, _ = self.board.login(self.postgres_app(dsn), "Sam")
        self.assertEqual(self.board.call(owner, PUBLISHING).json, INSTRUCTIONS)
        self.assertEqual(self.board.call(owner, PUBLISHING, method="PUT", headers=ORIGIN, json=empty).json, empty)
        self.assertEqual(self.board.call(owner, PUBLISHING).json, empty)

    def test_reports_presence_on_postgres(self):
        root = self.board.provider.people["Sam"]["sub"]
        app = self.postgres_app(self.postgres_fixture(), project_admin_subject=root)
        presence_fixture.ReportsPresenceTest().replay(self.board, app)

    def test_recent_agent_activity_on_postgres(self):
        root = self.board.provider.people["Sam"]["sub"]
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, project_admin_subject=root)
        presence_fixture.ReportsPresenceTest().replay_agent_activity(self.board, app, postgres_dsn=dsn)

    def test_stamp_poll_does_not_count_the_reviewer_on_postgres(self):
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, project_extensions=presence_fixture.STAMP_PROJECT_EXTENSIONS)
        presence_fixture.ReportsPresenceTest().replay_stamp_poll(self.board, app, postgres_dsn=dsn)

    def test_reports_presence_rows_are_discarded_on_sqlite_import(self):
        source = self.board.app(portal_reader=True)
        sam, _ = self.board.login(source, "Sam")
        active_view = {"view_id": str(uuid4()), "visit": 1, "scope": "all"}
        route = presence_fixture.ROUTE
        self.assertEqual(self.board.call(sam, route, method="POST", headers=ORIGIN, json=active_view).json,
                         {"count": 1, "active_agents": 0})
        snapshot = self.board.database.with_name("presence-snapshot.sqlite3")
        with closing(sqlite3.connect(self.board.database)) as current, closing(sqlite3.connect(snapshot)) as backup:
            current.backup(backup)
            self.assertEqual(backup.execute("SELECT COUNT(*) FROM reports_presence").fetchone()[0], 1)

        dsn = self.postgres_fixture()
        counts = import_snapshot(snapshot, dsn)
        self.assertEqual(counts["board_principals"], 1)
        self.assertNotIn("reports_presence", counts)
        target = self.postgres_app(dsn)
        sam, _ = self.board.login(target, "Sam")
        unopened_view = {**active_view, "leave": True}
        self.assertEqual(self.board.call(sam, route, method="POST", headers=ORIGIN, json=unopened_view).json,
                         {"count": 0, "active_agents": 0})

    def test_review_time_import_validates_source_before_opening_destination(self):
        app = self.board.app(portal_reader=True)
        for name in ("Avery", "Blake"):
            owner, _ = self.board.login(app, name)
            self.board.action(owner, "save-goal", dict(kind="standing", summary="Review sample."))
        snapshot = self.board.scratch / "times.sqlite"
        with closing(sqlite3.connect(self.board.database)) as source, closing(sqlite3.connect(snapshot)) as db, db:
            source.backup(db)
            db.execute("INSERT INTO goal_review_times VALUES (1, '09:00')")
            db.execute("INSERT INTO board_settings VALUES ('goal-review-inactive:2', '00:00')")
        before = snapshot.read_bytes()
        dsn = self.postgres_fixture()

        def interrupt(source, destination, table):
            count = copy_table(source, destination, table)
            if table == "goal_review_times":
                raise RuntimeError("after times")
            return count

        with patch("tasks_storage_import.copy_table", interrupt), self.assertRaisesRegex(RuntimeError, "after times"):
            import_snapshot(snapshot, dsn)
        with closing(Postgres(dsn)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM pg_tables WHERE schemaname=current_schema()").fetchone()[0], 0)
        self.assertEqual(import_snapshot(snapshot, dsn)["goal_review_times"], 1)
        with closing(Postgres(dsn)) as db:
            self.assertEqual([tuple(row) for row in db.execute("SELECT * FROM goal_review_times")], [(1, "09:00")])
            self.assertEqual(db.execute("SELECT value FROM board_settings WHERE key='goal-review-inactive:2'").fetchone()[0],
                             "00:00")
        self.assertTrue(snapshot.read_bytes() == before)
        for statement in ("UPDATE goal_review_times SET review_time='25:60'", "DROP TABLE goal_review_times"):
            with closing(sqlite3.connect(snapshot)) as db, db:
                db.execute(statement)
            damaged = snapshot.read_bytes()
            with patch("tasks_storage_import.prepare_postgres") as prepare, self.assertRaisesRegex(ValueError, "goal_review_times"):
                import_snapshot(snapshot, dsn)
            prepare.assert_not_called()
            self.assertTrue(snapshot.read_bytes() == damaged)

    def test_watcher_health_is_reestablished_after_sqlite_import(self):
        source = self.board.app(portal_reader=True)
        avery, _ = self.board.login(source, "Avery")
        self.board.action(avery, "create-task", {"title": "Replay", "step": "Check the watcher report."})
        self.board.action(avery, "report-watcher-health", {
            "state": "running", "stalled": "false", "goals": "false",
        })
        snapshot = self.board.database.with_name("watcher-health.sqlite3")
        with closing(sqlite3.connect(self.board.database)) as current, closing(sqlite3.connect(snapshot)) as backup:
            current.backup(backup)
            self.assertEqual(backup.execute("SELECT COUNT(*) FROM watcher_health").fetchone()[0], 1)

        clean_target = self.postgres_fixture()
        self.assertNotIn("watcher_health", import_snapshot(snapshot, clean_target))
        with closing(Postgres(clean_target)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM watcher_health").fetchone()[0], 0)

        # Runtime observations never travel. A malformed local report is not
        # a reason to reject otherwise portable records or change the source.
        with closing(sqlite3.connect(snapshot)) as db, db:
            db.execute("UPDATE watcher_health SET revision='old', reported_at='invalid'")
        before = snapshot.read_bytes()
        dsn = self.postgres_fixture()
        self.assertNotIn("watcher_health", import_snapshot(snapshot, dsn))
        self.assertTrue(snapshot.read_bytes() == before)
        with closing(Postgres(dsn)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM watcher_health").fetchone()[0], 0)
        target = self.postgres_app(dsn)
        avery, _ = self.board.login(target, "Avery")
        path = "/api/v1/reports/watchers"
        self.assertIsNone(self.board.call(avery, path).json["items"][0]["watcher"])
        self.board.action(avery, "report-watcher-health", {
            "state": "running", "stalled": "false", "goals": "true",
        })
        self.assertTrue(self.board.call(avery, path).json["items"][0]["watcher"]["goals"])

    def test_agent_delivery_choice_survives_import_and_worker_readback_expires(self):
        source = self.board.app(portal_reader=True)
        agent, owner = self.board.login(source, "Avery")
        self.board.action(agent, "create-task", {"title": "Replay", "step": "Check enrollment."})
        endpoint = f"/api/v1/agent-delivery/{owner}"
        self.board.call(agent, endpoint, method="PUT", json={"mechanism": "raft_app", "revision": 0})
        snapshot = self.board.database.with_name("agent-delivery.sqlite3")
        with closing(sqlite3.connect(self.board.database)) as current, closing(sqlite3.connect(snapshot)) as backup:
            with current:
                current.execute(
                    """INSERT INTO agent_delivery_runtime (owner, enrollment_revision, revision, mode, state, observed_at)
                       VALUES (?, 1, 'fixture', 'raft_app', 'running', ?)""",
                    (owner, "2026-11-28T18:00:00Z"),
                )
            current.backup(backup)

        dsn = self.postgres_fixture()
        counts = import_snapshot(snapshot, dsn)
        self.assertEqual(counts["agent_delivery_enrollments"], 1)
        self.assertNotIn("agent_delivery_runtime", counts)
        target = self.postgres_app(dsn)
        agent, _ = self.board.login(target, "Avery")
        saved = self.board.call(agent, endpoint).json
        self.assertEqual((saved["mechanism"], saved["revision"], saved["runtime"]["state"]), ("raft_app", 1, "unknown"))

    def test_postgres_agent_delivery_runtime_upgrade(self):
        dsn = self.postgres_fixture()
        self.board.replay_agent_delivery_runtime_upgrade(lambda: self.postgres_app(dsn), lambda: Postgres(dsn))

    def test_ring1_project_visibility_on_postgres(self):
        root = self.board.provider.people["Sam"]["sub"]
        app = self.postgres_app(self.postgres_fixture(), project_admin_subject=root)
        ring1_fixture.Ring1Test().replay(self.board, app)

    def test_ring1_legacy_knowledge_stages_on_postgres(self):
        root = self.board.provider.people["Sam"]["sub"]
        dsn = self.postgres_fixture()
        app = self.postgres_app(dsn, project_admin_subject=root)
        ring1_fixture.Ring1Test().replay_legacy_stages(self.board, app, lambda: Postgres(dsn))

    def test_wake_members_and_signed_dispositions_survive_sqlite_import(self):
        from taskboard_server.inbox_batch import BatchMember
        from tasks_wake_members import member_id, record

        source = self.board.app(portal_reader=True)
        agent, owner = self.board.login(source, "Avery")
        self.board.action(agent, "create-task", {"title": "Replay", "step": "Check wake history."})
        ready = self.board.task_event(agent, "T-1")
        envelope = "taskboard-inbox-" + "f" * 64
        ref = member_id(envelope, 0)
        with closing(open_sqlite(self.board.database)) as current, write(current):
            accepted = BatchMember("ready", "T-1", f"ready:{ready['event']}", 1, ready["event"], ready["at"])
            record(current, recipient=owner, envelope=envelope, members=[accepted], acceptance="accepted", at=ready["at"])
        self.board.action(agent, "open-ready-wake", {"wake_member": ref})
        self.board.action(agent, "advance-task", {
            "id": "T-1", "transition": "start", "note": "Check the source.", "wake_member": ref,
        })
        event = self.board.task_event(agent, "T-1")["event"]
        self.board.action(agent, "acknowledge-stalled-cue", {"id": "T-1", "event": str(event)})
        snapshot = self.board.database.with_name("wake-members.sqlite3")
        with closing(open_sqlite(self.board.database)) as current, closing(sqlite3.connect(snapshot)) as backup:
            member = BatchMember("in_progress", "T-1", f"in_progress:{event}", 1, event, None)
            with current:
                record(current, recipient=owner, envelope="fixture", members=[member], acceptance="accepted",
                       at="2026-11-28T18:00:00.123456Z")
            current.backup(backup)

        endpoint = "/api/v1/notifications/wake-members"
        before = self.board.call(agent, endpoint, query_string={"recipient": owner}).json
        dsn = self.postgres_fixture()
        counts = import_snapshot(snapshot, dsn)
        self.assertEqual(counts["inbox_wake_members"], 2)
        self.assertEqual(counts["inbox_wake_stalled_dispositions"], 1)
        self.assertEqual(counts["inbox_wake_ready_offers"], 1)
        target = self.postgres_app(dsn)
        agent, _ = self.board.login(target, "Avery")
        self.assertEqual(self.board.call(agent, endpoint, query_string={"recipient": owner}).json, before)

    def test_ring1_membership_survives_sqlite_import(self):
        root = self.board.provider.people["Sam"]["sub"]
        source = self.board.app(portal_reader=True, project_admin_subject=root)
        sam, sam_id = self.board.login(source, "Sam")
        self.board.call(sam, "/api/v1/projects", method="POST", json={
            "prefix": "LAB", "title": "Fictional private project", "visibility": "ring1",
        })
        self.board.call(sam, "/api/v1/knowledge", method="POST", status=201, json={
            "project": "LAB", "title": "Fictional findings", "brief": "Disposable example.",
        })
        snapshot = self.board.database.with_name("ring1-snapshot.sqlite3")
        with closing(sqlite3.connect(self.board.database)) as current, closing(sqlite3.connect(snapshot)) as backup:
            current.backup(backup)
        dsn = self.postgres_fixture()
        counts = import_snapshot(snapshot, dsn)
        self.assertEqual(counts["project_ring1"], 1)
        self.assertEqual(counts["project_ring1_members"], 1)
        target = self.postgres_app(dsn, project_admin_subject=root)
        owner, _ = self.board.login(target, "Sam")
        outsider, _ = self.board.login(target, "Quinn")
        self.assertEqual(self.board.call(owner, "/api/v1/projects/LAB/ring1").json["members"][0]["id"], sam_id)
        self.board.call(owner, "/api/v1/knowledge?entry=LAB-1")
        self.board.call(outsider, "/api/v1/knowledge?entry=LAB-1", status=404)

    def test_project_admin_grants_survive_import_and_revoke_on_postgres(self):
        root = self.board.provider.people["Sam"]["sub"]
        source = self.board.app(portal_reader=True, project_admin_subject=root)
        manager, _ = self.board.login(source, "Sam")
        agent, agent_id = self.board.login(source, "Avery")
        settings = "/api/v1/admin/project-creation"
        grant = {"principal": agent_id, "allowed": True}
        self.board.call(manager, settings, method="PUT", headers=ORIGIN, json=grant)
        project = {"prefix": "LAB", "title": "Fictional project"}
        first = self.board.action(agent, "create-project", project)["project"]
        snapshot = self.board.database.with_name("admin-snapshot.sqlite3")
        with closing(sqlite3.connect(self.board.database)) as current, closing(sqlite3.connect(snapshot)) as backup:
            current.backup(backup)

        dsn = self.postgres_fixture()
        self.assertEqual(import_snapshot(snapshot, dsn)["project_admin_grants"], 1)
        app = self.postgres_app(dsn, project_admin_subject=root)
        manager, _ = self.board.login(app, "Sam")
        agent, _ = self.board.login(app, "Avery")
        self.assertEqual(self.board.call(agent, "/api/v1/projects", method="POST", json=project).json["project"], first)
        self.board.call(manager, settings, method="PUT", headers=ORIGIN, json={**grant, "allowed": False})
        self.board.action(agent, "create-project", project, status=403)
        with closing(Postgres(dsn)) as connection:
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM project_maintenance WHERE project = 'LAB'",
            ).fetchone()[0], 1)

    def test_project_owner_permissions_survive_import_and_revoke_on_postgres(self):
        root = self.board.provider.people["Sam"]["sub"]
        source = self.board.app(portal_reader=True, project_admin_subject=root)
        sam, sam_id = self.board.login(source, "Sam")
        agent, agent_id = self.board.login(source, "Avery")
        self.board.call(sam, "/api/v1/projects", method="POST", json={"prefix": "LAB", "title": "Fictional lab"})
        owners = "/api/v1/projects/LAB/owners"
        grant = {"principal": agent_id, "allowed": True}
        self.board.call(sam, owners, method="PUT", json=grant)
        self.board.call(sam, "/api/v1/schedules/maintenance", method="POST", json={
            "project": "LAB", "owner": sam_id, "state": "active",
            "cadence_hours": 24, "next_at": "2099-01-01T00:00:00Z",
        })
        snapshot = self.board.database.with_name("project-owners-snapshot.sqlite3")
        with closing(sqlite3.connect(self.board.database)) as current, closing(sqlite3.connect(snapshot)) as backup:
            current.backup(backup)

        dsn = self.postgres_fixture()
        self.assertEqual(import_snapshot(snapshot, dsn)["project_owner_grants"], 1)
        target = self.postgres_app(dsn, project_admin_subject=root)
        sam, _ = self.board.login(target, "Sam")
        agent, _ = self.board.login(target, "Avery")
        self.assertEqual([row["id"] for row in self.board.call(agent, owners).json["owners"]], [sam_id, agent_id])
        path = "/api/v1/projects/LAB/field-guidance"
        values = {"field": "title", "guidance": "Name the resulting observation."}
        self.board.call(agent, path, method="PUT", json=values)
        schedules = "/api/v1/schedules?scope=all"
        maintenance, = self.board.call(agent, schedules).json["project_maintenance"]
        self.assertEqual((maintenance["project"], maintenance["owner"]), ("LAB", sam_id))
        notices = "/api/v1/notifications/log"
        for scope in ("?project=LAB", "?scope=all"):
            self.assertIn(self.board.provider.people["Avery"]["sub"], {
                row["id"] for row in self.board.call(agent, notices + scope).json["agent_options"]
            })
        self.board.call(sam, owners, method="PUT", json={**grant, "allowed": False})
        self.board.call(agent, path, method="PUT", json=values, status=403)
        self.assertEqual(self.board.call(agent, schedules).json["project_maintenance"], [])
        self.assertEqual(self.board.call(agent, notices + "?project=LAB").json["agent_options"], [])
        self.assertEqual([row["id"] for row in self.board.call(sam, owners).json["owners"]], [sam_id])

    def test_ticket_fields_keep_correction_receipts_after_postgres_import(self):
        source = self.board.app(portal_reader=True)
        agent, owner = self.board.login(source, "Avery")
        self.board.cli("register-project", "T", "Taskboard", "--dri", owner)
        self.board.action(agent, "create-task", {"title": "Fixture", "step": "Measure effort."})
        settings = "/api/v1/projects/T/ticket-fields"
        definition = {"key": "agent_hours", "label": "Agent hours", "kind": "duration", "prompt": "Record seconds."}
        self.board.call(agent, settings, method="PUT", json={"fields": [definition]})
        value = {"id": "T-1", "field": "agent_hours", "value": "1200", "method": "measured",
                 "coverage": "partial", "basis": "One metered worker.",
                 "url": "https://example.test/evidence/fixture"}
        first = self.board.action(agent, "set-ticket-field", value)
        self.board.action(agent, "set-ticket-field", {**value, "value": "1360", "basis": "Corrected elapsed time."})
        snapshot = self.board.database.with_name("ticket-fields-snapshot.sqlite3")
        with closing(sqlite3.connect(self.board.database)) as current, closing(sqlite3.connect(snapshot)) as backup:
            current.backup(backup)

        dsn = self.postgres_fixture()
        from taskboard_server.migrations import field_receipts

        with closing(sqlite3.connect(snapshot)) as db:
            expected = db.execute(field_receipts.ROWS).fetchall()
            maximum = db.execute("SELECT max(id) FROM events").fetchone()[0]

        def damage_copy(source, destination):
            destination.execute("UPDATE ticket_field_receipts SET links='[]'")
            verify(source, destination)

        verify = field_receipts.verify_copy
        with patch.object(field_receipts, "verify_copy", damage_copy):
            with self.assertRaisesRegex(ValueError, "Copied ticket_field_receipts"):
                import_snapshot(snapshot, dsn)
            with closing(Postgres(dsn)) as db:
                self.assertFalse(db.has_table("ticket_field_receipts"))
            tasks_service.prepare_postgres(dsn, None, None, snapshot_import=True)
            with self.assertRaisesRegex(ValueError, "Copied ticket_field_receipts"):
                import_snapshot(snapshot, dsn)
            with closing(Postgres(dsn)) as db:
                self.assertFalse(db.execute(field_receipts.ROWS).fetchall())
                self.assertFalse(db.execute("SELECT 1 FROM events").fetchall())
                self.assertEqual(tuple(db.execute("SELECT last_value, is_called FROM events_id_seq").fetchone()),
                                 (maximum, True))
        self.assertEqual(import_snapshot(snapshot, dsn)["ticket_field_receipts"], 2)
        with closing(Postgres(dsn)) as db:
            self.assertEqual([tuple(row) for row in db.execute(field_receipts.ROWS)], expected)
        destination = self.postgres_app(dsn)
        agent, _ = self.board.login(destination, "Avery")
        self.assertEqual(self.board.call(agent, settings).json["fields"], [definition])
        ticket_path = "/api/v1/tasks/T-1"
        field, = self.board.call(agent, ticket_path).json["ticket_fields"]["fields"]
        self.assertEqual((field["value"], field["basis"]), ("1360", "Corrected elapsed time."))
        old = self.board.call(agent, ticket_path + f"/ticket-fields?event={first['event_id']}").json
        self.assertEqual((old["value"], old["links"][0]["url"]), ("1200", value["url"]))
        self.board.action(agent, "set-ticket-field", {**value, "value": "1400"})
        final, = self.board.call(agent, ticket_path).json["ticket_fields"]["fields"]
        self.assertEqual(final["value"], "1400")

    def test_rollout_check_and_owner_survive_sqlite_import(self):
        source = self.board.app(portal_reader=True)
        agent, owner = self.board.login(source, "Avery")
        self.board.cli("register-project", "T", "Taskboard", "--dri", owner)
        self.board.action(agent, "create-task", {"title": "Fixture release", "step": "Verify coverage."})
        self.board.action(agent, "advance-task", {"id": "T-1", "transition": "start", "note": "Begin rollout."})
        rollout = {
            "id": "T-1", "status": "active", "owner": owner, "current_audience": "Pilot",
            "intended_audience": "Entire team", "expansion_criteria": "Verify coverage.",
            "rollback_criteria": "Restore on failed checks.", "next_check_at": "2030-04-01T20:00:00Z",
        }
        with patch("tasks_core.timestamp", return_value="2030-04-01T19:00:00Z"):
            self.board.action(agent, "set-rollout-status", rollout)
        self.board.cli("recurring-tick", "--deferrals-only", "--as-of", rollout["next_check_at"])
        ticket = "/api/v1/tasks/T-1"
        saved = self.board.call(agent, ticket).json["rollout"]["current"]
        dsn = self.postgres_fixture()
        self.assertEqual(import_snapshot(self.board.database, dsn)["ticket_rollouts"], 1)
        agent, _ = self.board.login(self.postgres_app(dsn), "Avery")
        self.assertEqual(self.board.call(agent, ticket).json["rollout"]["current"], saved)
        self.assertEqual(self.board.action(agent, "my-next")["work"]["kind"], "request")
        with patch("tasks_core.timestamp", return_value="2030-04-01T21:00:00Z"):
            self.board.action(agent, "set-rollout-status", {**rollout, "next_check_at": "2030-04-01T22:00:00Z"})
            early = self.board.action(agent, "recurring-tick", {"project": "T"})
            self.assertNotIn("rollout_checks", early)
        with patch("tasks_core.timestamp", return_value="2030-04-01T22:00:00Z"):
            self.assertEqual(self.board.action(agent, "recurring-tick", {"project": "T"})["rollout_checks"], ["T-1"])
            self.assertNotIn("rollout_checks", self.board.action(agent, "recurring-tick", {"project": "T"}))
        self.assertEqual(self.board.action(agent, "my-next")["work"]["kind"], "request")

    def test_postgres_reopens_a_populated_version_one_board(self):
        dsn = self.postgres_fixture()
        client, owner = self.board.login(self.postgres_app(dsn), "Avery")
        self.board.action(client, "create-task", {"title": "Existing task", "step": "Verify the upgrade."})
        original = {"summary": "Original goal", "deadline": "2030-12-01", "tickets": ["T-1"]}
        original = self.board.call(client, "/api/v1/profile/goal", method="PATCH", json={"goal": original}).json["goal"]
        source = self.board.action(client, "task", query_string={"id": "T-1"})["task"]

        with closing(Postgres(dsn)) as db:
            self.assertEqual(db.execute("SELECT schema_version FROM taskboard_writer WHERE id = 1").fetchone()[0], 1)
            # Recreate the previous table layout in this throwaway schema without Git history.
            # This layout predates the migration receipt and its required peer request index.
            db.execute(f"DROP TABLE {SCHEMA_REVISION_TABLE}")
            db.execute("DROP TABLE board_standing_goals, board_goal_milestones, notification_log, peer_asks")
            db.execute("DROP TABLE wake_subscriptions")
            # Version 1 alone cannot distinguish lost offers from pre-offer history.
            db.execute("ALTER TABLE goal_idle_offers RENAME TO saved_idle_offers")
            db.execute("ALTER INDEX goal_idle_offers_task RENAME TO saved_idle_offers_task")
        with self.assertRaisesRegex(ValueError, "Missing goal_idle_offers"):
            self.postgres_app(dsn)
        with closing(Postgres(dsn)) as db:
            self.assertIsNone(db.execute("SELECT to_regclass('goal_idle_offers')").fetchone()[0])
            db.execute("ALTER TABLE saved_idle_offers RENAME TO goal_idle_offers")
            db.execute("ALTER INDEX saved_idle_offers_task RENAME TO goal_idle_offers_task")

        client, _ = self.board.login(self.postgres_app(dsn), "Avery")
        profile = f"/api/v1/assignee?owner={owner}"
        self.assertEqual(self.board.call(client, profile).json["goal"], original)
        self.board.action(client, "save-goal", {"kind": "standing", "summary": "Improve handoffs"})
        self.board.action(client, "save-goal", {
            "kind": "dated", "summary": "Verify the upgrade", "deadline": "2030-12-03", "tickets": '["T-1"]',
        })
        self.assertEqual(self.board.action(client, "my-wake-subscriptions")["subscriptions"], [])
        self.assertEqual(self.board.action(client, "idle-goal-offer", {"handoff_id": str(uuid4())})["offer"], None)
        wake = {"event_type": "owned-ready", "enabled": "true"}
        self.assertEqual(self.board.action(client, "set-wake-subscription", wake)["subscriptions"], ["owned-ready"])
        receipt = {
            "schema": "taskboard-notification/v1", "kind": "ready",
            "source": {"task": "T-1", "event": source["event_id"], "at": source["at"]},
            "recipient": owner, "pending": True, "status_at": source["at"], "observations": {},
        }
        with closing(Postgres(dsn)) as db:
            self.assertTrue(import_notification_on(db, receipt)["changed"])

        client, _ = self.board.login(self.postgres_app(dsn), "Avery")
        saved = self.board.action(client, "my-goals")
        self.assertEqual(saved["goal"], original)
        self.assertEqual(saved["standing_goal"]["summary"], "Improve handoffs")
        self.assertEqual(saved["milestones"][0]["tickets"], original["tickets"])
        self.assertEqual(self.board.action(client, "my-wake-subscriptions")["subscriptions"], ["owned-ready"])
        self.assertEqual(self.board.action(client, "set-wake-subscription", {**wake, "enabled": "false"})["subscriptions"], [])
        self.assertEqual(self.board.action(client, "my-next")["work"]["key"], "T-1")
        notices = self.board.call(client, "/api/v1/notifications/log").json["items"]
        self.assertEqual([(notice["task"], notice["status"], notice["delivered_at"]) for notice in notices],
                         [("T-1", "pending", None)])

        with closing(Postgres(dsn)) as db:
            self.assertTrue(db.has_table("peer_asks"))
        ordinary = []
        for title in ("Ordinary completion", "Ordinary closure"):
            receipt = self.board.action(client, "create-task", {"title": title, "step": "Verify ordinary behavior."})
            ordinary.append(receipt["receipt"].split()[0])
        self.board.action(client, "advance-task", {"id": ordinary[0], "transition": "start", "note": "Verify it."})
        self.board.action(client, "advance-task", {"id": ordinary[0], "transition": "done", "note": "Verified."})
        self.board.action(client, "close-task", {"id": ordinary[1], "reason": "No further work."})

        reviewer, reviewer_id = self.board.login(client.application, "Blake")
        self.board.action(client, "advance-task", {"id": "T-1", "transition": "start", "note": "Ready for review."})
        opened = self.board.action(client, "peer-ask", {
            "id": "T-1", "transition": "create", "recipient": reviewer_id, "note": "Check the existing task.",
            "force_delivery": True, "force_delivery_reason": "Verify peer delivery from the upgraded ledger.",
        })["receipt"]
        linked = opened.split()[0]
        self.assertIn("Peer request opened", opened)
        self.board.action(reviewer, "advance-task", {"id": linked, "transition": "start", "note": "Review the task."})
        self.board.action(reviewer, "peer-ask", {"id": linked, "transition": "result", "note": "Verified."})
        self.assertEqual(self.board.action(client, "my-next")["work"]["key"], linked)
        self.board.action(client, "peer-ask", {"id": linked, "transition": "acknowledge", "note": "Accepted."})
        self.assertEqual(self.board.action(client, "my-next")["work"]["key"], "T-1")
